from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict


class CheckpointRowEnvelope(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    checkpoint_id: str
    session_id: str
    run_id: str
    sequence: int
    boundary: str
    schema_version: int
    created_at: str
    payload_json: str
    payload_hash: str
    previous_checkpoint_id: str | None


class ReadOnlyRecoverySnapshot:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @property
    def query_only(self) -> bool:
        row = self._connection.execute("PRAGMA query_only").fetchone()
        return bool(row and int(row[0]) == 1)

    @property
    def in_transaction(self) -> bool:
        return self._connection.in_transaction

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            """
            SELECT id, task, trace_path, status, started_at, finished_at
            FROM trace_runs
            WHERE id = ?
            """,
            (run_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            """
            SELECT id, status, started_at, finished_at
            FROM trace_runs
            ORDER BY started_at DESC, id ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def list_checkpoint_rows(self, run_id: str) -> list[CheckpointRowEnvelope]:
        try:
            rows = self._connection.execute(
                """
                SELECT checkpoint_id, session_id, run_id, sequence, boundary,
                       schema_version, created_at, payload_json, payload_hash,
                       previous_checkpoint_id
                FROM run_checkpoints
                WHERE run_id = ?
                ORDER BY sequence ASC, checkpoint_id ASC
                """,
                (run_id,),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return []
            raise
        return [CheckpointRowEnvelope.model_validate(dict(row)) for row in rows]

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            """
            SELECT id, type, path, summary, created_at, metadata
            FROM artifacts
            WHERE id = ?
            """,
            (artifact_id,),
        ).fetchone()
        return dict(row) if row is not None else None


class ReadOnlyRecoveryRepository:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.db_path = self.workspace / ".minicode" / "minicode.db"

    @contextmanager
    def snapshot(self) -> Iterator[ReadOnlyRecoverySnapshot]:
        uri = f"file:{quote(str(self.db_path), safe='/')}?mode=ro"
        connection = sqlite3.connect(uri, uri=True, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            yield ReadOnlyRecoverySnapshot(connection)
        finally:
            if connection.in_transaction:
                connection.rollback()
            connection.close()
