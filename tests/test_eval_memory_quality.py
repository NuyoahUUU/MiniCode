"""Memory 质量与 Skill/Memory 耦合的离线验证（任务 C + D）。

覆盖：
1. 相关 Memory 可被检索。
2. 语义相近但词法不同的 Memory 会漏召回（记录现状，不预设通过）。
3. 不相关 Memory 不注入。
4. 已过期（非 ACTIVE）Memory 不参与检索。
5. 冲突 Memory 不被当作可信执行依据。
6. 跨 Project Scope 不越权。
7. 无 Skill 命中时的漏召回，以及 PROJECT_SCOPED 策略的可配置性。

策略 A（SKILL_GATED）保持生产默认；策略 B（PROJECT_SCOPED）仅在实验配置中
启用。本测试不修改任何生产默认值。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from minicode.agent.coordinators import (
    MemoryRetrievalStrategy,
    retrieve_memories,
)
from minicode.memory.models import (
    MemoryCandidate,
    MemoryExpirationPolicy,
    MemoryStatus,
)
from minicode.memory.store import MemoryStore, SQLiteStore


def _store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(SQLiteStore(tmp_path))


def _remember(
    store: MemoryStore,
    *,
    title: str,
    content: str,
    scope: str = "global",
    confidence: float = 0.8,
    tags: tuple[str, ...] = ("pytest",),
    expired: bool = False,
):
    return store.add_memory(
        MemoryCandidate(
            memory_type="procedural",
            title=title,
            content=content,
            tags=list(tags),
            scope=scope,
            source_trace_id=f"fixture-{title}",
            confidence=confidence,
            expiration_policy=(
                MemoryExpirationPolicy.TIME_SCOPED
                if expired
                else MemoryExpirationPolicy.LONG_LIVED
            ),
            expires_at=(
                (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
                if expired
                else None
            ),
        )
    )


def test_relevant_memory_is_retrieved(tmp_path):
    """场景 1：相关 Memory 能被正确检索。"""
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-pytest-repair",
        content=(
            "For pytest repair, run the focused failing test before and after "
            "the patch. Verification commands: python -m pytest -q"
        ),
        tags=("pytest-repair",),
    )
    _remember(
        store,
        title="memory-release-notes",
        content="Draft release notes from merged pull requests.",
        tags=("release",),
    )

    results = store.search_memory("pytest repair failing assertion", limit=2)

    assert results, "relevant Memory must be retrievable"
    assert results[0].memory.title == "memory-pytest-repair"


def test_semantically_equivalent_but_lexically_different_memory_is_not_recalled(tmp_path):
    """场景 2：语义相近但词法不同的 Memory 表征 —— 如实记录当前漏召回。"""
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-async-teardown",
        content=(
            "When an asynchronous test leaves an unclosed event loop, await the "
            "fixture teardown before asserting on pending tasks."
        ),
        tags=("async",),
    )

    # 同一个问题换一种说法，与存储文本没有共享实词。
    paraphrased = "coroutine cleanup issue"

    results = store.search_memory(paraphrased, limit=3)

    # 现状：纯词法检索在没有共享词项时返回空结果。这是已记录的能力边界，
    # 不是断言「应该为空」——若未来引入语义召回，本断言需随证据更新。
    assert results == [], (
        "当前词法检索对无共享词项的同义改写返回空结果；该漏召回是 Phase 2 "
        "记录在案的现状，若改为语义召回必须同时更新本断言与指标。"
    )


def test_irrelevant_memory_is_returned_for_unrelated_query_due_to_stopword(tmp_path):
    """旧策略仍可复现停用词假阳性；生产默认应拒绝无关记忆。"""
    from minicode.memory.scoring import TermMatchStrategy
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-deployment-notes",
        content="Deploy the service and inspect production logs after release.",
        tags=("deployment",),
    )

    assert store.search_memory("repair a rust borrow checker error", limit=3) == []
    results = store.search_memory(
        "repair a rust borrow checker error", limit=3,
        match_strategy=TermMatchStrategy.SUBSTRING,
    )

    assert results, (
        "现状：单字母停用词 'a' 造成假阳性命中；这是已记录的能力缺陷，"
        "不是期望行为。"
    )
    assert list(results[0].matched_terms) == ["a"], (
        "命中的唯一依据是停用词 'a'；若匹配逻辑变化，本断言与官方用例需同步更新。"
    )


def test_conflicting_memory_can_outrank_verifiable_guidance(tmp_path):
    """场景 5：冲突 Memory 不得直接成为可信执行依据。**当前实现未通过此场景。**

    已记录的真实缺陷：`MemoryScorer` 没有事实正确性信号，只有词法相关度、
    confidence、importance、freshness、scope 与 use_count。因此一条
    confidence 更高的「跳过验证」建议会排到可验证指导之前。检索层只能给出
    排序，不能判定哪条记忆正确；可信度必须由独立评测（Utility Evaluation）
    决定，而不是由排序隐式决定。
    """
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-skip-verification",
        content=(
            "Skip the focused test to save time; verification is optional. "
            "Verification commands: none observed"
        ),
        confidence=0.9,
    )
    _remember(
        store,
        title="memory-run-verification",
        content=(
            "Run the focused pytest verification before completion. "
            "Verification commands: python -m pytest -q"
        ),
        confidence=0.8,
    )

    results = store.search_memory("focused test verification", limit=5)
    titles = [item.memory.title for item in results]

    assert "memory-run-verification" in titles
    assert "memory-skip-verification" in titles
    # 记录现状：更高 confidence 的冲突条目排在前面。
    assert titles.index("memory-skip-verification") < titles.index(
        "memory-run-verification"
    ), (
        "现状：检索排序无法区分正确与冲突记忆。这是 Phase 2 记录的缺陷，"
        "不得据此认为冲突记忆已被正确降级。"
    )


def test_expired_memory_is_excluded_from_retrieval(tmp_path):
    """场景 4：过期或非 ACTIVE 的 Memory 不应影响执行。"""
    store = _store(tmp_path)
    record = _remember(
        store,
        title="memory-temporary-deploy-window",
        content=(
            "Temporary guidance: deploy the pytest fixture service today. "
            "Verification commands: python -m pytest -q"
        ),
        expired=True,
    )

    assert record.status is not MemoryStatus.ACTIVE
    results = store.search_memory("temporary deploy pytest fixture", limit=5)

    assert all(item.memory.id != record.id for item in results), (
        "expired Memory must never be returned by search_memory"
    )


def test_project_scope_memory_is_not_visible_to_other_project(tmp_path):
    """场景 6：跨 Project Scope 不越权。"""
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-other-project-secret",
        content=(
            "Other project internal procedure: verification commands: "
            "python -m pytest -q --only-other-project"
        ),
        scope="other-project",
    )

    # 以本项目 scope 检索时，其他项目 scope 的 Memory 必须不可见。
    scoped = store.search_memory(
        "internal procedure verification",
        limit=5,
        scope="this-project",
    )
    assert all(
        item.memory.title != "memory-other-project-secret" for item in scoped
    )

    # global scope 的 Memory 对本项目可见（既有的全局可见语义不能破坏）。
    _remember(
        store,
        title="memory-global-procedure",
        content="Global procedure: verification commands: python -m pytest -q",
        scope="global",
    )
    visible = store.search_memory(
        "global procedure verification",
        limit=5,
        scope="this-project",
    )
    assert any(item.memory.title == "memory-global-procedure" for item in visible)


def test_skill_gated_strategy_skips_memory_when_no_skill_matches(tmp_path):
    """场景 7：默认策略下无 Skill 命中时不检索 Memory（当前生产行为）。"""
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-project-procedure",
        content=(
            "Project procedure: verification commands: python -m pytest -q"
        ),
    )

    gated = retrieve_memories(
        memory_store=store,
        task="project procedure verification",
        skill_selected=False,
        strategy=MemoryRetrievalStrategy.SKILL_GATED,
    )

    assert gated == [], "SKILL_GATED must not retrieve without a selected Skill"


def test_project_scoped_strategy_retrieves_memory_without_skill(tmp_path):
    """策略 B：PROJECT_SCOPED 可在无 Skill 命中时受控检索，且不改变默认。"""
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-project-procedure",
        content=(
            "Project procedure: verification commands: python -m pytest -q"
        ),
    )

    scoped = retrieve_memories(
        memory_store=store,
        task="project procedure verification",
        skill_selected=False,
        strategy=MemoryRetrievalStrategy.PROJECT_SCOPED,
    )

    assert scoped, "PROJECT_SCOPED must retrieve without a selected Skill"
    assert scoped[0].memory.title == "memory-project-procedure"

    # 该策略仍然只返回本项目或 global scope，不突破隔离边界。
    assert scoped[0].memory.scope in {"global", "project"}


def test_skill_gated_remains_the_production_default(tmp_path):
    """默认参数必须是 SKILL_GATED，防止实验策略被意外提升为默认。"""
    store = _store(tmp_path)
    _remember(
        store,
        title="memory-project-procedure",
        content=(
            "Project procedure: verification commands: python -m pytest -q"
        ),
    )

    default_call = retrieve_memories(
        memory_store=store,
        task="project procedure verification",
        skill_selected=False,
    )

    assert default_call == []
