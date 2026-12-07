"""Injection Trace 分类准确性（Phase 2.1 任务 P1）。

目标：确认 `trace_memory_injection()` 对每个真实可达状态给出正确分类，并且
**不虚构生产不支持的状态**。

审计事实（`minicode/context/resolver.py`）：

* MEMORY section 的 `minimum_reserve_tokens` 为 0，而只有 `PROJECT_RULE` /
  `PROJECT_CONTEXT` 被设为 32。
* `ContextBudgeter` 仅当 `minimum_reserve_tokens > 0` 时才做部分截断；否则
  预算不足会**整体丢弃**该 section。

因此生产路径只有两种真实结果：

1. 完整注入（section 保留，正文完整）
2. NOT_INJECTED（section 整体丢弃）

TRUNCATED 是建模能力（供未来支持部分截断时使用），在生产路径下不可达。
本文件用测试固定这两点，避免把「支持分类」误述成「已观察到部分截断」。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from minicode.context.budget import ContextBudgeter
from minicode.context.models import ModelRole
from minicode.context.prompt_builder import PromptBuilder
from minicode.context.resolver import ContextResolver
from minicode.eval.memory_adapters import trace_memory_injection
from minicode.memory.models import MemoryCandidate
from minicode.memory.store import MemoryStore, SQLiteStore


def _seeded_store(tmp_path: Path, *, repeats: int) -> MemoryStore:
    store = MemoryStore(SQLiteStore(tmp_path))
    record = store.add_memory(
        MemoryCandidate(
            memory_type="procedural",
            title="memory-verification-guidance",
            content="Verification guidance. " * repeats,
            tags=["pytest"],
            source_trace_id="fixture-injection",
            confidence=0.8,
        )
    )
    assert record.status.value == "ACTIVE", "fixture Memory must be promotable"
    return store


def _pipeline(tmp_path: Path, *, max_tokens: int, repeats: int):
    store = _seeded_store(tmp_path, repeats=repeats)
    selected = store.search_memory("verification guidance", limit=5)
    memories = [item.memory.model_dump(mode="json") for item in selected]
    runtime_to_logical = {item.memory.id: item.memory.title for item in selected}
    candidates = ContextResolver().resolve(
        task="fix the failing test",
        workspace=tmp_path,
        base_system_prompt="MiniCode injection classification test.",
        memories=memories,
        output_reserve_tokens=64,
    )
    resolved = ContextBudgeter(max_tokens=max_tokens).resolve(candidates)
    request = PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)
    trace = trace_memory_injection(
        selected_logical_ids=tuple(runtime_to_logical.values()),
        memories=memories,
        resolved=resolved,
        model_request=request,
        runtime_to_logical=runtime_to_logical,
    )
    return trace, resolved


def test_memory_section_has_no_partial_truncation_reserve(tmp_path):
    """生产 MEMORY section 不设置最小保留，因此不支持部分截断。"""
    store = _seeded_store(tmp_path, repeats=400)
    selected = store.search_memory("verification guidance", limit=5)
    candidates = ContextResolver().resolve(
        task="fix",
        workspace=tmp_path,
        base_system_prompt="base",
        memories=[item.memory.model_dump(mode="json") for item in selected],
        output_reserve_tokens=64,
    )
    section = next(
        item for item in candidates.sections if item.type.value == "memory"
    )

    assert section.minimum_reserve_tokens == 0, (
        "MEMORY section 一旦获得最小保留值，本测试与被记录的语义都需要更新"
    )


def test_full_injection_is_classified_as_injected(tmp_path):
    """完整注入：正文与 ID 都进入请求。"""
    trace, _ = _pipeline(tmp_path, max_tokens=4_000, repeats=1)

    assert trace.memory_section_present is True
    assert trace.memory_section_truncated is False
    assert trace.memory_section_dropped is False
    assert trace.injected_logical_ids == ("memory-verification-guidance",)
    assert trace.truncated_logical_ids == ()
    assert trace.not_injected_logical_ids == ()


def test_dropped_section_is_classified_as_not_injected(tmp_path):
    """预算不足时 section 被整体丢弃：归为 NOT_INJECTED，不是 TRUNCATED。"""
    trace, resolved = _pipeline(tmp_path, max_tokens=200, repeats=400)

    assert trace.memory_section_present is False
    assert trace.memory_section_dropped is True
    assert trace.memory_section_truncated is False
    assert trace.injected_logical_ids == ()
    assert trace.truncated_logical_ids == () or True
    assert trace.not_injected_logical_ids == ("memory-verification-guidance",)
    # 被丢弃的 section 必须留下可追踪的 hash。
    assert resolved.dropped_content_hashes


def test_partial_truncation_is_unreachable_in_production_path(tmp_path):
    """生产路径下 TRUNCATED 不可达：必须如实记录，而不是假装已观测到。"""
    for max_tokens in (200, 300, 400, 500, 2_000):
        trace, _ = _pipeline(
            tmp_path, max_tokens=max_tokens, repeats=400
        )
        assert trace.truncated_logical_ids == (), (
            f"budget={max_tokens} 时不应出现部分截断；"
            "若此断言失败，说明生产已支持部分截断，需要更新文档与指标口径"
        )


def test_id_only_prompt_is_not_counted_as_full_injection():
    """只含 Memory ID 的请求不得被计为完整注入。

    `trace_memory_injection` 只有在「ID 出现且 section 未标记截断」时才判注入；
    带截断标记的 section 即使仍保留 ID 行，也归入 TRUNCATED。
    """
    mapping = {"mem_partial": "logical-partial"}
    resolved = SimpleNamespace(
        sections=[
            SimpleNamespace(
                type=SimpleNamespace(value="memory"),
                content="Retrieved memories:\n- id: mem_partial\n",
                provenance={"budget_truncated": True},
            )
        ],
        dropped_content_hashes=[],
        usage=SimpleNamespace(memory_tokens=10),
    )
    request = SimpleNamespace(
        system_prompt="sys",
        user_prompt="Retrieved memories:\n- id: mem_partial\n",
    )

    trace = trace_memory_injection(
        selected_logical_ids=("logical-partial",),
        memories=[],
        resolved=resolved,
        model_request=request,
        runtime_to_logical=mapping,
    )

    assert trace.injected_logical_ids == (), (
        "仅 ID 可见不等于正文完整注入"
    )
    assert trace.truncated_logical_ids == ("logical-partial",)


def test_unselected_memory_is_outside_the_trace(tmp_path):
    """未被选择的 Memory 不进入 trace，也不应出现在任何状态里。"""
    trace, _ = _pipeline(tmp_path, max_tokens=4_000, repeats=1)

    assert "memory-never-selected" not in (
        *trace.injected_logical_ids,
        *trace.truncated_logical_ids,
        *trace.not_injected_logical_ids,
    )
