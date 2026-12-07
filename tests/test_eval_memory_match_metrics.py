from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from minicode.eval import load_eval_dataset
from minicode.eval.memory_match_ab import MemoryMatchStrategy, _measure, run_retrieval_strategy_comparison

DATASET = Path(__file__).resolve().parents[1] / "evals/datasets/memory-retrieval-v1"


def test_comparison_exposes_negative_retrieval_samples_and_accuracy():
    report = run_retrieval_strategy_comparison(DATASET)
    old = report["strategies"]["SUBSTRING"]
    new = report["strategies"]["CJK_AWARE_WORD_BOUNDARY"]
    assert old["negative_case_count"] == new["negative_case_count"] == 1
    assert old["negative_retrieval_correct"] == 0
    assert new["negative_retrieval_correct"] == 1
    assert old["negative_retrieval_accuracy"] == 0.0
    assert new["negative_retrieval_accuracy"] == 1.0


def test_ab_mrr_handles_rank_beyond_two_with_existing_exact_metric(monkeypatch):
    import minicode.eval.memory_match_ab as ab

    dataset = load_eval_dataset(DATASET / "manifest.json")
    case = dataset.cases[0].model_copy(update={"query": "pytest", "top_k": 3})
    records = tuple(SimpleNamespace(logical_id=logical_id, text="pytest") for logical_id in (
        "memory-first", "memory-second", "memory-pytest-repair",
    ))
    monkeypatch.setattr(ab, "load_eval_dataset", lambda _: SimpleNamespace(cases=(case,)))

    class Materializer:
        def materialize(self, dataset, case):
            return nullcontext(SimpleNamespace(fixture=SimpleNamespace(records=records)))

    monkeypatch.setattr(ab, "FixtureMaterializer", Materializer)
    metrics, _ = _measure(DATASET, MemoryMatchStrategy.CJK_AWARE_WORD_BOUNDARY)
    assert metrics.reciprocal_rank_sum_numerator == 1
    assert metrics.reciprocal_rank_denominator == 3
    assert metrics.mrr == 1 / 3
