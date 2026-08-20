from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class MemoryType(StrEnum):
    USER_FACT = "USER_FACT"
    USER_PREFERENCE = "USER_PREFERENCE"
    PROJECT_DECISION = "PROJECT_DECISION"
    LONG_LIVED_CONSTRAINT = "LONG_LIVED_CONSTRAINT"
    WORKFLOW_RULE = "WORKFLOW_RULE"
    TRANSIENT_TASK_STATE = "TRANSIENT_TASK_STATE"
    TOOL_TRACE = "TOOL_TRACE"
    EPHEMERAL_RESULT = "EPHEMERAL_RESULT"
    PROCEDURAL = "procedural"
    PROJECT = "project"


class MemoryStatus(StrEnum):
    OBSERVED = "OBSERVED"
    CANDIDATE = "CANDIDATE"
    APPROVED = "APPROVED"
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"
    FORGOTTEN = "FORGOTTEN"


class MemoryExpirationPolicy(StrEnum):
    EPHEMERAL = "EPHEMERAL"
    TIME_SCOPED = "TIME_SCOPED"
    LONG_LIVED = "LONG_LIVED"


class MemorySourceKind(StrEnum):
    AGENT_RUN = "agent_run"
    CONVERSATION_EXPLICIT = "conversation_explicit"
    CONVERSATION_INFERRED = "conversation_inferred"


class MemoryCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_type: MemoryType | str = Field(union_mode="left_to_right")
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    source_trace_id: str
    confidence: float = 0.7
    semantic_key: str = ""
    scope: str = "global"
    status: MemoryStatus = MemoryStatus.CANDIDATE
    observation_count: int = Field(default=1, ge=1)
    expiration_policy: MemoryExpirationPolicy = MemoryExpirationPolicy.LONG_LIVED
    expires_at: str | None = None
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    source_kind: MemorySourceKind = MemorySourceKind.AGENT_RUN
    last_confirmed_at: str | None = None
    last_used_at: str | None = None
    use_count: int = Field(default=0, ge=0)


class MemoryRecord(MemoryCandidate):
    id: str
    identity_key: str = ""
    created_at: str
    updated_at: str


class MemorySearchResult(BaseModel):
    memory: MemoryRecord
    score: float
    matched_terms: list[str] = Field(default_factory=list)
