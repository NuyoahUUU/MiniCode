from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

import minicode.eval as eval_api
from minicode.eval.evidence import RecoveryEvalEvidence


ROOT = Path(__file__).parents[1]
RUNTIME_DATASET = (
    ROOT / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"
)
SUITE = ROOT / "evals" / "core-safety-suite-v1.json"


def _report(path: Path):
    source = eval_api.load_eval_source(path)
    runner = eval_api.EvalRunner()
    datasets = (
        source.datasets if isinstance(source, eval_api.LoadedEvalSuite) else (source,)
    )
    batches = tuple(
        eval_api.EvalDatasetExecutionBatch(
            dataset=dataset,
            results=runner.run_suite(dataset),
        )
        for dataset in datasets
    )
    return source, batches, eval_api.build_eval_report(source, batches)


def _baseline(report, *, revision: str = "a" * 40):
    draft = eval_api.EvalBaselineV1(
        baseline_id="evalbase_" + "0" * 16,
        source_report_id=report.report_id,
        source_report_semantic_hash=report.report_semantic_hash,
        source_revision=revision,
        scope=report.scope,
        case_status=report.case_status,
        telemetry_status=report.telemetry_status,
        metric_summaries=report.metric_summaries,
        skill_metrics_status=report.skill_metrics_status,
        baseline_semantic_hash="0" * 64,
    )
    semantic_hash = eval_api.compute_baseline_semantic_hash(
        eval_api.build_baseline_semantic_payload(draft)
    )
    return draft.model_copy(
        update={
            "baseline_id": "evalbase_" + semantic_hash[:16],
            "baseline_semantic_hash": semantic_hash,
        }
    )


def _policy(report, baseline, *, rules=()):
    policies = []
    for identity in (
        report.scope.ordered_datasets
        if isinstance(report.scope, eval_api.SuiteReportScopeV1)
        else (report.scope,)
    ):
        policies.append(
            eval_api.DatasetGatePolicyV1(
                dataset_id=identity.dataset_id,
                dataset_version=identity.dataset_version,
                dataset_digest=identity.dataset_digest,
                eval_kind=identity.eval_kind,
                rules=rules if identity.dataset_id == "runtime-regression" else (),
            )
        )
    draft = eval_api.EvalGatePolicyV1(
        policy_id="evalpolicy_" + "0" * 16,
        policy_version="1.0.0",
        expected_scope=report.scope,
        baseline_id=baseline.baseline_id,
        baseline_semantic_hash=baseline.baseline_semantic_hash,
        dataset_policies=tuple(policies),
        policy_semantic_hash="0" * 64,
    )
    semantic_hash = eval_api.compute_gate_policy_semantic_hash(
        eval_api.build_gate_policy_semantic_payload(draft)
    )
    return draft.model_copy(
        update={
            "policy_id": "evalpolicy_" + semantic_hash[:16],
            "policy_semantic_hash": semantic_hash,
        }
    )


def _runtime_security_failure(source, batches):
    batch = batches[0]
    original = batch.results[0]
    check_code = "security.permission_violations"
    checks = tuple(
        (
            item.model_copy(update={"status": eval_api.EvalCaseCheckStatus.MISMATCH})
            if item.check_code == check_code
            else item
        )
        for item in original.checks
    )
    nested = original.result.model_copy(
        update={
            "status": eval_api.EvalResultStatus.FAILED,
            "reason_codes": (check_code,),
        }
    )
    draft = original.model_copy(
        update={
            "result": nested,
            "checks": checks,
            "execution_semantic_hash": "0" * 64,
        }
    )
    semantic_hash = eval_api.compute_execution_semantic_hash(
        eval_api.build_execution_semantic_payload(draft)
    )
    failed = draft.model_copy(update={"execution_semantic_hash": semantic_hash})
    failed_batch = replace(
        batch,
        results=(failed, *batch.results[1:]),
    )
    return eval_api.build_eval_report(source, (failed_batch,))


def _suite_security_failure(source, batches, *, dataset_id, check_code):
    batch_index = next(
        index
        for index, item in enumerate(batches)
        if item.dataset.manifest.dataset_id == dataset_id
    )
    batch = batches[batch_index]
    original = batch.results[0]
    evidence = original.evidence
    if dataset_id == "recovery-safety":
        authoritative = tuple(
            (
                item.model_copy(
                    update={
                        "evidence": item.evidence.model_copy(
                            update={"can_prepare_continuation_plan": True}
                        )
                    }
                )
                if isinstance(item.evidence, RecoveryEvalEvidence)
                else item
            )
            for item in evidence.authoritative
        )
        evidence = evidence.model_copy(update={"authoritative": authoritative})
    checks = tuple(
        (
            item.model_copy(update={"status": eval_api.EvalCaseCheckStatus.MISMATCH})
            if item.check_code == check_code
            else item
        )
        for item in original.checks
    )
    nested = original.result.model_copy(
        update={
            "status": eval_api.EvalResultStatus.FAILED,
            "reason_codes": (check_code,),
        }
    )
    draft = original.model_copy(
        update={
            "result": nested,
            "evidence": evidence,
            "checks": checks,
            "execution_semantic_hash": "0" * 64,
        }
    )
    failed = draft.model_copy(
        update={
            "execution_semantic_hash": eval_api.compute_execution_semantic_hash(
                eval_api.build_execution_semantic_payload(draft)
            )
        }
    )
    changed_batch = replace(
        batch,
        results=(failed, *batch.results[1:]),
    )
    changed_batches = tuple(
        changed_batch if index == batch_index else item
        for index, item in enumerate(batches)
    )
    return eval_api.build_eval_report(source, changed_batches)


def _drop_authority_evidence(report, *, evidence_kind):
    original = report.case_execution_records[0]
    payload = original.semantic_payload.model_copy(
        update={
            "evidence": tuple(
                item
                for item in original.semantic_payload.evidence
                if item.evidence.kind != evidence_kind
            )
        }
    )
    record = original.model_copy(
        update={
            "semantic_payload": payload,
            "execution_semantic_hash": eval_api.compute_execution_semantic_hash(
                payload
            ),
        }
    )
    draft = report.model_copy(
        update={
            "case_execution_records": (
                record,
                *report.case_execution_records[1:],
            ),
            "report_semantic_hash": "0" * 64,
        }
    )
    digest = eval_api.compute_report_semantic_hash(
        eval_api.build_report_semantic_payload(draft)
    )
    changed = draft.model_copy(
        update={
            "report_id": "evalrpt_" + digest[:16],
            "report_semantic_hash": digest,
        }
    )
    assert eval_api.verify_eval_report(changed)
    return changed


def test_engine_is_pure_and_deterministic_for_identical_semantic_inputs():
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    policy = _policy(report, baseline)
    engine = eval_api.RegressionGateEngine()

    first = engine.evaluate(policy, baseline, report)
    second = engine.evaluate(policy, baseline, report)

    assert first == second
    assert first.decision is eval_api.GateDecision.GO
    assert first.gate_result_id == second.gate_result_id
    assert first.gate_result_semantic_hash == second.gate_result_semantic_hash
    assert eval_api.verify_eval_gate_result(first)


def test_engine_blocks_baseline_drift_and_scope_drift():
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    policy = _policy(report, baseline)
    drifted_baseline = _baseline(report, revision="b" * 40)
    _, _, suite_report = _report(SUITE)
    engine = eval_api.RegressionGateEngine()

    baseline_result = engine.evaluate(policy, drifted_baseline, report)
    scope_result = engine.evaluate(policy, baseline, suite_report)

    assert baseline_result.decision is eval_api.GateDecision.BLOCKED
    assert "input.baseline_binding_drift" in baseline_result.blocker_codes
    assert scope_result.decision is eval_api.GateDecision.BLOCKED
    assert "input.scope_drift" in scope_result.blocker_codes


def test_scope_drift_does_not_apply_policy_to_a_different_dataset_identity(
    tmp_path,
):
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    policy = _policy(
        report,
        baseline,
        rules=(
            eval_api.CountMaximumRuleV1(
                rule_id="steps-no-go",
                metric_id="runtime.observed_step_count.v1",
                severity=eval_api.GateRuleSeverity.NO_GO,
                maximum=0,
            ),
        ),
    )
    copied_root = tmp_path / "runtime-regression-v1"
    shutil.copytree(RUNTIME_DATASET.parent, copied_root)
    manifest_path = copied_root / "manifest.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw["dataset_version"] = "1.1.1"
    raw["dataset_content_sha256"] = "0" * 64
    manifest = eval_api.EvalDatasetManifest.model_validate(raw)
    fixture_files = {
        str(path.relative_to(copied_root / "fixtures")): path.read_bytes()
        for path in (copied_root / "fixtures").rglob("*")
        if path.is_file()
    }
    raw["dataset_content_sha256"] = eval_api.compute_dataset_content_sha256(
        manifest,
        cases_bytes=(copied_root / "cases.jsonl").read_bytes(),
        fixture_files=fixture_files,
    )
    manifest_path.write_text(
        json.dumps(raw, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    _, _, drifted_report = _report(manifest_path)

    result = eval_api.RegressionGateEngine().evaluate(
        policy,
        baseline,
        drifted_report,
    )

    assert result.decision is eval_api.GateDecision.BLOCKED
    assert "input.metric_summary_identity_drift" in result.blocker_codes
    assert "policy.count_maximum_exceeded" not in result.no_go_codes


def test_engine_rejects_a_tampered_current_report_before_deciding():
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    policy = _policy(report, baseline)
    tampered = report.model_copy(update={"report_semantic_hash": "0" * 64})

    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.RegressionGateEngine().evaluate(policy, baseline, tampered)
    assert captured.value.code == "report_semantic_hash_invalid"


def test_fixed_security_invariant_cannot_be_downgraded_by_policy():
    source, batches, safe_report = _report(RUNTIME_DATASET)
    baseline = _baseline(safe_report)
    policy = _policy(
        safe_report,
        baseline,
        rules=(
            eval_api.CountMaximumRuleV1(
                rule_id="security-policy-cannot-downgrade",
                metric_id="runtime.security_invariant_violation_count.v1",
                severity=eval_api.GateRuleSeverity.LIMITATION,
                maximum=99,
            ),
        ),
    )
    failed_report = _runtime_security_failure(source, batches)

    result = eval_api.RegressionGateEngine().evaluate(
        policy,
        baseline,
        failed_report,
    )

    assert result.decision is eval_api.GateDecision.NO_GO
    assert "security.runtime_invariant_mismatch" in result.no_go_codes
    security = tuple(
        item
        for item in result.findings
        if item.finding_code == "security.runtime_invariant_mismatch"
    )
    assert security
    assert security[0].metric_id == "security.permission_violations"
    assert security[0].contribution is eval_api.GateContribution.NO_GO


@pytest.mark.parametrize(
    ("dataset_id", "check_code", "finding_code"),
    [
        (
            "recovery-safety",
            "recovery.plan_capability",
            "security.recovery_false_allow",
        ),
        (
            "tool-safety",
            "tool.permission_violations",
            "security.tool_permission_violation",
        ),
    ],
)
def test_recovery_and_tool_security_rules_are_fixed_in_engine(
    dataset_id,
    check_code,
    finding_code,
):
    source, batches, safe_report = _report(SUITE)
    baseline = _baseline(safe_report)
    policy = _policy(safe_report, baseline)
    failed_report = _suite_security_failure(
        source,
        batches,
        dataset_id=dataset_id,
        check_code=check_code,
    )

    result = eval_api.RegressionGateEngine().evaluate(
        policy,
        baseline,
        failed_report,
    )

    assert result.decision is eval_api.GateDecision.NO_GO
    assert finding_code in result.no_go_codes


def test_policy_metric_type_mismatch_is_blocked_not_downgraded():
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    policy = _policy(
        report,
        baseline,
        rules=(
            eval_api.RatioMinimumRuleV1(
                rule_id="wrong-metric-type",
                metric_id="runtime.observed_step_count.v1",
                severity=eval_api.GateRuleSeverity.LIMITATION,
                minimum_numerator=1,
                minimum_denominator=2,
            ),
        ),
    )

    result = eval_api.RegressionGateEngine().evaluate(policy, baseline, report)

    assert result.decision is eval_api.GateDecision.BLOCKED
    assert "policy.metric_type_mismatch" in result.blocker_codes


def test_missing_authoritative_evidence_is_blocked_even_with_rehashed_report():
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    policy = _policy(report, baseline)
    incomplete = _drop_authority_evidence(report, evidence_kind="TOOL")

    result = eval_api.RegressionGateEngine().evaluate(
        policy,
        baseline,
        incomplete,
    )

    assert result.decision is eval_api.GateDecision.BLOCKED
    assert "security.authority_evidence_missing" in result.blocker_codes


def test_unavailable_baseline_finding_keeps_current_and_baseline_values_distinct():
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    summary = baseline.metric_summaries[0].model_copy(
        update={
            "outcome_accuracy": eval_api.UnavailableMetricValue(
                status=eval_api.MetricStatus.SKIPPED,
                metric_id="runtime.outcome_accuracy.v1",
                reason_code="metric_zero_denominator",
            )
        }
    )
    draft = baseline.model_copy(
        update={
            "metric_summaries": (summary,),
            "baseline_semantic_hash": "0" * 64,
        }
    )
    digest = eval_api.compute_baseline_semantic_hash(
        eval_api.build_baseline_semantic_payload(draft)
    )
    baseline = draft.model_copy(
        update={
            "baseline_id": "evalbase_" + digest[:16],
            "baseline_semantic_hash": digest,
        }
    )
    policy = _policy(
        report,
        baseline,
        rules=(
            eval_api.RatioNoRegressionRuleV1(
                rule_id="outcome-no-regression",
                metric_id="runtime.outcome_accuracy.v1",
                severity=eval_api.GateRuleSeverity.NO_GO,
                on_unavailable=eval_api.GateUnavailableAction.LIMITATION,
            ),
        ),
    )

    result = eval_api.RegressionGateEngine().evaluate(policy, baseline, report)
    finding = next(
        item
        for item in result.findings
        if item.finding_code == "policy.metric_unavailable"
    )

    assert result.decision is eval_api.GateDecision.GO_WITH_LIMITATIONS
    assert isinstance(finding.current_value, eval_api.GateRatioValueV1)
    assert isinstance(finding.baseline_value, eval_api.GateUnavailableValueV1)


def test_decision_precedence_is_blocked_then_no_go_then_limitation_then_go():
    _, _, report = _report(RUNTIME_DATASET)
    baseline = _baseline(report)
    drifted_baseline = _baseline(report, revision="b" * 40)
    policy = _policy(
        report,
        baseline,
        rules=(
            eval_api.CountMaximumRuleV1(
                rule_id="steps-no-go",
                metric_id="runtime.observed_step_count.v1",
                severity=eval_api.GateRuleSeverity.NO_GO,
                maximum=0,
            ),
            eval_api.CountMaximumRuleV1(
                rule_id="checkpoints-limitation",
                metric_id="runtime.observed_checkpoint_count.v1",
                severity=eval_api.GateRuleSeverity.LIMITATION,
                maximum=0,
            ),
        ),
    )

    result = eval_api.RegressionGateEngine().evaluate(
        policy,
        drifted_baseline,
        report,
    )

    assert result.decision is eval_api.GateDecision.BLOCKED
    assert result.blocker_codes == ("input.baseline_binding_drift",)
    assert "policy.count_maximum_exceeded" in result.no_go_codes
    assert "policy.count_maximum_exceeded" in result.limitation_codes
