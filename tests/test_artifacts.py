from __future__ import annotations

import hashlib
import json
import subprocess

from typer.testing import CliRunner

from minicode.agent.loop import Agent
from minicode.agent.models import ToolCall, ToolResult
from minicode.cli import app
from minicode.context.artifact_store import ArtifactStore
from minicode.context.compressor import ContextCompressor
from minicode.memory.store import SQLiteStore


def _artifact_store(tmp_path):
    store = SQLiteStore(tmp_path)
    store.initialize()
    return ArtifactStore(tmp_path, store)


def test_artifact_store_writes_file_and_sqlite_metadata(tmp_path):
    artifact_store = _artifact_store(tmp_path)

    record = artifact_store.write_text(
        artifact_type="test_output",
        content="hello artifact",
        summary="small test artifact",
        metadata={"source": "unit-test"},
    )

    assert record.id.startswith("art_")
    assert artifact_store.read_text(record.id) == "hello artifact"
    listed = artifact_store.list()
    assert listed[0].id == record.id
    assert listed[0].metadata["source"] == "unit-test"
    assert listed[0].metadata["stored_size_bytes"] == len(b"hello artifact")
    assert (
        listed[0].metadata["stored_content_sha256"]
        == hashlib.sha256(b"hello artifact").hexdigest()
    )


def test_context_compressor_externalizes_large_tool_outputs(tmp_path):
    artifact_store = _artifact_store(tmp_path)
    compressor = ContextCompressor(artifact_store)
    raw = "\n".join(
        [f"line {index}: normal output" for index in range(250)]
        + ["ERROR: final failure"]
    )

    for tool_name in [
        "read_file",
        "grep_code",
        "run_command",
        "read_skill_resource",
    ]:
        result = compressor.compress(
            ToolCall(name=tool_name, arguments={"path": "big.txt"}),
            ToolResult(name=tool_name, ok=True, content=raw),
        )

        assert result.raw_output_artifact_id is not None
        assert result.raw_output_artifact_id in result.content
        assert len(result.content.encode("utf-8")) <= 4000
        assert "[compressed observation]" in result.content
        assert "ERROR: final failure" in artifact_store.read_text(
            result.raw_output_artifact_id
        )


def test_agent_trace_records_artifact_id_for_large_read_file(tmp_path):
    (tmp_path / "README.md").write_text(
        "# Big Demo\n\n" + "\n".join(f"section line {i}" for i in range(800)),
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = \"big-demo\"\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    result = Agent.create(tmp_path).run("summarize this repo")

    compressed_steps = [
        step
        for step in result.steps
        if step.tool_result and step.tool_result.raw_output_artifact_id
    ]
    assert compressed_steps
    artifact_id = compressed_steps[0].tool_result.raw_output_artifact_id
    assert artifact_id is not None
    assert (tmp_path / ".minicode" / "artifacts" / f"{artifact_id}.txt").exists()

    trace_events = [
        json.loads(line)
        for line in (tmp_path / result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    compacted = [
        event for event in trace_events if event["event_type"] == "context.compacted"
    ]
    assert any(event["payload"]["artifact_id"] == artifact_id for event in compacted)
    tool_events = [event for event in trace_events if event["event_type"] == "tool.completed"]
    assert any(artifact_id in event["payload"]["artifact_ids"] for event in tool_events)
    assert "[compressed observation]" not in json.dumps(trace_events)


def test_artifacts_cli_list_and_show(tmp_path):
    artifact_store = _artifact_store(tmp_path)
    record = artifact_store.write_text(
        artifact_type="cli_output",
        content="full artifact content",
        summary="cli test artifact",
    )
    runner = CliRunner()

    listed = runner.invoke(app, ["artifacts", "list", "--workspace", str(tmp_path)])
    assert listed.exit_code == 0
    assert record.id in listed.output
    assert "cli test artifact" in listed.output

    shown = runner.invoke(
        app,
        ["artifacts", "show", record.id, "--workspace", str(tmp_path)],
    )
    assert shown.exit_code == 0
    assert "full artifact content" in shown.output
    assert '"type": "cli_output"' in shown.output
