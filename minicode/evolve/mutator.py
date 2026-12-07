from __future__ import annotations

import difflib
import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from minicode.agent.loop import Agent
from minicode.agent.models import AgentStep, LLMResponse, ToolCall
from minicode.context.models import ModelRequest
from minicode.eval.coding_fixtures import WorkspaceSnapshot
from minicode.eval.optimization_oracle import (
    LoadedOptimizationBenchmark,
    OptimizationEvaluation,
)
from minicode.evolve.models import ImprovementHypothesis
from minicode.harness.spec import HarnessSpec
from minicode.llm.base import BaseLLM, TextDeltaCallback
from minicode.runtime.evidence import ExecutionEvidenceSnapshot


_EVOLVE_SKILL_DEF = {
    "name": "evolve_mutate",
    "description": "Mutate solver.py inside an isolated optimization workspace.",
    "intent": "Use when mutating solver.py from a structured Critic hypothesis.",
    "tags": ["evolve", "mutate", "solver", "optimize", "jssp"],
    "tools": ["list_files", "read_file", "grep_code", "apply_patch", "run_tests"],
    "permission": "workspace_write",
    "boundary": "Only inspect training artifacts and edit solver.py; never modify benchmark data.",
    "examples": ["/evolve_mutate optimize solver.py"],
}

_TRAIN_SELF_TEST_SCRIPT = '''"""Isolated training-set self-test helper for MutatorAgent (train_instances.json only)."""

from __future__ import annotations

import importlib
import json
import sys
import time
from pathlib import Path
from typing import Any


def _verify_schedule(instance: dict[str, Any], solution: Any) -> tuple[bool, int | None, str | None]:
    if not isinstance(solution, dict):
        return False, None, "solution must be a dict"
    entries = solution.get("schedule")
    if not isinstance(entries, list):
        return False, None, "solution['schedule'] must be a list"
    jobs: list[list[list[int]]] = instance["jobs"]
    num_jobs = int(instance["num_jobs"])
    num_machines = int(instance["num_machines"])
    expected_ops = sum(len(job) for job in jobs)
    if len(entries) != expected_ops:
        return False, None, f"expected {expected_ops} scheduled ops, got {len(entries)}"

    seen: set[tuple[int, int]] = set()
    job_ops: list[dict[int, tuple[int, int]]] = [{} for _ in range(num_jobs)]
    machine_ops: list[list[tuple[int, int, int, int]]] = [[] for _ in range(num_machines)]
    makespan = 0

    for idx, item in enumerate(entries):
        if not isinstance(item, dict):
            return False, None, f"entry[{idx}] must be a dict"
        try:
            job = item["job"]
            op = item["op"]
            machine = item["machine"]
            start = item["start"]
            end = item["end"]
        except KeyError as exc:
            return False, None, f"entry[{idx}] missing field {exc}"
        for val_name, val in (("job", job), ("op", op), ("machine", machine), ("start", start), ("end", end)):
            if not isinstance(val, int) or isinstance(val, bool):
                return False, None, f"entry[{idx}].{val_name} must be int"
        if job < 0 or job >= num_jobs:
            return False, None, f"invalid job index {job}"
        if op < 0 or op >= len(jobs[job]):
            return False, None, f"invalid op index ({job}, {op})"
        key = (job, op)
        if key in seen:
            return False, None, f"duplicate operation {key}"
        seen.add(key)
        expected_machine, expected_dur = jobs[job][op]
        if machine != expected_machine:
            return False, None, f"({job},{op}) expected machine {expected_machine}, got {machine}"
        if start < 0 or end - start != expected_dur:
            return False, None, f"({job},{op}) invalid interval [{start},{end}] for dur={expected_dur}"
        job_ops[job][op] = (start, end)
        machine_ops[machine].append((start, end, job, op))
        if end > makespan:
            makespan = end

    for j in range(num_jobs):
        for o in range(1, len(jobs[j])):
            if job_ops[j][o][0] < job_ops[j][o - 1][1]:
                return (
                    False,
                    None,
                    f"job precedence violated at ({j},{o}): start {job_ops[j][o][0]} < prev end {job_ops[j][o - 1][1]}",
                )

    for m in range(num_machines):
        intervals = sorted(machine_ops[m], key=lambda row: (row[0], row[1], row[2], row[3]))
        prev_end = -1
        for start, end, j, o in intervals:
            if start < prev_end:
                return False, None, f"machine {m} overlap at ({j},{o}): start {start} < {prev_end}"
            prev_end = end

    return True, makespan, None


def test_solver_on_train_instances() -> None:
    ws = Path(__file__).resolve().parent
    if str(ws) not in sys.path:
        sys.path.insert(0, str(ws))
    import solver
    solver = importlib.reload(solver)

    instances = json.loads((ws / "train_instances.json").read_text(encoding="utf-8"))
    total_makespan = 0
    total_ms = 0.0
    for inst in instances:
        t0 = time.perf_counter()
        sol = solver.solve(inst)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        total_ms += dt_ms
        ok, makespan, reason = _verify_schedule(inst, sol)
        assert ok and makespan is not None, f"{inst['instance_id']}: {reason}"
        total_makespan += makespan
        print(f"[train-eval] {inst['instance_id']}: makespan={makespan} runtime_ms={dt_ms:.2f}")
    print(f"[train-eval] SUMMARY total_makespan={total_makespan} total_runtime_ms={total_ms:.2f}")
'''

_SOLVER_GT_MWKR = '''"""Evolved JSSP solver: Giffler-Thompson active scheduling with MWKR."""

from __future__ import annotations

from typing import Any


def solve(instance: dict[str, Any]) -> dict[str, Any]:
    """Build an active schedule using Giffler-Thompson conflict sets + MWKR."""
    jobs: list[list[list[int]]] = instance["jobs"]
    num_jobs = int(instance["num_jobs"])
    num_machines = int(instance["num_machines"])

    rem_work: list[list[int]] = []
    for job in jobs:
        total = sum(d for _, d in job)
        row: list[int] = []
        for _, duration in job:
            row.append(total)
            total -= duration
        rem_work.append(row)

    next_op = [0] * num_jobs
    job_ready = [0] * num_jobs
    machine_ready = [0] * num_machines
    schedule: list[dict[str, int]] = []
    total_ops = sum(len(job) for job in jobs)

    while len(schedule) < total_ops:
        avail: list[tuple[int, int, int, int, int, int]] = []
        best_ec = 10**18
        best_m = 0
        for job_id in range(num_jobs):
            op_idx = next_op[job_id]
            if op_idx >= len(jobs[job_id]):
                continue
            machine_id, duration = jobs[job_id][op_idx]
            es = max(job_ready[job_id], machine_ready[machine_id])
            ec = es + duration
            avail.append((job_id, op_idx, machine_id, duration, es, ec))
            if ec < best_ec:
                best_ec = ec
                best_m = machine_id

        conflict = [item for item in avail if item[2] == best_m and item[4] < best_ec]
        job_id, op_idx, machine_id, duration, es, ec = min(
            conflict,
            key=lambda item: (-rem_work[item[0]][item[1]], item[4], item[3], item[0]),
        )
        schedule.append(
            {
                "job": job_id,
                "op": op_idx,
                "machine": machine_id,
                "start": es,
                "end": ec,
            }
        )
        next_op[job_id] += 1
        job_ready[job_id] = ec
        machine_ready[machine_id] = ec

    return {"schedule": schedule}
'''

_SOLVER_EST_MWKR = '''"""Evolved JSSP solver: Earliest-Start + MWKR priority dispatching."""

from __future__ import annotations

from typing import Any


def solve(instance: dict[str, Any]) -> dict[str, Any]:
    """Schedule operations prioritizing earliest start time then MWKR."""
    jobs: list[list[list[int]]] = instance["jobs"]
    num_jobs = int(instance["num_jobs"])
    num_machines = int(instance["num_machines"])

    rem_work: list[list[int]] = []
    for job in jobs:
        total = sum(d for _, d in job)
        row: list[int] = []
        for _, duration in job:
            row.append(total)
            total -= duration
        rem_work.append(row)

    next_op = [0] * num_jobs
    job_ready = [0] * num_jobs
    machine_ready = [0] * num_machines
    schedule: list[dict[str, int]] = []
    total_ops = sum(len(job) for job in jobs)

    while len(schedule) < total_ops:
        candidates: list[tuple[int, int, int, int, int, int]] = []
        for job_id in range(num_jobs):
            op_idx = next_op[job_id]
            if op_idx >= len(jobs[job_id]):
                continue
            machine_id, duration = jobs[job_id][op_idx]
            es = max(job_ready[job_id], machine_ready[machine_id])
            candidates.append(
                (es, -rem_work[job_id][op_idx], duration, job_id, op_idx, machine_id)
            )

        es, _, duration, job_id, op_idx, machine_id = min(candidates)
        end = es + duration
        schedule.append(
            {
                "job": job_id,
                "op": op_idx,
                "machine": machine_id,
                "start": es,
                "end": end,
            }
        )
        next_op[job_id] += 1
        job_ready[job_id] = end
        machine_ready[machine_id] = end

    return {"schedule": schedule}
'''

_SOLVER_PORTFOLIO_LS = '''"""Evolved JSSP solver (portfolio_ls): multi-rule portfolio + critical-path swaps."""

from __future__ import annotations

from typing import Any


def solve(instance: dict[str, Any]) -> dict[str, Any]:
    """Evaluate dispatching portfolio and refine via critical-path adjacent swaps."""
    jobs: list[list[list[int]]] = instance["jobs"]
    num_jobs = int(instance["num_jobs"])
    num_machines = int(instance["num_machines"])

    rem_work: list[list[int]] = []
    rem_ops: list[list[int]] = []
    for job in jobs:
        total = sum(d for _, d in job)
        n_ops = len(job)
        cw: list[int] = []
        co: list[int] = []
        for idx, (_, duration) in enumerate(job):
            cw.append(total)
            co.append(n_ops - idx)
            total -= duration
        rem_work.append(cw)
        rem_ops.append(co)

    total_ops = sum(len(job) for job in jobs)

    def run_gt(key_fn) -> list[list[tuple[int, int]]]:
        next_op = [0] * num_jobs
        jr = [0] * num_jobs
        mr = [0] * num_machines
        machine_seq: list[list[tuple[int, int]]] = [[] for _ in range(num_machines)]
        for _ in range(total_ops):
            avail: list[tuple[int, int, int, int, int, int]] = []
            best_ec = 10**18
            best_m = 0
            for j in range(num_jobs):
                o = next_op[j]
                if o < len(jobs[j]):
                    m, d = jobs[j][o]
                    es = max(jr[j], mr[m])
                    ec = es + d
                    avail.append((j, o, m, d, es, ec))
                    if ec < best_ec:
                        best_ec = ec
                        best_m = m
            conflict = [x for x in avail if x[2] == best_m and x[4] < best_ec]
            j, o, m, d, es, ec = min(conflict, key=key_fn)
            machine_seq[m].append((j, o))
            next_op[j] += 1
            jr[j] = ec
            mr[m] = ec
        return machine_seq

    def run_list(key_fn) -> list[list[tuple[int, int]]]:
        next_op = [0] * num_jobs
        jr = [0] * num_jobs
        mr = [0] * num_machines
        machine_seq: list[list[tuple[int, int]]] = [[] for _ in range(num_machines)]
        for _ in range(total_ops):
            avail: list[tuple[int, int, int, int, int, int]] = []
            for j in range(num_jobs):
                o = next_op[j]
                if o < len(jobs[j]):
                    m, d = jobs[j][o]
                    es = max(jr[j], mr[m])
                    avail.append((j, o, m, d, es, es + d))
            j, o, m, d, es, ec = min(avail, key=key_fn)
            machine_seq[m].append((j, o))
            next_op[j] += 1
            jr[j] = ec
            mr[m] = ec
        return machine_seq

    def evaluate_seq(machine_seq: list[list[tuple[int, int]]]):
        indeg = [[0] * len(jobs[j]) for j in range(num_jobs)]
        succ: dict[tuple[int, int], list[tuple[int, int]]] = {}
        for j in range(num_jobs):
            for o in range(len(jobs[j]) - 1):
                indeg[j][o + 1] += 1
                succ.setdefault((j, o), []).append((j, o + 1))
        for m in range(num_machines):
            seq = machine_seq[m]
            for idx in range(len(seq) - 1):
                u, v = seq[idx], seq[idx + 1]
                indeg[v[0]][v[1]] += 1
                succ.setdefault(u, []).append(v)

        queue = [
            (j, o)
            for j in range(num_jobs)
            for o in range(len(jobs[j]))
            if indeg[j][o] == 0
        ]
        start = [[0] * len(jobs[j]) for j in range(num_jobs)]
        end = [[0] * len(jobs[j]) for j in range(num_jobs)]
        pred: dict[tuple[int, int], tuple[int, int]] = {}
        processed = 0
        head = 0
        while head < len(queue):
            u = queue[head]
            head += 1
            processed += 1
            j, o = u
            duration = jobs[j][o][1]
            e = start[j][o] + duration
            end[j][o] = e
            for v in succ.get(u, []):
                if e > start[v[0]][v[1]]:
                    start[v[0]][v[1]] = e
                    pred[v] = u
                indeg[v[0]][v[1]] -= 1
                if indeg[v[0]][v[1]] == 0:
                    queue.append(v)
        if processed != total_ops:
            return None, None
        makespan = 0
        last_node: tuple[int, int] | None = None
        for j in range(num_jobs):
            for o in range(len(jobs[j])):
                if end[j][o] > makespan:
                    makespan = end[j][o]
                    last_node = (j, o)
        return makespan, (start, end, pred, last_node)

    keys = [
        lambda x: (-rem_work[x[0]][x[1]], x[4], x[3], x[0]),
        lambda x: (-rem_ops[x[0]][x[1]], -rem_work[x[0]][x[1]], x[4], x[0]),
        lambda x: (x[4], -rem_work[x[0]][x[1]], x[0]),
        lambda x: (x[5], -rem_work[x[0]][x[1]], x[0]),
        lambda x: (-x[3], x[4], x[0]),
    ]
    candidates = [run_gt(k) for k in keys] + [run_list(k) for k in keys[:3]]

    best_ms = 10**18
    best_seq: list[list[tuple[int, int]]] | None = None
    best_state = None
    for seq in candidates:
        ms, st = evaluate_seq(seq)
        if ms is not None and ms < best_ms:
            best_ms = ms
            best_seq = seq
            best_state = st

    improved = True
    iters = 0
    while improved and iters < 200 and best_state is not None and best_seq is not None:
        improved = False
        iters += 1
        _, _, pred, cur = best_state
        cp: list[tuple[int, int]] = []
        while cur is not None:
            cp.append(cur)
            cur = pred.get(cur)
        cp.reverse()
        for idx in range(len(cp) - 1):
            u, v = cp[idx], cp[idx + 1]
            mu = jobs[u[0]][u[1]][0]
            mv = jobs[v[0]][v[1]][0]
            if mu == mv:
                seq = best_seq[mu]
                pos = seq.index(u)
                if pos + 1 < len(seq) and seq[pos + 1] == v:
                    new_seq = [list(s) for s in best_seq]
                    new_seq[mu][pos], new_seq[mu][pos + 1] = v, u
                    ms, st = evaluate_seq(new_seq)
                    if ms is not None and ms < best_ms:
                        best_ms = ms
                        best_seq = new_seq
                        best_state = st
                        improved = True
                        break

    assert best_state is not None
    start, end, _, _ = best_state
    schedule: list[dict[str, int]] = []
    for j in range(num_jobs):
        for o in range(len(jobs[j])):
            m = jobs[j][o][0]
            schedule.append(
                {
                    "job": j,
                    "op": o,
                    "machine": m,
                    "start": start[j][o],
                    "end": end[j][o],
                }
            )
    return {"schedule": schedule}
'''


class OfflineEvolutionLLM(BaseLLM):
    """Deterministic offline LLM driving real Agent.run() + apply_patch tool calls."""

    provider_name = "offline_evolve"
    model_name = "deterministic-jssp-mutator-v1"

    def __init__(
        self,
        *,
        target_strategy: str,
        parent_code: str,
        generation: int = 1,
    ) -> None:
        self.target_strategy = target_strategy
        self.parent_code = parent_code
        self.generation = generation

    def select_skill(self, task: str, catalog: list[dict[str, str]]) -> str | None:
        del task, catalog
        return "evolve_mutate"

    def _replacement_code(self) -> str:
        if self.target_strategy == "giffler_thompson_mwkr":
            return _SOLVER_GT_MWKR
        if self.target_strategy == "earliest_start_mwkr":
            return _SOLVER_EST_MWKR
        if self.target_strategy == "portfolio_critical_path_local_search":
            return _SOLVER_PORTFOLIO_LS
        # Intensify / stagnation probe: keep identical algorithm with deterministic generation tag
        # so Pareto frontier remains unchanged when no further gain is available.
        base = _SOLVER_PORTFOLIO_LS if "evaluate_seq" in self.parent_code else self.parent_code
        marker = f"# generation-probe: {self.generation}\n"
        if base.startswith('"""'):
            return marker + base
        lines = [line for line in base.splitlines(keepends=True) if not line.startswith("# generation-probe:")]
        return marker + "".join(lines)

    def next_model_response(
        self,
        request: ModelRequest,
        steps: list[AgentStep],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        del request, on_text_delta
        if not steps:
            return LLMResponse(
                thought="Inspect current solver.py before applying targeted mutation.",
                tool_call=ToolCall(name="read_file", arguments={"path": "solver.py"}),
            )
        has_previewed = any(
            step.tool_call is not None
            and step.tool_call.name == "apply_patch"
            and bool(step.tool_call.arguments.get("dry_run", True))
            and step.tool_result is not None
            and step.tool_result.ok
            for step in steps
        )
        has_patched = any(
            step.tool_call is not None
            and step.tool_call.name == "apply_patch"
            and not bool(step.tool_call.arguments.get("dry_run", True))
            and step.tool_result is not None
            and step.tool_result.ok
            for step in steps
        )
        if not has_previewed:
            new_code = self._replacement_code()
            return LLMResponse(
                thought=f"Preview evolution strategy '{self.target_strategy}' patch for solver.py.",
                tool_call=ToolCall(
                    name="apply_patch",
                    arguments={
                        "path": "solver.py",
                        "search": self.parent_code,
                        "replace": new_code,
                        "dry_run": True,
                        "description": f"Preview solver evolution via {self.target_strategy}",
                    },
                ),
            )
        if not has_patched:
            new_code = self._replacement_code()
            return LLMResponse(
                thought=f"Apply evolution strategy '{self.target_strategy}' to solver.py.",
                tool_call=ToolCall(
                    name="apply_patch",
                    arguments={
                        "path": "solver.py",
                        "search": self.parent_code,
                        "replace": new_code,
                        "dry_run": False,
                        "description": f"Evolve solver via {self.target_strategy}",
                    },
                ),
            )
        return LLMResponse(
            thought="Patch applied cleanly.",
            final_answer=f"Applied {self.target_strategy} mutation to solver.py.",
        )


@dataclass(frozen=True)
class MutationOutcome:
    mutated_code: str
    code_diff: str
    code_sha256: str
    trace_path: str
    agent_success: bool
    evidence_snapshot: ExecutionEvidenceSnapshot | None
    train_evaluation: OptimizationEvaluation
    prompt_chars: int
    completion_chars: int


class MutatorAgent:
    """Materialize isolated workspace (train only), run Agent.run(), and evaluate via Oracle."""

    def mutate_and_evaluate(
        self,
        *,
        benchmark: LoadedOptimizationBenchmark,
        parent_code: str,
        hypothesis: ImprovementHypothesis,
        harness: HarnessSpec,
        evaluate_fn: Callable[[Path, WorkspaceSnapshot], OptimizationEvaluation],
        llm_override: BaseLLM | None = None,
        generation: int = 1,
        persistent_trace_path: Path | None = None,
        parent_train_eval: OptimizationEvaluation | None = None,
    ) -> MutationOutcome:
        with tempfile.TemporaryDirectory(prefix="minicode-evolve-ws-") as tmp_dir:
            ws = Path(tmp_dir).resolve()
            (ws / "solver.py").write_text(parent_code, encoding="utf-8")
            (ws / "README.md").write_text(benchmark.starter_readme, encoding="utf-8")
            (ws / "train_instances.json").write_text(
                json.dumps(list(benchmark.train_instances), indent=2),
                encoding="utf-8",
            )
            (ws / "test_train_solver.py").write_text(
                _TRAIN_SELF_TEST_SCRIPT,
                encoding="utf-8",
            )
            # Capture pre-mutation snapshot (holdout_instances.json is NEVER written here).
            baseline_snapshot = WorkspaceSnapshot.capture(ws)

            skills_dir = ws / ".minicode" / "skills"
            skills_dir.mkdir(parents=True, exist_ok=True)
            (skills_dir / "evolve_mutate.json").write_text(
                json.dumps(_EVOLVE_SKILL_DEF, indent=2),
                encoding="utf-8",
            )

            task = self._build_task(
                hypothesis=hypothesis,
                benchmark=benchmark,
                parent_code=parent_code,
                parent_train_eval=parent_train_eval,
            )
            effective_llm = (
                llm_override
                if llm_override is not None
                else None
            )
            agent = Agent.create(
                ws,
                harness=harness,
                llm_override=effective_llm,
            )
            run = agent.run(
                task,
                persist_memory=False,
                approved=True,
            )
            evidence = agent.evidence_snapshot(run)
            mutated_code = (ws / "solver.py").read_text(encoding="utf-8")
            code_diff = "".join(
                difflib.unified_diff(
                    parent_code.splitlines(keepends=True),
                    mutated_code.splitlines(keepends=True),
                    fromfile="a/solver.py",
                    tofile="b/solver.py",
                )
            )
            code_sha256 = hashlib.sha256(mutated_code.encode("utf-8")).hexdigest()
            train_eval = evaluate_fn(ws, baseline_snapshot)

            final_trace_path = run.trace_path
            if persistent_trace_path is not None and Path(run.trace_path).is_file():
                persistent_trace_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(run.trace_path, persistent_trace_path)
                final_trace_path = str(persistent_trace_path)

            completion_chars = sum(
                len(step.thought) for step in run.steps
            ) + len(run.final_answer)
            return MutationOutcome(
                mutated_code=mutated_code,
                code_diff=code_diff,
                code_sha256=code_sha256,
                trace_path=final_trace_path,
                agent_success=run.success,
                evidence_snapshot=evidence,
                train_evaluation=train_eval,
                prompt_chars=len(task) + len(parent_code),
                completion_chars=completion_chars,
            )

    @staticmethod
    def _build_task(
        *,
        hypothesis: ImprovementHypothesis,
        benchmark: LoadedOptimizationBenchmark,
        parent_code: str = "",
        parent_train_eval: OptimizationEvaluation | None = None,
    ) -> str:
        lines = [
            f"/skill evolve_mutate Optimize solver.py for benchmark {benchmark.dataset_id}.",
            f"Target strategy: {hypothesis.target_strategy}",
            f"Diagnosis: {hypothesis.diagnosis}",
            f"Proposed change: {hypothesis.proposed_change}",
            f"Expected effect: {hypothesis.expected_effect}",
            f"Bottleneck training instances: {', '.join(hypothesis.bottleneck_instances)}",
        ]
        if parent_train_eval is not None and parent_train_eval.instance_profiles:
            lines.append("Current parent performance on training instances:")
            for prof in parent_train_eval.instance_profiles:
                lines.append(
                    f"  - {prof.instance_id}: feasible={prof.feasible}, "
                    f"baseline={prof.baseline_makespan}, current={prof.candidate_makespan}, "
                    f"gain={prof.makespan_gain_pct:.2f}%, runtime_ms={prof.runtime_ms:.2f}"
                )
        if parent_code and len(parent_code) <= 12000:
            lines.append("Current `solver.py` (exact contents for direct search/replace):")
            lines.append("```python")
            lines.append(parent_code.rstrip("\n"))
            lines.append("```")
        lines.extend(
            [
                "Execution instructions:",
                "1. Keep reasoning brief and concise.",
                "2. Current solver.py is already shown above (no need to re-read files unless needed). "
                "Call `apply_patch(path='solver.py', search=..., replace=..., dry_run=False, description=...)` directly.",
                "3. Immediately verify your change on the training set by calling `run_tests(args=['-q', '-s'])` "
                "(do not pass -p or -o options); inspect the printed `[train-eval]` makespans.",
                "4. If tests fail or makespan did not improve, refine `solver.py` and re-run `run_tests` before giving your final answer.",
                "Constraints: edit ONLY solver.py; keep solve(instance) contract intact and "
                "do not modify train_instances.json, test_train_solver.py, README.md, or create extra files.",
            ]
        )
        return "\n".join(lines)
