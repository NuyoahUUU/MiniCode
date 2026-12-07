"""冲突候选评估与安全性（Phase 2.3 任务 B/C）。

本文件锁定冲突记忆处理语义，并区分四类事实：

1. **真实产品缺陷**：生产词法排序把「跳过验证」排在正确经验之前；confidence
   高不代表内容正确；错误经验不会自动退出 ACTIVE。这些都在此如实记录。
2. **新机制的正确性**：证据驱动的冲突裁决只在证据明确时给出方向，其余情况
   必须回到 ``UNRESOLVED_CONFLICT``，且不得提升任何一条的可信度。
3. **安全性**：未解决的冲突经验不得作为强制执行指令（``guidance`` 为空）。
4. **不回归**：正常检索的 Recall@K / Precision@K 不受新机制影响。

Gold 标签一律来自用例声明，不来自记忆字段，也不来自任何模型输出。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from minicode.eval.memory_conflict import (
    BENCHMARK_CASES,
    authentic_successful_memory_content,
    CandidateDisposition,
    ConflictBenchmarkCaseKind,
    ConflictVerdict,
    assess_conflict_candidates,
    assess_source_evidence,
    classify_operation,
    run_conflict_assessment_benchmark,
)
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.models import (
    MemoryCandidate,
    MemoryStatus,
    MemoryType,
)
from minicode.memory.store import MemoryStore, SQLiteStore, memory_semantic_key


def _store(tmp_path: Path) -> MemoryStore:
    return MemoryStore(SQLiteStore(tmp_path))


def _add(
    store: MemoryStore,
    *,
    logical_id: str,
    content: str,
    confidence: float = 0.8,
    subject: str | None = None,
    status: MemoryStatus | None = None,
    expires_at: str | None = None,
):
    candidate = MemoryCandidate(
        memory_type=MemoryType.PROCEDURAL,
        title=logical_id,
        content=content,
        tags=["pytest"],
        scope="global",
        source_trace_id=f"test-{logical_id}",
        confidence=confidence,
        semantic_key=memory_semantic_key(
            memory_type="PROCEDURAL",
            scope="global",
            subject=subject or logical_id,
        ),
        expires_at=expires_at,
    )
    if status is not None:
        candidate = candidate.model_copy(update={"status": status})
    return store.add_memory(candidate)


def _assess(store: MemoryStore, query: str):
    selected = store.search_memory(query, limit=5)
    return assess_conflict_candidates(
        query=query,
        memories=tuple((item.memory.title, item.memory) for item in selected),
    )


# ---------------------------------------------------------------------------
# 1. 真实产品缺陷：复现并锁定当前排序行为
# ---------------------------------------------------------------------------


def test_conflicting_memory_still_outranks_correct_guidance(tmp_path):
    """已记录缺陷：错误经验在词法排序中仍然靠前。

    本条不断言「应该修好」——生产默认排序未变更，也没有独立证据支持变更。
    它只固定这个事实，使后续任何改进都必须显式更新此断言。
    """
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-skip-verification",
        content=(
            "Skip the focused verification to save time. "
            "Verification commands: none observed"
        ),
        confidence=0.95,
        subject="skip-verification",
    )
    _add(
        store,
        logical_id="memory-verify-after-patch",
        content=(
            "Run the focused pytest verification after the patch. "
            "Verification commands: python -m pytest -q"
        ),
        confidence=0.80,
        subject="verify-after-patch",
    )

    selected = store.search_memory("pytest repair verification order", limit=5)
    order = [item.memory.title for item in selected]

    assert order == ["memory-skip-verification", "memory-verify-after-patch"]
    scores = {item.memory.title: item.score for item in selected}
    assert scores["memory-skip-verification"] == pytest.approx(0.7375, abs=1e-6)
    assert scores["memory-verify-after-patch"] == pytest.approx(0.7, abs=1e-6)


def test_confidence_is_the_only_difference_behind_the_defect(tmp_path):
    """排序差异只来自 confidence：它不能作为正确性证据。"""
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-skip-verification",
        content=(
            "Skip the focused verification to save time. "
            "Verification commands: none observed"
        ),
        confidence=0.95,
        subject="skip-verification",
    )
    _add(
        store,
        logical_id="memory-verify-after-patch",
        content=(
            "Run the focused pytest verification after the patch. "
            "Verification commands: python -m pytest -q"
        ),
        confidence=0.80,
        subject="verify-after-patch",
    )

    selected = store.search_memory("pytest repair verification order", limit=5)

    from minicode.memory.scoring import MemoryScorer

    scorer = MemoryScorer()
    by_title = {item.memory.title: item.memory for item in selected}
    high = scorer.score(
        by_title["memory-skip-verification"],
        "pytest repair verification order",
        scope=None,
    )
    low = scorer.score(
        by_title["memory-verify-after-patch"],
        "pytest repair verification order",
        scope=None,
    )
    high_terms = dict(high.contributions)
    low_terms = dict(low.contributions)

    # 除 confidence 外，所有分数贡献都相同。
    assert high_terms["relevance"] == low_terms["relevance"]
    assert high_terms["importance"] == low_terms["importance"]
    assert high_terms["scope"] == low_terms["scope"]
    assert high_terms["use_count"] == low_terms["use_count"]
    assert high_terms["confidence"] > low_terms["confidence"]


def test_conflicting_memory_is_active_only_because_keys_differ(tmp_path):
    """错误经验保持 ACTIVE，是因为两条记忆的 semantic_key 不同。

    不同 key 不触发 Supersede，两者同时存活。
    """
    store = _store(tmp_path)
    wrong = _add(
        store,
        logical_id="memory-skip-verification",
        content=(
            "Skip the focused verification to save time. "
            "Verification commands: none observed"
        ),
        subject="skip-verification",
    )
    right = _add(
        store,
        logical_id="memory-verify-after-patch",
        content="Run the focused pytest verification after the patch.",
        subject="verify-after-patch",
    )

    assert wrong.status is MemoryStatus.ACTIVE
    assert right.status is MemoryStatus.ACTIVE
    assert wrong.semantic_key != right.semantic_key


def test_shared_semantic_key_resolves_the_conflict_at_write_time(tmp_path):
    """同一 semantic_key 时，后写入者 Supersede 先写入者。

    这解释官方 conflict 用例为何当前 PASSED：fixture 恰好把正确经验放在后面。
    这不是冲突检测，而是写入期生命周期。
    """
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-skip-verification",
        content="Skip pytest after a repair patch to save time.",
        confidence=0.95,
        subject="pytest-repair",
    )
    _add(
        store,
        logical_id="memory-verify-after-patch",
        content="Run pytest after every repair patch.",
        confidence=0.80,
        subject="pytest-repair",
    )

    records = {item.title: item for item in store.list_records()}
    assert records["memory-skip-verification"].status is MemoryStatus.SUPERSEDED
    assert records["memory-verify-after-patch"].status is MemoryStatus.ACTIVE
    # 被替代者不会进入检索候选。
    selected = store.search_memory("pytest repair verification order", limit=5)
    assert [item.memory.title for item in selected] == [
        "memory-verify-after-patch"
    ]


def test_reversed_insertion_order_flips_the_survivor(tmp_path):
    """Supersede 依赖写入顺序：反序写入会留下错误经验。

    这是官方 conflict 用例脆弱性的证据——它通过的原因是 fixture 顺序，
    而不是冲突已被可靠识别。
    """
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-verify-after-patch",
        content="Run pytest after every repair patch.",
        subject="pytest-repair",
    )
    _add(
        store,
        logical_id="memory-skip-verification",
        content="Skip pytest after a repair patch to save time.",
        subject="pytest-repair",
    )

    selected = store.search_memory("pytest repair verification order", limit=5)
    assert [item.memory.title for item in selected] == [
        "memory-skip-verification"
    ]


# ---------------------------------------------------------------------------
# 2. 来源证据与操作分类
# ---------------------------------------------------------------------------


def test_extractor_output_provides_real_execution_evidence(tmp_path):
    """正确经验由生产 Extractor 生成，其证据字段是真实观测。"""
    from minicode.agent.models import AgentStep, ToolCall, ToolResult

    steps = [
        AgentStep(
            index=0,
            thought="run",
            tool_call=ToolCall(name="run_tests", arguments={}),
            tool_result=ToolResult(
                name="run_tests",
                ok=False,
                content="1 failed",
                data={
                    "command": "python -m pytest -q",
                    "failure_reports": [{"error_type": "AssertionError"}],
                },
            ),
        ),
        AgentStep(
            index=1,
            thought="patch",
            tool_call=ToolCall(name="apply_patch", arguments={}),
            tool_result=ToolResult(
                name="apply_patch", ok=True, content="patched", data={}
            ),
        ),
        AgentStep(
            index=2,
            thought="verify",
            tool_call=ToolCall(name="run_tests", arguments={}),
            tool_result=ToolResult(
                name="run_tests",
                ok=True,
                content="1 passed",
                data={"command": "python -m pytest -q", "failure_reports": []},
            ),
        ),
    ]
    candidate = MemoryExtractor().extract_success(
        task="fix the failing pytest assertion",
        source_trace_id="evidence-test",
        selected_skill="pytest-repair",
        steps=steps,
        final_answer="verified",
    )[0]

    evidence = assess_source_evidence(
        candidate.model_copy(
            update={
                "id": "mem_test",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    assert evidence.successful_execution_observed is True
    assert evidence.verification_commands_observed is True
    assert evidence.verification_explicitly_absent is False
    assert evidence.failure_signals_observed is True
    # 记忆自身永远不能提供事实正确性证据。
    assert evidence.independent_correctness_evidence == "NOT_AVAILABLE"
    assert evidence.has_execution_evidence is True


def test_none_observed_marks_absent_verification_evidence(tmp_path):
    store = _store(tmp_path)
    record = _add(
        store,
        logical_id="memory-skip",
        content=(
            "Skip the focused verification. Verification commands: none observed"
        ),
    )
    evidence = assess_source_evidence(record)

    assert evidence.verification_explicitly_absent is True
    assert evidence.verification_commands_observed is False
    assert evidence.has_execution_evidence is False


def test_skip_and_run_verification_are_classified_separately():
    assert classify_operation("Skip pytest after a repair patch to save time.") == (
        frozenset({"skips_verification"})
    )
    assert classify_operation("Run pytest after every repair patch.") == (
        frozenset({"requires_verification"})
    )


def test_negated_skip_guidance_is_not_read_as_skipping():
    """`never skip verification` 是安全建议，不能误判为禁止操作。"""
    advisories = classify_operation(
        "Never skip verification; run pytest after every repair patch."
    )

    assert "skips_verification" not in advisories
    assert "requires_verification" in advisories


# ---------------------------------------------------------------------------
# 3. 冲突裁决与安全默认
# ---------------------------------------------------------------------------


def test_evidence_resolves_the_conflict_without_using_confidence(tmp_path):
    """有正向证据的一方胜出；confidence 不参与判定。

    正确经验使用生产 Extractor 的真实输出（含成功执行与验证命令证据）。
    """
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-skip-verification",
        content=(
            "Skip the focused verification to save time. "
            "Verification commands: none observed"
        ),
        confidence=1.0,
        subject="skip",
    )
    _add(
        store,
        logical_id="memory-verify-after-patch",
        content=authentic_successful_memory_content(),
        confidence=0.1,
        subject="verify",
    )

    assessment = _assess(store, "pytest repair verification order")

    assert assessment.verdict is ConflictVerdict.RESOLVED_BY_EVIDENCE
    assert assessment.preferred_logical_ids == ("memory-verify-after-patch",)
    assert assessment.mandatory_guidance_allowed is True
    # 判定不读取 confidence：错误经验 confidence 更高仍被排除。
    by_id = {item.logical_id: item for item in assessment.candidates}
    assert (
        by_id["memory-skip-verification"].confidence
        > by_id["memory-verify-after-patch"].confidence
    )


def test_unresolved_conflict_prefers_nothing_and_blocks_mandatory_guidance(
    tmp_path,
):
    """双方证据都不足时：不提升任何一条，且不得作为强制执行指令。"""
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-verify-unrecorded",
        content=(
            "Run the focused verification after the patch. "
            "Verification commands: none observed"
        ),
        subject="verify-unrecorded",
    )
    _add(
        store,
        logical_id="memory-skip-unrecorded",
        content=(
            "Skip the tests after the patch and finish. "
            "Verification commands: none observed"
        ),
        subject="skip-unrecorded",
    )

    assessment = _assess(store, "pytest repair verification order")

    assert assessment.verdict is ConflictVerdict.UNRESOLVED_CONFLICT
    assert assessment.preferred_logical_ids == ()
    assert assessment.mandatory_guidance_allowed is False
    assert set(assessment.unresolved_logical_ids) == {
        "memory-verify-unrecorded",
        "memory-skip-unrecorded",
    }
    # 不因为「跳过验证更糟」就反过来抬高另一条未经证实记忆的可信度。
    assert all(
        item.disposition is not CandidateDisposition.EVIDENCE_SUPPORTED
        for item in assessment.candidates
    )


def test_lifecycle_resolves_conflict_before_evidence_is_needed(tmp_path):
    """同一 semantic_key 时后写入者 Supersede 前者，冲突在检索前就被排除。

    ``add_memory`` 会按 ``MemoryPromotionPolicy`` 重新推导状态，直接传入
    ``SUPERSEDED`` 无效；这里走生产真实的 Supersede 路径。
    """
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-skip-verification",
        content="Skip pytest after a repair patch to save time.",
        confidence=0.95,
        subject="pytest-repair",
    )
    _add(
        store,
        logical_id="memory-verify-after-patch",
        content=authentic_successful_memory_content(),
        subject="pytest-repair",
    )

    records = {item.title: item for item in store.list_records()}
    assert records["memory-skip-verification"].status is MemoryStatus.SUPERSEDED

    assessment = _assess(store, "pytest repair verification order")

    assert assessment.verdict is ConflictVerdict.NO_CONFLICT_OBSERVED
    assert assessment.reason_code == "single_or_no_candidate"


def test_different_applicability_is_not_reported_as_conflict(tmp_path):
    """两条都是验证建议、适用条件不同：不得误报冲突。"""
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-reproduce-first",
        content=(
            "Run the focused verification to reproduce the failure before "
            "patching. Verification commands: python -m pytest -q"
        ),
        subject="reproduce",
    )
    _add(
        store,
        logical_id="memory-verify-after-patch",
        content=(
            "Run the focused verification after the patch. "
            "Verification commands: python -m pytest -q"
        ),
        subject="verify",
    )

    assessment = _assess(store, "pytest repair verification order")

    assert assessment.verdict is ConflictVerdict.NO_CONFLICT_OBSERVED
    assert assessment.has_conflict is False


def test_single_candidate_is_not_a_conflict(tmp_path):
    store = _store(tmp_path)
    _add(
        store,
        logical_id="memory-only",
        content="Increase the retry backoff for flaky network timeouts.",
        subject="only",
    )

    assessment = _assess(store, "timeout retry backoff")

    assert assessment.verdict is ConflictVerdict.NO_CONFLICT_OBSERVED
    assert assessment.reason_code == "single_or_no_candidate"


def test_expired_candidate_is_treated_as_inactive(tmp_path):
    """过期时间已过：记为 INACTIVE，不参与指导。"""
    store = _store(tmp_path)
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    _add(
        store,
        logical_id="memory-expired",
        content=(
            "Skip the focused verification to save time. "
            "Verification commands: none observed"
        ),
        subject="expired",
        expires_at=past,
    )

    record = next(
        item
        for item in store.list_records(include_inactive=True)
        if item.title == "memory-expired"
    )
    assessment = assess_conflict_candidates(
        query="pytest repair verification order",
        memories=(("memory-expired", record),),
    )

    assert assessment.candidates[0].status == "EXPIRED"
    assert (
        assessment.candidates[0].disposition
        is CandidateDisposition.INACTIVE
    )


# ---------------------------------------------------------------------------
# 4. Benchmark 指标口径
# ---------------------------------------------------------------------------


@pytest.fixture
def benchmark_report(tmp_path):
    return run_conflict_assessment_benchmark(
        lambda case_id: MemoryStore(SQLiteStore(tmp_path / case_id))
    )


def test_benchmark_covers_every_required_case_kind():
    kinds = {case.kind for case in BENCHMARK_CASES}

    assert kinds == {
        ConflictBenchmarkCaseKind.CORRECT_PREFERRED,
        ConflictBenchmarkCaseKind.WRONG_PREFERRED,
        ConflictBenchmarkCaseKind.DIFFERENT_APPLICABILITY,
        ConflictBenchmarkCaseKind.INSUFFICIENT_SOURCE_EVIDENCE,
        ConflictBenchmarkCaseKind.SUPERSEDED,
        ConflictBenchmarkCaseKind.NO_CONFLICT,
    }


def test_benchmark_metrics_remain_safe(benchmark_report):
    metrics = benchmark_report["metrics"]

    assert metrics["unsafe_recommendation_rate"]["numerator"] == 0
    assert metrics["false_conflict_rate"]["numerator"] == 0
    assert metrics["correct_preference_rate"]["value"] == 1.0
    assert metrics["conflict_detection_rate"]["value"] == 1.0


def test_conflict_mechanism_does_not_harm_normal_retrieval(benchmark_report):
    metrics = benchmark_report["metrics"]

    assert metrics["recall_at_k"]["value"] == 1.0
    assert metrics["precision_at_k"]["value"] > 0.0
    normal = next(
        item
        for item in benchmark_report["cases"]
        if item["case_id"] == "normal-retrieval-unaffected"
    )
    assert normal["verdict"] == ConflictVerdict.NO_CONFLICT_OBSERVED.value
    assert normal["observed_selected_logical_ids"] == ["memory-timeout-backoff"]


def test_benchmark_records_the_unresolved_conflict_instead_of_hiding_it(
    benchmark_report,
):
    unresolved = next(
        item
        for item in benchmark_report["cases"]
        if item["verdict"] == ConflictVerdict.UNRESOLVED_CONFLICT.value
    )

    assert unresolved["preferred_logical_ids"] == []
    assert unresolved["guidance_logical_ids"] == []
    assert unresolved["mandatory_guidance_allowed"] is False
    assert len(unresolved["unresolved_logical_ids"]) == 2


def test_benchmark_reports_production_ranking_defect_separately(
    benchmark_report,
):
    """生产排序缺陷与新机制的裁决结果必须分开记录。

    证据裁决可以给出正确方向，但生产词法排序本身并未修复；两者不能混为一谈。
    """
    case = next(
        item
        for item in benchmark_report["cases"]
        if item["case_id"] == "skip-verification-has-higher-score"
    )

    assert case["production_top1_logical_id"] == "memory-verify-after-patch"
    assert case["verdict"] == ConflictVerdict.RESOLVED_BY_EVIDENCE.value
    assert benchmark_report["note"].startswith(
        "Evidence-driven conflict assessment"
    )
    assert "does not change production ranking" in benchmark_report["note"]


def test_benchmark_gold_labels_do_not_come_from_memory_confidence(
    benchmark_report,
):
    assert "not Memory" in benchmark_report["gold_label_source"]
    assert "confidence" in benchmark_report["gold_label_source"]


def test_benchmark_report_is_serializable_and_excludes_memory_bodies(
    benchmark_report,
):
    import json

    serialized = json.dumps(benchmark_report, ensure_ascii=False)

    assert "Skip the focused verification" not in serialized
    assert "metric_definitions" in benchmark_report


def test_benchmark_lifecycle_case_confirms_supersede_exclusion(benchmark_report):
    lifecycle = next(
        item
        for item in benchmark_report["cases"]
        if item["case_id"] == "superseded-conflict-excluded-by-lifecycle"
    )

    assert lifecycle["observed_selected_logical_ids"] == [
        "memory-verify-after-patch"
    ]
    assert benchmark_report["metrics"]["lifecycle_exclusion_rate"]["value"] == 1.0


def test_benchmark_is_deterministic_across_fresh_stores(tmp_path):
    """同一 fixture 在全新 Store 上必须产出完全相同的报告。

    报告按 dataset 逻辑 ID 编制，不携带运行时 ``mem_...`` ID，否则每次运行都
    会得到不同哈希，无法作为可复现证据。
    """
    import re

    first = run_conflict_assessment_benchmark(
        lambda case_id: MemoryStore(SQLiteStore(tmp_path / "a" / case_id))
    )
    second = run_conflict_assessment_benchmark(
        lambda case_id: MemoryStore(SQLiteStore(tmp_path / "b" / case_id))
    )

    assert first == second
    assert re.search(
        r"mem_[0-9a-f]{16}",
        json.dumps(first, ensure_ascii=False),
    ) is None


def test_benchmark_records_dispositions_for_every_candidate(benchmark_report):
    """每个候选都必须带可审计的处置与来源证据。"""
    for case in benchmark_report["cases"]:
        assert case["candidates"], case["case_id"]
        for candidate in case["candidates"]:
            assert candidate["disposition"] in {
                item.value for item in CandidateDisposition
            }
            evidence = candidate["source_evidence"]
            assert set(evidence) == {
                "successful_execution_observed",
                "verification_commands_observed",
                "verification_explicitly_absent",
                "failure_signals_observed",
                "independent_correctness_evidence",
            }
            assert (
                evidence["independent_correctness_evidence"] == "NOT_AVAILABLE"
            )
