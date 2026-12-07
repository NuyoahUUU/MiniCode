from __future__ import annotations

import hashlib
from dataclasses import replace

from minicode.agent.models import ToolResult
from minicode.runtime.checkpoints import CheckpointBoundary, CheckpointService
from minicode.runtime.run_context import PermissionStateSummary, RunContext
from minicode.runtime.tool_ledger import ToolCallStatus
from minicode.security.redaction import Redactor
from minicode.trace.logger import JSONLTraceLogger
from minicode.trace.projection import project_tool_call


class RunToolCallLifecycle:
    def __init__(
        self,
        *,
        context: RunContext,
        checkpoints: CheckpointService,
        redactor: Redactor,
        trace: JSONLTraceLogger,
    ) -> None:
        self.context = context
        self.checkpoints = checkpoints
        self.redactor = redactor
        self.trace = trace
        self._started_monotonic_ns: dict[str, int] = {}

    def proposed(self, **fields) -> None:
        record = self.context.tool_calls.propose(**fields)
        try:
            self.trace.record_projection(project_tool_call(record))
        finally:
            self.checkpoints.checkpoint(
                self.context,
                CheckpointBoundary.TOOL_PROPOSED,
            )

    def ready(
        self,
        tool_call_id: str,
        *,
        risk_classification: str | None,
        is_executable: bool,
        degraded: bool,
        effective_isolation: str | None,
        approval_had_grant: bool,
        execution_had_permit: bool,
        approval_source: str | None,
    ) -> None:
        self.context.tool_calls.mark_ready(
            tool_call_id,
            risk_classification=risk_classification,
            approval_had_grant=approval_had_grant,
            execution_had_permit=execution_had_permit,
            approval_source=approval_source,
        )
        summary = self.context.permission_summary
        self.context.set_permission_summary(
            replace(
                summary,
                approved_count=(
                    summary.approved_count + (1 if approval_had_grant else 0)
                ),
                executable_tool_count=(
                    summary.executable_tool_count + (1 if is_executable else 0)
                ),
                degraded_execution_count=(
                    summary.degraded_execution_count + (1 if degraded else 0)
                ),
                last_decision_category="allowed",
                last_risk_level=risk_classification,
                current_effective_isolation_label=effective_isolation,
            )
        )

    def started(self, tool_call_id: str) -> bool:
        """Persist the STARTED boundary and report whether it became durable.

        The ledger is the authority on tool-execution intent. If its STARTED
        transition cannot be persisted before the tool runs, a crash would
        leave no durable evidence that a side effect may have occurred, so the
        caller must not execute a side-effecting tool.
        """
        record = self.context.tool_calls.mark_started(tool_call_id)
        self._started_monotonic_ns[tool_call_id] = self.trace.clock.monotonic_ns()
        durable = False
        try:
            self.trace.record_projection(project_tool_call(record))
        finally:
            checkpoint = self.checkpoints.checkpoint(
                self.context,
                CheckpointBoundary.TOOL_STARTED,
            )
            durable = checkpoint is not None
        return durable

    def rejected(
        self,
        tool_call_id: str,
        *,
        error_code: str,
        sanitized_error_summary: str,
        risk_classification: str | None = None,
    ) -> None:
        safe_summary = str(
            self.redactor.redact_text(sanitized_error_summary).sanitized
        )[:500]
        record = self.context.tool_calls.reject(
            tool_call_id,
            error_code=error_code,
            sanitized_error_summary=safe_summary,
        )
        summary = self.context.permission_summary
        self.context.set_permission_summary(
            replace(
                summary,
                denied_count=summary.denied_count + 1,
                last_decision_category=error_code,
                last_risk_level=risk_classification,
            )
        )
        try:
            self.trace.record_projection(project_tool_call(record))
        finally:
            self.checkpoints.checkpoint(
                self.context,
                CheckpointBoundary.TOOL_TERMINAL,
            )

    def completed(self, tool_call_id: str, result: ToolResult) -> None:
        record = self.context.tool_calls.get(tool_call_id)
        if record.status is not ToolCallStatus.STARTED:
            return
        safe_content = str(self.redactor.redact_text(result.content).sanitized)
        fingerprint = hashlib.sha256(safe_content.encode("utf-8")).hexdigest()
        artifact_ids = [
            artifact_id
            for artifact_id in [
                result.raw_output_artifact_id,
                result.data.get("artifact_id"),
            ]
            if isinstance(artifact_id, str)
        ]
        if result.ok:
            terminal = self.context.tool_calls.mark_succeeded(
                tool_call_id,
                artifact_ids=tuple(dict.fromkeys(artifact_ids)),
                result_fingerprint=fingerprint,
            )
        else:
            error_code = str(
                result.data.get("error_code")
                or result.data.get("reason")
                or "tool_execution_failed"
            )
            safe_error = str(
                self.redactor.redact_text(result.error or result.content).sanitized
            )[:500]
            terminal = self.context.tool_calls.mark_failed(
                tool_call_id,
                error_code=error_code,
                sanitized_error_summary=safe_error,
                artifact_ids=tuple(dict.fromkeys(artifact_ids)),
                result_fingerprint=fingerprint,
            )
        projection = project_tool_call(terminal)
        started = self._started_monotonic_ns.pop(tool_call_id, None)
        if started is not None:
            projection = replace(
                projection,
                duration_ms=max(
                    (self.trace.clock.monotonic_ns() - started) // 1_000_000,
                    0,
                ),
            )
        try:
            self.trace.record_projection(projection)
        finally:
            self.checkpoints.checkpoint(
                self.context,
                CheckpointBoundary.TOOL_TERMINAL,
            )
