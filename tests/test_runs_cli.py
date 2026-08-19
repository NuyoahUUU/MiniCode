from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from minicode.agent.state import RunState
from minicode.cli import app
from minicode.memory.store import SQLiteStore
from minicode.runtime.checkpoints import (
    CheckpointBoundary,
    CheckpointCodec,
    SQLiteCheckpointStore,
)
from minicode.runtime.run_context import RunContext
from minicode.runtime.run_lease import RunLeaseManager
from minicode.runtime.tool_ledger import SideEffectClass
from minicode.security.redaction import Redactor


runner = CliRunner()


def _persist_run(
    tmp_path: Path,
    *,
    keep_lease: bool = False,
    started_tool: bool = False,
):
    store = SQLiteStore(tmp_path)
    store.initialize()
    store.start_run("inspect repo", "trace.jsonl", run_id="run_cli")
    state = RunState.create(session_id="sess_cli", run_id="run_cli")
    state.start()
    context = RunContext.create(
        state=state,
        task="inspect repo",
        workspace=tmp_path,
        max_steps=5,
    )
    lease = RunLeaseManager(tmp_path).acquire("run_cli")
    context.set_activity_lease_evidence(lease.evidence)
    boundary = CheckpointBoundary.RUN_STARTED
    if started_tool:
        identity = context.begin_step(1)
        context.tool_calls.propose(
            tool_call_id="tool_cli_unknown",
            step_id=identity.step_id,
            parent_model_call_id=identity.model_call_id,
            tool_name="read_file",
            normalized_arguments_hash="a" * 64,
            sanitized_arguments_summary="path README.md",
            permission_classification="READ_ONLY",
            side_effect_class=SideEffectClass.READ_ONLY,
        )
        context.tool_calls.mark_ready("tool_cli_unknown")
        context.tool_calls.mark_started("tool_cli_unknown")
        boundary = CheckpointBoundary.TOOL_STARTED
    checkpoint = CheckpointCodec().snapshot_from_context(
        context,
        boundary=boundary,
        sequence=context.increment_checkpoint_sequence(),
        previous_checkpoint_id=None,
        redactor=Redactor(),
    )
    SQLiteCheckpointStore(store.db_path).save(checkpoint)
    if not keep_lease:
        lease.release()
    return store, lease


def _file_snapshot(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def _database_snapshot(path: Path) -> dict[str, list[tuple]]:
    with sqlite3.connect(path) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
            if not row[0].startswith("sqlite_")
        ]
        return {
            table: conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for table in tables
        }


def test_runs_list_inspect_and_plan_are_read_only(tmp_path):
    store, _ = _persist_run(tmp_path)
    task_file = tmp_path / "task.txt"
    task_file.write_bytes(b"inspect repo")
    db_before = _database_snapshot(store.db_path)
    skills_before = _file_snapshot(tmp_path / ".minicode" / "skills")
    artifacts_before = _file_snapshot(tmp_path / ".minicode" / "artifacts")
    traces_before = _file_snapshot(tmp_path / ".minicode" / "traces")

    listed = runner.invoke(app, ["runs", "list", "--workspace", str(tmp_path)])
    inspected = runner.invoke(
        app,
        [
            "runs",
            "inspect",
            "run_cli",
            "--workspace",
            str(tmp_path),
            "--task-file",
            str(task_file),
            "--json",
        ],
    )
    planned = runner.invoke(
        app,
        [
            "runs",
            "plan",
            "run_cli",
            "--workspace",
            str(tmp_path),
            "--task-file",
            str(task_file),
            "--json",
        ],
    )

    assert listed.exit_code == 0
    assert "run_cli" in listed.stdout
    assert inspected.exit_code == 0
    assert json.loads(inspected.stdout)["can_prepare_continuation_plan"] is True
    assert planned.exit_code == 0
    assert json.loads(planned.stdout)["executable"] is False
    assert _database_snapshot(store.db_path) == db_before
    assert _file_snapshot(tmp_path / ".minicode" / "skills") == skills_before
    assert _file_snapshot(tmp_path / ".minicode" / "artifacts") == artifacts_before
    assert _file_snapshot(tmp_path / ".minicode" / "traces") == traces_before


def test_runs_inspect_exit_codes_for_active_unknown_corrupt_and_missing(tmp_path):
    store, lease = _persist_run(tmp_path, keep_lease=True)
    active = runner.invoke(
        app,
        ["runs", "inspect", "run_cli", "--workspace", str(tmp_path), "--json"],
    )
    assert active.exit_code == 5
    lease.release()

    lease_path = tmp_path / ".minicode" / "leases" / "run_cli.lock"
    lease_path.unlink()
    unknown = runner.invoke(
        app,
        ["runs", "inspect", "run_cli", "--workspace", str(tmp_path), "--json"],
    )
    assert unknown.exit_code == 6

    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE run_checkpoints SET payload_json = '{broken'")
    corrupt = runner.invoke(
        app,
        ["runs", "inspect", "run_cli", "--workspace", str(tmp_path), "--json"],
    )
    assert corrupt.exit_code == 4

    missing = runner.invoke(
        app,
        ["runs", "inspect", "run_missing", "--workspace", str(tmp_path)],
    )
    assert missing.exit_code == 2


def test_runs_unknown_effect_and_task_mismatch_exit_three(tmp_path):
    _persist_run(tmp_path, started_tool=True)
    mismatch_file = tmp_path / "task.txt"
    mismatch_file.write_bytes(b"different task")

    unknown_effect = runner.invoke(
        app,
        [
            "runs",
            "inspect",
            "run_cli",
            "--workspace",
            str(tmp_path),
            "--task-stdin",
            "--json",
        ],
        input="inspect repo",
    )
    mismatch = runner.invoke(
        app,
        [
            "runs",
            "plan",
            "run_cli",
            "--workspace",
            str(tmp_path),
            "--task-file",
            str(mismatch_file),
        ],
    )

    assert unknown_effect.exit_code == 3
    assert json.loads(unknown_effect.stdout)["disposition"] == "BLOCKED_UNKNOWN_EFFECT"
    assert mismatch.exit_code == 3
    assert "different task" not in mismatch.stdout


def test_runs_plan_requires_non_shell_history_task_input(tmp_path):
    _persist_run(tmp_path)

    result = runner.invoke(
        app,
        ["runs", "plan", "run_cli", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 2
    assert "--task-file" in result.stdout
    assert "--task-stdin" in result.stdout


def test_blocked_runs_plan_json_emits_redacted_assessment_json(tmp_path):
    _persist_run(tmp_path, started_tool=True)

    result = runner.invoke(
        app,
        [
            "runs",
            "plan",
            "run_cli",
            "--workspace",
            str(tmp_path),
            "--task-stdin",
            "--json",
        ],
        input="inspect repo",
    )

    assert result.exit_code == 3
    assert json.loads(result.stdout)["disposition"] == "BLOCKED_UNKNOWN_EFFECT"


def test_runs_list_redacts_database_status(tmp_path):
    store, _ = _persist_run(tmp_path)
    sentinel = "token=synthetic-list-status-sentinel"
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE trace_runs SET status = ? WHERE id = 'run_cli'",
            (sentinel,),
        )

    result = runner.invoke(
        app,
        ["runs", "list", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "synthetic-list-status-sentinel" not in result.stdout


def test_runs_output_never_contains_sensitive_task_plaintext(tmp_path):
    sentinel = "token=synthetic-cli-sentinel-value"
    store = SQLiteStore(tmp_path)
    store.initialize()
    store.start_run(sentinel, "trace.jsonl", run_id="run_sensitive")

    result = runner.invoke(
        app,
        ["runs", "inspect", "run_sensitive", "--workspace", str(tmp_path), "--json"],
    )

    assert result.exit_code == 3
    assert "synthetic-cli-sentinel-value" not in result.stdout
