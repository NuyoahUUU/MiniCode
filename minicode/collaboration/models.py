from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class AgentRole(StrEnum):
    PLANNER = "planner"
    READER = "reader"
    TESTER = "tester"
    PATCHER = "patcher"
    REVIEWER = "reviewer"
    DOC_WRITER = "doc_writer"
    SHELL_OPERATOR = "shell_operator"


class CollaborationTask(BaseModel):
    id: str
    role: AgentRole
    objective: str
    tools: list[str] = Field(default_factory=list)
    approval_required: bool = False
    status: str = "planned"


class CollaborationPlan(BaseModel):
    coordinator: str = "main_agent"
    selected_skill: str | None = None
    task: str
    tasks: list[CollaborationTask] = Field(default_factory=list)
    quality_gates: list[str] = Field(default_factory=list)
    enforced_gate_ids: list[str] = Field(default_factory=list)

    def compact_summary(self) -> str:
        parts = [
            f"{item.role.value}:{item.objective}"
            for item in self.tasks[:6]
        ]
        return " | ".join(parts)


class CollaborationStageDecision(BaseModel):
    allowed: bool
    stage_index: int
    stage_id: str | None = None
    role: AgentRole | None = None
    advanced: bool = False
    approval_required: bool = False
    reason: str


class CollaborationQualityGateResult(BaseModel):
    gate_id: str
    passed: bool
    reason: str
