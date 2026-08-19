from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from minicode.persistence import ArtifactPersistence, artifact_persistence
from minicode.security.redaction import Redactor


class ArtifactRecord(BaseModel):
    id: str
    type: str
    path: str
    summary: str
    created_at: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ArtifactStore:
    def __init__(
        self,
        workspace: Path,
        persistence: ArtifactPersistence | object,
        redactor: Redactor | None = None,
    ) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.root = self.workspace / ".minicode" / "artifacts"
        self.root.mkdir(parents=True, exist_ok=True)
        self.persistence = artifact_persistence(persistence)
        source_redactor = getattr(persistence, "redactor", None)
        self.redactor = redactor or source_redactor or Redactor()

    def write_text(
        self,
        artifact_type: str,
        content: str,
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> ArtifactRecord:
        artifact_id = f"art_{uuid.uuid4().hex[:16]}"
        created_at = datetime.now(timezone.utc).isoformat()
        content_result = self.redactor.redact_text(content)
        summary_result = self.redactor.redact_text(summary)
        metadata_result = self.redactor.redact_mapping(metadata or {})
        sanitized_metadata = dict(metadata_result.sanitized)
        stored_bytes = str(content_result.sanitized).encode("utf-8")
        sanitized_metadata["stored_content_sha256"] = hashlib.sha256(
            stored_bytes
        ).hexdigest()
        sanitized_metadata["stored_size_bytes"] = len(stored_bytes)
        if (
            content_result.redaction_count
            or summary_result.redaction_count
            or metadata_result.redaction_count
        ):
            sanitized_metadata["redaction_count"] = (
                content_result.redaction_count
                + summary_result.redaction_count
                + metadata_result.redaction_count
            )
            sanitized_metadata["redaction_categories"] = sorted(
                set(content_result.categories)
                | set(summary_result.categories)
                | set(metadata_result.categories)
            )
        path = self.root / f"{artifact_id}.txt"
        descriptor = os.open(
            path,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            offset = 0
            while offset < len(stored_bytes):
                offset += os.write(descriptor, stored_bytes[offset:])
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        record = ArtifactRecord(
            id=artifact_id,
            type=artifact_type,
            path=str(path),
            summary=str(summary_result.sanitized),
            created_at=created_at,
            metadata=sanitized_metadata,
        )
        self.persistence.create_artifact(
            artifact_id=record.id,
            artifact_type=record.type,
            path=record.path,
            summary=record.summary,
            created_at=record.created_at,
            metadata_json=json.dumps(record.metadata, ensure_ascii=True),
        )
        return record

    def list(self) -> list[ArtifactRecord]:
        return [
            self._record_from_row(row)
            for row in self.persistence.list_artifacts()
        ]

    def get(self, artifact_id: str) -> ArtifactRecord:
        row = self.persistence.get_artifact(artifact_id)
        if row is None:
            raise KeyError(f"Unknown artifact: {artifact_id}")
        return self._record_from_row(row)

    def read_text(self, artifact_id: str) -> str:
        record = self.get(artifact_id)
        return Path(record.path).read_text(encoding="utf-8")

    @staticmethod
    def _record_from_row(row: dict[str, Any]) -> ArtifactRecord:
        metadata = row.get("metadata", "{}")
        return ArtifactRecord(
            id=str(row["id"]),
            type=str(row["type"]),
            path=str(row["path"]),
            summary=str(row["summary"]),
            created_at=str(row["created_at"]),
            metadata=json.loads(metadata) if isinstance(metadata, str) else metadata,
        )
