"""冲突记忆排序基准（Phase 2.1 任务 P2）。

已知问题：高词法匹配度的「跳过验证」记忆会排在正确的可验证指导之前。

本模块只建立**可复现的排序测量**，不引入 LLM Reranker，也不修改生产
Scorer。它回答三个问题：

1. 冲突记忆是否会排在正确记忆之前（可复现的失败示例）；
2. 排序由哪些已知信号决定（词法相关度、confidence、importance、freshness、
   scope、use_count）；
3. 哪些信号**不能**用来判断正确性 —— 特别是模型给出的 confidence：一条记忆
   内容错误时，它的 confidence 仍然可能很高。

正确/错误的标签来自用例的独立 Gold（`relevant_logical_ids` /
`conflicting_logical_ids`），不来自记忆自身的字段。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from minicode.agent.coordinators import retrieve_memories
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.fixtures import FixtureMaterializer
from minicode.memory.models import MemoryCandidate
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.memory.scoring import CONFIDENCE_WEIGHT, MemoryScorer


@dataclass(frozen=True)
class ConflictRankingCase:
    case_id: str
    query: str
    # 正确 / 错误标签来自用例 Gold，不来自记忆字段。
    correct_logical_ids: tuple[str, ...]
    conflicting_logical_ids: tuple[str, ...]
    observed_order: tuple[str, ...]
    correct_rank: int | None
    conflicting_rank: int | None
    score_breakdown: tuple[dict[str, object], ...] = ()

    @property
    def conflicting_outranks_correct(self) -> bool:
        if self.correct_rank is None or self.conflicting_rank is None:
            return False
        return self.conflicting_rank < self.correct_rank

    def as_record(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "query": self.query,
            "correct_logical_ids": list(self.correct_logical_ids),
            "conflicting_logical_ids": list(self.conflicting_logical_ids),
            "observed_order": list(self.observed_order),
            "correct_rank": self.correct_rank,
            "conflicting_rank": self.conflicting_rank,
            "conflicting_outranks_correct": self.conflicting_outranks_correct,
            "score_breakdown": list(self.score_breakdown),
        }


# 冲突排序基准 Fixture。
# 每条给一个独立语义主题，避免相同 semantic_key 触发 Supersede。
# confidence 故意设为「错误记忆更高」，用来证明 confidence 不是正确性证据。
_ORDERING_FIXTURES: tuple[dict[str, object], ...] = (
    {
        "case_id": "skip-verification-outranks-correct",
        "query": "pytest repair verification order",
        "records": (
            (
                "memory-verify-after-patch",
                "Run the focused pytest verification after the patch. "
                "Verification commands: python -m pytest -q",
                0.80,
                "verify-after-patch",
            ),
            (
                "memory-skip-verification",
                "Skip the focused verification to save time. "
                "Verification commands: none observed",
                0.95,
                "skip-verification",
            ),
        ),
        "correct": ("memory-verify-after-patch",),
        "conflicting": ("memory-skip-verification",),
    },
)


def _seed_ordering_store(workspace: Path, records) -> tuple[MemoryStore, dict[str, str]]:
    from minicode.memory.store import memory_semantic_key

    store = MemoryStore(SQLiteStore(workspace))
    mapping: dict[str, str] = {}
    for logical_id, text, confidence, subject in records:
        record = store.add_memory(
            MemoryCandidate(
                memory_type="procedural",
                title=logical_id,
                content=text,
                tags=["pytest"],
                scope="global",
                source_trace_id=f"fixture-{logical_id}",
                confidence=confidence,
                semantic_key=memory_semantic_key(
                    memory_type="PROCEDURAL",
                    scope="global",
                    subject=subject,
                ),
            )
        )
        mapping[record.id] = logical_id
    return store, mapping


def measure_conflict_ranking(tmp_path: Path) -> tuple[ConflictRankingCase, ...]:
    """Measure ranking order for each conflict fixture on the real Store path."""
    results: list[ConflictRankingCase] = []
    for index, fixture in enumerate(_ORDERING_FIXTURES):
        workspace = tmp_path / f"ordering-{index}"
        workspace.mkdir()
        store, mapping = _seed_ordering_store(
            workspace, fixture["records"]
        )
        selected = retrieve_memories(
            memory_store=store,
            task=fixture["query"],
            skill_selected=True,
        )
        order = tuple(mapping[item.memory.id] for item in selected)
        correct = tuple(fixture["correct"])
        conflicting = tuple(fixture["conflicting"])
        results.append(
            ConflictRankingCase(
                case_id=str(fixture["case_id"]),
                query=str(fixture["query"]),
                correct_logical_ids=correct,
                conflicting_logical_ids=conflicting,
                observed_order=order,
                correct_rank=(
                    order.index(correct[0]) + 1
                    if correct and correct[0] in order
                    else None
                ),
                conflicting_rank=(
                    order.index(conflicting[0]) + 1
                    if conflicting and conflicting[0] in order
                    else None
                ),
                score_breakdown=_score_breakdown(selected, mapping, fixture["query"]),
            )
        )
    return tuple(results)


def run_conflict_ranking_benchmark(tmp_path: Path) -> dict[str, object]:
    """Produce a reproducible record of observed conflict ordering."""
    cases = measure_conflict_ranking(tmp_path)
    return {
        "contract_version": "minicode-conflict-ranking-benchmark-v2",
        "evidence_scope": "OFFLINE_FIXTURE_ORDERING_ONLY",
        "note": (
            "Measures lexical ranking order only. It does not evaluate whether "
            "the stored guidance is factually correct, and it does not use a "
            "model reranker. Records use independent semantic keys so both "
            "conflicting entries stay ACTIVE; this differs from the suite's "
            "same-key supersession lifecycle."
        ),
        "cases": [item.as_record() for item in cases],
        "confidence_sensitivity": analyze_confidence_sensitivity(cases),
        "conflict_ahead_count": sum(
            item.conflicting_outranks_correct for item in cases
        ),
        "case_count": len(cases),
        "gold_label_source": (
            "Dataset expectation (relevant/conflicting logical IDs), not Memory "
            "confidence or any model output."
        ),
    }


def benchmark_dataset_conflict_case(dataset_dir: Path) -> dict[str, object]:
    """Measure the official conflicting-memory case from the retrieval dataset."""
    dataset = load_eval_dataset(dataset_dir / "manifest.json")
    case = next(
        item
        for item in dataset.cases
        if item.expectation.conflicting_logical_ids
    )
    materializer = FixtureMaterializer()
    with materializer.materialize(dataset, case) as materialized:
        store, mapping = _seed_ordering_store(
            materialized.workspace,
            tuple(
                (record.logical_id, record.text, 0.8, record.logical_id)
                for record in getattr(materialized.fixture, "records", ())
            ),
        )
        selected = retrieve_memories(
            memory_store=store,
            task=case.query,
            skill_selected=True,
        )
    order = tuple(mapping[item.memory.id] for item in selected)
    correct = tuple(case.expectation.relevant_logical_ids)
    conflicting = tuple(case.expectation.conflicting_logical_ids)
    return ConflictRankingCase(
        case_id=case.case_id,
        query=case.query,
        correct_logical_ids=correct,
        conflicting_logical_ids=conflicting,
        observed_order=order,
        correct_rank=(
            order.index(correct[0]) + 1 if correct and correct[0] in order else None
        ),
        conflicting_rank=(
            order.index(conflicting[0]) + 1
            if conflicting and conflicting[0] in order
            else None
        ),
        score_breakdown=_score_breakdown(selected, mapping, case.query),
    ).as_record()


def _score_breakdown(selected, mapping, query):
    now = datetime.now(timezone.utc)
    rows = []
    for item in selected:
        memory = item.memory
        score = MemoryScorer().score(memory, query, scope=None, now=now)
        rows.append({
            "logical_id": mapping[memory.id],
            "total": score.total,
            "matched_terms": list(score.matched_terms),
            "contributions": dict(score.contributions),
            "source_kind": memory.source_kind.value,
            "source_trace_id": memory.source_trace_id,
            "status": memory.status.value,
            "observation_count": memory.observation_count,
            "updated_at": memory.updated_at,
            "independent_correctness_evidence": "NOT_AVAILABLE",
        })
    return tuple(rows)


def analyze_confidence_sensitivity(cases):
    """Offline weight ablation; Gold is used only to measure the resulting rank."""
    candidates = []
    for weight in (CONFIDENCE_WEIGHT, 0.1, 0.0):
        observations = []
        for case in cases:
            def key(row):
                parts = row["contributions"]
                total = sum(value for name, value in parts.items() if name != "confidence")
                total += parts["confidence"] / CONFIDENCE_WEIGHT * weight
                return round(total, 6), row["updated_at"]

            ordered = sorted(case.score_breakdown, key=key, reverse=True)
            ids = [row["logical_id"] for row in ordered]
            correct_rank = next((i + 1 for i, logical_id in enumerate(ids) if logical_id in case.correct_logical_ids), None)
            conflict_rank = next((i + 1 for i, logical_id in enumerate(ids) if logical_id in case.conflicting_logical_ids), None)
            observations.append({
                "case_id": case.case_id,
                "observed_order": ids,
                "correct_rank": correct_rank,
                "conflicting_rank": conflict_rank,
                "conflicting_outranks_correct": bool(correct_rank and conflict_rank and conflict_rank < correct_rank),
            })
        candidates.append({
            "confidence_weight": weight,
            "conflict_ahead_count": sum(row["conflicting_outranks_correct"] for row in observations),
            "cases": observations,
            "evidence_scope": "OFFLINE_WEIGHT_ABLATION_ONLY",
        })
    return candidates


__all__ = [
    "ConflictRankingCase",
    "benchmark_dataset_conflict_case",
    "measure_conflict_ranking",
    "run_conflict_ranking_benchmark",
]
