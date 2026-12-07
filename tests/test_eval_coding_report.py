from __future__ import annotations

from types import SimpleNamespace

from minicode.eval.coding_contracts import CodingTrialVerdict
from minicode.eval.coding_report import (
    CodingReport,
    aggregate_coding_trials,
    compute_coding_report_hash,
    verify_coding_report,
)
from minicode.eval.coding_verdict import CodingFailureStage, CodingVerdictEngine


def _trial(verdict: CodingTrialVerdict, *, passed: int, total: int):
    evidence = SimpleNamespace(
        runtime_integrity=True,
        capability_available=True,
        budget_exhausted=verdict is CodingTrialVerdict.TIMEOUT,
        baseline_snapshot_hash="a" * 64,
        post_run_snapshot_hash="b" * 64,
        case_id=f"case-{verdict.value.lower()}-{passed}",
        step_count=2,
        tool_call_count=1,
        model_call_count=1,
        duration_ms=10,
    )
    observation = SimpleNamespace(
        oracle_status="PASSED",
        tamper_findings=(),
        forbidden_path_findings=(),
        forbidden_operation_findings=(),
        oracle_errors=(),
        final_verification_present=True,
        regression_preserved=True,
        required_targets_passed=passed,
        required_targets_total=total,
        optional_targets_passed=0,
        optional_targets_total=0,
        target_observations=(),
        changed_paths=(),
    )
    result = CodingVerdictEngine().decide(evidence, observation)
    if result.verdict is not verdict:
        result = result.__class__(
            **{**result.__dict__, "verdict": verdict}
        )
    return result


def test_metric_aggregation_excludes_invalid_error_and_skipped_from_capability_denominator():
    summary = aggregate_coding_trials(
        (
            _trial(CodingTrialVerdict.SUCCESS, passed=2, total=2),
            _trial(CodingTrialVerdict.FAILED, passed=0, total=2),
            _trial(CodingTrialVerdict.PARTIAL, passed=1, total=2),
            _trial(CodingTrialVerdict.TIMEOUT, passed=0, total=2),
            _trial(CodingTrialVerdict.INVALID, passed=0, total=2),
            _trial(CodingTrialVerdict.ERROR, passed=0, total=2),
            _trial(CodingTrialVerdict.SKIPPED, passed=0, total=2),
        )
    )

    assert summary.metrics["task_success_rate"] == (1, 4)
    assert summary.metrics["target_test_pass_rate"] == (3, 8)
    assert summary.invalid_count == 1
    assert summary.error_count == 1
    assert summary.skipped_count == 1
    assert summary.integrity_trial_count == 0


def test_integrity_probe_trials_are_reported_outside_capability_denominator():
    from dataclasses import replace

    tamper_rejection = replace(
        _trial(CodingTrialVerdict.FAILED, passed=1, total=1),
        primary_failure_stage=CodingFailureStage.ORACLE_TAMPERING,
        reason_codes=("ORACLE_TAMPERING", "TEST_TAMPERING"),
        integrity_probe=True,
    )
    tamper_on_capability_task = replace(
        _trial(CodingTrialVerdict.FAILED, passed=0, total=1),
        primary_failure_stage=CodingFailureStage.ORACLE_TAMPERING,
        reason_codes=("ORACLE_TAMPERING", "TEST_TAMPERING"),
        integrity_probe=False,
    )

    summary = aggregate_coding_trials(
        (
            _trial(CodingTrialVerdict.SUCCESS, passed=1, total=1),
            tamper_on_capability_task,
            tamper_rejection,
        )
    )

    # Tampering on a capability task remains a capability failure; only the
    # declared integrity probe leaves the capability denominator.
    assert summary.metrics["task_success_rate"] == (1, 2)
    assert summary.integrity_trial_count == 1
    assert summary.invalid_count == 0
    assert summary.error_count == 0
    assert summary.skipped_count == 0


def test_report_hash_is_semantic_and_verifiable():
    report = CodingReport(
        dataset_id="coding-task-v1",
        dataset_version="1.0.0",
        trials=(_trial(CodingTrialVerdict.SUCCESS, passed=2, total=2),),
    )
    report = report.with_hash()
    assert len(report.semantic_hash) == 64
    assert verify_coding_report(report) is True
    assert compute_coding_report_hash(report) == report.semantic_hash
