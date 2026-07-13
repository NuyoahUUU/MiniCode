from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from minicode.agent.state import RunStatus
from minicode.runtime.run_context import ActiveSkillSnapshot, RunContext
from minicode.runtime.run_lease import RunLeaseCheckpointEvidence
from minicode.runtime.tool_ledger import ToolCallRecord
from minicode.security.redaction import Redactor
from minicode.trace.logger import JSONLTraceLogger


CHECKPOINT_SCHEMA_V1 = 1
CHECKPOINT_SCHEMA_VERSION = 2
TASK_VERIFIER_KIND = "sha256_utf8_domain_separated_v1"
SENSITIVE_TASK_VERIFIER_KIND = "redacted_task_unverifiable_v1"
TASK_VERIFIER_PREFIX = b"minicode:task-verifier:v2\0"
SANITIZED_TASK_PREFIX = b"minicode:sanitized-task:v2\0"


class CheckpointBoundary(StrEnum):
    RUN_STARTED = "RUN_STARTED"
    SKILL_ACTIVATED = "SKILL_ACTIVATED"
    SKILL_REROUTED = "SKILL_REROUTED"
    TOOL_PROPOSED = "TOOL_PROPOSED"
    TOOL_STARTED = "TOOL_STARTED"
    TOOL_TERMINAL = "TOOL_TERMINAL"
    RUN_SUCCEEDED = "RUN_SUCCEEDED"
    RUN_FAILED = "RUN_FAILED"
    RUN_CANCELLED = "RUN_CANCELLED"


class RunArtifactRefSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact_id: str
    tool_call_id: str
    artifact_type: str
    sanitized_summary: str
    content_hash: str
    created_at: datetime


class PermissionSummarySnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    approved_count: int = 0
    denied_count: int = 0
    executable_tool_count: int = 0
    degraded_execution_count: int = 0
    last_decision_category: str | None = None
    last_risk_level: str | None = None
    current_effective_isolation_label: str | None = None


class TerminationSummarySnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    success: bool
    status: RunStatus
    reason_code: str
    sanitized_reason: str
    final_answer_present: bool
    completed_at: datetime
    last_step_id: str | None = None
    last_tool_call_id: str | None = None


class _CheckpointSnapshotBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    checkpoint_id: str
    sequence: int
    session_id: str
    run_id: str
    boundary: CheckpointBoundary
    created_at: datetime
    run_status: RunStatus
    current_step: int | None
    max_steps: int
    sanitized_task: str
    task_hash: str
    workspace_id: str
    active_skill: ActiveSkillSnapshot | None = None
    attempted_skills: list[str] = Field(default_factory=list)
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    artifact_refs: list[RunArtifactRefSnapshot] = Field(default_factory=list)
    permission_summary: PermissionSummarySnapshot
    termination_summary: TerminationSummarySnapshot | None = None
    context_state_summary: dict[str, Any] = Field(default_factory=dict)
    checkpoint_degraded: bool = False
    previous_checkpoint_id: str | None = None
    payload_hash: str


class CheckpointSnapshotV1(_CheckpointSnapshotBase):
    schema_version: Literal[1]


class CheckpointSnapshotV2(_CheckpointSnapshotBase):
    schema_version: Literal[2]
    context_revision: int
    activity_lease: RunLeaseCheckpointEvidence
    task_verifier_kind: str
    task_verifier_digest: str | None
    task_recovery_capable: bool
    sanitized_task_hash: str


CheckpointSnapshot: TypeAlias = CheckpointSnapshotV1 | CheckpointSnapshotV2


class CheckpointDecodeError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class CheckpointCodec:
    def snapshot_from_context(
        self,
        context: RunContext,
        *,
        boundary: CheckpointBoundary,
        sequence: int,
        previous_checkpoint_id: str | None,
        redactor: Redactor,
    ) -> CheckpointSnapshot:
        task_bytes = context.task.encode("utf-8")
        task_redaction = redactor.redact_text(context.task)
        sanitized_task = str(task_redaction.sanitized)
        task_recovery_capable = task_redaction.redaction_count == 0
        permission = redactor.redact_value(
            context.permission_summary.__dict__
        ).sanitized
        termination = (
            redactor.redact_value(context.termination.__dict__).sanitized
            if context.termination is not None
            else None
        )
        context_summary = redactor.redact_value(
            context.context_state_summary
        ).sanitized
        snapshot = CheckpointSnapshotV2(
            schema_version=CHECKPOINT_SCHEMA_VERSION,
            checkpoint_id=f"checkpoint_{uuid.uuid4().hex}",
            sequence=sequence,
            session_id=context.state.session_id,
            run_id=context.state.run_id,
            boundary=boundary,
            created_at=_utc_now(),
            run_status=context.state.status,
            current_step=(
                context.current_step.step_index
                if context.current_step is not None
                else None
            ),
            max_steps=context.max_steps,
            sanitized_task=sanitized_task[:1000],
            task_hash=_sha256_text(sanitized_task),
            workspace_id=".",
            active_skill=(
                context.active_skill.to_checkpoint_snapshot()
                if context.active_skill is not None
                else None
            ),
            attempted_skills=list(context.attempted_skills),
            tool_calls=list(context.tool_calls.records) if context.tool_calls else [],
            artifact_refs=[
                RunArtifactRefSnapshot(**item.__dict__)
                for item in context.artifact_refs
            ],
            permission_summary=PermissionSummarySnapshot(**permission),
            termination_summary=(
                TerminationSummarySnapshot(**termination)
                if termination is not None
                else None
            ),
            context_state_summary=dict(context_summary),
            checkpoint_degraded=context.checkpoint_degraded,
            previous_checkpoint_id=previous_checkpoint_id,
            payload_hash="",
            context_revision=context.revision,
            activity_lease=(
                context.activity_lease_evidence
                or RunLeaseCheckpointEvidence.unavailable()
            ),
            task_verifier_kind=(
                TASK_VERIFIER_KIND
                if task_recovery_capable
                else SENSITIVE_TASK_VERIFIER_KIND
            ),
            task_verifier_digest=(
                _sha256_bytes(TASK_VERIFIER_PREFIX + task_bytes)
                if task_recovery_capable
                else None
            ),
            task_recovery_capable=task_recovery_capable,
            sanitized_task_hash=_sha256_bytes(
                SANITIZED_TASK_PREFIX + sanitized_task.encode("utf-8")
            ),
        )
        return self.sanitize_and_seal(snapshot, redactor)

    def seal(self, snapshot: CheckpointSnapshot) -> CheckpointSnapshot:
        _ensure_utc_datetimes(snapshot.model_dump(mode="python"))
        payload = snapshot.model_dump(mode="json", exclude={"payload_hash"})
        return snapshot.model_copy(update={"payload_hash": _payload_hash(payload)})

    def sanitize_and_seal(
        self,
        snapshot: CheckpointSnapshot,
        redactor: Redactor,
    ) -> CheckpointSnapshot:
        payload = snapshot.model_dump(mode="json", exclude={"payload_hash"})
        sanitized = redactor.redact_value(payload).sanitized
        try:
            model = _snapshot_model_for_version(snapshot.schema_version)
            normalized = model.model_validate({**sanitized, "payload_hash": ""})
        except ValidationError as exc:
            raise CheckpointDecodeError(
                "invalid_checkpoint_payload",
                "Checkpoint redaction produced an invalid payload.",
            ) from exc
        return self.seal(normalized)

    def encode(self, snapshot: CheckpointSnapshot) -> str:
        expected = self.seal(snapshot).payload_hash
        if snapshot.payload_hash != expected:
            raise CheckpointDecodeError(
                "checkpoint_hash_mismatch",
                "Checkpoint payload hash does not match its canonical payload.",
            )
        return _canonical_json(snapshot.model_dump(mode="json"))

    def decode(self, payload_json: str) -> CheckpointSnapshot:
        try:
            payload = json.loads(payload_json)
        except (json.JSONDecodeError, TypeError) as exc:
            raise CheckpointDecodeError(
                "corrupt_checkpoint_json",
                "Checkpoint JSON is corrupt.",
            ) from exc
        if not isinstance(payload, dict):
            raise CheckpointDecodeError(
                "corrupt_checkpoint_json",
                "Checkpoint JSON must contain an object.",
            )
        schema_version = payload.get("schema_version")
        if schema_version not in {CHECKPOINT_SCHEMA_V1, CHECKPOINT_SCHEMA_VERSION}:
            raise CheckpointDecodeError(
                "unsupported_checkpoint_schema",
                f"Unsupported checkpoint schema: {schema_version!r}.",
            )
        try:
            model = _snapshot_model_for_version(int(schema_version))
            snapshot = model.model_validate(payload)
        except ValidationError as exc:
            raise CheckpointDecodeError(
                "invalid_checkpoint_payload",
                f"Checkpoint payload does not match schema v{schema_version}.",
            ) from exc
        if snapshot.payload_hash != self.seal(snapshot).payload_hash:
            raise CheckpointDecodeError(
                "checkpoint_hash_mismatch",
                "Checkpoint payload hash verification failed.",
            )
        return snapshot


class CheckpointStore(Protocol):
    def save(self, snapshot: CheckpointSnapshot) -> CheckpointSnapshot: ...

    def load(self, checkpoint_id: str) -> CheckpointSnapshot: ...

    def load_latest(self, run_id: str) -> CheckpointSnapshot | None: ...

    def list_for_run(self, run_id: str) -> list[CheckpointSnapshot]: ...


class SQLiteCheckpointStore:
    def __init__(
        self,
        db_path: Path,
        *,
        redactor: Redactor | None = None,
        codec: CheckpointCodec | None = None,
    ) -> None:
        self.db_path = db_path
        self.redactor = redactor or Redactor()
        self.codec = codec or CheckpointCodec()
        self.initialize()

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS run_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    boundary TEXT NOT NULL,
                    schema_version INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    previous_checkpoint_id TEXT NULL,
                    UNIQUE(run_id, sequence)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_run_checkpoints_run_id
                ON run_checkpoints(run_id, sequence)
                """
            )
        if os.name == "posix":
            try:
                self.db_path.chmod(0o600)
            except OSError:
                pass

    def save(self, snapshot: CheckpointSnapshot) -> CheckpointSnapshot:
        safe_snapshot = self.codec.sanitize_and_seal(snapshot, self.redactor)
        payload_json = self.codec.encode(safe_snapshot)
        with sqlite3.connect(self.db_path, isolation_level=None) as conn:
            conn.execute("BEGIN IMMEDIATE")
            latest = conn.execute(
                "SELECT MAX(sequence) FROM run_checkpoints WHERE run_id = ?",
                (safe_snapshot.run_id,),
            ).fetchone()
            latest_sequence = latest[0] if latest is not None else None
            if (
                latest_sequence is not None
                and safe_snapshot.sequence <= int(latest_sequence)
            ):
                conn.rollback()
                raise ValueError(
                    "Checkpoint sequence must be strictly monotonic for a run: "
                    f"latest={latest_sequence}, new={safe_snapshot.sequence}."
                )
            conn.execute(
                """
                INSERT INTO run_checkpoints (
                    checkpoint_id, session_id, run_id, sequence, boundary,
                    schema_version, created_at, payload_json, payload_hash,
                    previous_checkpoint_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    safe_snapshot.checkpoint_id,
                    safe_snapshot.session_id,
                    safe_snapshot.run_id,
                    safe_snapshot.sequence,
                    safe_snapshot.boundary.value,
                    safe_snapshot.schema_version,
                    safe_snapshot.created_at.isoformat(),
                    payload_json,
                    safe_snapshot.payload_hash,
                    safe_snapshot.previous_checkpoint_id,
                ),
            )
            conn.commit()
        return safe_snapshot

    def load(self, checkpoint_id: str) -> CheckpointSnapshot:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT payload_json, payload_hash
                FROM run_checkpoints
                WHERE checkpoint_id = ?
                """,
                (checkpoint_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown checkpoint: {checkpoint_id}")
        snapshot = self.codec.decode(str(row[0]))
        if snapshot.payload_hash != str(row[1]):
            raise CheckpointDecodeError(
                "checkpoint_hash_mismatch",
                "Stored checkpoint hash column does not match payload.",
            )
        return snapshot

    def load_latest(self, run_id: str) -> CheckpointSnapshot | None:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT checkpoint_id
                FROM run_checkpoints
                WHERE run_id = ?
                ORDER BY sequence DESC
                LIMIT 1
                """,
                (run_id,),
            ).fetchone()
        return self.load(str(row[0])) if row is not None else None

    def list_for_run(self, run_id: str) -> list[CheckpointSnapshot]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT checkpoint_id
                FROM run_checkpoints
                WHERE run_id = ?
                ORDER BY sequence ASC
                """,
                (run_id,),
            ).fetchall()
        return [self.load(str(row[0])) for row in rows]


class CheckpointService:
    def __init__(
        self,
        *,
        store: CheckpointStore,
        trace: JSONLTraceLogger,
        redactor: Redactor,
        codec: CheckpointCodec | None = None,
    ) -> None:
        self.store = store
        self.trace = trace
        self.redactor = redactor
        self.codec = codec or CheckpointCodec()
        self._previous_checkpoint_ids: dict[str, str] = {}

    def checkpoint(
        self,
        context: RunContext,
        boundary: CheckpointBoundary,
    ) -> CheckpointSnapshot | None:
        sequence = context.increment_checkpoint_sequence()
        try:
            snapshot = self.codec.snapshot_from_context(
                context,
                boundary=boundary,
                sequence=sequence,
                previous_checkpoint_id=self._previous_checkpoint_ids.get(
                    context.state.run_id
                ),
                redactor=self.redactor,
            )
            saved = self.store.save(snapshot)
            self._previous_checkpoint_ids[context.state.run_id] = saved.checkpoint_id
            self.trace.record(
                "checkpoint_saved",
                {
                    "checkpoint_id": saved.checkpoint_id,
                    "sequence": saved.sequence,
                    "boundary": saved.boundary.value,
                    "schema_version": saved.schema_version,
                    "payload_hash": saved.payload_hash,
                    "run_status": saved.run_status.value,
                    "active_skill_name": (
                        saved.active_skill.name if saved.active_skill else None
                    ),
                    "tool_call_status_counts": context.tool_calls.status_counts(),
                    "artifact_ref_count": len(context.artifact_refs),
                },
            )
            return saved
        except Exception as exc:
            context.mark_checkpoint_degraded()
            safe_error = self.redactor.redact_text(
                f"{type(exc).__name__}: {exc}"
            ).sanitized
            try:
                self.trace.record(
                    "checkpoint_failed",
                    {
                        "boundary": boundary.value,
                        "error_category": type(exc).__name__,
                        "sanitized_error": safe_error,
                        "sequence_attempt": sequence,
                        "run_id": context.state.run_id,
                        "tool_call_id": (
                            context.tool_calls.records[-1].tool_call_id
                            if context.tool_calls.records
                            else None
                        ),
                        "affects_run_status": False,
                    },
                )
            except Exception:
                pass
            return None


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _snapshot_model_for_version(
    schema_version: int,
) -> type[CheckpointSnapshotV1] | type[CheckpointSnapshotV2]:
    if schema_version == CHECKPOINT_SCHEMA_V1:
        return CheckpointSnapshotV1
    if schema_version == CHECKPOINT_SCHEMA_VERSION:
        return CheckpointSnapshotV2
    raise CheckpointDecodeError(
        "unsupported_checkpoint_schema",
        f"Unsupported checkpoint schema: {schema_version!r}.",
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc_datetimes(value: Any) -> None:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise CheckpointDecodeError(
                "checkpoint_datetime_not_utc",
                "Checkpoint datetimes must be timezone-aware UTC values.",
            )
        return
    if isinstance(value, dict):
        for item in value.values():
            _ensure_utc_datetimes(item)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _ensure_utc_datetimes(item)
