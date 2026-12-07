from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from minicode.memory.extractor import MemoryExtractor
from minicode.memory.models import (
    MemoryAnalysis,
    MemoryAnalysisCandidate,
    MemoryCandidate,
    MemoryCategory,
    MemoryOperation,
    MemoryRecord,
    MemorySourceKind,
    MemoryStatus,
    MemoryType,
)
from minicode.memory.scoring import MemoryScorer
from minicode.memory.store import MemoryPromotionPolicy


@dataclass(frozen=True)
class ConversationMemoryContext:
    text: str
    memory_ids: tuple[str, ...]


@dataclass(frozen=True)
class MemoryRequestResult:
    handled: bool
    message: str
    changed_records: tuple[MemoryRecord, ...] = ()
    choices: tuple[MemoryRecord, ...] = ()
    inferred_candidates: tuple[MemoryAnalysisCandidate, ...] = ()


class ConversationMemoryService:
    PERSONAL_TYPES = {MemoryType.USER_FACT, MemoryType.USER_PREFERENCE}
    PROJECT_TYPES = {MemoryType.PROJECT_DECISION, MemoryType.LONG_LIVED_CONSTRAINT}
    WORKFLOW_TYPES = {MemoryType.PROCEDURAL}
    _PREFIXES = {
        MemoryType.USER_FACT: "fact:",
        MemoryType.USER_PREFERENCE: "preference:",
        MemoryType.PROJECT_DECISION: "project:",
        MemoryType.LONG_LIVED_CONSTRAINT: "constraint:",
    }

    def __init__(self, store, *, project_scope: str, writes_enabled: bool = True):
        self.store = store
        self.project_scope = project_scope
        self.writes_enabled = writes_enabled

    def context_for(self, task: str, *, limit: int = 6) -> ConversationMemoryContext:
        records = self.store.list_memory(
            limit=50,
            memory_types=self.PERSONAL_TYPES,
            scope=self.project_scope,
        )
        ranked = self._rank(records, task)[:limit]
        if not ranked:
            return ConversationMemoryContext("Stored personal memory: none.", ())
        lines = [
            "Stored personal memory (SQLite source of truth; current instructions win):"
        ]
        lines.extend(
            f"- [{item.memory_type.value}] {item.content} "
            f"(confidence={item.confidence:.2f}, importance={item.importance:.2f})"
            for item in ranked
        )
        if self.writes_enabled:
            self.store.mark_used([item.id for item in ranked])
        return ConversationMemoryContext("\n".join(lines), tuple(item.id for item in ranked))

    def handle_memory_request(self, task: str, llm) -> MemoryRequestResult:
        try:
            analysis = llm.analyze_memory(task)
            if not isinstance(analysis, MemoryAnalysis):
                analysis = MemoryAnalysis.model_validate(analysis)
        except (RuntimeError, ValueError, TypeError):
            return MemoryRequestResult(False, "Memory analysis unavailable.")

        if analysis.operation is MemoryOperation.INSPECT:
            return MemoryRequestResult(True, self.render_category(analysis.category))
        if analysis.operation is MemoryOperation.FORGET:
            return self.forget_query(analysis.query or "")
        if analysis.operation in {MemoryOperation.REMEMBER, MemoryOperation.CORRECT}:
            if any(not candidate.explicit for candidate in analysis.candidates):
                return MemoryRequestResult(False, "Memory candidate rejected.")
            return self._write_candidates(analysis.candidates, explicit=True)
        if analysis.operation is MemoryOperation.NONE:
            return MemoryRequestResult(
                False,
                "",
                inferred_candidates=tuple(analysis.candidates),
            )
        return MemoryRequestResult(False, "")

    def learn_from_turn(self, task: str, answer: str, llm) -> tuple[MemoryRecord, ...]:
        del answer
        try:
            analysis = llm.analyze_memory(task)
            if not isinstance(analysis, MemoryAnalysis):
                analysis = MemoryAnalysis.model_validate(analysis)
            if analysis.operation is not MemoryOperation.NONE:
                return ()
            return self.observe_inferred_candidates(analysis.candidates)
        except (RuntimeError, ValueError, TypeError):
            return ()

    def observe_inferred_candidates(
        self,
        candidates: list[MemoryAnalysisCandidate] | tuple[MemoryAnalysisCandidate, ...],
    ) -> tuple[MemoryRecord, ...]:
        if any(candidate.explicit for candidate in candidates):
            return ()
        return self._write_candidates(
            list(candidates),
            explicit=False,
        ).changed_records

    def list_category(
        self,
        category: MemoryCategory,
        *,
        include_inactive: bool = False,
    ) -> list[MemoryRecord]:
        types = self._category_types(category)
        records = self.store.list_records(include_inactive=include_inactive)
        return [
            item
            for item in records
            if item.memory_type in types and self._scope_is_visible(item)
        ]

    def render_category(
        self,
        category: MemoryCategory = MemoryCategory.ALL,
        *,
        include_inactive: bool = False,
    ) -> str:
        sections = (
            (MemoryCategory.PERSONAL, "个人记忆"),
            (MemoryCategory.PROJECT, "项目记忆"),
            (MemoryCategory.WORKFLOW, "流程记忆"),
        )
        selected = (
            {section for section, _ in sections}
            if category is MemoryCategory.ALL
            else {category}
        )
        lines: list[str] = []
        for section, label in sections:
            if section not in selected:
                continue
            lines.append(f"{label}:")
            records = self.list_category(
                section,
                include_inactive=include_inactive,
            )
            if not records:
                lines.append("- 暂无")
            else:
                lines.extend(
                    f"- [{item.id}] {item.content} "
                    f"(status={item.status.value}, "
                    f"confidence={item.confidence:.2f}, "
                    f"importance={item.importance:.2f}, "
                    f"observations={item.observation_count})"
                    for item in records
                )
        return "\n".join(lines)

    def forget_query(self, query: str) -> MemoryRequestResult:
        query = query.strip()
        if not query:
            return MemoryRequestResult(False, "Forget query is empty.")
        active = self.store.list_records(include_inactive=False)
        exact = [item for item in active if item.id == query]
        matches = exact or [
            item for item in active
            if query.casefold() in " ".join(
                (item.title, item.content, item.semantic_key, *item.tags)
            ).casefold()
        ]
        matches = sorted(matches, key=lambda item: item.id)
        if len(matches) != 1:
            return MemoryRequestResult(
                False,
                "Please choose one memory." if matches else "No matching memory.",
                choices=tuple(matches),
            )
        if not self.writes_enabled:
            return MemoryRequestResult(False, "Memory writes are disabled.")
        record = matches[0]
        forgotten = self.store.forget(
            semantic_key=record.semantic_key,
            scope=record.scope,
        )
        return MemoryRequestResult(True, "Memory forgotten.", (forgotten,))

    def delete_id(self, memory_id: str) -> MemoryRequestResult:
        if not self.writes_enabled:
            return MemoryRequestResult(False, "Memory writes are disabled.")
        record = next(
            (item for item in self.store.list_records(include_inactive=True) if item.id == memory_id),
            None,
        )
        if record is None or not self.store.delete_memory(memory_id):
            return MemoryRequestResult(False, "No matching memory.")
        return MemoryRequestResult(True, "Memory deleted.", (record,))

    def _write_candidates(
        self,
        candidates: list[MemoryAnalysisCandidate],
        *,
        explicit: bool,
    ) -> MemoryRequestResult:
        if not self.writes_enabled:
            return MemoryRequestResult(False, "Memory writes are disabled.")
        records: list[MemoryRecord] = []
        try:
            for candidate in candidates:
                converted = self._convert_candidate(candidate, explicit=explicit)
                if converted is None:
                    continue
                records.append(
                    self.store.add_memory(converted)
                    if explicit
                    else self.store.observe_candidate(converted)
                )
        except (ValueError, TypeError):
            return MemoryRequestResult(False, "Memory candidate rejected.")
        return MemoryRequestResult(bool(records), "Memory updated." if records else "", tuple(records))

    def _convert_candidate(
        self,
        candidate: MemoryAnalysisCandidate,
        *,
        explicit: bool,
    ) -> MemoryCandidate | None:
        prefix = self._PREFIXES.get(candidate.memory_type)
        if prefix is None or not candidate.semantic_key.casefold().startswith(prefix):
            return None
        screened = MemoryExtractor.explicit_candidate(candidate.content)
        if screened is None or screened.expiration_policy.value == "EPHEMERAL":
            return None
        scope = (
            "global"
            if candidate.memory_type in self.PERSONAL_TYPES
            else self.project_scope
        )
        status = MemoryStatus.APPROVED if explicit else MemoryStatus.CANDIDATE
        source_kind = (
            MemorySourceKind.CONVERSATION_EXPLICIT
            if explicit
            else MemorySourceKind.CONVERSATION_INFERRED
        )
        converted = MemoryCandidate(
            memory_type=candidate.memory_type,
            title="Explicit user memory" if explicit else "Inferred user memory",
            content=candidate.content.strip(),
            tags=["conversation", candidate.memory_type.value.lower()],
            source_trace_id="conversation",
            confidence=candidate.confidence,
            importance=candidate.importance,
            semantic_key=candidate.semantic_key,
            scope=scope,
            status=status,
            source_kind=source_kind,
            last_confirmed_at=(
                datetime.now(timezone.utc).isoformat() if explicit else None
            ),
        )
        return converted if MemoryPromotionPolicy.allows_promotion(converted) else None

    def _rank(self, records: list[MemoryRecord], query: str) -> list[MemoryRecord]:
        """Order personal memory for a conversation turn.

        Lexical relevance leads but is not required. A personal preference or
        fact is standing context for every turn: ``你好`` shares no query term
        with ``Prefer concise Chinese answers.``, yet that preference still
        governs how the reply is written. Requiring a lexical match would drop
        every personal memory from ordinary conversation.

        Records sharing a query term therefore rank ahead of records sharing
        none, so a topical fact still wins a limited slot over an unrelated
        one, and the ``MemoryScorer`` total orders within each group. Choosing
        which active personal records stay visible is the caller's ``limit``,
        not a lexical filter.

        Unlike ``MemoryStore.search_memory``, this path is not a search for
        relevant evidence. The caller already restricts it to ACTIVE personal
        records (so Forget and Supersede still remove a record), and the
        injected header states that current instructions win.
        """
        scorer = MemoryScorer()
        scored = [
            (scorer.score(item, query, scope=self.project_scope), item)
            for item in records
        ]
        ranked = sorted(
            scored,
            key=lambda pair: (bool(pair[0].matched_terms), pair[0].total),
            reverse=True,
        )
        return [item for _, item in ranked]

    def _category_types(self, category: MemoryCategory) -> set[MemoryType]:
        if category is MemoryCategory.PERSONAL:
            return self.PERSONAL_TYPES
        if category is MemoryCategory.PROJECT:
            return self.PROJECT_TYPES
        if category is MemoryCategory.WORKFLOW:
            return self.WORKFLOW_TYPES
        return self.PERSONAL_TYPES | self.PROJECT_TYPES | self.WORKFLOW_TYPES

    def _scope_is_visible(self, memory: MemoryRecord) -> bool:
        if memory.memory_type in self.PERSONAL_TYPES:
            return memory.scope in {"global", self.project_scope}
        return memory.scope in {"project", self.project_scope}
