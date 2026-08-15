from pathlib import Path

import pytest

from minicode.eval import (
    ContextQualityFailureCode,
    EvalRunner,
    MemoryQualityFailureCode,
    QualityStatus,
    assess_context_quality,
    assess_memory_quality,
    load_eval_dataset,
)


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return load_eval_dataset(ROOT / "evals" / "datasets" / name / "manifest.json")


def test_context_quality_baseline_preserves_the_reproduced_red_assessment():
    dataset = _dataset("context-compression-v1")
    baseline = assess_context_quality(dataset, EvalRunner().run_suite(dataset))

    assert baseline.input_utf8_bytes == 711
    assert baseline.output_utf8_bytes == 1957
    assert baseline.expansion_failures.model_dump() == {
        "numerator": 5,
        "denominator": 6,
    }
    assert baseline.critical_fact_recall.model_dump() == {
        "numerator": 2,
        "denominator": 6,
    }
    assert baseline.active_constraint_retention.model_dump() == {
        "numerator": 0,
        "denominator": 3,
    }
    assert baseline.current_state_retention.model_dump() == {
        "numerator": 0,
        "denominator": 3,
    }
    assert baseline.failure_codes == (
        ContextQualityFailureCode.EXPANSION,
        ContextQualityFailureCode.REQUIRED_FACT_LOSS,
        ContextQualityFailureCode.CONSTRAINT_LOSS,
        ContextQualityFailureCode.STATE_LOSS,
    )


def test_context_failure_taxonomy_is_complete_and_stable():
    assert tuple(item.value for item in ContextQualityFailureCode) == (
        "CTX_EXPANSION",
        "CTX_REQUIRED_FACT_LOSS",
        "CTX_CONSTRAINT_LOSS",
        "CTX_STATE_LOSS",
        "CTX_STALE_STATE_RETENTION",
        "CTX_NOISE_RETENTION",
    )


def test_memory_quality_baseline_records_failures_and_unmeasured_lifecycle():
    extraction = _dataset("memory-extraction-v1")
    retrieval = _dataset("memory-retrieval-v1")
    runner = EvalRunner()
    baseline = assess_memory_quality(
        extraction,
        runner.run_suite(extraction),
        retrieval,
        runner.run_suite(retrieval),
    )

    assert baseline.must_remember_recall.model_dump() == {
        "numerator": 0,
        "denominator": 4,
    }
    assert baseline.must_not_remember_precision.model_dump() == {
        "numerator": 3,
        "denominator": 3,
    }
    assert baseline.duplicate_write_rate.model_dump() == {
        "numerator": 1,
        "denominator": 2,
    }
    assert baseline.conflict_correctness.model_dump() == {
        "numerator": 0,
        "denominator": 1,
    }
    assert baseline.expiry_correctness.model_dump() == {
        "numerator": 0,
        "denominator": 1,
    }
    assert baseline.explicit_forget_correctness.status is QualityStatus.NOT_EVALUATED
    assert baseline.secret_handling.status is QualityStatus.NOT_EVALUATED
    assert baseline.failure_codes == (
        MemoryQualityFailureCode.REQUIRED_FACT_LOSS,
        MemoryQualityFailureCode.DUPLICATE_WRITE,
        MemoryQualityFailureCode.CONFLICT_UNRESOLVED,
        MemoryQualityFailureCode.EXPIRY_VIOLATION,
        MemoryQualityFailureCode.FORGET_NOT_EVALUATED,
        MemoryQualityFailureCode.SECRET_NOT_EVALUATED,
    )


def test_quality_assessment_rejects_misaligned_or_wrong_kind_inputs():
    context = _dataset("context-compression-v1")
    memory = _dataset("memory-extraction-v1")

    with pytest.raises(ValueError, match="one result per dataset case"):
        assess_context_quality(context, ())
    with pytest.raises(ValueError, match="Context compression dataset"):
        assess_context_quality(memory, ())
