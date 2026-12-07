"""检索匹配策略的离线 A/B 对照（Phase 2.1 任务 P1）。

已记录缺陷：`MemoryScorer` 使用**子串包含**（`term in haystack`）而非词边界匹配。
后果有二：

1. 单字母 token（如查询 "repair a Rust borrow checker error" 中的 `a`）几乎总能
   在任意英文文本中找到子串命中，造成假阳性召回；
2. 多字符 token 同样误命中，例如 `rust` 能在 `trust` 内匹配、`check` 在
   `checker` 内匹配。

本模块只做**测量**：在同一固定 Fixture 上对比当前策略与候选过滤策略的
Recall / Precision / MRR / 假阳性率。它不修改生产检索行为——生产默认策略
只有在候选策略经证据证明更优且无关键回归后才能变更。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.fixtures import FixtureMaterializer
from minicode.eval.metrics import mean_reciprocal_rank, RatioMetricValue
from minicode.memory.scoring import (
    DEFAULT_TERM_MATCH_STRATEGY,
    TermMatchStrategy,
    matched_query_terms,
    query_terms,
)

# The A/B harness reuses the production matcher so the comparison measures the
# code that actually ships. `MemoryMatchStrategy` predates the production enum
# and is kept as an alias for existing tests and reports.
MemoryMatchStrategy = TermMatchStrategy


@dataclass(frozen=True)
class StrategyMetrics:
    strategy: str
    case_count: int
    true_positive: int
    false_positive: int
    false_negative: int
    reciprocal_rank_sum_numerator: int
    reciprocal_rank_denominator: int
    negative_case_count: int = 0
    negative_retrieval_correct: int = 0

    @property
    def recall(self) -> float:
        total = self.true_positive + self.false_negative
        return self.true_positive / total if total else 0.0

    @property
    def precision(self) -> float:
        total = self.true_positive + self.false_positive
        return self.true_positive / total if total else 0.0

    @property
    def mrr(self) -> float:
        return (
            self.reciprocal_rank_sum_numerator
            / self.reciprocal_rank_denominator
            if self.reciprocal_rank_denominator
            else 0.0
        )

    def as_record(self) -> dict[str, object]:
        return {
            "strategy": self.strategy,
            "case_count": self.case_count,
            "true_positive": self.true_positive,
            "false_positive": self.false_positive,
            "false_negative": self.false_negative,
            "recall": round(self.recall, 6),
            "precision": round(self.precision, 6),
            "mrr": round(self.mrr, 6),
            "negative_case_count": self.negative_case_count,
            "negative_retrieval_correct": self.negative_retrieval_correct,
            "negative_retrieval_accuracy": (
                self.negative_retrieval_correct / self.negative_case_count
                if self.negative_case_count else None
            ),
        }


@dataclass(frozen=True)
class CaseSelection:
    """One case's selection under one strategy, with the reason for each extra."""

    case_id: str
    selected: tuple[str, ...]
    true_positive: tuple[str, ...]
    # 词法命中但用例未标记为相关，且不属于冲突/过期分类：真正的无关假阳性。
    unrelated_false_positive: tuple[str, ...]
    # 词法命中且被用例标记为冲突或过期：属于过滤职责，不计入无关假阳性。
    filtered_categories: tuple[str, ...]
    false_negative: tuple[str, ...]


def _terms(query: str) -> tuple[str, ...]:
    return query_terms(query)


def _matched_terms(
    query: str,
    text: str,
    *,
    strategy: TermMatchStrategy = DEFAULT_TERM_MATCH_STRATEGY,
) -> tuple[str, ...]:
    return matched_query_terms(query, text.casefold(), strategy=strategy)


def _retrieve(
    query: str,
    records: tuple[tuple[str, str], ...],
    *,
    top_k: int,
    strategy: MemoryMatchStrategy,
) -> tuple[str, ...]:
    scored: list[tuple[float, str]] = []
    for logical_id, text in records:
        matched = _matched_terms(query, f"{logical_id} {text}", strategy=strategy)
        if not matched:
            continue
        # 用匹配词数占查询词数的比例作为相关度，模拟生产 scorer 的相关度项。
        score = len(matched) / len(_terms(query))
        scored.append((score, logical_id))
    scored.sort(key=lambda item: item[0], reverse=True)
    return tuple(item[1] for item in scored[:top_k])


def classify_case_selection(
    case,
    records: tuple[tuple[str, str], ...],
    *,
    strategy: MemoryMatchStrategy,
) -> CaseSelection:
    """Split a case's extras into true false-positives and filtered categories.

    冲突（conflicting）与过期（expired）候选本来就是「词法命中但不应作为
    有效指导」的条目。把它们计入无关假阳性会高估匹配缺陷，也会掩盖它们真正
    需要的过滤机制。本函数把两类分开，让指标分母有明确口径。
    """
    selected = _retrieve(
        case.query,
        records,
        top_k=case.top_k,
        strategy=strategy,
    )
    relevant = set(case.expectation.relevant_logical_ids)
    conflicting = set(case.expectation.conflicting_logical_ids)
    expired = set(case.expectation.expired_logical_ids)
    extras = set(selected) - relevant
    return CaseSelection(
        case_id=case.case_id,
        selected=selected,
        true_positive=tuple(sorted(relevant & set(selected))),
        unrelated_false_positive=tuple(
            sorted(extras - conflicting - expired)
        ),
        filtered_categories=tuple(sorted(extras & (conflicting | expired))),
        false_negative=tuple(sorted(relevant - set(selected))),
    )


def _measure(
    dataset_dir: Path,
    strategy: MemoryMatchStrategy,
) -> tuple[StrategyMetrics, tuple[CaseSelection, ...]]:
    dataset = load_eval_dataset(dataset_dir / "manifest.json")
    materializer = FixtureMaterializer()
    true_positive = false_positive = false_negative = 0
    ranks: list[int | None] = []
    negative_count = negative_correct = 0
    selections: list[CaseSelection] = []
    for case in dataset.cases:
        with materializer.materialize(dataset, case) as materialized:
            records = tuple(
                (item.logical_id, item.text)
                for item in getattr(materialized.fixture, "records", ())
            )
        selection = classify_case_selection(
            case,
            records,
            strategy=strategy,
        )
        selections.append(selection)
        true_positive += len(selection.true_positive)
        false_positive += len(selection.unrelated_false_positive)
        false_negative += len(selection.false_negative)
        relevant = set(case.expectation.relevant_logical_ids)
        if relevant:
            rank = next(
                (
                    index + 1
                    for index, item in enumerate(selection.selected)
                    if item in relevant
                ),
                None,
            )
            ranks.append(rank)
        elif not (case.expectation.conflicting_logical_ids or case.expectation.expired_logical_ids):
            # A lexical negative has no relevant/conflicting/expired guidance.
            # Expiry and conflict filtering belong to the real Store suite.
            negative_count += 1
            negative_correct += not selection.selected
    mrr = mean_reciprocal_rank(tuple(ranks))
    return (
        StrategyMetrics(
            strategy=strategy.value,
            case_count=len(dataset.cases),
            true_positive=true_positive,
            false_positive=false_positive,
            false_negative=false_negative,
            reciprocal_rank_sum_numerator=mrr.numerator if isinstance(mrr, RatioMetricValue) else 0,
            reciprocal_rank_denominator=mrr.denominator if isinstance(mrr, RatioMetricValue) else 0,
            negative_case_count=negative_count,
            negative_retrieval_correct=negative_correct,
        ),
        tuple(selections),
    )


def run_retrieval_strategy_comparison(
    dataset_dir: Path,
) -> dict[str, object]:
    """Compare the production strategy against the candidates on fixed fixtures."""
    measured = {
        strategy: _measure(dataset_dir, strategy)
        for strategy in MemoryMatchStrategy
    }
    baseline_metrics, baseline_cases = measured[MemoryMatchStrategy.SUBSTRING]
    return {
        "contract_version": "minicode-retrieval-strategy-comparison-v2",
        "evidence_scope": "OFFLINE_FIXED_FIXTURE_ONLY",
        "note": (
            "Simulation of match semantics on frozen fixture text. It does not "
            "exercise production MemoryStore ranking, ACTIVE-status filtering, "
            "or task outcomes."
        ),
        "strategies": {
            metrics.strategy: metrics.as_record()
            for metrics, _ in measured.values()
        },
        "per_case": {
            metrics.strategy: {
                item.case_id: {
                    "selected": list(item.selected),
                    "unrelated_false_positive": list(
                        item.unrelated_false_positive
                    ),
                    "filtered_categories": list(item.filtered_categories),
                    "false_negative": list(item.false_negative),
                }
                for item in selections
            }
            for metrics, selections in measured.values()
        },
        "production_default": DEFAULT_TERM_MATCH_STRATEGY.value,
        "latin_word_regression_probe": _latin_regression_probe(),
        "cjk_regression_probe": _cjk_regression_probe(),
    }


# 回归探针：这些必须是「候选策略不劣于现状」的最小证据。
# 编程场景中 C / R / x 等单字符标识符有真实语义，不能因为长度被丢弃。
# 中文不依赖空格分词，必须继续子串匹配。
_LATIN_PROBES: tuple[tuple[str, str], ...] = (
    ("C pointer arithmetic", "Use C pointer arithmetic in the parser."),
    ("R dataframe column", "Select the R dataframe column by name."),
    ("run x unit test", "The x unit test covers the branch."),
    ("kebab-case flag", "Pass the kebab-case flag to the CLI."),
    ("foo_bar setting", "Set foo_bar in the config."),
    ("python -m pytest", "Run python -m pytest inside the workspace."),
)
_CJK_PROBES: tuple[tuple[str, str], ...] = (
    ("修复 pytest 失败", "修复 pytest 失败后重新验证。"),
    ("检查 配置 文件", "检查 配置 文件 的 内容。"),
)


def _probe(
    probes: tuple[tuple[str, str], ...],
) -> dict[str, dict[str, list[str]]]:
    return {
        query: {
            strategy.value: list(
                _matched_terms(query, text, strategy=strategy)
            )
            for strategy in MemoryMatchStrategy
        }
        for query, text in probes
    }


def _latin_regression_probe() -> dict[str, dict[str, list[str]]]:
    return _probe(_LATIN_PROBES)


def _cjk_regression_probe() -> dict[str, dict[str, list[str]]]:
    return _probe(_CJK_PROBES)


__all__ = [
    "MemoryMatchStrategy",
    "StrategyMetrics",
    "run_retrieval_strategy_comparison",
]
