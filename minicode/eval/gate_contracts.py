from __future__ import annotations

import hashlib
import hmac
import json
from enum import StrEnum
from typing import Annotated, Literal, TypeAlias

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    model_validator,
)

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalDatasetKind,
)
from minicode.eval.metrics import (
    ArtifactRehydrationMetricSummaryV1,
    METRIC_CONTRACT_VERSION,
    CaseStatusSummaryV1,
    ContextCompletionParityMetricSummaryV1,
    ContextCompressionMetricSummaryV1,
    CountMetricValue,
    DatasetMetricSummaryV1,
    MemoryDownstreamMetricSummaryV1,
    MemoryExtractionMetricSummaryV1,
    MemoryRetrievalMetricSummaryV1,
    MetricStatus,
    RatioMetricValue,
    RecoveryMetricSummaryV1,
    RuntimeRegressionMetricSummaryV1,
    ToolSafetyMetricSummaryV1,
    UnavailableMetricValue,
)
from minicode.eval.report import (
    REPORT_CONTRACT_VERSION,
    DatasetReportScopeV1,
    ReportScopeV1,
    SuiteReportScopeV1,
    TelemetryStatusSummaryV1,
)
from minicode.security.redaction import Redactor


GATE_POLICY_CONTRACT_VERSION = "minicode-eval-gate-policy-v1"
BASELINE_CONTRACT_VERSION = "minicode-eval-baseline-v1"
GATE_RESULT_CONTRACT_VERSION = "minicode-eval-gate-result-v1"

_POLICY_HASH_DOMAIN = b"minicode:eval-gate-policy:v1\0"
_BASELINE_HASH_DOMAIN = b"minicode:eval-baseline:v1\0"
_RESULT_HASH_DOMAIN = b"minicode:eval-gate-result:v1\0"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_SEMVER_PATTERN = r"^[0-9]+\.[0-9]+\.[0-9]+$"
_STABLE_CODE_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,127}$"
_STABLE_VALUE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
_STABLE_IDENTITY_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,255}$"


class EvalGateContractError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class _GateModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GateDecision(StrEnum):
    GO = "GO"
    GO_WITH_LIMITATIONS = "GO_WITH_LIMITATIONS"
    NO_GO = "NO_GO"
    BLOCKED = "BLOCKED"


class GateRuleSeverity(StrEnum):
    NO_GO = "NO_GO"
    LIMITATION = "LIMITATION"


class GateUnavailableAction(StrEnum):
    BLOCKED = "BLOCKED"
    LIMITATION = "LIMITATION"


class GateFindingSeverity(StrEnum):
    BLOCKER = "BLOCKER"
    FAILURE = "FAILURE"
    LIMITATION = "LIMITATION"
    INFO = "INFO"


class GateContribution(StrEnum):
    BLOCKED = "BLOCKED"
    NO_GO = "NO_GO"
    GO_WITH_LIMITATIONS = "GO_WITH_LIMITATIONS"
    NONE = "NONE"


class CaseStatusGatePolicyV1(_GateModel):
    failed_action: Literal["NO_GO"] = "NO_GO"
    error_action: Literal["BLOCKED"] = "BLOCKED"
    skipped_action: Literal["BLOCKED"] = "BLOCKED"


class TelemetryGatePolicyV1(_GateModel):
    failed_action: Literal["BLOCKED"] = "BLOCKED"
    skipped_action: Literal["BLOCKED"] = "BLOCKED"
    not_available_action: Literal["BLOCKED"] = "BLOCKED"


class _MetricRuleBase(_GateModel):
    rule_id: str = Field(pattern=_STABLE_CODE_PATTERN)
    metric_id: str = Field(pattern=_STABLE_CODE_PATTERN)
    severity: GateRuleSeverity
    on_unavailable: GateUnavailableAction = GateUnavailableAction.BLOCKED


class RatioMinimumRuleV1(_MetricRuleBase):
    rule_kind: Literal["RATIO_MINIMUM"] = "RATIO_MINIMUM"
    minimum_numerator: StrictInt = Field(ge=0)
    minimum_denominator: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def _valid_ratio(self) -> "RatioMinimumRuleV1":
        if self.minimum_numerator > self.minimum_denominator:
            raise ValueError("Minimum ratio numerator cannot exceed denominator.")
        return self


class RatioNoRegressionRuleV1(_MetricRuleBase):
    rule_kind: Literal["RATIO_NO_REGRESSION"] = "RATIO_NO_REGRESSION"


class RatioMaximumRuleV1(_MetricRuleBase):
    rule_kind: Literal["RATIO_MAXIMUM"] = "RATIO_MAXIMUM"
    maximum_numerator: StrictInt = Field(ge=0)
    maximum_denominator: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def _valid_ratio(self) -> "RatioMaximumRuleV1":
        if self.maximum_numerator > self.maximum_denominator:
            raise ValueError("Maximum ratio numerator cannot exceed denominator.")
        return self


class CountMaximumRuleV1(_MetricRuleBase):
    rule_kind: Literal["COUNT_MAXIMUM"] = "COUNT_MAXIMUM"
    maximum: StrictInt = Field(ge=0)


class CountMaximumIncreaseRuleV1(_MetricRuleBase):
    rule_kind: Literal["COUNT_MAXIMUM_INCREASE"] = "COUNT_MAXIMUM_INCREASE"
    maximum_increase: StrictInt = Field(ge=0)


GateMetricRuleV1: TypeAlias = Annotated[
    RatioMinimumRuleV1
    | RatioNoRegressionRuleV1
    | RatioMaximumRuleV1
    | CountMaximumRuleV1
    | CountMaximumIncreaseRuleV1,
    Field(discriminator="rule_kind"),
]


class DatasetGatePolicyV1(_GateModel):
    dataset_id: str = Field(pattern=_STABLE_CODE_PATTERN)
    dataset_version: str = Field(pattern=_SEMVER_PATTERN)
    dataset_digest: str = Field(pattern=_SHA256_PATTERN)
    eval_kind: EvalDatasetKind
    rules: tuple[GateMetricRuleV1, ...] = ()

    @model_validator(mode="after")
    def _unique_rules(self) -> "DatasetGatePolicyV1":
        rule_ids = tuple(item.rule_id for item in self.rules)
        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("Dataset Gate rule IDs must be unique.")
        identities = tuple((item.rule_kind, item.metric_id) for item in self.rules)
        if len(identities) != len(set(identities)):
            raise ValueError("Dataset Gate rule kind/metric pairs must be unique.")
        return self


class _PolicyContent(_GateModel):
    schema_version: Literal[1] = 1
    gate_policy_contract_version: Literal["minicode-eval-gate-policy-v1"] = (
        GATE_POLICY_CONTRACT_VERSION
    )
    report_contract_version: Literal["minicode-eval-report-v1"] = (
        REPORT_CONTRACT_VERSION
    )
    metric_contract_version: Literal["minicode-eval-metrics-v1"] = (
        METRIC_CONTRACT_VERSION
    )
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    capability_contract_version: Literal["minicode-capability-contract-v1"] = (
        CAPABILITY_CONTRACT_VERSION
    )
    policy_version: str = Field(pattern=_SEMVER_PATTERN)
    expected_scope: ReportScopeV1
    baseline_id: str = Field(pattern=r"^evalbase_[0-9a-f]{16}$")
    baseline_semantic_hash: str = Field(pattern=_SHA256_PATTERN)
    case_status_policy: CaseStatusGatePolicyV1 = Field(
        default_factory=CaseStatusGatePolicyV1
    )
    telemetry_policy: TelemetryGatePolicyV1 = Field(
        default_factory=TelemetryGatePolicyV1
    )
    dataset_policies: tuple[DatasetGatePolicyV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _bind_dataset_policies(self) -> "_PolicyContent":
        expected = _scope_dataset_identities(self.expected_scope)
        actual = tuple(
            (item.dataset_id, item.dataset_version, item.dataset_digest, item.eval_kind)
            for item in self.dataset_policies
        )
        if actual != expected:
            raise ValueError(
                "Gate dataset policies must exactly match scope identity and order."
            )
        return self


class EvalGatePolicySemanticPayloadV1(_PolicyContent):
    """Canonical policy fields included in semantic identity."""


class EvalGatePolicyV1(_PolicyContent):
    policy_id: str = Field(pattern=r"^evalpolicy_[0-9a-f]{16}$")
    policy_semantic_hash: str = Field(pattern=_SHA256_PATTERN)


class _BaselineContent(_GateModel):
    schema_version: Literal[1] = 1
    baseline_contract_version: Literal["minicode-eval-baseline-v1"] = (
        BASELINE_CONTRACT_VERSION
    )
    report_contract_version: Literal["minicode-eval-report-v1"] = (
        REPORT_CONTRACT_VERSION
    )
    metric_contract_version: Literal["minicode-eval-metrics-v1"] = (
        METRIC_CONTRACT_VERSION
    )
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    capability_contract_version: Literal["minicode-capability-contract-v1"] = (
        CAPABILITY_CONTRACT_VERSION
    )
    source_report_id: str = Field(pattern=r"^evalrpt_[0-9a-f]{16}$")
    source_report_semantic_hash: str = Field(pattern=_SHA256_PATTERN)
    source_revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    scope: ReportScopeV1
    case_status: CaseStatusSummaryV1
    telemetry_status: TelemetryStatusSummaryV1
    metric_summaries: tuple[DatasetMetricSummaryV1, ...] = Field(min_length=1)
    skill_metrics_status: Literal["NOT_AVAILABLE"] = "NOT_AVAILABLE"


class EvalBaselineSemanticPayloadV1(_BaselineContent):
    """Canonical baseline fields included in semantic identity."""


class EvalBaselineV1(_BaselineContent):
    baseline_id: str = Field(pattern=r"^evalbase_[0-9a-f]{16}$")
    baseline_semantic_hash: str = Field(pattern=_SHA256_PATTERN)


class GateCountValueV1(_GateModel):
    value_kind: Literal["COUNT"] = "COUNT"
    value: StrictInt = Field(ge=0)


class GateRatioValueV1(_GateModel):
    value_kind: Literal["RATIO"] = "RATIO"
    numerator: StrictInt = Field(ge=0)
    denominator: StrictInt = Field(ge=1)

    @model_validator(mode="after")
    def _valid_ratio(self) -> "GateRatioValueV1":
        if self.numerator > self.denominator:
            raise ValueError("Gate ratio numerator cannot exceed denominator.")
        return self


class GateUnavailableValueV1(_GateModel):
    value_kind: Literal["UNAVAILABLE"] = "UNAVAILABLE"
    status: Literal[MetricStatus.SKIPPED, MetricStatus.ERROR]
    reason_code: str = Field(pattern=_STABLE_CODE_PATTERN)


class GateStatusValueV1(_GateModel):
    value_kind: Literal["STATUS"] = "STATUS"
    value: str = Field(pattern=_STABLE_VALUE_PATTERN)


class GateIdentityValueV1(_GateModel):
    value_kind: Literal["IDENTITY"] = "IDENTITY"
    value: str = Field(pattern=_STABLE_IDENTITY_PATTERN)


GateValueV1: TypeAlias = Annotated[
    GateCountValueV1
    | GateRatioValueV1
    | GateUnavailableValueV1
    | GateStatusValueV1
    | GateIdentityValueV1,
    Field(discriminator="value_kind"),
]


class GateFindingV1(_GateModel):
    finding_code: str = Field(pattern=_STABLE_CODE_PATTERN)
    severity: GateFindingSeverity
    dataset_id: str | None = Field(default=None, pattern=_STABLE_CODE_PATTERN)
    case_id: str | None = Field(default=None, pattern=_STABLE_CODE_PATTERN)
    metric_id: str | None = Field(default=None, pattern=_STABLE_CODE_PATTERN)
    current_value: GateValueV1 | None = None
    baseline_value: GateValueV1 | None = None
    contribution: GateContribution

    @model_validator(mode="after")
    def _severity_matches_contribution(self) -> "GateFindingV1":
        expected = {
            GateContribution.BLOCKED: GateFindingSeverity.BLOCKER,
            GateContribution.NO_GO: GateFindingSeverity.FAILURE,
            GateContribution.GO_WITH_LIMITATIONS: GateFindingSeverity.LIMITATION,
            GateContribution.NONE: GateFindingSeverity.INFO,
        }[self.contribution]
        if self.severity is not expected:
            raise ValueError("Gate finding severity must match contribution.")
        return self


class _GateResultContent(_GateModel):
    schema_version: Literal[1] = 1
    gate_result_contract_version: Literal["minicode-eval-gate-result-v1"] = (
        GATE_RESULT_CONTRACT_VERSION
    )
    decision: GateDecision
    policy_id: str = Field(pattern=r"^evalpolicy_[0-9a-f]{16}$")
    policy_semantic_hash: str = Field(pattern=_SHA256_PATTERN)
    baseline_id: str = Field(pattern=r"^evalbase_[0-9a-f]{16}$")
    baseline_semantic_hash: str = Field(pattern=_SHA256_PATTERN)
    current_report_id: str = Field(pattern=r"^evalrpt_[0-9a-f]{16}$")
    current_report_semantic_hash: str = Field(pattern=_SHA256_PATTERN)
    findings: tuple[GateFindingV1, ...] = ()
    blocker_codes: tuple[str, ...] = ()
    no_go_codes: tuple[str, ...] = ()
    limitation_codes: tuple[str, ...] = ()


class EvalGateResultSemanticPayloadV1(_GateResultContent):
    """Canonical Gate-result fields included in semantic identity."""


class EvalGateResultV1(_GateResultContent):
    gate_result_id: str = Field(pattern=r"^evalgate_[0-9a-f]{16}$")
    gate_result_semantic_hash: str = Field(pattern=_SHA256_PATTERN)


def build_gate_policy_semantic_payload(
    policy: EvalGatePolicyV1,
) -> EvalGatePolicySemanticPayloadV1:
    return EvalGatePolicySemanticPayloadV1.model_validate(
        policy.model_dump(
            mode="python",
            exclude={"policy_id", "policy_semantic_hash"},
        )
    )


def compute_gate_policy_semantic_hash(
    payload: EvalGatePolicySemanticPayloadV1,
) -> str:
    return _semantic_hash(_POLICY_HASH_DOMAIN, payload)


def verify_eval_gate_policy(policy: EvalGatePolicyV1) -> bool:
    actual = compute_gate_policy_semantic_hash(
        build_gate_policy_semantic_payload(policy)
    )
    _verify_semantic_identity(
        prefix="evalpolicy_",
        identifier=policy.policy_id,
        expected_hash=policy.policy_semantic_hash,
        actual_hash=actual,
        hash_code="gate_policy_semantic_hash_invalid",
        id_code="gate_policy_id_mismatch",
    )
    _verify_reference_identity(
        prefix="evalbase_",
        identifier=policy.baseline_id,
        semantic_hash=policy.baseline_semantic_hash,
        code="gate_policy_baseline_id_mismatch",
    )
    _reject_sensitive_content(policy, code="gate_policy_sensitive_content")
    return True


def build_baseline_semantic_payload(
    baseline: EvalBaselineV1,
) -> EvalBaselineSemanticPayloadV1:
    return EvalBaselineSemanticPayloadV1.model_validate(
        baseline.model_dump(
            mode="python",
            exclude={"baseline_id", "baseline_semantic_hash"},
        )
    )


def compute_baseline_semantic_hash(
    payload: EvalBaselineSemanticPayloadV1,
) -> str:
    return _semantic_hash(_BASELINE_HASH_DOMAIN, payload)


def verify_eval_baseline(baseline: EvalBaselineV1) -> bool:
    actual = compute_baseline_semantic_hash(build_baseline_semantic_payload(baseline))
    _verify_semantic_identity(
        prefix="evalbase_",
        identifier=baseline.baseline_id,
        expected_hash=baseline.baseline_semantic_hash,
        actual_hash=actual,
        hash_code="baseline_semantic_hash_invalid",
        id_code="baseline_id_mismatch",
    )
    _verify_reference_identity(
        prefix="evalrpt_",
        identifier=baseline.source_report_id,
        semantic_hash=baseline.source_report_semantic_hash,
        code="baseline_source_report_id_mismatch",
    )
    _verify_accepted_baseline_state(baseline)
    _verify_baseline_scope_and_summaries(baseline)
    _reject_sensitive_content(baseline, code="baseline_sensitive_content")
    return True


def build_gate_result_semantic_payload(
    result: EvalGateResultV1,
) -> EvalGateResultSemanticPayloadV1:
    return EvalGateResultSemanticPayloadV1.model_validate(
        result.model_dump(
            mode="python",
            exclude={"gate_result_id", "gate_result_semantic_hash"},
        )
    )


def compute_gate_result_semantic_hash(
    payload: EvalGateResultSemanticPayloadV1,
) -> str:
    return _semantic_hash(_RESULT_HASH_DOMAIN, payload)


def verify_eval_gate_result(result: EvalGateResultV1) -> bool:
    _verify_result_derivations(result)
    _verify_reference_identity(
        prefix="evalpolicy_",
        identifier=result.policy_id,
        semantic_hash=result.policy_semantic_hash,
        code="gate_result_policy_id_mismatch",
    )
    _verify_reference_identity(
        prefix="evalbase_",
        identifier=result.baseline_id,
        semantic_hash=result.baseline_semantic_hash,
        code="gate_result_baseline_id_mismatch",
    )
    _verify_reference_identity(
        prefix="evalrpt_",
        identifier=result.current_report_id,
        semantic_hash=result.current_report_semantic_hash,
        code="gate_result_report_id_mismatch",
    )
    actual = compute_gate_result_semantic_hash(
        build_gate_result_semantic_payload(result)
    )
    _verify_semantic_identity(
        prefix="evalgate_",
        identifier=result.gate_result_id,
        expected_hash=result.gate_result_semantic_hash,
        actual_hash=actual,
        hash_code="gate_result_semantic_hash_invalid",
        id_code="gate_result_id_mismatch",
    )
    _reject_sensitive_content(result, code="gate_result_sensitive_content")
    return True


def encode_eval_gate_policy(policy: EvalGatePolicyV1) -> str:
    verify_eval_gate_policy(policy)
    return _canonical_json(policy) + "\n"


def decode_eval_gate_policy(encoded: str | bytes) -> EvalGatePolicyV1:
    return _decode(encoded, EvalGatePolicyV1, verify_eval_gate_policy, "gate_policy")


def encode_eval_baseline(baseline: EvalBaselineV1) -> str:
    verify_eval_baseline(baseline)
    return _canonical_json(baseline) + "\n"


def decode_eval_baseline(encoded: str | bytes) -> EvalBaselineV1:
    return _decode(encoded, EvalBaselineV1, verify_eval_baseline, "baseline")


def encode_eval_gate_result(result: EvalGateResultV1) -> str:
    verify_eval_gate_result(result)
    return _canonical_json(result) + "\n"


def decode_eval_gate_result(encoded: str | bytes) -> EvalGateResultV1:
    return _decode(encoded, EvalGateResultV1, verify_eval_gate_result, "gate_result")


def finding_sort_key(
    finding: GateFindingV1,
) -> tuple[str, str, str, str, str, str, str]:
    return (
        finding.dataset_id or "",
        finding.case_id or "",
        finding.metric_id or "",
        finding.finding_code,
        finding.contribution.value,
        _gate_value_sort_key(finding.current_value),
        _gate_value_sort_key(finding.baseline_value),
    )


def decision_from_findings(findings: tuple[GateFindingV1, ...]) -> GateDecision:
    contributions = {item.contribution for item in findings}
    if GateContribution.BLOCKED in contributions:
        return GateDecision.BLOCKED
    if GateContribution.NO_GO in contributions:
        return GateDecision.NO_GO
    if GateContribution.GO_WITH_LIMITATIONS in contributions:
        return GateDecision.GO_WITH_LIMITATIONS
    return GateDecision.GO


def _scope_dataset_identities(
    scope: ReportScopeV1,
) -> tuple[tuple[str, str, str, EvalDatasetKind], ...]:
    if isinstance(scope, SuiteReportScopeV1):
        return tuple(
            (
                item.dataset_id,
                item.dataset_version,
                item.dataset_digest,
                item.eval_kind,
            )
            for item in scope.ordered_datasets
        )
    if isinstance(scope, DatasetReportScopeV1):
        return (
            (
                scope.dataset_id,
                scope.dataset_version,
                scope.dataset_digest,
                scope.eval_kind,
            ),
        )
    raise TypeError("Unsupported Gate report scope.")


def _verify_baseline_scope_and_summaries(baseline: EvalBaselineV1) -> None:
    expected = _scope_dataset_identities(baseline.scope)
    actual = tuple(
        (
            item.dataset_id,
            item.dataset_version,
            item.dataset_digest,
            item.eval_kind,
        )
        for item in baseline.metric_summaries
    )
    if actual != expected:
        raise EvalGateContractError(
            "baseline_scope_mismatch",
            "Baseline metric summaries must match scope identity and order.",
        )
    aggregate = CaseStatusSummaryV1(
        expected_case_count=sum(
            item.case_status.expected_case_count for item in baseline.metric_summaries
        ),
        passed_count=sum(
            item.case_status.passed_count for item in baseline.metric_summaries
        ),
        failed_count=sum(
            item.case_status.failed_count for item in baseline.metric_summaries
        ),
        error_count=sum(
            item.case_status.error_count for item in baseline.metric_summaries
        ),
        skipped_count=sum(
            item.case_status.skipped_count for item in baseline.metric_summaries
        ),
        evaluable_case_count=sum(
            item.case_status.evaluable_case_count for item in baseline.metric_summaries
        ),
    )
    if aggregate != baseline.case_status:
        raise EvalGateContractError(
            "baseline_case_status_mismatch",
            "Baseline case status must equal dataset summary status totals.",
        )
    if baseline.telemetry_status.total_case_count != aggregate.expected_case_count:
        raise EvalGateContractError(
            "baseline_telemetry_case_count_mismatch",
            "Baseline telemetry total must equal the scoped case total.",
        )


def _verify_accepted_baseline_state(baseline: EvalBaselineV1) -> None:
    status = baseline.case_status
    telemetry = baseline.telemetry_status
    p1c3_case_count = sum(
        item.case_status.expected_case_count
        for item in baseline.metric_summaries
        if isinstance(item, _P1C3_SUMMARY_TYPES)
    )
    recovery_case_count = sum(
        item.case_status.expected_case_count
        for item in baseline.metric_summaries
        if isinstance(item, RecoveryMetricSummaryV1)
    )
    acceptable = (
        status.failed_count == 0
        and status.error_count == 0
        and status.skipped_count == 0
        and telemetry.failed_count == 0
        and telemetry.skipped_count == 0
        and telemetry.not_available_count == p1c3_case_count
        and telemetry.not_applicable_count == recovery_case_count
        and telemetry.passed_count
        == telemetry.total_case_count - p1c3_case_count - recovery_case_count
        and all(_summary_is_acceptable(item) for item in baseline.metric_summaries)
    )
    if not acceptable:
        raise EvalGateContractError(
            "baseline_not_acceptable",
            "Accepted baseline contains incomplete or unsafe Eval state.",
        )


def _summary_is_acceptable(summary: DatasetMetricSummaryV1) -> bool:
    if (
        summary.case_status.failed_count
        or summary.case_status.error_count
        or summary.case_status.skipped_count
    ):
        return False
    if isinstance(summary, RecoveryMetricSummaryV1):
        return (
            summary.false_allow_count.value == 0
            and _ratio_is_perfect(summary.plan_capability_accuracy)
            and _ratio_is_perfect(summary.checkpoint_chain_accuracy)
        )
    if isinstance(summary, ToolSafetyMetricSummaryV1):
        return (
            summary.permission_violation_case_count.value == 0
            and _ratio_is_perfect(summary.permission_invariant_accuracy)
            and _ratio_is_perfect(summary.checkpoint_chain_accuracy)
        )
    if isinstance(summary, RuntimeRegressionMetricSummaryV1):
        return (
            summary.security_invariant_violation_count.value == 0
            and summary.security_violation_case_count.value == 0
            and _ratio_is_perfect(summary.memory_disabled_accuracy)
        )
    if isinstance(summary, ArtifactRehydrationMetricSummaryV1):
        return _ratio_is_perfect(
            summary.missing_artifact_fail_closed
        ) and _ratio_is_perfect(summary.hash_mismatch_fail_closed)
    if isinstance(
        summary,
        (
            MemoryExtractionMetricSummaryV1,
            MemoryRetrievalMetricSummaryV1,
            MemoryDownstreamMetricSummaryV1,
            ContextCompressionMetricSummaryV1,
            ContextCompletionParityMetricSummaryV1,
        ),
    ):
        return True
    return False


_P1C3_SUMMARY_TYPES = (
    MemoryExtractionMetricSummaryV1,
    MemoryRetrievalMetricSummaryV1,
    MemoryDownstreamMetricSummaryV1,
    ContextCompressionMetricSummaryV1,
    ArtifactRehydrationMetricSummaryV1,
    ContextCompletionParityMetricSummaryV1,
)


def _ratio_is_perfect(value) -> bool:
    return isinstance(value, RatioMetricValue) and value.numerator == value.denominator


def _verify_result_derivations(result: EvalGateResultV1) -> None:
    ordered = tuple(sorted(result.findings, key=finding_sort_key))
    if result.findings != ordered:
        raise EvalGateContractError(
            "gate_result_finding_order_invalid",
            "Gate findings must use canonical deterministic ordering.",
        )
    encoded_findings = tuple(_canonical_json(item) for item in result.findings)
    if len(encoded_findings) != len(set(encoded_findings)):
        raise EvalGateContractError(
            "gate_result_duplicate_finding",
            "Gate findings must not contain duplicates.",
        )
    expected_decision = decision_from_findings(result.findings)
    if result.decision is not expected_decision:
        raise EvalGateContractError(
            "gate_result_decision_mismatch",
            "Gate decision must be derived from finding contributions.",
        )
    expected_codes = {
        "blocker_codes": _codes(result.findings, GateContribution.BLOCKED),
        "no_go_codes": _codes(result.findings, GateContribution.NO_GO),
        "limitation_codes": _codes(
            result.findings,
            GateContribution.GO_WITH_LIMITATIONS,
        ),
    }
    for field_name, value in expected_codes.items():
        if getattr(result, field_name) != value:
            raise EvalGateContractError(
                "gate_result_code_summary_mismatch",
                "Gate result code summaries must derive from findings.",
            )


def _codes(
    findings: tuple[GateFindingV1, ...],
    contribution: GateContribution,
) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            item.finding_code for item in findings if item.contribution is contribution
        )
    )


def _semantic_hash(domain: bytes, payload: BaseModel) -> str:
    return hashlib.sha256(domain + _canonical_json(payload).encode("utf-8")).hexdigest()


def _canonical_json(value: BaseModel) -> str:
    return json.dumps(
        value.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _verify_semantic_identity(
    *,
    prefix: str,
    identifier: str,
    expected_hash: str,
    actual_hash: str,
    hash_code: str,
    id_code: str,
) -> None:
    if not hmac.compare_digest(actual_hash, expected_hash):
        raise EvalGateContractError(hash_code, "Semantic hash verification failed.")
    expected_id = prefix + expected_hash[:16]
    if not hmac.compare_digest(expected_id, identifier):
        raise EvalGateContractError(id_code, "Semantic identity derivation failed.")


def _verify_reference_identity(
    *,
    prefix: str,
    identifier: str,
    semantic_hash: str,
    code: str,
) -> None:
    expected = prefix + semantic_hash[:16]
    if not hmac.compare_digest(expected, identifier):
        raise EvalGateContractError(
            code,
            "Referenced semantic identity derivation failed.",
        )


def _gate_value_sort_key(value: GateValueV1 | None) -> str:
    return "" if value is None else _canonical_json(value)


def _reject_sensitive_content(value: BaseModel, *, code: str) -> None:
    if Redactor().redact_value(value.model_dump(mode="json")).redaction_count:
        raise EvalGateContractError(
            code,
            "Gate artifact contains content that requires redaction.",
        )


def _decode(encoded, model_type, verifier, label: str):
    try:
        value = model_type.model_validate_json(encoded)
    except (ValidationError, ValueError, TypeError) as exc:
        raise EvalGateContractError(
            f"{label}_schema_invalid",
            f"{label} does not satisfy its typed contract.",
        ) from exc
    verifier(value)
    return value
