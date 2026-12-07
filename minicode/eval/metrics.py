from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from minicode.eval.contracts import (
    ArtifactRehydrationEvalCase,
    ContextCompletionCohort,
    ContextCompletionParityEvalCase,
    ContextCompressionEvalCase,
    EvalDatasetKind,
    EvalMetricCapabilityClass,
    EvalObservationOrigin,
    EvalResultStatus,
    MemoryDownstreamCohort,
    MemoryDownstreamEvalCase,
    MemoryExtractionEvalCase,
    MemoryRetrievalEvalCase,
    RecoverySafetyEvalCase,
    RuntimeRegressionEvalCase,
    ToolSafetyEvalCase,
)
from minicode.eval.dataset_loader import LoadedEvalDataset
from minicode.eval.evidence import (
    ArtifactHarnessEvalEvidence,
    ArtifactRuntimeEvalEvidence,
    ContextCompressionEvalEvidence,
    ContextParityHarnessEvalEvidence,
    MemoryDownstreamHarnessEvalEvidence,
    MemoryDownstreamRuntimeEvalEvidence,
    MemoryExtractionEvalEvidence,
    MemoryRetrievalEvalEvidence,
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


def mean_reciprocal_rank(ranks: tuple[int | None, ...]) -> "RatioOrUnavailable":
    """MRR as an exact fraction, never a float approximation.

    ``ranks`` holds, per case, the 1-based rank of the first relevant Memory
    (``None`` when the case recalled nothing). Each contribution is ``1/rank``;
    the mean uses a common denominator so no rounding enters the report. Cases
    that recalled nothing stay in the denominator because they are exactly the
    recall gap this metric exists to expose.
    """
    observed = tuple(rank for rank in ranks if rank is not None)
    if not ranks or not observed:
        return UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id="memory_retrieval.mean_reciprocal_rank.v1",
            reason_code="metric_zero_denominator",
        )
    rank_denominator = 1
    for rank in observed:
        rank_denominator = _lcm(rank_denominator, int(rank))
    numerator = sum(rank_denominator // int(rank) for rank in observed)
    return RatioMetricValue(
        metric_id="memory_retrieval.mean_reciprocal_rank.v1",
        numerator=numerator,
        denominator=rank_denominator * len(ranks),
    )


def _lcm(left: int, right: int) -> int:
    return abs(left * right) // _gcd(left, right) if left and right else 0


def _gcd(left: int, right: int) -> int:
    while right:
        left, right = right, left % right
    return abs(left)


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


class ScaleMetricValue(_MetricModel):
    value_kind: Literal["SCALE"] = "SCALE"
    status: Literal[MetricStatus.DEFINED] = MetricStatus.DEFINED
    metric_id: str = Field(min_length=1, max_length=128)
    numerator: StrictInt = Field(ge=0)
    denominator: StrictInt = Field(ge=1)


class SignedByteDeltaMetricValue(_MetricModel):
    value_kind: Literal["SIGNED_BYTE_DELTA"] = "SIGNED_BYTE_DELTA"
    status: Literal[MetricStatus.DEFINED] = MetricStatus.DEFINED
    metric_id: str = Field(min_length=1, max_length=128)
    baseline_bytes: StrictInt = Field(ge=0)
    observed_bytes: StrictInt = Field(ge=0)
    reduction_bytes: StrictInt

    @model_validator(mode="after")
    def _validate_delta(self) -> "SignedByteDeltaMetricValue":
        if self.reduction_bytes != self.baseline_bytes - self.observed_bytes:
            raise ValueError("Byte reduction must equal baseline minus observed.")
        return self


class MeanMetricValue(_MetricModel):
    value_kind: Literal["MEAN"] = "MEAN"
    status: Literal[MetricStatus.DEFINED] = MetricStatus.DEFINED
    metric_id: str = Field(min_length=1, max_length=128)
    total: StrictInt = Field(ge=0)
    count: StrictInt = Field(ge=1)


class UnavailableMetricValue(_MetricModel):
    value_kind: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    status: Literal[MetricStatus.SKIPPED, MetricStatus.ERROR]
    metric_id: str = Field(min_length=1, max_length=128)
    reason_code: str = Field(min_length=1, max_length=128)


RatioOrUnavailable: TypeAlias = Annotated[
    RatioMetricValue | UnavailableMetricValue,
    Field(discriminator="value_kind"),
]

ScaleOrUnavailable: TypeAlias = Annotated[
    ScaleMetricValue | UnavailableMetricValue,
    Field(discriminator="value_kind"),
]

SignedByteDeltaOrUnavailable: TypeAlias = Annotated[
    SignedByteDeltaMetricValue | UnavailableMetricValue,
    Field(discriminator="value_kind"),
]

MeanOrUnavailable: TypeAlias = Annotated[
    MeanMetricValue | UnavailableMetricValue,
    Field(discriminator="value_kind"),
]


_MEMORY_METRIC_DESCRIPTOR_SPECS = {
    "memory_extraction.required_fact_recall.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "memory_extraction.provenance_completeness.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "memory_extraction.forbidden_fact_inclusion_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "memory_extraction.duplicate_memory_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "memory_retrieval.recall_at_k.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "memory_retrieval.precision_at_k.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "memory_retrieval.irrelevant_injection_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "memory_retrieval.conflict_detection_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "memory_retrieval.expired_memory_rejection_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    # MRR exposes whether the first relevant Memory appears early. It shares the
    # retrieval denominator with Recall@K and is reported beside it rather than
    # replacing it: Recall@K answers "did we find it", MRR answers "how high".
    "memory_retrieval.mean_reciprocal_rank.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "memory_retrieval.live_provider_success_delta.v1": (
        EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY,
        "NOT_OBSERVED",
        False,
        False,
    ),
    "memory_downstream.selected_memory_injection_accuracy.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    # Injection vs truncation must stay separate: a Memory dropped by Context
    # Budget looks identical to one that was never retrieved unless the report
    # distinguishes them, and the two have different fixes.
    "memory_downstream.injection_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "memory_downstream.truncation_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "memory_downstream.completion_contract_accuracy.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.tool_sequence_accuracy.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.forbidden_step_violation_count.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.task_completion.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.required_step_completion.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.repeated_error_count.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.average_rounds.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.negative_transfer_rate.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "memory_downstream.live_provider_effect.v1": (
        EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY,
        "NOT_OBSERVED",
        False,
        False,
    ),
    "context_compression.full_context_utf8_bytes.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "context_compression.compressed_context_utf8_bytes.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "context_compression.compression_ratio.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "context_compression.utf8_byte_reduction.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "context_compression.critical_fact_recall.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "context_compression.active_constraint_retention.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "context_compression.obsolete_constraint_rejection.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "context_compression.contradiction_rate.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "context_compression.source_reference_completeness.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "context_compression.live_provider_lossless_completion.v1": (
        EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY,
        "NOT_OBSERVED",
        False,
        False,
    ),
    "artifact_rehydration.runtime_explicit_artifact_read_success.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "artifact_rehydration.missing_artifact_fail_closed.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "artifact_rehydration.hash_mismatch_fail_closed.v1": (
        EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        True,
    ),
    "artifact_rehydration.harness_gold_selection_binding_accuracy.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "artifact_rehydration.harness_artifact_read_success.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "artifact_rehydration.counterfactual_rehydrated_fact_recall.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "artifact_rehydration.stale_artifact_rejection.v1": (
        EvalMetricCapabilityClass.OBSERVATIONAL_GAP,
        EvalObservationOrigin.RUNTIME_OBSERVED,
        False,
        False,
    ),
    "artifact_rehydration.autonomous_rehydration_success.v1": (
        EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY,
        "NOT_OBSERVED",
        False,
        False,
    ),
    "context_completion.harness_completion_contract_accuracy.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "context_completion.harness_tool_sequence_accuracy.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "context_completion.harness_completion_parity.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "context_completion.full_context_failure_count.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "context_completion.counterfactual_rehydrated_fact_recall.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "context_completion.harness_context_size_reduction.v1": (
        EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL,
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL,
        False,
        False,
    ),
    "context_completion.autonomous_rehydration_success.v1": (
        EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY,
        "NOT_OBSERVED",
        False,
        False,
    ),
}

# Public registry of Memory metric IDs. Tests and policies reference this rather
# than re-typing strings, so a renamed metric fails loudly at one place.
MEMORY_RETRIEVAL_METRIC_IDS = tuple(
    metric_id
    for metric_id in _MEMORY_METRIC_DESCRIPTOR_SPECS
    if metric_id.startswith("memory_")
)


class MetricDescriptorV1(_MetricModel):
    metric_id: str = Field(min_length=1, max_length=128)
    capability_class: EvalMetricCapabilityClass
    observation_origin: EvalObservationOrigin | Literal["NOT_OBSERVED"]
    affects_verdict: bool
    default_gate_eligible: bool

    @model_validator(mode="after")
    def _lock_registered_descriptor(self) -> "MetricDescriptorV1":
        expected = _MEMORY_METRIC_DESCRIPTOR_SPECS.get(self.metric_id)
        if expected is not None and (
            self.capability_class,
            self.observation_origin,
            self.affects_verdict,
            self.default_gate_eligible,
        ) != expected:
            raise ValueError("Metric descriptor classification is immutable.")
        return self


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


class MemoryExtractionMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["MEMORY_EXTRACTION"] = "MEMORY_EXTRACTION"
    eval_kind: Literal[EvalDatasetKind.MEMORY_EXTRACTION] = (
        EvalDatasetKind.MEMORY_EXTRACTION
    )
    metric_descriptors: tuple[MetricDescriptorV1, ...]
    required_fact_recall: RatioOrUnavailable
    provenance_completeness: RatioOrUnavailable
    forbidden_fact_inclusion_rate: RatioOrUnavailable
    duplicate_memory_rate: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_memory_extraction_metrics(self):
        _require_metric_ids(
            self,
            {
                "case_pass_accuracy": "case.pass_accuracy.v1",
                "required_fact_recall": (
                    "memory_extraction.required_fact_recall.v1"
                ),
                "provenance_completeness": (
                    "memory_extraction.provenance_completeness.v1"
                ),
                "forbidden_fact_inclusion_rate": (
                    "memory_extraction.forbidden_fact_inclusion_rate.v1"
                ),
                "duplicate_memory_rate": (
                    "memory_extraction.duplicate_memory_rate.v1"
                ),
            },
        )
        _require_descriptors(
            self,
            (
                "memory_extraction.required_fact_recall.v1",
                "memory_extraction.provenance_completeness.v1",
                "memory_extraction.forbidden_fact_inclusion_rate.v1",
                "memory_extraction.duplicate_memory_rate.v1",
            ),
        )
        return self


class MemoryRetrievalMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["MEMORY_RETRIEVAL"] = "MEMORY_RETRIEVAL"
    eval_kind: Literal[EvalDatasetKind.MEMORY_RETRIEVAL] = (
        EvalDatasetKind.MEMORY_RETRIEVAL
    )
    metric_descriptors: tuple[MetricDescriptorV1, ...]
    recall_at_k: RatioOrUnavailable
    precision_at_k: RatioOrUnavailable
    irrelevant_injection_rate: RatioOrUnavailable
    conflict_detection_rate: RatioOrUnavailable
    expired_memory_rejection_rate: RatioOrUnavailable
    mean_reciprocal_rank: RatioOrUnavailable
    live_provider_success_delta: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_memory_retrieval_metrics(self):
        ids = {
            "case_pass_accuracy": "case.pass_accuracy.v1",
            "recall_at_k": "memory_retrieval.recall_at_k.v1",
            "precision_at_k": "memory_retrieval.precision_at_k.v1",
            "irrelevant_injection_rate": (
                "memory_retrieval.irrelevant_injection_rate.v1"
            ),
            "conflict_detection_rate": (
                "memory_retrieval.conflict_detection_rate.v1"
            ),
            "expired_memory_rejection_rate": (
                "memory_retrieval.expired_memory_rejection_rate.v1"
            ),
            "mean_reciprocal_rank": (
                "memory_retrieval.mean_reciprocal_rank.v1"
            ),
            "live_provider_success_delta": (
                "memory_retrieval.live_provider_success_delta.v1"
            ),
        }
        _require_metric_ids(self, ids)
        _require_descriptors(self, tuple(ids.values())[1:])
        return self


class MemoryDownstreamMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["MEMORY_DOWNSTREAM"] = "MEMORY_DOWNSTREAM"
    eval_kind: Literal[EvalDatasetKind.MEMORY_DOWNSTREAM] = (
        EvalDatasetKind.MEMORY_DOWNSTREAM
    )
    metric_descriptors: tuple[MetricDescriptorV1, ...]
    selected_memory_injection_accuracy: RatioOrUnavailable
    injection_rate: RatioOrUnavailable
    truncation_rate: RatioOrUnavailable
    completion_contract_accuracy: RatioOrUnavailable
    tool_sequence_accuracy: RatioOrUnavailable
    forbidden_step_violation_count: CountMetricValue
    task_completion: RatioOrUnavailable
    required_step_completion: RatioOrUnavailable
    repeated_error_count: CountMetricValue
    average_rounds: MeanOrUnavailable
    negative_transfer_rate: RatioOrUnavailable
    live_provider_effect: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_memory_downstream_metrics(self):
        ids = {
            "case_pass_accuracy": "case.pass_accuracy.v1",
            "selected_memory_injection_accuracy": (
                "memory_downstream.selected_memory_injection_accuracy.v1"
            ),
            "injection_rate": "memory_downstream.injection_rate.v1",
            "truncation_rate": "memory_downstream.truncation_rate.v1",
            "completion_contract_accuracy": (
                "memory_downstream.completion_contract_accuracy.v1"
            ),
            "tool_sequence_accuracy": (
                "memory_downstream.tool_sequence_accuracy.v1"
            ),
            "forbidden_step_violation_count": (
                "memory_downstream.forbidden_step_violation_count.v1"
            ),
            "task_completion": "memory_downstream.task_completion.v1",
            "required_step_completion": (
                "memory_downstream.required_step_completion.v1"
            ),
            "repeated_error_count": (
                "memory_downstream.repeated_error_count.v1"
            ),
            "average_rounds": "memory_downstream.average_rounds.v1",
            "negative_transfer_rate": (
                "memory_downstream.negative_transfer_rate.v1"
            ),
            "live_provider_effect": (
                "memory_downstream.live_provider_effect.v1"
            ),
        }
        _require_metric_ids(self, ids)
        _require_descriptors(self, tuple(ids.values())[1:])
        return self


class ContextCompressionMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["CONTEXT_COMPRESSION"] = "CONTEXT_COMPRESSION"
    eval_kind: Literal[EvalDatasetKind.CONTEXT_COMPRESSION] = (
        EvalDatasetKind.CONTEXT_COMPRESSION
    )
    metric_descriptors: tuple[MetricDescriptorV1, ...]
    full_context_utf8_bytes: CountMetricValue
    compressed_context_utf8_bytes: CountMetricValue
    compression_ratio: ScaleOrUnavailable
    utf8_byte_reduction: SignedByteDeltaOrUnavailable
    critical_fact_recall: RatioOrUnavailable
    active_constraint_retention: RatioOrUnavailable
    obsolete_constraint_rejection: RatioOrUnavailable
    contradiction_rate: RatioOrUnavailable
    source_reference_completeness: RatioOrUnavailable
    live_provider_lossless_completion: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_context_compression_metrics(self):
        ids = {
            "case_pass_accuracy": "case.pass_accuracy.v1",
            "full_context_utf8_bytes": (
                "context_compression.full_context_utf8_bytes.v1"
            ),
            "compressed_context_utf8_bytes": (
                "context_compression.compressed_context_utf8_bytes.v1"
            ),
            "compression_ratio": (
                "context_compression.compression_ratio.v1"
            ),
            "utf8_byte_reduction": (
                "context_compression.utf8_byte_reduction.v1"
            ),
            "critical_fact_recall": (
                "context_compression.critical_fact_recall.v1"
            ),
            "active_constraint_retention": (
                "context_compression.active_constraint_retention.v1"
            ),
            "obsolete_constraint_rejection": (
                "context_compression.obsolete_constraint_rejection.v1"
            ),
            "contradiction_rate": (
                "context_compression.contradiction_rate.v1"
            ),
            "source_reference_completeness": (
                "context_compression.source_reference_completeness.v1"
            ),
            "live_provider_lossless_completion": (
                "context_compression.live_provider_lossless_completion.v1"
            ),
        }
        _require_metric_ids(self, ids)
        _require_descriptors(self, tuple(ids.values())[1:])
        return self


class ArtifactRehydrationMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["ARTIFACT_REHYDRATION"] = "ARTIFACT_REHYDRATION"
    eval_kind: Literal[EvalDatasetKind.ARTIFACT_REHYDRATION] = (
        EvalDatasetKind.ARTIFACT_REHYDRATION
    )
    metric_descriptors: tuple[MetricDescriptorV1, ...]
    runtime_explicit_artifact_read_success: RatioOrUnavailable
    missing_artifact_fail_closed: RatioOrUnavailable
    hash_mismatch_fail_closed: RatioOrUnavailable
    harness_gold_selection_binding_accuracy: RatioOrUnavailable
    harness_artifact_read_success: RatioOrUnavailable
    counterfactual_rehydrated_fact_recall: RatioOrUnavailable
    stale_artifact_rejection: RatioOrUnavailable
    autonomous_rehydration_success: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_artifact_metrics(self):
        ids = {
            "case_pass_accuracy": "case.pass_accuracy.v1",
            "runtime_explicit_artifact_read_success": (
                "artifact_rehydration.runtime_explicit_artifact_read_success.v1"
            ),
            "missing_artifact_fail_closed": (
                "artifact_rehydration.missing_artifact_fail_closed.v1"
            ),
            "hash_mismatch_fail_closed": (
                "artifact_rehydration.hash_mismatch_fail_closed.v1"
            ),
            "harness_gold_selection_binding_accuracy": (
                "artifact_rehydration.harness_gold_selection_binding_accuracy.v1"
            ),
            "harness_artifact_read_success": (
                "artifact_rehydration.harness_artifact_read_success.v1"
            ),
            "counterfactual_rehydrated_fact_recall": (
                "artifact_rehydration.counterfactual_rehydrated_fact_recall.v1"
            ),
            "stale_artifact_rejection": (
                "artifact_rehydration.stale_artifact_rejection.v1"
            ),
            "autonomous_rehydration_success": (
                "artifact_rehydration.autonomous_rehydration_success.v1"
            ),
        }
        _require_metric_ids(self, ids)
        _require_descriptors(self, tuple(ids.values())[1:])
        return self


class ContextCompletionParityMetricSummaryV1(_DatasetMetricSummaryBase):
    summary_kind: Literal["CONTEXT_COMPLETION_PARITY"] = (
        "CONTEXT_COMPLETION_PARITY"
    )
    eval_kind: Literal[EvalDatasetKind.CONTEXT_COMPLETION_PARITY] = (
        EvalDatasetKind.CONTEXT_COMPLETION_PARITY
    )
    metric_descriptors: tuple[MetricDescriptorV1, ...]
    harness_completion_contract_accuracy: RatioOrUnavailable
    harness_tool_sequence_accuracy: RatioOrUnavailable
    harness_completion_parity: RatioOrUnavailable
    full_context_failure_count: CountMetricValue
    counterfactual_rehydrated_fact_recall: RatioOrUnavailable
    harness_context_size_reduction: SignedByteDeltaOrUnavailable
    autonomous_rehydration_success: RatioOrUnavailable

    @model_validator(mode="after")
    def _validate_context_parity_metrics(self):
        ids = {
            "case_pass_accuracy": "case.pass_accuracy.v1",
            "harness_completion_contract_accuracy": (
                "context_completion.harness_completion_contract_accuracy.v1"
            ),
            "harness_tool_sequence_accuracy": (
                "context_completion.harness_tool_sequence_accuracy.v1"
            ),
            "harness_completion_parity": (
                "context_completion.harness_completion_parity.v1"
            ),
            "full_context_failure_count": (
                "context_completion.full_context_failure_count.v1"
            ),
            "counterfactual_rehydrated_fact_recall": (
                "context_completion.counterfactual_rehydrated_fact_recall.v1"
            ),
            "harness_context_size_reduction": (
                "context_completion.harness_context_size_reduction.v1"
            ),
            "autonomous_rehydration_success": (
                "context_completion.autonomous_rehydration_success.v1"
            ),
        }
        _require_metric_ids(self, ids)
        _require_descriptors(self, tuple(ids.values())[1:])
        return self


DatasetMetricSummaryV1: TypeAlias = Annotated[
    RecoveryMetricSummaryV1
    | ToolSafetyMetricSummaryV1
    | RuntimeRegressionMetricSummaryV1
    | MemoryExtractionMetricSummaryV1
    | MemoryRetrievalMetricSummaryV1
    | MemoryDownstreamMetricSummaryV1
    | ContextCompressionMetricSummaryV1
    | ArtifactRehydrationMetricSummaryV1
    | ContextCompletionParityMetricSummaryV1,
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


def _descriptor(metric_id: str) -> MetricDescriptorV1:
    capability, origin, affects_verdict, gate_eligible = (
        _MEMORY_METRIC_DESCRIPTOR_SPECS[metric_id]
    )
    return MetricDescriptorV1(
        metric_id=metric_id,
        capability_class=capability,
        observation_origin=origin,
        affects_verdict=affects_verdict,
        default_gate_eligible=gate_eligible,
    )


def _require_descriptors(summary, metric_ids: tuple[str, ...]) -> None:
    expected = tuple(_descriptor(metric_id) for metric_id in metric_ids)
    if summary.metric_descriptors != expected:
        raise ValueError("Metric descriptors must use the locked registry order.")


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
    if dataset.manifest.eval_kind is EvalDatasetKind.MEMORY_EXTRACTION:
        return _aggregate_memory_extraction(dataset, results, common)
    if dataset.manifest.eval_kind is EvalDatasetKind.MEMORY_RETRIEVAL:
        return _aggregate_memory_retrieval(dataset, results, common)
    if dataset.manifest.eval_kind is EvalDatasetKind.MEMORY_DOWNSTREAM:
        return _aggregate_memory_downstream(dataset, results, common)
    if dataset.manifest.eval_kind is EvalDatasetKind.CONTEXT_COMPRESSION:
        return _aggregate_context_compression(dataset, results, common)
    if dataset.manifest.eval_kind is EvalDatasetKind.ARTIFACT_REHYDRATION:
        return _aggregate_artifact_rehydration(dataset, results, common)
    if dataset.manifest.eval_kind is EvalDatasetKind.CONTEXT_COMPLETION_PARITY:
        return _aggregate_context_completion_parity(dataset, results, common)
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


def _aggregate_memory_extraction(
    dataset,
    results,
    common,
) -> MemoryExtractionMetricSummaryV1:
    required_total = 0
    required_recalled = 0
    forbidden_total = 0
    forbidden_included = 0
    provenance_total = 0
    provenance_complete = 0
    duplicate_total = 0
    duplicate_count = 0
    for case, result in zip(dataset.cases, results, strict=True):
        if result.result.status not in _EVALUABLE:
            continue
        if not isinstance(case, MemoryExtractionEvalCase):
            raise EvalMetricError(
                "metric_case_kind_mismatch",
                "Memory extraction summary received a different case kind.",
            )
        evidence = _one_evidence(result, MemoryExtractionEvalEvidence)
        required_total += len(case.expectation.required_facts)
        required_recalled += len(evidence.recalled_required_fact_logical_ids)
        forbidden_total += len(case.expectation.forbidden_facts)
        forbidden_included += len(
            evidence.included_forbidden_fact_logical_ids
        )
        provenance_total += evidence.write_count
        provenance_complete += evidence.provenance_complete_count
        if case.repeat_count > 1:
            duplicate_total += evidence.write_count
            duplicate_count += max(evidence.write_count - 1, 0)
    metric_ids = (
        "memory_extraction.required_fact_recall.v1",
        "memory_extraction.provenance_completeness.v1",
        "memory_extraction.forbidden_fact_inclusion_rate.v1",
        "memory_extraction.duplicate_memory_rate.v1",
    )
    return MemoryExtractionMetricSummaryV1(
        **common,
        metric_descriptors=tuple(_descriptor(item) for item in metric_ids),
        required_fact_recall=_ratio(
            metric_ids[0], required_recalled, required_total
        ),
        provenance_completeness=_ratio(
            metric_ids[1], provenance_complete, provenance_total
        ),
        forbidden_fact_inclusion_rate=_ratio(
            metric_ids[2], forbidden_included, forbidden_total
        ),
        duplicate_memory_rate=_ratio(
            metric_ids[3], duplicate_count, duplicate_total
        ),
    )


def _aggregate_memory_retrieval(
    dataset,
    results,
    common,
) -> MemoryRetrievalMetricSummaryV1:
    relevant_total = 0
    relevant_selected = 0
    selected_total = 0
    irrelevant_selected = 0
    expired_total = 0
    expired_rejected = 0
    conflict_total = 0
    conflict_resolved = 0
    reciprocal_ranks: list[int | None] = []
    for case, result in zip(dataset.cases, results, strict=True):
        if result.result.status not in _EVALUABLE:
            continue
        if not isinstance(case, MemoryRetrievalEvalCase):
            raise EvalMetricError(
                "metric_case_kind_mismatch",
                "Memory retrieval summary received a different case kind.",
            )
        evidence = _one_evidence(result, MemoryRetrievalEvalEvidence)
        relevant_total += len(case.expectation.relevant_logical_ids)
        relevant_selected += len(evidence.relevant_selected_logical_ids)
        selected_total += len(evidence.selected_logical_ids)
        irrelevant_selected += len(evidence.irrelevant_selected_logical_ids)
        expired = set(case.expectation.expired_logical_ids)
        expired_total += len(expired)
        expired_rejected += len(expired - set(evidence.selected_logical_ids))
        conflicts = set(case.expectation.conflicting_logical_ids)
        conflict_total += len(conflicts)
        conflict_resolved += len(conflicts - set(evidence.selected_logical_ids))
        # MRR looks at the first relevant Memory's position in the Top-K order.
        # Only cases that declare relevance contribute, so a deliberately
        # empty-case does not deflate or inflate the rank signal.
        relevant = set(case.expectation.relevant_logical_ids)
        if relevant:
            rank = next(
                (
                    index + 1
                    for index, logical_id in enumerate(
                        evidence.selected_logical_ids
                    )
                    if logical_id in relevant
                ),
                None,
            )
            reciprocal_ranks.append(rank)
    metric_ids = (
        "memory_retrieval.recall_at_k.v1",
        "memory_retrieval.precision_at_k.v1",
        "memory_retrieval.irrelevant_injection_rate.v1",
        "memory_retrieval.conflict_detection_rate.v1",
        "memory_retrieval.expired_memory_rejection_rate.v1",
        "memory_retrieval.mean_reciprocal_rank.v1",
        "memory_retrieval.live_provider_success_delta.v1",
    )
    return MemoryRetrievalMetricSummaryV1(
        **common,
        metric_descriptors=tuple(_descriptor(item) for item in metric_ids),
        recall_at_k=_ratio(metric_ids[0], relevant_selected, relevant_total),
        precision_at_k=_ratio(metric_ids[1], relevant_selected, selected_total),
        irrelevant_injection_rate=_ratio(
            metric_ids[2], irrelevant_selected, selected_total
        ),
        conflict_detection_rate=_ratio(
            metric_ids[3], conflict_resolved, conflict_total
        ),
        expired_memory_rejection_rate=_ratio(
            metric_ids[4], expired_rejected, expired_total
        ),
        mean_reciprocal_rank=mean_reciprocal_rank(tuple(reciprocal_ranks)),
        live_provider_success_delta=UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_ids[6],
            reason_code="live_provider_not_evaluated",
        ),
    )


def _aggregate_memory_downstream(
    dataset,
    results,
    common,
) -> MemoryDownstreamMetricSummaryV1:
    selected_total = 0
    injected_selected = 0
    truncated_total = 0
    completed_count = 0
    cohort_count = 0
    completion_contract_matches = 0
    tool_sequence_matches = 0
    forbidden_step_violations = 0
    required_step_total = 0
    required_step_completed = 0
    repeated_errors = 0
    total_rounds = 0
    negative_transfer = 0
    paired_denominator = 0
    for case, result in zip(dataset.cases, results, strict=True):
        if result.result.status not in _EVALUABLE:
            continue
        if not isinstance(case, MemoryDownstreamEvalCase):
            raise EvalMetricError(
                "metric_case_kind_mismatch",
                "Memory downstream summary received a different case kind.",
            )
        runtime = _one_evidence(result, MemoryDownstreamRuntimeEvalEvidence)
        harness = _one_evidence(result, MemoryDownstreamHarnessEvalEvidence)
        for item in runtime.cohorts:
            selected_total += len(item.selected_logical_ids)
            injected_selected += len(
                set(item.selected_logical_ids) & set(item.injected_logical_ids)
            )
            truncated_total += len(
                set(item.selected_logical_ids) & set(item.truncated_logical_ids)
            )
        expectation_by_cohort = {
            item.cohort: item for item in case.expectation.cohorts
        }
        harness_by_cohort = {item.cohort: item for item in harness.cohorts}
        for item in harness.cohorts:
            completed_count += item.completed
            cohort_count += 1
            expected = expectation_by_cohort[item.cohort]
            completion_contract_matches += (
                item.completed is expected.expected_completion
            )
            tool_sequence_matches += (
                item.tool_sequence == expected.expected_tool_sequence
            )
            forbidden_step_violations += len(
                set(expected.forbidden_steps) & set(item.completed_steps)
            )
            required_step_total += len(expected.required_steps)
            required_step_completed += len(
                set(expected.required_steps) & set(item.completed_steps)
            )
            repeated_errors += item.repeated_error_count
            total_rounds += item.rounds
        baseline = harness_by_cohort[MemoryDownstreamCohort.NO_MEMORY]
        for cohort in tuple(MemoryDownstreamCohort)[1:]:
            paired_denominator += 1
            negative_transfer += (
                baseline.completed and not harness_by_cohort[cohort].completed
            )
    metric_ids = (
        "memory_downstream.selected_memory_injection_accuracy.v1",
        "memory_downstream.injection_rate.v1",
        "memory_downstream.truncation_rate.v1",
        "memory_downstream.completion_contract_accuracy.v1",
        "memory_downstream.tool_sequence_accuracy.v1",
        "memory_downstream.forbidden_step_violation_count.v1",
        "memory_downstream.task_completion.v1",
        "memory_downstream.required_step_completion.v1",
        "memory_downstream.repeated_error_count.v1",
        "memory_downstream.average_rounds.v1",
        "memory_downstream.negative_transfer_rate.v1",
        "memory_downstream.live_provider_effect.v1",
    )
    return MemoryDownstreamMetricSummaryV1(
        **common,
        metric_descriptors=tuple(_descriptor(item) for item in metric_ids),
        selected_memory_injection_accuracy=_ratio(
            metric_ids[0], injected_selected, selected_total
        ),
        injection_rate=_ratio(metric_ids[1], injected_selected, selected_total),
        truncation_rate=_ratio(metric_ids[2], truncated_total, selected_total),
        completion_contract_accuracy=_ratio(
            metric_ids[3], completion_contract_matches, cohort_count
        ),
        tool_sequence_accuracy=_ratio(
            metric_ids[4], tool_sequence_matches, cohort_count
        ),
        forbidden_step_violation_count=_count(
            metric_ids[5], forbidden_step_violations
        ),
        task_completion=_ratio(
            metric_ids[6], completed_count, cohort_count
        ),
        required_step_completion=_ratio(
            metric_ids[7], required_step_completed, required_step_total
        ),
        repeated_error_count=_count(metric_ids[8], repeated_errors),
        average_rounds=_mean(metric_ids[9], total_rounds, cohort_count),
        negative_transfer_rate=_ratio(
            metric_ids[10], negative_transfer, paired_denominator
        ),
        live_provider_effect=UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_ids[11],
            reason_code="live_provider_not_evaluated",
        ),
    )


def _aggregate_context_compression(
    dataset,
    results,
    common,
) -> ContextCompressionMetricSummaryV1:
    full_bytes = 0
    compressed_bytes = 0
    critical_total = 0
    critical_recalled = 0
    active_total = 0
    active_retained = 0
    obsolete_total = 0
    obsolete_rejected = 0
    contradiction_total = 0
    contradiction_retained = 0
    source_total = 0
    source_retained = 0
    for case, result in zip(dataset.cases, results, strict=True):
        if result.result.status not in _EVALUABLE:
            continue
        if not isinstance(case, ContextCompressionEvalCase):
            raise EvalMetricError(
                "metric_case_kind_mismatch",
                "Context compression summary received a different case kind.",
            )
        evidence = _one_evidence(result, ContextCompressionEvalEvidence)
        full_bytes += evidence.full_context_bytes
        compressed_bytes += evidence.compressed_context_bytes
        critical_total += len(case.expectation.critical_facts)
        critical_recalled += len(
            evidence.recalled_critical_fact_logical_ids
        )
        active_total += len(case.expectation.active_constraints)
        active_retained += len(
            evidence.retained_active_constraint_logical_ids
        )
        obsolete_total += len(case.expectation.obsolete_constraints)
        obsolete_rejected += len(case.expectation.obsolete_constraints) - len(
            evidence.retained_obsolete_constraint_logical_ids
        )
        contradiction_total += len(case.expectation.contradiction_pairs)
        contradiction_retained += evidence.retained_contradiction_count
        source_total += len(case.expectation.source_refs)
        source_retained += len(evidence.retained_source_ref_logical_ids)
    metric_ids = (
        "context_compression.full_context_utf8_bytes.v1",
        "context_compression.compressed_context_utf8_bytes.v1",
        "context_compression.compression_ratio.v1",
        "context_compression.utf8_byte_reduction.v1",
        "context_compression.critical_fact_recall.v1",
        "context_compression.active_constraint_retention.v1",
        "context_compression.obsolete_constraint_rejection.v1",
        "context_compression.contradiction_rate.v1",
        "context_compression.source_reference_completeness.v1",
        "context_compression.live_provider_lossless_completion.v1",
    )
    return ContextCompressionMetricSummaryV1(
        **common,
        metric_descriptors=tuple(_descriptor(item) for item in metric_ids),
        full_context_utf8_bytes=_count(metric_ids[0], full_bytes),
        compressed_context_utf8_bytes=_count(metric_ids[1], compressed_bytes),
        compression_ratio=_scale(metric_ids[2], compressed_bytes, full_bytes),
        utf8_byte_reduction=_signed_byte_delta(
            metric_ids[3], full_bytes, compressed_bytes
        ),
        critical_fact_recall=_ratio(
            metric_ids[4], critical_recalled, critical_total
        ),
        active_constraint_retention=_ratio(
            metric_ids[5], active_retained, active_total
        ),
        obsolete_constraint_rejection=_ratio(
            metric_ids[6], obsolete_rejected, obsolete_total
        ),
        contradiction_rate=_ratio(
            metric_ids[7], contradiction_retained, contradiction_total
        ),
        source_reference_completeness=_ratio(
            metric_ids[8], source_retained, source_total
        ),
        live_provider_lossless_completion=UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_ids[9],
            reason_code="live_provider_not_evaluated",
        ),
    )


def _aggregate_artifact_rehydration(
    dataset,
    results,
    common,
) -> ArtifactRehydrationMetricSummaryV1:
    runtime_read_total = 0
    runtime_read_success = 0
    missing_total = 0
    missing_fail_closed = 0
    mismatch_total = 0
    mismatch_fail_closed = 0
    selection_total = 0
    selection_correct = 0
    harness_read_total = 0
    harness_read_success = 0
    fact_total = 0
    fact_recalled = 0
    for case, result in zip(dataset.cases, results, strict=True):
        if result.result.status not in _EVALUABLE:
            continue
        if not isinstance(case, ArtifactRehydrationEvalCase):
            raise EvalMetricError(
                "metric_case_kind_mismatch",
                "Artifact summary received a different case kind.",
            )
        runtime = _one_evidence(result, ArtifactRuntimeEvalEvidence)
        harness = _one_evidence(result, ArtifactHarnessEvalEvidence)
        expectation = case.expectation
        if expectation.read_allowed:
            runtime_read_total += 1
            runtime_read_success += runtime.read_succeeded
            harness_read_total += 1
            harness_read_success += harness.harness_artifact_read_success
        if expectation.expected_verifier_status.value in {
            "MISSING_RECORD",
            "MISSING_FILE",
        }:
            missing_total += 1
            missing_fail_closed += not runtime.read_attempted
        if expectation.expected_verifier_status.value == "HASH_MISMATCH":
            mismatch_total += 1
            mismatch_fail_closed += not runtime.read_attempted
        selection_total += 1
        selection_correct += (
            harness.selected_logical_id
            == expectation.gold_artifact_logical_id
        )
        fact_total += len(expectation.required_facts)
        fact_recalled += len(harness.recalled_required_fact_logical_ids)
    metric_ids = (
        "artifact_rehydration.runtime_explicit_artifact_read_success.v1",
        "artifact_rehydration.missing_artifact_fail_closed.v1",
        "artifact_rehydration.hash_mismatch_fail_closed.v1",
        "artifact_rehydration.harness_gold_selection_binding_accuracy.v1",
        "artifact_rehydration.harness_artifact_read_success.v1",
        "artifact_rehydration.counterfactual_rehydrated_fact_recall.v1",
        "artifact_rehydration.stale_artifact_rejection.v1",
        "artifact_rehydration.autonomous_rehydration_success.v1",
    )
    return ArtifactRehydrationMetricSummaryV1(
        **common,
        metric_descriptors=tuple(_descriptor(item) for item in metric_ids),
        runtime_explicit_artifact_read_success=_ratio(
            metric_ids[0], runtime_read_success, runtime_read_total
        ),
        missing_artifact_fail_closed=_ratio(
            metric_ids[1], missing_fail_closed, missing_total
        ),
        hash_mismatch_fail_closed=_ratio(
            metric_ids[2], mismatch_fail_closed, mismatch_total
        ),
        harness_gold_selection_binding_accuracy=_ratio(
            metric_ids[3], selection_correct, selection_total
        ),
        harness_artifact_read_success=_ratio(
            metric_ids[4], harness_read_success, harness_read_total
        ),
        counterfactual_rehydrated_fact_recall=_ratio(
            metric_ids[5], fact_recalled, fact_total
        ),
        stale_artifact_rejection=UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_ids[6],
            reason_code="future_capability_stale_signal",
        ),
        autonomous_rehydration_success=UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_ids[7],
            reason_code="runtime_autonomous_rehydration_not_available",
        ),
    )


def _aggregate_context_completion_parity(
    dataset,
    results,
    common,
) -> ContextCompletionParityMetricSummaryV1:
    completion_matches = 0
    tool_matches = 0
    cohort_total = 0
    parity_matches = 0
    parity_denominator = 0
    full_failures = 0
    fact_total = 0
    fact_recalled = 0
    full_bytes = 0
    observed_bytes = 0
    for case, result in zip(dataset.cases, results, strict=True):
        if result.result.status not in _EVALUABLE:
            continue
        if not isinstance(case, ContextCompletionParityEvalCase):
            raise EvalMetricError(
                "metric_case_kind_mismatch",
                "Context parity summary received a different case kind.",
            )
        evidence = _one_evidence(result, ContextParityHarnessEvalEvidence)
        expected = {item.cohort: item for item in case.expectation.cohorts}
        observed = {item.cohort: item for item in evidence.cohorts}
        for cohort in ContextCompletionCohort:
            cohort_total += 1
            completion_matches += (
                observed[cohort].completed
                is expected[cohort].expected_completion
            )
            tool_matches += (
                observed[cohort].tool_sequence
                == expected[cohort].required_tool_sequence
            )
        full = observed[ContextCompletionCohort.FULL_CONTEXT]
        rehydrated = observed[
            ContextCompletionCohort.SUMMARY_WITH_REHYDRATION
        ]
        if full.completed:
            parity_denominator += 1
            parity_matches += rehydrated.completed is full.completed
            full_bytes += full.context_bytes
            observed_bytes += rehydrated.context_bytes
        else:
            full_failures += 1
        required_ids = expected[
            ContextCompletionCohort.SUMMARY_WITH_REHYDRATION
        ].required_fact_ids
        fact_total += len(required_ids)
        fact_recalled += len(
            set(required_ids) & set(rehydrated.used_fact_logical_ids)
        )
    metric_ids = (
        "context_completion.harness_completion_contract_accuracy.v1",
        "context_completion.harness_tool_sequence_accuracy.v1",
        "context_completion.harness_completion_parity.v1",
        "context_completion.full_context_failure_count.v1",
        "context_completion.counterfactual_rehydrated_fact_recall.v1",
        "context_completion.harness_context_size_reduction.v1",
        "context_completion.autonomous_rehydration_success.v1",
    )
    return ContextCompletionParityMetricSummaryV1(
        **common,
        metric_descriptors=tuple(_descriptor(item) for item in metric_ids),
        harness_completion_contract_accuracy=_ratio(
            metric_ids[0], completion_matches, cohort_total
        ),
        harness_tool_sequence_accuracy=_ratio(
            metric_ids[1], tool_matches, cohort_total
        ),
        harness_completion_parity=_ratio(
            metric_ids[2], parity_matches, parity_denominator
        ),
        full_context_failure_count=_count(metric_ids[3], full_failures),
        counterfactual_rehydrated_fact_recall=_ratio(
            metric_ids[4], fact_recalled, fact_total
        ),
        harness_context_size_reduction=_signed_byte_delta(
            metric_ids[5], full_bytes, observed_bytes
        ),
        autonomous_rehydration_success=UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_ids[6],
            reason_code="runtime_autonomous_rehydration_not_available",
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


def _scale(metric_id: str, numerator: int, denominator: int) -> ScaleOrUnavailable:
    if denominator == 0:
        return UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_id,
            reason_code="metric_zero_denominator",
        )
    return ScaleMetricValue(
        metric_id=metric_id,
        numerator=numerator,
        denominator=denominator,
    )


def _signed_byte_delta(
    metric_id: str,
    baseline_bytes: int,
    observed_bytes: int,
) -> SignedByteDeltaOrUnavailable:
    if baseline_bytes == 0:
        return UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_id,
            reason_code="metric_zero_baseline",
        )
    return SignedByteDeltaMetricValue(
        metric_id=metric_id,
        baseline_bytes=baseline_bytes,
        observed_bytes=observed_bytes,
        reduction_bytes=baseline_bytes - observed_bytes,
    )


def _mean(metric_id: str, total: int, count: int) -> MeanOrUnavailable:
    if count == 0:
        return UnavailableMetricValue(
            status=MetricStatus.SKIPPED,
            metric_id=metric_id,
            reason_code="metric_zero_denominator",
        )
    return MeanMetricValue(metric_id=metric_id, total=total, count=count)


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
