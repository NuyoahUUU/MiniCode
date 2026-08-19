from __future__ import annotations

import hashlib
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ContextSectionType(StrEnum):
    BASE_SYSTEM = "base_system"
    RUNTIME_SECURITY = "runtime_security"
    PROJECT_RULE = "project_rule"
    PROJECT_CONTEXT = "project_context"
    TASK = "task"
    ACTIVE_SKILL = "active_skill"
    MEMORY = "memory"
    COLLABORATION = "collaboration"
    SKILL_CATALOG = "skill_catalog"
    CONVERSATION = "conversation"
    OBSERVATION = "observation"
    TOOL_SCHEMAS = "tool_schemas"
    RUNTIME_CONTEXT = "runtime_context"


class ContextAuthority(StrEnum):
    BASE_SYSTEM = "base_system"
    RUNTIME_SECURITY = "runtime_security"
    SKILL_POLICY = "skill_policy"
    PROJECT_RULE = "project_rule"
    PROJECT_CONTEXT = "project_context"
    USER_CONTEXT = "user_context"
    RUNTIME_OBSERVATION = "runtime_observation"


class ModelRole(StrEnum):
    ROUTER = "router"
    EXECUTOR = "executor"
    PLANNER = "planner"
    REVIEWER = "reviewer"


class ContextSection(BaseModel):
    type: ContextSectionType
    source: str
    content: str
    priority: int
    pinned: bool
    authority: ContextAuthority
    provenance: dict[str, Any] = Field(default_factory=dict)
    estimated_tokens: int
    content_hash: str
    minimum_reserve_tokens: int = 0

    @classmethod
    def create(
        cls,
        *,
        type: ContextSectionType,
        source: str,
        content: str,
        priority: int,
        pinned: bool,
        authority: ContextAuthority,
        provenance: dict[str, Any] | None = None,
        minimum_reserve_tokens: int = 0,
    ) -> "ContextSection":
        return cls(
            type=type,
            source=source,
            content=content,
            priority=priority,
            pinned=pinned,
            authority=authority,
            provenance=provenance or {},
            estimated_tokens=estimate_tokens(content),
            content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
            minimum_reserve_tokens=minimum_reserve_tokens,
        )


class ContextUsage(BaseModel):
    system_tokens: int = 0
    project_rule_tokens: int = 0
    message_tokens: int = 0
    memory_tokens: int = 0
    observation_tokens: int = 0
    tool_schema_tokens: int = 0
    output_reserve_tokens: int = 0
    total_tokens: int = 0


class ContextCandidates(BaseModel):
    sections: list[ContextSection]
    tools: list[dict[str, Any]] = Field(default_factory=list)
    output_reserve_tokens: int = 0


class ResolvedContext(BaseModel):
    sections: list[ContextSection]
    tools: list[dict[str, Any]] = Field(default_factory=list)
    usage: ContextUsage
    dropped_content_hashes: list[str] = Field(default_factory=list)


class ModelRequest(BaseModel):
    role: ModelRole
    task: str
    system_prompt: str
    user_prompt: str
    runtime_context: str
    tools: list[dict[str, Any]] = Field(default_factory=list)


def estimate_tokens(content: str) -> int:
    return max((len(content) + 3) // 4, 1) if content else 0
