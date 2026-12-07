"""Narrow persistence capability contracts and SQLite-backed views.

The views intentionally keep the legacy ``SQLiteStore`` as their compatibility
implementation.  Consumers receive only the capability needed by their owner;
SQLite connection, schema, and transaction mechanics remain centralized there.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from minicode.security.models import PermissionEvent
    from minicode.security.redaction import Redactor


class MemoryPersistence(Protocol):
    redactor: "Redactor"

    def initialize(self) -> None: ...

    def observe_existing(
        self,
        *,
        identity_key: str,
        semantic_key: str,
        scope: str,
        status_for_count: Callable[[int], str],
        updated_at: str,
        source_trace_id: str,
        confidence: float,
    ) -> dict[str, Any] | None: ...

    def forget(self, *, semantic_key: str, scope: str, updated_at: str) -> dict[str, Any] | None: ...

    def list_records(self, *, limit: int) -> list[dict[str, Any]]: ...

    def delete(self, memory_id: str) -> bool: ...

    def insert_record(self, record: Any, *, supersede_conflicts: bool) -> None: ...

    def mark_used(self, memory_ids: list[str], used_at: str) -> None: ...


class ArtifactPersistence(Protocol):
    def create_artifact(
        self,
        artifact_id: str,
        artifact_type: str,
        path: str,
        summary: str,
        created_at: str,
        metadata_json: str,
    ) -> None: ...

    def list_artifacts(self) -> list[dict[str, Any]]: ...

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None: ...


class TracePersistence(Protocol):
    def start_run(self, task: str, trace_path: str, run_id: str | None = None) -> str: ...

    def finish_run(self, run_id: str, status: str) -> None: ...


class SkillMetadataPersistence(Protocol):
    def sync_skill_metadata(self, skills: list[object]) -> None: ...


class SecurityAuditPersistence(Protocol):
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
    ) -> "PermissionEvent": ...

    def list_permission_events(self, limit: int = 100) -> list[dict[str, Any]]: ...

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
    ) -> str: ...


class EvolutionArchivePersistence(Protocol):
    def insert_evolution_candidate(self, record: dict[str, Any]) -> None: ...

    def list_evolution_candidates(
        self,
        *,
        run_id: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]: ...

    def get_evolution_candidate(self, candidate_id: str) -> dict[str, Any] | None: ...


class SQLiteMemoryPersistence:
    __slots__ = ("__backend",)

    def __init__(self, store: Any) -> None:
        self.__backend = store

    @property
    def redactor(self) -> "Redactor":
        return self.__backend.redactor

    def initialize(self) -> None:
        self.__backend.initialize()

    def observe_existing(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.__backend._memory_observe_existing(**kwargs)

    def forget(self, **kwargs: Any) -> dict[str, Any] | None:
        return self.__backend._memory_forget(**kwargs)

    def list_records(self, *, limit: int) -> list[dict[str, Any]]:
        return self.__backend._memory_list_records(limit=limit)

    def delete(self, memory_id: str) -> bool:
        return self.__backend._memory_delete(memory_id)

    def insert_record(self, record: Any, *, supersede_conflicts: bool) -> None:
        self.__backend._memory_insert_record(
            record,
            supersede_conflicts=supersede_conflicts,
        )

    def mark_used(self, memory_ids: list[str], used_at: str) -> None:
        self.__backend._memory_mark_used(memory_ids=memory_ids, used_at=used_at)


class SQLiteArtifactPersistence:
    __slots__ = ("__backend",)

    def __init__(self, store: Any) -> None:
        self.__backend = store

    def create_artifact(self, *args: Any, **kwargs: Any) -> None:
        self.__backend.create_artifact(*args, **kwargs)

    def list_artifacts(self) -> list[dict[str, Any]]:
        return self.__backend.list_artifacts()

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        return self.__backend.get_artifact(artifact_id)


class SQLiteTracePersistence:
    __slots__ = ("__backend",)

    def __init__(self, store: Any) -> None:
        self.__backend = store

    def start_run(self, *args: Any, **kwargs: Any) -> str:
        return self.__backend.start_run(*args, **kwargs)

    def finish_run(self, *args: Any, **kwargs: Any) -> None:
        self.__backend.finish_run(*args, **kwargs)


class SQLiteSkillMetadataPersistence:
    __slots__ = ("__backend",)

    def __init__(self, store: Any) -> None:
        self.__backend = store

    def sync_skill_metadata(self, skills: list[object]) -> None:
        self.__backend.sync_skill_metadata(skills)


class SQLiteSecurityAuditPersistence:
    __slots__ = ("__backend",)

    def __init__(self, store: Any) -> None:
        self.__backend = store

    def create_permission_event(self, **kwargs: Any) -> "PermissionEvent":
        return self.__backend.create_permission_event(**kwargs)

    def list_permission_events(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.__backend.list_permission_events(limit)

    def create_approval_event(self, **kwargs: Any) -> str:
        return self.__backend.create_approval_event(**kwargs)


def memory_persistence(value: Any) -> MemoryPersistence:
    if isinstance(value, SQLiteMemoryPersistence) or (
        hasattr(value, "observe_existing") and not hasattr(value, "db_path")
    ):
        return value
    return SQLiteMemoryPersistence(value)


def artifact_persistence(value: Any) -> ArtifactPersistence:
    if isinstance(value, SQLiteArtifactPersistence) or (
        hasattr(value, "create_artifact") and not hasattr(value, "db_path")
    ):
        return value
    return SQLiteArtifactPersistence(value)


def trace_persistence(value: Any) -> TracePersistence:
    if isinstance(value, SQLiteTracePersistence) or (
        hasattr(value, "start_run") and not hasattr(value, "db_path")
    ):
        return value
    return SQLiteTracePersistence(value)


def skill_metadata_persistence(value: Any) -> SkillMetadataPersistence:
    if isinstance(value, SQLiteSkillMetadataPersistence) or (
        hasattr(value, "sync_skill_metadata") and not hasattr(value, "db_path")
    ):
        return value
    return SQLiteSkillMetadataPersistence(value)


def security_audit_persistence(value: Any) -> SecurityAuditPersistence:
    if isinstance(value, SQLiteSecurityAuditPersistence) or (
        hasattr(value, "create_permission_event") and not hasattr(value, "db_path")
    ):
        return value
    return SQLiteSecurityAuditPersistence(value)


class SQLiteEvolutionArchivePersistence:
    __slots__ = ("__backend",)

    def __init__(self, store: Any) -> None:
        self.__backend = store

    def insert_evolution_candidate(self, record: dict[str, Any]) -> None:
        self.__backend._evolution_insert_candidate(record)

    def list_evolution_candidates(
        self,
        *,
        run_id: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        return self.__backend._evolution_list_candidates(run_id=run_id, limit=limit)

    def get_evolution_candidate(self, candidate_id: str) -> dict[str, Any] | None:
        return self.__backend._evolution_get_candidate(candidate_id)


def evolution_archive_persistence(value: Any) -> EvolutionArchivePersistence:
    if isinstance(value, SQLiteEvolutionArchivePersistence) or (
        hasattr(value, "insert_evolution_candidate") and not hasattr(value, "db_path")
    ):
        return value
    return SQLiteEvolutionArchivePersistence(value)
