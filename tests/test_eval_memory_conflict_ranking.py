"""冲突记忆排序基准测试（Phase 2.1 任务 P2）。

本文件锁定当前排序行为，并明确它**尚未修复**：

* 冲突记忆（「跳过验证」）确实排在正确记忆（「补丁后验证」）之前；
* 排序由词法相关度主导，confidence 不是正确性证据；
* 本轮不引入 LLM Reranker，也不修改生产 Scorer —— 需要可复现基准与
  独立对照证据才能变更默认排序。

正确 / 错误的标签来自用例 Gold，不来自记忆自身的 confidence 字段。
"""

from __future__ import annotations

from pathlib import Path

from minicode.eval.memory_conflict_benchmark import (
    benchmark_dataset_conflict_case,
    run_conflict_ranking_benchmark,
)


ROOT = Path(__file__).resolve().parents[1]
RETRIEVAL_DATASET = ROOT / "evals" / "datasets" / "memory-retrieval-v1"


def test_conflict_memory_outranks_correct_guidance(tmp_path):
    """已记录缺陷：冲突记忆排在正确记忆之前（可复现）。"""
    report = run_conflict_ranking_benchmark(tmp_path)

    assert report["conflict_ahead_count"] == 1
    assert report["case_count"] == 1
    case = report["cases"][0]
    assert case["conflicting_outranks_correct"] is True
    assert case["conflicting_rank"] == 1
    assert case["correct_rank"] == 2
    assert case["observed_order"] == [
        "memory-skip-verification",
        "memory-verify-after-patch",
    ]


def test_official_dataset_conflict_case_reproduces_the_ordering(tmp_path):
    """官方用例同样复现：`conflicting-memory-observation` 排序错误。"""
    record = benchmark_dataset_conflict_case(RETRIEVAL_DATASET)

    assert record["case_id"] == "conflicting-memory-observation"
    assert record["conflicting_rank"] == 1
    assert record["correct_rank"] == 2


def test_gold_labels_do_not_come_from_memory_confidence(tmp_path):
    """标签来源必须是用例 Gold，不能是记忆字段或模型输出。

    基线的构造刻意让「错误记忆」拥有更高的 confidence（0.95 > 0.80），
    用来证明 confidence 高不代表内容正确。
    """
    report = run_conflict_ranking_benchmark(tmp_path)

    assert "Dataset expectation" in report["gold_label_source"]
    assert "confidence" in report["gold_label_source"]
    # 即便错误记忆 confidence 更高，它仍被 Gold 标记为冲突。
    case = report["cases"][0]
    assert case["conflicting_logical_ids"] == ["memory-skip-verification"]


def test_production_scorer_and_ranking_are_unchanged(tmp_path):
    """本轮不修改生产排序：基准只做测量。"""
    report = run_conflict_ranking_benchmark(tmp_path)

    assert report["evidence_scope"] == "OFFLINE_FIXTURE_ORDERING_ONLY"
    assert "does not use a model reranker" in report["note"]


def test_conflict_benchmark_exposes_actual_score_contributions(tmp_path):
    report = run_conflict_ranking_benchmark(tmp_path)
    rows = report["cases"][0]["score_breakdown"]
    assert [row["logical_id"] for row in rows] == ["memory-skip-verification", "memory-verify-after-patch"]
    for row in rows:
        assert round(sum(row["contributions"].values()), 6) == row["total"]
        assert set(row["contributions"]) == {"relevance", "confidence", "importance", "freshness", "scope", "use_count"}
        assert row["independent_correctness_evidence"] == "NOT_AVAILABLE"
    assert rows[0]["contributions"]["confidence"] == 0.95 * 0.25
    assert rows[1]["contributions"]["confidence"] == 0.8 * 0.25


def test_confidence_ablation_does_not_prove_conflict_is_resolved(tmp_path):
    report = run_conflict_ranking_benchmark(tmp_path)
    candidates = report["confidence_sensitivity"]
    assert [item["confidence_weight"] for item in candidates] == [0.25, 0.1, 0.0]
    assert all(item["conflict_ahead_count"] == 1 for item in candidates)
