from __future__ import annotations

import json
from enum import StrEnum
from typing import Annotated, Any, Literal, TypeAlias

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
)

from minicode.runtime.tool_ledger import ToolCallStatus


TRACE_SCHEMA_VERSION = 2


class TraceSchemaError(ValueError):
    pass


class TraceEventType(StrEnum):
    RUN_STARTED = "run.started"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"
    MODEL_STARTED = "model.started"
    MODEL_COMPLETED = "model.completed"
    SKILL_DISCOVERED = "skill.discovered"
    SKILL_SELECTED = "skill.selected"
    SKILL_LOADED = "skill.loaded"
    SKILL_REROUTED = "skill.rerouted"
    TOOL_PROPOSED = "tool.proposed"
    TOOL_STARTED = "tool.started"
    TOOL_COMPLETED = "tool.completed"
    TOOL_FAILED = "tool.failed"
    TOOL_REJECTED = "tool.rejected"
    TOOL_CANCELLED = "tool.cancelled"
    PERMISSION_REQUESTED = "permission.requested"
    PERMISSION_GRANTED = "permission.granted"
    PERMISSION_DENIED = "permission.denied"
    CONTEXT_BUILT = "context.built"
    CONTEXT_COMPACTED = "context.compacted"
    CHECKPOINT_CREATED = "checkpoint.created"
    CHECKPOINT_FAILED = "checkpoint.failed"
    RECOVERY_ASSESSED = "recovery.assessed"
    CONTINUATION_PLAN_CREATED = "continuation.plan_created"
    RUNTIME_NOTICE = "runtime.notice"


class _TracePayload(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RunStartedPayload(_TracePayload):
    max_steps: int = Field(ge=1)
    provider: str
    model: str | None = None
    effective_isolation: str
    recovery_capable: bool


class RunFailedPayload(_TracePayload):
    status: Literal["FAILED"]
    termination_code: str
    stable_error_code: str
    sanitized_error_summary: str
    step_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    checkpoint_count: int = Field(ge=0)


class RunCompletedPayload(_TracePayload):
    status: Literal["SUCCEEDED"]
    termination_code: str
    step_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    checkpoint_count: int = Field(ge=0)
    artifact_count: int = Field(ge=0)
    final_answer_present: bool


class RunCancelledPayload(_TracePayload):
    status: Literal["CANCELLED"]
    termination_code: str
    step_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    checkpoint_count: int = Field(ge=0)


class ModelStartedPayload(_TracePayload):
    provider: str
    model: str | None = None
    role: str
    context_revision: int = Field(ge=0)
    input_tokens_estimated: int = Field(ge=0)


class ModelCompletedPayload(_TracePayload):
    provider: str
    model: str | None = None
    role: str
    response_kind: Literal["TOOL_CALL", "FINAL_ANSWER", "NO_OUTPUT"]
    finish_reason: str | None = None
    usage_source: Literal["ESTIMATED", "PROVIDER", "MIXED", "UNAVAILABLE"]
    input_tokens_estimated: int | None = Field(default=None, ge=0)
    output_tokens_estimated: int | None = Field(default=None, ge=0)
    input_tokens_actual: int | None = Field(default=None, ge=0)
    output_tokens_actual: int | None = Field(default=None, ge=0)
    ignored_tool_call_count: int = Field(default=0, ge=0)


class SkillCandidatePayload(_TracePayload):
    name: str
    score: float
    recall_score: float
    reason_codes: tuple[str, ...] = ()


class SkillDiscoveredPayload(_TracePayload):
    route_source: str
    candidates: tuple[SkillCandidatePayload, ...] = ()
    fallback_reason: str | None = None
    router_model_call_id: str | None = None


class SkillSelectedPayload(_TracePayload):
    name: str | None = None
    score: float = 0.0
    selection_source: str
    activation_revision: int | None = Field(default=None, ge=1)
    selected_at_step: int | None = Field(default=None, ge=0)


class SkillLoadedPayload(_TracePayload):
    name: str
    stable_source: str
    definition_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    activation_revision: int = Field(ge=1)
    resource_count: int = Field(ge=0)
    authorized_tool_names: tuple[str, ...] = ()


class SkillReroutedPayload(_TracePayload):
    previous_skill: str | None = None
    active_skill: str
    trigger_code: str
    reroute_attempt: int = Field(ge=1)
    activation_revision: int = Field(ge=1)


class ToolProposedPayload(_TracePayload):
    tool_name: str
    ledger_status: Literal[ToolCallStatus.PROPOSED]
    normalized_arguments_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    sanitized_arguments_summary: str
    permission_classification: str
    risk_classification: str | None = None
    side_effect_class: str


class ToolStartedPayload(_TracePayload):
    tool_name: str
    ledger_status: Literal[ToolCallStatus.STARTED]
    side_effect_class: str


class ToolCompletedPayload(_TracePayload):
    tool_name: str
    ledger_status: Literal[ToolCallStatus.SUCCEEDED]
    result_ok: Literal[True]
    artifact_ids: tuple[str, ...] = ()


class ToolFailedPayload(_TracePayload):
    tool_name: str
    ledger_status: Literal[ToolCallStatus.FAILED]
    result_ok: Literal[False]
    error_code: str
    sanitized_error_summary: str
    artifact_ids: tuple[str, ...] = ()


class ToolRejectedPayload(_TracePayload):
    tool_name: str
    ledger_status: Literal[ToolCallStatus.REJECTED]
    result_ok: Literal[False]
    error_code: str
    sanitized_error_summary: str


class ToolCancelledPayload(_TracePayload):
    tool_name: str
    ledger_status: Literal[ToolCallStatus.CANCELLED]
    result_ok: Literal[False]
    error_code: str
    sanitized_error_summary: str


class ContextSectionCount(_TracePayload):
    section_type: str
    count: int = Field(ge=0)


class ContextBuiltPayload(_TracePayload):
    revision: int = Field(ge=0)
    estimated_tokens: int = Field(ge=0)
    usage_source: Literal["ESTIMATED"] = "ESTIMATED"
    section_count: int = Field(ge=0)
    sections_by_type: tuple[ContextSectionCount, ...] = ()
    dropped_sections: int = Field(ge=0)
    truncated: bool


class ContextCompactedPayload(_TracePayload):
    revision: int = Field(ge=0)
    tool_name: str
    artifact_id: str
    original_chars: int = Field(ge=0)
    stored_size_bytes: int = Field(ge=0)
    observation_chars: int = Field(ge=0)


class CheckpointCreatedPayload(_TracePayload):
    checkpoint_id: str
    schema_version: int = Field(ge=1)
    sequence: int = Field(ge=1)
    boundary: str
    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    run_status: str


class CheckpointFailedPayload(_TracePayload):
    sequence: int = Field(ge=1)
    boundary: str
    stable_error_code: str
    sanitized_error_summary: str


class PermissionRequestedPayload(_TracePayload):
    tool_name: str
    risk_level: str
    approval_required: bool
    requested_isolation: str
    effective_isolation: str
    degraded: bool


class PermissionGrantedPayload(_TracePayload):
    tool_name: str
    decision_code: str
    risk_level: str
    approved: bool


class PermissionDeniedPayload(_TracePayload):
    tool_name: str
    decision_code: str
    risk_level: str
    approved: bool


class RuntimeNoticePayload(_TracePayload):
    code: str
    count: int | None = Field(default=None, ge=0)
    outcome: str | None = None
    sanitized_summary: str | None = None


class RecoveryAssessedPayload(_TracePayload):
    assessment_id: str
    source_run_id: str
    disposition: str
    activity: str
    blockers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    evidence_sources: tuple[str, ...] = ()
    can_prepare_plan: bool


class ContinuationPlanCreatedPayload(_TracePayload):
    plan_id: str
    source_run_id: str
    source_checkpoint_id: str
    semantic_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    executable: Literal[False] = False


TracePayload: TypeAlias = (
    RunStartedPayload
    | RunCompletedPayload
    | RunFailedPayload
    | RunCancelledPayload
    | ModelStartedPayload
    | ModelCompletedPayload
    | SkillDiscoveredPayload
    | SkillSelectedPayload
    | SkillLoadedPayload
    | SkillReroutedPayload
    | ToolProposedPayload
    | ToolStartedPayload
    | ToolCompletedPayload
    | ToolFailedPayload
    | ToolRejectedPayload
    | ToolCancelledPayload
    | ContextBuiltPayload
    | ContextCompactedPayload
    | CheckpointCreatedPayload
    | CheckpointFailedPayload
    | PermissionRequestedPayload
    | PermissionGrantedPayload
    | PermissionDeniedPayload
    | RecoveryAssessedPayload
    | ContinuationPlanCreatedPayload
    | RuntimeNoticePayload
)


class _TraceEventEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[2] = TRACE_SCHEMA_VERSION
    event_id: str = Field(min_length=1)
    event_sequence: int = Field(ge=1)
    session_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    timestamp: AwareDatetime
    step_id: str | None = None
    model_call_id: str | None = None
    tool_call_id: str | None = None
    duration_ms: int | None = Field(default=None, ge=0)


class RunStartedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.RUN_STARTED]
    payload: RunStartedPayload


class RunFailedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.RUN_FAILED]
    payload: RunFailedPayload


class RunCompletedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.RUN_COMPLETED]
    payload: RunCompletedPayload


class RunCancelledEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.RUN_CANCELLED]
    payload: RunCancelledPayload


class ModelStartedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.MODEL_STARTED]
    payload: ModelStartedPayload


class ModelCompletedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.MODEL_COMPLETED]
    payload: ModelCompletedPayload


class SkillDiscoveredEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.SKILL_DISCOVERED]
    payload: SkillDiscoveredPayload


class SkillSelectedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.SKILL_SELECTED]
    payload: SkillSelectedPayload


class SkillLoadedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.SKILL_LOADED]
    payload: SkillLoadedPayload


class SkillReroutedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.SKILL_REROUTED]
    payload: SkillReroutedPayload


class ToolProposedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.TOOL_PROPOSED]
    payload: ToolProposedPayload


class ToolStartedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.TOOL_STARTED]
    payload: ToolStartedPayload


class ToolCompletedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.TOOL_COMPLETED]
    payload: ToolCompletedPayload


class ToolFailedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.TOOL_FAILED]
    payload: ToolFailedPayload


class ToolRejectedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.TOOL_REJECTED]
    payload: ToolRejectedPayload


class ToolCancelledEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.TOOL_CANCELLED]
    payload: ToolCancelledPayload


class ContextBuiltEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.CONTEXT_BUILT]
    payload: ContextBuiltPayload


class ContextCompactedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.CONTEXT_COMPACTED]
    payload: ContextCompactedPayload


class CheckpointCreatedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.CHECKPOINT_CREATED]
    payload: CheckpointCreatedPayload


class CheckpointFailedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.CHECKPOINT_FAILED]
    payload: CheckpointFailedPayload


class PermissionRequestedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.PERMISSION_REQUESTED]
    payload: PermissionRequestedPayload


class PermissionGrantedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.PERMISSION_GRANTED]
    payload: PermissionGrantedPayload


class PermissionDeniedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.PERMISSION_DENIED]
    payload: PermissionDeniedPayload


class RecoveryAssessedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.RECOVERY_ASSESSED]
    payload: RecoveryAssessedPayload


class ContinuationPlanCreatedEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.CONTINUATION_PLAN_CREATED]
    payload: ContinuationPlanCreatedPayload


class RuntimeNoticeEvent(_TraceEventEnvelope):
    event_type: Literal[TraceEventType.RUNTIME_NOTICE]
    payload: RuntimeNoticePayload


TraceEventV2: TypeAlias = Annotated[
    RunStartedEvent
    | RunCompletedEvent
    | RunFailedEvent
    | RunCancelledEvent
    | ModelStartedEvent
    | ModelCompletedEvent
    | SkillDiscoveredEvent
    | SkillSelectedEvent
    | SkillLoadedEvent
    | SkillReroutedEvent
    | ToolProposedEvent
    | ToolStartedEvent
    | ToolCompletedEvent
    | ToolFailedEvent
    | ToolRejectedEvent
    | ToolCancelledEvent
    | ContextBuiltEvent
    | ContextCompactedEvent
    | CheckpointCreatedEvent
    | CheckpointFailedEvent
    | PermissionRequestedEvent
    | PermissionGrantedEvent
    | PermissionDeniedEvent
    | RecoveryAssessedEvent
    | ContinuationPlanCreatedEvent
    | RuntimeNoticeEvent,
    Field(discriminator="event_type"),
]
TRACE_EVENT_V2_ADAPTER = TypeAdapter(TraceEventV2)


class TraceEventV1(BaseModel):
    """Read-only representation of the historical unversioned Trace envelope."""

    model_config = ConfigDict(frozen=True, extra="allow")

    ts: str
    session_id: str
    run_id: str
    event: str
    payload: dict[str, Any]


DecodedTraceEvent: TypeAlias = TraceEventV1 | TraceEventV2


_PAYLOAD_EVENT_TYPES: tuple[tuple[type[_TracePayload], TraceEventType], ...] = (
    (RunStartedPayload, TraceEventType.RUN_STARTED),
    (RunCompletedPayload, TraceEventType.RUN_COMPLETED),
    (RunFailedPayload, TraceEventType.RUN_FAILED),
    (RunCancelledPayload, TraceEventType.RUN_CANCELLED),
    (ModelStartedPayload, TraceEventType.MODEL_STARTED),
    (ModelCompletedPayload, TraceEventType.MODEL_COMPLETED),
    (SkillDiscoveredPayload, TraceEventType.SKILL_DISCOVERED),
    (SkillSelectedPayload, TraceEventType.SKILL_SELECTED),
    (SkillLoadedPayload, TraceEventType.SKILL_LOADED),
    (SkillReroutedPayload, TraceEventType.SKILL_REROUTED),
    (ToolProposedPayload, TraceEventType.TOOL_PROPOSED),
    (ToolStartedPayload, TraceEventType.TOOL_STARTED),
    (ToolCompletedPayload, TraceEventType.TOOL_COMPLETED),
    (ToolFailedPayload, TraceEventType.TOOL_FAILED),
    (ToolRejectedPayload, TraceEventType.TOOL_REJECTED),
    (ToolCancelledPayload, TraceEventType.TOOL_CANCELLED),
    (ContextBuiltPayload, TraceEventType.CONTEXT_BUILT),
    (ContextCompactedPayload, TraceEventType.CONTEXT_COMPACTED),
    (CheckpointCreatedPayload, TraceEventType.CHECKPOINT_CREATED),
    (CheckpointFailedPayload, TraceEventType.CHECKPOINT_FAILED),
    (PermissionRequestedPayload, TraceEventType.PERMISSION_REQUESTED),
    (PermissionGrantedPayload, TraceEventType.PERMISSION_GRANTED),
    (PermissionDeniedPayload, TraceEventType.PERMISSION_DENIED),
    (RecoveryAssessedPayload, TraceEventType.RECOVERY_ASSESSED),
    (
        ContinuationPlanCreatedPayload,
        TraceEventType.CONTINUATION_PLAN_CREATED,
    ),
    (RuntimeNoticePayload, TraceEventType.RUNTIME_NOTICE),
)


def event_type_for_payload(payload: TracePayload) -> TraceEventType:
    for payload_type, event_type in _PAYLOAD_EVENT_TYPES:
        if isinstance(payload, payload_type):
            return event_type
    raise TraceSchemaError(f"Unsupported typed Trace payload: {type(payload).__name__}.")


class TraceCodec:
    def decode_line(self, line: str) -> DecodedTraceEvent:
        try:
            raw = json.loads(line)
        except (json.JSONDecodeError, TypeError) as exc:
            raise TraceSchemaError("Trace line is not valid JSON.") from exc
        if not isinstance(raw, dict):
            raise TraceSchemaError("Trace line must contain a JSON object.")
        try:
            if "schema_version" not in raw:
                return TraceEventV1.model_validate(raw)
            if raw.get("schema_version") != TRACE_SCHEMA_VERSION:
                raise TraceSchemaError(
                    f"Unsupported Trace schema version: {raw.get('schema_version')!r}."
                )
            return TRACE_EVENT_V2_ADAPTER.validate_python(raw)
        except ValidationError as exc:
            raise TraceSchemaError("Trace event does not satisfy its schema.") from exc

    def encode(self, event: TraceEventV2) -> str:
        validated = TRACE_EVENT_V2_ADAPTER.validate_python(
            event.model_dump(mode="python")
        )
        return json.dumps(
            validated.model_dump(mode="json"),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
