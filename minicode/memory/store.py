from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
import hashlib
import re
from pathlib import Path
from typing import Any

import json
import os

from minicode.memory.models import (
    MemoryExpirationPolicy,
    MemoryCandidate,
    MemoryRecord,
    MemorySearchResult,
    MemoryStatus,
    MemoryType,
)
from minicode.security.models import PermissionEvent
from minicode.security.redaction import Redactor


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


PROMOTION_OBSERVATION_THRESHOLD = 2


class MemoryPromotionPolicy:
    observation_threshold = PROMOTION_OBSERVATION_THRESHOLD

    @classmethod
    def should_promote(cls, candidate: MemoryCandidate, observation_count: int) -> bool:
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


class SQLiteStore:
    def __init__(self, workspace: Path, redactor: Redactor | None = None) -> None:
        self.root = workspace / ".minicode"
        self.db_path = self.root / "minicode.db"
        self.redactor = redactor or Redactor()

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
                    identity_key TEXT NOT NULL DEFAULT ''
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


class MemoryStore:
    def __init__(self, sqlite_store: SQLiteStore) -> None:
        self.sqlite_store = sqlite_store
        self.sqlite_store.initialize()

    def add_memory(self, candidate: MemoryCandidate) -> MemoryRecord:
        return self._write_record(
            candidate.model_copy(update={"status": MemoryStatus.APPROVED}),
            active=True,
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
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM memories WHERE identity_key = ? ORDER BY updated_at DESC LIMIT 1",
                (identity_key,),
            ).fetchone()
            tombstone = conn.execute(
                """
                SELECT * FROM memories
                WHERE semantic_key = ? AND scope = ? AND status = ?
                ORDER BY updated_at DESC LIMIT 1
                """,
                (candidate.semantic_key, candidate.scope, MemoryStatus.FORGOTTEN.value),
            ).fetchone()
            if tombstone is not None:
                return _memory_from_row(dict(tombstone))
            if row is not None:
                next_count = int(row["observation_count"]) + 1
                promote = (
                    MemoryPromotionPolicy.should_promote(candidate, next_count)
                    and candidate.expiration_policy
                    is not MemoryExpirationPolicy.EPHEMERAL
                )
                status = MemoryStatus.ACTIVE if promote else MemoryStatus.CANDIDATE
                if candidate.status is MemoryStatus.APPROVED:
                    status = MemoryStatus.ACTIVE
                conn.execute(
                    """
                    UPDATE memories
                    SET observation_count = ?, status = ?, updated_at = ?,
                        source_trace_id = ?, confidence = ?
                    WHERE id = ?
                    """,
                    (
                        next_count,
                        status.value,
                        _now(),
                        candidate.source_trace_id,
                        candidate.confidence,
                        row["id"],
                    ),
                )
                updated = conn.execute(
                    "SELECT * FROM memories WHERE id = ?", (row["id"],)
                ).fetchone()
                assert updated is not None
                if status is MemoryStatus.ACTIVE:
                    self._supersede_conflicts(conn, candidate, str(row["id"]))
                return _memory_from_row(dict(updated))

        if candidate.expiration_policy is MemoryExpirationPolicy.EPHEMERAL:
            status = MemoryStatus.REJECTED
        elif MemoryPromotionPolicy.should_promote(
            candidate, candidate.observation_count
        ):
            status = MemoryStatus.ACTIVE
        else:
            status = MemoryStatus.CANDIDATE
        return self._write_record(candidate.model_copy(update={"status": status}), active=False)

    def forget(self, *, semantic_key: str, scope: str = "global") -> MemoryRecord:
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM memories WHERE semantic_key = ? AND scope = ?",
                (semantic_key, scope),
            ).fetchall()
            now = _now()
            for row in rows:
                conn.execute(
                    "UPDATE memories SET status = ?, updated_at = ? WHERE id = ?",
                    (MemoryStatus.FORGOTTEN.value, now, row["id"]),
                )
            if rows:
                updated = conn.execute(
                    "SELECT * FROM memories WHERE id = ?", (rows[-1]["id"],)
                ).fetchone()
                assert updated is not None
                return _memory_from_row(dict(updated))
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
    ) -> list[MemorySearchResult]:
        terms = _query_terms(query)
        if not terms:
            return []
        results: list[MemorySearchResult] = []
        for memory in self.list_memory(limit=1000):
            if scope is not None and memory.scope not in {"global", scope}:
                continue
            text = " ".join(
                [memory.title, memory.content, " ".join(memory.tags)]
            ).lower()
            matched = [term for term in terms if term in text]
            if not matched:
                continue
            score = float(len(matched) * 3)
            score += min(memory.confidence, 1.0)
            if any(term in memory.title.lower() for term in matched):
                score += 2.0
            if any(term in memory.tags for term in matched):
                score += 1.0
            if scope is not None and memory.scope == scope:
                score += 1.0
            results.append(
                MemorySearchResult(
                    memory=memory,
                    score=score,
                    matched_terms=matched,
                )
            )
        results.sort(key=lambda item: item.memory.updated_at, reverse=True)
        results.sort(key=lambda item: item.score, reverse=True)
        return results[:limit]

    def list_memory(self, limit: int = 50) -> list[MemoryRecord]:
        return [
            item
            for item in self.list_records(include_inactive=False)
            if item.status is MemoryStatus.ACTIVE
        ][:limit]

    def list_records(self, *, include_inactive: bool = True, limit: int = 1000) -> list[MemoryRecord]:
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, memory_type, title, content, tags, source_trace_id,
                       confidence, created_at, updated_at, semantic_key, scope,
                       status, observation_count, expiration_policy, expires_at,
                       identity_key
                FROM memories
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        records = [_memory_from_row(dict(row)) for row in rows]
        now = datetime.now(timezone.utc)
        normalized: list[MemoryRecord] = []
        for item in records:
            if item.expires_at and _is_expired(item.expires_at, now):
                item = item.model_copy(update={"status": MemoryStatus.EXPIRED})
            if include_inactive or item.status is MemoryStatus.ACTIVE:
                normalized.append(item)
        return normalized

    def delete_memory(self, memory_id: str) -> bool:
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            cursor = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cursor.rowcount > 0

    def _write_record(self, candidate: MemoryCandidate, *, active: bool) -> MemoryRecord:
        memory_id = f"mem_{uuid.uuid4().hex[:16]}"
        created_at = _now()
        candidate = candidate.model_copy(
            update={
                "semantic_key": self._semantic_key(candidate),
                "status": (
                    MemoryStatus.EXPIRED
                    if candidate.expires_at
                    and _is_expired(candidate.expires_at, datetime.now(timezone.utc))
                    else MemoryStatus.ACTIVE
                    if active and candidate.status is not MemoryStatus.FORGOTTEN
                    else candidate.status
                ),
            }
        )
        sanitized = self.sqlite_store.redactor.redact_value(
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
            created_at=created_at,
            updated_at=created_at,
        )
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            conn.execute(
                """
                INSERT INTO memories (
                    id, memory_type, title, content, tags, source_trace_id,
                    confidence, created_at, updated_at, semantic_key, scope,
                    status, observation_count, expiration_policy, expires_at,
                    identity_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.memory_type.value,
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
                ),
            )
            if record.status is MemoryStatus.ACTIVE:
                self._supersede_conflicts(conn, record, record.id)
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
                str(candidate.memory_type.value),
                candidate.scope,
                candidate.semantic_key,
                normalized,
            )
        )
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _supersede_conflicts(conn, candidate, keep_id: str) -> None:
        semantic_key = candidate.semantic_key
        scope = candidate.scope
        conn.execute(
            """
            UPDATE memories SET status = ?, updated_at = ?
            WHERE semantic_key = ? AND scope = ? AND status = ? AND id != ?
            """,
            (
                MemoryStatus.SUPERSEDED.value,
                _now(),
                semantic_key,
                scope,
                MemoryStatus.ACTIVE.value,
                keep_id,
            ),
        )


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
        identity_key=str(row.get("identity_key") or ""),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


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
