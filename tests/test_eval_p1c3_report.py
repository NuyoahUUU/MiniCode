from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest

import minicode.eval as eval_api


ROOT = Path(__file__).parents[1]
MEMORY_SUITE = ROOT / "evals" / "memory-suite-v1.json"
CONTEXT_SUITE = ROOT / "evals" / "context-suite-v1.json"


def _report(path: Path):
    source = eval_api.load_eval_source(path)
    runner = eval_api.EvalRunner()
    batches = tuple(
        eval_api.EvalDatasetExecutionBatch(
            dataset=dataset,
            results=runner.run_suite(dataset),
        )
        for dataset in source.datasets
    )
    return eval_api.build_eval_report(source, batches)


@pytest.fixture(scope="module")
def memory_report():
    return _report(MEMORY_SUITE)


@pytest.fixture(scope="module")
def context_report():
    return _report(CONTEXT_SUITE)


def _rehash_report(report):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        digest = eval_api.compute_report_semantic_hash(
            eval_api.build_report_semantic_payload(report)
        )
    return report.model_copy(
        update={
            "report_id": "evalrpt_" + digest[:16],
            "report_semantic_hash": digest,
        }
    )


def _execution_hash(payload):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return eval_api.compute_execution_semantic_hash(payload)


def test_six_p1c3_summaries_round_trip_through_report_v1(
    memory_report,
    context_report,
):
    reports = (memory_report, context_report)

    decoded = tuple(
        eval_api.decode_eval_report(eval_api.encode_eval_report(report))
        for report in reports
    )

    assert [
        summary.summary_kind
        for report in decoded
        for summary in report.metric_summaries
    ] == [
        "MEMORY_EXTRACTION",
        "MEMORY_RETRIEVAL",
        "MEMORY_DOWNSTREAM",
        "CONTEXT_COMPRESSION",
        "ARTIFACT_REHYDRATION",
        "CONTEXT_COMPLETION_PARITY",
    ]
    assert all(eval_api.verify_eval_report(report) for report in decoded)


@pytest.mark.parametrize("suite", [MEMORY_SUITE, CONTEXT_SUITE])
def test_p1c3_report_semantic_hash_is_repeatable(suite):
    first = _report(suite)
    second = _report(suite)

    assert first.generation_id != second.generation_id
    assert first.created_at != second.created_at
    assert first.report_semantic_hash == second.report_semantic_hash
    assert first.report_id == second.report_id


def test_report_rejects_rehashed_evidence_origin_descriptor_mismatch(
    memory_report,
):
    original = memory_report.case_execution_records[0]
    evidence = original.semantic_payload.evidence
    assert evidence is not None
    first_evidence = evidence[0]
    changed_evidence = first_evidence.model_copy(
        update={
            "evidence": first_evidence.evidence.model_copy(
                update={
                    "observation_origin": (
                        eval_api.EvalObservationOrigin.HARNESS_COUNTERFACTUAL
                    )
                }
            )
        }
    )
    payload = original.semantic_payload.model_copy(
        update={"evidence": (changed_evidence, *evidence[1:])}
    )
    record = original.model_copy(
        update={
            "semantic_payload": payload,
            "execution_semantic_hash": _execution_hash(payload),
        }
    )
    changed = memory_report.model_copy(
        update={
            "case_execution_records": (
                record,
                *memory_report.case_execution_records[1:],
            ),
            "report_semantic_hash": "0" * 64,
        }
    )
    changed = _rehash_report(changed)

    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.verify_eval_report(changed)

    assert captured.value.code == "report_metric_origin_mismatch"


def test_report_rejects_single_evidence_origin_tamper_when_origin_set_survives(
    memory_report,
):
    downstream_index = next(
        index
        for index, record in enumerate(memory_report.case_execution_records)
        if record.semantic_payload.dataset_id == "memory-downstream"
    )
    original = memory_report.case_execution_records[downstream_index]
    evidence = original.semantic_payload.evidence
    assert evidence is not None
    runtime_index = next(
        index
        for index, item in enumerate(evidence)
        if item.evidence.kind == "MEMORY_DOWNSTREAM_RUNTIME"
    )
    runtime = evidence[runtime_index]
    changed_runtime = runtime.model_copy(
        update={
            "evidence": runtime.evidence.model_copy(
                update={
                    "observation_origin": (
                        eval_api.EvalObservationOrigin.HARNESS_COUNTERFACTUAL
                    )
                }
            )
        }
    )
    changed_evidence = tuple(
        changed_runtime if index == runtime_index else item
        for index, item in enumerate(evidence)
    )
    payload = original.semantic_payload.model_copy(
        update={"evidence": changed_evidence}
    )
    record = original.model_copy(
        update={
            "semantic_payload": payload,
            "execution_semantic_hash": _execution_hash(payload),
        }
    )
    records = tuple(
        record if index == downstream_index else item
        for index, item in enumerate(memory_report.case_execution_records)
    )
    changed = memory_report.model_copy(
        update={
            "case_execution_records": records,
            "report_semantic_hash": "0" * 64,
        }
    )
    changed = _rehash_report(changed)

    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.verify_eval_report(changed)

    assert captured.value.code == "report_metric_origin_mismatch"


def test_report_schema_rejects_metric_classification_tamper(memory_report):
    raw = json.loads(eval_api.encode_eval_report(memory_report))
    descriptor = raw["metric_summaries"][0]["metric_descriptors"][0]
    descriptor["capability_class"] = "HARNESS_COUNTERFACTUAL"

    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.decode_eval_report(json.dumps(raw))

    assert captured.value.code == "report_schema_invalid"


@pytest.mark.parametrize("fixture_name", ["memory_report", "context_report"])
def test_p1c3_report_does_not_persist_body_fields(request, fixture_name):
    report = request.getfixturevalue(fixture_name)
    raw = json.loads(eval_api.encode_eval_report(report))
    forbidden = {
        "task",
        "prompt",
        "final_answer",
        "tool_output",
        "memory_body",
        "artifact_body",
    }

    def keys(value):
        if isinstance(value, dict):
            for key, nested in value.items():
                yield key
                yield from keys(nested)
        elif isinstance(value, list):
            for nested in value:
                yield from keys(nested)

    assert forbidden.isdisjoint(keys(raw))
