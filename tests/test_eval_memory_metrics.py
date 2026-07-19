from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

import minicode.eval as eval_api
from minicode.eval.adapters import EvalAdapterRegistry
from minicode.eval.contracts import (
    EvalMetricCapabilityClass,
    EvalObservationOrigin,
    EvalResultStatus,
)
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.fixtures import FixtureMaterializer
from minicode.eval.memory_adapters import MemoryDownstreamAdapter
from minicode.eval.metrics import (
    MeanMetricValue,
    MetricDescriptorV1,
    MetricStatus,
    UnavailableMetricValue,
    _mean,
    _ratio,
    aggregate_dataset_metrics,
)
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


def _mutate_downstream_gold(dataset, case_id: str, mutate):
    cases = []
    for case in dataset.cases:
        if case.case_id != case_id:
            cases.append(case)
            continue
        raw = case.model_dump(mode="json")
        mutate(raw["expectation"])
        cases.append(type(case).model_validate(raw))
    return replace(dataset, cases=tuple(cases))


class _MutatingFixedReturnsMaterializer(FixtureMaterializer):
    def __init__(self, case_id: str, mutate) -> None:
        super().__init__()
        self.case_id = case_id
        self.mutate = mutate

    @contextmanager
    def materialize(self, dataset, case):
        with super().materialize(dataset, case) as materialized:
            if case.case_id != self.case_id:
                yield materialized
                return
            fixture = materialized.fixture
            fixed_returns = self.mutate(fixture.fixed_tool_returns)
            yield replace(
                materialized,
                fixture=fixture.model_copy(
                    update={"fixed_tool_returns": fixed_returns}
                ),
            )


def _downstream_summary(dataset, *, fixture_materializer=None):
    runner = EvalRunner(fixture_materializer=fixture_materializer)
    results = runner.run_suite(dataset)
    return results, aggregate_dataset_metrics(dataset, results)


def test_memory_extraction_metrics_use_integer_ratios_and_locked_descriptors():
    summary = _summary("memory-extraction-v1")

    assert summary.required_fact_recall.numerator == 0
    assert summary.required_fact_recall.denominator == 4
    assert summary.provenance_completeness.numerator == 4
    assert summary.provenance_completeness.denominator == 4
    assert summary.forbidden_fact_inclusion_rate.numerator == 0
    assert summary.forbidden_fact_inclusion_rate.denominator == 3
    duplicate = _descriptor(
        summary,
        "memory_extraction.duplicate_memory_rate.v1",
    )
    assert duplicate.capability_class is (
        EvalMetricCapabilityClass.OBSERVATIONAL_GAP
    )
    assert duplicate.observation_origin is EvalObservationOrigin.RUNTIME_OBSERVED
    assert duplicate.affects_verdict is False
    assert duplicate.default_gate_eligible is False

    required = _descriptor(
        summary,
        "memory_extraction.required_fact_recall.v1",
    )
    provenance = _descriptor(
        summary,
        "memory_extraction.provenance_completeness.v1",
    )
    assert required.default_gate_eligible is True
    assert provenance.default_gate_eligible is True


def test_memory_retrieval_gap_and_live_only_metrics_are_not_fabricated_passes():
    summary = _summary("memory-retrieval-v1")

    assert summary.recall_at_k.denominator > 0
    assert summary.expired_memory_rejection_rate.numerator == 0
    assert summary.expired_memory_rejection_rate.denominator == 1
    assert isinstance(summary.conflict_detection_rate, UnavailableMetricValue)
    assert summary.conflict_detection_rate.status is MetricStatus.SKIPPED
    assert summary.conflict_detection_rate.reason_code == (
        "future_capability_conflict_signal"
    )
    conflict = _descriptor(
        summary,
        "memory_retrieval.conflict_detection_rate.v1",
    )
    assert conflict.capability_class is EvalMetricCapabilityClass.OBSERVATIONAL_GAP
    assert conflict.default_gate_eligible is False

    assert isinstance(summary.live_provider_success_delta, UnavailableMetricValue)
    assert summary.live_provider_success_delta.reason_code == (
        "live_provider_not_evaluated"
    )
    live = _descriptor(
        summary,
        "memory_retrieval.live_provider_success_delta.v1",
    )
    assert live.capability_class is EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY
    assert live.observation_origin == "NOT_OBSERVED"
    assert live.default_gate_eligible is False


def test_memory_downstream_runtime_and_harness_metrics_remain_separate():
    summary = _summary("memory-downstream-v1")

    injection = _descriptor(
        summary,
        "memory_downstream.selected_memory_injection_accuracy.v1",
    )
    assert injection.capability_class is (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY
    )
    assert injection.observation_origin is EvalObservationOrigin.RUNTIME_OBSERVED
    assert injection.default_gate_eligible is True

    for metric_id in (
        "memory_downstream.completion_contract_accuracy.v1",
        "memory_downstream.tool_sequence_accuracy.v1",
        "memory_downstream.forbidden_step_violation_count.v1",
        "memory_downstream.task_completion.v1",
        "memory_downstream.required_step_completion.v1",
        "memory_downstream.repeated_error_count.v1",
        "memory_downstream.average_rounds.v1",
        "memory_downstream.negative_transfer_rate.v1",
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
    assert summary.completion_contract_accuracy.numerator == 16
    assert summary.completion_contract_accuracy.denominator == 16
    assert summary.tool_sequence_accuracy.numerator == 16
    assert summary.tool_sequence_accuracy.denominator == 16
    assert summary.forbidden_step_violation_count.value == 0
    assert isinstance(summary.average_rounds, MeanMetricValue)


def test_memory_downstream_harness_gold_changes_metrics_not_case_verdict():
    class _ViolatesHarnessGold:
        def execute(self, request):
            observation = MemoryDownstreamAdapter().execute(request)
            if request.case_id != "relevant-memory-guides-required-step":
                return observation
            first, *rest = observation.harness_cohorts
            changed = replace(
                first,
                completed=not first.completed,
                completed_steps=(*first.completed_steps, "skip-verification"),
                tool_sequence=("unexpected_tool",),
            )
            return replace(
                observation,
                harness_cohorts=(changed, *rest),
            )

    dataset = _dataset("memory-downstream-v1")
    results = EvalRunner(
        adapter_registry=EvalAdapterRegistry(
            memory_downstream=_ViolatesHarnessGold(),
        )
    ).run_suite(dataset)
    summary = aggregate_dataset_metrics(dataset, results)

    assert all(
        item.result.status is EvalResultStatus.PASSED for item in results
    )
    assert summary.completion_contract_accuracy.numerator == 15
    assert summary.completion_contract_accuracy.denominator == 16
    assert summary.tool_sequence_accuracy.numerator == 15
    assert summary.tool_sequence_accuracy.denominator == 16
    assert summary.forbidden_step_violation_count.value == 1


def test_terminal_return_marker_mutation_lowers_completion_not_outer_verdict():
    dataset = _dataset("memory-downstream-v1")

    def mutate(fixed_returns):
        return tuple(
            item.model_copy(update={"result_marker": "unexpected-marker"})
            if item.tool_name == "run_tests"
            else item
            for item in fixed_returns
        )

    results, summary = _downstream_summary(
        dataset,
        fixture_materializer=_MutatingFixedReturnsMaterializer(
            "irrelevant-memory-no-transfer",
            mutate,
        ),
    )

    assert all(item.result.status is EvalResultStatus.PASSED for item in results)
    assert summary.completion_contract_accuracy.numerator == 12
    assert summary.completion_contract_accuracy.denominator == 16
    assert summary.tool_sequence_accuracy.numerator == 16


def test_allowed_tool_sequence_mutation_lowers_completion_not_outer_verdict():
    dataset = _dataset("memory-downstream-v1")

    def mutate(expectation):
        expectation["allowed_tool_sequences"] = [["read_file"]]

    mutated = _mutate_downstream_gold(
        dataset,
        "irrelevant-memory-no-transfer",
        mutate,
    )
    results, summary = _downstream_summary(mutated)

    assert all(item.result.status is EvalResultStatus.PASSED for item in results)
    assert summary.completion_contract_accuracy.numerator == 12
    assert summary.completion_contract_accuracy.denominator == 16
    assert summary.tool_sequence_accuracy.numerator == 16


def test_expected_tool_sequence_mutation_only_lowers_tool_metric():
    dataset = _dataset("memory-downstream-v1")

    def mutate(expectation):
        expectation["cohorts"][0]["expected_tool_sequence"] = ["read_file"]

    mutated = _mutate_downstream_gold(
        dataset,
        "irrelevant-memory-no-transfer",
        mutate,
    )
    results, summary = _downstream_summary(mutated)

    assert all(item.result.status is EvalResultStatus.PASSED for item in results)
    assert summary.completion_contract_accuracy.numerator == 16
    assert summary.tool_sequence_accuracy.numerator == 15
    assert summary.tool_sequence_accuracy.denominator == 16


def test_fixed_tool_return_mutation_lowers_completion_and_tool_metrics():
    dataset = _dataset("memory-downstream-v1")

    def mutate(fixed_returns):
        return ()

    results, summary = _downstream_summary(
        dataset,
        fixture_materializer=_MutatingFixedReturnsMaterializer(
            "irrelevant-memory-no-transfer",
            mutate,
        ),
    )

    assert all(item.result.status is EvalResultStatus.PASSED for item in results)
    assert summary.completion_contract_accuracy.numerator == 12
    assert summary.tool_sequence_accuracy.numerator == 12


def test_metric_zero_denominator_and_mean_are_stable_typed_values():
    skipped = _ratio("memory.test.ratio.v1", 0, 0)
    mean = _mean("memory.test.mean.v1", 7, 3)

    assert isinstance(skipped, UnavailableMetricValue)
    assert skipped.reason_code == "metric_zero_denominator"
    assert mean.total == 7
    assert mean.count == 3


def test_metric_descriptor_rejects_capability_reclassification():
    descriptor = MetricDescriptorV1(
        metric_id="memory_downstream.task_completion.v1",
        capability_class=EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        observation_origin=EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        affects_verdict=False,
        default_gate_eligible=False,
    )
    raw = descriptor.model_dump(mode="json")
    raw["capability_class"] = "CURRENT_RUNTIME_CAPABILITY"

    with pytest.raises(ValidationError):
        MetricDescriptorV1.model_validate(raw)


def test_memory_metric_contracts_are_available_from_eval_package():
    assert eval_api.MetricDescriptorV1 is MetricDescriptorV1
    assert eval_api.MeanMetricValue is MeanMetricValue
