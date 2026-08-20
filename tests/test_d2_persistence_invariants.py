from __future__ import annotations

import sqlite3

from minicode.context.artifact_store import ArtifactStore
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.runtime.permissions import PermissionBroker
from minicode.trace.logger import JSONLTraceLogger


def test_domain_consumers_hold_narrow_persistence_views(tmp_path):
    store = SQLiteStore(tmp_path)
    store.initialize()
    artifact_store = ArtifactStore(tmp_path, store)
    memory_store = MemoryStore(store)
    trace = JSONLTraceLogger.create(tmp_path, session_id="sess_boundary")
    permission_broker = PermissionBroker(store, trace)

    assert not hasattr(memory_store, "sqlite_store")
    assert not hasattr(artifact_store, "store")
    assert not hasattr(permission_broker, "store")
    assert {
        "observe_existing",
        "forget",
        "list_records",
        "delete",
        "insert_record",
    }.issubset(set(dir(memory_store.persistence)))
    assert set(dir(artifact_store.persistence)) >= {
        "create_artifact",
        "list_artifacts",
        "get_artifact",
    }
    assert set(dir(permission_broker.audit_persistence)) >= {
        "create_permission_event",
        "create_approval_event",
    }
    assert not hasattr(memory_store.persistence, "create_artifact")
    assert not hasattr(artifact_store.persistence, "create_permission_event")
    assert not hasattr(permission_broker.audit_persistence, "decide")


def test_sqlite_schema_is_unchanged_by_capability_views(tmp_path):
    store = SQLiteStore(tmp_path)
    store.initialize()
    expected = {
        "trace_runs": {"id", "task", "trace_path", "status", "started_at", "finished_at"},
        "skill_metadata": {"name", "description", "enabled", "updated_at"},
        "artifacts": {"id", "type", "path", "summary", "created_at", "metadata"},
        "memories": {
            "id", "memory_type", "title", "content", "tags", "source_trace_id",
            "confidence", "created_at", "updated_at", "semantic_key", "scope",
            "status", "observation_count", "expiration_policy", "expires_at", "identity_key",
            "importance", "source_kind", "last_confirmed_at", "last_used_at", "use_count",
        },
        "permission_events": {
            "id", "trace_id", "tool_name", "permission_level", "allowed", "approved",
            "reason", "suggested_action", "created_at", "metadata",
        },
        "approval_events": {
            "id", "grant_id", "session_id", "run_id", "tool_call_id", "tool_name",
            "arguments_hash", "outcome", "expires_at", "isolation_level", "degraded",
            "created_at", "metadata",
        },
    }
    with sqlite3.connect(store.db_path) as connection:
        actual = {
            table: {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            for table in expected
        }
    assert actual == expected
