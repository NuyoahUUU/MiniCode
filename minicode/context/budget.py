from __future__ import annotations

from minicode.context.models import (
    ContextCandidates,
    ContextSection,
    ContextSectionType,
    ContextUsage,
    ResolvedContext,
)


class ContextBudgetExceededError(ValueError):
    """Pinned context and output reserve cannot fit the configured budget."""


class ContextBudgeter:
    """Select model context under an estimated-token budget.

    Observation payloads have already been UTF-8 byte-bounded by
    ContextCompressor. This layer may preserve or shorten their valid Unicode
    text, but max_tokens is not a second byte cap.
    """

    def __init__(self, max_tokens: int = 4_000) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be positive")
        self.max_tokens = max_tokens

    def resolve(
        self,
        candidates: ContextCandidates | list[ContextSection],
        *,
        output_reserve_tokens: int | None = None,
    ) -> ResolvedContext:
        if isinstance(candidates, ContextCandidates):
            sections = list(candidates.sections)
            tools = candidates.tools
            reserve = candidates.output_reserve_tokens
        else:
            sections = list(candidates)
            tools = []
            reserve = 0
        if output_reserve_tokens is not None:
            reserve = output_reserve_tokens

        pinned_tokens = sum(item.estimated_tokens for item in sections if item.pinned)
        if pinned_tokens + reserve > self.max_tokens:
            raise ContextBudgetExceededError(
                "Pinned context plus output reserve exceeds the context budget."
            )

        selected = [item for item in sections if item.pinned]
        remaining = self.max_tokens - pinned_tokens - reserve
        optional = sorted(
            (item for item in sections if not item.pinned),
            key=lambda item: (-item.priority, item.source),
        )
        dropped: list[str] = []
        for item in optional:
            if item.estimated_tokens <= remaining:
                selected.append(item)
                remaining -= item.estimated_tokens
            elif (
                item.minimum_reserve_tokens > 0
                and item.minimum_reserve_tokens <= remaining
            ):
                reserved_chars = item.minimum_reserve_tokens * 4
                marker = "\n[context section budget-truncated]"
                if len(marker) > reserved_chars:
                    marker = "..."[:reserved_chars]
                content_budget = reserved_chars - len(marker)
                truncated = ContextSection.create(
                    type=item.type,
                    source=item.source,
                    content=item.content[:content_budget] + marker,
                    priority=item.priority,
                    pinned=False,
                    authority=item.authority,
                    provenance={**item.provenance, "budget_truncated": True},
                    minimum_reserve_tokens=item.minimum_reserve_tokens,
                )
                if truncated.estimated_tokens > remaining:
                    dropped.append(item.content_hash)
                    continue
                selected.append(truncated)
                remaining -= truncated.estimated_tokens
                dropped.append(item.content_hash)
            else:
                dropped.append(item.content_hash)
        order = {id(item): index for index, item in enumerate(sections)}
        source_order = {
            (item.type, item.source): index for index, item in enumerate(sections)
        }
        selected.sort(
            key=lambda item: order.get(
                id(item),
                source_order.get((item.type, item.source), len(sections)),
            )
        )
        usage = _usage(selected, reserve)
        return ResolvedContext(
            sections=selected,
            tools=tools,
            usage=usage,
            dropped_content_hashes=dropped,
        )


def _usage(sections: list[ContextSection], reserve: int) -> ContextUsage:
    def total(*types: ContextSectionType) -> int:
        return sum(
            item.estimated_tokens for item in sections if item.type in types
        )

    runtime_sections = [
        item for item in sections if item.type is ContextSectionType.RUNTIME_CONTEXT
    ]
    embedded_memory = sum(
        int(item.provenance.get("budget_categories", {}).get("memory", 0))
        for item in runtime_sections
    )
    embedded_observations = sum(
        int(item.provenance.get("budget_categories", {}).get("observations", 0))
        for item in runtime_sections
    )
    runtime_tokens = sum(item.estimated_tokens for item in runtime_sections)
    embedded_non_message = min(
        runtime_tokens,
        embedded_memory + embedded_observations,
    )
    usage = ContextUsage(
        system_tokens=total(
            ContextSectionType.BASE_SYSTEM,
            ContextSectionType.RUNTIME_SECURITY,
            ContextSectionType.ACTIVE_SKILL,
        ),
        project_rule_tokens=total(
            ContextSectionType.PROJECT_RULE,
            ContextSectionType.PROJECT_CONTEXT,
        ),
        message_tokens=total(
            ContextSectionType.TASK,
            ContextSectionType.CONVERSATION,
            ContextSectionType.COLLABORATION,
            ContextSectionType.SKILL_CATALOG,
        )
        + runtime_tokens
        - embedded_non_message,
        memory_tokens=total(ContextSectionType.MEMORY) + embedded_memory,
        observation_tokens=(
            total(ContextSectionType.OBSERVATION) + embedded_observations
        ),
        tool_schema_tokens=total(ContextSectionType.TOOL_SCHEMAS),
        output_reserve_tokens=reserve,
    )
    usage.total_tokens = (
        usage.system_tokens
        + usage.project_rule_tokens
        + usage.message_tokens
        + usage.memory_tokens
        + usage.observation_tokens
        + usage.tool_schema_tokens
        + reserve
    )
    return usage
