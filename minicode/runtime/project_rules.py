from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from minicode.context.models import ContextAuthority


class ProjectRuleSource(BaseModel):
    relative_path: str
    content: str
    discovery_index: int
    prompt_order: int
    authority: ContextAuthority
    provenance: dict[str, str] = Field(default_factory=dict)


class ProjectRuleResolver:
    """Discover independent workspace rule/context sources without overriding."""

    SOURCES = (
        ("AGENTS.md", 10, ContextAuthority.PROJECT_RULE),
        (".minicode/instructions.md", 20, ContextAuthority.PROJECT_RULE),
        ("MINICODE.md", 30, ContextAuthority.PROJECT_CONTEXT),
        ("CLAUDE.md", 40, ContextAuthority.PROJECT_CONTEXT),
    )

    def resolve(self, workspace: Path) -> list[ProjectRuleSource]:
        root = workspace.expanduser().resolve()
        found: list[ProjectRuleSource] = []
        for discovery_index, (relative, prompt_order, authority) in enumerate(
            self.SOURCES
        ):
            path = root / relative
            if not path.exists() or not path.is_file():
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(root):
                continue
            found.append(
                ProjectRuleSource(
                    relative_path=relative,
                    content=path.read_text(encoding="utf-8").strip(),
                    discovery_index=discovery_index,
                    prompt_order=prompt_order,
                    authority=authority,
                    provenance={
                        "relative_path": relative,
                        "resolved_path": str(resolved),
                        "workspace": str(root),
                    },
                )
            )
        return sorted(found, key=lambda item: item.prompt_order)
