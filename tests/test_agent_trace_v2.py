from __future__ import annotations

import json
import subprocess

import pytest

from minicode.agent.loop import Agent
from minicode.llm.base import BaseLLM
from minicode.trace.schema import TraceCodec, TraceEventV1
from minicode.trace.validation import (
    TelemetryContractValidator,
    TelemetryValidationStatus,
)


def _events(agent: Agent):
    codec = TraceCodec()
    return [
        codec.decode_line(line)
        for line in agent.trace.path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _workspace(tmp_path) -> None:
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(
        ["git", "init"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )


def _all_mapping_keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _all_mapping_keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _all_mapping_keys(item)


class _FailingLLM(BaseLLM):
    provider_name = "failing-telemetry-test"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, steps, tools, on_text_delta
        raise RuntimeError("synthetic model failure")


def test_agent_writes_only_typed_v2_events_without_runtime_content(tmp_path):
    _workspace(tmp_path)
    agent = Agent.create(tmp_path)

    result = agent.run("summarize this repo", persist_memory=False)

    events = _events(agent)
    assert events
    assert not any(isinstance(event, TraceEventV1) for event in events)
    event_types = [event.event_type.value for event in events]
    assert event_types[0] == "run.started"
    assert "skill.discovered" in event_types
    assert "skill.selected" in event_types
    assert "context.built" in event_types
    assert "model.started" in event_types
    assert "model.completed" in event_types
    assert "checkpoint.created" in event_types
    assert event_types[-1] == "run.completed"
    assert result.success is True

    serialized = agent.trace.path.read_text(encoding="utf-8")
    forbidden_keys = {
        "task",
        "prompt",
        "thought",
        "final_answer",
        "tool_call",
        "tool_result",
        "permit_id",
        "grant_id",
    }
    for line in serialized.splitlines():
        raw = json.loads(line)
        assert forbidden_keys.isdisjoint(_all_mapping_keys(raw["payload"]))
    assert "summarize this repo" not in serialized


def test_agent_tool_trace_is_a_correlated_projection_of_the_ledger(tmp_path):
    _workspace(tmp_path)
    agent = Agent.create(tmp_path)

    agent.run("summarize this repo", persist_memory=False)

    events = _events(agent)
    ledger = agent.last_run_context.tool_calls
    for record in ledger.records:
        matching = [
            event
            for event in events
            if event.tool_call_id == record.tool_call_id
            and event.event_type.value.startswith("tool.")
        ]
        event_types = [event.event_type.value for event in matching]
        assert event_types[0] == "tool.proposed"
        assert "tool.started" in event_types
        assert event_types[-1] in {
            "tool.completed",
            "tool.failed",
            "tool.cancelled",
        }
        assert all(event.step_id == record.step_id for event in matching)
        assert all(
            event.model_call_id == record.parent_model_call_id for event in matching
        )


def test_agent_model_and_checkpoint_events_have_complete_sequences(tmp_path):
    _workspace(tmp_path)
    agent = Agent.create(tmp_path)

    agent.run("summarize this repo", persist_memory=False)

    events = _events(agent)
    assert [event.event_sequence for event in events] == list(
        range(1, len(events) + 1)
    )
    model_started = [event for event in events if event.event_type == "model.started"]
    model_completed = [
        event for event in events if event.event_type == "model.completed"
    ]
    assert [event.model_call_id for event in model_started] == [
        event.model_call_id for event in model_completed
    ]
    assert all(event.duration_ms is not None for event in model_completed)

    checkpoints = [
        event.payload.sequence
        for event in events
        if event.event_type == "checkpoint.created"
    ]
    assert checkpoints == list(range(1, len(checkpoints) + 1))


def test_agent_trace_satisfies_telemetry_contract_against_authorities(tmp_path):
    _workspace(tmp_path)
    agent = Agent.create(tmp_path)

    agent.run("summarize this repo", persist_memory=False)

    assert agent.last_run_context is not None
    report = TelemetryContractValidator().validate(
        _events(agent),
        context=agent.last_run_context,
        checkpoints=tuple(
            agent.session.checkpoint_store.list_for_run(
                agent.last_run_context.state.run_id
            )
        ),
    )
    assert report.status is TelemetryValidationStatus.PASSED, report.issues


def test_failed_agent_trace_satisfies_run_lifecycle_contract(tmp_path):
    _workspace(tmp_path)
    agent = Agent.create(tmp_path)
    agent.llm = _FailingLLM()

    with pytest.raises(RuntimeError, match="synthetic model failure"):
        agent.run("hello", persist_memory=False)

    assert agent.last_run_context is not None
    report = TelemetryContractValidator().validate(
        _events(agent),
        context=agent.last_run_context,
        checkpoints=tuple(
            agent.session.checkpoint_store.list_for_run(
                agent.last_run_context.state.run_id
            )
        ),
    )
    assert report.status is TelemetryValidationStatus.PASSED, report.issues
