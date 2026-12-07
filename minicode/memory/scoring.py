from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import math
import re

from minicode.memory.models import MemoryRecord


RELEVANCE_WEIGHT = 0.50
CONFIDENCE_WEIGHT = 0.25
IMPORTANCE_WEIGHT = 0.15
FRESHNESS_WEIGHT = 0.10
PROJECT_SCOPE_BOOST = 0.05
USE_BOOST_MAX = 0.05


class TermMatchStrategy(StrEnum):
    """How a query term is tested against stored Memory text.

    ``SUBSTRING`` is the historical behavior and remains available so the
    previous ranking can be restored by configuration. It matches a term
    anywhere inside the haystack, so the stopword ``a`` matches ``Deploy`` and
    ``rust`` matches ``trust``.

    ``CJK_AWARE_WORD_BOUNDARY`` is the default. Latin terms match word/identifier
    components. CJK keeps substring matching because Chinese text is not
    space-delimited: ``失败`` must still match inside ``失败后``. Mixed tokens
    also require boundaries on their Latin edges.
    """

    SUBSTRING = "SUBSTRING"
    WORD_BOUNDARY = "WORD_BOUNDARY"
    CJK_AWARE_WORD_BOUNDARY = "CJK_AWARE_WORD_BOUNDARY"


DEFAULT_TERM_MATCH_STRATEGY = TermMatchStrategy.CJK_AWARE_WORD_BOUNDARY

_LATIN_TERM = re.compile(r"^[0-9a-z_-]+$")
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
# Han characters delimit adjacent Latin words; underscores delimit identifier
# components (repo -> repo_summary). Other Unicode letters still block partial
# matches, so e.g. caf must not match café. Query tokenization stays unchanged.
_WORD_COMPONENT = r"[^\W_\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]"


def query_terms(query: str) -> tuple[str, ...]:
    """Split a query into de-duplicated tokens using the shared tokenizer."""
    return tuple(dict.fromkeys(re.findall(r"[\w-]+", query.casefold())))


def is_latin_term(term: str) -> bool:
    """A term made only of ASCII letters, digits, underscores, and hyphens."""
    return bool(_LATIN_TERM.match(term))


def is_cjk_term(term: str) -> bool:
    return bool(_CJK.search(term))


def matched_query_terms(
    query: str,
    haystack: str,
    *,
    strategy: TermMatchStrategy = DEFAULT_TERM_MATCH_STRATEGY,
) -> tuple[str, ...]:
    """Return the query terms that occur in ``haystack``.

    Under ``CJK_AWARE_WORD_BOUNDARY`` a Latin term must be bounded by
    non-word components (CJK and underscores delimit Latin components),
    which removes stopword false positives and prefix
    confusions (``rust``/``trust``, ``check``/``checker``,
    ``py``/``pyramid``) without touching CJK matching.
    """
    terms = query_terms(query)
    strategy = TermMatchStrategy(strategy)
    haystack = haystack.casefold()
    if strategy is TermMatchStrategy.SUBSTRING:
        return tuple(term for term in terms if term in haystack)
    if strategy is TermMatchStrategy.WORD_BOUNDARY:
        return tuple(
            term for term in terms
            if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", haystack)
        )
    matched: list[str] = []
    for term in terms:
        if is_latin_term(term) and not is_cjk_term(term):
            pattern = rf"(?<!{_WORD_COMPONENT}){re.escape(term)}(?!{_WORD_COMPONENT})"
            if re.search(pattern, haystack):
                matched.append(term)
        else:
            # A mixed token keeps its contiguous CJK text, but Latin edges
            # must still be bounded: rust修复 must not match trust修复.
            prefix = rf"(?<!{_WORD_COMPONENT})" if is_latin_term(term[0]) else ""
            suffix = rf"(?!{_WORD_COMPONENT})" if is_latin_term(term[-1]) else ""
            if re.search(prefix + re.escape(term) + suffix, haystack):
                matched.append(term)
    return tuple(matched)


@dataclass(frozen=True)
class MemoryScore:
    total: float
    matched_terms: tuple[str, ...]
    contributions: tuple[tuple[str, float], ...] = ()


class MemoryScorer:
    def __init__(
        self,
        *,
        strategy: TermMatchStrategy = DEFAULT_TERM_MATCH_STRATEGY,
    ) -> None:
        self.strategy = TermMatchStrategy(strategy)

    def score(
        self,
        memory: MemoryRecord,
        query: str,
        *,
        scope: str | None,
        now: datetime | None = None,
    ) -> MemoryScore:
        title = memory.title.casefold()
        tags = {tag.casefold() for tag in memory.tags}
        haystack = " ".join(
            (title, memory.content.casefold(), memory.semantic_key.casefold(), *tags)
        )
        matched = matched_query_terms(query, haystack, strategy=self.strategy)
        terms = query_terms(query)
        relevance = 0.0 if not terms else min(1.0, len(matched) / len(terms))
        title_matches = matched_query_terms(query, title, strategy=self.strategy)
        if title_matches or any(term in tags for term in matched):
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
        contributions = (
            ("relevance", relevance * RELEVANCE_WEIGHT),
            ("confidence", memory.confidence * CONFIDENCE_WEIGHT),
            ("importance", memory.importance * IMPORTANCE_WEIGHT),
            ("freshness", freshness * FRESHNESS_WEIGHT),
            ("scope", scope_boost),
            ("use_count", use_boost),
        )
        return MemoryScore(
            total=round(sum(value for _, value in contributions), 6),
            matched_terms=matched, contributions=contributions,
        )
