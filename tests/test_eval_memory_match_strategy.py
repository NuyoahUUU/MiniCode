"""检索匹配策略的离线对照测试（Phase 2.1 任务 P1）。

这些测试锁定三件事：

1. 现状缺陷可复现：子串匹配把无关记忆判为命中。
2. 候选策略在固定 Fixture 上更优：无额外假阳性，Recall/MRR 不降。
3. 候选策略不损害关键场景：编程单字符标识符与中文检索保持可用。

Phase 2.2 已按授权采用 CJK 感知默认策略；这些测试保留旧策略缺陷与
固定 Fixture 对照证据，不把离线检索指标当作真实任务能力结论。
"""

from __future__ import annotations

import re
from pathlib import Path

from minicode.eval.memory_match_ab import (
    MemoryMatchStrategy,
    _matched_terms,
    run_retrieval_strategy_comparison,
)


ROOT = Path(__file__).resolve().parents[1]
RETRIEVAL_DATASET = (
    ROOT / "evals" / "datasets" / "memory-retrieval-v1"
)


def _metrics(report: dict, strategy: MemoryMatchStrategy) -> dict:
    return report["strategies"][strategy.value]


def test_production_strategy_reproduces_the_false_positive():
    """现状可复现：子串匹配把无关记忆判为命中。"""
    report = run_retrieval_strategy_comparison(RETRIEVAL_DATASET)
    baseline = _metrics(report, MemoryMatchStrategy.SUBSTRING)

    assert baseline["false_positive"] == 2
    assert baseline["precision"] < 1.0
    case = report["per_case"]["SUBSTRING"]["no-relevant-memory"]
    assert case["unrelated_false_positive"] == [
        "memory-python-formatting",
        "memory-release-notes",
    ]


def test_stopword_false_positive_disappears_under_latin_word_boundary():
    """`a` 不再命中 `Deploy`：这是假阳性的直接原因。"""
    matched = _matched_terms(
        "repair a Rust borrow checker error",
        "Deploy the service and inspect production logs after release.",
        strategy=MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY,
    )
    assert matched == (), "词边界策略下该无关文本不应有任何有效匹配"


def test_word_boundary_also_removes_prefix_confusion():
    """`rust` 不应命中 `trust`：词边界修复的不只是单字母 token。"""
    query = "rust borrow checker"
    text = "trust the borrow checker result"
    substring = _matched_terms(
        query, text, strategy=MemoryMatchStrategy.SUBSTRING
    )
    boundary = _matched_terms(
        query, text, strategy=MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY
    )

    assert "rust" in substring, "前置条件：子串策略确实会误命中"
    assert "rust" not in boundary
    # borrow/checker 是真实子串命中，必须保留。
    assert "borrow" in boundary


def test_candidate_strategy_improves_quality_without_losing_recall():
    """候选策略在固定 Fixture 上更优，且 Recall 与 MRR 不下降。"""
    report = run_retrieval_strategy_comparison(RETRIEVAL_DATASET)
    baseline = _metrics(report, MemoryMatchStrategy.SUBSTRING)
    candidate = _metrics(report, MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY)

    assert candidate["false_positive"] == 0
    assert candidate["precision"] == 1.0
    assert candidate["recall"] == baseline["recall"] == 1.0
    assert candidate["mrr"] == baseline["mrr"]
    assert candidate["false_negative"] == 0


def test_candidate_strategy_preserves_programming_identifiers():
    """单字符标识符（C / R / x）在编程场景有真实语义，不能被过滤掉。"""
    report = run_retrieval_strategy_comparison(RETRIEVAL_DATASET)

    for query, by_strategy in report["latin_word_regression_probe"].items():
        baseline = by_strategy[MemoryMatchStrategy.SUBSTRING.value]
        candidate = by_strategy[
            MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY.value
        ]
        assert len(candidate) >= len(baseline), (
            f"{query!r} 的匹配项在候选策略下减少，属于回归"
        )


def test_global_word_boundary_would_break_cjk_retrieval():
    """全局词边界会破坏中文检索，因此生产不能简单套用它。

    中文不依赖空格分词：`失败` 后紧跟 `后`。生产默认策略是
    `CJK_AWARE_WORD_BOUNDARY`（只对拉丁词要求边界），它保留了中文匹配。

    全局 `WORD_BOUNDARY` 作为实验策略保留；这里用等价正则演示它的中文
    漏召回，因此它不能成为生产默认。
    """
    query = "修复 pytest 失败"
    text = "修复 pytest 失败后重新验证。"

    assert re.search(r"失败", text) is not None, "前置条件：文本确实含该词"
    # 全局词边界语义：要求后随字符不属于 \w。中文紧跟中文字符时失配。
    assert re.search(r"(?<!\w)失败(?!\w)", text) is None, (
        "全局词边界确实会漏掉中文词，因此不能作为生产策略"
    )

    cjk_aware = _matched_terms(
        query, text, strategy=MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY
    )
    assert "失败" in cjk_aware, "CJK 感知策略必须保留中文子串匹配"


def test_production_default_is_the_cjk_aware_boundary():
    """Phase 2.2 已按授权将 CJK 感知策略设为生产默认。

    变更依据（离线固定 Fixture）：假阳性 2 → 0，Precision 0.667 → 1.0，
    Recall 与 MRR 不降，拉丁与中文回归探针零损失。
    """
    report = run_retrieval_strategy_comparison(RETRIEVAL_DATASET)

    assert report["production_default"] == "CJK_AWARE_WORD_BOUNDARY"
    # 记录证据边界，防止把离线对照误读成真实任务结论。
    assert report["evidence_scope"] == "OFFLINE_FIXED_FIXTURE_ONLY"
