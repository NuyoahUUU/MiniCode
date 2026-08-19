from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    name: str
    ok: bool
    content: str
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    raw_output_artifact_id: str | None = None
    compressed_observation: str | None = None


class LLMResponse(BaseModel):
    thought: str
    tool_call: ToolCall | None = None
    final_answer: str | None = None
    ignored_tool_call_count: int = Field(default=0, ge=0)
    provider: str | None = None
    model: str | None = None
    fallback_from: str | None = None
    fallback_reason: str | None = None


class AgentStep(BaseModel):
    index: int
    step_id: str | None = None
    model_call_id: str | None = None
    tool_call_id: str | None = None
    parent_call_id: str | None = None
    thought: str
    tool_call: ToolCall | None = None
    tool_result: ToolResult | None = None


class AgentRun(BaseModel):
    task: str
    workspace: str
    final_answer: str
    steps: list[AgentStep]
    trace_path: str
    success: bool
    selected_skill: str | None = None
    skill_score: float = 0.0
    skill_route_source: str = "lexical"
    skill_fallback_reason: str | None = None
    candidate_skills: list[dict[str, object]] = Field(default_factory=list)
    retrieved_memories: list[dict[str, object]] = Field(default_factory=list)
    written_memories: list[dict[str, object]] = Field(default_factory=list)
    permission_events: list[dict[str, object]] = Field(default_factory=list)
    collaboration_plan: dict[str, object] = Field(default_factory=dict)
    session_id: str | None = None
    run_id: str | None = None
    status: str | None = None
    checkpoint_degraded: bool = False
