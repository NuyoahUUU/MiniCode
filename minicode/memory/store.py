from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import json
import os

from minicode.memory.models import (
    MemoryCandidate,
    MemoryRecord,
    MemorySearchResult,
)
from minicode.security.models import PermissionEvent
from minicode.security.redaction import Redactor


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
                    updated_at TEXT NOT NULL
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
        memory_id = f"mem_{uuid.uuid4().hex[:16]}"
        created_at = _now()
        sanitized = self.sqlite_store.redactor.redact_value(
            candidate.model_dump(mode="json")
        ).sanitized
        record = MemoryRecord(
            id=memory_id,
            memory_type=candidate.memory_type,
            title=sanitized["title"],
            content=sanitized["content"],
            tags=sanitized["tags"],
            source_trace_id=candidate.source_trace_id,
            confidence=candidate.confidence,
            created_at=created_at,
            updated_at=created_at,
        )
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            conn.execute(
                """
                INSERT INTO memories (
                    id, memory_type, title, content, tags, source_trace_id,
                    confidence, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.id,
                    record.memory_type,
                    record.title,
                    record.content,
                    json.dumps(record.tags, ensure_ascii=True),
                    record.source_trace_id,
                    record.confidence,
                    record.created_at,
                    record.updated_at,
                ),
            )
        return record

    def search_memory(self, query: str, limit: int = 5) -> list[MemorySearchResult]:
        terms = _query_terms(query)
        if not terms:
            return []
        results: list[MemorySearchResult] = []
        for memory in self.list_memory(limit=1000):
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
            results.append(
                MemorySearchResult(
                    memory=memory,
                    score=score,
                    matched_terms=matched,
                )
            )
        results.sort(key=lambda item: (-item.score, item.memory.updated_at))
        return results[:limit]

    def list_memory(self, limit: int = 50) -> list[MemoryRecord]:
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, memory_type, title, content, tags, source_trace_id,
                       confidence, created_at, updated_at
                FROM memories
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [_memory_from_row(dict(row)) for row in rows]

    def delete_memory(self, memory_id: str) -> bool:
        with sqlite3.connect(self.sqlite_store.db_path) as conn:
            cursor = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cursor.rowcount > 0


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
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _query_terms(query: str) -> list[str]:
    raw = query.lower().replace("_", " ").split()
    terms = [term.strip() for term in raw if len(term.strip()) >= 2]
    if not terms:
        compact = query.lower().strip()
        if compact:
            terms.append(compact)
    return terms
