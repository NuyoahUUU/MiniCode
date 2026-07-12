from __future__ import annotations

from pydantic import BaseModel, Field


class RuntimeSessionState(BaseModel):
    """Compact, trace-friendly view of one MiniCode runtime session."""

    session_id: str
    workspace: str
    project_name: str
    config_files: list[str] = Field(default_factory=list)
    has_project_instructions: bool = False
    slash_commands: list[str] = Field(default_factory=list)
    hooks: list[str] = Field(default_factory=list)
    llm_enabled: bool = False
    llm_provider: str = "rule_based"
    llm_model: str | None = None
    llm_fallback: str = "rule_based"
