from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from minicode.security.redaction import Redactor


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


@dataclass
class JSONLTraceLogger:
    path: Path
    session_id: str
    current_run_id: str | None = None
    redactor: Redactor = field(default_factory=Redactor)

    @classmethod
    def create(
        cls,
        workspace: Path,
        session_id: str | None = None,
        redactor: Redactor | None = None,
    ) -> "JSONLTraceLogger":
        resolved_session_id = session_id or f"sess_{uuid.uuid4().hex}"
        trace_root = workspace / ".minicode" / "traces"
        trace_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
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
        )

    @property
    def run_id(self) -> str:
        return self.current_run_id or self.session_id

    def bind_run(self, run_id: str) -> None:
        self.current_run_id = run_id

    def record(self, event_type: str, payload: dict[str, Any]) -> None:
        event = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "session_id": self.session_id,
            "run_id": self.run_id,
            "event": event_type,
            "payload": _jsonable(payload),
        }
        for name in (
            "step_id",
            "model_call_id",
            "tool_call_id",
            "parent_call_id",
        ):
            if payload.get(name) is not None:
                event[name] = payload[name]
        sanitized = self.redactor.redact_mapping(event).sanitized
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(sanitized, ensure_ascii=True) + "\n")
