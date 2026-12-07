"""Memory Utility 指标（任务 E）。

本轮新增的指标必须与既有指标一样满足：整数或精确有理数的分子/分母、零分母
报 SKIPPED 而不是伪造 0 或 1、且能区分「已检索」「已注入」「被截断」。

MRR（Mean Reciprocal Rank）是有理数：分子为各命中倒数之和的通分结果，分母为
有 Gold 排名的 case 数 × 排名分母。这里用精确分数避免浮点误差。
"""

from __future__ import annotations

import pytest

from minicode.eval.metrics import (
    MEMORY_RETRIEVAL_METRIC_IDS,
    mean_reciprocal_rank,
)


def test_mrr_is_exact_fraction_not_float():
    """MRR 必须返回精确有理数，而不是浮点近似。

    ranks=(1, 2) → (1/1 + 1/2) / 2 = (3/2) / 2 = 3/4。
    """
    result = mean_reciprocal_rank(ranks=(1, 2))

    assert result.numerator == 3, "(1/1 + 1/2) 通分后分子为 3"
    assert result.denominator == 4, "分母为倒数分母 2 × case 数 2 = 4"


def test_mrr_excludes_unranked_cases_from_numerator_but_not_denominator():
    """未命中的 case 不计入分子，但仍计入分母（拉低 MRR）。"""
    result = mean_reciprocal_rank(ranks=(1, None))

    assert result.numerator == 1, "只有 rank=1 贡献 1/1，通分后分子为 1"
    assert result.denominator == 2, "未命中 case 仍在分母中，体现召回缺口"


def test_mrr_is_skipped_when_no_case_has_a_rank():
    """没有任何 case 命中时必须是 SKIPPED，而不是 0。"""
    result = mean_reciprocal_rank(ranks=(None, None))

    assert result.status == "SKIPPED"
    assert result.reason_code == "metric_zero_denominator"


def test_memory_retrieval_metric_ids_include_new_utility_metrics():
    """新指标必须登记在指标 ID 表中，才能进入报告与 Gate 校验。"""
    for metric_id in (
        "memory_retrieval.mean_reciprocal_rank.v1",
        "memory_downstream.injection_rate.v1",
        "memory_downstream.truncation_rate.v1",
    ):
        assert metric_id in MEMORY_RETRIEVAL_METRIC_IDS, (
            f"{metric_id} 必须登记为受支持的 memory 指标"
        )
