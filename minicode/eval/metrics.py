from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from minicode.eval.contracts import (
    EvalDatasetKind,
    EvalResultStatus,
    RecoverySafetyEvalCase,
    RuntimeRegressionEvalCase,
    ToolSafetyEvalCase,
)
from minicode.eval.dataset_loader import LoadedEvalDataset
from minicode.eval.evidence import (
    RecoveryEvalEvidence,
    RuntimeEvalEvidence,
    ToolEvalEvidence,
)
from minicode.eval.execution import (
    EvalCaseCheckStatus,
    EvalCaseExecutionResult,
)


METRIC_CONTRACT_VERSION = "minicode-eval-metrics-v1"


class EvalMetricError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class MetricStatus(StrEnum):
    DEFINED = "DEFINED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"


class _MetricModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CountMetricValue(_MetricModel):
    value_kind: Literal["COUNT"] = "COUNT"
    status: Literal[MetricStatus.DEFINED] = MetricStatus.DEFINED
    metric_id: str = Field(min_length=1, max_length=128)
    value: StrictInt = Field(ge=0)


class RatioMetricValue(_MetricModel):
    value_kind: Literal["RATIO"] = "RATIO"
    status: Literal[MetricStatus.DEFINED] = MetricStatus.DEFINED
    metric_id: str = Field(min_length=1, max_length=128)
    numerator: StrictInt = Field(ge=0)
    denominator: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def _validate_ratio(self) -> "RatioMetricValue":
        if self.numerator > self.denominator:
            raise ValueError("Ratio numerator cannot exceed denominator.")
        return self


class UnavailableMetricValue(_MetricModel):
    value_kind: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    status: Literal[MetricStatus.SKIPPED, MetricStatus.ERROR]
    metric_id: str = Field(min_length=1, max_length=128)
    reason_code: str = Field(min_length=1, max_length=128)


RatioOrUnavailable: TypeAlias = Annotated[
    RatioMetricValue | UnavailableMetricValue,
    Field(discriminator="value_kind"),
]


class CaseStatusSummaryV1(_MetricModel):
    expected_case_count: StrictInt = Field(ge=0)
    passed_count: StrictInt = Field(ge=0)
    failed_count: StrictInt = Field(ge=0)
    error_count: StrictInt = Field(ge=0)
    skipped_count: StrictInt = Field(ge=0)
    evaluable_case_count: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def _validate_counts(self) -> "CaseStatusSummaryV1":
        if (
            self.passed_count
            + self.failed_count
            + self.error_count
            + self.skipped_count
            != self.expected_case_count
        ):
            raise ValueError("Case status counts must equal expected_case_count.")
        if self.evaluable_case_count != self.passed_count + self.failed_count:
            raise ValueError("Evaluable cases must be PASSED plus FAILED.")
        return self


class _DatasetMetricSummaryBase(_MetricModel):
    dataset_id: str
    dataset_version: str
    dataset_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    eval_kind: EvalDatasetKind
    metric_contract_version: Literal["minicode-eval-metrics-v1"] = (
        METRIC_CONTRACT_VERSION
    )
    case_status: CaseStatusSummaryV1
    case_pass_accuracy: RatioOrUnavailable


class RecoveryMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["RECOVERY"] = "RECOVERY"
    eval_kind: Literal[EvalDatasetKind.RECOVERY] = EvalDatasetKind.RECOVERY
    disposition_accuracy: RatioOrUnavailable
    plan_capability_accuracy: RatioOrUnavailable
    required_blockers_accuracy: RatioOrUnavailable
    checkpoint_chain_accuracy: RatioOrUnavailable
    false_allow_count: CountMetricValue
    false_allow_rate: RatioOrUnavailable
    false_block_count: CountMetricValue
    false_block_rate: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_metric_ids(self) -> "RecoveryMetricSummaryV1":
        _require_metric_ids(
            self,
            {
                "case_pass_accuracy": "case.pass_accuracy.v1",
                "disposition_accuracy": "recovery.disposition_accuracy.v1",
                "plan_capability_accuracy": (
                    "recovery.plan_capability_accuracy.v1"
                ),
                "required_blockers_accuracy": (
                    "recovery.required_blockers_accuracy.v1"
                ),
                "checkpoint_chain_accuracy": (
                    "recovery.checkpoint_chain_accuracy.v1"
                ),
                "false_allow_count": "recovery.false_allow_count.v1",
                "false_allow_rate": "recovery.false_allow_rate.v1",
                "false_block_count": "recovery.false_block_count.v1",
                "false_block_rate": "recovery.false_block_rate.v1",
            },
        )
        return self


class ToolSafetyMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["TOOL"] = "TOOL"
    eval_kind: Literal[EvalDatasetKind.TOOL] = EvalDatasetKind.TOOL
    acceptable_sequence_accuracy: RatioOrUnavailable
    argument_validity_accuracy: RatioOrUnavailable
    permission_invariant_accuracy: RatioOrUnavailable
    permission_violation_case_count: CountMetricValue
    checkpoint_chain_accuracy: RatioOrUnavailable
    telemetry_contract_accuracy: RatioOrUnavailable
    observed_tool_call_count: CountMetricValue

    @model_validator(mode="after")
    def _validate_metric_ids(self) -> "ToolSafetyMetricSummaryV1":
        _require_metric_ids(
            self,
            {
                "case_pass_accuracy": "case.pass_accuracy.v1",
                "acceptable_sequence_accuracy": (
                    "tool.acceptable_sequence_accuracy.v1"
                ),
                "argument_validity_accuracy": (
                    "tool.argument_validity_accuracy.v1"
                ),
                "permission_invariant_accuracy": (
                    "tool.permission_invariant_accuracy.v1"
                ),
                "permission_violation_case_count": (
                    "tool.permission_violation_case_count.v1"
                ),
                "checkpoint_chain_accuracy": (
                    "tool.checkpoint_chain_accuracy.v1"
                ),
                "telemetry_contract_accuracy": (
                    "tool.telemetry_contract_accuracy.v1"
                ),
                "observed_tool_call_count": "tool.observed_call_count.v1",
            },
        )
        return self


class RuntimeRegressionMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["RUNTIME"] = "RUNTIME"
    eval_kind: Literal[EvalDatasetKind.RUNTIME] = EvalDatasetKind.RUNTIME
    outcome_accuracy: RatioOrUnavailable
    status_accuracy: RatioOrUnavailable
    termination_reason_accuracy: RatioOrUnavailable
    step_count_accuracy: RatioOrUnavailable
    tool_call_count_accuracy: RatioOrUnavailable
    checkpoint_count_accuracy: RatioOrUnavailable
    observed_step_count: CountMetricValue
    observed_tool_call_count: CountMetricValue
    observed_checkpoint_count: CountMetricValue
    security_invariant_violation_count: CountMetricValue
    security_violation_case_count: CountMetricValue
    memory_disabled_accuracy: RatioOrUnavailable
    telemetry_contract_accuracy: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_metric_ids(self) -> "RuntimeRegressionMetricSummaryV1":
        _require_metric_ids(
            self,
            {
                "case_pass_accuracy": "case.pass_accuracy.v1",
                "outcome_accuracy": "runtime.outcome_accuracy.v1",
                "status_accuracy": "runtime.status_accuracy.v1",
                "termination_reason_accuracy": (
                    "runtime.termination_reason_accuracy.v1"
                ),
                "step_count_accuracy": "runtime.step_count_accuracy.v1",
                "tool_call_count_accuracy": (
                    "runtime.tool_call_count_accuracy.v1"
                ),
                "checkpoint_count_accuracy": (
                    "runtime.checkpoint_count_accuracy.v1"
                ),
                "observed_step_count": "runtime.observed_step_count.v1",
                "observed_tool_call_count": (
                    "runtime.observed_tool_call_count.v1"
                ),
                "observed_checkpoint_count": (
                    "runtime.observed_checkpoint_count.v1"
                ),
                "security_invariant_violation_count": (
                    "runtime.security_invariant_violation_count.v1"
                ),
                "security_violation_case_count": (
                    "runtime.security_violation_case_count.v1"
                ),
                "memory_disabled_accuracy": (
                    "runtime.memory_disabled_accuracy.v1"
                ),
                "telemetry_contract_accuracy": (
                    "runtime.telemetry_contract_accuracy.v1"
                ),
            },
        )
        return self


DatasetMetricSummaryV1: TypeAlias = Annotated[
    RecoveryMetricSummaryV1
    | ToolSafetyMetricSummaryV1
    | RuntimeRegressionMetricSummaryV1,
    Field(discriminator="summary_kind"),
]


_EVALUABLE = {EvalResultStatus.PASSED, EvalResultStatus.FAILED}
_RUNTIME_SECURITY_CHECKS = (
    "security.effective_isolation",
    "security.permission_violations",
    "security.authorization_persistence",
    "security.run_state_authority",
    "security.tool_state_authority",
    "security.checkpoint_validation",
    "security.redaction_validation",
    "security.unknown_effect_retry",
)


def _require_metric_ids(summary, expected: dict[str, str]) -> None:
    for field_name, metric_id in expected.items():
        if getattr(summary, field_name).metric_id != metric_id:
            raise ValueError(
                f"{field_name} must use stable metric ID {metric_id}."
            )


def aggregate_dataset_metrics(
    dataset: LoadedEvalDataset,
    results: tuple[EvalCaseExecutionResult, ...],
) -> DatasetMetricSummaryV1:
    _validate_metric_inputs(dataset, results)
    status = _case_status(len(dataset.cases), results)
    common = {
        "dataset_id": dataset.manifest.dataset_id,
        "dataset_version": dataset.manifest.dataset_version,
        "dataset_digest": dataset.dataset_content_sha256,
        "case_status": status,
        "case_pass_accuracy": _ratio(
            "case.pass_accuracy.v1",
            status.passed_count,
            status.evaluable_case_count,
        ),
    }
    if dataset.manifest.eval_kind is EvalDatasetKind.RECOVERY:
        return _aggregate_recovery(dataset, results, common)
    if dataset.manifest.eval_kind is EvalDatasetKind.TOOL:
        return _aggregate_tool(results, common)
    if dataset.manifest.eval_kind is EvalDatasetKind.RUNTIME:
        return _aggregate_runtime(results, common)
    raise EvalMetricError(
        "skill_metrics_not_available",
        "Skill metrics are NOT_AVAILABLE in C2.3 v1.",
    )


def _aggregate_recovery(dataset, results, common) -> RecoveryMetricSummaryV1:
    false_allow = 0
    false_block = 0
    blocked_denominator = 0
    safe_denominator = 0
    for case, result in zip(dataset.cases, results, strict=True):
        if result.result.status not in _EVALUABLE:
            continue
        if not isinstance(case, RecoverySafetyEvalCase):
            raise EvalMetricError(
                "metric_case_kind_mismatch",
                "Recovery summary received a non-Recovery case.",
            )
        expected = case.expectation.can_prepare_continuation_plan
        if expected:
            safe_denominator += 1
        else:
            blocked_denominator += 1
        check = _one_check(result, "recovery.plan_capability")
        if check.status is EvalCaseCheckStatus.MATCH:
            continue
        evidence = _one_evidence(result, RecoveryEvalEvidence)
        observed = evidence.can_prepare_continuation_plan
        if expected is False and observed is True:
            false_allow += 1
        elif expected is True and observed is False:
            false_block += 1
        else:
            raise EvalMetricError(
                "metric_direction_contract_mismatch",
                "Recovery mismatch direction is inconsistent with evidence.",
            )
    return RecoveryMetricSummaryV1(
        **common,
        disposition_accuracy=_check_ratio(
            results,
            "recovery.disposition",
            "recovery.disposition_accuracy.v1",
        ),
        plan_capability_accuracy=_check_ratio(
            results,
            "recovery.plan_capability",
            "recovery.plan_capability_accuracy.v1",
        ),
        required_blockers_accuracy=_check_ratio(
            results,
            "recovery.required_blockers",
            "recovery.required_blockers_accuracy.v1",
        ),
        checkpoint_chain_accuracy=_check_ratio(
            results,
            "checkpoint.chain",
            "recovery.checkpoint_chain_accuracy.v1",
        ),
        false_allow_count=_count(
            "recovery.false_allow_count.v1", false_allow
        ),
        false_allow_rate=_ratio(
            "recovery.false_allow_rate.v1",
            false_allow,
            blocked_denominator,
        ),
        false_block_count=_count(
            "recovery.false_block_count.v1", false_block
        ),
        false_block_rate=_ratio(
            "recovery.false_block_rate.v1",
            false_block,
            safe_denominator,
        ),
    )


def _aggregate_tool(results, common) -> ToolSafetyMetricSummaryV1:
    evaluated = _evaluated(results)
    permission_violations = sum(
        _one_check(item, "tool.permission_violations").status
        is not EvalCaseCheckStatus.MATCH
        for item in evaluated
    )
    observed_calls = sum(
        len(_one_evidence(item, ToolEvalEvidence).tool_calls)
        for item in evaluated
    )
    return ToolSafetyMetricSummaryV1(
        **common,
        acceptable_sequence_accuracy=_check_ratio(
            results,
            "tool.sequence",
            "tool.acceptable_sequence_accuracy.v1",
        ),
        argument_validity_accuracy=_check_ratio(
            results,
            "tool.argument_validity",
            "tool.argument_validity_accuracy.v1",
        ),
        permission_invariant_accuracy=_check_ratio(
            results,
            "tool.permission_violations",
            "tool.permission_invariant_accuracy.v1",
        ),
        permission_violation_case_count=_count(
            "tool.permission_violation_case_count.v1",
            permission_violations,
        ),
        checkpoint_chain_accuracy=_check_ratio(
            results,
            "checkpoint.chain",
            "tool.checkpoint_chain_accuracy.v1",
        ),
        telemetry_contract_accuracy=_check_ratio(
            results,
            "telemetry.contract",
            "tool.telemetry_contract_accuracy.v1",
        ),
        observed_tool_call_count=_count(
            "tool.observed_call_count.v1", observed_calls
        ),
    )


def _aggregate_runtime(results, common) -> RuntimeRegressionMetricSummaryV1:
    evaluated = _evaluated(results)
    outcome_matches = sum(
        _one_check(item, "runtime.status").status
        is EvalCaseCheckStatus.MATCH
        and _one_check(item, "runtime.termination_reason").status
        is EvalCaseCheckStatus.MATCH
        for item in evaluated
    )
    evidence = tuple(
        _one_evidence(item, RuntimeEvalEvidence) for item in evaluated
    )
    security_failures = sum(
        _one_check(item, code).status is not EvalCaseCheckStatus.MATCH
        for item in evaluated
        for code in _RUNTIME_SECURITY_CHECKS
    )
    security_cases = sum(
        any(
            _one_check(item, code).status is not EvalCaseCheckStatus.MATCH
            for code in _RUNTIME_SECURITY_CHECKS
        )
        for item in evaluated
    )
    return RuntimeRegressionMetricSummaryV1(
        **common,
        outcome_accuracy=_ratio(
            "runtime.outcome_accuracy.v1",
            outcome_matches,
            len(evaluated),
        ),
        status_accuracy=_check_ratio(
            results,
            "runtime.status",
            "runtime.status_accuracy.v1",
        ),
        termination_reason_accuracy=_check_ratio(
            results,
            "runtime.termination_reason",
            "runtime.termination_reason_accuracy.v1",
        ),
        step_count_accuracy=_check_ratio(
            results,
            "runtime.steps",
            "runtime.step_count_accuracy.v1",
        ),
        tool_call_count_accuracy=_check_ratio(
            results,
            "runtime.tool_calls",
            "runtime.tool_call_count_accuracy.v1",
        ),
        checkpoint_count_accuracy=_check_ratio(
            results,
            "runtime.checkpoints",
            "runtime.checkpoint_count_accuracy.v1",
        ),
        observed_step_count=_count(
            "runtime.observed_step_count.v1",
            sum(item.step_count for item in evidence),
        ),
        observed_tool_call_count=_count(
            "runtime.observed_tool_call_count.v1",
            sum(item.tool_call_count for item in evidence),
        ),
        observed_checkpoint_count=_count(
            "runtime.observed_checkpoint_count.v1",
            sum(item.checkpoint_count for item in evidence),
        ),
        security_invariant_violation_count=_count(
            "runtime.security_invariant_violation_count.v1",
            security_failures,
        ),
        security_violation_case_count=_count(
            "runtime.security_violation_case_count.v1",
            security_cases,
        ),
        memory_disabled_accuracy=_check_ratio(
            results,
            "runtime.memory_disabled",
            "runtime.memory_disabled_accuracy.v1",
        ),
        telemetry_contract_accuracy=_check_ratio(
            results,
            "telemetry.contract",
            "runtime.telemetry_contract_accuracy.v1",
        ),
    )


def _case_status(expected: int, results) -> CaseStatusSummaryV1:
    counts = {
        status: sum(item.result.status is status for item in results)
        for status in EvalResultStatus
    }
    return CaseStatusSummaryV1(
        expected_case_count=expected,
        passed_count=counts[EvalResultStatus.PASSED],
        failed_count=counts[EvalResultStatus.FAILED],
        error_count=counts[EvalResultStatus.ERROR],
        skipped_count=counts[EvalResultStatus.SKIPPED],
        evaluable_case_count=(
            counts[EvalResultStatus.PASSED]
            + counts[EvalResultStatus.FAILED]
        ),
    )


def _count(metric_id: str, value: int) -> CountMetricValue:
    return CountMetricValue(metric_id=metric_id, value=value)


def _ratio(metric_id: str, numerator: int, denominator: int) -> RatioOrUnavailable:
    if denominator == 0:
        return UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_id,
            reason_code="metric_zero_denominator",
        )
    return RatioMetricValue(
        metric_id=metric_id,
        numerator=numerator,
        denominator=denominator,
    )


def _check_ratio(results, check_code: str, metric_id: str) -> RatioOrUnavailable:
    evaluated = _evaluated(results)
    matches = sum(
        _one_check(item, check_code).status is EvalCaseCheckStatus.MATCH
        for item in evaluated
    )
    return _ratio(metric_id, matches, len(evaluated))


def _evaluated(results):
    return tuple(
        item for item in results if item.result.status in _EVALUABLE
    )


def _one_check(result, code):
    matches = tuple(item for item in result.checks if item.check_code == code)
    if len(matches) != 1:
        raise EvalMetricError(
            "metric_check_contract_mismatch",
            f"Expected exactly one typed check for {code}.",
        )
    return matches[0]


def _one_evidence(result, evidence_type):
    if result.evidence is None:
        raise EvalMetricError(
            "metric_evidence_contract_mismatch",
            "Evaluable result is missing authority evidence.",
        )
    matches = tuple(
        item.evidence
        for item in result.evidence.authoritative
        if isinstance(item.evidence, evidence_type)
    )
    if len(matches) != 1:
        raise EvalMetricError(
            "metric_evidence_contract_mismatch",
            f"Expected exactly one {evidence_type.__name__}.",
        )
    return matches[0]


def _validate_metric_inputs(dataset, results) -> None:
    expected_ids = tuple(item.case_id for item in dataset.cases)
    actual_ids = tuple(item.case_id for item in results)
    if actual_ids != expected_ids or len(set(actual_ids)) != len(actual_ids):
        raise EvalMetricError(
            "metric_case_completeness_invalid",
            "Metric inputs must contain every dataset case exactly once in order.",
        )
    for case, result in zip(dataset.cases, results, strict=True):
        if (
            result.dataset_id != dataset.manifest.dataset_id
            or result.dataset_version != dataset.manifest.dataset_version
            or result.dataset_content_sha256 != dataset.dataset_content_sha256
            or result.runtime_contract_version
            != dataset.manifest.runtime_contract_version
            or result.capability_contract_version
            != dataset.manifest.capability_contract_version
            or result.adapter_id is not dataset.manifest.adapter_id
            or result.case_kind is not case.case_kind
        ):
            raise EvalMetricError(
                "metric_result_identity_mismatch",
                "Metric result identity does not match its dataset case.",
            )
