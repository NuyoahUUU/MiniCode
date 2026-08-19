from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from minicode.cli import app


ROOT = Path(__file__).parents[1]
DATASET = ROOT / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"
MEMORY_SUITE = ROOT / "evals" / "memory-suite-v1.json"
CONTEXT_SUITE = ROOT / "evals" / "context-suite-v1.json"


def test_eval_run_requires_explicit_output_and_writes_non_gate_report(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner = CliRunner()

    missing = runner.invoke(
        app,
        ["eval", "run", str(DATASET), "--workspace", str(workspace)],
    )
    assert missing.exit_code == 2

    result = runner.invoke(
        app,
        [
            "eval",
            "run",
            str(DATASET),
            "--workspace",
            str(workspace),
            "--output",
            "runtime-report.json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "PASSED=2" in result.output
    assert "FAILED=0" in result.output
    assert "ERROR=0" in result.output
    assert "SKIPPED=0" in result.output
    assert "Report ID: evalrpt_" in result.output
    assert (workspace / "runtime-report.json").is_file()


def test_eval_verify_report_and_exit_code_contract(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report_path = workspace / "runtime-report.json"
    runner = CliRunner()
    generated = runner.invoke(
        app,
        [
            "eval",
            "run",
            str(DATASET),
            "--workspace",
            str(workspace),
            "--output",
            report_path.name,
        ],
    )
    assert generated.exit_code == 0, generated.output

    verified = runner.invoke(app, ["eval", "verify-report", str(report_path)])
    assert verified.exit_code == 0, verified.output
    assert "Report verified: evalrpt_" in verified.output

    existing = runner.invoke(
        app,
        [
            "eval",
            "run",
            str(DATASET),
            "--workspace",
            str(workspace),
            "--output",
            report_path.name,
        ],
    )
    assert existing.exit_code == 4

    invalid = runner.invoke(
        app,
        [
            "eval",
            "run",
            str(tmp_path / "missing-manifest.json"),
            "--workspace",
            str(workspace),
            "--output",
            "missing.json",
        ],
    )
    assert invalid.exit_code == 2


def test_eval_run_maps_runner_infrastructure_failure_to_exit_3(
    tmp_path,
    monkeypatch,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    def fail_suite(self, dataset):
        raise RuntimeError("synthetic runner infrastructure failure")

    monkeypatch.setattr("minicode.cli.EvalRunner.run_suite", fail_suite)

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "run",
            str(DATASET),
            "--workspace",
            str(workspace),
            "--output",
            "report.json",
        ],
    )

    assert result.exit_code == 3
    assert not (workspace / "report.json").exists()


@pytest.mark.parametrize("suite", [MEMORY_SUITE, CONTEXT_SUITE])
def test_p1c3_cli_prints_deterministic_live_and_metric_classification_boundaries(
    tmp_path,
    suite,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner = CliRunner()
    report_path = workspace / "report.json"

    generated = runner.invoke(
        app,
        [
            "eval",
            "run",
            str(suite),
            "--workspace",
            str(workspace),
            "--output",
            report_path.name,
        ],
    )

    assert generated.exit_code == 0, generated.output
    assert "DETERMINISTIC_CONTRACT" in generated.output
    assert "LIVE_PROVIDER_NOT_EVALUATED" in generated.output
    assert "CURRENT_RUNTIME_CAPABILITY=" in generated.output
    assert "HARNESS_COUNTERFACTUAL=" in generated.output
    assert "OBSERVATIONAL_GAP=" in generated.output
    assert "LIVE_PROVIDER_ONLY=" in generated.output
    assert "RUNTIME_OBSERVED=" in generated.output
    verified = runner.invoke(app, ["eval", "verify-report", str(report_path)])
    assert verified.exit_code == 0, verified.output
    assert "DETERMINISTIC_CONTRACT" in verified.output
    assert "LIVE_PROVIDER_NOT_EVALUATED" in verified.output


def test_eval_gate_without_policy_or_baseline_never_prints_go(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner = CliRunner()
    report_path = workspace / "report.json"
    generated = runner.invoke(
        app,
        [
            "eval",
            "run",
            str(DATASET),
            "--workspace",
            str(workspace),
            "--output",
            report_path.name,
        ],
    )
    assert generated.exit_code == 0, generated.output

    result = runner.invoke(app, ["eval", "gate", str(report_path)])

    assert result.exit_code == 2
    assert "Decision: GO" not in result.output
