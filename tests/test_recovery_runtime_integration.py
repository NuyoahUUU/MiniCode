from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.llm.base import BaseLLM
from minicode.runtime.run_context import RunContext
from minicode.runtime.run_lease import (
    RunLeaseAcquireError,
    RunLeaseBackend,
    RunLeaseStatus,
)
from minicode.trace.schema import TraceCodec
from minicode.trace.validation import (
    TelemetryContractValidator,
    TelemetryValidationStatus,
)


class ObservingLLM(BaseLLM):
    provider_name = "observing"

    def __init__(self, agent: Agent) -> None:
        self.agent = agent
        self.calls = 0
        self.observed_status = None

    def select_skill(self, task, catalog):
        del task, catalog
        return None

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, steps, tools, on_text_delta
        self.calls += 1
        run_context = self.agent.last_run_context
        checkpoint = self.agent.session.checkpoint_store.load_latest(
            run_context.state.run_id
        )
        self.observed_status = self.agent.session.run_lease_manager.inspect(
            run_context.state.run_id,
            checkpoint.activity_lease,
        ).status
        return LLMResponse(thought="done", final_answer="observed")


class ExplodingLLM(BaseLLM):
    provider_name = "exploding"

    def select_skill(self, task, catalog):
        del task, catalog
        return None

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        raise RuntimeError("synthetic failure")


class InterruptingLLM(ExplodingLLM):
    def next_response(self, task, context, steps, tools, on_text_delta=None):
        raise KeyboardInterrupt


class CountingLLM(BaseLLM):
    provider_name = "counting"

    def __init__(self) -> None:
        self.calls = 0

    def select_skill(self, task, catalog):
        self.calls += 1
        return None

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        self.calls += 1
        return LLMResponse(thought="done", final_answer="unexpected")


class ArtifactLLM(BaseLLM):
    provider_name = "artifact"

    def __init__(self) -> None:
        self.calls = 0

    def select_skill(self, task, catalog):
        del task, catalog
        return None

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        del task, context, steps, tools, on_text_delta
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                thought="read",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": "README.md", "max_chars": 50_000},
                ),
            )
        return LLMResponse(thought="done", final_answer="artifact stored")


def _latest(agent: Agent):
    context = agent.last_run_context
    return agent.session.checkpoint_store.load_latest(context.state.run_id)


def test_agent_holds_lease_before_model_and_releases_after_success(tmp_path):
    agent = Agent.create(tmp_path)
    llm = ObservingLLM(agent)
    agent.llm = llm

    result = agent.run("hello", persist_memory=False)

    assert result.success
    assert llm.calls == 1
    assert llm.observed_status is RunLeaseStatus.ACTIVE
    latest = _latest(agent)
    guard = agent.session.run_lease_manager.inspect(
        result.run_id, latest.activity_lease
    )
    try:
        assert guard.status is RunLeaseStatus.INACTIVE
    finally:
        guard.close()


@pytest.mark.parametrize(
    "llm_type,error_type",
    [(ExplodingLLM, RuntimeError), (InterruptingLLM, KeyboardInterrupt)],
)
def test_agent_releases_lease_after_failure_and_cancellation(
    tmp_path,
    llm_type,
    error_type,
):
    agent = Agent.create(tmp_path)
    agent.llm = llm_type()

    with pytest.raises(error_type):
        agent.run("hello", persist_memory=False)

    latest = _latest(agent)
    guard = agent.session.run_lease_manager.inspect(
        agent.last_run_context.state.run_id,
        latest.activity_lease,
    )
    try:
        assert guard.status is RunLeaseStatus.INACTIVE
    finally:
        guard.close()


def test_lease_acquire_failure_stops_before_model_tool_and_run_started_checkpoint(
    tmp_path,
    monkeypatch,
):
    agent = Agent.create(tmp_path)
    agent.llm = CountingLLM()
    run_id = "run_forced_collision"
    active = agent.session.run_lease_manager.acquire(run_id)
    monkeypatch.setattr("minicode.agent.loop.new_run_id", lambda: run_id)

    try:
        with pytest.raises(RunLeaseAcquireError) as blocked:
            agent.run("hello", persist_memory=False)
        assert blocked.value.code == "run_lease_already_active"
        assert agent.llm.calls == 0
        assert agent.session.checkpoint_store.list_for_run(run_id) == []
        assert agent.last_run_context.state.status.value == "failed"
        assert agent.last_run_context.termination is not None
        assert agent.last_run_context.termination.reason_code == (
            "run_lease_already_active"
        )
        events = tuple(
            TraceCodec().decode_line(line)
            for line in agent.trace.path.read_text(encoding="utf-8").splitlines()
        )
        report = TelemetryContractValidator().validate(
            events,
            context=agent.last_run_context,
            checkpoints=(),
        )
        assert report.status is TelemetryValidationStatus.PASSED, report.issues
        with sqlite3.connect(agent.store.db_path) as conn:
            assert conn.execute(
                "SELECT status FROM trace_runs WHERE id = ?", (run_id,)
            ).fetchone()[0] == "failed"
    finally:
        active.release()


def test_agent_releases_lease_when_post_acquire_setup_fails(
    tmp_path,
    monkeypatch,
):
    agent = Agent.create(tmp_path)
    agent.llm = CountingLLM()
    acquired = {}
    real_acquire = agent.session.run_lease_manager.acquire

    def record_acquire(run_id):
        lease = real_acquire(run_id)
        acquired["run_id"] = run_id
        acquired["evidence"] = lease.evidence
        return lease

    def fail_set_activity_lease_evidence(self, evidence):
        del self, evidence
        raise RuntimeError("synthetic setup failure")

    monkeypatch.setattr(
        agent.session.run_lease_manager,
        "acquire",
        record_acquire,
    )
    monkeypatch.setattr(
        RunContext,
        "set_activity_lease_evidence",
        fail_set_activity_lease_evidence,
    )

    with pytest.raises(RuntimeError, match="synthetic setup failure"):
        agent.run("hello", persist_memory=False)

    guard = agent.session.run_lease_manager.inspect(
        acquired["run_id"],
        acquired["evidence"],
    )
    try:
        assert guard.status is RunLeaseStatus.INACTIVE
    finally:
        guard.close()
    assert agent.llm.calls == 0
    assert agent.last_run_context.state.status.value == "failed"
    assert agent.last_run_context.termination is not None
    assert agent.last_run_context.termination.reason_code == "agent_setup_failed"
    with sqlite3.connect(agent.store.db_path) as conn:
        assert conn.execute(
            "SELECT status FROM trace_runs WHERE id = ?",
            (acquired["run_id"],),
        ).fetchone()[0] == "failed"


def test_non_posix_lease_capability_does_not_block_normal_agent_run(
    tmp_path,
    monkeypatch,
):
    import minicode.runtime.run_lease as run_lease

    monkeypatch.setattr(run_lease, "fcntl", None)
    agent = Agent.create(tmp_path)
    agent.llm = ObservingLLM(agent)

    result = agent.run("hello", persist_memory=False)

    assert result.success
    latest = _latest(agent)
    assert latest.activity_lease.backend is RunLeaseBackend.UNAVAILABLE
    assert latest.activity_lease.recovery_capable is False
    assert agent.session.run_lease_manager.inspect(
        result.run_id, latest.activity_lease
    ).status is RunLeaseStatus.UNKNOWN


def test_lease_release_failure_is_trace_only_and_does_not_rewrite_success(
    tmp_path,
    monkeypatch,
):
    agent = Agent.create(tmp_path)
    agent.llm = ObservingLLM(agent)
    real_acquire = agent.session.run_lease_manager.acquire

    def acquire_with_failed_release(run_id):
        lease = real_acquire(run_id)

        def fail_release():
            descriptor = lease._descriptor
            lease._descriptor = None
            if descriptor is not None:
                run_lease.fcntl.flock(descriptor, run_lease.fcntl.LOCK_UN)
                __import__("os").close(descriptor)
            raise OSError("synthetic release failure")

        import minicode.runtime.run_lease as run_lease

        lease.release = fail_release
        return lease

    monkeypatch.setattr(
        agent.session.run_lease_manager,
        "acquire",
        acquire_with_failed_release,
    )

    result = agent.run("hello", persist_memory=False)

    assert result.success is True
    events = [
        json.loads(line)
        for line in agent.trace.path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        event["event_type"] == "runtime.notice"
        and event["payload"]["code"] == "run.lease_release_failed"
        for event in events
    )
    assert any(event["event_type"] == "run.completed" for event in events)


def test_agent_artifact_checkpoint_uses_stored_bytes_sha256(tmp_path):
    (tmp_path / "README.md").write_text(
        "# Demo\n" + "\n".join(f"line {index}" for index in range(1000)),
        encoding="utf-8",
    )
    agent = Agent.create(tmp_path)
    agent.llm = ArtifactLLM()

    result = agent.run(
        "/skill repo_summary read the large file",
        persist_memory=False,
    )

    assert result.success
    latest = _latest(agent)
    assert latest.artifact_refs
    reference = latest.artifact_refs[0]
    record = agent.artifact_store.get(reference.artifact_id)
    assert len(reference.content_hash) == 64
    assert reference.content_hash == record.metadata["stored_content_sha256"]
