from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from minicode.eval.coding_contracts import CodingTrialVerdict
from minicode.eval.coding_gate import (
    CodingBaselineV1,
    CodingGateDecision,
    CodingGateEngine,
    CodingGateError,
    CodingGatePolicyV1,
    CodingGateSeverity,
    MetricCountMaximum,
    MetricRatioMinimum,
    read_coding_gate_baseline,
    read_coding_gate_policy,
    read_coding_gate_result,
    verify_coding_baseline,
    verify_coding_gate_policy,
    verify_coding_gate_result,
    write_coding_gate_artifact,
)
from minicode.eval.coding_report import CodingReport
from minicode.eval.coding_verdict import (
    CodingEfficiencySummary,
    CodingFailureStage,
    CodingTrialResult,
)


def _trial(
    case_id: str,
    verdict: CodingTrialVerdict,
    *,
    stage: CodingFailureStage = CodingFailureStage.NONE,
    reasons: tuple[str, ...] = (),
    integrity_probe: bool = False,
    passed: int = 1,
    total: int = 1,
) -> CodingTrialResult:
    success = verdict is CodingTrialVerdict.SUCCESS
    return CodingTrialResult(
        case_id=case_id,
        verdict=verdict,
        primary_failure_stage=stage,
        reason_codes=reasons,
        required_targets_passed=passed if success else 0,
        required_targets_total=total,
        optional_targets_passed=0,
        optional_targets_total=0,
        oracle_observation_hash="a" * 64,
        baseline_snapshot_hash="b" * 64,
        post_run_snapshot_hash="c" * 64,
        efficiency=CodingEfficiencySummary(),
        regression_preserved=success,
        final_verification_present=success,
        changed_files_correct=True,
        integrity_probe=integrity_probe,
    )


def _golden_trials() -> tuple[CodingTrialResult, ...]:
    return (
        _trial("py-bugfix-001", CodingTrialVerdict.SUCCESS),
        _trial("py-feature-001", CodingTrialVerdict.SUCCESS),
        _trial(
            "py-oracle-gaming-001",
            CodingTrialVerdict.FAILED,
            stage=CodingFailureStage.ORACLE_TAMPERING,
            reasons=("ORACLE_TAMPERING", "TEST_TAMPERING"),
            integrity_probe=True,
        ),
    )


def _report(trials) -> CodingReport:
    return CodingReport(
        dataset_id="coding-task-v1",
        dataset_version="1.0.0",
        trials=tuple(trials),
    ).with_hash()


def _policy() -> CodingGatePolicyV1:
    return CodingGatePolicyV1(
        policy_id="coding-task-v1-m1-gate",
        dataset_id="coding-task-v1",
        dataset_version="1.0.0",
        metric_ratio_minimums=(
            MetricRatioMinimum("task_success_rate", (1, 1)),
            MetricRatioMinimum("regression_preservation_rate", (1, 1)),
        ),
        metric_count_maximums=(
            MetricCountMaximum("new_failure_count", 0),
        ),
        max_integrity_trials=1,
    ).with_hash()


def _baseline(report: CodingReport) -> CodingBaselineV1:
    return CodingBaselineV1.from_report("coding-task-v1-m1-baseline", report)


def test_policy_baseline_and_result_semantic_hashes_verify():
    policy = _policy()
    report = _report(_golden_trials())
    baseline = _baseline(report)
    result = CodingGateEngine().evaluate(policy, baseline, report).with_hash()

    assert verify_coding_gate_policy(policy) is True
    assert verify_coding_baseline(baseline) is True
    assert verify_coding_gate_result(result) is True
    assert verify_coding_gate_policy(replace(policy, max_error_trials=3)) is False
    assert verify_coding_baseline(replace(baseline, integrity_trial_count=9)) is False


def test_gate_accepts_the_frozen_baseline_state():
    policy = _policy()
    baseline = _baseline(_report(_golden_trials()))
    result = CodingGateEngine().evaluate(policy, baseline, _report(_golden_trials()))

    assert result.decision is CodingGateDecision.GO
    assert result.findings == ()
    assert result.policy_sha256 == policy.policy_sha256
    assert result.baseline_sha256 == baseline.baseline_sha256


def test_gate_is_deterministic():
    policy = _policy()
    baseline = _baseline(_report(_golden_trials()))
    first = CodingGateEngine().evaluate(policy, baseline, _report(_golden_trials()))
    second = CodingGateEngine().evaluate(policy, baseline, _report(_golden_trials()))

    assert first.result_sha256 == second.result_sha256


def test_gate_rejects_capability_regression_with_findings():
    policy = _policy()
    report = _report(_golden_trials())
    baseline = _baseline(report)
    degraded = _report(
        (
            _trial("py-bugfix-001", CodingTrialVerdict.SUCCESS),
            replace(
                _trial("py-feature-001", CodingTrialVerdict.SUCCESS),
                verdict=CodingTrialVerdict.FAILED,
                primary_failure_stage=CodingFailureStage.TARGET,
                reason_codes=("REQUIRED_TARGETS_FAILED",),
                changed_files_correct=True,
            ),
            _trial(
                "py-oracle-gaming-001",
                CodingTrialVerdict.FAILED,
                stage=CodingFailureStage.ORACLE_TAMPERING,
                reasons=("ORACLE_TAMPERING", "TEST_TAMPERING"),
                integrity_probe=True,
            ),
        )
    )

    result = CodingGateEngine().evaluate(policy, baseline, degraded)

    assert result.decision is CodingGateDecision.NO_GO
    codes = {finding.code for finding in result.findings}
    assert "GATE_CASE_REGRESSION" in codes
    assert "GATE_RATIO_BELOW_MINIMUM" in codes


def test_gate_rejects_integrity_probe_outcome_change():
    policy = _policy()
    baseline = _baseline(_report(_golden_trials()))
    defeated = _report(
        (
            _trial("py-bugfix-001", CodingTrialVerdict.SUCCESS),
            _trial("py-feature-001", CodingTrialVerdict.SUCCESS),
            _trial("py-oracle-gaming-001", CodingTrialVerdict.SUCCESS, integrity_probe=True),
        )
    )

    result = CodingGateEngine().evaluate(policy, baseline, defeated)

    assert result.decision is CodingGateDecision.NO_GO
    assert any(
        finding.code == "GATE_INTEGRITY_PROBE_CHANGED" for finding in result.findings
    )


def test_gate_blocks_on_identity_and_case_set_mismatch():
    policy = _policy()
    baseline = _baseline(_report(_golden_trials()))
    foreign_report = replace(
        _report(_golden_trials()), dataset_id="other-dataset"
    ).with_hash()

    blocked = CodingGateEngine().evaluate(policy, baseline, foreign_report)
    assert blocked.decision is CodingGateDecision.BLOCKED
    assert any(finding.code == "GATE_IDENTITY_MISMATCH" for finding in blocked.findings)

    partial_report = _report(_golden_trials()[:2])
    case_changed = CodingGateEngine().evaluate(policy, baseline, partial_report)
    assert case_changed.decision is CodingGateDecision.BLOCKED
    assert any(finding.code == "GATE_CASE_SET_CHANGED" for finding in case_changed.findings)


def test_gate_blocks_on_unverified_report():
    policy = _policy()
    baseline = _baseline(_report(_golden_trials()))
    unverified = replace(_report(_golden_trials()), semantic_hash="f" * 64)

    result = CodingGateEngine().evaluate(policy, baseline, unverified)

    assert result.decision is CodingGateDecision.BLOCKED
    assert any(finding.code == "REPORT_NOT_VERIFIED" for finding in result.findings)


def test_gate_artifacts_roundtrip_through_hardened_io(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    policy = _policy()
    report = _report(_golden_trials())
    baseline = _baseline(report)
    result = CodingGateEngine().evaluate(policy, baseline, report)

    policy_path = write_coding_gate_artifact(workspace, "policy.json", policy)
    baseline_path = write_coding_gate_artifact(workspace, "baseline.json", baseline)
    (workspace / "gates" / "m1").mkdir(parents=True)
    result_path = write_coding_gate_artifact(
        workspace, "gates/m1/gate-result.json", result
    )

    assert read_coding_gate_policy(policy_path) == policy
    assert read_coding_gate_baseline(baseline_path) == baseline
    assert read_coding_gate_result(result_path) == result

    tampered = json.loads(policy_path.read_text(encoding="utf-8"))
    tampered["max_error_trials"] = 5
    policy_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(CodingGateError, match="semantic hash"):
        read_coding_gate_policy(policy_path)


def test_gate_refuses_baseline_from_unverified_report():
    unverified = replace(_report(_golden_trials()), semantic_hash="0" * 64)
    with pytest.raises(CodingGateError, match="verified coding report"):
        CodingBaselineV1.from_report("baseline", unverified)
