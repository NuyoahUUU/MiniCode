"""`eval memory-utility` CLI 命令的契约测试。"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from minicode.cli import app


def test_memory_utility_cli_writes_report_and_declares_not_run(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "memory-utility",
            "--workspace",
            str(workspace),
            "--output",
            "utility.json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "BASELINE" in result.output
    assert "TREATMENT" in result.output
    assert "OFFLINE_MECHANISM_ONLY" in result.output
    assert "NOT_RUN" in result.output

    payload = json.loads((workspace / "utility.json").read_text(encoding="utf-8"))
    assert payload["evidence_scope"] == "OFFLINE_MECHANISM_ONLY"
    assert payload["live_provider_task_success_rate"] == "NOT_RUN"
    # B也无需真实模型：BASELINE 检索必须为 0。
    assert payload["arms"]["baseline"]["retrieved_count"] == 0
    assert payload["arms"]["treatment"]["retrieved_count"] > 0


def test_memory_utility_cli_rejects_absolute_output_before_execution(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "memory-utility",
            "--workspace",
            str(workspace),
            "--output",
            "/etc/utility.json",
        ],
    )

    assert result.exit_code == 2
    assert not (workspace / "utility.json").exists()
