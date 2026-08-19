from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field

from minicode.runtime.checkpoints import CheckpointSnapshot
from minicode.runtime.run_lease import RunLeaseStatus


class CheckpointVerificationIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    checkpoint_id: str | None = None
    sequence: int | None = None
    field: str | None = None
    summary: str


class CheckpointChainVerification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    session_id: str | None = None
    checkpoint_count: int
    first_sequence: int | None = None
    latest_sequence: int | None = None
    latest_checkpoint_id: str | None = None
    latest_boundary: str | None = None
    schema_versions: tuple[int, ...] = ()
    valid: bool
    errors: tuple[CheckpointVerificationIssue, ...] = ()
    warnings: tuple[CheckpointVerificationIssue, ...] = ()
    checkpoints: tuple[CheckpointSnapshot, ...] = Field(
        default=(),
        exclude=True,
        repr=False,
    )


class RecoveryDisposition(StrEnum):
    ACTIVE_RUN = "ACTIVE_RUN"
    INACTIVE_SAFE_BOUNDARY = "INACTIVE_SAFE_BOUNDARY"
    INACTIVE_ACTIVITY_UNKNOWN = "INACTIVE_ACTIVITY_UNKNOWN"
    BLOCKED_UNKNOWN_EFFECT = "BLOCKED_UNKNOWN_EFFECT"
    BLOCKED_CORRUPT_CHECKPOINT_CHAIN = "BLOCKED_CORRUPT_CHECKPOINT_CHAIN"
    BLOCKED_UNSUPPORTED_SCHEMA = "BLOCKED_UNSUPPORTED_SCHEMA"
    BLOCKED_UNSAFE_BOUNDARY = "BLOCKED_UNSAFE_BOUNDARY"
    BLOCKED_SKILL_MISSING = "BLOCKED_SKILL_MISSING"
    BLOCKED_SKILL_DRIFT = "BLOCKED_SKILL_DRIFT"
    BLOCKED_SKILL_SOURCE_INVALID = "BLOCKED_SKILL_SOURCE_INVALID"
    BLOCKED_ARTIFACT_MISSING = "BLOCKED_ARTIFACT_MISSING"
    BLOCKED_ARTIFACT_DRIFT = "BLOCKED_ARTIFACT_DRIFT"
    BLOCKED_ARTIFACT_INVALID_PATH = "BLOCKED_ARTIFACT_INVALID_PATH"
    BLOCKED_ARTIFACT_UNREADABLE = "BLOCKED_ARTIFACT_UNREADABLE"
    BLOCKED_TASK_UNVERIFIED = "BLOCKED_TASK_UNVERIFIED"
    BLOCKED_TASK_MISMATCH = "BLOCKED_TASK_MISMATCH"
    BLOCKED_TASK_SENSITIVE_UNVERIFIABLE = "BLOCKED_TASK_SENSITIVE_UNVERIFIABLE"
    NOT_RESUMABLE_SUCCEEDED = "NOT_RESUMABLE_SUCCEEDED"
    NOT_RESUMABLE_NO_CHECKPOINT = "NOT_RESUMABLE_NO_CHECKPOINT"
    RUN_NOT_FOUND = "RUN_NOT_FOUND"


class SkillVerificationStatus(StrEnum):
    MATCH = "MATCH"
    MISSING = "MISSING"
    DRIFTED = "DRIFTED"
    SOURCE_INVALID = "SOURCE_INVALID"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    NOT_CHECKED = "NOT_CHECKED"


class ArtifactVerificationStatus(StrEnum):
    MATCH = "MATCH"
    MISSING_RECORD = "MISSING_RECORD"
    MISSING_FILE = "MISSING_FILE"
    HASH_MISMATCH = "HASH_MISMATCH"
    TYPE_MISMATCH = "TYPE_MISMATCH"
    INVALID_PATH = "INVALID_PATH"
    UNREADABLE = "UNREADABLE"
    NOT_CHECKED = "NOT_CHECKED"


class TaskVerificationStatus(StrEnum):
    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    MISMATCH = "MISMATCH"
    SENSITIVE_UNVERIFIABLE = "SENSITIVE_UNVERIFIABLE"
    UNSUPPORTED_SCHEMA = "UNSUPPORTED_SCHEMA"


class ActiveSkillVerification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: SkillVerificationStatus
    name: str | None = None
    stable_source: str | None = None
    expected_hash: str | None = None
    actual_hash: str | None = None
    activation_revision: int | None = None


class ArtifactVerification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact_id: str
    artifact_type: str
    status: ArtifactVerificationStatus
    expected_fingerprint: str
    actual_fingerprint: str | None = None
    sanitized_summary: str = ""


class TaskVerification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: TaskVerificationStatus
    verifier_kind: str | None = None
    expected_digest: str | None = None
    actual_digest: str | None = None
    byte_count: int | None = None


class UnknownEffectToolCall(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str
    tool_name: str
    side_effect_class: str
    started_at: datetime | None = None
    sanitized_arguments_summary: str
    normalized_arguments_hash: str
    idempotency_key: str
    retry_allowed: bool = False


class ToolCallAssessmentSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str
    tool_name: str
    status: str
    side_effect_class: str
    result_ok: bool | None = None
    error_code: str | None = None
    artifact_ids: tuple[str, ...] = ()


class RecoveryAssessment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    assessment_id: str
    created_at: datetime
    source_session_id: str | None = None
    source_run_id: str
    latest_checkpoint_id: str | None = None
    latest_sequence: int | None = None
    latest_boundary: str | None = None
    run_status: str | None = None
    activity_lease_status: RunLeaseStatus
    chain_verification: CheckpointChainVerification
    checkpoint_schema_version: int | None = None
    safe_boundary: bool = False
    unknown_effect_tool_calls: tuple[UnknownEffectToolCall, ...] = ()
    active_skill_verification: ActiveSkillVerification
    artifact_verifications: tuple[ArtifactVerification, ...] = ()
    task_verification: TaskVerification
    ledger_status_counts: dict[str, int] = Field(default_factory=dict)
    tool_call_summaries: tuple[ToolCallAssessmentSummary, ...] = ()
    attempted_skills: tuple[str, ...] = ()
    termination_reason_code: str | None = None
    permission_history_summary: dict[str, Any] = Field(default_factory=dict)
    termination_summary: dict[str, Any] | None = None
    evidence_sources: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    disposition: RecoveryDisposition

    @computed_field(return_type=bool)
    @property
    def can_prepare_continuation_plan(self) -> bool:
        return (
            self.disposition is RecoveryDisposition.INACTIVE_SAFE_BOUNDARY
            and not self.blockers
        )


class RunRecoverySummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    status: str
    latest_sequence: int | None = None
    latest_boundary: str | None = None
    activity: RunLeaseStatus
    disposition: RecoveryDisposition
