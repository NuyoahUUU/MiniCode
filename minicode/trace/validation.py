from __future__ import annotations

from enum import StrEnum
from typing import Iterable, Sequence

from pydantic import BaseModel, ConfigDict, Field

from minicode.agent.state import RunStatus
from minicode.runtime.checkpoints import CheckpointSnapshot
from minicode.runtime.run_context import RunContext
from minicode.runtime.tool_ledger import ToolCallRecord, ToolCallStatus
from minicode.trace.schema import (
    DecodedTraceEvent,
    TraceEventType,
    TraceEventV1,
    TraceEventV2,
)


class TelemetryValidationStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class TelemetryValidationCategory(StrEnum):
    RUN_LIFECYCLE = "RUN_LIFECYCLE"
    TOOL_LIFECYCLE = "TOOL_LIFECYCLE"
    CHECKPOINT_SEQUENCE = "CHECKPOINT_SEQUENCE"
    EVENT_CORRELATION = "EVENT_CORRELATION"
    SCHEMA = "SCHEMA"


class TelemetryValidationIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    category: TelemetryValidationCategory
    code: str
    summary: str
    event_id: str | None = None
    tool_call_id: str | None = None
    checkpoint_sequence: int | None = Field(default=None, ge=1)


class TelemetryValidationReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: TelemetryValidationStatus
    session_id: str
    run_id: str
    run_event_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    checkpoint_count: int = Field(ge=0)
    issues: tuple[TelemetryValidationIssue, ...] = ()
    skip_reason: str | None = None


class TelemetryContractValidator:
    """Validate Trace as a projection of runtime authorities.

    The validator is deliberately read-only. A passing Trace cannot change or
    replace RunContext, ToolCallLedger, Checkpoint, or RecoveryAssessment state.
    """

    def validate(
        self,
        events: Iterable[DecodedTraceEvent],
        *,
        context: RunContext,
        checkpoints: Sequence[CheckpointSnapshot] = (),
        capability_available: bool = True,
        skip_reason: str | None = None,
    ) -> TelemetryValidationReport:
        if not capability_available:
            return TelemetryValidationReport(
                status=TelemetryValidationStatus.SKIPPED,
                session_id=context.state.session_id,
                run_id=context.state.run_id,
                run_event_count=0,
                tool_call_count=len(context.tool_calls.records),
                checkpoint_count=context.checkpoint_sequence,
                skip_reason=skip_reason or "telemetry_capability_unavailable",
            )

        decoded = tuple(events)
        issues: list[TelemetryValidationIssue] = []
        v2_events: list[TraceEventV2] = []
        for event in decoded:
            if isinstance(event, TraceEventV1):
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.SCHEMA,
                        "trace_v1_not_validatable",
                        "Trace v1 is inspectable but cannot satisfy the v2 telemetry contract.",
                    )
                )
            else:
                v2_events.append(event)

        self._validate_event_sequence(v2_events, issues)
        self._validate_run_lifecycle(v2_events, context, issues)
        self._validate_tool_lifecycle(v2_events, context, issues)
        self._validate_checkpoints(v2_events, context, checkpoints, issues)
        self._validate_correlations(v2_events, context, issues)

        return TelemetryValidationReport(
            status=(
                TelemetryValidationStatus.FAILED
                if issues
                else TelemetryValidationStatus.PASSED
            ),
            session_id=context.state.session_id,
            run_id=context.state.run_id,
            run_event_count=len(v2_events),
            tool_call_count=len(context.tool_calls.records),
            checkpoint_count=context.checkpoint_sequence,
            issues=tuple(issues),
        )

    def _validate_event_sequence(
        self,
        events: Sequence[TraceEventV2],
        issues: list[TelemetryValidationIssue],
    ) -> None:
        if not events:
            return
        sequences = [event.event_sequence for event in events]
        expected = list(range(sequences[0], sequences[0] + len(sequences)))
        if sequences != expected:
            issues.append(
                self._issue(
                    TelemetryValidationCategory.EVENT_CORRELATION,
                    "trace_event_sequence_incomplete",
                    "Trace event_sequence is not a contiguous increasing sequence.",
                )
            )

    def _validate_run_lifecycle(
        self,
        events: Sequence[TraceEventV2],
        context: RunContext,
        issues: list[TelemetryValidationIssue],
    ) -> None:
        started = [event for event in events if event.event_type is TraceEventType.RUN_STARTED]
        terminals = [
            event
            for event in events
            if event.event_type
            in {
                TraceEventType.RUN_COMPLETED,
                TraceEventType.RUN_FAILED,
                TraceEventType.RUN_CANCELLED,
            }
        ]
        termination = context.termination
        prestart_failure = (
            termination is not None
            and termination.status is RunStatus.FAILED
            and context.activity_lease_evidence is None
            and context.checkpoint_sequence == 0
            and not context.steps
            and not context.tool_calls.records
        )
        if len(started) != 1 and not (prestart_failure and not started):
            issues.append(
                self._issue(
                    TelemetryValidationCategory.RUN_LIFECYCLE,
                    "run_started_event_count_invalid",
                    f"Expected one run.started event, found {len(started)}.",
                )
            )
        elif started and started[0].payload.max_steps != context.max_steps:
            issues.append(
                self._issue(
                    TelemetryValidationCategory.RUN_LIFECYCLE,
                    "run_started_projection_mismatch",
                    "run.started max_steps does not match RunContext.",
                    event_id=started[0].event_id,
                )
            )
        if termination is None:
            if terminals:
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.RUN_LIFECYCLE,
                        "unexpected_terminal_event",
                        "Trace has a terminal event while RunContext is non-terminal.",
                    )
                )
            return
        if len(terminals) != 1:
            issues.append(
                self._issue(
                    TelemetryValidationCategory.RUN_LIFECYCLE,
                    "run_terminal_event_count_invalid",
                    f"Expected one terminal run event, found {len(terminals)}.",
                )
            )
            return
        expected_type = {
            RunStatus.SUCCEEDED: TraceEventType.RUN_COMPLETED,
            RunStatus.FAILED: TraceEventType.RUN_FAILED,
            RunStatus.CANCELLED: TraceEventType.RUN_CANCELLED,
        }[termination.status]
        terminal = terminals[0]
        if terminal.event_type is not expected_type:
            issues.append(
                self._issue(
                    TelemetryValidationCategory.RUN_LIFECYCLE,
                    "run_terminal_projection_mismatch",
                    "Terminal Trace event does not match RunContext termination.",
                    event_id=terminal.event_id,
                )
            )
        payload = terminal.payload
        common_matches = (
            payload.termination_code == termination.reason_code
            and payload.step_count == len(context.steps)
            and payload.tool_call_count == len(context.tool_calls.records)
            and payload.checkpoint_count == context.checkpoint_sequence
        )
        status_matches = payload.status == termination.status.value.upper()
        if terminal.event_type is TraceEventType.RUN_COMPLETED:
            status_matches = (
                status_matches
                and payload.artifact_count == len(context.artifact_refs)
                and payload.final_answer_present
                is termination.final_answer_present
            )
        elif terminal.event_type is TraceEventType.RUN_FAILED:
            status_matches = (
                status_matches
                and payload.stable_error_code == termination.reason_code
                and payload.sanitized_error_summary == termination.sanitized_reason
            )
        if not common_matches or not status_matches:
            issues.append(
                self._issue(
                    TelemetryValidationCategory.RUN_LIFECYCLE,
                    "run_terminal_projection_mismatch",
                    "Terminal Trace payload does not match RunContext termination.",
                    event_id=terminal.event_id,
                )
            )
        if started and events.index(started[0]) >= events.index(terminal):
            issues.append(
                self._issue(
                    TelemetryValidationCategory.RUN_LIFECYCLE,
                    "run_lifecycle_order_invalid",
                    "run.started must precede the terminal run event.",
                )
            )

    def _validate_tool_lifecycle(
        self,
        events: Sequence[TraceEventV2],
        context: RunContext,
        issues: list[TelemetryValidationIssue],
    ) -> None:
        tool_events = [
            event for event in events if event.event_type.value.startswith("tool.")
        ]
        by_id: dict[str, list[TraceEventV2]] = {}
        for event in tool_events:
            if event.tool_call_id is not None:
                by_id.setdefault(event.tool_call_id, []).append(event)
        ledger_ids = {record.tool_call_id for record in context.tool_calls.records}
        for unknown_id in sorted(set(by_id) - ledger_ids):
            issues.append(
                self._issue(
                    TelemetryValidationCategory.TOOL_LIFECYCLE,
                    "tool_event_without_ledger_record",
                    "Trace contains a Tool lifecycle not present in ToolCallLedger.",
                    tool_call_id=unknown_id,
                )
            )
        for record in context.tool_calls.records:
            actual = [event.event_type for event in by_id.get(record.tool_call_id, ())]
            expected = self._expected_tool_events(record)
            if actual != expected:
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.TOOL_LIFECYCLE,
                        "tool_lifecycle_incomplete",
                        f"Expected {[item.value for item in expected]}, got {[item.value for item in actual]}.",
                        tool_call_id=record.tool_call_id,
                    )
                )
            for event in by_id.get(record.tool_call_id, ()):
                if event.payload.tool_name != record.tool_name:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.TOOL_LIFECYCLE,
                            "tool_name_projection_mismatch",
                            "Trace Tool name does not match ToolCallLedger.",
                            event_id=event.event_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )
                if not self._tool_payload_matches(event, record):
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.TOOL_LIFECYCLE,
                            "tool_projection_mismatch",
                            "Trace Tool payload does not match ToolCallLedger.",
                            event_id=event.event_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )

    @staticmethod
    def _expected_tool_events(record: ToolCallRecord) -> list[TraceEventType]:
        if record.status in {ToolCallStatus.PROPOSED, ToolCallStatus.READY}:
            return [TraceEventType.TOOL_PROPOSED]
        if record.status is ToolCallStatus.STARTED:
            return [TraceEventType.TOOL_PROPOSED, TraceEventType.TOOL_STARTED]
        if record.status is ToolCallStatus.REJECTED:
            return [TraceEventType.TOOL_PROPOSED, TraceEventType.TOOL_REJECTED]
        terminal = {
            ToolCallStatus.SUCCEEDED: TraceEventType.TOOL_COMPLETED,
            ToolCallStatus.FAILED: TraceEventType.TOOL_FAILED,
            ToolCallStatus.CANCELLED: TraceEventType.TOOL_CANCELLED,
        }[record.status]
        return [TraceEventType.TOOL_PROPOSED, TraceEventType.TOOL_STARTED, terminal]

    @staticmethod
    def _tool_payload_matches(
        event: TraceEventV2,
        record: ToolCallRecord,
    ) -> bool:
        payload = event.payload
        if event.event_type is TraceEventType.TOOL_PROPOSED:
            return (
                payload.normalized_arguments_hash
                == record.normalized_arguments_hash
                and payload.sanitized_arguments_summary
                == record.sanitized_arguments_summary
                and payload.permission_classification
                == record.permission_classification
                and payload.side_effect_class == record.side_effect_class.value
            )
        if event.event_type is TraceEventType.TOOL_STARTED:
            return payload.side_effect_class == record.side_effect_class.value
        if event.event_type is TraceEventType.TOOL_COMPLETED:
            return (
                record.status is ToolCallStatus.SUCCEEDED
                and payload.artifact_ids == record.artifact_ids
                and payload.result_ok is True
            )
        if event.event_type is TraceEventType.TOOL_FAILED:
            return (
                record.status is ToolCallStatus.FAILED
                and payload.error_code == record.error_code
                and payload.sanitized_error_summary
                == (record.sanitized_error_summary or "")
                and payload.artifact_ids == record.artifact_ids
            )
        if event.event_type is TraceEventType.TOOL_REJECTED:
            return (
                record.status is ToolCallStatus.REJECTED
                and payload.error_code == record.error_code
                and payload.sanitized_error_summary
                == (record.sanitized_error_summary or "")
            )
        if event.event_type is TraceEventType.TOOL_CANCELLED:
            return (
                record.status is ToolCallStatus.CANCELLED
                and payload.error_code == record.error_code
                and payload.sanitized_error_summary
                == (record.sanitized_error_summary or "")
            )
        return True

    def _validate_checkpoints(
        self,
        events: Sequence[TraceEventV2],
        context: RunContext,
        checkpoints: Sequence[CheckpointSnapshot],
        issues: list[TelemetryValidationIssue],
    ) -> None:
        projected = [
            event
            for event in events
            if event.event_type
            in {TraceEventType.CHECKPOINT_CREATED, TraceEventType.CHECKPOINT_FAILED}
        ]
        sequences = [event.payload.sequence for event in projected]
        expected_sequences = list(range(1, context.checkpoint_sequence + 1))
        if sequences != expected_sequences:
            issues.append(
                self._issue(
                    TelemetryValidationCategory.CHECKPOINT_SEQUENCE,
                    "checkpoint_sequence_incomplete",
                    f"Expected checkpoint sequences {expected_sequences}, got {sequences}.",
                )
            )
        created = {
            event.payload.sequence: event
            for event in projected
            if event.event_type is TraceEventType.CHECKPOINT_CREATED
        }
        authoritative_sequences = {snapshot.sequence for snapshot in checkpoints}
        if set(created) != authoritative_sequences:
            issues.append(
                self._issue(
                    TelemetryValidationCategory.CHECKPOINT_SEQUENCE,
                    "checkpoint_authority_incomplete",
                    "checkpoint.created events and authoritative snapshots differ.",
                )
            )
        for snapshot in checkpoints:
            event = created.get(snapshot.sequence)
            if event is None:
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.CHECKPOINT_SEQUENCE,
                        "checkpoint_projection_missing",
                        "Checkpoint snapshot has no checkpoint.created projection.",
                        checkpoint_sequence=snapshot.sequence,
                    )
                )
                continue
            payload = event.payload
            if (
                payload.checkpoint_id != snapshot.checkpoint_id
                or payload.schema_version != snapshot.schema_version
                or payload.boundary != snapshot.boundary.value
                or payload.snapshot_hash != snapshot.payload_hash
                or payload.run_status != snapshot.run_status.value
            ):
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.CHECKPOINT_SEQUENCE,
                        "checkpoint_projection_mismatch",
                        "checkpoint.created does not match the authoritative snapshot.",
                        event_id=event.event_id,
                        checkpoint_sequence=snapshot.sequence,
                    )
                )

    def _validate_correlations(
        self,
        events: Sequence[TraceEventV2],
        context: RunContext,
        issues: list[TelemetryValidationIssue],
    ) -> None:
        records = {item.tool_call_id: item for item in context.tool_calls.records}
        model_call_ids = {step.model_call_id for step in context.steps}
        step_ids = {step.step_id for step in context.steps}
        if context.current_step is not None:
            model_call_ids.add(context.current_step.model_call_id)
            step_ids.add(context.current_step.step_id)
        for event in events:
            if event.session_id != context.state.session_id:
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.EVENT_CORRELATION,
                        "event_session_correlation_mismatch",
                        "Trace session_id does not match RunContext.",
                        event_id=event.event_id,
                    )
                )
            if event.run_id != context.state.run_id:
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.EVENT_CORRELATION,
                        "event_run_correlation_mismatch",
                        "Trace run_id does not match RunContext.",
                        event_id=event.event_id,
                    )
                )
            requires_full_tool_correlation = (
                event.event_type.value.startswith("tool.")
                or event.event_type.value.startswith("permission.")
                or event.event_type is TraceEventType.CONTEXT_COMPACTED
                or (
                    event.event_type is TraceEventType.RUNTIME_NOTICE
                    and event.payload.code.startswith("tool_executor.")
                )
            )
            if requires_full_tool_correlation and event.tool_call_id is None:
                issues.append(
                    self._issue(
                        TelemetryValidationCategory.EVENT_CORRELATION,
                        "event_tool_call_correlation_missing",
                        "Trace event is missing its required tool_call_id.",
                        event_id=event.event_id,
                    )
                )
                continue
            if event.tool_call_id is not None:
                record = records.get(event.tool_call_id)
                if record is None:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_tool_call_correlation_mismatch",
                            "Trace tool_call_id is absent from ToolCallLedger.",
                            event_id=event.event_id,
                            tool_call_id=event.tool_call_id,
                        )
                    )
                    continue
                if requires_full_tool_correlation and event.step_id is None:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_step_correlation_missing",
                            "Trace event is missing its required step_id.",
                            event_id=event.event_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )
                elif event.step_id is not None and event.step_id != record.step_id:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_step_correlation_mismatch",
                            "Trace step_id does not match ToolCallLedger.",
                            event_id=event.event_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )
                if requires_full_tool_correlation and event.model_call_id is None:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_model_call_correlation_missing",
                            "Trace event is missing its required model_call_id.",
                            event_id=event.event_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )
                elif (
                    event.model_call_id is not None
                    and event.model_call_id != record.parent_model_call_id
                ):
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_model_call_correlation_mismatch",
                            "Trace model_call_id does not match ToolCallLedger.",
                            event_id=event.event_id,
                            tool_call_id=record.tool_call_id,
                        )
                    )
            elif event.event_type in {
                TraceEventType.MODEL_STARTED,
                TraceEventType.MODEL_COMPLETED,
                TraceEventType.CONTEXT_BUILT,
            }:
                if event.step_id is None:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_step_correlation_missing",
                            "Trace event is missing its required step_id.",
                            event_id=event.event_id,
                        )
                    )
                elif event.step_id not in step_ids:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_step_correlation_mismatch",
                            "Trace step_id is absent from RunContext steps.",
                            event_id=event.event_id,
                        )
                    )
                if event.model_call_id is None:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_model_call_correlation_missing",
                            "Trace event is missing its required model_call_id.",
                            event_id=event.event_id,
                        )
                    )
                elif event.model_call_id not in model_call_ids:
                    issues.append(
                        self._issue(
                            TelemetryValidationCategory.EVENT_CORRELATION,
                            "event_model_call_correlation_mismatch",
                            "Trace model_call_id is absent from RunContext steps.",
                            event_id=event.event_id,
                        )
                    )

    @staticmethod
    def _issue(
        category: TelemetryValidationCategory,
        code: str,
        summary: str,
        *,
        event_id: str | None = None,
        tool_call_id: str | None = None,
        checkpoint_sequence: int | None = None,
    ) -> TelemetryValidationIssue:
        return TelemetryValidationIssue(
            category=category,
            code=code,
            summary=summary,
            event_id=event_id,
            tool_call_id=tool_call_id,
            checkpoint_sequence=checkpoint_sequence,
        )
