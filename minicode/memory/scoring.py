from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re

from minicode.memory.models import MemoryRecord


RELEVANCE_WEIGHT = 0.50
CONFIDENCE_WEIGHT = 0.25
IMPORTANCE_WEIGHT = 0.15
FRESHNESS_WEIGHT = 0.10
PROJECT_SCOPE_BOOST = 0.05
USE_BOOST_MAX = 0.05


@dataclass(frozen=True)
class MemoryScore:
    total: float
    matched_terms: tuple[str, ...]


class MemoryScorer:
    def score(
        self,
        memory: MemoryRecord,
        query: str,
        *,
        scope: str | None,
        now: datetime | None = None,
    ) -> MemoryScore:
        terms = tuple(dict.fromkeys(re.findall(r"[\w-]+", query.casefold())))
        title = memory.title.casefold()
        tags = {tag.casefold() for tag in memory.tags}
        haystack = " ".join(
            (title, memory.content.casefold(), memory.semantic_key.casefold(), *tags)
        )
        matched = tuple(term for term in terms if term in haystack)
        relevance = 0.0 if not terms else min(1.0, len(matched) / len(terms))
        if any(term in title or term in tags for term in matched):
            relevance = min(1.0, relevance + 0.15)

        current = now or datetime.now(timezone.utc)
        updated = datetime.fromisoformat(memory.updated_at)
        age_days = max(0.0, (current - updated).total_seconds() / 86400)
        freshness = (
            1.0
            if memory.source_kind.value == "conversation_explicit"
            else math.exp(-age_days / 180.0)
        )
        scope_boost = PROJECT_SCOPE_BOOST if scope and memory.scope == scope else 0.0
        use_boost = min(USE_BOOST_MAX, math.log1p(memory.use_count) * 0.01)
        total = (
            relevance * RELEVANCE_WEIGHT
            + memory.confidence * CONFIDENCE_WEIGHT
            + memory.importance * IMPORTANCE_WEIGHT
            + freshness * FRESHNESS_WEIGHT
            + scope_boost
            + use_boost
        )
        return MemoryScore(total=round(total, 6), matched_terms=matched)
