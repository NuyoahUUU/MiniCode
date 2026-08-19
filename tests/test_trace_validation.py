from __future__ import annotations

from datetime import datetime, timezone

from minicode.agent.models import AgentStep
from minicode.agent.state import RunState, RunStatus
from minicode.runtime.checkpoints import CheckpointBoundary, CheckpointCodec
from minicode.runtime.run_context import RunContext
from minicode.runtime.run_lease import RunLeaseCheckpointEvidence
from minicode.runtime.tool_ledger import SideEffectClass
from minicode.security.redaction import Redactor
from minicode.trace.logger import JSONLTraceLogger
from minicode.trace.projection import (
    project_checkpoint,
    project_run_terminal,
    project_tool_call,
)
from minicode.trace.schema import (
    TRACE_EVENT_V2_ADAPTER,
    ContextCompactedPayload,
    PermissionRequestedPayload,
    RunStartedPayload,
    RuntimeNoticePayload,
    TraceCodec,
    TraceEventType,
)
from minicode.trace.validation import (
    TelemetryContractValidator,
    TelemetryValidationStatus,
)


NOW = datetime(2026, 7, 14, 9, 30, tzinfo=timezone.utc)


def _context(tmp_path) -> RunContext:
    state = RunState.create(session_id="sess_validate", run_id="run_validate")
    state.start()
    context = RunContext.create(
        state=state,
        task="safe task",
        workspace=tmp_path,
        max_steps=2,
    )
    context.set_activity_lease_evidence(RunLeaseCheckpointEvidence.unavailable())
    return context


def _complete_run(tmp_path):
    context = _context(tmp_path)
    logger = JSONLTraceLogger.create(tmp_path, session_id=context.state.session_id)
    logger.bind_run(context.state.run_id)
    logger.record(
        TraceEventType.RUN_STARTED,
        RunStartedPayload(
            max_steps=2,
            provider="rule_based",
            model="rule-based-v1",
            effective_isolation="HARDENED_PROCESS",
            recovery_capable=True,
        ),
    )
    identity = context.begin_step(1)
    proposed = context.tool_calls.propose(
        tool_call_id="tool_validate",
        step_id=identity.step_id,
        parent_model_call_id=identity.model_call_id,
        tool_name="list_files",
        normalized_arguments_hash="a" * 64,
        sanitized_arguments_summary="path='.'",
        permission_classification="READ_ONLY",
        side_effect_class=SideEffectClass.READ_ONLY,
        proposed_at=NOW,
    )
    logger.record_projection(project_tool_call(proposed))
    context.tool_calls.mark_ready("tool_validate")
    started = context.tool_calls.mark_started("tool_validate")
    logger.record_projection(project_tool_call(started))
    terminal = context.tool_calls.mark_succeeded("tool_validate")
    logger.record_projection(project_tool_call(terminal))
    context.append_step(
        AgentStep(
            index=1,
            step_id=identity.step_id,
            model_call_id=identity.model_call_id,
            thought="List files.",
            tool_call_id="tool_validate",
        )
    )
    sequence = context.increment_checkpoint_sequence()
    snapshot = CheckpointCodec().snapshot_from_context(
        context,
        boundary=CheckpointBoundary.TOOL_TERMINAL,
        sequence=sequence,
        previous_checkpoint_id=None,
        redactor=Redactor(),
    )
    logger.record_projection(project_checkpoint(snapshot))
    context.terminate(
        success=True,
        status=RunStatus.SUCCEEDED,
        reason_code="completed",
        sanitized_reason="Run completed.",
        final_answer_present=True,
    )
    logger.record_projection(project_run_terminal(context))
    codec = TraceCodec()
    events = tuple(
        codec.decode_line(line)
        for line in logger.path.read_text(encoding="utf-8").splitlines()
    )
    return context, snapshot, events


def test_validation_passes_complete_run_tool_checkpoint_and_correlations(tmp_path):
    context, snapshot, events = _complete_run(tmp_path)

    report = TelemetryContractValidator().validate(
        events,
        context=context,
        checkpoints=(snapshot,),
    )

    assert report.status is TelemetryValidationStatus.PASSED
    assert report.issues == ()
    assert report.run_event_count == len(events)
    assert report.tool_call_count == 1
    assert report.checkpoint_count == 1


def test_validation_reports_lifecycle_checkpoint_and_correlation_drift(tmp_path):
    context, snapshot, events = _complete_run(tmp_path)
    proposed = next(
        event for event in events if event.event_type is TraceEventType.TOOL_PROPOSED
    )
    corrupted = proposed.model_copy(
        update={
            "model_call_id": "model_wrong",
            "event_sequence": 99,
            "payload": proposed.payload.model_copy(
                update={"normalized_arguments_hash": "f" * 64}
            ),
        }
    )
    terminal = next(
        event for event in events if event.event_type is TraceEventType.RUN_COMPLETED
    )
    corrupted_terminal = terminal.model_copy(
        update={
            "payload": terminal.payload.model_copy(
                update={"termination_code": "wrong"}
            )
        }
    )
    incomplete = tuple(
        corrupted
        if event.event_id == proposed.event_id
        else corrupted_terminal
        if event.event_id == terminal.event_id
        else event
        for event in events
        if event.event_type is not TraceEventType.TOOL_STARTED
    )

    report = TelemetryContractValidator().validate(
        incomplete,
        context=context,
        checkpoints=(snapshot.model_copy(update={"payload_hash": "b" * 64}),),
    )

    codes = {issue.code for issue in report.issues}
    assert report.status is TelemetryValidationStatus.FAILED
    assert "trace_event_sequence_incomplete" in codes
    assert "tool_lifecycle_incomplete" in codes
    assert "tool_projection_mismatch" in codes
    assert "run_terminal_projection_mismatch" in codes
    assert "event_model_call_correlation_mismatch" in codes
    assert "checkpoint_projection_mismatch" in codes


def test_validation_rejects_mixed_run_events(tmp_path):
    context, snapshot, events = _complete_run(tmp_path)
    mixed = events[0].model_copy(update={"run_id": "run_other"})

    report = TelemetryContractValidator().validate(
        (mixed, *events[1:]),
        context=context,
        checkpoints=(snapshot,),
    )

    assert report.status is TelemetryValidationStatus.FAILED
    assert any(issue.code == "event_run_correlation_mismatch" for issue in report.issues)


def test_validation_skips_when_telemetry_capability_is_unavailable(tmp_path):
    context = _context(tmp_path)

    report = TelemetryContractValidator().validate(
        (),
        context=context,
        capability_available=False,
        skip_reason="trace_v2_unavailable",
    )

    assert report.status is TelemetryValidationStatus.SKIPPED
    assert report.skip_reason == "trace_v2_unavailable"


def test_validation_requires_complete_model_and_tool_correlations(tmp_path):
    context, snapshot, events = _complete_run(tmp_path)
    stripped = tuple(
        event.model_copy(
            update={"step_id": None, "model_call_id": None}
        )
        if event.event_type.value.startswith("tool.")
        else event
        for event in events
    )

    report = TelemetryContractValidator().validate(
        stripped,
        context=context,
        checkpoints=(snapshot,),
    )

    codes = {issue.code for issue in report.issues}
    assert report.status is TelemetryValidationStatus.FAILED
    assert "event_step_correlation_missing" in codes
    assert "event_model_call_correlation_missing" in codes


def test_validation_rejects_orphaned_tool_correlated_events(tmp_path):
    context, snapshot, events = _complete_run(tmp_path)
    proposed = next(
        event for event in events if event.event_type is TraceEventType.TOOL_PROPOSED
    )
    cases = (
        (TraceEventType.TOOL_PROPOSED, proposed.payload),
        (
            TraceEventType.PERMISSION_REQUESTED,
            PermissionRequestedPayload(
                tool_name="list_files",
                risk_level="READ_ONLY",
                approval_required=True,
                requested_isolation="HARDENED_PROCESS",
                effective_isolation="HARDENED_PROCESS",
                degraded=False,
            ),
        ),
        (
            TraceEventType.CONTEXT_COMPACTED,
            ContextCompactedPayload(
                revision=1,
                tool_name="list_files",
                artifact_id="artifact_1",
                original_chars=10,
                stored_size_bytes=10,
                observation_chars=10,
            ),
        ),
        (
            TraceEventType.RUNTIME_NOTICE,
            RuntimeNoticePayload(code="tool_executor.permission_denied"),
        ),
    )

    for index, (event_type, payload) in enumerate(cases, start=1):
        raw = proposed.model_dump(mode="python")
        raw.update(
            event_id=f"event_orphaned_{index}",
            event_sequence=len(events) + 1,
            event_type=event_type,
            step_id=None,
            model_call_id=None,
            tool_call_id=None,
            payload=payload.model_dump(mode="python"),
        )
        orphaned = TRACE_EVENT_V2_ADAPTER.validate_python(raw)

        report = TelemetryContractValidator().validate(
            (*events, orphaned),
            context=context,
            checkpoints=(snapshot,),
        )

        codes = {issue.code for issue in report.issues}
        assert report.status is TelemetryValidationStatus.FAILED
        assert "event_tool_call_correlation_missing" in codes


def test_validation_requires_authoritative_snapshots_for_created_checkpoints(
    tmp_path,
):
    context, _snapshot, events = _complete_run(tmp_path)

    report = TelemetryContractValidator().validate(
        events,
        context=context,
        checkpoints=(),
    )

    assert report.status is TelemetryValidationStatus.FAILED
    assert any(
        issue.code == "checkpoint_authority_incomplete"
        for issue in report.issues
    )
