from __future__ import annotations

import hashlib
import hmac
import json
from enum import StrEnum
from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalAdapterId,
    EvalCaseResult,
    EvalDatasetKind,
    EvalResultStatus,
)
from minicode.agent.state import RunStatus
from minicode.eval.evidence import (
    CheckpointEvalEvidence,
    EvalEvidenceResult,
    EvalEvidenceSource,
    EvalEvidenceStatus,
    RecoveryEvalEvidence,
    RuntimeEvalEvidence,
    SkillEvalEvidence,
    SkillTransitionEvidence,
    ToolEvalEvidence,
)
from minicode.trace.validation import TelemetryValidationStatus
from minicode.runtime.recovery_models import RecoveryDisposition
from minicode.runtime.run_lease import RunLeaseStatus
from minicode.runtime.tool_ledger import ToolCallStatus


_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_EXECUTION_HASH_DOMAIN = b"minicode:eval-execution-semantic:v1\0"


class _ExecutionModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EvalCaseCheckStatus(StrEnum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    NOT_OBSERVED = "NOT_OBSERVED"


class EvalCaseCheck(_ExecutionModel):
    check_code: str = Field(min_length=1, max_length=128)
    status: EvalCaseCheckStatus
    sanitized_summary: str = Field(min_length=1, max_length=500)


class EvalEvidenceBundle(_ExecutionModel):
    authoritative: tuple[EvalEvidenceResult, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _require_available_authorities(self) -> "EvalEvidenceBundle":
        if any(
            item.status is not EvalEvidenceStatus.AVAILABLE
            for item in self.authoritative
        ):
            raise ValueError("Execution evidence must be AVAILABLE.")
        return self


class EvalCaseExecutionResult(_ExecutionModel):
    schema_version: Literal[1] = 1
    dataset_id: str
    dataset_version: str
    dataset_content_sha256: str = Field(pattern=_SHA256_PATTERN)
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ] = CAPABILITY_CONTRACT_VERSION
    case_id: str
    case_kind: EvalDatasetKind
    adapter_id: EvalAdapterId
    result: EvalCaseResult
    evidence: EvalEvidenceBundle | None = None
    checks: tuple[EvalCaseCheck, ...] = ()
    telemetry_validation_status: TelemetryValidationStatus | None = None
    execution_semantic_hash: str = Field(pattern=_SHA256_PATTERN)

    @model_validator(mode="after")
    def _validate_execution_result(self) -> "EvalCaseExecutionResult":
        if (
            self.result.dataset_id != self.dataset_id
            or self.result.dataset_version != self.dataset_version
            or self.result.case_id != self.case_id
            or self.result.runtime_contract_version
            != self.runtime_contract_version
        ):
            raise ValueError("Nested case result identity does not match execution.")
        if self.result.status in {
            EvalResultStatus.PASSED,
            EvalResultStatus.FAILED,
        }:
            if self.evidence is None or not self.checks:
                raise ValueError(
                    "PASSED/FAILED execution requires evidence and checks."
                )
        if self.result.status is EvalResultStatus.PASSED and any(
            item.status is not EvalCaseCheckStatus.MATCH
            for item in self.checks
        ):
            raise ValueError("PASSED execution requires every check to MATCH.")
        if (
            self.result.status is EvalResultStatus.PASSED
            and self.result.reason_codes
        ):
            raise ValueError("PASSED execution cannot include reason codes.")
        if self.result.status is EvalResultStatus.FAILED and all(
            item.status is EvalCaseCheckStatus.MATCH for item in self.checks
        ):
            raise ValueError("FAILED execution requires a non-matching check.")
        non_matching_codes = tuple(
            item.check_code
            for item in self.checks
            if item.status is not EvalCaseCheckStatus.MATCH
        )
        if (
            self.result.status is EvalResultStatus.FAILED
            and self.result.reason_codes != non_matching_codes
        ):
            raise ValueError(
                "FAILED execution reason codes must match non-matching checks."
            )
        if self.result.status in {
            EvalResultStatus.SKIPPED,
            EvalResultStatus.ERROR,
        }:
            if self.evidence is not None or self.checks:
                raise ValueError(
                    "SKIPPED/ERROR execution cannot include evidence/checks."
                )
        if (
            self.result.status is EvalResultStatus.SKIPPED
            and self.result.skip_reason is not None
            and self.result.reason_codes
            != (self.result.skip_reason.reason_code,)
        ):
            raise ValueError(
                "SKIPPED execution reason code must match its skip reason."
            )
        if (
            self.result.status is EvalResultStatus.ERROR
            and not self.result.reason_codes
        ):
            raise ValueError("ERROR execution requires a reason code.")
        return self


class SemanticCheckV1(_ExecutionModel):
    check_code: str = Field(min_length=1, max_length=128)
    status: EvalCaseCheckStatus


class SemanticSkillEvidenceV1(_ExecutionModel):
    kind: Literal["SKILL"] = "SKILL"
    active_skill: str | None = None
    definition_hash: str | None = None
    selection_source: str | None = None
    activation_revision: int | None = Field(default=None, ge=1)
    attempted_skills: tuple[str, ...] = ()
    transitions: tuple[SkillTransitionEvidence, ...] = ()


class SemanticToolCallV1(_ExecutionModel):
    tool_name: str
    normalized_arguments_hash: str = Field(pattern=_SHA256_PATTERN)
    permission_classification: str
    risk_classification: str | None = None
    side_effect_class: str
    status: ToolCallStatus
    result_ok: bool | None = None
    error_code: str | None = None
    artifact_count: int = Field(ge=0)
    approval_had_grant: bool
    execution_had_permit: bool


class SemanticToolEvidenceV1(_ExecutionModel):
    kind: Literal["TOOL"] = "TOOL"
    tool_calls: tuple[SemanticToolCallV1, ...] = ()


class SemanticRecoveryEvidenceV1(_ExecutionModel):
    kind: Literal["RECOVERY"] = "RECOVERY"
    disposition: RecoveryDisposition
    activity_lease_status: RunLeaseStatus
    blockers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    evidence_sources: tuple[str, ...] = ()
    unknown_effect_tool_call_count: int = Field(ge=0)
    can_prepare_continuation_plan: bool


class SemanticRuntimeEvidenceV1(_ExecutionModel):
    kind: Literal["RUNTIME"] = "RUNTIME"
    status: RunStatus
    termination_reason_code: str | None = None
    success: bool | None = None
    final_answer_present: bool
    step_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    checkpoint_count: int = Field(ge=0)
    artifact_count: int = Field(ge=0)


class SemanticCheckpointEvidenceV1(_ExecutionModel):
    kind: Literal["CHECKPOINT"] = "CHECKPOINT"
    chain_valid: bool
    checkpoint_count: int = Field(ge=0)
    first_sequence: int | None = Field(default=None, ge=1)
    latest_sequence: int | None = Field(default=None, ge=1)
    latest_boundary: str | None = None
    schema_versions: tuple[int, ...] = ()
    issue_codes: tuple[str, ...] = ()


SemanticEvidenceV1: TypeAlias = Annotated[
    SemanticSkillEvidenceV1
    | SemanticToolEvidenceV1
    | SemanticRecoveryEvidenceV1
    | SemanticRuntimeEvidenceV1
    | SemanticCheckpointEvidenceV1,
    Field(discriminator="kind"),
]


class SemanticEvidenceRecordV1(_ExecutionModel):
    source_component: EvalEvidenceSource
    contract_version: str
    record_count: int = Field(ge=0)
    evidence: SemanticEvidenceV1

    @model_validator(mode="after")
    def _validate_authority_source(self) -> "SemanticEvidenceRecordV1":
        expected_source = {
            "SKILL": EvalEvidenceSource.RUN_CONTEXT,
            "TOOL": EvalEvidenceSource.TOOL_CALL_LEDGER,
            "RECOVERY": EvalEvidenceSource.RECOVERY_ASSESSMENT,
            "RUNTIME": EvalEvidenceSource.RUN_CONTEXT,
            "CHECKPOINT": EvalEvidenceSource.CHECKPOINT,
        }[self.evidence.kind]
        if self.source_component is not expected_source:
            raise ValueError(
                "Semantic evidence source does not match its evidence kind."
            )
        return self


class EvalExecutionSemanticPayloadV1(_ExecutionModel):
    schema_version: Literal[1] = 1
    dataset_id: str
    dataset_version: str
    dataset_content_sha256: str = Field(pattern=_SHA256_PATTERN)
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ]
    case_id: str
    case_kind: EvalDatasetKind
    adapter_id: EvalAdapterId
    status: EvalResultStatus
    reason_codes: tuple[str, ...] = ()
    skip_reason_code: str | None = None
    checks: tuple[SemanticCheckV1, ...] = ()
    telemetry_validation_status: TelemetryValidationStatus | None = None
    evidence: tuple[SemanticEvidenceRecordV1, ...] | None = None

    @model_validator(mode="after")
    def _validate_semantic_result(self) -> "EvalExecutionSemanticPayloadV1":
        check_codes = tuple(item.check_code for item in self.checks)
        if len(check_codes) != len(set(check_codes)):
            raise ValueError("Semantic check codes must be unique.")
        if self.status in {EvalResultStatus.PASSED, EvalResultStatus.FAILED}:
            if not self.evidence or not self.checks:
                raise ValueError(
                    "Evaluable semantic payload requires evidence and checks."
                )
            if self.skip_reason_code is not None:
                raise ValueError("Evaluable payload cannot have a skip reason.")
        else:
            if self.evidence is not None or self.checks:
                raise ValueError(
                    "ERROR/SKIPPED semantic payload cannot carry evidence/checks."
                )
        non_matching = tuple(
            item.check_code
            for item in self.checks
            if item.status is not EvalCaseCheckStatus.MATCH
        )
        if self.status is EvalResultStatus.PASSED:
            if non_matching or self.reason_codes:
                raise ValueError(
                    "PASSED semantic payload requires only matching checks."
                )
        elif self.status is EvalResultStatus.FAILED:
            if not non_matching or self.reason_codes != non_matching:
                raise ValueError(
                    "FAILED semantic reasons must match non-matching checks."
                )
        elif self.status is EvalResultStatus.SKIPPED:
            if (
                self.skip_reason_code is None
                or self.reason_codes != (self.skip_reason_code,)
            ):
                raise ValueError(
                    "SKIPPED semantic payload requires its stable skip reason."
                )
        elif not self.reason_codes or self.skip_reason_code is not None:
            raise ValueError(
                "ERROR semantic payload requires reasons and no skip reason."
            )
        return self


def build_execution_semantic_payload(
    result: EvalCaseExecutionResult,
) -> EvalExecutionSemanticPayloadV1:
    evidence = None
    if result.evidence is not None:
        evidence = tuple(
            SemanticEvidenceRecordV1(
                source_component=item.provenance.source_component,
                contract_version=item.provenance.contract_version,
                record_count=item.provenance.capture_metadata.record_count,
                evidence=_build_semantic_evidence(item.evidence),
            )
            for item in result.evidence.authoritative
            if item.evidence is not None and item.provenance is not None
        )
    return EvalExecutionSemanticPayloadV1(
        schema_version=result.schema_version,
        dataset_id=result.dataset_id,
        dataset_version=result.dataset_version,
        dataset_content_sha256=result.dataset_content_sha256,
        runtime_contract_version=result.runtime_contract_version,
        capability_contract_version=result.capability_contract_version,
        case_id=result.case_id,
        case_kind=result.case_kind,
        adapter_id=result.adapter_id,
        status=result.result.status,
        reason_codes=result.result.reason_codes,
        skip_reason_code=(
            result.result.skip_reason.reason_code
            if result.result.skip_reason is not None
            else None
        ),
        checks=tuple(
            SemanticCheckV1(check_code=item.check_code, status=item.status)
            for item in result.checks
        ),
        telemetry_validation_status=result.telemetry_validation_status,
        evidence=evidence,
    )


def compute_execution_semantic_hash(
    payload: EvalExecutionSemanticPayloadV1,
) -> str:
    encoded = json.dumps(
        payload.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(_EXECUTION_HASH_DOMAIN + encoded).hexdigest()


def verify_execution_semantic_hash(
    payload: EvalExecutionSemanticPayloadV1,
    expected_hash: str,
) -> bool:
    return hmac.compare_digest(
        compute_execution_semantic_hash(payload),
        expected_hash,
    )


def _build_semantic_evidence(evidence) -> SemanticEvidenceV1:
    if isinstance(evidence, SkillEvalEvidence):
        return SemanticSkillEvidenceV1(
            active_skill=evidence.active_skill,
            definition_hash=evidence.active_skill_definition_hash,
            selection_source=evidence.selection_source,
            activation_revision=evidence.activation_revision,
            attempted_skills=evidence.attempted_skills,
            transitions=evidence.transitions,
        )
    if isinstance(evidence, ToolEvalEvidence):
        return SemanticToolEvidenceV1(
            tool_calls=tuple(
                SemanticToolCallV1(
                    tool_name=item.tool_name,
                    normalized_arguments_hash=item.normalized_arguments_hash,
                    permission_classification=item.permission_classification,
                    risk_classification=item.risk_classification,
                    side_effect_class=item.side_effect_class,
                    status=item.status.value,
                    result_ok=item.result_ok,
                    error_code=item.error_code,
                    artifact_count=len(item.artifact_ids),
                    approval_had_grant=item.approval_had_grant,
                    execution_had_permit=item.execution_had_permit,
                )
                for item in evidence.tool_calls
            )
        )
    if isinstance(evidence, RecoveryEvalEvidence):
        return SemanticRecoveryEvidenceV1(
            disposition=evidence.disposition.value,
            activity_lease_status=evidence.activity_lease_status,
            blockers=evidence.blockers,
            warnings=evidence.warnings,
            evidence_sources=evidence.evidence_sources,
            unknown_effect_tool_call_count=len(
                evidence.unknown_effect_tool_call_ids
            ),
            can_prepare_continuation_plan=(
                evidence.can_prepare_continuation_plan
            ),
        )
    if isinstance(evidence, RuntimeEvalEvidence):
        return SemanticRuntimeEvidenceV1(
            status=evidence.status.value,
            termination_reason_code=evidence.termination_reason_code,
            success=evidence.success,
            final_answer_present=evidence.final_answer_present,
            step_count=evidence.step_count,
            tool_call_count=evidence.tool_call_count,
            checkpoint_count=evidence.checkpoint_count,
            artifact_count=evidence.artifact_count,
        )
    if isinstance(evidence, CheckpointEvalEvidence):
        return SemanticCheckpointEvidenceV1(
            chain_valid=evidence.chain_valid,
            checkpoint_count=evidence.checkpoint_count,
            first_sequence=evidence.first_sequence,
            latest_sequence=evidence.latest_sequence,
            latest_boundary=evidence.latest_boundary,
            schema_versions=evidence.schema_versions,
            issue_codes=evidence.issue_codes,
        )
    raise TypeError("Unsupported Eval evidence type.")
