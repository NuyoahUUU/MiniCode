from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Any

import json
import os

from minicode.memory.models import (
    MemoryExpirationPolicy,
    MemoryCandidate,
    MemoryRecord,
    MemorySearchResult,
    MemorySourceKind,
    MemoryStatus,
    MemoryType,
)
from minicode.security.models import PermissionEvent
from minicode.memory.scoring import DEFAULT_TERM_MATCH_STRATEGY, TermMatchStrategy
from minicode.security.redaction import Redactor
from minicode.persistence import (
    SQLiteArtifactPersistence,
    SQLiteEvolutionArchivePersistence,
    SQLiteMemoryPersistence,
    SQLiteSecurityAuditPersistence,
    SQLiteSkillMetadataPersistence,
    SQLiteTracePersistence,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


PROMOTION_OBSERVATION_THRESHOLD = 2
_NEVER_PROMOTE_TYPES = frozenset(
    {
        MemoryType.TRANSIENT_TASK_STATE,
        MemoryType.TOOL_TRACE,
        MemoryType.EPHEMERAL_RESULT,
    }
)
_NEVER_PROMOTE_STATUSES = frozenset(
    {
        MemoryStatus.EXPIRED,
        MemoryStatus.REJECTED,
        MemoryStatus.FORGOTTEN,
        MemoryStatus.SUPERSEDED,
    }
)
_SENSITIVE_MEMORY_RE = re.compile(
    r"\b(api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|password|passwd|"
    r"credential|credentials|secret|client[-_ ]?secret|authorization|cookie|"
    r"private[-_ ]?key)\b|\bsk-[a-z0-9_-]{8,}\b",
    re.IGNORECASE,
)


class MemoryPromotionPolicy:
    observation_threshold = PROMOTION_OBSERVATION_THRESHOLD

    @classmethod
    def should_promote(cls, candidate: MemoryCandidate, observation_count: int) -> bool:
        if not cls.allows_promotion(candidate):
            return False
        if candidate.status is MemoryStatus.APPROVED:
            return True
        if observation_count >= cls.observation_threshold:
            return True
        return (
            candidate.memory_type is MemoryType.PROCEDURAL
            and candidate.confidence >= 0.75
            and "Verification commands: none observed" not in candidate.content
            and "Verification commands:" in candidate.content
        )

    @classmethod
    def allows_promotion(cls, candidate: MemoryCandidate) -> bool:
        if candidate.memory_type in _NEVER_PROMOTE_TYPES:
            return False
        if candidate.status in _NEVER_PROMOTE_STATUSES:
            return False
        payload = "\n".join((candidate.title, candidate.content, *candidate.tags))
        redaction = Redactor().redact_text(payload)
        return (
            redaction.redaction_count == 0
            and "[REDACTED:" not in payload
            and _SENSITIVE_MEMORY_RE.search(payload) is None
        )

    @classmethod
    def status_for(
        cls,
        candidate: MemoryCandidate,
        observation_count: int,
    ) -> MemoryStatus:
        if (
            candidate.expiration_policy is MemoryExpirationPolicy.EPHEMERAL
            or not cls.allows_promotion(candidate)
        ):
            return MemoryStatus.REJECTED
        if cls.should_promote(candidate, observation_count):
            return MemoryStatus.ACTIVE
        return MemoryStatus.CANDIDATE


class SQLiteStore:
    def __init__(self, workspace: Path, redactor: Redactor | None = None) -> None:
        self.root = workspace / ".minicode"
        self.db_path = self.root / "minicode.db"
        self.redactor = redactor or Redactor()

    @property
    def memory_persistence(self) -> SQLiteMemoryPersistence:
        return SQLiteMemoryPersistence(self)

    @property
    def artifact_persistence(self) -> SQLiteArtifactPersistence:
        return SQLiteArtifactPersistence(self)

    @property
    def trace_persistence(self) -> SQLiteTracePersistence:
        return SQLiteTracePersistence(self)

    @property
    def skill_metadata_persistence(self) -> SQLiteSkillMetadataPersistence:
        return SQLiteSkillMetadataPersistence(self)

    @property
    def security_audit_persistence(self) -> SQLiteSecurityAuditPersistence:
        return SQLiteSecurityAuditPersistence(self)

    @property
    def evolution_archive_persistence(self) -> SQLiteEvolutionArchivePersistence:
        return SQLiteEvolutionArchivePersistence(self)

    def initialize(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            statements = (
                """
                CREATE TABLE IF NOT EXISTS trace_runs (
                    id TEXT PRIMARY KEY,
                    task TEXT NOT NULL,
                    trace_path TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS skill_metadata (
                    name TEXT PRIMARY KEY,
                    description TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    path TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    metadata TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    memory_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL,
                    source_trace_id TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    semantic_key TEXT NOT NULL DEFAULT '',
                    scope TEXT NOT NULL DEFAULT 'global',
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    observation_count INTEGER NOT NULL DEFAULT 1,
                    expiration_policy TEXT NOT NULL DEFAULT 'LONG_LIVED',
                    expires_at TEXT,
                    identity_key TEXT NOT NULL DEFAULT '',
                    importance REAL NOT NULL DEFAULT 0.5,
                    source_kind TEXT NOT NULL DEFAULT 'agent_run',
                    last_confirmed_at TEXT,
                    last_used_at TEXT,
                    use_count INTEGER NOT NULL DEFAULT 0
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS permission_events (
                    id TEXT PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    permission_level TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    approved INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    suggested_action TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    metadata TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS approval_events (
                    id TEXT PRIMARY KEY,
                    grant_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_hash TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    isolation_level TEXT NOT NULL,
                    degraded INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    metadata TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS evolution_archive (
                    candidate_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    parent_id TEXT,
                    generation INTEGER NOT NULL,
                    benchmark_id TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'code',
                    code_diff TEXT NOT NULL,
                    code_sha256 TEXT NOT NULL,
                    harness_spec_hash TEXT NOT NULL,
                    train_score REAL NOT NULL,
                    holdout_score REAL,
                    latency_ms REAL NOT NULL,
                    token_cost TEXT NOT NULL,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    verdict TEXT NOT NULL,
                    trace_ref TEXT NOT NULL,
                    hypothesis_json TEXT NOT NULL DEFAULT '{}',
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_evolution_archive_run_gen
                    ON evolution_archive (run_id, generation)
                """,
            )
            for statement in statements:
                conn.execute(statement)
            columns = {
                str(row[1])
                for row in conn.execute("PRAGMA table_info(memories)").fetchall()
            }
            migrations = {
                "semantic_key": "ALTER TABLE memories ADD COLUMN semantic_key TEXT NOT NULL DEFAULT ''",
                "scope": "ALTER TABLE memories ADD COLUMN scope TEXT NOT NULL DEFAULT 'global'",
                "status": "ALTER TABLE memories ADD COLUMN status TEXT NOT NULL DEFAULT 'ACTIVE'",
                "observation_count": "ALTER TABLE memories ADD COLUMN observation_count INTEGER NOT NULL DEFAULT 1",
                "expiration_policy": "ALTER TABLE memories ADD COLUMN expiration_policy TEXT NOT NULL DEFAULT 'LONG_LIVED'",
                "expires_at": "ALTER TABLE memories ADD COLUMN expires_at TEXT",
                "identity_key": "ALTER TABLE memories ADD COLUMN identity_key TEXT NOT NULL DEFAULT ''",
                "importance": "ALTER TABLE memories ADD COLUMN importance REAL NOT NULL DEFAULT 0.5",
                "source_kind": "ALTER TABLE memories ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'agent_run'",
                "last_confirmed_at": "ALTER TABLE memories ADD COLUMN last_confirmed_at TEXT",
                "last_used_at": "ALTER TABLE memories ADD COLUMN last_used_at TEXT",
                "use_count": "ALTER TABLE memories ADD COLUMN use_count INTEGER NOT NULL DEFAULT 0",
            }
            for column, statement in migrations.items():
                if column not in columns:
                    conn.execute(statement)
        if os.name == "posix":
            try:
                self.db_path.chmod(0o600)
            except OSError:
                pass

    def start_run(
        self,
        task: str,
        trace_path: str,
        run_id: str | None = None,
    ) -> str:
        run_id = run_id or f"run_{uuid.uuid4().hex}"
        sanitized_task = self.redactor.redact_text(task).sanitized
        sanitized_trace_path = self.redactor.redact_text(trace_path).sanitized
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO trace_runs (id, task, trace_path, status, started_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, sanitized_task, sanitized_trace_path, "running", _now()),
            )
        return run_id

    def finish_run(self, run_id: str, status: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                UPDATE trace_runs
                SET status = ?, finished_at = ?
                WHERE id = ?
                """,
                (status, _now(), run_id),
            )

    def sync_skill_metadata(self, skills: list[object]) -> None:
        with sqlite3.connect(self.db_path) as conn:
            for skill in skills:
                conn.execute(
                    """
                    INSERT INTO skill_metadata (name, description, enabled, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        description = excluded.description,
                        enabled = excluded.enabled,
                        updated_at = excluded.updated_at
                    """,
                    (
                        getattr(skill, "name"),
                        self.redactor.redact_text(
                            str(getattr(skill, "description"))
                        ).sanitized,
                        1,
                        _now(),
                    ),
                )

    def create_artifact(
        self,
        artifact_id: str,
        artifact_type: str,
        path: str,
        summary: str,
        created_at: str,
        metadata_json: str,
    ) -> None:
        sanitized_summary = self.redactor.redact_text(summary).sanitized
        try:
            metadata_value = json.loads(metadata_json)
        except json.JSONDecodeError:
            metadata_value = metadata_json
        sanitized_metadata = self.redactor.redact_value(metadata_value).sanitized
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO artifacts (id, type, path, summary, created_at, metadata)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    artifact_id,
                    artifact_type,
                    path,
                    sanitized_summary,
                    created_at,
                    json.dumps(sanitized_metadata, ensure_ascii=True),
                ),
            )

    def list_artifacts(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, type, path, summary, created_at, metadata
                FROM artifacts
                ORDER BY created_at DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT id, type, path, summary, created_at, metadata
                FROM artifacts
                WHERE id = ?
                """,
                (artifact_id,),
            ).fetchone()
        return dict(row) if row else None

    def create_permission_event(
        self,
        *,
        trace_id: str,
        tool_name: str,
        permission_level: str,
        allowed: bool,
        approved: bool,
        reason: str,
        suggested_action: str,
        metadata_json: str,
    ) -> PermissionEvent:
        sanitized_reason = str(self.redactor.redact_text(reason).sanitized)
        sanitized_action = str(
            self.redactor.redact_text(suggested_action).sanitized
        )
        try:
            metadata_value = json.loads(metadata_json)
        except json.JSONDecodeError:
            metadata_value = metadata_json
        sanitized_metadata = self.redactor.redact_value(metadata_value).sanitized
        sanitized_metadata_json = json.dumps(sanitized_metadata, ensure_ascii=True)
        event = PermissionEvent(
            id=f"perm_{uuid.uuid4().hex[:16]}",
            trace_id=trace_id,
            tool_name=tool_name,
            permission_level=permission_level,
            allowed=allowed,
            approved=approved,
            reason=sanitized_reason,
            suggested_action=sanitized_action,
            created_at=_now(),
            metadata=sanitized_metadata,
        )
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO permission_events (
                    id, trace_id, tool_name, permission_level, allowed, approved,
                    reason, suggested_action, created_at, metadata
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    event.trace_id,
                    event.tool_name,
                    event.permission_level.value,
                    int(event.allowed),
                    int(event.approved),
                    event.reason,
                    event.suggested_action,
                    event.created_at,
                    sanitized_metadata_json,
                ),
            )
        return event

    def list_permission_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, trace_id, tool_name, permission_level, allowed, approved,
                       reason, suggested_action, created_at, metadata
                FROM permission_events
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def create_approval_event(
        self,
        *,
        grant_id: str,
        session_id: str,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments_hash: str,
        outcome: str,
        expires_at: str,
        isolation_level: str,
        degraded: bool,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        event_id = f"approval_{uuid.uuid4().hex[:16]}"
        sanitized_metadata = self.redactor.redact_mapping(metadata or {}).sanitized
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO approval_events (
                    id, grant_id, session_id, run_id, tool_call_id, tool_name,
                    arguments_hash, outcome, expires_at, isolation_level,
                    degraded, created_at, metadata
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    grant_id,
                    session_id,
                    run_id,
                    tool_call_id,
                    tool_name,
                    arguments_hash,
                    outcome,
                    expires_at,
                    isolation_level,
                    int(degraded),
                    _now(),
                    json.dumps(sanitized_metadata, ensure_ascii=True),
                ),
            )
        return event_id

    def _memory_observe_existing(
        self,
        *,
        identity_key: str,
        semantic_key: str,
        scope: str,
        status_for_count,
        updated_at: str,
        source_trace_id: str,
        confidence: float,
    ) -> dict[str, Any] | None:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            tombstone = conn.execute(
                """
                SELECT * FROM memories
                WHERE semantic_key = ? AND scope = ? AND status = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (semantic_key, scope, MemoryStatus.FORGOTTEN.value),
            ).fetchone()
            if tombstone is not None:
                return dict(tombstone)
            row = conn.execute(
                "SELECT * FROM memories WHERE identity_key = ? ORDER BY updated_at DESC LIMIT 1",
                (identity_key,),
            ).fetchone()
            if row is None:
                return None
            next_count = int(row["observation_count"]) + 1
            status = status_for_count(next_count)
            conn.execute(
                """
                UPDATE memories
                SET observation_count = ?, status = ?, updated_at = ?,
                    source_trace_id = ?, confidence = ?
                WHERE id = ?
                """,
                (next_count, status, updated_at, source_trace_id, confidence, row["id"]),
            )
            if status == MemoryStatus.ACTIVE.value:
                self._memory_supersede_conflicts(
                    conn,
                    memory_type=str(row["memory_type"]),
                    semantic_key=semantic_key,
                    scope=scope,
                    keep_id=str(row["id"]),
                    now=updated_at,
                )
            updated = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (row["id"],)
            ).fetchone()
            assert updated is not None
            return dict(updated)

    def _memory_forget(
        self,
        *,
        semantic_key: str,
        scope: str,
        updated_at: str,
    ) -> dict[str, Any] | None:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM memories WHERE semantic_key = ? AND scope = ?",
                (semantic_key, scope),
            ).fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE memories SET status = ?, updated_at = ? WHERE id = ?",
                    (MemoryStatus.FORGOTTEN.value, updated_at, row["id"]),
                )
            if not rows:
                return None
            updated = conn.execute(
                "SELECT * FROM memories WHERE id = ?", (rows[-1]["id"],)
            ).fetchone()
            assert updated is not None
            return dict(updated)

    def _memory_list_records(self, *, limit: int) -> list[dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, memory_type, title, content, tags, source_trace_id,
                       confidence, created_at, updated_at, semantic_key, scope,
                       status, observation_count, expiration_policy, expires_at,
                       identity_key, importance, source_kind, last_confirmed_at,
                       last_used_at, use_count
                FROM memories
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def _memory_delete(self, memory_id: str) -> bool:
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cursor.rowcount > 0

    def _memory_insert_record(self, record: MemoryRecord, *, supersede_conflicts: bool) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO memories (
                    id, memory_type, title, content, tags, source_trace_id,
                    confidence, created_at, updated_at, semantic_key, scope,
                    status, observation_count, expiration_policy, expires_at,
                    identity_key, importance, source_kind, last_confirmed_at,
                    last_used_at, use_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    _memory_type_value(record.memory_type),
                    record.title,
                    record.content,
                    json.dumps(record.tags, ensure_ascii=True),
                    record.source_trace_id,
                    record.confidence,
                    record.created_at,
                    record.updated_at,
                    record.semantic_key,
                    record.scope,
                    record.status.value,
                    record.observation_count,
                    record.expiration_policy.value,
                    record.expires_at,
                    record.identity_key,
                    record.importance,
                    record.source_kind.value,
                    record.last_confirmed_at,
                    record.last_used_at,
                    record.use_count,
                ),
            )
            if supersede_conflicts:
                self._memory_supersede_conflicts(
                    conn,
                    memory_type=_memory_type_value(record.memory_type),
                    semantic_key=record.semantic_key,
                    scope=record.scope,
                    keep_id=record.id,
                    now=record.updated_at,
                )

    def _memory_mark_used(self, *, memory_ids: list[str], used_at: str) -> None:
        if not memory_ids:
            return
        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(
                """
                UPDATE memories
                SET last_used_at = ?, use_count = use_count + 1
                WHERE id = ? AND status = ?
                """,
                [
                    (used_at, memory_id, MemoryStatus.ACTIVE.value)
                    for memory_id in memory_ids
                ],
            )

    def _evolution_insert_candidate(self, record: dict[str, Any]) -> None:
        code_diff = self.redactor.redact_text(str(record.get("code_diff", ""))).sanitized
        hypothesis_json = self.redactor.redact_text(
            str(record.get("hypothesis_json", "{}"))
        ).sanitized
        metrics_json = self.redactor.redact_text(
            str(record.get("metrics_json", "{}"))
        ).sanitized
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO evolution_archive (
                    candidate_id, run_id, parent_id, generation, benchmark_id,
                    mode, code_diff, code_sha256, harness_spec_hash,
                    train_score, holdout_score, latency_ms, token_cost,
                    total_tokens, verdict, trace_ref, hypothesis_json,
                    metrics_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(record["candidate_id"]),
                    str(record["run_id"]),
                    record.get("parent_id"),
                    int(record["generation"]),
                    str(record["benchmark_id"]),
                    str(record.get("mode", "code")),
                    str(code_diff),
                    str(record["code_sha256"]),
                    str(record["harness_spec_hash"]),
                    float(record["train_score"]),
                    (
                        float(record["holdout_score"])
                        if record.get("holdout_score") is not None
                        else None
                    ),
                    float(record["latency_ms"]),
                    str(record["token_cost"]),
                    int(record.get("total_tokens", 0)),
                    str(record["verdict"]),
                    str(record["trace_ref"]),
                    str(hypothesis_json),
                    str(metrics_json),
                    str(record["created_at"]),
                ),
            )

    def _evolution_list_candidates(
        self,
        *,
        run_id: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if run_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM evolution_archive
                    WHERE run_id = ?
                    ORDER BY generation ASC, created_at ASC, candidate_id ASC
                    LIMIT ?
                    """,
                    (run_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM evolution_archive
                    ORDER BY created_at DESC, candidate_id ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(row) for row in rows]

    def _evolution_get_candidate(self, candidate_id: str) -> dict[str, Any] | None:
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM evolution_archive WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _memory_supersede_conflicts(
        conn: sqlite3.Connection,
        *,
        memory_type: str,
        semantic_key: str,
        scope: str,
        keep_id: str,
        now: str,
    ) -> None:
        conn.execute(
            """
            UPDATE memories SET status = ?, updated_at = ?
            WHERE memory_type = ? AND semantic_key = ? AND scope = ?
                  AND status = ? AND id != ?
            """,
            (
                MemoryStatus.SUPERSEDED.value,
                now,
                memory_type,
                semantic_key,
                scope,
                MemoryStatus.ACTIVE.value,
                keep_id,
            ),
        )


class MemoryStore:
    def __init__(self, persistence: Any) -> None:
        from minicode.persistence import memory_persistence

        self.persistence = memory_persistence(persistence)
        self.persistence.initialize()

    def add_memory(self, candidate: MemoryCandidate) -> MemoryRecord:
        candidate = candidate.model_copy(update={"status": MemoryStatus.APPROVED})
        status = MemoryPromotionPolicy.status_for(
            candidate,
            candidate.observation_count,
        )
        return self._write_record(
            candidate.model_copy(update={"status": status}),
            active=status is MemoryStatus.ACTIVE,
        )

    def observe_candidate(self, candidate: MemoryCandidate) -> MemoryRecord:
        """Persist an observation and promote it only under the shared policy."""
        if candidate.status is MemoryStatus.FORGOTTEN:
            return self.forget(
                semantic_key=self._semantic_key(candidate),
                scope=candidate.scope,
            )
        candidate = candidate.model_copy(
            update={"semantic_key": self._semantic_key(candidate)}
        )
        identity_key = self._identity_key(candidate)
        existing = self.persistence.observe_existing(
            identity_key=identity_key,
            semantic_key=candidate.semantic_key,
            scope=candidate.scope,
            status_for_count=lambda count: MemoryPromotionPolicy.status_for(
                candidate, count
            ).value,
            updated_at=_now(),
            source_trace_id=candidate.source_trace_id,
            confidence=candidate.confidence,
        )
        if existing is not None:
            return _memory_from_row(existing)

        status = MemoryPromotionPolicy.status_for(
            candidate,
            candidate.observation_count,
        )
        return self._write_record(candidate.model_copy(update={"status": status}), active=False)

    def forget(self, *, semantic_key: str, scope: str = "global") -> MemoryRecord:
        forgotten = self.persistence.forget(
            semantic_key=semantic_key,
            scope=scope,
            updated_at=_now(),
        )
        if forgotten is not None:
            return _memory_from_row(forgotten)
        return self._write_record(
            MemoryCandidate(
                memory_type=MemoryType.USER_FACT,
                title="forgotten memory",
                content=f"Forgotten memory: {semantic_key}",
                tags=["tombstone"],
                source_trace_id="forget",
                confidence=1.0,
                semantic_key=semantic_key,
                scope=scope,
                status=MemoryStatus.FORGOTTEN,
            ),
            active=False,
        )

    def search_memory(
        self,
        query: str,
        limit: int = 5,
        *,
        scope: str | None = None,
        memory_types: set[MemoryType] | None = None,
        match_strategy: TermMatchStrategy = DEFAULT_TERM_MATCH_STRATEGY,
    ) -> list[MemorySearchResult]:
        from minicode.memory.scoring import MemoryScorer

        scorer = MemoryScorer(strategy=match_strategy)
        results: list[MemorySearchResult] = []
        for memory in self.list_memory(
            limit=1000,
            memory_types=memory_types,
            scope=scope,
        ):
            scored = scorer.score(memory, query, scope=scope)
            if query.strip() and not scored.matched_terms:
                continue
            results.append(
                MemorySearchResult(
                    memory=memory,
                    score=scored.total,
                    matched_terms=list(scored.matched_terms),
                )
            )
        return sorted(
            results,
            key=lambda item: (item.score, item.memory.updated_at),
            reverse=True,
        )[:limit]

    def list_memory(
        self,
        limit: int = 50,
        *,
        memory_types: set[MemoryType] | None = None,
        scope: str | None = None,
    ) -> list[MemoryRecord]:
        records = [
            item
            for item in self.list_records(include_inactive=False)
            if item.status is MemoryStatus.ACTIVE
            and (memory_types is None or item.memory_type in memory_types)
            and (scope is None or item.scope in {"global", scope})
        ]
        return records[:limit]

    def list_records(self, *, include_inactive: bool = True, limit: int = 1000) -> list[MemoryRecord]:
        records = [
            _memory_from_row(row)
            for row in self.persistence.list_records(limit=limit)
        ]
        now = datetime.now(timezone.utc)
        normalized: list[MemoryRecord] = []
        for item in records:
            if item.expires_at and _is_expired(item.expires_at, now):
                item = item.model_copy(update={"status": MemoryStatus.EXPIRED})
            if include_inactive or item.status is MemoryStatus.ACTIVE:
                normalized.append(item)
        return normalized

    def delete_memory(self, memory_id: str) -> bool:
        return self.persistence.delete(memory_id)

    def get(self, memory_id: str) -> MemoryRecord | None:
        return next(
            (
                item
                for item in self.list_records(include_inactive=True)
                if item.id == memory_id
            ),
            None,
        )

    def mark_used(self, memory_ids: list[str], *, used_at: str | None = None) -> None:
        self.persistence.mark_used(memory_ids, used_at or _now())

    def _write_record(self, candidate: MemoryCandidate, *, active: bool) -> MemoryRecord:
        memory_id = f"mem_{uuid.uuid4().hex[:16]}"
        created_at = _now()
        requested_active = active or candidate.status is MemoryStatus.ACTIVE
        guarded_status = (
            MemoryStatus.REJECTED
            if requested_active and not MemoryPromotionPolicy.allows_promotion(candidate)
            else candidate.status
        )
        candidate = candidate.model_copy(
            update={
                "semantic_key": self._semantic_key(candidate),
                "status": (
                    MemoryStatus.EXPIRED
                    if candidate.expires_at
                    and _is_expired(candidate.expires_at, datetime.now(timezone.utc))
                    else guarded_status
                ),
            }
        )
        sanitized = self.persistence.redactor.redact_value(
            candidate.model_dump(mode="json")
        ).sanitized
        identity_key = self._identity_key(candidate)
        record = MemoryRecord(
            id=memory_id,
            identity_key=identity_key,
            memory_type=candidate.memory_type,
            title=sanitized["title"],
            content=sanitized["content"],
            tags=sanitized["tags"],
            source_trace_id=candidate.source_trace_id,
            confidence=candidate.confidence,
            semantic_key=candidate.semantic_key,
            scope=candidate.scope,
            status=candidate.status,
            observation_count=candidate.observation_count,
            expiration_policy=candidate.expiration_policy,
            expires_at=candidate.expires_at,
            importance=candidate.importance,
            source_kind=candidate.source_kind,
            last_confirmed_at=candidate.last_confirmed_at,
            last_used_at=candidate.last_used_at,
            use_count=candidate.use_count,
            created_at=created_at,
            updated_at=created_at,
        )
        self.persistence.insert_record(
            record,
            supersede_conflicts=record.status is MemoryStatus.ACTIVE,
        )
        return record

    @staticmethod
    def _semantic_key(candidate: MemoryCandidate) -> str:
        if candidate.semantic_key:
            return candidate.semantic_key
        match = re.search(r"\b(branch|language|python|java|port)\s*=?", candidate.content, re.I)
        if match:
            return f"project:{match.group(1).lower()}"
        fallback = f"{candidate.title}\n{candidate.content}".casefold().encode("utf-8")
        return f"memory:{hashlib.sha256(fallback).hexdigest()[:16]}"

    @staticmethod
    def _identity_key(candidate: MemoryCandidate) -> str:
        normalized = " ".join(candidate.content.casefold().split())
        value = "|".join(
            (
                _memory_type_value(candidate.memory_type),
                candidate.scope,
                candidate.semantic_key,
                normalized,
            )
        )
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

def _memory_from_row(row: dict[str, Any]) -> MemoryRecord:
    tags = row.get("tags", "[]")
    return MemoryRecord(
        id=str(row["id"]),
        memory_type=str(row["memory_type"]),
        title=str(row["title"]),
        content=str(row["content"]),
        tags=json.loads(tags) if isinstance(tags, str) else tags,
        source_trace_id=str(row["source_trace_id"]),
        confidence=float(row["confidence"]),
        semantic_key=str(row.get("semantic_key") or ""),
        scope=str(row.get("scope") or "global"),
        status=MemoryStatus(str(row.get("status") or MemoryStatus.ACTIVE.value)),
        observation_count=int(row.get("observation_count") or 1),
        expiration_policy=MemoryExpirationPolicy(
            str(row.get("expiration_policy") or MemoryExpirationPolicy.LONG_LIVED.value)
        ),
        expires_at=row.get("expires_at"),
        importance=float(row.get("importance") if row.get("importance") is not None else 0.5),
        source_kind=MemorySourceKind(str(row.get("source_kind") or "agent_run")),
        last_confirmed_at=row.get("last_confirmed_at"),
        last_used_at=row.get("last_used_at"),
        use_count=int(row.get("use_count") or 0),
        identity_key=str(row.get("identity_key") or ""),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _memory_type_value(memory_type: MemoryType | str) -> str:
    if isinstance(memory_type, MemoryType):
        return memory_type.value
    return str(memory_type)


def memory_semantic_key(
    *,
    memory_type: MemoryType | str,
    scope: str,
    subject: str,
) -> str:
    components = (
        _memory_type_value(memory_type),
        scope,
        subject,
    )
    normalized = tuple(_normalized_semantic_component(item) for item in components)
    if any(not item for item in normalized):
        raise ValueError("Memory semantic identity components must not be empty.")
    return ":".join(normalized)


def _normalized_semantic_component(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "-", normalized, flags=re.UNICODE).strip("- ")


def _is_expired(value: str, now: datetime) -> bool:
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return True
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp <= now


def _query_terms(query: str) -> list[str]:
    raw = query.lower().replace("_", " ").split()
    terms = [term.strip() for term in raw if len(term.strip()) >= 2]
    if not terms:
        compact = query.lower().strip()
        if compact:
            terms.append(compact)
    return terms
