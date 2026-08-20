from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel

from minicode.security.redaction import Redactor
from minicode.trace.schema import (
    TRACE_EVENT_V2_ADAPTER,
    TRACE_SCHEMA_VERSION,
    TraceCodec,
    TraceEventType,
    TraceEventV2,
    TracePayload,
    TraceSchemaError,
    event_type_for_payload,
)

if TYPE_CHECKING:
    from minicode.trace.projection import TraceProjection


class TraceClock(Protocol):
    def now(self) -> datetime: ...

    def monotonic_ns(self) -> int: ...


class EventIdFactory(Protocol):
    def new_event_id(self) -> str: ...


class SystemTraceClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic_ns(self) -> int:
        return time.monotonic_ns()


class UUIDEventIdFactory:
    def new_event_id(self) -> str:
        return f"event_{uuid.uuid4().hex}"


@dataclass
class JSONLTraceLogger:
    path: Path
    session_id: str
    current_run_id: str | None = None
    redactor: Redactor = field(default_factory=Redactor)
    clock: TraceClock = field(default_factory=SystemTraceClock)
    event_id_factory: EventIdFactory = field(default_factory=UUIDEventIdFactory)
    codec: TraceCodec = field(default_factory=TraceCodec)
    _event_sequence: int = field(default=0, init=False, repr=False)

    @classmethod
    def create(
        cls,
        workspace: Path,
        session_id: str | None = None,
        redactor: Redactor | None = None,
        clock: TraceClock | None = None,
        event_id_factory: EventIdFactory | None = None,
    ) -> "JSONLTraceLogger":
        resolved_session_id = session_id or f"sess_{uuid.uuid4().hex}"
        trace_root = workspace / ".minicode" / "traces"
        trace_root.mkdir(parents=True, exist_ok=True)
        resolved_clock = clock or SystemTraceClock()
        stamp = resolved_clock.now().strftime("%Y%m%dT%H%M%SZ")
        path = trace_root / f"{stamp}-{resolved_session_id}.jsonl"
        path.touch(mode=0o600, exist_ok=True)
        try:
            path.chmod(0o600)
        except OSError:
            pass
        return cls(
            path=path,
            session_id=resolved_session_id,
            redactor=redactor or Redactor(),
            clock=resolved_clock,
            event_id_factory=event_id_factory or UUIDEventIdFactory(),
        )

    @property
    def run_id(self) -> str:
        return self.current_run_id or self.session_id

    def bind_run(self, run_id: str) -> None:
        self.current_run_id = run_id

    def record(
        self,
        event_type: TraceEventType,
        payload: TracePayload,
        *,
        step_id: str | None = None,
        model_call_id: str | None = None,
        tool_call_id: str | None = None,
        duration_ms: int | None = None,
    ) -> TraceEventV2:
        if not self.path.exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.touch(mode=0o600, exist_ok=True)
            try:
                self.path.chmod(0o600)
            except OSError:
                pass
        if not isinstance(payload, BaseModel):
            raise TypeError("record() requires a typed Trace payload model.")
        expected_event_type = event_type_for_payload(payload)
        if event_type is not expected_event_type:
            raise TraceSchemaError(
                f"Payload {type(payload).__name__} does not match event type "
                f"{event_type.value}."
            )
        self._event_sequence += 1
        raw = {
            "schema_version": TRACE_SCHEMA_VERSION,
            "event_id": self.event_id_factory.new_event_id(),
            "event_sequence": self._event_sequence,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "event_type": event_type,
            "timestamp": self.clock.now(),
            "step_id": step_id,
            "model_call_id": model_call_id,
            "tool_call_id": tool_call_id,
            "duration_ms": duration_ms,
            "payload": payload.model_dump(mode="python"),
        }
        event = TRACE_EVENT_V2_ADAPTER.validate_python(raw)
        sanitized = self.redactor.redact_mapping(
            event.model_dump(mode="json")
        ).sanitized
        validated = TRACE_EVENT_V2_ADAPTER.validate_python(sanitized)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(self.codec.encode(validated) + "\n")
        return validated

    def record_projection(self, projection: "TraceProjection") -> TraceEventV2:
        return self.record(
            projection.event_type,
            projection.payload,
            step_id=projection.step_id,
            model_call_id=projection.model_call_id,
            tool_call_id=projection.tool_call_id,
            duration_ms=projection.duration_ms,
        )
