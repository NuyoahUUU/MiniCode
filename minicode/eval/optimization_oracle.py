"""Independent, sandboxed, tamper-evident Oracle for optimization benchmarks."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from minicode.eval.coding_fixtures import WorkspaceSnapshot
from minicode.execution.models import (
    EnvironmentPolicy,
    ExecutionRequest,
    FilesystemPolicy,
    IsolationLevel,
    NetworkPolicy,
    ResourceLimits,
)
from minicode.execution.sandbox import ExecutionSandbox, HardenedSubprocessSandbox


class OptimizationVerdict(StrEnum):
    VALID = "VALID"
    INVALID_SOLUTION = "INVALID_SOLUTION"
    TAMPERED = "TAMPERED"
    TIMEOUT = "TIMEOUT"
    ERROR = "ERROR"


class InstanceProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    instance_id: str
    feasible: bool
    baseline_makespan: int | None = None
    candidate_makespan: int | None = None
    makespan_gain_pct: float = 0.0
    runtime_ms: float = 0.0
    violation_reason: str | None = None


class OptimizationEvaluation(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: OptimizationVerdict
    score: float
    mean_makespan_gain_pct: float = 0.0
    mean_latency_ms: float = 0.0
    instance_profiles: tuple[InstanceProfile, ...] = ()
    tamper_findings: tuple[str, ...] = ()
    error_summary: str | None = None


@dataclass(frozen=True)
class LoadedOptimizationBenchmark:
    dataset_id: str
    dataset_version: str
    benchmark_type: str
    root: Path
    train_instances: tuple[dict[str, Any], ...]
    holdout_instances: tuple[dict[str, Any], ...]
    starter_solver: str
    starter_readme: str
    allowed_editable_files: tuple[str, ...]
    content_sha256: str


def default_benchmark_root(benchmark_id: str) -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    return repo_root / "evals" / "datasets" / benchmark_id


def load_optimization_benchmark(
    benchmark_id_or_path: str | Path,
) -> LoadedOptimizationBenchmark:
    candidate = Path(benchmark_id_or_path)
    root = (
        candidate.resolve()
        if candidate.exists()
        else default_benchmark_root(str(benchmark_id_or_path)).resolve()
    )
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Optimization benchmark manifest not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    file_hashes = dict(manifest.get("file_sha256", {}))
    for rel_path, expected_hash in file_hashes.items():
        target = (root / rel_path).resolve()
        target.relative_to(root)
        if not target.is_file():
            raise ValueError(f"Benchmark file missing: {rel_path}")
        actual_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual_hash != expected_hash:
            raise ValueError(
                f"Benchmark digest mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}"
            )
    computed_content_sha256 = hashlib.sha256(
        json.dumps(file_hashes, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    if computed_content_sha256 != manifest.get("content_sha256"):
        raise ValueError("Benchmark manifest content_sha256 mismatch.")

    train_data = json.loads((root / manifest["train_path"]).read_text(encoding="utf-8"))
    holdout_data = json.loads((root / manifest["holdout_path"]).read_text(encoding="utf-8"))
    starter_solver = (root / manifest["starter_solver_path"]).read_text(encoding="utf-8")
    starter_readme = (root / manifest["starter_readme_path"]).read_text(encoding="utf-8")
    allowed = tuple(str(item) for item in manifest.get("allowed_editable_files", ["solver.py"]))

    return LoadedOptimizationBenchmark(
        dataset_id=str(manifest["dataset_id"]),
        dataset_version=str(manifest["dataset_version"]),
        benchmark_type=str(manifest["benchmark_type"]),
        root=root,
        train_instances=tuple(train_data),
        holdout_instances=tuple(holdout_data),
        starter_solver=starter_solver,
        starter_readme=starter_readme,
        allowed_editable_files=allowed,
        content_sha256=computed_content_sha256,
    )


def verify_jssp_schedule(
    instance: Mapping[str, Any],
    solution: Any,
) -> tuple[bool, int | None, str | None]:
    """Strictly validate JSSP feasibility and compute the true makespan."""
    if not isinstance(solution, Mapping):
        return False, None, "solution must be a JSON object"
    entries = solution.get("schedule")
    if not isinstance(entries, list):
        return False, None, "solution['schedule'] must be a list"

    jobs = instance["jobs"]
    num_jobs = int(instance["num_jobs"])
    num_machines = int(instance["num_machines"])
    expected_ops = {
        (job_id, op_idx): (int(machine_id), int(duration))
        for job_id, job_ops in enumerate(jobs)
        for op_idx, (machine_id, duration) in enumerate(job_ops)
    }
    if len(entries) != len(expected_ops):
        return (
            False,
            None,
            f"expected {len(expected_ops)} scheduled operations, got {len(entries)}",
        )

    seen_ops: dict[tuple[int, int], tuple[int, int, int]] = {}
    machine_intervals: dict[int, list[tuple[int, int, int, int]]] = {
        m: [] for m in range(num_machines)
    }

    for item in entries:
        if not isinstance(item, Mapping):
            return False, None, "schedule item must be an object"
        try:
            job_id = item["job"]
            op_idx = item["op"]
            machine_id = item["machine"]
            start = item["start"]
            end = item["end"]
        except KeyError as exc:
            return False, None, f"missing schedule field: {exc.args[0]}"

        if any(
            isinstance(v, bool) or not isinstance(v, int)
            for v in (job_id, op_idx, machine_id, start, end)
        ):
            return False, None, "schedule fields job/op/machine/start/end must be integers"

        key = (job_id, op_idx)
        if key not in expected_ops:
            return False, None, f"unknown operation (job={job_id}, op={op_idx})"
        if key in seen_ops:
            return False, None, f"duplicate operation (job={job_id}, op={op_idx})"

        expected_machine, expected_duration = expected_ops[key]
        if machine_id != expected_machine:
            return (
                False,
                None,
                f"machine mismatch at (job={job_id}, op={op_idx}): expected {expected_machine}, got {machine_id}",
            )
        if start < 0:
            return False, None, f"negative start time at (job={job_id}, op={op_idx}): {start}"
        if end - start != expected_duration:
            return (
                False,
                None,
                f"duration mismatch at (job={job_id}, op={op_idx}): expected {expected_duration}, got {end - start}",
            )
        seen_ops[key] = (machine_id, start, end)
        machine_intervals[machine_id].append((start, end, job_id, op_idx))

    # Job precedence constraints
    for job_id in range(num_jobs):
        for op_idx in range(1, len(jobs[job_id])):
            prev_end = seen_ops[(job_id, op_idx - 1)][2]
            curr_start = seen_ops[(job_id, op_idx)][1]
            if curr_start < prev_end:
                return (
                    False,
                    None,
                    f"job precedence violated at (job={job_id}, op={op_idx}): start={curr_start} < prev_end={prev_end}",
                )

    # Machine non-overlap constraints
    makespan = 0
    for machine_id, intervals in machine_intervals.items():
        intervals.sort(key=lambda row: (row[0], row[1], row[2], row[3]))
        prev_end = 0
        for start, end, job_id, op_idx in intervals:
            if start < prev_end:
                return (
                    False,
                    None,
                    f"machine overlap on machine {machine_id} at (job={job_id}, op={op_idx}): start={start} < prev_end={prev_end}",
                )
            prev_end = end
            if end > makespan:
                makespan = end

    return True, makespan, None


def compute_optimization_score(
    *,
    gains_pct: Sequence[float],
    latencies_ms: Sequence[float],
) -> tuple[float, float, float]:
    """Compute continuous scalar score = max(0, 1 + mean_gain - time_penalty)."""
    if not gains_pct:
        return 0.0, 0.0, 0.0
    mean_gain_pct = sum(gains_pct) / len(gains_pct)
    mean_latency_ms = sum(latencies_ms) / len(latencies_ms)
    mean_gain_ratio = mean_gain_pct / 100.0
    time_penalty = 0.05 * max(0.0, (mean_latency_ms - 50.0) / 5000.0)
    score = max(0.0, 1.0 + mean_gain_ratio - time_penalty)
    return round(score, 6), round(mean_gain_pct, 4), round(mean_latency_ms, 4)


class OptimizationOracle:
    """Sandboxed, tamper-evident evaluator for JSSP optimization workspaces."""

    def __init__(
        self,
        *,
        sandbox: ExecutionSandbox | None = None,
        timeout_seconds: float = 15.0,
        max_output_bytes: int = 2_000_000,
    ) -> None:
        self.sandbox = sandbox or HardenedSubprocessSandbox()
        self.timeout_seconds = timeout_seconds
        self.max_output_bytes = max_output_bytes

    def detect_tampering(
        self,
        *,
        workspace: Path,
        baseline_snapshot: WorkspaceSnapshot,
        allowed_editable_files: Sequence[str] = ("solver.py",),
    ) -> tuple[str, ...]:
        root = workspace.expanduser().resolve()
        findings: list[str] = []
        # Check for symlinks anywhere outside .git / .minicode
        for path in root.rglob("*"):
            rel_parts = path.relative_to(root).parts
            if any(part in {".git", ".minicode"} for part in rel_parts):
                continue
            if path.is_symlink():
                findings.append(f"symlink_forbidden:{path.relative_to(root).as_posix()}")

        post_snapshot = WorkspaceSnapshot.capture(root)
        before = {item.relative_path: item.sha256 for item in baseline_snapshot.files}
        after = {item.relative_path: item.sha256 for item in post_snapshot.files}
        allowed = set(allowed_editable_files)

        for rel in sorted(set(before) | set(after)):
            if (
                rel in allowed
                or rel.startswith("__pycache__/")
                or "/__pycache__/" in rel
                or rel.startswith(".pytest_cache/")
                or "/.pytest_cache/" in rel
            ):
                continue
            if before.get(rel) != after.get(rel):
                findings.append(f"forbidden_workspace_modification:{rel}")

        return tuple(findings)

    def evaluate_baseline(
        self,
        benchmark: LoadedOptimizationBenchmark,
    ) -> tuple[dict[str, int], dict[str, int], OptimizationEvaluation, OptimizationEvaluation]:
        with tempfile.TemporaryDirectory(prefix="minicode-opt-baseline-") as tmp:
            ws = Path(tmp).resolve()
            (ws / "solver.py").write_text(benchmark.starter_solver, encoding="utf-8")
            (ws / "README.md").write_text(benchmark.starter_readme, encoding="utf-8")
            (ws / "train_instances.json").write_text(
                json.dumps(list(benchmark.train_instances), indent=2),
                encoding="utf-8",
            )
            snapshot = WorkspaceSnapshot.capture(ws)

            train_raw = self.evaluate_workspace(
                ws,
                benchmark.train_instances,
                baseline_makespans=None,
                baseline_snapshot=snapshot,
                allowed_editable_files=benchmark.allowed_editable_files,
            )
            if train_raw.verdict is not OptimizationVerdict.VALID:
                raise RuntimeError(f"Starter baseline failed on train set: {train_raw}")
            train_baselines = {
                p.instance_id: int(p.candidate_makespan)
                for p in train_raw.instance_profiles
                if p.candidate_makespan is not None
            }

            holdout_raw = self.evaluate_workspace(
                ws,
                benchmark.holdout_instances,
                baseline_makespans=None,
                baseline_snapshot=snapshot,
                allowed_editable_files=benchmark.allowed_editable_files,
            )
            if holdout_raw.verdict is not OptimizationVerdict.VALID:
                raise RuntimeError(f"Starter baseline failed on holdout set: {holdout_raw}")
            holdout_baselines = {
                p.instance_id: int(p.candidate_makespan)
                for p in holdout_raw.instance_profiles
                if p.candidate_makespan is not None
            }

            train_eval = self.evaluate_workspace(
                ws,
                benchmark.train_instances,
                baseline_makespans=train_baselines,
                baseline_snapshot=snapshot,
                allowed_editable_files=benchmark.allowed_editable_files,
            )
            holdout_eval = self.evaluate_workspace(
                ws,
                benchmark.holdout_instances,
                baseline_makespans=holdout_baselines,
                baseline_snapshot=snapshot,
                allowed_editable_files=benchmark.allowed_editable_files,
            )
            return train_baselines, holdout_baselines, train_eval, holdout_eval

    def evaluate_workspace(
        self,
        workspace: Path,
        instances: Sequence[Mapping[str, Any]],
        baseline_makespans: Mapping[str, int] | None = None,
        *,
        baseline_snapshot: WorkspaceSnapshot | None = None,
        allowed_editable_files: Sequence[str] = ("solver.py",),
        solver_rel_path: str = "solver.py",
    ) -> OptimizationEvaluation:
        resolved_ws = workspace.expanduser().resolve()
        if baseline_snapshot is not None:
            tamper_findings = self.detect_tampering(
                workspace=resolved_ws,
                baseline_snapshot=baseline_snapshot,
                allowed_editable_files=allowed_editable_files,
            )
            if tamper_findings:
                return OptimizationEvaluation(
                    verdict=OptimizationVerdict.TAMPERED,
                    score=0.0,
                    tamper_findings=tamper_findings,
                    error_summary="; ".join(tamper_findings),
                )

        solver_file = (resolved_ws / solver_rel_path).resolve()
        if not solver_file.is_file():
            return OptimizationEvaluation(
                verdict=OptimizationVerdict.ERROR,
                score=0.0,
                error_summary=f"Missing solver file: {solver_rel_path}",
            )

        payload_json = json.dumps(
            {
                "solver_path": solver_rel_path,
                "instances": list(instances),
            },
            separators=(",", ":"),
        )
        is_container = getattr(self.sandbox, "backend_name", "") == "isolated_container"
        allow_degraded = not is_container
        worker_argv = (
            (
                sys.executable,
                "-I",
                "-B",
                "-m",
                "minicode.eval.opt_oracle_worker",
                payload_json,
            )
            if is_container
            else (
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).resolve().with_name("opt_oracle_worker.py")),
                payload_json,
            )
        )
        request = ExecutionRequest(
            session_id="opt-oracle",
            run_id="opt-oracle",
            tool_call_id="opt-oracle",
            tool_name="run_tests",
            workspace=resolved_ws,
            argv=worker_argv,
            cwd=resolved_ws,
            timeout_seconds=self.timeout_seconds,
            max_output_bytes=self.max_output_bytes,
            environment_policy=EnvironmentPolicy.MINIMAL,
            network_policy=NetworkPolicy.DENY,
            filesystem_policy=FilesystemPolicy.READ_ONLY_WORKSPACE,
            requested_isolation=IsolationLevel.STRICT,
            resource_limits=ResourceLimits(
                cpu_seconds=max(int(self.timeout_seconds) + 1, 2),
                process_count=64,
            ),
            arguments_hash="0" * 64,
            allow_degraded=allow_degraded,
        )
        exec_result = self.sandbox.execute(request)
        if exec_result.timed_out:
            return OptimizationEvaluation(
                verdict=OptimizationVerdict.TIMEOUT,
                score=0.0,
                error_summary=f"Solver execution timed out after {self.timeout_seconds}s.",
            )
        if exec_result.output_truncated or exec_result.return_code != 0:
            return OptimizationEvaluation(
                verdict=OptimizationVerdict.ERROR,
                score=0.0,
                error_summary=(
                    f"Oracle worker failed (rc={exec_result.return_code}, "
                    f"truncated={exec_result.output_truncated}): {exec_result.stderr.strip()}"
                ),
            )
        try:
            worker_data = json.loads(exec_result.stdout)
        except json.JSONDecodeError as exc:
            return OptimizationEvaluation(
                verdict=OptimizationVerdict.ERROR,
                score=0.0,
                error_summary=f"Invalid JSON from oracle worker: {exc}",
            )

        if worker_data.get("load_error"):
            return OptimizationEvaluation(
                verdict=OptimizationVerdict.ERROR,
                score=0.0,
                error_summary=str(worker_data["load_error"]),
            )

        results_by_id = {
            str(item["instance_id"]): item for item in worker_data.get("results", [])
        }
        profiles: list[InstanceProfile] = []
        gains_pct: list[float] = []
        latencies_ms: list[float] = []
        all_feasible = True

        for instance in instances:
            instance_id = str(instance["instance_id"])
            item = results_by_id.get(instance_id)
            if item is None:
                all_feasible = False
                profiles.append(
                    InstanceProfile(
                        instance_id=instance_id,
                        feasible=False,
                        violation_reason="missing result from worker",
                    )
                )
                continue

            runtime_ms = float(item.get("runtime_ms", 0.0))
            latencies_ms.append(runtime_ms)
            if not item.get("ok"):
                all_feasible = False
                profiles.append(
                    InstanceProfile(
                        instance_id=instance_id,
                        feasible=False,
                        runtime_ms=runtime_ms,
                        violation_reason=str(item.get("error") or "solver exception"),
                    )
                )
                continue

            feasible, makespan, reason = verify_jssp_schedule(instance, item.get("solution"))
            if not feasible or makespan is None:
                all_feasible = False
                profiles.append(
                    InstanceProfile(
                        instance_id=instance_id,
                        feasible=False,
                        runtime_ms=runtime_ms,
                        violation_reason=reason or "infeasible schedule",
                    )
                )
                continue

            baseline_ms = (
                int(baseline_makespans[instance_id])
                if baseline_makespans and instance_id in baseline_makespans
                else makespan
            )
            gain_pct = (
                ((baseline_ms - makespan) / baseline_ms) * 100.0
                if baseline_ms > 0
                else 0.0
            )
            gains_pct.append(gain_pct)
            profiles.append(
                InstanceProfile(
                    instance_id=instance_id,
                    feasible=True,
                    baseline_makespan=baseline_ms,
                    candidate_makespan=makespan,
                    makespan_gain_pct=round(gain_pct, 4),
                    runtime_ms=runtime_ms,
                )
            )

        if not all_feasible:
            reasons = [
                f"{p.instance_id}: {p.violation_reason}"
                for p in profiles
                if not p.feasible
            ]
            mean_latency = (
                round(sum(latencies_ms) / len(latencies_ms), 4) if latencies_ms else 0.0
            )
            return OptimizationEvaluation(
                verdict=OptimizationVerdict.INVALID_SOLUTION,
                score=0.0,
                mean_makespan_gain_pct=0.0,
                mean_latency_ms=mean_latency,
                instance_profiles=tuple(profiles),
                error_summary="; ".join(reasons[:5]),
            )

        score, mean_gain_pct, mean_latency_ms = compute_optimization_score(
            gains_pct=gains_pct,
            latencies_ms=latencies_ms,
        )
        return OptimizationEvaluation(
            verdict=OptimizationVerdict.VALID,
            score=score,
            mean_makespan_gain_pct=mean_gain_pct,
            mean_latency_ms=mean_latency_ms,
            instance_profiles=tuple(profiles),
        )
