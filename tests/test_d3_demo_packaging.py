from __future__ import annotations

import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=180,
    )


def test_runtime_launcher_emits_runtime_evidence():
    result = _run([sys.executable, "examples/demo_runtime.py"])

    assert result.returncode == 0, result.stderr
    assert "Runtime Evidence" in result.stdout
    assert "checkpoint: verified" in result.stdout
    assert "tests: 4 passed" in result.stdout


def test_recovery_launcher_emits_unknown_effect_gate():
    result = _run([sys.executable, "examples/demo_recovery_safety.py"])

    assert result.returncode == 0, result.stderr
    assert "Recovery Evidence" in result.stdout
    assert "tool_state: UNKNOWN_EFFECT" in result.stdout
    assert "retry_allowed: false" in result.stdout
    assert "recovery_decision: BLOCKED" in result.stdout


def test_make_demo_delegates_to_runtime_launcher():
    result = _run(["make", "demo"])

    assert result.returncode == 0, result.stderr
    assert "Runtime Evidence" in result.stdout
    assert "tests: 4 passed" in result.stdout


def test_make_recovery_runs_recovery_launcher():
    result = _run(["make", "demo-recovery"])

    assert result.returncode == 0, result.stderr
    assert "Recovery Evidence" in result.stdout
    assert "tool_state: UNKNOWN_EFFECT" in result.stdout


def test_make_eval_creates_report_parent_and_verifies_report():
    result = _run(["make", "eval"])

    assert result.returncode == 0, result.stderr
    assert "Cases: PASSED=12" in result.stdout
    assert "Report verified:" in result.stdout
