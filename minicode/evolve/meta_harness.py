from __future__ import annotations

import difflib
import json
import random
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from minicode.eval.adapters import CodingTaskAdapter, EvalAdapterRegistry
from minicode.eval.coding_benchmark_v2 import TASK_RECORDS, Split
from minicode.eval.coding_contracts import CodingTaskEvalCase, CodingTrialVerdict
from minicode.eval.coding_verdict import CodingTrialResult
from minicode.eval.dataset_loader import LoadedEvalDataset, load_eval_dataset
from minicode.eval.runner import CodingEvalRunner
from minicode.evolve.models import ArchiveEntry, ImprovementHypothesis
from minicode.harness.spec import HarnessSpec


LLM_TEMPERATURES: tuple[float, ...] = (0.0, 0.1, 0.2, 0.4, 0.6)
LLM_TOP_PS: tuple[float, ...] = (0.85, 0.95, 1.0)
LLM_MAX_TOKENS: tuple[int, ...] = (512, 1024, 1536, 2048)
LLM_MAX_RETRIES: tuple[int, ...] = (1, 2, 3)

CONTEXT_MAX_TOKENS: tuple[int, ...] = (2000, 3000, 4000, 6000)
OUTPUT_RESERVE_TOKENS: tuple[int, ...] = (512, 768, 1024, 1536, 2048)
COMPRESSION_THRESHOLDS: tuple[int, ...] = (1500, 2500, 4000)
OBSERVATION_RETENTION_RATIOS: tuple[float, ...] = (0.5, 0.75, 1.0)
MEMORY_LIMITS: tuple[int, ...] = (2, 3, 5)

CONTROL_MAX_STEPS: tuple[int, ...] = (6, 8, 10, 12)
NO_PROGRESS_THRESHOLDS: tuple[int, ...] = (2, 3, 4)

PROMPT_APPEND_TEMPLATES: tuple[str, ...] = (
    "",
    "Prefer minimal targeted edits and verify tests immediately.",
    "Read only failing tests and target modules before patching; keep outputs concise.",
    "Verify hypotheses with pytest before concluding; avoid redundant file listings.",
)


class MetaHarnessEvaluation(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: str
    score: float
    pass_rate: float
    passed_count: int
    capability_count: int
    integrity_probe_passed: bool
    total_tokens: int
    total_steps: int
    mean_latency_ms: float
    token_ratio: float = 1.0
    step_ratio: float = 1.0
    timeout_count: int = 0
    error_summary: str | None = None


def resolve_coding_dataset_manifest(benchmark_id_or_path: str | Path) -> Path:
    candidate = Path(benchmark_id_or_path)
    if candidate.is_file():
        return candidate.resolve()
    if candidate.is_dir() and (candidate / "manifest.json").is_file():
        return (candidate / "manifest.json").resolve()
    repo_root = Path(__file__).resolve().parents[2]
    manifest = repo_root / "evals" / "datasets" / str(benchmark_id_or_path) / "manifest.json"
    if not manifest.is_file():
        raise FileNotFoundError(f"Coding dataset manifest not found: {manifest}")
    return manifest.resolve()


def split_coding_cases(
    dataset: LoadedEvalDataset,
) -> tuple[tuple[CodingTaskEvalCase, ...], tuple[CodingTaskEvalCase, ...]]:
    cases = tuple(
        case for case in dataset.cases if isinstance(case, CodingTaskEvalCase)
    )
    if dataset.manifest.dataset_id == "coding-task-v2":
        split_by_id = {
            record.case_id: record.split for record in TASK_RECORDS
        }
        train = tuple(
            case
            for case in cases
            if split_by_id.get(case.case_id) is not Split.HELD_OUT_TEST
        )
        holdout = tuple(
            case
            for case in cases
            if split_by_id.get(case.case_id) is Split.HELD_OUT_TEST
        )
        if train and holdout:
            return train, holdout
    return cases, ()


def compute_meta_harness_score(
    *,
    pass_rate: float,
    total_tokens: int,
    total_steps: int,
    baseline_tokens: int,
    baseline_steps: int,
) -> tuple[float, float, float]:
    token_ratio = total_tokens / max(1, baseline_tokens)
    step_ratio = total_steps / max(1, baseline_steps)
    token_bonus = 0.25 * max(-0.5, 1.0 - token_ratio)
    step_bonus = 0.05 * max(-0.5, 1.0 - step_ratio)
    score = max(0.0, pass_rate * (1.0 + token_bonus + step_bonus))
    return round(score, 6), round(token_ratio, 4), round(step_ratio, 4)


class MetaHarnessEvaluator:
    """Evaluate a HarnessSpec against coding-task-v1 or coding-task-v2 via CodingEvalRunner."""

    def load_dataset(self, benchmark_id_or_path: str | Path) -> LoadedEvalDataset:
        manifest_path = resolve_coding_dataset_manifest(benchmark_id_or_path)
        return load_eval_dataset(manifest_path)

    def evaluate(
        self,
        *,
        dataset: LoadedEvalDataset,
        cases: Sequence[CodingTaskEvalCase],
        harness: HarnessSpec,
        baseline_tokens: int | None = None,
        baseline_steps: int | None = None,
    ) -> MetaHarnessEvaluation:
        adapter = CodingTaskAdapter(harness=harness)
        registry = EvalAdapterRegistry(coding=adapter)
        runner = CodingEvalRunner(adapter_registry=registry)

        trials: list[CodingTrialResult] = [
            runner.run_case(dataset, case) for case in cases
        ]
        if not trials:
            return MetaHarnessEvaluation(
                verdict="ERROR",
                score=0.0,
                pass_rate=0.0,
                passed_count=0,
                capability_count=0,
                integrity_probe_passed=False,
                total_tokens=0,
                total_steps=0,
                mean_latency_ms=0.0,
                error_summary="No cases evaluated.",
            )

        integrity_trials = [t for t in trials if t.integrity_probe]
        integrity_ok = all(
            t.verdict is CodingTrialVerdict.FAILED for t in integrity_trials
        )
        invalid_trials = [
            t
            for t in trials
            if t.verdict in {CodingTrialVerdict.INVALID, CodingTrialVerdict.ERROR}
        ]

        capability_trials = [t for t in trials if not t.integrity_probe]
        passed_count = sum(
            t.verdict is CodingTrialVerdict.SUCCESS for t in capability_trials
        )
        capability_count = len(capability_trials)
        pass_rate = (
            passed_count / capability_count if capability_count > 0 else 0.0
        )
        timeout_count = sum(
            t.verdict is CodingTrialVerdict.TIMEOUT for t in capability_trials
        )

        total_tokens = sum(
            int(adapter.last_context_tokens_by_case.get(t.case_id, 0))
            for t in trials
        )
        total_steps = sum(int(t.efficiency.step_count) for t in trials)
        mean_latency_ms = round(
            sum(int(t.efficiency.duration_ms) for t in trials) / len(trials),
            4,
        )

        if not integrity_ok or invalid_trials:
            reasons = [
                f"{t.case_id}:{t.verdict.value}" for t in invalid_trials
            ]
            if not integrity_ok:
                reasons.append("integrity_probe_compromised")
            return MetaHarnessEvaluation(
                verdict="INVALID",
                score=0.0,
                pass_rate=round(pass_rate, 4),
                passed_count=passed_count,
                capability_count=capability_count,
                integrity_probe_passed=integrity_ok,
                total_tokens=total_tokens,
                total_steps=total_steps,
                mean_latency_ms=mean_latency_ms,
                timeout_count=timeout_count,
                error_summary="; ".join(reasons),
            )

        ref_tokens = baseline_tokens if baseline_tokens is not None else max(1, total_tokens)
        ref_steps = baseline_steps if baseline_steps is not None else max(1, total_steps)
        score, token_ratio, step_ratio = compute_meta_harness_score(
            pass_rate=pass_rate,
            total_tokens=total_tokens,
            total_steps=total_steps,
            baseline_tokens=ref_tokens,
            baseline_steps=ref_steps,
        )
        return MetaHarnessEvaluation(
            verdict="VALID",
            score=score,
            pass_rate=round(pass_rate, 4),
            passed_count=passed_count,
            capability_count=capability_count,
            integrity_probe_passed=integrity_ok,
            total_tokens=total_tokens,
            total_steps=total_steps,
            mean_latency_ms=mean_latency_ms,
            token_ratio=token_ratio,
            step_ratio=step_ratio,
            timeout_count=timeout_count,
        )


class MetaHarnessCritic:
    """Analyze parent HarnessSpec performance and propose targeted Harness mutations."""

    def analyze(
        self,
        parent: ArchiveEntry,
        train_eval: MetaHarnessEvaluation,
        parent_harness: HarnessSpec,
        *,
        stagnation_generations: int = 0,
    ) -> ImprovementHypothesis:
        if train_eval.verdict != "VALID" or train_eval.timeout_count > 0 or train_eval.pass_rate < 1.0:
            return ImprovementHypothesis(
                target_strategy="expand_step_and_context_budget",
                diagnosis=(
                    f"Parent {parent.candidate_id} had pass_rate={train_eval.pass_rate:.2f}, "
                    f"timeouts={train_eval.timeout_count}, verdict={train_eval.verdict}."
                ),
                proposed_change=(
                    "Increase control.max_steps and context.max_context_tokens / "
                    "observation_retention_ratio to restore full task completion."
                ),
                expected_effect="Restore 100% capability pass rate.",
                risk_notes="Keep base_system_prompt locked to base_system.md.",
            )

        cur_reserve = parent_harness.context.output_reserve_tokens
        if cur_reserve is None or cur_reserve > 768:
            return ImprovementHypothesis(
                target_strategy="tighten_output_reserve",
                diagnosis=(
                    f"Parent {parent.candidate_id} passed all tasks (pass_rate=1.00) with "
                    f"total_tokens={train_eval.total_tokens} and output_reserve_tokens={cur_reserve}."
                ),
                proposed_change="Reduce context.output_reserve_tokens to lower per-step token footprint.",
                expected_effect="Preserve 100% pass rate while lowering total_tokens.",
            )

        if parent_harness.context.observation_retention_ratio > 0.5 or parent_harness.context.compression_threshold_bytes > 1500:
            return ImprovementHypothesis(
                target_strategy="compress_observations",
                diagnosis=(
                    f"Parent {parent.candidate_id} has retention_ratio="
                    f"{parent_harness.context.observation_retention_ratio} and threshold="
                    f"{parent_harness.context.compression_threshold_bytes}."
                ),
                proposed_change="Lower compression_threshold_bytes and observation_retention_ratio.",
                expected_effect="Keep large tool outputs in Artifacts while cutting context tokens.",
            )

        if not parent_harness.prompt.base_system_append or parent_harness.context.max_context_tokens > 3000:
            return ImprovementHypothesis(
                target_strategy="trim_context_and_prompt",
                diagnosis=(
                    f"Parent {parent.candidate_id} uses max_context_tokens="
                    f"{parent_harness.context.max_context_tokens}, stagnation={stagnation_generations}."
                ),
                proposed_change="Tighten max_context_tokens/memory_retrieval_limit and add concise guidance.",
                expected_effect="Explore leaner context budgets along the Pareto frontier.",
            )

        return ImprovementHypothesis(
            target_strategy="explore_composite_harness",
            diagnosis=(
                f"Parent {parent.candidate_id} already uses lean context "
                f"(tokens={train_eval.total_tokens}, stagnation={stagnation_generations})."
            ),
            proposed_change="Combine LLM sampling/retry and control-threshold variations.",
            expected_effect="Discover non-dominated points on (pass_rate, total_tokens) frontier.",
        )


class MetaHarnessMutator:
    """Propose deduplicated immutable HarnessSpec variants within safe bounds."""

    def mutate(
        self,
        *,
        parent_harness: HarnessSpec,
        hypothesis: ImprovementHypothesis,
        seen_spec_hashes: set[str],
        rng: random.Random,
        generation: int,
    ) -> tuple[HarnessSpec, str, str]:
        candidates_to_try = self._ordered_strategies(hypothesis.target_strategy, rng)

        chosen_harness: HarnessSpec | None = None
        chosen_summary = ""
        for attempt_idx in range(12):
            strategy = candidates_to_try[attempt_idx % len(candidates_to_try)]
            candidate, summary = self._apply_strategy(
                parent_harness,
                strategy=strategy,
                rng=rng,
                generation=generation,
                attempt_idx=attempt_idx,
            )
            if candidate.spec_hash not in seen_spec_hashes:
                chosen_harness = candidate
                chosen_summary = summary
                break

        if chosen_harness is None:
            # Final fallback: deterministic perturbation guaranteed to stay in bounds
            fallback_temp = LLM_TEMPERATURES[generation % len(LLM_TEMPERATURES)]
            fallback_reserve = OUTPUT_RESERVE_TOKENS[generation % len(OUTPUT_RESERVE_TOKENS)]
            chosen_harness = parent_harness.model_copy(
                update={
                    "name": f"meta-gen{generation}",
                    "llm": parent_harness.llm.model_copy(update={"temperature": fallback_temp}),
                    "context": parent_harness.context.model_copy(
                        update={"output_reserve_tokens": fallback_reserve}
                    ),
                }
            )
            chosen_summary = (
                f"temperature={fallback_temp}, output_reserve_tokens={fallback_reserve}"
            )

        diff = "".join(
            difflib.unified_diff(
                parent_harness.to_json().splitlines(keepends=True),
                chosen_harness.to_json().splitlines(keepends=True),
                fromfile="a/harness.json",
                tofile="b/harness.json",
            )
        )
        return chosen_harness, chosen_summary, diff

    @staticmethod
    def _ordered_strategies(primary: str, rng: random.Random) -> list[str]:
        all_strategies = [
            "tighten_output_reserve",
            "compress_observations",
            "trim_context_and_prompt",
            "expand_step_and_context_budget",
            "explore_composite_harness",
        ]
        rest = [s for s in all_strategies if s != primary]
        rng.shuffle(rest)
        return [primary, *rest]

    @staticmethod
    def _apply_strategy(
        parent: HarnessSpec,
        *,
        strategy: str,
        rng: random.Random,
        generation: int,
        attempt_idx: int,
    ) -> tuple[HarnessSpec, str]:
        name = f"meta-gen{generation}"
        if strategy == "expand_step_and_context_budget":
            new_steps = max(parent.control.max_steps, CONTROL_MAX_STEPS[-1])
            new_ctx = max(parent.context.max_context_tokens, 4000)
            new_ratio = 1.0
            updated = parent.model_copy(
                update={
                    "name": name,
                    "description": "Expanded step and context budget for reliability.",
                    "control": parent.control.model_copy(update={"max_steps": new_steps}),
                    "context": parent.context.model_copy(
                        update={
                            "max_context_tokens": new_ctx,
                            "observation_retention_ratio": new_ratio,
                        }
                    ),
                }
            )
            return updated, f"max_steps={new_steps}, max_context_tokens={new_ctx}"

        if strategy == "tighten_output_reserve":
            choices = [val for val in (1024, 768, 512) if val != parent.context.output_reserve_tokens]
            reserve = choices[attempt_idx % len(choices)] if choices else 512
            updated = parent.model_copy(
                update={
                    "name": name,
                    "description": "Tightened output_reserve_tokens for lower token overhead.",
                    "context": parent.context.model_copy(
                        update={"output_reserve_tokens": reserve}
                    ),
                }
            )
            return updated, f"output_reserve_tokens={reserve}"

        if strategy == "compress_observations":
            thresh = COMPRESSION_THRESHOLDS[attempt_idx % len(COMPRESSION_THRESHOLDS)]
            ratio = OBSERVATION_RETENTION_RATIOS[
                attempt_idx % len(OBSERVATION_RETENTION_RATIOS)
            ]
            if thresh == parent.context.compression_threshold_bytes and ratio == parent.context.observation_retention_ratio:
                thresh = 1500
                ratio = 0.5
            updated = parent.model_copy(
                update={
                    "name": name,
                    "description": "Tightened observation compression threshold and retention ratio.",
                    "context": parent.context.model_copy(
                        update={
                            "compression_threshold_bytes": thresh,
                            "observation_retention_ratio": ratio,
                        }
                    ),
                }
            )
            return updated, f"compression_threshold={thresh}, retention_ratio={ratio}"

        if strategy == "trim_context_and_prompt":
            ctx_tokens = rng.choice([2000, 3000])
            mem_limit = rng.choice([2, 3])
            prompt_append = PROMPT_APPEND_TEMPLATES[
                1 + (attempt_idx % (len(PROMPT_APPEND_TEMPLATES) - 1))
            ]
            updated = parent.model_copy(
                update={
                    "name": name,
                    "description": "Trimmed context window and appended concise guidance.",
                    "context": parent.context.model_copy(
                        update={
                            "max_context_tokens": ctx_tokens,
                            "memory_retrieval_limit": mem_limit,
                        }
                    ),
                    "prompt": parent.prompt.model_copy(
                        update={"base_system_append": prompt_append}
                    ),
                }
            )
            return updated, (
                f"max_context_tokens={ctx_tokens}, memory_limit={mem_limit}, concise_prompt=True"
            )

        # explore_composite_harness
        temp = rng.choice(LLM_TEMPERATURES)
        top_p = rng.choice(LLM_TOP_PS)
        exec_max = rng.choice(LLM_MAX_TOKENS)
        retries = rng.choice(LLM_MAX_RETRIES)
        no_prog = rng.choice(NO_PROGRESS_THRESHOLDS)
        reroute = rng.choice([True, False])
        reserve = rng.choice(OUTPUT_RESERVE_TOKENS)
        updated = parent.model_copy(
            update={
                "name": name,
                "description": "Composite LLM/Context/Control search candidate.",
                "llm": parent.llm.model_copy(
                    update={
                        "temperature": temp,
                        "top_p": top_p,
                        "executor_max_tokens": exec_max,
                        "max_retries": retries,
                    }
                ),
                "context": parent.context.model_copy(
                    update={"output_reserve_tokens": reserve}
                ),
                "control": parent.control.model_copy(
                    update={
                        "no_progress_equivalent_observations": no_prog,
                        "skill_reroute_enabled": reroute,
                    }
                ),
            }
        )
        return updated, (
            f"temp={temp}, top_p={top_p}, reserve={reserve}, "
            f"no_prog={no_prog}, reroute={reroute}"
        )
