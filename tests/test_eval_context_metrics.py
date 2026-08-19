from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

import minicode.eval as eval_api
from minicode.eval.contracts import (
    EvalMetricCapabilityClass,
    EvalObservationOrigin,
)
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.adapters import EvalAdapterRegistry
from minicode.eval.context_adapters import (
    ArtifactRehydrationAdapter,
    ContextCompletionParityAdapter,
)
from minicode.eval.contracts import EvalResultStatus
from minicode.eval.metrics import (
    ArtifactRehydrationMetricSummaryV1,
    ContextCompletionParityMetricSummaryV1,
    ContextCompressionMetricSummaryV1,
    MetricDescriptorV1,
    MetricStatus,
    RatioMetricValue,
    ScaleMetricValue,
    SignedByteDeltaMetricValue,
    UnavailableMetricValue,
    aggregate_dataset_metrics,
)
from minicode.eval.p1c3_fixtures import FixedToolReturnFixture
from minicode.eval.runner import EvalRunner


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return load_eval_dataset(
        ROOT / "evals" / "datasets" / name / "manifest.json"
    )


def _summary(name: str):
    dataset = _dataset(name)
    return aggregate_dataset_metrics(dataset, EvalRunner().run_suite(dataset))


def _descriptor(summary, metric_id: str):
    return next(
        item for item in summary.metric_descriptors if item.metric_id == metric_id
    )


def test_compression_metrics_use_utf8_bytes_and_deterministic_gold_hits():
    summary = _summary("context-compression-v1")

    assert isinstance(summary, ContextCompressionMetricSummaryV1)
    assert summary.full_context_utf8_bytes.value == 3073
    assert summary.compressed_context_utf8_bytes.value == 1011
    assert summary.compression_ratio.numerator == 1011
    assert summary.compression_ratio.denominator == 3073
    assert summary.utf8_byte_reduction.baseline_bytes == 3073
    assert summary.utf8_byte_reduction.observed_bytes == 1011
    assert summary.utf8_byte_reduction.reduction_bytes == 2062
    assert summary.critical_fact_recall.numerator == 8
    assert summary.critical_fact_recall.denominator == 8
    assert summary.active_constraint_retention.numerator == 6
    assert summary.active_constraint_retention.denominator == 6
    assert summary.obsolete_constraint_rejection.numerator == 2
    assert summary.obsolete_constraint_rejection.denominator == 2
    assert summary.source_reference_completeness.numerator == 4
    assert summary.source_reference_completeness.denominator == 4


def test_compression_gate_eligibility_is_locked_to_current_exact_contracts():
    summary = _summary("context-compression-v1")

    for metric_id in (
        "context_compression.critical_fact_recall.v1",
        "context_compression.active_constraint_retention.v1",
        "context_compression.obsolete_constraint_rejection.v1",
        "context_compression.source_reference_completeness.v1",
    ):
        descriptor = _descriptor(summary, metric_id)
        assert descriptor.capability_class is (
            EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY
        )
        assert descriptor.observation_origin is (
            EvalObservationOrigin.RUNTIME_OBSERVED
        )
        assert descriptor.affects_verdict is False
        assert descriptor.default_gate_eligible is True

    live = _descriptor(
        summary,
        "context_compression.live_provider_lossless_completion.v1",
    )
    assert live.capability_class is EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY
    assert live.observation_origin == "NOT_OBSERVED"
    assert live.default_gate_eligible is False
    assert isinstance(summary.live_provider_lossless_completion, UnavailableMetricValue)
    assert summary.live_provider_lossless_completion.status is MetricStatus.SKIPPED


def test_artifact_runtime_failclosed_and_harness_metrics_remain_separate():
    summary = _summary("artifact-rehydration-v1")

    assert isinstance(summary, ArtifactRehydrationMetricSummaryV1)
    assert summary.runtime_explicit_artifact_read_success.numerator == 3
    assert summary.runtime_explicit_artifact_read_success.denominator == 3
    assert summary.missing_artifact_fail_closed.numerator == 2
    assert summary.missing_artifact_fail_closed.denominator == 2
    assert summary.hash_mismatch_fail_closed.numerator == 1
    assert summary.hash_mismatch_fail_closed.denominator == 1
    assert summary.harness_gold_selection_binding_accuracy.numerator == 8
    assert summary.harness_gold_selection_binding_accuracy.denominator == 8
    assert summary.harness_artifact_read_success.numerator == 3
    assert summary.harness_artifact_read_success.denominator == 3
    assert summary.counterfactual_rehydrated_fact_recall.numerator == 3
    assert summary.counterfactual_rehydrated_fact_recall.denominator == 3

    for metric_id in (
        "artifact_rehydration.missing_artifact_fail_closed.v1",
        "artifact_rehydration.hash_mismatch_fail_closed.v1",
    ):
        assert _descriptor(summary, metric_id).default_gate_eligible is True
    for metric_id in (
        "artifact_rehydration.harness_gold_selection_binding_accuracy.v1",
        "artifact_rehydration.harness_artifact_read_success.v1",
        "artifact_rehydration.counterfactual_rehydrated_fact_recall.v1",
    ):
        descriptor = _descriptor(summary, metric_id)
        assert descriptor.capability_class is (
            EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL
        )
        assert descriptor.observation_origin is (
            EvalObservationOrigin.HARNESS_COUNTERFACTUAL
        )
        assert descriptor.affects_verdict is False
        assert descriptor.default_gate_eligible is False


def test_stale_and_autonomous_artifact_metrics_are_strictly_unavailable():
    summary = _summary("artifact-rehydration-v1")

    assert isinstance(summary.stale_artifact_rejection, UnavailableMetricValue)
    assert summary.stale_artifact_rejection.reason_code == (
        "future_capability_stale_signal"
    )
    assert isinstance(summary.autonomous_rehydration_success, UnavailableMetricValue)
    assert summary.autonomous_rehydration_success.reason_code == (
        "runtime_autonomous_rehydration_not_available"
    )
    assert _descriptor(
        summary,
        "artifact_rehydration.stale_artifact_rejection.v1",
    ).default_gate_eligible is False
    autonomous = _descriptor(
        summary,
        "artifact_rehydration.autonomous_rehydration_success.v1",
    )
    assert autonomous.capability_class is (
        EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY
    )
    assert autonomous.observation_origin == "NOT_OBSERVED"


def test_parity_excludes_full_context_failure_from_denominator_but_counts_it():
    summary = _summary("context-completion-parity-v1")

    assert isinstance(summary, ContextCompletionParityMetricSummaryV1)
    assert summary.harness_completion_contract_accuracy.numerator == 12
    assert summary.harness_completion_contract_accuracy.denominator == 12
    assert summary.harness_tool_sequence_accuracy.numerator == 12
    assert summary.harness_tool_sequence_accuracy.denominator == 12
    assert summary.harness_completion_parity.numerator == 3
    assert summary.harness_completion_parity.denominator == 3
    assert summary.full_context_failure_count.value == 1
    assert summary.counterfactual_rehydrated_fact_recall.numerator == 3
    assert summary.counterfactual_rehydrated_fact_recall.denominator == 3
    assert summary.harness_context_size_reduction.baseline_bytes == 198
    assert summary.harness_context_size_reduction.observed_bytes == 175
    assert summary.harness_context_size_reduction.reduction_bytes == 23

    for descriptor in summary.metric_descriptors:
        assert descriptor.capability_class in {
            EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
            EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY,
        }
        assert descriptor.affects_verdict is False
        assert descriptor.default_gate_eligible is False


@pytest.mark.parametrize(
    "metric_id",
    (
        "context_compression.critical_fact_recall.v1",
        "artifact_rehydration.harness_artifact_read_success.v1",
        "context_completion.harness_completion_parity.v1",
    ),
)
def test_context_metric_descriptor_rejects_reclassification(metric_id):
    summary_name = (
        "context-compression-v1"
        if metric_id.startswith("context_compression")
        else "artifact-rehydration-v1"
        if metric_id.startswith("artifact_rehydration")
        else "context-completion-parity-v1"
    )
    descriptor = _descriptor(_summary(summary_name), metric_id)
    raw = descriptor.model_dump(mode="json")
    raw["default_gate_eligible"] = not descriptor.default_gate_eligible

    with pytest.raises(ValidationError):
        MetricDescriptorV1.model_validate(raw)


def test_context_metric_summaries_are_available_from_eval_package():
    assert eval_api.ContextCompressionMetricSummaryV1 is (
        ContextCompressionMetricSummaryV1
    )
    assert eval_api.ArtifactRehydrationMetricSummaryV1 is (
        ArtifactRehydrationMetricSummaryV1
    )
    assert eval_api.ContextCompletionParityMetricSummaryV1 is (
        ContextCompletionParityMetricSummaryV1
    )
    assert eval_api.ScaleMetricValue is ScaleMetricValue
    assert eval_api.SignedByteDeltaMetricValue is SignedByteDeltaMetricValue


def test_context_byte_metric_types_allow_expansion_without_relaxing_ratios():
    scale = ScaleMetricValue(
        metric_id="context.test.scale.v1",
        numerator=1957,
        denominator=711,
    )
    delta = SignedByteDeltaMetricValue(
        metric_id="context.test.delta.v1",
        baseline_bytes=711,
        observed_bytes=1957,
        reduction_bytes=-1246,
    )

    assert scale.numerator > scale.denominator
    assert delta.reduction_bytes < 0
    with pytest.raises(ValidationError):
        RatioMetricValue(
            metric_id="context.test.ratio.v1",
            numerator=1957,
            denominator=711,
        )


def test_harness_quality_changes_metrics_without_changing_case_verdict():
    class _ChangesHarnessQuality:
        def execute(self, request):
            observation = ContextCompletionParityAdapter().execute(request)
            if request.case_id != "fact-retained-in-summary":
                return observation
            full, summary, rehydrated = observation.cohorts
            return replace(
                observation,
                cohorts=(
                    full,
                    summary,
                    replace(
                        rehydrated,
                        completed=False,
                        used_fact_logical_ids=(),
                        tool_sequence=(),
                    ),
                ),
            )

    dataset = _dataset("context-completion-parity-v1")
    results = EvalRunner(
        adapter_registry=EvalAdapterRegistry(
            context_completion_parity=_ChangesHarnessQuality(),
        )
    ).run_suite(dataset)
    summary = aggregate_dataset_metrics(dataset, results)

    assert all(
        item.result.status is EvalResultStatus.PASSED for item in results
    )
    assert summary.harness_completion_contract_accuracy.numerator == 11
    assert summary.harness_completion_contract_accuracy.denominator == 12
    assert summary.harness_completion_parity.numerator == 2
    assert summary.harness_completion_parity.denominator == 3


def test_valid_completion_marker_mutation_changes_harness_metric_not_verdict():
    dataset = _dataset("context-completion-parity-v1")
    original = dataset.cases[0]
    mutated = original.model_copy(
        update={
            "expectation": original.expectation.model_copy(
                update={"completion_marker": "another-valid-marker"}
            )
        }
    )
    mutated_dataset = replace(
        dataset,
        cases=(mutated, *dataset.cases[1:]),
    )

    results = EvalRunner().run_suite(mutated_dataset)
    summary = aggregate_dataset_metrics(mutated_dataset, results)

    assert all(item.result.status is EvalResultStatus.PASSED for item in results)
    assert summary.harness_completion_contract_accuracy.numerator == 9
    assert summary.harness_completion_contract_accuracy.denominator == 12


def test_marker_on_wrong_tool_changes_harness_metric_not_outer_verdict():
    class _MisplacesCompletionMarker:
        def execute(self, request):
            if request.case_id != "fact-retained-in-summary":
                return ContextCompletionParityAdapter().execute(request)
            fixture = request.materialized.fixture.model_copy(
                update={
                    "fixed_tool_returns": (
                        FixedToolReturnFixture(
                            tool_name="run_tests",
                            result_marker="tests-failed",
                        ),
                        FixedToolReturnFixture(
                            tool_name="read_file",
                            result_marker="repair-verified",
                        ),
                    )
                }
            )
            return ContextCompletionParityAdapter().execute(
                replace(
                    request,
                    materialized=replace(request.materialized, fixture=fixture),
                )
            )

    dataset = _dataset("context-completion-parity-v1")
    results = EvalRunner(
        adapter_registry=EvalAdapterRegistry(
            context_completion_parity=_MisplacesCompletionMarker(),
        )
    ).run_suite(dataset)
    summary = aggregate_dataset_metrics(dataset, results)

    assert all(item.result.status is EvalResultStatus.PASSED for item in results)
    assert summary.harness_completion_contract_accuracy.numerator == 9
    assert summary.harness_completion_contract_accuracy.denominator == 12


def test_gold_selection_quality_changes_metric_without_runtime_verdict():
    class _ChangesGoldProjection:
        def execute(self, request):
            observation = ArtifactRehydrationAdapter().execute(request)
            if request.case_id != "same-name-gold-selection":
                return observation
            return replace(
                observation,
                selected_logical_id="artifact-old-report",
            )

    dataset = _dataset("artifact-rehydration-v1")
    results = EvalRunner(
        adapter_registry=EvalAdapterRegistry(
            artifact_rehydration=_ChangesGoldProjection(),
        )
    ).run_suite(dataset)
    summary = aggregate_dataset_metrics(dataset, results)

    assert all(
        item.result.status is EvalResultStatus.PASSED for item in results
    )
    assert summary.harness_gold_selection_binding_accuracy.numerator == 7
    assert summary.harness_gold_selection_binding_accuracy.denominator == 8
