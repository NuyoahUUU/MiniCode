from __future__ import annotations

from pathlib import Path

import pytest

import minicode.eval as eval_api


ROOT = Path(__file__).parents[1]
DATASET = ROOT / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"


def _artifacts():
    dataset = eval_api.load_eval_source(DATASET)
    results = eval_api.EvalRunner().run_suite(dataset)
    report = eval_api.build_eval_report(
        dataset,
        (eval_api.EvalDatasetExecutionBatch(dataset=dataset, results=results),),
    )
    baseline_draft = eval_api.EvalBaselineV1(
        baseline_id="evalbase_" + "0" * 16,
        source_report_id=report.report_id,
        source_report_semantic_hash=report.report_semantic_hash,
        source_revision="a" * 40,
        scope=report.scope,
        case_status=report.case_status,
        telemetry_status=report.telemetry_status,
        metric_summaries=report.metric_summaries,
        baseline_semantic_hash="0" * 64,
    )
    baseline_hash = eval_api.compute_baseline_semantic_hash(
        eval_api.build_baseline_semantic_payload(baseline_draft)
    )
    baseline = baseline_draft.model_copy(
        update={
            "baseline_id": "evalbase_" + baseline_hash[:16],
            "baseline_semantic_hash": baseline_hash,
        }
    )
    policy_draft = eval_api.EvalGatePolicyV1(
        policy_id="evalpolicy_" + "0" * 16,
        policy_version="1.0.0",
        expected_scope=report.scope,
        baseline_id=baseline.baseline_id,
        baseline_semantic_hash=baseline.baseline_semantic_hash,
        dataset_policies=(
            eval_api.DatasetGatePolicyV1(
                dataset_id=report.scope.dataset_id,
                dataset_version=report.scope.dataset_version,
                dataset_digest=report.scope.dataset_digest,
                eval_kind=report.scope.eval_kind,
            ),
        ),
        policy_semantic_hash="0" * 64,
    )
    policy_hash = eval_api.compute_gate_policy_semantic_hash(
        eval_api.build_gate_policy_semantic_payload(policy_draft)
    )
    policy = policy_draft.model_copy(
        update={
            "policy_id": "evalpolicy_" + policy_hash[:16],
            "policy_semantic_hash": policy_hash,
        }
    )
    result = eval_api.RegressionGateEngine().evaluate(policy, baseline, report)
    return policy, baseline, result


def test_gate_inputs_are_bounded_no_follow_reads_and_result_roundtrips(tmp_path):
    policy, baseline, result = _artifacts()
    policy_path = tmp_path / "policy.json"
    baseline_path = tmp_path / "baseline.json"
    policy_path.write_text(eval_api.encode_eval_gate_policy(policy), encoding="utf-8")
    baseline_path.write_text(eval_api.encode_eval_baseline(baseline), encoding="utf-8")

    assert eval_api.read_eval_gate_policy(policy_path) == policy
    assert eval_api.read_eval_baseline(baseline_path) == baseline
    output = eval_api.write_eval_gate_result(tmp_path, "gate-result.json", result)
    assert output == tmp_path / "gate-result.json"
    assert eval_api.read_eval_gate_result(output) == result

    with pytest.raises(eval_api.EvalGateIOError) as captured:
        eval_api.write_eval_gate_result(tmp_path, "gate-result.json", result)
    assert captured.value.code == "gate_output_exists"


def test_gate_io_rejects_symlink_inputs_and_output_parents(tmp_path):
    policy, _, result = _artifacts()
    real_policy = tmp_path / "real-policy.json"
    real_policy.write_text(eval_api.encode_eval_gate_policy(policy), encoding="utf-8")
    policy_link = tmp_path / "policy-link.json"
    policy_link.symlink_to(real_policy)

    with pytest.raises(eval_api.EvalGateIOError) as captured:
        eval_api.read_eval_gate_policy(policy_link)
    assert captured.value.code == "gate_read_not_regular"

    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    linked_parent = tmp_path / "linked-parent"
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    with pytest.raises(eval_api.EvalGateIOError) as captured:
        eval_api.write_eval_gate_result(
            tmp_path,
            "linked-parent/result.json",
            result,
        )
    assert captured.value.code == "gate_output_parent_unsafe"
