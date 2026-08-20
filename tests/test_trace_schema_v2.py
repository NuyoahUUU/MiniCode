from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from minicode.cli import app
from minicode.trace.logger import JSONLTraceLogger
from minicode.trace.schema import (
    RunFailedPayload,
    RunStartedPayload,
    TraceCodec,
    TraceEventType,
    TraceEventV1,
    TraceSchemaError,
)


class FixedClock:
    def __init__(self) -> None:
        self._monotonic_ns = 1_000_000_000

    def now(self) -> datetime:
        return datetime(2026, 7, 14, 8, 0, tzinfo=timezone.utc)

    def monotonic_ns(self) -> int:
        value = self._monotonic_ns
        self._monotonic_ns += 5_000_000
        return value


class FixedEventIdFactory:
    def __init__(self) -> None:
        self._next = 0

    def new_event_id(self) -> str:
        self._next += 1
        return f"event_{self._next:04d}"


def _logger(tmp_path) -> JSONLTraceLogger:
    return JSONLTraceLogger.create(
        tmp_path,
        session_id="sess_trace",
        clock=FixedClock(),
        event_id_factory=FixedEventIdFactory(),
    )


def test_v2_logger_writes_typed_discriminated_events_with_stable_envelope(tmp_path):
    logger = _logger(tmp_path)
    logger.bind_run("run_trace")

    event = logger.record(
        TraceEventType.RUN_STARTED,
        RunStartedPayload(
            max_steps=4,
            provider="rule_based",
            model="rule-based-v1",
            effective_isolation="HARDENED_PROCESS",
            recovery_capable=True,
        ),
    )

    raw = json.loads(logger.path.read_text(encoding="utf-8"))
    assert raw == event.model_dump(mode="json")
    assert raw["schema_version"] == 2
    assert raw["event_id"] == "event_0001"
    assert raw["event_sequence"] == 1
    assert raw["event_type"] == "run.started"
    assert raw["session_id"] == "sess_trace"
    assert raw["run_id"] == "run_trace"
    assert "event" not in raw
    assert "ts" not in raw
    assert raw["payload"]["max_steps"] == 4


def test_logger_recreates_removed_empty_trace_with_private_permissions(tmp_path):
    logger = _logger(tmp_path)
    logger.path.unlink()

    logger.record(
        TraceEventType.RUN_STARTED,
        RunStartedPayload(
            max_steps=4,
            provider="rule_based",
            model=None,
            effective_isolation="HARDENED_PROCESS",
            recovery_capable=True,
        ),
    )

    assert logger.path.is_file()
    if os.name == "posix":
        assert logger.path.stat().st_mode & 0o777 == 0o600


def test_logger_rejects_arbitrary_dict_and_mismatched_typed_payload(tmp_path):
    logger = _logger(tmp_path)
    logger.bind_run("run_trace")

    with pytest.raises(TypeError, match="typed Trace payload"):
        logger.record(TraceEventType.RUN_STARTED, {"max_steps": 4})  # type: ignore[arg-type]

    with pytest.raises(TraceSchemaError, match="does not match event type"):
        logger.record(
            TraceEventType.RUN_STARTED,
            RunFailedPayload(
                status="FAILED",
                termination_code="agent_exception",
                stable_error_code="ValueError",
                sanitized_error_summary="safe",
                step_count=0,
                tool_call_count=0,
                checkpoint_count=0,
            ),
        )


def test_payload_models_forbid_unknown_fields():
    with pytest.raises(ValidationError):
        RunStartedPayload.model_validate(
            {
                "max_steps": 4,
                "provider": "rule_based",
                "model": "rule-based-v1",
                "effective_isolation": "HARDENED_PROCESS",
                "recovery_capable": True,
                "task": "must not be persisted",
            }
        )


def test_codec_reads_v1_without_fabricating_v2_fields():
    decoded = TraceCodec().decode_line(
        json.dumps(
            {
                "ts": "2026-07-14T08:00:00+00:00",
                "session_id": "sess_legacy",
                "run_id": "run_legacy",
                "event": "run_started",
                "payload": {"task": "legacy input"},
            }
        )
    )

    assert isinstance(decoded, TraceEventV1)
    assert decoded.event == "run_started"
    assert not hasattr(decoded, "duration_ms")
    assert not hasattr(decoded, "event_sequence")


def test_logger_redacts_then_revalidates_typed_payload(tmp_path):
    logger = _logger(tmp_path)
    logger.bind_run("run_trace")

    event = logger.record(
        TraceEventType.RUN_FAILED,
        RunFailedPayload(
            status="FAILED",
            termination_code="provider_error",
            stable_error_code="provider_error",
            sanitized_error_summary="api_key=super-secret-key",
            step_count=0,
            tool_call_count=0,
            checkpoint_count=1,
        ),
    )

    serialized = logger.path.read_text(encoding="utf-8")
    assert "super-secret-key" not in serialized
    assert "REDACTED" in event.payload.sanitized_error_summary


def test_conversation_and_memory_turns_create_no_trace_evidence(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("MINICODE_LLM_ENABLED", "false")
    before_traces = set((tmp_path / ".minicode" / "traces").glob("*"))

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input=(
            "你好\n"
            "/memory\n"
            "记住我偏好简洁回答\n"
            "/memory list personal\n"
            "忘记我的回答偏好\n"
            "/exit\n"
        ),
    )

    assert result.exit_code == 0
    assert "Trace:" not in result.output
    assert "Memory forgotten." in result.output
    trace_dir = tmp_path / ".minicode" / "traces"
    after_traces = set(trace_dir.glob("*")) if trace_dir.exists() else set()
    assert after_traces == before_traces
    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM trace_runs").fetchone()[0] == 0


def test_event_sequence_is_strictly_monotonic(tmp_path):
    logger = _logger(tmp_path)
    logger.bind_run("run_trace")
    payload = RunStartedPayload(
        max_steps=1,
        provider="rule_based",
        model="rule-based-v1",
        effective_isolation="HARDENED_PROCESS",
        recovery_capable=True,
    )

    first = logger.record(TraceEventType.RUN_STARTED, payload)
    second = logger.record(TraceEventType.RUN_STARTED, payload)

    assert (first.event_sequence, second.event_sequence) == (1, 2)
