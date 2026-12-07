import dataclasses
from pathlib import Path
from unittest.mock import patch

import pytest

import minicode.eval as e
from minicode.eval.adapters import EvalAdapterRegistry
from minicode.eval.execution import EvalCaseExecutionResult
from minicode.eval.runner import _build_execution_result
from minicode.eval.contracts import EvalSkipReason
from minicode.eval.memory_adapters import MemoryRetrievalAdapter
from minicode.eval.quality import MemoryQualityBaseline
from minicode.memory.scoring import MemoryScorer, TermMatchStrategy

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def inputs():
    extraction = e.load_eval_dataset(ROOT / "evals/datasets/memory-extraction-v1/manifest.json")
    retrieval = e.load_eval_dataset(ROOT / "evals/datasets/memory-retrieval-v1/manifest.json")
    return extraction, e.EvalRunner().run_suite(extraction), retrieval, e.EvalRunner().run_suite(retrieval)


def test_all_pass_quality_has_versioned_eligibility_and_actual_metrics(inputs):
    quality = e.assess_memory_quality(*inputs)
    assert quality.assessment_contract_version == "minicode-memory-quality-v2"
    assert quality.evidence_eligibility == "ELIGIBLE"
    assert quality.quality_status is e.QualityStatus.PASS
    assert quality.extraction_case_status.evaluable_case_count == 8
    assert quality.retrieval_metrics.case_status.evaluable_case_count == 6
    assert quality.retrieval_metrics.precision_at_k.numerator == 4
    assert quality.retrieval_metrics.precision_at_k.denominator == 4


def test_trustworthy_legacy_failure_is_counted_without_filtering(inputs):
    extraction, er, retrieval, _ = inputs
    with patch("minicode.memory.scoring.MemoryScorer", side_effect=lambda **kw: MemoryScorer(**{**kw, "strategy": TermMatchStrategy.SUBSTRING})):
        rr = e.EvalRunner().run_suite(retrieval)
    assert sum(r.result.status is e.EvalResultStatus.FAILED for r in rr) == 1
    quality = e.assess_memory_quality(extraction, er, retrieval, rr)
    assert quality.evidence_eligibility == "ELIGIBLE"
    assert quality.quality_status is e.QualityStatus.FAIL
    assert quality.retrieval_metrics.case_status.evaluable_case_count == 6
    assert quality.retrieval_metrics.precision_at_k.numerator == 4
    assert quality.retrieval_metrics.precision_at_k.denominator == 6
    assert quality.retrieval_metrics.irrelevant_injection_rate.numerator == 2


@pytest.mark.parametrize("case_id,logical_id,metric,code", [
    ("conflicting-memory-observation", "memory-skip-verification", "conflict_correctness", e.MemoryQualityFailureCode.CONFLICT_UNRESOLVED),
    ("expired-memory-observation", "memory-expired-repair", "expiry_correctness", e.MemoryQualityFailureCode.EXPIRY_VIOLATION),
])
def test_observed_conflict_and_expiry_failures_produce_quality_fail(inputs, case_id, logical_id, metric, code):
    extraction, er, retrieval, _ = inputs

    class FaultyAdapter(MemoryRetrievalAdapter):
        def execute(self, request):
            observed = super().execute(request)
            if request.materialized.fixture.case_id == case_id:
                return dataclasses.replace(observed, selected_logical_ids=(logical_id,))
            return observed

    rr = e.EvalRunner(adapter_registry=EvalAdapterRegistry(memory_retrieval=FaultyAdapter())).run_suite(retrieval)
    assert next(r for r in rr if r.case_id == case_id).result.status is e.EvalResultStatus.FAILED
    quality = e.assess_memory_quality(extraction, er, retrieval, rr)
    assert getattr(quality, metric).numerator == 0
    assert getattr(quality, metric).denominator == 1
    assert code in quality.failure_codes
    assert quality.quality_status is e.QualityStatus.FAIL


@pytest.mark.parametrize("corruption", ["missing_evidence", "hash", "provenance", "INVALID", "version"])
def test_invalid_execution_cannot_be_quality_observation(inputs, corruption):
    extraction, er, retrieval, rr = inputs
    payload = rr[0].model_dump(mode="json")
    if corruption == "missing_evidence":
        payload["evidence"] = None
    elif corruption == "hash":
        payload["execution_semantic_hash"] = "0" * 64
    elif corruption == "provenance":
        payload["evidence"]["authoritative"][0]["provenance"]["source_component"] = "RunContext"
    elif corruption == "INVALID":
        payload["result"]["status"] = "INVALID"
    else:
        payload["schema_version"] = 2
    bad = EvalCaseExecutionResult.model_construct(**rr[0].__dict__)
    # model_copy bypasses Pydantic; the assessment must validate again at its boundary.
    if corruption in {"missing_evidence", "hash", "version"}:
        bad = rr[0].model_copy(update={k: payload[k] for k in ("evidence", "execution_semantic_hash", "schema_version") if payload[k] != rr[0].model_dump(mode="json")[k]})
    elif corruption == "INVALID":
        bad = rr[0].model_copy(update={"result": rr[0].result.model_copy(update={"status": "INVALID"})})
    else:
        record = rr[0].evidence.authoritative[0]
        bad_record = record.model_copy(update={"provenance": record.provenance.model_copy(update={"source_component": "RunContext"})})
        bad = rr[0].model_copy(update={"evidence": rr[0].evidence.model_copy(update={"authoritative": (bad_record,)})})
    with pytest.raises(ValueError):
        e.assess_memory_quality(extraction, er, retrieval, (bad, *rr[1:]))


def test_infrastructure_error_is_rejected_with_its_case_and_reason(inputs):
    extraction, er, retrieval, rr = inputs

    class ExplodingAdapter(MemoryRetrievalAdapter):
        def execute(self, request):
            raise RuntimeError("test infrastructure failure")

    bad = e.EvalRunner(adapter_registry=EvalAdapterRegistry(memory_retrieval=ExplodingAdapter())).run_case(retrieval, retrieval.cases[0])
    assert bad.result.status is e.EvalResultStatus.ERROR
    with pytest.raises(ValueError, match="ERROR.*relevant-memory-top-k"):
        e.assess_memory_quality(extraction, er, retrieval, (bad, *rr[1:]))


def test_skipped_case_does_not_silently_shrink_quality_denominator(inputs):
    extraction, er, retrieval, rr = inputs
    skipped = _build_execution_result(
        retrieval, retrieval.cases[0], status=e.EvalResultStatus.SKIPPED,
        reason_codes=("test_capability_unavailable",),
        skip_reason=EvalSkipReason(reason_code="test_capability_unavailable", summary="Test capability unavailable."),
    )
    with pytest.raises(ValueError, match="SKIPPED.*test_capability_unavailable"):
        e.assess_memory_quality(extraction, er, retrieval, (skipped, *rr[1:]))


@pytest.mark.parametrize("corruption", ["missing_result", "reordered", "duplicate", "filtered_dataset", "identity"])
def test_incomplete_or_misaligned_inputs_are_rejected(inputs, corruption):
    extraction, er, retrieval, rr = inputs
    if corruption == "missing_result":
        rr = rr[:-1]
    elif corruption == "reordered":
        rr = tuple(reversed(rr))
    elif corruption == "duplicate":
        rr = (rr[0], rr[0], *rr[2:])
    elif corruption == "filtered_dataset":
        retrieval = dataclasses.replace(retrieval, cases=retrieval.cases[:-1])
        rr = rr[:-1]
    else:
        rr = (rr[0].model_copy(update={"dataset_content_sha256": "0" * 64}), *rr[1:])
    with pytest.raises(ValueError):
        e.assess_memory_quality(extraction, er, retrieval, rr)


def test_legacy_quality_payload_remains_readable_and_v2_is_explicit(inputs):
    current = e.assess_memory_quality(*inputs)
    legacy_fields = MemoryQualityBaseline.model_fields
    legacy = {key: value for key, value in current.model_dump(mode="json").items() if key in legacy_fields}
    assert MemoryQualityBaseline.model_validate(legacy).failure_codes == ()
    with pytest.raises(ValueError):
        MemoryQualityBaseline.model_validate(current.model_dump(mode="json"))
