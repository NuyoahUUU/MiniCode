from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from minicode.agent.models import AgentStep
from minicode.context.models import (
    ContextAuthority,
    ContextCandidates,
    ContextSection,
    ContextSectionType,
)
from minicode.runtime.project_rules import ProjectRuleSource


class ContextResolver:
    """Create candidate sections; selection and truncation belong to Budgeter."""

    def resolve(
        self,
        *,
        task: str,
        workspace: Path,
        base_system_prompt: str,
        project_rules: list[ProjectRuleSource] | None = None,
        runtime_security_policy: str = "",
        tool_specs: list[dict[str, Any]] | None = None,
        output_reserve_tokens: int = 0,
        runtime_context: str = "",
        active_skill: dict[str, Any] | None = None,
        messages: list[dict[str, str]] | None = None,
        memories: list[dict[str, Any]] | None = None,
        observations: list[str] | None = None,
        steps: list[AgentStep] | None = None,
        approved: bool = False,
        collaboration_plan: dict[str, Any] | None = None,
        skill_catalog: list[dict[str, str]] | None = None,
    ) -> ContextCandidates:
        sections = [
            ContextSection.create(
                type=ContextSectionType.BASE_SYSTEM,
                source="base_system",
                content=base_system_prompt,
                priority=100,
                pinned=True,
                authority=ContextAuthority.BASE_SYSTEM,
            )
        ]
        if runtime_security_policy:
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.RUNTIME_SECURITY,
                    source="runtime_security_policy",
                    content=runtime_security_policy,
                    priority=100,
                    pinned=True,
                    authority=ContextAuthority.RUNTIME_SECURITY,
                )
            )
        sections.append(
            ContextSection.create(
                type=ContextSectionType.TASK,
                source="runtime_task",
                content=(
                    f"Task: {task}\nWorkspace: {workspace}\n"
                    f"Approved: {str(approved).lower()}"
                ),
                priority=95,
                pinned=False,
                authority=ContextAuthority.USER_CONTEXT,
            )
        )
        for item in project_rules or []:
            section_type = (
                ContextSectionType.PROJECT_RULE
                if item.authority is ContextAuthority.PROJECT_RULE
                else ContextSectionType.PROJECT_CONTEXT
            )
            sections.append(
                ContextSection.create(
                    type=section_type,
                    source=item.relative_path,
                    content=item.content,
                    priority=85 if section_type is ContextSectionType.PROJECT_RULE else 75,
                    pinned=False,
                    authority=item.authority,
                    provenance=item.provenance,
                    minimum_reserve_tokens=32,
                )
            )
        if active_skill:
            policy_text = "\n".join(
                [
                    f"Skill: {active_skill.get('name', '')}",
                    f"Permission: {active_skill.get('permission', '')}",
                    f"Boundary: {active_skill.get('boundary', '')}",
                ]
            )
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.ACTIVE_SKILL,
                    source=str(active_skill.get("name") or "active_skill"),
                    content=policy_text,
                    priority=100,
                    pinned=True,
                    authority=ContextAuthority.SKILL_POLICY,
                )
            )
            scalar_fields = ["name", "description", "intent", "resource_base"]
            list_fields = [
                "tags",
                "tools",
                "examples",
                "scripts",
                "references",
                "assets",
            ]
            lines = ["Active skill definition:"]
            lines.extend(
                f"{field}: {active_skill.get(field, '')}" for field in scalar_fields
            )
            lines.extend(
                f"{field}: "
                + ", ".join(str(value) for value in active_skill.get(field, []))
                for field in list_fields
            )
            instructions = str(active_skill.get("instructions") or "").strip()
            if instructions:
                lines.extend(["instructions:", instructions])
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.RUNTIME_CONTEXT,
                    source=f"{active_skill.get('name', 'active_skill')}:definition",
                    content="\n".join(lines),
                    priority=90,
                    pinned=False,
                    authority=ContextAuthority.SKILL_POLICY,
                )
            )
        if memories:
            lines = [
                "Retrieved memories:",
                "These are historical evidence.",
                "Current task, current project state, and latest user correction take precedence.",
            ]
            for memory in memories[:5]:
                lines.extend(
                    [
                        f"- id: {memory.get('id')}",
                        f"  type: {memory.get('memory_type')}",
                        f"  scope: {memory.get('scope', 'global')}",
                        f"  status: {memory.get('status', 'ACTIVE')}",
                        f"  title: {memory.get('title')}",
                        f"  content: {str(memory.get('content', ''))[:1200]}",
                        "  tags: "
                        + ", ".join(str(tag) for tag in memory.get("tags", [])),
                    ]
                )
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.MEMORY,
                    source="memory_retriever",
                    content="\n".join(lines),
                    priority=70,
                    pinned=False,
                    authority=ContextAuthority.RUNTIME_OBSERVATION,
                )
            )
        if collaboration_plan:
            lines = [
                "Collaboration plan:",
                f"coordinator: {collaboration_plan.get('coordinator', 'main_agent')}",
            ]
            for item in list(collaboration_plan.get("tasks", []))[:6]:
                lines.append(
                    "- "
                    + f"{item.get('role')}: {item.get('objective')} "
                    + f"tools={','.join(str(tool) for tool in item.get('tools', []))} "
                    + f"approval_required={item.get('approval_required', False)}"
                )
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.COLLABORATION,
                    source="collaboration_plan",
                    content="\n".join(lines),
                    priority=80,
                    pinned=False,
                    authority=ContextAuthority.RUNTIME_SECURITY,
                )
            )
        if skill_catalog:
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.SKILL_CATALOG,
                    source="skill_registry_catalog",
                    content=(
                        "Skill catalog (metadata only; not authorization):\n"
                        + "\n".join(
                            f"- skill {item['name']}: "
                            f"scenario={item.get('scenario', '')}; "
                            f"permission={item.get('permission', '')}"
                            for item in skill_catalog
                        )
                    ),
                    priority=65,
                    pinned=False,
                    authority=ContextAuthority.PROJECT_CONTEXT,
                )
            )
        if messages:
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.CONVERSATION,
                    source="conversation_history",
                    content="Conversation history:\n"
                    + "\n".join(
                        f"{item['role']}: {item['content']}" for item in messages
                    ),
                    priority=55,
                    pinned=False,
                    authority=ContextAuthority.USER_CONTEXT,
                )
            )
        for step in steps or []:
            if step.tool_result is None:
                continue
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.OBSERVATION,
                    source=f"tool:{step.tool_result.name}",
                    content=(
                        f"[{step.index}] {step.tool_result.name} "
                        f"ok={step.tool_result.ok}\n{step.tool_result.content}"
                    ),
                    priority=60 + step.index,
                    pinned=False,
                    authority=ContextAuthority.RUNTIME_OBSERVATION,
                    provenance={"step_index": step.index},
                )
            )
        if runtime_context:
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.RUNTIME_CONTEXT,
                    source="context_builder_compatibility",
                    content=runtime_context,
                    priority=80,
                    pinned=False,
                    authority=ContextAuthority.RUNTIME_OBSERVATION,
                    provenance={
                        "budget_categories": {
                            "messages": self._tokens_for(messages or []),
                            "memory": self._tokens_for(memories or []),
                            "observations": self._tokens_for(observations or []),
                        }
                    },
                )
            )
        tools = list(tool_specs or [])
        if tools:
            sections.append(
                ContextSection.create(
                    type=ContextSectionType.TOOL_SCHEMAS,
                    source="tool_registry",
                    content=json.dumps(tools, ensure_ascii=False, sort_keys=True),
                    priority=90,
                    pinned=False,
                    authority=ContextAuthority.RUNTIME_SECURITY,
                )
            )
        return ContextCandidates(
            sections=sections,
            tools=tools,
            output_reserve_tokens=output_reserve_tokens,
        )

    @staticmethod
    def _tokens_for(value: Any) -> int:
        from minicode.context.models import estimate_tokens

        return estimate_tokens(json.dumps(value, ensure_ascii=False, sort_keys=True))
