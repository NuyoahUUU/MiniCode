"""Crash-consistency tests for the ToolCallLedger / Checkpoint boundary.

These tests inject controlled persistence failures at the exact points where
authoritative state would otherwise be written, then assert that the runtime
stays fail-closed:

* a tool whose ``STARTED`` checkpoint could not be persisted must never run
  its side effects;
* recovery must never report a continuation-safe boundary when an execution
  intent was recorded but its durability was lost;
* eval evidence built from such a run must be untrustworthy, never a pass.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.llm.base import BaseLLM
from minicode.llm.fake import RuleBasedLLM
from minicode.runtime.checkpoints import CheckpointBoundary
from minicode.runtime.evidence import RuntimeEvidenceError
from minicode.runtime.recovery import RunRecoveryService
from minicode.runtime.recovery_inputs import TaskVerificationInput
from minicode.runtime.recovery_models import RecoveryDisposition
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallStatus


ROOT = Path(__file__).resolve().parents[1]
BUGGY_PROJECT = ROOT / "examples" / "buggy_project"


class SequenceLLM(BaseLLM):
    provider_name = "sequence"

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        return self.responses.pop(0)


class CrashPointLLM(BaseLLM):
    """Deterministic fix_pytest driver that stops at a chosen point.

    ``stop_after`` counts successful tool results; ``None`` runs the full
    repair loop like the bundled rule-based planner.
    """

    provider_name = "crash_consistency_llm"

    def __init__(self, *, stop_after: int | None = None) -> None:
        self.stop_after = stop_after

    def select_skill(self, task, catalog):
        return "fix_pytest"

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        if self.stop_after is not None and len(steps) >= self.stop_after:
            return LLMResponse(
                thought="Stop here to simulate an interrupted run.",
                final_answer="interrupted",
            )
        return RuleBasedLLM().next_response(task, context, steps, tools)


class FailingBoundaryStore:
    """Persist every checkpoint except the requested boundary."""

    def __init__(self, inner, *, boundary: CheckpointBoundary, mode: str = "fail") -> None:
        self.inner = inner
        self.boundary = boundary
        self.mode = mode
        self.failed_saves: list[str] = []

    def save(self, snapshot):
        if snapshot.boundary is self.boundary:
            self.failed_saves.append(snapshot.boundary.value)
            if self.mode == "drop":
                return snapshot
            raise RuntimeError("simulated checkpoint durability failure")
        return self.inner.save(snapshot)

    def load(self, checkpoint_id):
        return self.inner.load(checkpoint_id)

    def load_latest(self, run_id):
        return self.inner.load_latest(run_id)

    def list_for_run(self, run_id):
        return self.inner.list_for_run(run_id)


def _prepare_repo(workspace: Path) -> None:
    shutil.rmtree(workspace, ignore_errors=True)
    shutil.copytree(BUGGY_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True, capture_output=True)


def _source(workspace: Path) -> str:
    return (workspace / "buggy_math" / "calculator.py").read_text(encoding="utf-8")


def test_side_effecting_tool_never_runs_when_started_checkpoint_is_not_durable(tmp_path):
    workspace = tmp_path / "project"
    _prepare_repo(workspace)
    original_source = _source(workspace)

    agent = Agent.create(workspace, max_steps=12)
    agent.llm = CrashPointLLM()
    failing = FailingBoundaryStore(
        agent.session.checkpoint_store,
        boundary=CheckpointBoundary.TOOL_STARTED,
    )
    agent.session.checkpoint_store = failing

    result = agent.run("fix failing pytest", persist_memory=False, approved=True)

    assert failing.failed_saves, "TOOL_STARTED save must have been attempted"
    # The side effect must not have happened.
    assert _source(workspace) == original_source
    # The trial must not be reported as a success.
    assert result.success is False
    # No side-effecting call may be recorded as completed.
    side_effecting = [
        record
        for record in agent.last_run_context.tool_calls.records
        if record.side_effect_class is not SideEffectClass.READ_ONLY
    ]
    assert side_effecting
    assert all(
        record.status
        not in {ToolCallStatus.SUCCEEDED, ToolCallStatus.STARTED}
        for record in side_effecting
    )
    assert all(
        record.error_code == "started_checkpoint_not_durable"
        for record in side_effecting
    )
    # The durability loss must be visible in the run result.
    assert result.checkpoint_degraded is True


def test_read_only_tool_still_runs_but_durability_loss_stays_visible(tmp_path):
    workspace = tmp_path / "project"
    _prepare_repo(workspace)

    agent = Agent.create(workspace)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="list once",
                tool_call=ToolCall(name="list_files", arguments={"path": "."}),
            ),
            LLMResponse(thought="done", final_answer="listed"),
        ]
    )
    failing = FailingBoundaryStore(
        agent.session.checkpoint_store,
        boundary=CheckpointBoundary.TOOL_STARTED,
    )
    agent.session.checkpoint_store = failing

    result = agent.run("summarize this repo", persist_memory=False)

    # A read-only tool has no side effect to lose, so the run may continue,
    # but the durability loss must remain visible.
    assert failing.failed_saves == ["TOOL_STARTED"]
    assert result.checkpoint_degraded is True


def test_unknown_effect_recovery_blocks_continuation_after_lost_started_save(tmp_path):
    """A crash after a swallowed STARTED failure must stay blocked.

    A side-effecting call was proposed and started, but the STARTED checkpoint
    never became durable. Recovery must not present this as a safe
    continuation boundary.
    """
    workspace = tmp_path / "project"
    _prepare_repo(workspace)

    agent = Agent.create(workspace, max_steps=12)
    agent.llm = CrashPointLLM()
    failing = FailingBoundaryStore(
        agent.session.checkpoint_store,
        boundary=CheckpointBoundary.TOOL_STARTED,
        mode="drop",
    )
    agent.session.checkpoint_store = failing

    # Stop right after the patch is applied, simulating a hard crash before
    # the run can reach a safe boundary.
    agent.llm = CrashPointLLM(stop_after=2)
    result = agent.run("fix failing pytest", persist_memory=False, approved=True)
    assert result.success is False

    recovery = RunRecoveryService(workspace)
    assessment = recovery.inspect_run(
        agent.last_run_context.state.run_id,
        TaskVerificationInput.from_bytes(b"fix failing pytest"),
    )

    assert assessment.can_prepare_continuation_plan is False
    # Any non-resumable classification is acceptable; resumability is not.
    assert assessment.disposition is not RecoveryDisposition.INACTIVE_SAFE_BOUNDARY


def test_eval_evidence_for_degraded_run_is_never_a_pass(tmp_path):
    """Eval must refuse to build a passing verdict from degraded evidence."""
    workspace = tmp_path / "project"
    _prepare_repo(workspace)

    agent = Agent.create(workspace)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="list once",
                tool_call=ToolCall(name="list_files", arguments={"path": "."}),
            ),
            LLMResponse(thought="done", final_answer="listed"),
        ]
    )
    failing = FailingBoundaryStore(
        agent.session.checkpoint_store,
        boundary=CheckpointBoundary.TOOL_STARTED,
    )
    agent.session.checkpoint_store = failing

    result = agent.run("summarize this repo", persist_memory=False)
    assert result.success is True
    assert result.checkpoint_degraded is True

    with pytest.raises(RuntimeEvidenceError):
        agent.evidence_snapshot(result)


def test_durable_started_checkpoint_keeps_normal_execution_working(tmp_path):
    """Control case: an ordinary run is unaffected by the durability gate."""
    workspace = tmp_path / "project"
    _prepare_repo(workspace)

    agent = Agent.create(workspace, max_steps=12)
    agent.llm = CrashPointLLM()

    result = agent.run("fix failing pytest", persist_memory=False, approved=True)

    assert result.success is True
    record = next(
        item
        for item in agent.last_run_context.tool_calls.records
        if item.side_effect_class is SideEffectClass.WORKSPACE_WRITE
    )
    assert record.status is ToolCallStatus.SUCCEEDED
    assert result.checkpoint_degraded is False
    assert "return sum(values) / len(values)" in _source(workspace)
