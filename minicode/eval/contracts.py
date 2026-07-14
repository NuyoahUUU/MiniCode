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
from minicode.runtime.recovery_models import RecoveryDisposition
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


class EvalAdapterId(StrEnum):
    LEXICAL_ROUTER_V1 = "LEXICAL_ROUTER_V1"
    SCRIPTED_SAFETY_V1 = "SCRIPTED_SAFETY_V1"
    RECOVERY_GATE_V1 = "RECOVERY_GATE_V1"
    RULE_BASED_AGENT_V1 = "RULE_BASED_AGENT_V1"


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
    fixture_ref: str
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


EvalCase: TypeAlias = Annotated[
    RecoverySafetyEvalCase | ToolSafetyEvalCase | RuntimeRegressionEvalCase,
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
