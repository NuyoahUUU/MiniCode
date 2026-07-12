from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from minicode.runtime.project_rules import ProjectRuleResolver, ProjectRuleSource


class ProjectConfig(BaseModel):
    """Workspace-local runtime configuration.

    MiniCode supports a small project-instruction mechanism inspired by the
    public shape of coding-agent CLIs: repository notes are loaded once by the
    runtime session and injected into context for every turn.
    """

    project_name: str
    config_files: list[str] = Field(default_factory=list)
    project_instructions: str = ""
    settings: dict[str, Any] = Field(default_factory=dict)
    project_rule_sources: list[ProjectRuleSource] = Field(default_factory=list)


class ProjectConfigLoader:
    """Load project config from `.minicode/config.json` and instruction files."""

    INSTRUCTION_FILES = (
        "MINICODE.md",
        "CLAUDE.md",
        ".minicode/instructions.md",
    )

    def load(self, workspace: Path) -> ProjectConfig:
        root = workspace.expanduser().resolve()
        config_files: list[str] = []
        settings: dict[str, Any] = {}

        config_path = root / ".minicode" / "config.json"
        if config_path.exists():
            config_files.append(str(config_path))
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                settings.update(loaded)

        rule_sources = ProjectRuleResolver().resolve(root)
        instruction_chunks: list[str] = []
        for source in rule_sources:
            config_files.append(str(root / source.relative_path))
            instruction_chunks.append(
                f"# {source.relative_path}\n{source.content}"
            )

        project_name = str(settings.get("project_name") or root.name)
        return ProjectConfig(
            project_name=project_name,
            config_files=config_files,
            project_instructions="\n\n".join(chunk for chunk in instruction_chunks if chunk),
            settings=settings,
            project_rule_sources=rule_sources,
        )


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
