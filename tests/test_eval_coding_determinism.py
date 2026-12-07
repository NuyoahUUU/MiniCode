"""Determinism tests for the coding Eval report identity.

The design spec requires that repeated offline runs of the same dataset produce
equal semantic identity even when generation IDs and timestamps differ
(Section 17.6: "Determinism tests proving repeated offline runs have equal
semantic identity even when generation IDs and timestamps differ").

These tests run the real deterministic coding harness twice and assert the
report semantic hash is stable. Wall-clock measurements may vary between runs;
they must not leak into the report identity.
"""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from minicode.cli import app
from minicode.eval.coding_report import decode_coding_report


ROOT = Path(__file__).resolve().parents[1]
CODING_DATASET = ROOT / "evals" / "datasets" / "coding-task-v1" / "manifest.json"


def _run_coding_regression(tmp_path: Path, name: str) -> str:
    workspace = tmp_path / name
    (workspace / "reports").mkdir(parents=True)
    result = CliRunner().invoke(
        app,
        [
            "eval",
            "coding-regression",
            str(CODING_DATASET),
            "--workspace",
            str(workspace),
            "--output",
            "reports/coding.json",
        ],
    )
    assert result.exit_code == 0, result.output
    report = decode_coding_report(
        (workspace / "reports" / "coding.json").read_text(encoding="utf-8")
    )
    return report.semantic_hash


def test_repeated_coding_runs_have_equal_semantic_identity(tmp_path):
    first = _run_coding_regression(tmp_path, "first")
    second = _run_coding_regression(tmp_path, "second")

    assert first == second, (
        "Repeated deterministic coding runs must share semantic identity; "
        "volatile wall-clock measurements must not feed the report hash."
    )


def test_oracle_observation_hash_excludes_wall_clock_timing():
    """The observation hash binds outcomes, not machine speed."""
    from minicode.eval.coding_oracle import (
        CodingCheckStatus,
        CodingCommandResult,
        CodingOracleStatus,
        CodingOracleObservation,
    )
    from minicode.eval.coding_verdict import CodingVerdictEngine

    def observation(duration_ms: int) -> CodingOracleObservation:
        return CodingOracleObservation(
            oracle_status=CodingOracleStatus.PASSED,
            target_results=(
                CodingCommandResult(
                    check_id="target-1",
                    status=CodingCheckStatus.PASSED,
                    exit_code=0,
                    duration_ms=duration_ms,
                    test_ids=("tests/test_a.py::test_a",),
                ),
            ),
            regression_result=CodingCommandResult(
                check_id="regression",
                status=CodingCheckStatus.PASSED,
                exit_code=0,
                duration_ms=duration_ms,
            ),
            semantic_results=(),
            changed_paths=(),
            tamper_findings=(),
            forbidden_path_findings=(),
            forbidden_operation_findings=(),
            final_verification_present=True,
            new_failure_ids=(),
            target_observations=(),
        )

    from types import SimpleNamespace

    def evidence(duration_ms: int) -> SimpleNamespace:
        return SimpleNamespace(
            runtime_integrity=True,
            capability_available=True,
            budget_exhausted=False,
            duration_ms=duration_ms,
            step_count=3,
            tool_call_count=2,
            model_call_count=2,
        )

    engine = CodingVerdictEngine()
    fast = engine.decide(evidence(11), observation(11))
    slow = engine.decide(evidence(9999), observation(9999))

    assert fast.oracle_observation_hash == slow.oracle_observation_hash
