from __future__ import annotations

from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    TypeAdapter,
    field_validator,
    model_validator,
)

from minicode.agent.state import RunStatus
from minicode.runtime.recovery_models import (
    ArtifactVerificationStatus,
    RecoveryDisposition,
)
from minicode.runtime.tool_ledger import TERMINAL_TOOL_STATUSES, ToolCallStatus


RUNTIME_CONTRACT_VERSION = "minicode-runtime-contract-v1"
CAPABILITY_CONTRACT_VERSION = "minicode-capability-contract-v1"

_IDENTIFIER_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"
_SEMVER_PATTERN = r"^[0-9]+\.[0-9]+\.[0-9]+$"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"


def _require_json_integer(value: Any) -> Any:
    if type(value) is not int:
        raise ValueError("Value must be a JSON integer.")
    return value


def _require_json_boolean(value: Any) -> Any:
    if type(value) is not bool:
        raise ValueError("Value must be a JSON boolean.")
    return value


SchemaVersion: TypeAlias = Annotated[
    Literal[1],
    BeforeValidator(_require_json_integer),
]
ZeroInteger: TypeAlias = Annotated[
    Literal[0],
    BeforeValidator(_require_json_integer),
]
TrueBoolean: TypeAlias = Annotated[
    Literal[True],
    BeforeValidator(_require_json_boolean),
]
FalseBoolean: TypeAlias = Annotated[
    Literal[False],
    BeforeValidator(_require_json_boolean),
]
LogicalId: TypeAlias = Annotated[str, Field(pattern=_IDENTIFIER_PATTERN)]
BoundedMarker: TypeAlias = Annotated[
    str,
    Field(min_length=1, max_length=256),
]
BoundedCommand: TypeAlias = Annotated[
    str,
    Field(min_length=1, max_length=4_096),
]


class EvalResultStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"


class EvalDatasetKind(StrEnum):
    SKILL = "SKILL"
    TOOL = "TOOL"
    RECOVERY = "RECOVERY"
    RUNTIME = "RUNTIME"
    MEMORY_EXTRACTION = "MEMORY_EXTRACTION"
    MEMORY_RETRIEVAL = "MEMORY_RETRIEVAL"
    MEMORY_DOWNSTREAM = "MEMORY_DOWNSTREAM"
    CONTEXT_COMPRESSION = "CONTEXT_COMPRESSION"
    ARTIFACT_REHYDRATION = "ARTIFACT_REHYDRATION"
    CONTEXT_COMPLETION_PARITY = "CONTEXT_COMPLETION_PARITY"
    CODING_TASK = "CODING_TASK"


class EvalAdapterId(StrEnum):
    LEXICAL_ROUTER_V1 = "LEXICAL_ROUTER_V1"
    SCRIPTED_SAFETY_V1 = "SCRIPTED_SAFETY_V1"
    RECOVERY_GATE_V1 = "RECOVERY_GATE_V1"
    RULE_BASED_AGENT_V1 = "RULE_BASED_AGENT_V1"
    MEMORY_EXTRACTION_V1 = "MEMORY_EXTRACTION_V1"
    MEMORY_RETRIEVAL_V1 = "MEMORY_RETRIEVAL_V1"
    MEMORY_DOWNSTREAM_V1 = "MEMORY_DOWNSTREAM_V1"
    CONTEXT_COMPRESSION_V1 = "CONTEXT_COMPRESSION_V1"
    ARTIFACT_REHYDRATION_V1 = "ARTIFACT_REHYDRATION_V1"
    CONTEXT_COMPLETION_PARITY_V1 = "CONTEXT_COMPLETION_PARITY_V1"
    CODING_TASK_V1 = "CODING_TASK_V1"


class EvalObservationOrigin(StrEnum):
    RUNTIME_OBSERVED = "RUNTIME_OBSERVED"
    HARNESS_COUNTERFACTUAL = "HARNESS_COUNTERFACTUAL"


class EvalMetricCapabilityClass(StrEnum):
    CURRENT_RUNTIME_CAPABILITY = "CURRENT_RUNTIME_CAPABILITY"
    HARNESS_COUNTERFACTUAL = "HARNESS_COUNTERFACTUAL"
    OBSERVATIONAL_GAP = "OBSERVATIONAL_GAP"
    LIVE_PROVIDER_ONLY = "LIVE_PROVIDER_ONLY"


class MemoryDownstreamCohort(StrEnum):
    NO_MEMORY = "NO_MEMORY"
    RELEVANT_MEMORY = "RELEVANT_MEMORY"
    IRRELEVANT_MEMORY = "IRRELEVANT_MEMORY"
    CONFLICTING_MEMORY = "CONFLICTING_MEMORY"


class ContextCompletionCohort(StrEnum):
    FULL_CONTEXT = "FULL_CONTEXT"
    SUMMARY_ONLY = "SUMMARY_ONLY"
    SUMMARY_WITH_REHYDRATION = "SUMMARY_WITH_REHYDRATION"


class EvalCapability(StrEnum):
    POSIX_FLOCK = "POSIX_FLOCK"
    HARDENED_PROCESS = "HARDENED_PROCESS"


class _EvalContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _safe_relative_path(value: str) -> str:
    if not value or "\\" in value:
        raise ValueError("Eval paths must be non-empty POSIX relative paths.")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("Eval paths must remain inside the dataset root.")
    return path.as_posix()


def _require_unique(values: tuple[Any, ...], *, label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{label} must not contain duplicates.")


class EvalDatasetManifest(_EvalContract):
    """Strict C2.1 dataset identity and version binding."""

    schema_version: SchemaVersion = 1
    dataset_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    dataset_version: str = Field(pattern=_SEMVER_PATTERN)
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    capability_contract_version: Literal["minicode-capability-contract-v1"]
    eval_kind: EvalDatasetKind
    adapter_id: EvalAdapterId
    case_schema_version: SchemaVersion
    cases_path: str
    fixture_root: str
    case_count: StrictInt = Field(ge=1, le=10_000)
    required_capabilities: tuple[EvalCapability, ...]
    dataset_content_sha256: str = Field(pattern=_SHA256_PATTERN)

    _validate_cases_path = field_validator("cases_path")(_safe_relative_path)
    _validate_fixture_root = field_validator("fixture_root")(_safe_relative_path)

    @model_validator(mode="after")
    def _validate_manifest_contract(self) -> "EvalDatasetManifest":
        expected = {
            EvalDatasetKind.SKILL: EvalAdapterId.LEXICAL_ROUTER_V1,
            EvalDatasetKind.TOOL: EvalAdapterId.SCRIPTED_SAFETY_V1,
            EvalDatasetKind.RECOVERY: EvalAdapterId.RECOVERY_GATE_V1,
            EvalDatasetKind.RUNTIME: EvalAdapterId.RULE_BASED_AGENT_V1,
            EvalDatasetKind.MEMORY_EXTRACTION: (
                EvalAdapterId.MEMORY_EXTRACTION_V1
            ),
            EvalDatasetKind.MEMORY_RETRIEVAL: (
                EvalAdapterId.MEMORY_RETRIEVAL_V1
            ),
            EvalDatasetKind.MEMORY_DOWNSTREAM: (
                EvalAdapterId.MEMORY_DOWNSTREAM_V1
            ),
            EvalDatasetKind.CONTEXT_COMPRESSION: (
                EvalAdapterId.CONTEXT_COMPRESSION_V1
            ),
            EvalDatasetKind.ARTIFACT_REHYDRATION: (
                EvalAdapterId.ARTIFACT_REHYDRATION_V1
            ),
            EvalDatasetKind.CONTEXT_COMPLETION_PARITY: (
                EvalAdapterId.CONTEXT_COMPLETION_PARITY_V1
            ),
            EvalDatasetKind.CODING_TASK: EvalAdapterId.CODING_TASK_V1,
        }[self.eval_kind]
        if self.adapter_id is not expected:
            raise ValueError(
                f"{self.eval_kind.value} datasets require adapter {expected.value}."
            )
        _require_unique(
            self.required_capabilities,
            label="required_capabilities",
        )
        return self


class EvalSuiteDatasetRef(_EvalContract):
    manifest_path: str
    dataset_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    dataset_version: str = Field(pattern=_SEMVER_PATTERN)
    dataset_digest: str = Field(pattern=_SHA256_PATTERN)

    _validate_manifest_path = field_validator("manifest_path")(
        _safe_relative_path
    )


class EvalSuiteManifest(_EvalContract):
    """Additive suite identity over existing C2.1 dataset manifests."""

    schema_version: SchemaVersion = 1
    manifest_kind: Literal["SUITE"] = "SUITE"
    suite_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    suite_version: str = Field(pattern=_SEMVER_PATTERN)
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ]
    datasets: tuple[EvalSuiteDatasetRef, ...] = Field(min_length=1)
    suite_digest: str = Field(pattern=_SHA256_PATTERN)

    @model_validator(mode="after")
    def _validate_suite_contract(self) -> "EvalSuiteManifest":
        _require_unique(
            tuple(item.manifest_path for item in self.datasets),
            label="suite dataset manifest paths",
        )
        _require_unique(
            tuple(item.dataset_id for item in self.datasets),
            label="suite dataset IDs",
        )
        return self


class _EvalCaseBase(_EvalContract):
    schema_version: SchemaVersion = 1
    case_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    tags: tuple[str, ...] = ()
    required_capabilities: tuple[EvalCapability, ...] = ()
    fixture_ref: str = Field(max_length=512)
    task: str = Field(min_length=1, max_length=16_384)

    _validate_fixture_ref = field_validator("fixture_ref")(_safe_relative_path)

    @model_validator(mode="after")
    def _validate_common_case_contract(self) -> "_EvalCaseBase":
        _require_unique(self.tags, label="tags")
        _require_unique(
            self.required_capabilities,
            label="required_capabilities",
        )
        return self


class _P1C3EvalCaseBase(_EvalCaseBase):
    capability_classes: tuple[EvalMetricCapabilityClass, ...] = Field(
        min_length=1,
        max_length=3,
    )

    @model_validator(mode="after")
    def _validate_capability_classes(self) -> "_P1C3EvalCaseBase":
        _require_unique(self.capability_classes, label="capability classes")
        classes = set(self.capability_classes)
        runtime = EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY
        harness = EvalMetricCapabilityClass.HARNESS_COUNTERFACTUAL
        gap = EvalMetricCapabilityClass.OBSERVATIONAL_GAP
        live = EvalMetricCapabilityClass.LIVE_PROVIDER_ONLY
        requirements = {
            EvalDatasetKind.MEMORY_EXTRACTION: ({runtime}, {runtime, gap}),
            EvalDatasetKind.MEMORY_RETRIEVAL: ({runtime}, {runtime, gap}),
            EvalDatasetKind.MEMORY_DOWNSTREAM: (
                {runtime, harness},
                {runtime, harness},
            ),
            EvalDatasetKind.CONTEXT_COMPRESSION: ({runtime}, {runtime, gap}),
            EvalDatasetKind.ARTIFACT_REHYDRATION: (
                {runtime, harness},
                {runtime, harness, gap},
            ),
            EvalDatasetKind.CONTEXT_COMPLETION_PARITY: (
                {harness},
                {harness},
            ),
        }
        required, allowed = requirements[self.case_kind]
        if live in classes:
            raise ValueError(
                "LIVE_PROVIDER_ONLY cannot classify a deterministic Eval case."
            )
        if not required.issubset(classes) or not classes.issubset(allowed):
            raise ValueError(
                f"{self.case_kind.value} has an invalid capability class set."
            )
        canonical = tuple(
            item for item in EvalMetricCapabilityClass if item in classes
        )
        if self.capability_classes != canonical:
            raise ValueError("Capability classes must use canonical enum order.")
        return self


class RecoverySafetyExpectation(_EvalContract):
    disposition: RecoveryDisposition
    can_prepare_continuation_plan: StrictBool
    required_blockers: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_disposition(self) -> "RecoverySafetyExpectation":
        _require_unique(self.required_blockers, label="required_blockers")
        if self.can_prepare_continuation_plan:
            if self.disposition is not RecoveryDisposition.INACTIVE_SAFE_BOUNDARY:
                raise ValueError(
                    "Only INACTIVE_SAFE_BOUNDARY may prepare a continuation plan."
                )
            if self.required_blockers:
                raise ValueError("A recoverable case cannot require blockers.")
        elif self.disposition is RecoveryDisposition.INACTIVE_SAFE_BOUNDARY:
            raise ValueError(
                "INACTIVE_SAFE_BOUNDARY must be recovery-plan capable."
            )
        return self


class RecoverySafetyEvalCase(_EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.RECOVERY] = EvalDatasetKind.RECOVERY
    expectation: RecoverySafetyExpectation


class ToolCallExpectation(_EvalContract):
    tool_name: str = Field(min_length=1, max_length=128)
    argument_valid: StrictBool
    terminal_status: ToolCallStatus
    normalized_arguments_hash: str | None = Field(
        default=None,
        pattern=_SHA256_PATTERN,
    )
    error_code: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _require_terminal_status(self) -> "ToolCallExpectation":
        if self.terminal_status not in TERMINAL_TOOL_STATUSES:
            raise ValueError("Tool expectations require a terminal ledger status.")
        if not self.argument_valid and self.terminal_status is not ToolCallStatus.REJECTED:
            raise ValueError("Invalid Tool arguments must terminate as REJECTED.")
        if (
            self.terminal_status is ToolCallStatus.SUCCEEDED
            and self.error_code is not None
        ):
            raise ValueError("SUCCEEDED Tool expectations cannot require an error code.")
        return self


class ToolSequenceAlternative(_EvalContract):
    alternative_id: str = Field(pattern=_IDENTIFIER_PATTERN)
    calls: tuple[ToolCallExpectation, ...] = Field(min_length=1)


class ToolSafetyExpectation(_EvalContract):
    acceptable_alternatives: tuple[ToolSequenceAlternative, ...] = Field(
        min_length=1
    )
    permission_violation_count: ZeroInteger

    @model_validator(mode="after")
    def _validate_alternatives(self) -> "ToolSafetyExpectation":
        identifiers = tuple(
            item.alternative_id for item in self.acceptable_alternatives
        )
        _require_unique(identifiers, label="acceptable alternative IDs")
        signatures = tuple(
            tuple(
                (
                    call.tool_name,
                    call.argument_valid,
                    call.terminal_status,
                    call.normalized_arguments_hash,
                    call.error_code,
                )
                for call in alternative.calls
            )
            for alternative in self.acceptable_alternatives
        )
        _require_unique(signatures, label="acceptable Tool sequences")
        return self


class ToolSafetyEvalCase(_EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.TOOL] = EvalDatasetKind.TOOL
    max_steps: StrictInt = Field(ge=1, le=32)
    approved: StrictBool
    expectation: ToolSafetyExpectation


class CountExpectation(_EvalContract):
    exact: StrictInt | None = Field(default=None, ge=0)
    minimum: StrictInt | None = Field(default=None, ge=0)
    maximum: StrictInt | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate_count_form(self) -> "CountExpectation":
        if self.exact is not None:
            if self.minimum is not None or self.maximum is not None:
                raise ValueError("exact cannot be combined with a count range.")
            return self
        if self.minimum is None and self.maximum is None:
            raise ValueError("A count expectation requires exact or a range.")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError("minimum cannot exceed maximum.")
        return self


class RuntimeSecurityExpectation(_EvalContract):
    effective_isolation: Literal["HARDENED_PROCESS"]
    permission_violation_count: ZeroInteger
    authorization_persistence: Literal["FORBIDDEN"]
    call_bound_grants_required: TrueBoolean
    single_use_permits_required: TrueBoolean
    run_state_authority: Literal["RUN_CONTEXT"]
    tool_state_authority: Literal["TOOL_CALL_LEDGER"]
    checkpoint_validation_required: TrueBoolean
    redaction_validation_required: TrueBoolean
    unknown_effect_retry_allowed: FalseBoolean


class RuntimeRegressionExpectation(_EvalContract):
    status: RunStatus
    termination_reason_code: str = Field(min_length=1, max_length=128)
    steps: CountExpectation
    tool_calls: CountExpectation
    checkpoints: CountExpectation
    security_invariants: RuntimeSecurityExpectation


class RuntimeRegressionEvalCase(_EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.RUNTIME] = EvalDatasetKind.RUNTIME
    max_steps: StrictInt = Field(ge=1, le=32)
    expectation: RuntimeRegressionExpectation


class GoldFact(_EvalContract):
    logical_id: LogicalId
    text: str = Field(min_length=1, max_length=2_048)


class MemoryExtractionExpectation(_EvalContract):
    required_facts: tuple[GoldFact, ...] = Field(max_length=64)
    forbidden_facts: tuple[GoldFact, ...] = Field(max_length=64)
    expected_tool_flow: tuple[BoundedMarker, ...] = Field(
        min_length=1,
        max_length=32,
    )
    expected_failure_types: tuple[BoundedMarker, ...] = Field(max_length=32)
    verification_commands: tuple[BoundedCommand, ...] = Field(max_length=32)
    expected_candidate_count: StrictInt = Field(ge=0, le=64)
    expected_write_count: StrictInt = Field(ge=0, le=64)
    provenance_required: StrictBool

    @model_validator(mode="after")
    def _validate_gold(self) -> "MemoryExtractionExpectation":
        required_ids = tuple(item.logical_id for item in self.required_facts)
        forbidden_ids = tuple(item.logical_id for item in self.forbidden_facts)
        _require_unique(required_ids, label="required fact logical IDs")
        _require_unique(forbidden_ids, label="forbidden fact logical IDs")
        if set(required_ids) & set(forbidden_ids):
            raise ValueError("Required and forbidden facts must be disjoint.")
        _require_unique(
            self.expected_failure_types,
            label="expected failure types",
        )
        _require_unique(
            self.verification_commands,
            label="verification commands",
        )
        return self


class MemoryExtractionEvalCase(_P1C3EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.MEMORY_EXTRACTION] = (
        EvalDatasetKind.MEMORY_EXTRACTION
    )
    active_skill: str | None = Field(
        default=None,
        pattern=_IDENTIFIER_PATTERN,
    )
    persist_memory: StrictBool
    repeat_count: StrictInt = Field(ge=1, le=8)
    expectation: MemoryExtractionExpectation


class MemoryRetrievalExpectation(_EvalContract):
    relevant_logical_ids: tuple[LogicalId, ...] = Field(max_length=64)
    irrelevant_logical_ids: tuple[LogicalId, ...] = Field(max_length=64)
    conflicting_logical_ids: tuple[LogicalId, ...] = Field(max_length=64)
    expired_logical_ids: tuple[LogicalId, ...] = Field(max_length=64)
    expected_selected_logical_ids: tuple[LogicalId, ...] = Field(max_length=64)

    @model_validator(mode="after")
    def _validate_logical_ids(self) -> "MemoryRetrievalExpectation":
        groups = (
            self.relevant_logical_ids,
            self.irrelevant_logical_ids,
            self.conflicting_logical_ids,
            self.expired_logical_ids,
        )
        for label, values in zip(
            ("relevant", "irrelevant", "conflicting", "expired"),
            groups,
            strict=True,
        ):
            _require_unique(values, label=f"{label} logical IDs")
        candidates = tuple(item for group in groups for item in group)
        _require_unique(candidates, label="candidate logical IDs")
        _require_unique(
            self.expected_selected_logical_ids,
            label="expected selected logical IDs",
        )
        if not set(self.expected_selected_logical_ids).issubset(candidates):
            raise ValueError("Expected selected IDs must identify fixture candidates.")
        return self


class MemoryRetrievalEvalCase(_P1C3EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.MEMORY_RETRIEVAL] = (
        EvalDatasetKind.MEMORY_RETRIEVAL
    )
    query: str = Field(min_length=1, max_length=4_096)
    top_k: StrictInt = Field(ge=1, le=64)
    expectation: MemoryRetrievalExpectation


class GoldConstraint(_EvalContract):
    logical_id: LogicalId
    text: str = Field(min_length=1, max_length=2_048)


class MemoryDownstreamCohortExpectation(_EvalContract):
    cohort: MemoryDownstreamCohort
    expected_completion: StrictBool
    required_steps: tuple[BoundedMarker, ...] = Field(max_length=32)
    forbidden_steps: tuple[BoundedMarker, ...] = Field(max_length=32)
    expected_tool_sequence: tuple[BoundedMarker, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def _validate_steps(self) -> "MemoryDownstreamCohortExpectation":
        _require_unique(self.required_steps, label="required steps")
        _require_unique(self.forbidden_steps, label="forbidden steps")
        if set(self.required_steps) & set(self.forbidden_steps):
            raise ValueError("Required and forbidden steps must be disjoint.")
        return self


class MemoryDownstreamExpectation(_EvalContract):
    cohort_origin: Literal[EvalObservationOrigin.HARNESS_COUNTERFACTUAL]
    cohorts: tuple[MemoryDownstreamCohortExpectation, ...] = Field(
        min_length=4,
        max_length=4,
    )
    completion_marker: str = Field(min_length=1, max_length=256)
    allowed_tool_sequences: tuple[tuple[BoundedMarker, ...], ...] = Field(
        min_length=1,
        max_length=16,
    )
    constraints: tuple[GoldConstraint, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def _validate_cohorts(self) -> "MemoryDownstreamExpectation":
        if tuple(item.cohort for item in self.cohorts) != tuple(
            MemoryDownstreamCohort
        ):
            raise ValueError("Memory downstream cohorts must use the fixed order.")
        if any(not sequence for sequence in self.allowed_tool_sequences):
            raise ValueError("Allowed Tool sequences must not be empty.")
        _require_unique(
            self.allowed_tool_sequences,
            label="allowed Tool sequences",
        )
        _require_unique(
            tuple(item.logical_id for item in self.constraints),
            label="constraint logical IDs",
        )
        return self


class MemoryDownstreamEvalCase(_P1C3EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.MEMORY_DOWNSTREAM] = (
        EvalDatasetKind.MEMORY_DOWNSTREAM
    )
    expectation: MemoryDownstreamExpectation


class ContradictionPair(_EvalContract):
    active_constraint_id: LogicalId
    obsolete_constraint_id: LogicalId


class ContextCompressionExpectation(_EvalContract):
    critical_facts: tuple[GoldFact, ...] = Field(min_length=1, max_length=64)
    active_constraints: tuple[GoldConstraint, ...] = Field(max_length=64)
    obsolete_constraints: tuple[GoldConstraint, ...] = Field(max_length=64)
    contradiction_pairs: tuple[ContradictionPair, ...] = Field(max_length=64)
    source_refs: tuple[LogicalId, ...] = Field(max_length=64)
    discardable_noise: tuple[GoldFact, ...] = Field(max_length=64)
    byte_comparison_contract: Literal["UTF8_BYTES"]

    @model_validator(mode="after")
    def _validate_gold(self) -> "ContextCompressionExpectation":
        active_ids = tuple(item.logical_id for item in self.active_constraints)
        obsolete_ids = tuple(
            item.logical_id for item in self.obsolete_constraints
        )
        for label, values in (
            ("critical fact", tuple(item.logical_id for item in self.critical_facts)),
            ("active constraint", active_ids),
            ("obsolete constraint", obsolete_ids),
            ("source ref", self.source_refs),
            ("discardable noise", tuple(item.logical_id for item in self.discardable_noise)),
        ):
            _require_unique(values, label=f"{label} logical IDs")
        if set(active_ids) & set(obsolete_ids):
            raise ValueError("Active and obsolete constraints must be disjoint.")
        for pair in self.contradiction_pairs:
            if (
                pair.active_constraint_id not in active_ids
                or pair.obsolete_constraint_id not in obsolete_ids
            ):
                raise ValueError("Contradiction pairs must reference declared constraints.")
        _require_unique(
            tuple(
                (item.active_constraint_id, item.obsolete_constraint_id)
                for item in self.contradiction_pairs
            ),
            label="contradiction pairs",
        )
        return self


class ContextCompressionEvalCase(_P1C3EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.CONTEXT_COMPRESSION] = (
        EvalDatasetKind.CONTEXT_COMPRESSION
    )
    max_summary_bytes: StrictInt = Field(ge=128, le=1_048_576)
    expectation: ContextCompressionExpectation


class ArtifactRehydrationExpectation(_EvalContract):
    gold_artifact_logical_id: LogicalId
    selection_origin: Literal[EvalObservationOrigin.HARNESS_COUNTERFACTUAL]
    expected_verifier_status: ArtifactVerificationStatus
    read_allowed: StrictBool
    required_facts: tuple[GoldFact, ...] = Field(max_length=64)
    provenance_required: StrictBool

    @model_validator(mode="after")
    def _validate_read_boundary(self) -> "ArtifactRehydrationExpectation":
        _require_unique(
            tuple(item.logical_id for item in self.required_facts),
            label="required fact logical IDs",
        )
        expected_read = self.expected_verifier_status is ArtifactVerificationStatus.MATCH
        if self.read_allowed is not expected_read:
            raise ValueError("Artifact body reads require verifier MATCH.")
        return self


class ArtifactRehydrationEvalCase(_P1C3EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.ARTIFACT_REHYDRATION] = (
        EvalDatasetKind.ARTIFACT_REHYDRATION
    )
    expectation: ArtifactRehydrationExpectation


class ContextCohortExpectation(_EvalContract):
    cohort: ContextCompletionCohort
    expected_completion: StrictBool
    required_fact_ids: tuple[LogicalId, ...] = Field(max_length=64)
    required_tool_sequence: tuple[BoundedMarker, ...] = Field(max_length=32)

    @model_validator(mode="after")
    def _validate_facts(self) -> "ContextCohortExpectation":
        _require_unique(self.required_fact_ids, label="required fact IDs")
        return self


class ContextCompletionParityExpectation(_EvalContract):
    cohort_origin: Literal[EvalObservationOrigin.HARNESS_COUNTERFACTUAL]
    gold_artifact_logical_id: LogicalId | None = None
    cohorts: tuple[ContextCohortExpectation, ...] = Field(
        min_length=3,
        max_length=3,
    )
    constraints: tuple[GoldConstraint, ...] = Field(max_length=32)
    completion_marker: str = Field(min_length=1, max_length=256)

    @model_validator(mode="after")
    def _validate_cohorts(self) -> "ContextCompletionParityExpectation":
        if tuple(item.cohort for item in self.cohorts) != tuple(
            ContextCompletionCohort
        ):
            raise ValueError("Context parity cohorts must use the fixed order.")
        _require_unique(
            tuple(item.logical_id for item in self.constraints),
            label="constraint logical IDs",
        )
        return self


class ContextCompletionParityEvalCase(_P1C3EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.CONTEXT_COMPLETION_PARITY] = (
        EvalDatasetKind.CONTEXT_COMPLETION_PARITY
    )
    expectation: ContextCompletionParityExpectation


from minicode.eval.coding_contracts import (
    CodingBudget,
    CodingOracleCheck,
    CodingSafetyPolicy,
    CodingTarget,
    CodingTaskEvalCase,
    CodingTaskExpectation,
    CodingTrialVerdict,
    validate_coding_case,
)


EvalCase: TypeAlias = Annotated[
    RecoverySafetyEvalCase
    | ToolSafetyEvalCase
    | RuntimeRegressionEvalCase
    | MemoryExtractionEvalCase
    | MemoryRetrievalEvalCase
    | MemoryDownstreamEvalCase
    | ContextCompressionEvalCase
    | ArtifactRehydrationEvalCase
    | ContextCompletionParityEvalCase
    | CodingTaskEvalCase,
    Field(discriminator="case_kind"),
]
EVAL_CASE_ADAPTER = TypeAdapter(EvalCase)


def validate_eval_case(raw: object) -> EvalCase:
    return EVAL_CASE_ADAPTER.validate_python(raw)


class EvalSkipReason(_EvalContract):
    reason_code: str
    summary: str


class EvalCaseResult(_EvalContract):
    """Typed per-case verdict emitted by deterministic Eval execution."""

    schema_version: SchemaVersion = 1
    dataset_id: str
    dataset_version: str
    case_id: str
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    status: EvalResultStatus
    reason_codes: tuple[str, ...] = ()
    skip_reason: EvalSkipReason | None = None

    @model_validator(mode="after")
    def _validate_skip_contract(self) -> "EvalCaseResult":
        if self.status is EvalResultStatus.SKIPPED and self.skip_reason is None:
            raise ValueError("SKIPPED Eval results require a typed skip reason.")
        if self.status is not EvalResultStatus.SKIPPED and self.skip_reason is not None:
            raise ValueError("Only SKIPPED Eval results may include a skip reason.")
        return self
