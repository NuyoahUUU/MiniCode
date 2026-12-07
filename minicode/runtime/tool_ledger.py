from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from minicode.security.models import PermissionLevel


class ToolCallStatus(StrEnum):
    PROPOSED = "PROPOSED"
    REJECTED = "REJECTED"
    READY = "READY"
    STARTED = "STARTED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class SideEffectClass(StrEnum):
    READ_ONLY = "READ_ONLY"
    WORKSPACE_WRITE = "WORKSPACE_WRITE"
    CODE_EXECUTION = "CODE_EXECUTION"
    OTHER_EFFECT = "OTHER_EFFECT"


class RecoveryState(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    TERMINAL = "TERMINAL"
    UNKNOWN_EFFECT = "UNKNOWN_EFFECT"


TERMINAL_TOOL_STATUSES = {
    ToolCallStatus.REJECTED,
    ToolCallStatus.SUCCEEDED,
    ToolCallStatus.FAILED,
    ToolCallStatus.CANCELLED,
}


def classify_side_effect(
    permission_level: PermissionLevel,
    *,
    is_executable: bool,
) -> SideEffectClass:
    """Single classification used by ledger proposals and execution gating."""
    if is_executable or permission_level is PermissionLevel.CODE_EXECUTION:
        return SideEffectClass.CODE_EXECUTION
    if permission_level is PermissionLevel.WORKSPACE_WRITE:
        return SideEffectClass.WORKSPACE_WRITE
    if permission_level in {
        PermissionLevel.READ_ONLY,
        PermissionLevel.COMMAND_SAFE,
    }:
        return SideEffectClass.READ_ONLY
    return SideEffectClass.OTHER_EFFECT


LEGAL_TRANSITIONS = {
    ToolCallStatus.PROPOSED: {
        ToolCallStatus.REJECTED,
        ToolCallStatus.READY,
    },
    ToolCallStatus.READY: {ToolCallStatus.STARTED},
    ToolCallStatus.STARTED: {
        ToolCallStatus.SUCCEEDED,
        ToolCallStatus.FAILED,
        ToolCallStatus.CANCELLED,
    },
}


class ToolCallRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str
    step_id: str
    parent_model_call_id: str
    session_id: str
    run_id: str
    tool_name: str
    normalized_arguments_hash: str
    sanitized_arguments_summary: str
    permission_classification: str
    risk_classification: str | None = None
    side_effect_class: SideEffectClass
    status: ToolCallStatus
    proposed_at: datetime
    ready_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    result_ok: bool | None = None
    error_code: str | None = None
    sanitized_error_summary: str | None = None
    artifact_ids: tuple[str, ...] = ()
    result_fingerprint: str | None = None
    idempotency_key: str
    approval_had_grant: bool = False
    execution_had_permit: bool = False
    approval_source: str | None = None
    revision: int = 0


class RecoveryClassification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    state: RecoveryState
    retry_allowed: bool


class ToolCallLifecycleSink(Protocol):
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
    ) -> None: ...

    def started(self, tool_call_id: str) -> bool:
        """Mark the call started.

        Returns whether the ``STARTED`` boundary became durable. Callers must
        not invoke a side-effecting tool when this is false.
        """
        ...

    def rejected(
        self,
        tool_call_id: str,
        *,
        error_code: str,
        sanitized_error_summary: str,
        risk_classification: str | None = None,
    ) -> None: ...


class ToolCallLedger:
    def __init__(self, *, session_id: str, run_id: str) -> None:
        self.session_id = session_id
        self.run_id = run_id
        self._records: dict[str, ToolCallRecord] = {}
        self._order: list[str] = []

    @property
    def records(self) -> tuple[ToolCallRecord, ...]:
        return tuple(self._records[item] for item in self._order)

    def get(self, tool_call_id: str) -> ToolCallRecord:
        try:
            return self._records[tool_call_id]
        except KeyError as exc:
            raise KeyError(f"Unknown ToolCall: {tool_call_id}") from exc

    def propose(
        self,
        *,
        tool_call_id: str,
        step_id: str,
        parent_model_call_id: str,
        tool_name: str,
        normalized_arguments_hash: str,
        sanitized_arguments_summary: str,
        permission_classification: str,
        side_effect_class: SideEffectClass,
        risk_classification: str | None = None,
        proposed_at: datetime | None = None,
    ) -> ToolCallRecord:
        if tool_call_id in self._records:
            raise ValueError(f"Duplicate ToolCall id: {tool_call_id}")
        if len(normalized_arguments_hash) != 64:
            raise ValueError("normalized_arguments_hash must be a SHA-256 digest.")
        record = ToolCallRecord(
            tool_call_id=tool_call_id,
            step_id=step_id,
            parent_model_call_id=parent_model_call_id,
            session_id=self.session_id,
            run_id=self.run_id,
            tool_name=tool_name,
            normalized_arguments_hash=normalized_arguments_hash,
            sanitized_arguments_summary=sanitized_arguments_summary,
            permission_classification=permission_classification,
            risk_classification=risk_classification,
            side_effect_class=side_effect_class,
            status=ToolCallStatus.PROPOSED,
            proposed_at=proposed_at or _utc_now(),
            idempotency_key=_idempotency_key(
                run_id=self.run_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                normalized_arguments_hash=normalized_arguments_hash,
            ),
        )
        self._records[tool_call_id] = record
        self._order.append(tool_call_id)
        return record

    def mark_ready(
        self,
        tool_call_id: str,
        *,
        risk_classification: str | None = None,
        approval_had_grant: bool = False,
        execution_had_permit: bool = False,
        approval_source: str | None = None,
    ) -> ToolCallRecord:
        return self._transition(
            tool_call_id,
            ToolCallStatus.READY,
            ready_at=_utc_now(),
            risk_classification=risk_classification,
            approval_had_grant=approval_had_grant,
            execution_had_permit=execution_had_permit,
            approval_source=approval_source,
        )

    def mark_started(self, tool_call_id: str) -> ToolCallRecord:
        return self._transition(
            tool_call_id,
            ToolCallStatus.STARTED,
            started_at=_utc_now(),
        )

    def mark_succeeded(
        self,
        tool_call_id: str,
        *,
        artifact_ids: list[str] | tuple[str, ...] = (),
        result_fingerprint: str | None = None,
    ) -> ToolCallRecord:
        return self._transition(
            tool_call_id,
            ToolCallStatus.SUCCEEDED,
            finished_at=_utc_now(),
            result_ok=True,
            artifact_ids=tuple(artifact_ids),
            result_fingerprint=result_fingerprint,
        )

    def mark_failed(
        self,
        tool_call_id: str,
        *,
        error_code: str,
        sanitized_error_summary: str,
        artifact_ids: list[str] | tuple[str, ...] = (),
        result_fingerprint: str | None = None,
    ) -> ToolCallRecord:
        return self._transition(
            tool_call_id,
            ToolCallStatus.FAILED,
            finished_at=_utc_now(),
            result_ok=False,
            error_code=error_code,
            sanitized_error_summary=sanitized_error_summary,
            artifact_ids=tuple(artifact_ids),
            result_fingerprint=result_fingerprint,
        )

    def reject(
        self,
        tool_call_id: str,
        *,
        error_code: str,
        sanitized_error_summary: str,
    ) -> ToolCallRecord:
        return self._transition(
            tool_call_id,
            ToolCallStatus.REJECTED,
            finished_at=_utc_now(),
            result_ok=False,
            error_code=error_code,
            sanitized_error_summary=sanitized_error_summary,
        )

    def cancel(
        self,
        tool_call_id: str,
        *,
        error_code: str = "cancelled",
        sanitized_error_summary: str = "Tool call cancelled.",
    ) -> ToolCallRecord:
        return self._transition(
            tool_call_id,
            ToolCallStatus.CANCELLED,
            finished_at=_utc_now(),
            result_ok=False,
            error_code=error_code,
            sanitized_error_summary=sanitized_error_summary,
        )

    def classify_recovery_state(
        self,
        record: ToolCallRecord | str,
    ) -> RecoveryClassification:
        item = self.get(record) if isinstance(record, str) else record
        if item.status is ToolCallStatus.STARTED:
            return RecoveryClassification(
                state=RecoveryState.UNKNOWN_EFFECT,
                retry_allowed=False,
            )
        if item.status in TERMINAL_TOOL_STATUSES:
            return RecoveryClassification(
                state=RecoveryState.TERMINAL,
                retry_allowed=False,
            )
        return RecoveryClassification(
            state=RecoveryState.NOT_STARTED,
            retry_allowed=False,
        )

    def snapshot(self) -> list[dict[str, Any]]:
        return [item.model_dump(mode="json") for item in self.records]

    def status_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.records:
            counts[item.status.value] = counts.get(item.status.value, 0) + 1
        return counts

    def _transition(
        self,
        tool_call_id: str,
        status: ToolCallStatus,
        **updates: Any,
    ) -> ToolCallRecord:
        current = self.get(tool_call_id)
        if current.status in TERMINAL_TOOL_STATUSES:
            raise ValueError(
                f"ToolCall {tool_call_id} is terminal: {current.status.value}."
            )
        if status not in LEGAL_TRANSITIONS.get(current.status, set()):
            raise ValueError(
                "Illegal ToolCall transition: "
                f"{current.status.value} -> {status.value}."
            )
        record = current.model_copy(
            update={
                "status": status,
                "revision": current.revision + 1,
                **updates,
            }
        )
        self._records[tool_call_id] = record
        return record


def _idempotency_key(
    *,
    run_id: str,
    tool_call_id: str,
    tool_name: str,
    normalized_arguments_hash: str,
) -> str:
    payload = {
        "run_id": run_id,
        "tool_call_id": tool_call_id,
        "tool_name": tool_name,
        "normalized_arguments_hash": normalized_arguments_hash,
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)
