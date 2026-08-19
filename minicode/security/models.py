from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PermissionLevel(StrEnum):
    READ_ONLY = "READ_ONLY"
    WORKSPACE_WRITE = "WORKSPACE_WRITE"
    COMMAND_SAFE = "COMMAND_SAFE"
    CODE_EXECUTION = "CODE_EXECUTION"
    DANGEROUS = "DANGEROUS"


class ToolRiskProfile(StrEnum):
    BLOCKED = "BLOCKED"
    WORKSPACE_READ = "WORKSPACE_READ"
    TEST_COMMAND = "TEST_COMMAND"
    SHELL_COMMAND = "SHELL_COMMAND"
    PATCH = "PATCH"


class ToolMetadata(BaseModel):
    model_config = ConfigDict(frozen=True)

    permission_level: PermissionLevel = PermissionLevel.DANGEROUS
    is_read_only: bool = False
    is_concurrency_safe: bool = False
    is_destructive: bool = False
    approval_required: bool = True
    risk_profile: ToolRiskProfile = ToolRiskProfile.BLOCKED
    risk_notes: str = "Tool has no explicit safety declaration."


class RiskAssessment(BaseModel):
    risk_level: PermissionLevel
    reason: str
    suggested_action: str
    allowed: bool
    approval_required: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class PermissionEvent(BaseModel):
    id: str
    trace_id: str
    tool_name: str
    permission_level: PermissionLevel
    allowed: bool
    approved: bool
    reason: str
    suggested_action: str
    created_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)
