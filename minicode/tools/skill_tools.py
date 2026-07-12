from __future__ import annotations

from pydantic import BaseModel, Field

from minicode.agent.models import ToolResult
from minicode.security.models import PermissionLevel, ToolMetadata, ToolRiskProfile
from minicode.skills.resources import SkillResourceResolver
from minicode.tools.base import BaseTool, ToolContext


class ReadSkillResourceArgs(BaseModel):
    path: str
    max_chars: int = Field(default=8_000, ge=1, le=50_000)


class ReadSkillResourceTool(BaseTool):
    name = "read_skill_resource"
    description = "Read one declared bundled resource from the active Skill."
    args_schema = ReadSkillResourceArgs
    metadata = ToolMetadata(
        permission_level=PermissionLevel.READ_ONLY,
        is_read_only=True,
        is_concurrency_safe=True,
        approval_required=False,
        risk_profile=ToolRiskProfile.WORKSPACE_READ,
        risk_notes="Reads one inventory-declared resource from the active Skill.",
    )

    def run(
        self,
        context: ToolContext,
        args: ReadSkillResourceArgs,
    ) -> ToolResult:
        if context.active_skill is None:
            raise ValueError("read_skill_resource requires an active Skill")
        resolver = SkillResourceResolver(context.workspace, context.policy)
        loaded = resolver.read_text(
            resolver.resolve(context.active_skill, args.path),
            max_chars=args.max_chars,
        )
        data = loaded.model_dump(
            mode="json",
            exclude={"text_content"},
        )
        if loaded.binary:
            return ToolResult(
                name=self.name,
                ok=False,
                content="binary_resource_not_prompt_readable",
                error="binary_resource_not_prompt_readable",
                data=data,
            )
        content = loaded.text_content or ""
        if loaded.truncated:
            content += "\n... truncated ..."
        return ToolResult(name=self.name, ok=True, content=content, data=data)
