from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.llm.base import BaseLLM
from minicode.repair.pytest_analyzer import PytestFailureAnalyzer
from minicode.runtime.checkpoints import CheckpointBoundary
from minicode.runtime.tool_ledger import RecoveryState, ToolCallStatus
from minicode.tools.file_tools import ListFilesTool
from minicode.trace.schema import TraceEventType


class SequenceLLM(BaseLLM):
    provider_name = "sequence"

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        return self.responses.pop(0)


class InterruptingLLM(BaseLLM):
    provider_name = "interrupting"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        raise KeyboardInterrupt


class ExplodingLLM(BaseLLM):
    provider_name = "exploding"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        raise RuntimeError("api_key=sk-abcdefghijklmnopqrstuv")


class FailingCheckpointStore:
    def save(self, snapshot):
        del snapshot
        raise RuntimeError("token=synthetic-checkpoint-secret")

    def load(self, checkpoint_id):
        raise KeyError(checkpoint_id)

    def load_latest(self, run_id):
        del run_id
        return None

    def list_for_run(self, run_id):
        del run_id
        return []


class ReroutingLLM(BaseLLM):
    provider_name = "rerouting"

    def __init__(self) -> None:
        self.selection_calls = 0

    def select_skill(self, task, catalog):
        del task, catalog
        self.selection_calls += 1
        return "repo_summary" if self.selection_calls == 1 else "code_review"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, tools, on_text_delta
        if self.selection_calls >= 2:
            return LLMResponse(thought="done", final_answer="rerouted")
        return LLMResponse(
            thought="list",
            tool_call=ToolCall(name="list_files", arguments={"path": "."}),
        )


class CheckpointObservingListFilesTool(ListFilesTool):
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.observed_boundary: str | None = None

    def run(self, context, args):
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT boundary FROM run_checkpoints "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        self.observed_boundary = str(row[0]) if row else None
        return super().run(context, args)


def _prepare_repo(tmp_path: Path, *, large: bool = False) -> None:
    content = "# Demo\n"
    if large:
        content += "\n".join(f"section {index}" for index in range(900))
    (tmp_path / "README.md").write_text(content, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)


def _db_payloads(tmp_path: Path, run_id: str) -> list[dict]:
    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        rows = conn.execute(
            "SELECT payload_json FROM run_checkpoints "
            "WHERE run_id = ? ORDER BY sequence",
            (run_id,),
        ).fetchall()
    return [json.loads(row[0]) for row in rows]


def _trace_events(agent: Agent) -> list[dict]:
    return [
        json.loads(line)
        for line in agent.trace.path.read_text(encoding="utf-8").splitlines()
    ]


def test_rule_based_run_writes_auditable_checkpoint_boundaries(tmp_path):
    _prepare_repo(tmp_path)
    agent = Agent.create(tmp_path)

    result = agent.run("summarize this repo", persist_memory=False)

    assert result.success
    assert agent.last_run_context is not None
    assert result.run_id == agent.last_run_context.state.run_id
    boundaries = [
        item.boundary
        for item in agent.session.checkpoint_store.list_for_run(result.run_id)
    ]
    assert boundaries[0] is CheckpointBoundary.RUN_STARTED
    assert CheckpointBoundary.SKILL_ACTIVATED in boundaries
    assert CheckpointBoundary.TOOL_STARTED in boundaries
    assert CheckpointBoundary.TOOL_TERMINAL in boundaries
    assert boundaries[-1] is CheckpointBoundary.RUN_SUCCEEDED
    assert [
        item.sequence
        for item in agent.session.checkpoint_store.list_for_run(result.run_id)
    ] == list(range(1, len(boundaries) + 1))
    assert all(
        item.status is ToolCallStatus.SUCCEEDED
        for item in agent.last_run_context.tool_calls.records
    )
    checkpoint_events = [
        event for event in _trace_events(agent) if event["event_type"] == "checkpoint.created"
    ]
    assert checkpoint_events
    assert all("payload_json" not in event["payload"] for event in checkpoint_events)


def test_tool_started_checkpoint_is_durable_before_real_tool_invoke(tmp_path):
    _prepare_repo(tmp_path)
    agent = Agent.create(tmp_path)
    observing_tool = CheckpointObservingListFilesTool(agent.store.db_path)
    agent.registry._tools["list_files"] = observing_tool

    result = agent.run("summarize this repo", persist_memory=False)

    assert result.success
    assert observing_tool.observed_boundary == "TOOL_STARTED"


def test_skill_reroute_updates_same_context_and_writes_reroute_boundary(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    agent = Agent.create(tmp_path, max_steps=6)
    agent.llm = ReroutingLLM()

    result = agent.run("summarize this repo", persist_memory=False)

    assert result.success
    assert result.final_answer == "rerouted"
    assert agent.last_run_context.attempted_skills == (
        "repo_summary",
        "code_review",
    )
    assert agent.last_run_context.active_skill.activation_revision == 2
    boundaries = [
        item.boundary
        for item in agent.session.checkpoint_store.list_for_run(result.run_id)
    ]
    assert CheckpointBoundary.SKILL_ACTIVATED in boundaries
    assert CheckpointBoundary.SKILL_REROUTED in boundaries


def test_slash_command_skill_activation_records_selection_source(tmp_path):
    _prepare_repo(tmp_path)
    agent = Agent.create(tmp_path)

    result = agent.run("/summary", persist_memory=False)

    assert result.success
    assert agent.last_run_context.active_skill.selection_source == "slash_command"


def test_permission_denial_and_validation_failure_are_terminal_ledger_records(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="unsafe",
                tool_call=ToolCall(
                    name="run_command",
                    arguments={"command": "sudo ls"},
                ),
            ),
            LLMResponse(thought="done", final_answer="not executed"),
        ]
    )

    denied = agent.run("run command sudo ls", persist_memory=False)

    assert not denied.success
    assert agent.last_run_context is not None
    assert agent.last_run_context.tool_calls.records[0].status is ToolCallStatus.REJECTED
    assert agent.last_run_context.tool_calls.records[0].error_code == "permission_denied"
    denied_payloads = _db_payloads(tmp_path, denied.run_id)
    assert denied_payloads[-1]["boundary"] == "RUN_FAILED"
    assert any(item["boundary"] == "TOOL_TERMINAL" for item in denied_payloads)

    invalid_agent = Agent.create(tmp_path)
    invalid_agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="invalid",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": "README.md", "max_chars": "10"},
                ),
            )
        ]
    )
    invalid = invalid_agent.run("review current code", persist_memory=False)

    assert not invalid.success
    record = invalid_agent.last_run_context.tool_calls.records[0]
    assert record.status is ToolCallStatus.REJECTED
    assert record.error_code == "strict_schema_validation_failed"
    assert not hasattr(record, "raw_arguments")
    assert invalid_agent.last_run_context.termination.last_tool_call_id == (
        record.tool_call_id
    )
    assert invalid_agent.last_run_context.termination.last_step_id == record.step_id


def test_tool_failure_remains_failed_and_started_checkpoint_has_recovery_evidence(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="read missing",
                tool_call=ToolCall(name="read_file", arguments={"path": "missing.py"}),
            ),
            LLMResponse(thought="done", final_answer="finished"),
        ]
    )

    result = agent.run("review current code", persist_memory=False)

    record = agent.last_run_context.tool_calls.records[0]
    assert record.status is ToolCallStatus.FAILED
    assert record.result_ok is False
    assert not result.success
    payloads = _db_payloads(tmp_path, result.run_id)
    started = next(item for item in payloads if item["boundary"] == "TOOL_STARTED")
    started_record = started["tool_calls"][0]
    assert started_record["status"] == "STARTED"
    assert (
        agent.last_run_context.tool_calls.classify_recovery_state(
            agent.last_run_context.tool_calls.get(record.tool_call_id).model_copy(
                update={"status": ToolCallStatus.STARTED, "finished_at": None}
            )
        ).state
        is RecoveryState.UNKNOWN_EFFECT
    )


def test_known_tool_result_is_terminal_even_if_postprocessing_raises(
    tmp_path,
    monkeypatch,
):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="list",
                tool_call=ToolCall(name="list_files", arguments={"path": "."}),
            )
        ]
    )

    def fail_postprocessing(tool_call, result):
        del tool_call, result
        raise RuntimeError("postprocessing failed")

    monkeypatch.setattr(agent.context_compressor, "compress", fail_postprocessing)

    with pytest.raises(RuntimeError, match="postprocessing failed"):
        agent.run("summarize this repo", persist_memory=False)

    record = agent.last_run_context.tool_calls.records[0]
    assert record.status is ToolCallStatus.SUCCEEDED
    boundaries = [
        item.boundary
        for item in agent.session.checkpoint_store.list_for_run(
            agent.last_run_context.state.run_id
        )
    ]
    assert CheckpointBoundary.TOOL_TERMINAL in boundaries
    assert boundaries[-1] is CheckpointBoundary.RUN_FAILED


def test_failed_test_result_is_terminal_when_failure_analysis_raises(
    tmp_path,
    monkeypatch,
):
    (tmp_path / "test_failure.py").write_text(
        "def test_failure():\n    assert False\n",
        encoding="utf-8",
    )
    agent = Agent.create(tmp_path)

    def fail_analysis(self, output):
        del self, output
        raise RuntimeError("analysis failed")

    monkeypatch.setattr(PytestFailureAnalyzer, "analyze", fail_analysis)

    with pytest.raises(RuntimeError, match="analysis failed"):
        agent.run("fix failing pytest", persist_memory=False, approved=True)

    record = agent.last_run_context.tool_calls.records[0]
    assert record.status is ToolCallStatus.FAILED
    assert CheckpointBoundary.TOOL_TERMINAL in [
        item.boundary
        for item in agent.session.checkpoint_store.list_for_run(
            agent.last_run_context.state.run_id
        )
    ]


def test_artifact_lookup_failure_does_not_strand_known_tool_result(
    tmp_path,
    monkeypatch,
):
    (tmp_path / "README.md").write_text("x" * 5000, encoding="utf-8")
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="read",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": "README.md", "max_chars": 10000},
                ),
            )
        ]
    )

    def fail_lookup(artifact_id):
        del artifact_id
        raise RuntimeError("artifact lookup failed")

    monkeypatch.setattr(agent.artifact_store, "get", fail_lookup)

    with pytest.raises(RuntimeError, match="artifact lookup failed"):
        agent.run("review current code", persist_memory=False)

    record = agent.last_run_context.tool_calls.records[0]
    assert record.status is ToolCallStatus.SUCCEEDED
    assert CheckpointBoundary.TOOL_TERMINAL in [
        item.boundary
        for item in agent.session.checkpoint_store.list_for_run(
            agent.last_run_context.state.run_id
        )
    ]

def test_artifact_ref_survives_in_run_context_and_terminal_checkpoint(tmp_path):
    _prepare_repo(tmp_path, large=True)
    agent = Agent.create(tmp_path)

    result = agent.run("summarize this repo", persist_memory=False)

    assert result.success
    assert agent.last_run_context.artifact_refs
    latest = agent.session.checkpoint_store.load_latest(result.run_id)
    assert latest is not None
    assert {item.artifact_id for item in latest.artifact_refs} == {
        item.artifact_id for item in agent.last_run_context.artifact_refs
    }
    assert all(not hasattr(item, "body") for item in latest.artifact_refs)


def test_agent_exception_and_cancellation_write_terminal_checkpoints(tmp_path):
    exploding = Agent.create(tmp_path)
    exploding.llm = ExplodingLLM()
    with pytest.raises(RuntimeError):
        exploding.run("hello", persist_memory=False)
    failed = exploding.session.checkpoint_store.load_latest(
        exploding.last_run_context.state.run_id
    )
    assert failed is not None
    assert failed.boundary is CheckpointBoundary.RUN_FAILED
    assert "sk-abcdefghijklmnopqrstuv" not in json.dumps(
        failed.model_dump(mode="json")
    )

    interrupted = Agent.create(tmp_path)
    interrupted.llm = InterruptingLLM()
    with pytest.raises(KeyboardInterrupt):
        interrupted.run("hello", persist_memory=False)
    cancelled = interrupted.session.checkpoint_store.load_latest(
        interrupted.last_run_context.state.run_id
    )
    assert cancelled is not None
    assert cancelled.boundary is CheckpointBoundary.RUN_CANCELLED


def test_checkpoint_failure_is_degraded_and_does_not_change_run_result(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    agent = Agent.create(tmp_path)
    agent.session.checkpoint_store = FailingCheckpointStore()
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="list once",
                tool_call=ToolCall(name="list_files", arguments={"path": "."}),
            ),
            LLMResponse(thought="done", final_answer="completed"),
        ]
    )

    result = agent.run("summarize this repo", persist_memory=False)

    assert result.success
    assert len(result.steps) == 1
    assert result.checkpoint_degraded is True
    assert agent.last_run_context.checkpoint_degraded is True
    failed_events = [
        event for event in _trace_events(agent) if event["event_type"] == "checkpoint.failed"
    ]
    assert failed_events
    serialized = json.dumps(failed_events)
    assert "synthetic-checkpoint-secret" not in serialized
    assert "[REDACTED:" in serialized


def test_loaded_checkpoint_never_restores_execution_permission(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [LLMResponse(thought="done", final_answer="completed")]
    )
    result = agent.run("hello", persist_memory=False)
    loaded = agent.session.checkpoint_store.load_latest(result.run_id)
    assert loaded is not None

    direct = agent.registry.execute(
        ToolCall(name="run_tests", arguments={"path": "."}),
        workspace=tmp_path,
        policy=agent.policy,
        approved=True,
        session_id=loaded.session_id,
        run_id=loaded.run_id,
        tool_call_id="tool_after_load",
    )

    assert direct.ok is False
    assert direct.data["error_code"] == "execution_authorization_required"
    payload = json.dumps(loaded.model_dump(mode="json"))
    assert "ExecutionPermit" not in payload
    assert "ApprovalGrant" not in payload
    assert "permit_id" not in payload


def test_run_started_checkpoint_survives_trace_projection_failure(
    tmp_path,
    monkeypatch,
):
    agent = Agent.create(tmp_path)
    original_record = agent.trace.record

    def fail_run_started(event_type, payload, **correlation):
        if event_type is TraceEventType.RUN_STARTED:
            raise RuntimeError("synthetic run Trace failure")
        return original_record(event_type, payload, **correlation)

    monkeypatch.setattr(agent.trace, "record", fail_run_started)

    with pytest.raises(RuntimeError, match="synthetic run Trace failure"):
        agent.run("hello", persist_memory=False)

    boundaries = [
        snapshot.boundary
        for snapshot in agent.session.checkpoint_store.list_for_run(
            agent.last_run_context.state.run_id
        )
    ]
    assert CheckpointBoundary.RUN_STARTED in boundaries


def test_tool_proposed_checkpoint_survives_trace_projection_failure(
    tmp_path,
    monkeypatch,
):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="list once",
                tool_call=ToolCall(name="list_files", arguments={"path": "."}),
            )
        ]
    )
    original_projection = agent.trace.record_projection
    failed = False

    def fail_tool_proposed(projection):
        nonlocal failed
        if not failed and projection.event_type is TraceEventType.TOOL_PROPOSED:
            failed = True
            raise RuntimeError("synthetic Tool Trace failure")
        return original_projection(projection)

    monkeypatch.setattr(agent.trace, "record_projection", fail_tool_proposed)

    with pytest.raises(RuntimeError, match="synthetic Tool Trace failure"):
        agent.run("summarize this repo", persist_memory=False)

    boundaries = [
        snapshot.boundary
        for snapshot in agent.session.checkpoint_store.list_for_run(
            agent.last_run_context.state.run_id
        )
    ]
    assert CheckpointBoundary.TOOL_PROPOSED in boundaries
