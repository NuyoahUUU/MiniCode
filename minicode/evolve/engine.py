from __future__ import annotations

import hashlib
import json
import random
import tempfile
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from minicode.eval.coding_fixtures import WorkspaceSnapshot
from minicode.eval.optimization_oracle import (
    LoadedOptimizationBenchmark,
    OptimizationEvaluation,
    OptimizationOracle,
    OptimizationVerdict,
    load_optimization_benchmark,
)
from minicode.evolve.archive import EvolutionArchive
from minicode.evolve.critic import CriticAgent
from minicode.evolve.models import (
    ArchiveEntry,
    EvolutionConfig,
    EvolutionRunSummary,
    ImprovementHypothesis,
)
from minicode.evolve.mutator import MutatorAgent, OfflineEvolutionLLM
from minicode.evolve.meta_harness import (
    MetaHarnessCritic,
    MetaHarnessEvaluation,
    MetaHarnessEvaluator,
    MetaHarnessMutator,
    split_coding_cases,
)
from minicode.evolve.selector import ParentSelector
from minicode.harness.spec import HarnessSpec, default_harness, save_harness_spec
from minicode.llm.config import LLMSettings
from minicode.llm.factory import create_llm
from minicode.memory.store import SQLiteStore
from minicode.runtime.budget import BudgetExhausted, TrialBudget, budget_scope
from minicode.runtime.evidence import ExecutionEvidenceSnapshot
from minicode.runtime.experiment_budget import (
    ExperimentBudgetLedger,
    PriceSnapshot,
    RequestBound,
)
from minicode.runtime.model_resources import ModelResourceBudget, model_resource_scope


class EvolutionEngine:
    """Multi-generation self-evolution loop backed by Oracle, Archive, and ExperimentBudgetLedger."""

    def __init__(
        self,
        *,
        oracle: OptimizationOracle | None = None,
        selector: ParentSelector | None = None,
        critic: CriticAgent | None = None,
        mutator: MutatorAgent | None = None,
    ) -> None:
        self.oracle = oracle or OptimizationOracle()
        self.selector = selector or ParentSelector()
        self.critic = critic or CriticAgent()
        self.mutator = mutator or MutatorAgent()

    def run(self, config: EvolutionConfig) -> EvolutionRunSummary:
        if config.mode == "meta-harness":
            return self._run_meta_harness(config)
        workspace = config.workspace.expanduser().resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        store = SQLiteStore(workspace)
        store.initialize()
        archive = EvolutionArchive(store.evolution_archive_persistence)

        benchmark = load_optimization_benchmark(config.benchmark_id)
        run_id = f"evolve_{uuid.uuid4().hex[:12]}"
        rng = random.Random(config.seed)
        llm_settings = LLMSettings.load(workspace)
        use_offline = config.offline or (not llm_settings.enabled)

        effective_harness = config.harness if config.harness is not None else default_harness()
        price_snapshot = self._price_snapshot(llm_settings, offline=use_offline)
        ledger_path = workspace / ".minicode" / "evolve_budgets" / f"{run_id}.db"
        ledger = ExperimentBudgetLedger(
            ledger_path,
            experiment_id=run_id,
            max_tokens=config.max_tokens,
            max_cost=str(config.budget_usd),
            max_model_calls=config.max_model_calls,
            timeout_seconds=config.timeout_seconds,
            price=price_snapshot,
        )

        # Evaluate starter baseline on both train & holdout sets.
        train_baselines, holdout_baselines, base_train_eval, base_holdout_eval = (
            self.oracle.evaluate_baseline(benchmark)
        )
        seed_candidate_id = f"{run_id}_gen0_seed"
        code_by_id: dict[str, str] = {seed_candidate_id: benchmark.starter_solver}
        train_eval_by_id: dict[str, OptimizationEvaluation] = {
            seed_candidate_id: base_train_eval
        }
        holdout_eval_by_id: dict[str, OptimizationEvaluation] = {
            seed_candidate_id: base_holdout_eval
        }
        evidence_by_id: dict[str, ExecutionEvidenceSnapshot | None] = {
            seed_candidate_id: None
        }

        archive.record(
            ArchiveEntry(
                candidate_id=seed_candidate_id,
                run_id=run_id,
                parent_id=None,
                generation=0,
                benchmark_id=benchmark.dataset_id,
                mode=config.mode,
                code_diff="",
                code_sha256=_sha256_text(benchmark.starter_solver),
                harness_spec_hash=effective_harness.spec_hash,
                train_score=base_train_eval.score,
                holdout_score=base_holdout_eval.score,
                latency_ms=base_train_eval.mean_latency_ms,
                token_cost="0",
                total_tokens=0,
                verdict=base_train_eval.verdict.value,
                trace_ref="baseline",
                hypothesis_json="{}",
                metrics_json=json.dumps(
                    {
                        "train_gain_pct": base_train_eval.mean_makespan_gain_pct,
                        "holdout_gain_pct": base_holdout_eval.mean_makespan_gain_pct,
                    },
                    sort_keys=True,
                ),
                created_at=_utc_now(),
            )
        )

        best_frontier_signature = self._frontier_signature(
            self.selector.pareto_frontier(archive.list_entries(run_id=run_id))
        )
        stagnation_counter = 0
        temperature_escalations = 0
        generations_completed = 0
        stopped_reason = "completed"
        early_stopped = False
        budget_exhausted = False

        for gen in range(1, config.generations + 1):
            candidate_id = f"{run_id}_gen{gen}"
            try:
                ledger.check()
                ledger.start_trial(
                    candidate_id,
                    arm="ON",
                    max_tokens=config.max_tokens,
                    max_model_calls=max(effective_harness.control.max_steps, 4),
                )
            except BudgetExhausted as exc:
                budget_exhausted = True
                stopped_reason = exc.reason
                break

            entries = archive.list_entries(run_id=run_id)
            parent = self.selector.select(
                entries,
                rng=rng,
                elite_ratio=config.elite_ratio,
                pareto_ratio=config.pareto_ratio,
            )
            parent_code = code_by_id[parent.candidate_id]
            parent_train_eval = train_eval_by_id[parent.candidate_id]
            parent_evidence = evidence_by_id.get(parent.candidate_id)

            hypothesis = self.critic.analyze(
                parent,
                parent_train_eval,
                parent_evidence,
                parent_code=parent_code,
                stagnation_generations=stagnation_counter,
            )

            # Check stagnation escalation BEFORE executing mutation for this generation
            if stagnation_counter >= config.stagnation_patience:
                if temperature_escalations < config.max_stagnation_escalations:
                    base_temp = (
                        effective_harness.llm.temperature
                        if effective_harness.llm.temperature is not None
                        else 0.0
                    )
                    new_temp = min(
                        config.max_temperature,
                        round(base_temp + config.stagnation_temp_step, 4),
                    )
                    effective_harness = self._escalate_harness_temperature(
                        effective_harness,
                        new_temp,
                    )
                    temperature_escalations += 1
                    stagnation_counter = 0
                else:
                    early_stopped = True
                    stopped_reason = "early_stopped_no_pareto_improvement"
                    ledger.finish_trial(candidate_id, status="CANCELLED")
                    break

            live_max_output_tokens = (
                effective_harness.llm.executor_max_tokens
                if effective_harness.llm.executor_max_tokens is not None
                else (
                    llm_settings.max_tokens
                    if use_offline
                    else max(llm_settings.max_tokens, 8192)
                )
            )
            effective_llm_settings = (
                llm_settings
                if use_offline or llm_settings.max_tokens == live_max_output_tokens
                else llm_settings.model_copy(update={"max_tokens": live_max_output_tokens})
            )
            llm_override = (
                OfflineEvolutionLLM(
                    target_strategy=hypothesis.target_strategy,
                    parent_code=parent_code,
                    generation=gen,
                )
                if use_offline
                else create_llm(
                    effective_llm_settings,
                    llm_policy=effective_harness.llm,
                    session_id=candidate_id,
                )
            )

            trial_budget = TrialBudget(
                max_model_calls=max(effective_harness.control.max_steps * 2, 8),
                max_wall_time_seconds=min(config.timeout_seconds, 240.0),
                max_tokens=config.max_tokens,
            )
            resource_budget = ModelResourceBudget(
                ledger,
                candidate_id,
                request_input_bound=max(32768, len(parent_code) * 4 + 16384),
                max_output_tokens=live_max_output_tokens,
                bound_source="evolution_engine",
                bound_verified=True,
                force_temperature=None,
            )

            trace_dest = (
                workspace / ".minicode" / "evolve_traces" / f"{candidate_id}.jsonl"
            )
            try:
                with budget_scope(trial_budget), model_resource_scope(resource_budget):
                    outcome = self.mutator.mutate_and_evaluate(
                        benchmark=benchmark,
                        parent_code=parent_code,
                        hypothesis=hypothesis,
                        harness=effective_harness,
                        evaluate_fn=lambda ws, snap: self.oracle.evaluate_workspace(
                            ws,
                            benchmark.train_instances,
                            baseline_makespans=train_baselines,
                            baseline_snapshot=snap,
                            allowed_editable_files=benchmark.allowed_editable_files,
                        ),
                        llm_override=llm_override,
                        generation=gen,
                        persistent_trace_path=trace_dest,
                        parent_train_eval=parent_train_eval,
                    )
                    if not ledger.trial_requests(candidate_id):
                        self._charge_offline_usage(
                            ledger=ledger,
                            trial_id=candidate_id,
                            generation=gen,
                            prompt_tokens=max(64, outcome.prompt_chars // 4),
                            completion_tokens=max(32, outcome.completion_chars // 4),
                        )
            except BudgetExhausted as exc:
                ledger.finish_trial(candidate_id, status="BUDGET_EXHAUSTED")
                budget_exhausted = True
                stopped_reason = exc.reason
                break

            ledger.finish_trial(candidate_id, status="COMPLETED")
            trial_snap = ledger.trial_snapshot(candidate_id)

            terminal_reason = (
                outcome.evidence_snapshot.run.terminal_reason
                if outcome.evidence_snapshot is not None
                else None
            )
            no_code_change_failure = (
                not outcome.code_diff.strip()
            ) and (not outcome.agent_success)
            if no_code_change_failure:
                recorded_train_eval = OptimizationEvaluation(
                    verdict=OptimizationVerdict.ERROR,
                    score=0.0,
                    mean_makespan_gain_pct=0.0,
                    mean_latency_ms=outcome.train_evaluation.mean_latency_ms,
                    instance_profiles=(),
                    error_summary=(
                        "mutation_failed_without_code_change:"
                        + (terminal_reason or "unknown")
                    ),
                )
            else:
                recorded_train_eval = outcome.train_evaluation

            holdout_eval: OptimizationEvaluation | None = None
            if no_code_change_failure:
                holdout_eval = None
            elif outcome.code_sha256 == parent.code_sha256:
                holdout_eval = holdout_eval_by_id.get(parent.candidate_id)
            elif recorded_train_eval.verdict is OptimizationVerdict.VALID:
                holdout_eval = self._evaluate_holdout(
                    benchmark=benchmark,
                    solver_code=outcome.mutated_code,
                    holdout_baselines=holdout_baselines,
                )

            code_by_id[candidate_id] = outcome.mutated_code
            train_eval_by_id[candidate_id] = recorded_train_eval
            if holdout_eval is not None:
                holdout_eval_by_id[candidate_id] = holdout_eval
            evidence_by_id[candidate_id] = outcome.evidence_snapshot

            archive.record(
                ArchiveEntry(
                    candidate_id=candidate_id,
                    run_id=run_id,
                    parent_id=parent.candidate_id,
                    generation=gen,
                    benchmark_id=benchmark.dataset_id,
                    mode=config.mode,
                    code_diff=outcome.code_diff,
                    code_sha256=outcome.code_sha256,
                    harness_spec_hash=effective_harness.spec_hash,
                    train_score=recorded_train_eval.score,
                    holdout_score=(
                        holdout_eval.score if holdout_eval is not None else None
                    ),
                    latency_ms=recorded_train_eval.mean_latency_ms,
                    token_cost=str(trial_snap["reported_usage_cost"]),
                    total_tokens=int(trial_snap["reported_tokens"]),
                    verdict=recorded_train_eval.verdict.value,
                    trace_ref=outcome.trace_path,
                    hypothesis_json=json.dumps(
                        hypothesis.model_dump(mode="json"),
                        sort_keys=True,
                        ensure_ascii=False,
                    ),
                    metrics_json=json.dumps(
                        {
                            "train_gain_pct": recorded_train_eval.mean_makespan_gain_pct,
                            "holdout_gain_pct": (
                                holdout_eval.mean_makespan_gain_pct
                                if holdout_eval is not None
                                else None
                            ),
                            "temperature": effective_harness.llm.temperature,
                            "agent_success": outcome.agent_success,
                            "agent_terminal_reason": terminal_reason,
                            "no_code_change": not outcome.code_diff.strip(),
                        },
                        sort_keys=True,
                    ),
                    created_at=_utc_now(),
                )
            )
            generations_completed = gen

            new_frontier = self.selector.pareto_frontier(
                archive.list_entries(run_id=run_id)
            )
            new_signature = self._frontier_signature(new_frontier)
            if new_signature != best_frontier_signature:
                best_frontier_signature = new_signature
                stagnation_counter = 0
            else:
                stagnation_counter += 1

        all_entries = archive.list_entries(run_id=run_id)
        best = archive.best_entry(run_id)
        assert best is not None
        best_train_eval = train_eval_by_id[best.candidate_id]
        best_holdout_eval = holdout_eval_by_id.get(best.candidate_id)
        frontier = self.selector.pareto_frontier(all_entries)
        ledger_snap = ledger.snapshot()

        return EvolutionRunSummary(
            run_id=run_id,
            benchmark_id=benchmark.dataset_id,
            mode=config.mode,
            generations_completed=generations_completed,
            total_candidates=len(all_entries),
            baseline_train_score=base_train_eval.score,
            baseline_holdout_score=base_holdout_eval.score,
            best_candidate_id=best.candidate_id,
            best_train_score=best.train_score,
            best_holdout_score=best.holdout_score,
            best_train_makespan_gain_pct=best_train_eval.mean_makespan_gain_pct,
            best_holdout_makespan_gain_pct=(
                best_holdout_eval.mean_makespan_gain_pct
                if best_holdout_eval is not None
                else None
            ),
            best_harness_spec_hash=best.harness_spec_hash,
            pareto_candidate_ids=tuple(item.candidate_id for item in frontier),
            total_token_cost=str(ledger_snap["reported_usage_cost"]),
            total_tokens=int(ledger_snap["reported_tokens"]),
            stopped_reason=stopped_reason,
            early_stopped=early_stopped,
            budget_exhausted=budget_exhausted,
            temperature_escalations=temperature_escalations,
        )

    def _run_meta_harness(self, config: EvolutionConfig) -> EvolutionRunSummary:
        workspace = config.workspace.expanduser().resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        store = SQLiteStore(workspace)
        store.initialize()
        archive = EvolutionArchive(store.evolution_archive_persistence)

        meta_evaluator = MetaHarnessEvaluator()
        meta_critic = MetaHarnessCritic()
        meta_mutator = MetaHarnessMutator()
        dataset = meta_evaluator.load_dataset(config.benchmark_id)
        train_cases, holdout_cases = split_coding_cases(dataset)

        run_id = f"evolve_{uuid.uuid4().hex[:12]}"
        rng = random.Random(config.seed)
        llm_settings = LLMSettings.load(workspace)
        use_offline = config.offline or (not llm_settings.enabled)
        effective_harness = config.harness if config.harness is not None else default_harness()

        harnesses_dir = workspace / ".minicode" / "evolve_harnesses" / run_id
        harnesses_dir.mkdir(parents=True, exist_ok=True)
        ledger_path = workspace / ".minicode" / "evolve_budgets" / f"{run_id}.db"
        ledger = ExperimentBudgetLedger(
            ledger_path,
            experiment_id=run_id,
            max_tokens=config.max_tokens,
            max_cost=str(config.budget_usd),
            max_model_calls=config.max_model_calls,
            timeout_seconds=config.timeout_seconds,
            price=self._price_snapshot(llm_settings, offline=use_offline),
        )

        # Gen 0 Baseline evaluation
        seed_candidate_id = f"{run_id}_gen0_seed"
        seed_harness_path = save_harness_spec(
            effective_harness,
            harnesses_dir / f"{seed_candidate_id}.json",
        )
        base_train_eval = meta_evaluator.evaluate(
            dataset=dataset,
            cases=train_cases,
            harness=effective_harness,
        )
        base_holdout_eval = (
            meta_evaluator.evaluate(
                dataset=dataset,
                cases=holdout_cases,
                harness=effective_harness,
            )
            if holdout_cases
            else None
        )
        baseline_tokens = max(1, base_train_eval.total_tokens)
        baseline_steps = max(1, base_train_eval.total_steps)
        baseline_holdout_tokens = (
            max(1, base_holdout_eval.total_tokens) if base_holdout_eval is not None else 1
        )
        baseline_holdout_steps = (
            max(1, base_holdout_eval.total_steps) if base_holdout_eval is not None else 1
        )

        harness_by_id: dict[str, HarnessSpec] = {seed_candidate_id: effective_harness}
        harness_path_by_id: dict[str, Path] = {seed_candidate_id: seed_harness_path}
        train_eval_by_id: dict[str, MetaHarnessEvaluation] = {
            seed_candidate_id: base_train_eval
        }
        seen_spec_hashes: set[str] = {effective_harness.spec_hash}

        archive.record(
            ArchiveEntry(
                candidate_id=seed_candidate_id,
                run_id=run_id,
                parent_id=None,
                generation=0,
                benchmark_id=dataset.manifest.dataset_id,
                mode="meta-harness",
                code_diff="",
                code_sha256=effective_harness.spec_hash,
                harness_spec_hash=effective_harness.spec_hash,
                train_score=base_train_eval.score,
                holdout_score=(
                    base_holdout_eval.score if base_holdout_eval is not None else None
                ),
                latency_ms=base_train_eval.mean_latency_ms,
                token_cost="0",
                total_tokens=base_train_eval.total_tokens,
                verdict=base_train_eval.verdict,
                trace_ref=str(seed_harness_path),
                hypothesis_json="{}",
                metrics_json=json.dumps(
                    {
                        "pass_rate": base_train_eval.pass_rate,
                        "holdout_pass_rate": (
                            base_holdout_eval.pass_rate
                            if base_holdout_eval is not None
                            else None
                        ),
                        "total_steps": base_train_eval.total_steps,
                        "harness_path": str(seed_harness_path),
                        "mutation_summary": "baseline default harness",
                    },
                    sort_keys=True,
                ),
                created_at=_utc_now(),
            )
        )

        best_frontier_sig = self._meta_frontier_signature(
            self.selector.pareto_frontier(
                archive.list_entries(run_id=run_id),
                cost_metric="total_tokens",
            )
        )
        stagnation_counter = 0
        temperature_escalations = 0
        generations_completed = 0
        stopped_reason = "completed"
        early_stopped = False
        budget_exhausted = False

        for gen in range(1, config.generations + 1):
            candidate_id = f"{run_id}_gen{gen}"
            try:
                ledger.check()
                ledger.start_trial(
                    candidate_id,
                    arm="ON",
                    max_tokens=config.max_tokens,
                    max_model_calls=max(effective_harness.control.max_steps, 4),
                )
            except BudgetExhausted as exc:
                budget_exhausted = True
                stopped_reason = exc.reason
                break

            entries = archive.list_entries(run_id=run_id)
            parent = self.selector.select(
                entries,
                rng=rng,
                elite_ratio=config.elite_ratio,
                pareto_ratio=config.pareto_ratio,
                cost_metric="total_tokens",
            )
            parent_harness = harness_by_id[parent.candidate_id]
            parent_train_eval = train_eval_by_id[parent.candidate_id]
            hypothesis = meta_critic.analyze(
                parent,
                parent_train_eval,
                parent_harness,
                stagnation_generations=stagnation_counter,
            )

            if stagnation_counter >= config.stagnation_patience:
                if temperature_escalations < config.max_stagnation_escalations:
                    base_temp = (
                        parent_harness.llm.temperature
                        if parent_harness.llm.temperature is not None
                        else 0.0
                    )
                    new_temp = min(
                        config.max_temperature,
                        round(base_temp + config.stagnation_temp_step, 4),
                    )
                    parent_harness = self._escalate_harness_temperature(
                        parent_harness,
                        new_temp,
                    )
                    temperature_escalations += 1
                    stagnation_counter = 0
                else:
                    early_stopped = True
                    stopped_reason = "early_stopped_no_pareto_improvement"
                    ledger.finish_trial(candidate_id, status="CANCELLED")
                    break

            cand_harness, change_summary, json_diff = meta_mutator.mutate(
                parent_harness=parent_harness,
                hypothesis=hypothesis,
                seen_spec_hashes=seen_spec_hashes,
                rng=rng,
                generation=gen,
            )
            seen_spec_hashes.add(cand_harness.spec_hash)
            cand_harness_path = save_harness_spec(
                cand_harness,
                harnesses_dir / f"{candidate_id}.json",
            )

            train_eval = meta_evaluator.evaluate(
                dataset=dataset,
                cases=train_cases,
                harness=cand_harness,
                baseline_tokens=baseline_tokens,
                baseline_steps=baseline_steps,
            )

            try:
                self._charge_offline_usage(
                    ledger=ledger,
                    trial_id=candidate_id,
                    generation=gen,
                    prompt_tokens=max(64, train_eval.total_tokens),
                    completion_tokens=max(32, train_eval.total_steps * 64),
                )
            except BudgetExhausted as exc:
                ledger.finish_trial(candidate_id, status="BUDGET_EXHAUSTED")
                budget_exhausted = True
                stopped_reason = exc.reason
                break

            ledger.finish_trial(candidate_id, status="COMPLETED")
            trial_snap = ledger.trial_snapshot(candidate_id)

            holdout_eval = (
                meta_evaluator.evaluate(
                    dataset=dataset,
                    cases=holdout_cases,
                    harness=cand_harness,
                    baseline_tokens=baseline_holdout_tokens,
                    baseline_steps=baseline_holdout_steps,
                )
                if holdout_cases and train_eval.verdict == "VALID"
                else None
            )

            harness_by_id[candidate_id] = cand_harness
            harness_path_by_id[candidate_id] = cand_harness_path
            train_eval_by_id[candidate_id] = train_eval

            archive.record(
                ArchiveEntry(
                    candidate_id=candidate_id,
                    run_id=run_id,
                    parent_id=parent.candidate_id,
                    generation=gen,
                    benchmark_id=dataset.manifest.dataset_id,
                    mode="meta-harness",
                    code_diff=json_diff,
                    code_sha256=cand_harness.spec_hash,
                    harness_spec_hash=cand_harness.spec_hash,
                    train_score=train_eval.score,
                    holdout_score=(
                        holdout_eval.score if holdout_eval is not None else None
                    ),
                    latency_ms=train_eval.mean_latency_ms,
                    token_cost=str(trial_snap["reported_usage_cost"]),
                    total_tokens=train_eval.total_tokens,
                    verdict=train_eval.verdict,
                    trace_ref=str(cand_harness_path),
                    hypothesis_json=json.dumps(
                        hypothesis.model_dump(mode="json"),
                        sort_keys=True,
                        ensure_ascii=False,
                    ),
                    metrics_json=json.dumps(
                        {
                            "pass_rate": train_eval.pass_rate,
                            "holdout_pass_rate": (
                                holdout_eval.pass_rate
                                if holdout_eval is not None
                                else None
                            ),
                            "total_steps": train_eval.total_steps,
                            "token_ratio": train_eval.token_ratio,
                            "harness_path": str(cand_harness_path),
                            "mutation_summary": change_summary,
                        },
                        sort_keys=True,
                    ),
                    created_at=_utc_now(),
                )
            )
            generations_completed = gen

            new_frontier = self.selector.pareto_frontier(
                archive.list_entries(run_id=run_id),
                cost_metric="total_tokens",
            )
            new_sig = self._meta_frontier_signature(new_frontier)
            if new_sig != best_frontier_sig:
                best_frontier_sig = new_sig
                stagnation_counter = 0
            else:
                stagnation_counter += 1

        all_entries = archive.list_entries(run_id=run_id)
        best = archive.best_entry(run_id)
        assert best is not None
        best_eval = train_eval_by_id[best.candidate_id]
        frontier = self.selector.pareto_frontier(
            all_entries,
            cost_metric="total_tokens",
        )
        ledger_snap = ledger.snapshot()

        return EvolutionRunSummary(
            run_id=run_id,
            benchmark_id=dataset.manifest.dataset_id,
            mode="meta-harness",
            generations_completed=generations_completed,
            total_candidates=len(all_entries),
            baseline_train_score=base_train_eval.score,
            baseline_holdout_score=(
                base_holdout_eval.score if base_holdout_eval is not None else 0.0
            ),
            best_candidate_id=best.candidate_id,
            best_train_score=best.train_score,
            best_holdout_score=best.holdout_score,
            best_train_makespan_gain_pct=0.0,
            best_holdout_makespan_gain_pct=None,
            best_harness_spec_hash=best.harness_spec_hash,
            best_harness_path=str(harness_path_by_id[best.candidate_id]),
            baseline_pass_rate=base_train_eval.pass_rate,
            best_pass_rate=best_eval.pass_rate,
            pareto_candidate_ids=tuple(item.candidate_id for item in frontier),
            total_token_cost=str(ledger_snap["reported_usage_cost"]),
            total_tokens=sum(entry.total_tokens for entry in all_entries),
            stopped_reason=stopped_reason,
            early_stopped=early_stopped,
            budget_exhausted=budget_exhausted,
            temperature_escalations=temperature_escalations,
        )

    @staticmethod
    def _meta_frontier_signature(
        frontier: list[ArchiveEntry],
    ) -> tuple[float, int, int]:
        if not frontier:
            return (0.0, 0, 0)
        best_score = max(round(item.train_score, 4) for item in frontier)
        min_tokens = min(item.total_tokens for item in frontier)
        return (best_score, min_tokens, len(frontier))

    def _evaluate_holdout(
        self,
        *,
        benchmark: LoadedOptimizationBenchmark,
        solver_code: str,
        holdout_baselines: dict[str, int],
    ) -> OptimizationEvaluation:
        with tempfile.TemporaryDirectory(prefix="minicode-opt-holdout-") as tmp:
            ws = Path(tmp).resolve()
            (ws / "solver.py").write_text(solver_code, encoding="utf-8")
            snapshot = WorkspaceSnapshot.capture(ws)
            return self.oracle.evaluate_workspace(
                ws,
                benchmark.holdout_instances,
                baseline_makespans=holdout_baselines,
                baseline_snapshot=snapshot,
                allowed_editable_files=benchmark.allowed_editable_files,
            )

    @staticmethod
    def _escalate_harness_temperature(
        harness: HarnessSpec,
        new_temperature: float,
    ) -> HarnessSpec:
        updated_llm = harness.llm.model_copy(update={"temperature": new_temperature})
        return harness.model_copy(update={"llm": updated_llm})

    @staticmethod
    def _frontier_signature(
        frontier: list[ArchiveEntry],
    ) -> tuple[float, float]:
        if not frontier:
            return (0.0, 0.0)
        best_score = max(round(item.train_score, 4) for item in frontier)
        # Quantize latency to 5ms buckets so sub-millisecond timing jitter does not
        # falsely reset stagnation detection.
        best_latency_bucket = min(round(item.latency_ms / 5.0) * 5.0 for item in frontier)
        return (best_score, best_latency_bucket)

    @staticmethod
    def _price_snapshot(settings: LLMSettings, *, offline: bool) -> PriceSnapshot:
        return PriceSnapshot(
            provider="offline_evolve" if offline else settings.provider,
            model="deterministic-jssp-mutator-v1" if offline else settings.model,
            version="2026-10-01",
            currency="USD",
            effective_date="2026-10-01",
            source="minicode_evolve_default",
            input_per_million="1.00",
            output_per_million="3.00",
        )

    @staticmethod
    def _charge_offline_usage(
        *,
        ledger: ExperimentBudgetLedger,
        trial_id: str,
        generation: int,
        prompt_tokens: int,
        completion_tokens: int,
    ) -> None:
        request_id = f"{trial_id}_offline_req_{generation}"
        bound = RequestBound(
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
        )
        ledger.reserve(trial_id, request_id, bound)
        ledger.request_started(request_id)
        ledger.settle(
            request_id,
            {
                "input_tokens": prompt_tokens,
                "output_tokens": completion_tokens,
                "reasoning_tokens": 0,
                "cached_tokens": 0,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        )


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
