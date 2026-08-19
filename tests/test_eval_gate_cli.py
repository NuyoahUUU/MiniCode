from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

import minicode.eval as eval_api
from minicode.cli import app


ROOT = Path(__file__).parents[1]
DATASET = ROOT / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"


def _report_baselines(tmp_path):
    dataset = eval_api.load_eval_source(DATASET)
    results = eval_api.EvalRunner().run_suite(dataset)
    report = eval_api.build_eval_report(
        dataset,
        (eval_api.EvalDatasetExecutionBatch(dataset=dataset, results=results),),
    )
    report_path = tmp_path / "report.json"
    report_path.write_text(eval_api.encode_eval_report(report), encoding="utf-8")

    baselines = []
    for revision in ("a" * 40, "b" * 40):
        draft = eval_api.EvalBaselineV1(
            baseline_id="evalbase_" + "0" * 16,
            source_report_id=report.report_id,
            source_report_semantic_hash=report.report_semantic_hash,
            source_revision=revision,
            scope=report.scope,
            case_status=report.case_status,
            telemetry_status=report.telemetry_status,
            metric_summaries=report.metric_summaries,
            baseline_semantic_hash="0" * 64,
        )
        digest = eval_api.compute_baseline_semantic_hash(
            eval_api.build_baseline_semantic_payload(draft)
        )
        baselines.append(
            draft.model_copy(
                update={
                    "baseline_id": "evalbase_" + digest[:16],
                    "baseline_semantic_hash": digest,
                }
            )
        )
    baseline_paths = []
    for index, baseline in enumerate(baselines):
        path = tmp_path / f"baseline-{index}.json"
        path.write_text(eval_api.encode_eval_baseline(baseline), encoding="utf-8")
        baseline_paths.append(path)
    return report, report_path, baselines, baseline_paths


def _policy(report, baseline, *, severity=None):
    rules = ()
    if severity is not None:
        rules = (
            eval_api.CountMaximumRuleV1(
                rule_id="steps-maximum",
                metric_id="runtime.observed_step_count.v1",
                severity=severity,
                maximum=0,
            ),
        )
    draft = eval_api.EvalGatePolicyV1(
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
                rules=rules,
            ),
        ),
        policy_semantic_hash="0" * 64,
    )
    digest = eval_api.compute_gate_policy_semantic_hash(
        eval_api.build_gate_policy_semantic_payload(draft)
    )
    return draft.model_copy(
        update={
            "policy_id": "evalpolicy_" + digest[:16],
            "policy_semantic_hash": digest,
        }
    )


def test_eval_gate_requires_output_and_maps_all_decision_exit_codes(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report, report_path, baselines, baseline_paths = _report_baselines(tmp_path)
    cases = (
        ("go", _policy(report, baselines[0]), baseline_paths[0], 0, "GO"),
        (
            "limitation",
            _policy(
                report, baselines[0], severity=eval_api.GateRuleSeverity.LIMITATION
            ),
            baseline_paths[0],
            10,
            "GO_WITH_LIMITATIONS",
        ),
        (
            "no-go",
            _policy(report, baselines[0], severity=eval_api.GateRuleSeverity.NO_GO),
            baseline_paths[0],
            20,
            "NO_GO",
        ),
        ("blocked", _policy(report, baselines[0]), baseline_paths[1], 30, "BLOCKED"),
    )
    runner = CliRunner()

    missing = runner.invoke(
        app,
        [
            "eval",
            "gate",
            str(report_path),
            "--policy",
            str(tmp_path / "missing-policy.json"),
            "--baseline",
            str(baseline_paths[0]),
            "--workspace",
            str(workspace),
        ],
    )
    assert missing.exit_code == 2

    for name, policy, baseline_path, expected_exit, decision in cases:
        policy_path = tmp_path / f"policy-{name}.json"
        policy_path.write_text(
            eval_api.encode_eval_gate_policy(policy),
            encoding="utf-8",
        )
        output = f"{name}.json"
        result = runner.invoke(
            app,
            [
                "eval",
                "gate",
                str(report_path),
                "--policy",
                str(policy_path),
                "--baseline",
                str(baseline_path),
                "--workspace",
                str(workspace),
                "--output",
                output,
            ],
        )
        assert result.exit_code == expected_exit, result.output
        assert f"Decision: {decision}" in result.output
        assert (workspace / output).is_file()

    verified = runner.invoke(
        app,
        ["eval", "verify-gate-result", str(workspace / "blocked.json")],
    )
    assert verified.exit_code == 0, verified.output
    assert "Gate result verified: evalgate_" in verified.output

    tampered_path = workspace / "tampered-result.json"
    encoded = (workspace / "blocked.json").read_text(encoding="utf-8")
    persisted = eval_api.decode_eval_gate_result(encoded)
    tampered_path.write_text(
        encoded.replace(persisted.gate_result_semantic_hash, "0" * 64),
        encoding="utf-8",
    )
    tampered = runner.invoke(
        app,
        ["eval", "verify-gate-result", str(tampered_path)],
    )
    assert tampered.exit_code == 4
    assert "gate_result_semantic_hash_invalid" in tampered.output


def test_eval_gate_rejects_tampered_report_without_writing_result(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report, report_path, baselines, baseline_paths = _report_baselines(tmp_path)
    policy = _policy(report, baselines[0])
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(eval_api.encode_eval_gate_policy(policy), encoding="utf-8")
    raw = report_path.read_text(encoding="utf-8").replace(
        report.report_semantic_hash,
        "0" * 64,
    )
    report_path.write_text(raw, encoding="utf-8")

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "gate",
            str(report_path),
            "--policy",
            str(policy_path),
            "--baseline",
            str(baseline_paths[0]),
            "--workspace",
            str(workspace),
            "--output",
            "result.json",
        ],
    )

    assert result.exit_code == 4
    assert "report_semantic_hash_invalid" in result.output
    assert not (workspace / "result.json").exists()
