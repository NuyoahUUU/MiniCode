from __future__ import annotations

from datetime import datetime, timezone

import pytest

from minicode.agent.models import AgentStep
from minicode.agent.state import RunState, RunStatus
from minicode.runtime.run_context import (
    PermissionStateSummary,
    RunArtifactRef,
    RunContext,
)


def _context(tmp_path) -> RunContext:
    state = RunState.create(session_id="sess_test", run_id="run_test")
    state.start()
    return RunContext.create(
        state=state,
        task="inspect repo",
        workspace=tmp_path,
        max_steps=4,
    )


def test_run_context_composes_run_state_and_owns_ordered_state(tmp_path):
    context = _context(tmp_path)

    first = context.begin_step(1)
    context.append_step(
        AgentStep(
            index=1,
            step_id=first.step_id,
            model_call_id=first.model_call_id,
            thought="inspect",
        )
    )
    context.record_skill_attempt("repo_summary")
    context.record_skill_attempt("repo_summary")
    context.record_skill_attempt("code_review")

    assert context.state.status is RunStatus.RUNNING
    assert context.state.run_id == "run_test"
    assert [step.index for step in context.steps] == [1]
    assert context.attempted_skills == ("repo_summary", "code_review")
    assert isinstance(context.steps, tuple)
    assert context.revision >= 4


def test_run_context_deduplicates_artifacts_and_exposes_read_only_snapshots(tmp_path):
    context = _context(tmp_path)
    created_at = datetime.now(timezone.utc)
    artifact = RunArtifactRef(
        artifact_id="art_1",
        tool_call_id="tool_1",
        artifact_type="read_file_output",
        sanitized_summary="README output",
        content_hash="a" * 64,
        created_at=created_at,
    )

    context.add_artifact_ref(artifact)
    context.add_artifact_ref(artifact)

    assert context.artifact_refs == (artifact,)
    with pytest.raises(AttributeError):
        context.artifact_refs.append(artifact)  # type: ignore[attr-defined]


def test_run_context_updates_permission_summary_and_terminates_via_run_state(tmp_path):
    context = _context(tmp_path)
    context.set_permission_summary(
        PermissionStateSummary(
            approved_count=1,
            denied_count=0,
            executable_tool_count=1,
            degraded_execution_count=1,
            last_decision_category="allowed",
            last_risk_level="CODE_EXECUTION",
            current_effective_isolation_label="HARDENED_PROCESS",
        )
    )

    context.terminate(
        success=False,
        status=RunStatus.FAILED,
        reason_code="tool_execution_failed",
        sanitized_reason="Tool execution failed.",
        final_answer_present=True,
    )

    assert context.state.status is RunStatus.FAILED
    assert context.state.failure_reason == "tool_execution_failed"
    assert context.termination is not None
    assert context.termination.reason_code == "tool_execution_failed"
    assert context.permission_summary.executable_tool_count == 1
    with pytest.raises(ValueError, match="terminal"):
        context.terminate(
            success=True,
            status=RunStatus.SUCCEEDED,
            reason_code="completed",
            sanitized_reason="done",
            final_answer_present=True,
        )


def test_run_context_checkpoint_sequence_and_revision_are_monotonic(tmp_path):
    context = _context(tmp_path)
    starting_revision = context.revision

    assert context.increment_checkpoint_sequence() == 1
    assert context.increment_checkpoint_sequence() == 2
    assert context.checkpoint_sequence == 2
    assert context.revision > starting_revision


def test_run_context_rejects_success_status_mismatch(tmp_path):
    context = _context(tmp_path)

    with pytest.raises(ValueError, match="success must match"):
        context.terminate(
            success=True,
            status=RunStatus.FAILED,
            reason_code="inconsistent",
            sanitized_reason="inconsistent",
            final_answer_present=False,
        )
