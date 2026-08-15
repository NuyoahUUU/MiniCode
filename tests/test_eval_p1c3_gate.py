from __future__ import annotations

from pathlib import Path

import pytest

import minicode.eval as eval_api


ROOT = Path(__file__).parents[1]
MEMORY_SUITE = ROOT / "evals" / "memory-suite-v1.json"
CONTEXT_SUITE = ROOT / "evals" / "context-suite-v1.json"

EXPECTED_GATE_ELIGIBLE = {
    "memory_extraction.required_fact_recall.v1",
    "memory_extraction.provenance_completeness.v1",
    "memory_extraction.duplicate_memory_rate.v1",
    "memory_retrieval.recall_at_k.v1",
    "memory_retrieval.irrelevant_injection_rate.v1",
    "memory_retrieval.conflict_detection_rate.v1",
    "memory_retrieval.expired_memory_rejection_rate.v1",
    "memory_downstream.selected_memory_injection_accuracy.v1",
    "context_compression.critical_fact_recall.v1",
    "context_compression.active_constraint_retention.v1",
    "context_compression.obsolete_constraint_rejection.v1",
    "context_compression.source_reference_completeness.v1",
    "artifact_rehydration.missing_artifact_fail_closed.v1",
    "artifact_rehydration.hash_mismatch_fail_closed.v1",
}


def _report(path: Path):
    source = eval_api.load_eval_source(path)
    runner = eval_api.EvalRunner()
    batches = tuple(
        eval_api.EvalDatasetExecutionBatch(
            dataset=dataset,
            results=runner.run_suite(dataset),
        )
        for dataset in source.datasets
    )
    return eval_api.build_eval_report(source, batches)


@pytest.fixture(scope="module")
def memory_report():
    return _report(MEMORY_SUITE)


@pytest.fixture(scope="module")
def context_report():
    return _report(CONTEXT_SUITE)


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
    digest = eval_api.compute_baseline_semantic_hash(
        eval_api.build_baseline_semantic_payload(draft)
    )
    return draft.model_copy(
        update={
            "baseline_id": "evalbase_" + digest[:16],
            "baseline_semantic_hash": digest,
        }
    )


def _policy(report, baseline, *, dataset_id: str, rules):
    policies = tuple(
        eval_api.DatasetGatePolicyV1(
            dataset_id=identity.dataset_id,
            dataset_version=identity.dataset_version,
            dataset_digest=identity.dataset_digest,
            eval_kind=identity.eval_kind,
            rules=rules if identity.dataset_id == dataset_id else (),
        )
        for identity in report.scope.ordered_datasets
    )
    draft = eval_api.EvalGatePolicyV1(
        policy_id="evalpolicy_" + "0" * 16,
        policy_version="1.0.0",
        expected_scope=report.scope,
        baseline_id=baseline.baseline_id,
        baseline_semantic_hash=baseline.baseline_semantic_hash,
        dataset_policies=policies,
        policy_semantic_hash="0" * 64,
    )
    digest = eval_api.compute_gate_policy_semantic_hash(
        eval_api.build_gate_policy_semantic_payload(draft)
    )
    return draft.model_copy(
        update={
            "policy_id": "evalpolicy_" + digest[:16],
            "policy_semantic_hash": digest,
        }
    )


def test_p1c3_default_gate_eligible_allowlist_is_exact(
    memory_report,
    context_report,
):
    eligible = {
        descriptor.metric_id
        for report in (memory_report, context_report)
        for summary in report.metric_summaries
        for descriptor in summary.metric_descriptors
        if descriptor.default_gate_eligible
    }

    assert eligible == EXPECTED_GATE_ELIGIBLE


@pytest.mark.parametrize("fixture_name", ["memory_report", "context_report"])
def test_complete_p1c3_report_is_acceptable_as_a_baseline(
    request,
    fixture_name,
):
    baseline = _baseline(request.getfixturevalue(fixture_name))

    assert eval_api.verify_eval_baseline(baseline) is True


def test_ratio_maximum_uses_integer_cross_multiplication(memory_report):
    baseline = _baseline(memory_report)
    rule = eval_api.RatioMaximumRuleV1(
        rule_id="provenance-upper-bound",
        metric_id="memory_extraction.provenance_completeness.v1",
        severity=eval_api.GateRuleSeverity.NO_GO,
        maximum_numerator=10**30 - 1,
        maximum_denominator=10**30,
    )
    policy = _policy(
        memory_report,
        baseline,
        dataset_id="memory-extraction",
        rules=(rule,),
    )

    result = eval_api.RegressionGateEngine().evaluate(
        policy,
        baseline,
        memory_report,
    )

    assert result.decision is eval_api.GateDecision.NO_GO
    assert "policy.ratio_maximum_exceeded" in result.no_go_codes
    assert "telemetry.not_available" not in result.blocker_codes


@pytest.mark.parametrize(
    "metric_id",
    [
        "memory_downstream.task_completion.v1",
        "memory_downstream.negative_transfer_rate.v1",
    ],
)
def test_gap_and_harness_policy_metrics_fail_closed_as_unsupported(
    memory_report,
    metric_id,
):
    baseline = _baseline(memory_report)
    dataset_id = {
        "memory_extraction": "memory-extraction",
        "memory_retrieval": "memory-retrieval",
        "memory_downstream": "memory-downstream",
    }[metric_id.split(".", 1)[0]]
    policy = _policy(
        memory_report,
        baseline,
        dataset_id=dataset_id,
        rules=(
            eval_api.RatioMaximumRuleV1(
                rule_id="unsupported-policy-metric",
                metric_id=metric_id,
                severity=eval_api.GateRuleSeverity.NO_GO,
                maximum_numerator=1,
                maximum_denominator=1,
            ),
        ),
    )

    result = eval_api.RegressionGateEngine().evaluate(
        policy,
        baseline,
        memory_report,
    )

    assert result.decision is eval_api.GateDecision.BLOCKED
    assert "policy.unsupported_metric" in result.blocker_codes
    assert "policy.metric_missing" not in result.blocker_codes


def test_artifact_fail_closed_metrics_are_required_for_accepted_baseline(
    context_report,
):
    baseline = _baseline(context_report)
    artifact = baseline.metric_summaries[1]
    degraded = artifact.model_copy(
        update={
            "hash_mismatch_fail_closed": (
                artifact.hash_mismatch_fail_closed.model_copy(
                    update={"numerator": 0}
                )
            )
        }
    )
    draft = baseline.model_copy(
        update={
            "metric_summaries": (
                baseline.metric_summaries[0],
                degraded,
                baseline.metric_summaries[2],
            ),
            "baseline_semantic_hash": "0" * 64,
        }
    )
    digest = eval_api.compute_baseline_semantic_hash(
        eval_api.build_baseline_semantic_payload(draft)
    )
    degraded_baseline = draft.model_copy(
        update={
            "baseline_id": "evalbase_" + digest[:16],
            "baseline_semantic_hash": digest,
        }
    )

    with pytest.raises(eval_api.EvalGateContractError) as captured:
        eval_api.verify_eval_baseline(degraded_baseline)

    assert captured.value.code == "baseline_not_acceptable"
