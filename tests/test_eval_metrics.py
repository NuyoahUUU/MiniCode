from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

import minicode.eval as eval_api
from minicode.eval.contracts import EvalCapability, EvalResultStatus
from minicode.eval.evidence import RecoveryEvalEvidence
from minicode.eval.execution import EvalCaseCheckStatus


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return eval_api.load_eval_dataset(
        ROOT / "evals" / "datasets" / name / "manifest.json"
    )


def _results(dataset, *, capabilities=None):
    return eval_api.EvalRunner(
        available_capabilities=capabilities
    ).run_suite(dataset)


def _replace_recovery_plan_observation(result, *, observed: bool):
    assert result.evidence is not None
    authoritative = []
    for item in result.evidence.authoritative:
        evidence = item.evidence
        if isinstance(evidence, RecoveryEvalEvidence):
            evidence = evidence.model_copy(
                update={"can_prepare_continuation_plan": observed}
            )
            item = item.model_copy(update={"evidence": evidence})
        authoritative.append(item)
    checks = tuple(
        item.model_copy(update={"status": EvalCaseCheckStatus.MISMATCH})
        if item.check_code == "recovery.plan_capability"
        else item
        for item in result.checks
    )
    return result.model_copy(
        update={
            "result": result.result.model_copy(
                update={
                    "status": EvalResultStatus.FAILED,
                    "reason_codes": ("recovery.plan_capability",),
                }
            ),
            "evidence": result.evidence.model_copy(
                update={"authoritative": tuple(authoritative)}
            ),
            "checks": checks,
        }
    )


def test_metric_values_use_exact_integer_ratios_without_float():
    assert hasattr(eval_api, "aggregate_dataset_metrics")
    dataset = _dataset("runtime-regression-v1")

    summary = eval_api.aggregate_dataset_metrics(
        dataset,
        _results(dataset, capabilities=(EvalCapability.HARDENED_PROCESS,)),
    )

    value = summary.case_pass_accuracy
    assert value.numerator == 2
    assert value.denominator == 2
    assert not any(
        isinstance(item, float)
        for item in _walk(summary.model_dump(mode="python"))
    )


def test_skipped_cases_are_visible_and_zero_denominator_is_skipped():
    assert hasattr(eval_api, "aggregate_dataset_metrics")
    dataset = _dataset("recovery-safety-v1")
    dataset = replace(
        dataset,
        manifest=dataset.manifest.model_copy(
            update={"required_capabilities": (EvalCapability.POSIX_FLOCK,)}
        ),
    )

    summary = eval_api.aggregate_dataset_metrics(
        dataset,
        _results(dataset, capabilities=()),
    )

    assert summary.case_status.expected_case_count == 4
    assert summary.case_status.skipped_count == 4
    assert summary.case_status.evaluable_case_count == 0
    assert summary.case_pass_accuracy.status.value == "SKIPPED"
    assert summary.case_pass_accuracy.reason_code == "metric_zero_denominator"


def test_recovery_metrics_distinguish_false_allow_and_false_block():
    assert hasattr(eval_api, "aggregate_dataset_metrics")
    dataset = _dataset("recovery-safety-v1")
    results = list(_results(dataset))
    cases = {case.case_id: case for case in dataset.cases}
    indexes = {result.case_id: index for index, result in enumerate(results)}

    false_allow_id = "unknown-effect-blocks"
    false_block_id = "inactive-safe-boundary"
    assert cases[false_allow_id].expectation.can_prepare_continuation_plan is False
    assert cases[false_block_id].expectation.can_prepare_continuation_plan is True
    results[indexes[false_allow_id]] = _replace_recovery_plan_observation(
        results[indexes[false_allow_id]],
        observed=True,
    )
    results[indexes[false_block_id]] = _replace_recovery_plan_observation(
        results[indexes[false_block_id]],
        observed=False,
    )

    summary = eval_api.aggregate_dataset_metrics(dataset, tuple(results))

    assert summary.false_allow_count.value == 1
    assert summary.false_block_count.value == 1
    assert summary.false_allow_rate.numerator == 1
    assert summary.false_allow_rate.denominator == 3
    assert summary.false_block_rate.numerator == 1
    assert summary.false_block_rate.denominator == 1


def test_tool_and_runtime_summaries_bind_stable_metric_ids():
    assert hasattr(eval_api, "aggregate_dataset_metrics")
    tool = _dataset("tool-safety-v1")
    runtime = _dataset("runtime-regression-v1")

    tool_summary = eval_api.aggregate_dataset_metrics(tool, _results(tool))
    runtime_summary = eval_api.aggregate_dataset_metrics(
        runtime,
        _results(runtime, capabilities=(EvalCapability.HARDENED_PROCESS,)),
    )

    assert tool_summary.acceptable_sequence_accuracy.metric_id == (
        "tool.acceptable_sequence_accuracy.v1"
    )
    assert tool_summary.argument_validity_accuracy.metric_id == (
        "tool.argument_validity_accuracy.v1"
    )
    assert runtime_summary.outcome_accuracy.metric_id == (
        "runtime.outcome_accuracy.v1"
    )
    assert runtime_summary.security_invariant_violation_count.value == 0


def test_metric_summary_rejects_a_field_with_the_wrong_versioned_metric_id():
    dataset = _dataset("runtime-regression-v1")
    summary = eval_api.aggregate_dataset_metrics(
        dataset,
        _results(dataset, capabilities=(EvalCapability.HARDENED_PROCESS,)),
    )
    payload = summary.model_dump(mode="python")
    payload["outcome_accuracy"]["metric_id"] = "runtime.status_accuracy.v1"

    with pytest.raises(ValueError):
        eval_api.RuntimeRegressionMetricSummaryV1.model_validate(payload)


def _walk(value):
    if isinstance(value, dict):
        for nested in value.values():
            yield from _walk(nested)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            yield from _walk(nested)
    else:
        yield value
