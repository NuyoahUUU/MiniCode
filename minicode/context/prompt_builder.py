from __future__ import annotations

from minicode.context.models import (
    ContextSectionType,
    ModelRequest,
    ModelRole,
    ResolvedContext,
)


class PromptBuilder:
    """Pure serializer from resolved context to one provider-neutral request."""

    SYSTEM_TYPES = {
        ContextSectionType.BASE_SYSTEM,
        ContextSectionType.RUNTIME_SECURITY,
    }

    def build(
        self,
        context: ResolvedContext,
        *,
        role: ModelRole,
    ) -> ModelRequest:
        system_prompt = "\n\n".join(
            item.content for item in context.sections if item.type in self.SYSTEM_TYPES
        )
        tool_policy = (
            "Only function tools supplied in this request are callable. Emit at "
            "most one ToolCall for the next step."
            if context.tools
            else "No callable tools are authorized for this request. Return final "
            "text only and do not claim that tools were used."
        )
        system_prompt = f"{system_prompt}\n\n{tool_policy}".strip()
        user_sections = [
            item for item in context.sections if item.type not in self.SYSTEM_TYPES
        ]
        runtime_context = "\n\n".join(
            f"[{item.type.value} source={item.source} authority={item.authority.value}]\n"
            f"{item.content}"
            for item in user_sections
            if item.type is not ContextSectionType.TOOL_SCHEMAS
        )
        task_section = next(
            (item for item in user_sections if item.type is ContextSectionType.TASK),
            None,
        )
        if task_section is not None:
            current_task_anchor = (
                "[current_task source=runtime_task authority=user_context]\n"
                f"{task_section.content}\n"
                "Answer only this current task. Conversation history is background "
                "and must not replace it."
            )
            runtime_context = "\n\n".join(
                part for part in (runtime_context, current_task_anchor) if part
            )
        task = task_section.content.removeprefix("Task: ").split("\n", 1)[0] if task_section else ""
        return ModelRequest(
            role=role,
            task=task,
            system_prompt=system_prompt,
            user_prompt=runtime_context,
            runtime_context=runtime_context,
            tools=context.tools,
        )
