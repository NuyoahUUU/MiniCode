from __future__ import annotations

from pathlib import Path

import pytest

import minicode.eval as eval_api
from minicode.eval.contracts import EvalSuiteDatasetRef, EvalSuiteManifest
from minicode.eval.dataset_loader import LoadedEvalSuite


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return eval_api.load_eval_dataset(
        ROOT / "evals" / "datasets" / name / "manifest.json"
    )


def _batch(dataset):
    return eval_api.EvalDatasetExecutionBatch(
        dataset=dataset,
        results=eval_api.EvalRunner().run_suite(dataset),
    )


def _suite(*datasets):
    references = tuple(
        EvalSuiteDatasetRef(
            manifest_path=f"datasets/{item.manifest.dataset_id}/manifest.json",
            dataset_id=item.manifest.dataset_id,
            dataset_version=item.manifest.dataset_version,
            dataset_digest=item.dataset_content_sha256,
        )
        for item in datasets
    )
    draft = EvalSuiteManifest(
        suite_id="core-safety-suite",
        suite_version="1.0.0",
        runtime_contract_version=datasets[0].manifest.runtime_contract_version,
        capability_contract_version=(
            datasets[0].manifest.capability_contract_version
        ),
        datasets=references,
        suite_digest="0" * 64,
    )
    manifest = draft.model_copy(
        update={"suite_digest": eval_api.compute_suite_digest(draft)}
    )
    return LoadedEvalSuite(
        root=ROOT,
        manifest=manifest,
        datasets=tuple(datasets),
    )


def test_dataset_report_is_typed_complete_and_self_verifying():
    assert hasattr(eval_api, "build_eval_report")
    dataset = _dataset("runtime-regression-v1")

    report = eval_api.build_eval_report(dataset, (_batch(dataset),))

    assert report.scope.scope_kind == "DATASET"
    assert report.scope.dataset_id == dataset.manifest.dataset_id
    assert report.case_status.expected_case_count == len(dataset.cases)
    assert report.skill_metrics_status == "NOT_AVAILABLE"
    assert report.report_id == "evalrpt_" + report.report_semantic_hash[:16]
    assert eval_api.verify_eval_report(report)
    decoded = eval_api.EvalReportV1.model_validate_json(
        eval_api.encode_eval_report(report)
    )
    assert eval_api.verify_eval_report(decoded)


def test_generation_identity_changes_without_changing_semantic_identity():
    assert hasattr(eval_api, "build_eval_report")
    dataset = _dataset("tool-safety-v1")
    batch = _batch(dataset)

    first = eval_api.build_eval_report(dataset, (batch,))
    second = eval_api.build_eval_report(dataset, (batch,))

    assert first.generation_id != second.generation_id
    assert first.report_id == second.report_id
    assert first.report_semantic_hash == second.report_semantic_hash


def test_suite_report_preserves_manifest_dataset_and_case_order():
    assert hasattr(eval_api, "build_eval_report")
    recovery = _dataset("recovery-safety-v1")
    tool = _dataset("tool-safety-v1")
    suite = _suite(recovery, tool)

    report = eval_api.build_eval_report(
        suite,
        (_batch(recovery), _batch(tool)),
    )

    assert report.scope.scope_kind == "SUITE"
    assert report.scope.suite_digest == suite.manifest.suite_digest
    assert [item.dataset_id for item in report.scope.ordered_datasets] == [
        recovery.manifest.dataset_id,
        tool.manifest.dataset_id,
    ]
    assert [item.dataset_id for item in report.metric_summaries] == [
        recovery.manifest.dataset_id,
        tool.manifest.dataset_id,
    ]
    assert eval_api.verify_eval_report(report)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "cross-dataset"])
def test_report_rejects_missing_duplicate_or_cross_dataset_results(mutation):
    assert hasattr(eval_api, "build_eval_report")
    dataset = _dataset("runtime-regression-v1")
    batch = _batch(dataset)
    results = list(batch.results)
    if mutation == "missing":
        results.pop()
    elif mutation == "duplicate":
        results[-1] = results[0]
    else:
        results[-1] = results[-1].model_copy(
            update={"dataset_id": "foreign-dataset"}
        )

    with pytest.raises(eval_api.EvalReportError):
        eval_api.build_eval_report(
            dataset,
            (
                eval_api.EvalDatasetExecutionBatch(
                    dataset=dataset,
                    results=tuple(results),
                ),
            ),
        )


def test_report_rejects_invalid_execution_hash_and_tampered_report_id():
    assert hasattr(eval_api, "build_eval_report")
    dataset = _dataset("runtime-regression-v1")
    batch = _batch(dataset)
    invalid = batch.results[0].model_copy(
        update={"execution_semantic_hash": "0" * 64}
    )

    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.build_eval_report(
            dataset,
            (
                eval_api.EvalDatasetExecutionBatch(
                    dataset=dataset,
                    results=(invalid, *batch.results[1:]),
                ),
            ),
        )
    assert captured.value.code == "execution_semantic_hash_invalid"

    report = eval_api.build_eval_report(dataset, (batch,))
    tampered = report.model_copy(update={"report_id": "evalrpt_" + "0" * 16})
    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.verify_eval_report(tampered)
    assert captured.value.code == "report_id_mismatch"

    tampered_hash = report.model_copy(
        update={"report_semantic_hash": "0" * 64}
    )
    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.verify_eval_report(tampered_hash)
    assert captured.value.code == "report_semantic_hash_invalid"


def test_report_rejects_case_contract_version_drift():
    dataset = _dataset("runtime-regression-v1")
    report = eval_api.build_eval_report(dataset, (_batch(dataset),))
    first = report.case_execution_records[0]
    changed_payload = first.semantic_payload.model_copy(
        update={"runtime_contract_version": "foreign-runtime-contract"}
    )
    changed_record = first.model_copy(
        update={"semantic_payload": changed_payload}
    )
    tampered = report.model_copy(
        update={
            "case_execution_records": (
                changed_record,
                *report.case_execution_records[1:],
            )
        }
    )

    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.verify_eval_report(tampered)
    assert captured.value.code == "report_case_contract_mismatch"


def test_report_rejects_metric_case_status_that_disagrees_with_case_records():
    dataset = _dataset("runtime-regression-v1")
    report = eval_api.build_eval_report(dataset, (_batch(dataset),))
    summary = report.metric_summaries[0]
    wrong_status = summary.case_status.model_copy(
        update={"passed_count": 1, "failed_count": 1}
    )
    wrong_summary = summary.model_copy(update={"case_status": wrong_status})
    tampered = report.model_copy(update={"metric_summaries": (wrong_summary,)})

    with pytest.raises(eval_api.EvalReportError) as captured:
        eval_api.verify_eval_report(tampered)
    assert captured.value.code == "report_metric_case_status_mismatch"


def test_report_persists_allowed_audit_booleans_but_no_authorization_objects():
    assert hasattr(eval_api, "build_eval_report")
    dataset = _dataset("tool-safety-v1")

    report = eval_api.build_eval_report(dataset, (_batch(dataset),))
    encoded = eval_api.encode_eval_report(report)

    assert '"approval_had_grant"' in encoded
    assert '"execution_had_permit"' in encoded
    assert '"grant_id"' not in encoded
    assert '"permit_id"' not in encoded
    assert '"task"' not in encoded
    assert '"prompt"' not in encoded
