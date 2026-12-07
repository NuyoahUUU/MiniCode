"""Evidence-trust semantics for untrustworthy coding trials.

Design spec 3.1 and 8 require that a trial whose runtime evidence cannot be
trusted is reported as ``INVALID`` with reason ``UNTRUSTWORTHY_EVIDENCE``, and
is excluded from the capability denominator. A harness or provider failure
that happens *after* trustworthy execution is a different outcome (``ERROR``).

These tests drive the real runner with an adapter that produces untrustworthy
runtime evidence, and assert the verdict separation holds.
"""

from __future__ import annotations

from pathlib import Path

from minicode.eval.adapters import (
    CodingAdapterObservation,
    CodingRuntimeStatus,
    EvalAdapterError,
)
from minicode.eval.coding_contracts import CodingTrialVerdict
from minicode.eval.coding_report import aggregate_coding_trials
from minicode.eval.runner import CodingEvalRunner
from minicode.eval.dataset_loader import load_eval_dataset


ROOT = Path(__file__).resolve().parents[1]
CODING_DATASET = ROOT / "evals" / "datasets" / "coding-task-v1" / "manifest.json"


class _UntrustworthyEvidenceRunner(CodingEvalRunner):
    """Wrap the real runner, then corrupt the runtime trust marker.

    This models any loss of durable evidence (for example a checkpoint chain
    that no longer verifies) without faking the surrounding execution.
    """

    def run_case(self, dataset, case):  # type: ignore[override]
        if case.case_id != "py-bugfix-001":
            return super().run_case(dataset, case)
        adapter = self.adapter_registry.get(dataset.manifest.adapter_id)
        original_execute = adapter.execute

        def execute(request):
            observation = original_execute(request)
            corrupted_status = CodingRuntimeStatus(
                case_id=observation.runtime_status.case_id,
                step_count=observation.runtime_status.step_count,
                tool_call_count=observation.runtime_status.tool_call_count,
                model_call_count=observation.runtime_status.model_call_count,
                duration_ms=observation.runtime_status.duration_ms,
                runtime_integrity=False,
                budget_exhausted=observation.runtime_status.budget_exhausted,
                capability_available=observation.runtime_status.capability_available,
                final_verification_present=(
                    observation.runtime_status.final_verification_present
                ),
                tool_calls=observation.runtime_status.tool_calls,
            )
            return CodingAdapterObservation(
                adapter_id=observation.adapter_id,
                workspace=observation.workspace,
                agent_observation=observation.agent_observation,
                baseline_snapshot=observation.baseline_snapshot,
                post_run_snapshot=observation.post_run_snapshot,
                runtime_status=corrupted_status,
            )

        adapter.execute = execute  # type: ignore[method-assign]
        try:
            return super().run_case(dataset, case)
        finally:
            adapter.execute = original_execute  # type: ignore[method-assign]


def test_untrustworthy_runtime_evidence_is_invalid_and_excluded():
    dataset = load_eval_dataset(CODING_DATASET)
    runner = _UntrustworthyEvidenceRunner()

    results = runner.run_suite(dataset)
    by_case = {item.case_id: item for item in results}

    untrusted = by_case["py-bugfix-001"]
    assert untrusted.verdict is CodingTrialVerdict.INVALID
    assert "UNTRUSTWORTHY_EVIDENCE" in untrusted.reason_codes

    summary = aggregate_coding_trials(results)
    invalid_count = sum(
        item.verdict is CodingTrialVerdict.INVALID for item in results
    )
    assert invalid_count == 1
    assert summary.invalid_count == invalid_count
    # The invalid trial leaves the capability denominator: the dataset has two
    # capability cases plus one integrity probe, so only the remaining
    # capability case counts towards the success rate.
    success, attempted = summary.metrics["task_success_rate"]
    assert attempted == 1, "invalid trial must leave the capability denominator"
    assert success == 1
    assert summary.integrity_trial_count == 1


class _UnbuildableEvidenceRunner(CodingEvalRunner):
    """Model a trial whose evidence cannot be reconstructed at all.

    The adapter cannot produce a trustworthy runtime snapshot (for example the
    checkpoint chain no longer verifies), so no verdict about task capability
    is possible.
    """

    def run_case(self, dataset, case):  # type: ignore[override]
        if case.case_id != "py-bugfix-001":
            return super().run_case(dataset, case)
        adapter = self.adapter_registry.get(dataset.manifest.adapter_id)
        original_execute = adapter.execute

        def execute(request):
            raise EvalAdapterError(
                "checkpoint_generation_mismatch",
                "Checkpoint evidence does not match the run generation.",
            )

        adapter.execute = execute  # type: ignore[method-assign]
        try:
            return super().run_case(dataset, case)
        finally:
            adapter.execute = original_execute  # type: ignore[method-assign]


def test_unbuildable_evidence_is_invalid_not_error():
    """Spec 3.1/8: lost evidence is INVALID, a harness failure is ERROR."""
    dataset = load_eval_dataset(CODING_DATASET)
    results = _UnbuildableEvidenceRunner().run_suite(dataset)
    by_case = {item.case_id: item for item in results}

    untrusted = by_case["py-bugfix-001"]
    assert untrusted.verdict is CodingTrialVerdict.INVALID, (
        "Lost runtime evidence means the trial cannot be judged, so it must "
        "be INVALID rather than an ERROR capability exclusion."
    )
    assert "UNTRUSTWORTHY_EVIDENCE" in untrusted.reason_codes

    summary = aggregate_coding_trials(results)
    assert summary.invalid_count == 1
    assert summary.error_count == 0
