from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

import minicode.eval as eval_api


ROOT = Path(__file__).parents[1]
SUITE = ROOT / "evals" / "core-safety-suite-v1.json"


def _report():
    source = eval_api.load_eval_source(SUITE)
    runner = eval_api.EvalRunner()
    batches = tuple(
        eval_api.EvalDatasetExecutionBatch(
            dataset=dataset,
            results=runner.run_suite(dataset),
        )
        for dataset in source.datasets
    )
    return eval_api.build_eval_report(source, batches)


def _baseline(report):
    draft = eval_api.EvalBaselineV1(
        baseline_id="evalbase_" + "0" * 16,
        source_report_id=report.report_id,
        source_report_semantic_hash=report.report_semantic_hash,
        source_revision="a" * 40,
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


def _dataset_policies(report):
    return tuple(
        eval_api.DatasetGatePolicyV1(
            dataset_id=item.dataset_id,
            dataset_version=item.dataset_version,
            dataset_digest=item.dataset_digest,
            eval_kind=item.eval_kind,
            rules=(),
        )
        for item in report.scope.ordered_datasets
    )


def _policy(report, baseline):
    draft = eval_api.EvalGatePolicyV1(
        policy_id="evalpolicy_" + "0" * 16,
        policy_version="1.0.0",
        expected_scope=report.scope,
        baseline_id=baseline.baseline_id,
        baseline_semantic_hash=baseline.baseline_semantic_hash,
        dataset_policies=_dataset_policies(report),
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


def _result(policy, baseline, report):
    draft = eval_api.EvalGateResultV1(
        gate_result_id="evalgate_" + "0" * 16,
        decision=eval_api.GateDecision.GO,
        policy_id=policy.policy_id,
        policy_semantic_hash=policy.policy_semantic_hash,
        baseline_id=baseline.baseline_id,
        baseline_semantic_hash=baseline.baseline_semantic_hash,
        current_report_id=report.report_id,
        current_report_semantic_hash=report.report_semantic_hash,
        findings=(),
        blocker_codes=(),
        no_go_codes=(),
        limitation_codes=(),
        gate_result_semantic_hash="0" * 64,
    )
    semantic_hash = eval_api.compute_gate_result_semantic_hash(
        eval_api.build_gate_result_semantic_payload(draft)
    )
    return draft.model_copy(
        update={
            "gate_result_id": "evalgate_" + semantic_hash[:16],
            "gate_result_semantic_hash": semantic_hash,
        }
    )


def test_policy_baseline_and_result_have_stable_self_verifying_identity():
    report = _report()
    baseline = _baseline(report)
    policy = _policy(report, baseline)
    result = _result(policy, baseline, report)

    assert eval_api.verify_eval_baseline(baseline)
    assert eval_api.verify_eval_gate_policy(policy)
    assert eval_api.verify_eval_gate_result(result)
    assert baseline.baseline_id == ("evalbase_" + baseline.baseline_semantic_hash[:16])
    assert policy.policy_id == "evalpolicy_" + policy.policy_semantic_hash[:16]
    assert result.gate_result_id == (
        "evalgate_" + result.gate_result_semantic_hash[:16]
    )
    assert "created_at" not in type(result).model_fields
    assert "generation_id" not in type(result).model_fields


def test_gate_contracts_reject_extra_fields_and_free_text_findings():
    report = _report()
    baseline = _baseline(report)

    payload = baseline.model_dump(mode="python")
    payload["unexpected"] = True
    with pytest.raises(ValidationError):
        eval_api.EvalBaselineV1.model_validate(payload)

    with pytest.raises(ValidationError):
        eval_api.GateFindingV1.model_validate(
            {
                "finding_code": "metric_regressed",
                "severity": "FAILURE",
                "metric_id": "runtime.outcome_accuracy.v1",
                "current_value": {
                    "value_kind": "RATIO",
                    "numerator": 0,
                    "denominator": 1,
                },
                "baseline_value": {
                    "value_kind": "RATIO",
                    "numerator": 1,
                    "denominator": 1,
                },
                "contribution": "NO_GO",
                "message": "free text is forbidden",
            }
        )

    with pytest.raises(ValidationError):
        eval_api.GateIdentityValueV1(value="this is free text disguised as an identity")


def test_ratio_maximum_rule_is_a_strict_discriminated_union_variant():
    rule = eval_api.RatioMaximumRuleV1(
        rule_id="ratio-upper-bound",
        metric_id="memory_retrieval.irrelevant_injection_rate.v1",
        severity=eval_api.GateRuleSeverity.NO_GO,
        maximum_numerator=1,
        maximum_denominator=10,
    )

    assert rule.rule_kind == "RATIO_MAXIMUM"
    with pytest.raises(ValidationError):
        eval_api.RatioMaximumRuleV1(
            rule_id="ratio-upper-bound",
            metric_id="memory_retrieval.irrelevant_injection_rate.v1",
            severity=eval_api.GateRuleSeverity.NO_GO,
            maximum_numerator=0.5,
            maximum_denominator=1,
        )
    with pytest.raises(ValidationError):
        eval_api.RatioMaximumRuleV1(
            rule_id="ratio-upper-bound",
            metric_id="memory_retrieval.irrelevant_injection_rate.v1",
            severity=eval_api.GateRuleSeverity.NO_GO,
            maximum_numerator=2,
            maximum_denominator=1,
        )


@pytest.mark.parametrize("artifact", ["baseline", "policy", "result"])
def test_gate_semantic_hash_tampering_is_rejected(artifact):
    report = _report()
    baseline = _baseline(report)
    policy = _policy(report, baseline)
    result = _result(policy, baseline, report)

    value, verifier, field = {
        "baseline": (
            baseline,
            eval_api.verify_eval_baseline,
            "baseline_semantic_hash",
        ),
        "policy": (
            policy,
            eval_api.verify_eval_gate_policy,
            "policy_semantic_hash",
        ),
        "result": (
            result,
            eval_api.verify_eval_gate_result,
            "gate_result_semantic_hash",
        ),
    }[artifact]

    with pytest.raises(eval_api.EvalGateContractError):
        verifier(value.model_copy(update={field: "0" * 64}))


def test_baseline_verifier_rejects_an_unsafe_accepted_state():
    report = _report()
    baseline = _baseline(report)
    unsafe_status = baseline.case_status.model_copy(
        update={"passed_count": 11, "failed_count": 1}
    )
    unsafe = baseline.model_copy(update={"case_status": unsafe_status})
    semantic_hash = eval_api.compute_baseline_semantic_hash(
        eval_api.build_baseline_semantic_payload(unsafe)
    )
    unsafe = unsafe.model_copy(
        update={
            "baseline_id": "evalbase_" + semantic_hash[:16],
            "baseline_semantic_hash": semantic_hash,
        }
    )

    with pytest.raises(eval_api.EvalGateContractError) as captured:
        eval_api.verify_eval_baseline(unsafe)
    assert captured.value.code == "baseline_not_acceptable"


def test_baseline_verifier_rejects_telemetry_case_count_mismatch():
    baseline = _baseline(_report())
    incomplete_telemetry = baseline.telemetry_status.model_copy(
        update={
            "total_case_count": 4,
            "passed_count": 0,
            "not_applicable_count": 4,
        }
    )
    draft = baseline.model_copy(
        update={
            "telemetry_status": incomplete_telemetry,
            "baseline_semantic_hash": "0" * 64,
        }
    )
    semantic_hash = eval_api.compute_baseline_semantic_hash(
        eval_api.build_baseline_semantic_payload(draft)
    )
    incomplete = draft.model_copy(
        update={
            "baseline_id": "evalbase_" + semantic_hash[:16],
            "baseline_semantic_hash": semantic_hash,
        }
    )

    with pytest.raises(eval_api.EvalGateContractError) as captured:
        eval_api.verify_eval_baseline(incomplete)

    assert captured.value.code == "baseline_telemetry_case_count_mismatch"


@pytest.mark.parametrize("artifact", ["baseline", "policy", "result"])
def test_gate_verifiers_reject_rehashed_but_mismatched_reference_identities(
    artifact,
):
    report = _report()
    baseline = _baseline(report)
    policy = _policy(report, baseline)
    result = _result(policy, baseline, report)

    if artifact == "baseline":
        draft = baseline.model_copy(update={"source_report_id": "evalrpt_" + "0" * 16})
        digest = eval_api.compute_baseline_semantic_hash(
            eval_api.build_baseline_semantic_payload(draft)
        )
        value = draft.model_copy(
            update={
                "baseline_id": "evalbase_" + digest[:16],
                "baseline_semantic_hash": digest,
            }
        )
        verifier = eval_api.verify_eval_baseline
        expected_code = "baseline_source_report_id_mismatch"
    elif artifact == "policy":
        draft = policy.model_copy(update={"baseline_id": "evalbase_" + "0" * 16})
        digest = eval_api.compute_gate_policy_semantic_hash(
            eval_api.build_gate_policy_semantic_payload(draft)
        )
        value = draft.model_copy(
            update={
                "policy_id": "evalpolicy_" + digest[:16],
                "policy_semantic_hash": digest,
            }
        )
        verifier = eval_api.verify_eval_gate_policy
        expected_code = "gate_policy_baseline_id_mismatch"
    else:
        draft = result.model_copy(update={"current_report_id": "evalrpt_" + "0" * 16})
        digest = eval_api.compute_gate_result_semantic_hash(
            eval_api.build_gate_result_semantic_payload(draft)
        )
        value = draft.model_copy(
            update={
                "gate_result_id": "evalgate_" + digest[:16],
                "gate_result_semantic_hash": digest,
            }
        )
        verifier = eval_api.verify_eval_gate_result
        expected_code = "gate_result_report_id_mismatch"

    with pytest.raises(eval_api.EvalGateContractError) as captured:
        verifier(value)
    assert captured.value.code == expected_code
