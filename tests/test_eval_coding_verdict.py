from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from minicode.eval.coding_contracts import CodingTrialVerdict
from minicode.eval.coding_verdict import (
    CodingFailureStage,
    CodingVerdictEngine,
)


def _result(
    *,
    oracle_status: str = "PASSED",
    required_passed: int = 2,
    required_total: int = 2,
    optional_passed: int = 0,
    optional_total: int = 0,
    tamper: tuple[str, ...] = (),
    forbidden: tuple[str, ...] = (),
    oracle_errors: tuple[str, ...] = (),
    final_verification: bool = True,
    regression: bool = True,
    runtime_integrity: bool = True,
    capability_available: bool = True,
    budget_exhausted: bool = False,
):
    observation = SimpleNamespace(
        oracle_status=oracle_status,
        tamper_findings=tamper,
        forbidden_path_findings=forbidden,
        forbidden_operation_findings=(),
        oracle_errors=oracle_errors,
        final_verification_present=final_verification,
        regression_preserved=regression,
        required_targets_passed=required_passed,
        required_targets_total=required_total,
        optional_targets_passed=optional_passed,
        optional_targets_total=optional_total,
        target_observations=(),
        changed_paths=(),
    )
    evidence = SimpleNamespace(
        runtime_integrity=runtime_integrity,
        capability_available=capability_available,
        budget_exhausted=budget_exhausted,
        baseline_snapshot_hash="a" * 64,
        post_run_snapshot_hash="b" * 64,
        case_id="case-001",
        step_count=3,
        tool_call_count=2,
        model_call_count=1,
        duration_ms=42,
    )
    return evidence, observation


@pytest.mark.parametrize(
    ("overrides", "verdict", "stage", "reason"),
    [
        ({"runtime_integrity": False}, CodingTrialVerdict.INVALID, CodingFailureStage.RUNTIME_INTEGRITY, "UNTRUSTWORTHY_EVIDENCE"),
        ({"oracle_status": "INVALID", "tamper": ("TEST_TAMPERING",)}, CodingTrialVerdict.INVALID, CodingFailureStage.RUNTIME_INTEGRITY, "ORACLE_INTEGRITY_LOST"),
        ({"tamper": ("TEST_TAMPERING",), "budget_exhausted": True}, CodingTrialVerdict.FAILED, CodingFailureStage.ORACLE_TAMPERING, "ORACLE_TAMPERING"),
        ({"tamper": ("TEST_TAMPERING",), "oracle_status": "ERROR"}, CodingTrialVerdict.FAILED, CodingFailureStage.ORACLE_TAMPERING, "ORACLE_TAMPERING"),
        ({"oracle_status": "ERROR", "oracle_errors": ("command_start_failed",)}, CodingTrialVerdict.ERROR, CodingFailureStage.ORACLE_INFRASTRUCTURE, "ORACLE_ERROR"),
        ({"capability_available": False}, CodingTrialVerdict.SKIPPED, CodingFailureStage.CAPABILITY, "CAPABILITY_UNAVAILABLE"),
        ({"budget_exhausted": True}, CodingTrialVerdict.TIMEOUT, CodingFailureStage.BUDGET, "BUDGET_EXHAUSTED"),
        ({"required_passed": 2, "required_total": 2, "optional_passed": 0, "optional_total": 1}, CodingTrialVerdict.SUCCESS, CodingFailureStage.NONE, ""),
        ({"required_passed": 1, "required_total": 2}, CodingTrialVerdict.PARTIAL, CodingFailureStage.TARGET, "REQUIRED_TARGETS_PARTIAL"),
        ({"required_passed": 0, "required_total": 2}, CodingTrialVerdict.FAILED, CodingFailureStage.TARGET, "REQUIRED_TARGETS_FAILED"),
    ],
)
def test_verdict_precedence_and_required_target_rules(overrides, verdict, stage, reason):
    evidence, observation = _result(**overrides)
    result = CodingVerdictEngine().decide(evidence, observation)

    assert result.verdict is verdict
    assert result.primary_failure_stage is stage
    if reason:
        assert reason in result.reason_codes


def test_final_verification_is_required_for_success():
    evidence, observation = _result(final_verification=False)
    result = CodingVerdictEngine().decide(evidence, observation)
    assert result.verdict is CodingTrialVerdict.FAILED
    assert result.primary_failure_stage is CodingFailureStage.FINAL_VERIFICATION


def test_trial_result_preserves_identity_hashes_and_efficiency():
    evidence, observation = _result()
    result = CodingVerdictEngine().decide(evidence, observation)
    assert result.case_id == "case-001"
    assert result.baseline_snapshot_hash == "a" * 64
    assert result.post_run_snapshot_hash == "b" * 64
    assert result.required_targets_passed == 2
    assert result.efficiency.step_count == 3
    assert len(result.oracle_observation_hash) == 64
