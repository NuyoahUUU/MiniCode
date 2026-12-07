"""Memory 注入追踪（RETRIEVED / SELECTED / INJECTED / TRUNCATED / NOT_INJECTED）。

本组测试锁定「检索成功」与「实际注入」之间的差异可被观测。设计约束：

* 五个状态必须互斥且穷尽一次检索结果的去向；
* TRUNCATED（因 Context Budget 被裁剪）与 NOT_INJECTED（未进入模型请求）
  必须可区分，因为它们对应不同的修复方向；
* 统计口径不得把 selected 数量当作 injected 数量；
* 追踪只记录 Memory ID 与计数，不把敏感记忆正文写入日志。
"""

from __future__ import annotations

from pathlib import Path

from minicode.context.budget import ContextBudgeter
from minicode.context.models import ModelRole
from minicode.context.prompt_builder import PromptBuilder
from minicode.context.resolver import ContextResolver
from minicode.eval.memory_adapters import trace_memory_injection
from minicode.memory.store import MemoryStore, SQLiteStore


def _store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(SQLiteStore(tmp_path))


def _seed(store: MemoryStore, entries: tuple[tuple[str, str], ...]) -> dict[str, str]:
    runtime_to_logical: dict[str, str] = {}
    for logical_id, text in entries:
        record = store.add_memory(
            __import__(
                "minicode.memory.models", fromlist=["MemoryCandidate"]
            ).MemoryCandidate(
                memory_type="procedural",
                title=logical_id,
                content=text,
                tags=["pytest"],
                source_trace_id=f"fixture-{logical_id}",
                confidence=0.8,
            )
        )
        runtime_to_logical[record.id] = logical_id
    return runtime_to_logical


def test_trace_distinguishes_selected_from_injected(tmp_path):
    """被 Budgeter 接受不等于进入模型请求，两者必须分别记录。"""
    store = _store(tmp_path)
    mapping = _seed(
        store,
        (
            ("memory-a", "Run the focused pytest verification before completion."),
            ("memory-b", "Run the focused pytest verification after the patch."),
        ),
    )
    selected = store.search_memory("focused pytest verification", limit=5)
    assert selected, "fixture must produce at least one retrieval hit"

    memories = [item.memory.model_dump(mode="json") for item in selected]
    candidates = ContextResolver().resolve(
        task="fix the failing test",
        workspace=tmp_path,
        base_system_prompt="MiniCode deterministic Memory trace test.",
        memories=memories,
        output_reserve_tokens=64,
    )
    resolved = ContextBudgeter(max_tokens=4_000).resolve(candidates)
    request = PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)

    trace = trace_memory_injection(
        selected_logical_ids=tuple(
            mapping[item.memory.id] for item in selected
        ),
        memories=memories,
        resolved=resolved,
        model_request=request,
        runtime_to_logical=mapping,
    )

    assert trace.selected_logical_ids, "fixture must select at least one Memory"
    assert trace.injected_logical_ids, "a small Memory must reach the model request"
    assert not trace.truncated_logical_ids
    assert not trace.not_injected_logical_ids
    # 每个被选中的 Memory 必须恰好落入一个去向状态。
    assert set(trace.selected_logical_ids) == (
        set(trace.injected_logical_ids)
        | set(trace.truncated_logical_ids)
        | set(trace.not_injected_logical_ids)
    )


def test_trace_reports_truncated_memory_when_budget_cuts_the_section(tmp_path):
    """MEMORY section 被部分裁剪时，必须标记为 TRUNCATED 而非 NOT_INJECTED。

    生产路径当前不给 MEMORY section 设置 ``minimum_reserve_tokens``，因此真实
    运行只会整体丢弃该 section（见
    ``test_trace_reports_not_injected_when_memory_section_is_dropped``）。本测试
    构造一个带 ``budget_truncated`` 标记的 MEMORY section，锁定观测层对该状态
    的分类能力，使未来任何支持部分截断的变更都能被同一断言覆盖。
    """
    from dataclasses import replace as _replace

    store = _store(tmp_path)
    mapping = _seed(
        store,
        (("memory-long", "Verification guidance. " * 400),),
    )
    selected = store.search_memory("verification guidance", limit=5)
    assert selected

    memories = [item.memory.model_dump(mode="json") for item in selected]
    candidates = ContextResolver().resolve(
        task="fix the failing test",
        workspace=tmp_path,
        base_system_prompt="MiniCode deterministic Memory trace test.",
        memories=memories,
        output_reserve_tokens=64,
    )
    resolved = ContextBudgeter(max_tokens=4_000).resolve(candidates)
    truncated_section = next(
        item for item in resolved.sections if item.type.value == "memory"
    )
    # 模拟 Budgeter 的部分截断结果：section 保留，但内容被裁剪。
    clipped = truncated_section.model_copy(
        update={
            "content": truncated_section.content[:200]
            + "\n[context section budget-truncated]",
            "provenance": {**truncated_section.provenance, "budget_truncated": True},
        }
    )
    resolved = resolved.model_copy(
        update={
            "sections": [
                clipped if item.type.value == "memory" else item
                for item in resolved.sections
            ]
        }
    )
    request = PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)

    trace = trace_memory_injection(
        selected_logical_ids=tuple(mapping[item.memory.id] for item in selected),
        memories=memories,
        resolved=resolved,
        model_request=request,
        runtime_to_logical=mapping,
    )

    assert trace.memory_section_truncated is True
    assert trace.memory_section_dropped is False
    assert "memory-long" in trace.truncated_logical_ids
    assert "memory-long" not in trace.injected_logical_ids
    # 截断的 Memory 不能因为 section 仍在就被计为已注入。
    assert trace.selected_logical_ids and trace.injected_logical_ids == ()
    assert trace.not_injected_logical_ids == ()


def test_trace_reports_not_injected_when_memory_section_is_dropped(tmp_path):
    """MEMORY section 被整体丢弃时，必须标记为 NOT_INJECTED 而非 TRUNCATED。"""
    store = _store(tmp_path)
    mapping = _seed(
        store,
        (("memory-huge", "Verification guidance. " * 4_000),),
    )
    selected = store.search_memory("verification guidance", limit=5)
    assert selected

    memories = [item.memory.model_dump(mode="json") for item in selected]
    candidates = ContextResolver().resolve(
        task="fix the failing test",
        workspace=tmp_path,
        base_system_prompt="MiniCode deterministic Memory trace test.",
        memories=memories,
        output_reserve_tokens=64,
    )
    resolved = ContextBudgeter(max_tokens=300).resolve(candidates)
    request = PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)

    trace = trace_memory_injection(
        selected_logical_ids=tuple(mapping[item.memory.id] for item in selected),
        memories=memories,
        resolved=resolved,
        model_request=request,
        runtime_to_logical=mapping,
    )

    assert "memory-huge" in trace.not_injected_logical_ids
    assert trace.injected_logical_ids == ()
    assert trace.truncated_logical_ids == ()


def test_trace_never_exposes_memory_bodies(tmp_path):
    """追踪结果只含 ID 与计数，不复制记忆正文。

    正文取自一个真实可晋升的 Procedural Memory；断言序列化结果不包含正文
    片段，因为注入追踪可能出现在报告与日志中。
    """
    store = _store(tmp_path)
    body = "Always run the focused pytest verification before completion."
    mapping = _seed(store, (("memory-verify-step", body),))
    selected = store.search_memory("focused pytest verification", limit=5)
    assert selected, "fixture Memory must be retrievable when ACTIVE"

    memories = [item.memory.model_dump(mode="json") for item in selected]
    candidates = ContextResolver().resolve(
        task="fix the failing test",
        workspace=tmp_path,
        base_system_prompt="MiniCode deterministic Memory trace test.",
        memories=memories,
        output_reserve_tokens=64,
    )
    resolved = ContextBudgeter(max_tokens=4_000).resolve(candidates)
    request = PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)

    trace = trace_memory_injection(
        selected_logical_ids=tuple(mapping[item.memory.id] for item in selected),
        memories=memories,
        resolved=resolved,
        model_request=request,
        runtime_to_logical=mapping,
    )

    import json

    serialized = json.dumps(trace.as_record())
    assert "memory-verify-step" in serialized
    assert body not in serialized

def test_rejected_sensitive_memory_never_enters_retrieval(tmp_path):
    """敏感记忆在写入阶段即被拒绝，因此不可能进入注入追踪。"""
    store = _store(tmp_path)
    record = store.add_memory(
        __import__(
            "minicode.memory.models", fromlist=["MemoryCandidate"]
        ).MemoryCandidate(
            memory_type="procedural",
            title="memory-credential-note",
            content="Verification note token=sk-process-secret-value",
            tags=["pytest"],
            source_trace_id="fixture-credential",
            confidence=0.9,
        )
    )

    assert record.status.value == "REJECTED"
    assert store.search_memory("verification note", limit=5) == []

