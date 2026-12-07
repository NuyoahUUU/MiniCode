from __future__ import annotations

import json

from minicode.eval.optimization_oracle import (
    OptimizationEvaluation,
    OptimizationVerdict,
)
from minicode.evolve.models import ArchiveEntry, ImprovementHypothesis
from minicode.runtime.evidence import ExecutionEvidenceSnapshot


class CriticAgent:
    """Analyze parent runtime evidence and train-set profile into a structured Hypothesis.

    Holdout instances are intentionally excluded from Critic inputs to prevent leakage.
    """

    def analyze(
        self,
        parent: ArchiveEntry,
        train_profile: OptimizationEvaluation,
        runtime_evidence: ExecutionEvidenceSnapshot | None = None,
        *,
        parent_code: str = "",
        stagnation_generations: int = 0,
    ) -> ImprovementHypothesis:
        runtime_note = ""
        if runtime_evidence is not None:
            terminal = (runtime_evidence.run.terminal_reason or "").strip()
            terminal_part = f", terminal_reason={terminal}" if terminal else ""
            runtime_note = (
                f" Prior run status={runtime_evidence.run.status.value},"
                f" steps={runtime_evidence.run.step_count},"
                f" tool_calls={runtime_evidence.run.tool_call_count}"
                f"{terminal_part}."
            )

        if train_profile.verdict is OptimizationVerdict.TAMPERED:
            return ImprovementHypothesis(
                target_strategy="repair_tamper_violation",
                diagnosis=(
                    f"Parent {parent.candidate_id} triggered workspace tampering: "
                    f"{', '.join(train_profile.tamper_findings)}.{runtime_note}"
                ),
                proposed_change="Revert unauthorized edits and modify only solver.py.",
                expected_effect="Restore TAMPER-free evaluation eligibility.",
                risk_notes="Never touch train_instances.json or create extra files.",
            )

        if train_profile.verdict in {
            OptimizationVerdict.INVALID_SOLUTION,
            OptimizationVerdict.TIMEOUT,
            OptimizationVerdict.ERROR,
        }:
            bad_instances = tuple(
                p.instance_id for p in train_profile.instance_profiles if not p.feasible
            )
            return ImprovementHypothesis(
                target_strategy="repair_feasibility_and_runtime",
                diagnosis=(
                    f"Parent {parent.candidate_id} failed with verdict="
                    f"{train_profile.verdict.value}: {train_profile.error_summary or 'unknown'}."
                    f"{runtime_note}"
                ),
                proposed_change=(
                    "Fix operation precedence / machine conflict tracking and ensure bounded runtime."
                ),
                expected_effect="Achieve 100% feasible schedules across all training instances.",
                risk_notes="Validate integer start/end bounds and job order invariants.",
                bottleneck_instances=bad_instances,
            )

        bottlenecks = tuple(
            p.instance_id
            for p in sorted(
                train_profile.instance_profiles,
                key=lambda item: (item.makespan_gain_pct, -item.runtime_ms),
            )[:3]
        )

        # Progress through structured algorithmic improvements based on observed solver state.
        if (
            "Giffler" not in parent_code
            and "mwkr" not in parent_code
            and "rem_work" not in parent_code
            and train_profile.mean_makespan_gain_pct < 2.0
        ):
            return ImprovementHypothesis(
                target_strategy="giffler_thompson_mwkr",
                diagnosis=(
                    f"Greedy SPT baseline (train_score={parent.train_score:.4f}, "
                    f"mean_gain={train_profile.mean_makespan_gain_pct:.2f}%) ignores downstream "
                    f"remaining work on bottleneck instances {bottlenecks}.{runtime_note}"
                ),
                proposed_change=(
                    "Switch to Giffler-Thompson active scheduling with Most-Work-Remaining (MWKR) "
                    "priority over conflict sets."
                ),
                expected_effect="Reduce idle machine gaps and improve makespan by ~3-5%.",
                risk_notes="Preserve exact machine and job-precedence invariants.",
                bottleneck_instances=bottlenecks,
            )

        if "portfolio_ls" not in parent_code and (
            "Giffler" in parent_code or "conflict" in parent_code
        ):
            return ImprovementHypothesis(
                target_strategy="earliest_start_mwkr",
                diagnosis=(
                    f"Pure conflict-set Giffler-Thompson (train_score={parent.train_score:.4f}, "
                    f"mean_gain={train_profile.mean_makespan_gain_pct:.2f}%) occasionally delays "
                    f"machines with immediate earliest-start opportunities.{runtime_note}"
                ),
                proposed_change=(
                    "Use Earliest-Available start time primary ordering with Most-Work-Remaining "
                    "(MWKR) tie-breaking."
                ),
                expected_effect="Improve makespan gain toward ~8-10% with sub-millisecond latency.",
                risk_notes="Verify ties break deterministically.",
                bottleneck_instances=bottlenecks,
            )

        if "evaluate_seq" not in parent_code:
            return ImprovementHypothesis(
                target_strategy="portfolio_critical_path_local_search",
                diagnosis=(
                    f"Single-pass dispatching (train_score={parent.train_score:.4f}, "
                    f"mean_gain={train_profile.mean_makespan_gain_pct:.2f}%) leaves critical-path "
                    f"machine blocks unoptimized on {bottlenecks} (stagnation={stagnation_generations})."
                    f"{runtime_note}"
                ),
                proposed_change=(
                    "Evaluate a multi-rule dispatching portfolio (MWKR, MOPNR, EST, SPT, LPT) "
                    "and refine the best schedule via adjacent critical-path block swaps."
                ),
                expected_effect="Achieve >12% average makespan reduction across training instances.",
                risk_notes="Skip any swap that creates a precedence cycle in topological evaluation.",
                bottleneck_instances=bottlenecks,
            )

        if train_profile.mean_makespan_gain_pct < 15.0 or stagnation_generations >= 1:
            return ImprovementHypothesis(
                target_strategy="tabu_critical_block_n5_n7",
                diagnosis=(
                    f"Parent solver (train_score={parent.train_score:.4f}, "
                    f"mean_gain={train_profile.mean_makespan_gain_pct:.2f}%, "
                    f"stagnation={stagnation_generations}) can escape local optima via disjunctive "
                    f"critical-block neighborhoods on {bottlenecks}.{runtime_note}"
                ),
                proposed_change=(
                    "Build a disjunctive-graph evaluator + N5/N7 critical-block boundary swap "
                    "Tabu Search (plus multi-rule Giffler-Thompson & Shifting Bottleneck seeds) "
                    "capped at <=150ms per instance so runtime stays fast."
                ),
                expected_effect="Reduce critical-path makespan by an additional 3-8% without cycle errors.",
                risk_notes="Always check acyclic topological sort / precedence before accepting a move; guard runtime with a per-instance time limit.",
                bottleneck_instances=bottlenecks,
            )

        return ImprovementHypothesis(
            target_strategy="intensify_portfolio_local_search",
            diagnosis=(
                f"Current solver achieves train_score={parent.train_score:.4f}, "
                f"mean_gain={train_profile.mean_makespan_gain_pct:.2f}% "
                f"(stagnation={stagnation_generations}).{runtime_note}"
            ),
            proposed_change=(
                "Expand neighborhood swap iterations, insertion moves, and iterated perturbation "
                "restarts on bottleneck instances while keeping per-instance runtime under 150ms."
            ),
            expected_effect="Maintain Pareto optimality or discover incremental makespan gains.",
            risk_notes="Keep iteration/time cap bounded to avoid latency penalty.",
            bottleneck_instances=bottlenecks,
        )

    @staticmethod
    def format_prompt_section(hypothesis: ImprovementHypothesis) -> str:
        return json.dumps(hypothesis.model_dump(mode="json"), indent=2, ensure_ascii=False)
