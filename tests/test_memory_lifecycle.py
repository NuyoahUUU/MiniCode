from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from minicode.agent.models import AgentStep, ToolCall, ToolResult
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.models import (
    MemoryCandidate,
    MemoryExpirationPolicy,
    MemorySourceKind,
    MemoryStatus,
    MemoryType,
)
from minicode.memory.store import MemoryStore, SQLiteStore
from pydantic import ValidationError


def _store(tmp_path):
    return MemoryStore(SQLiteStore(tmp_path))


def _candidate(
    content,
    *,
    semantic_key="project:branch",
    scope="project:minicode",
    memory_type=MemoryType.PROJECT_DECISION,
    status=MemoryStatus.CANDIDATE,
    expiration_policy=MemoryExpirationPolicy.LONG_LIVED,
    expires_at=None,
):
    return MemoryCandidate(
        memory_type=memory_type,
        title="project state",
        content=content,
        tags=["project-state"],
        source_trace_id="trace-lifecycle",
        confidence=0.9,
        semantic_key=semantic_key,
        scope=scope,
        status=status,
        expiration_policy=expiration_policy,
        expires_at=expires_at,
    )


def test_repeated_candidate_observation_promotes_without_duplicate_rows(tmp_path):
    store = _store(tmp_path)
    candidate = _candidate("branch=feature/context-memory")

    first = store.observe_candidate(candidate)
    second = store.observe_candidate(
        candidate.model_copy(update={"source_trace_id": "trace-second"})
    )

    assert first.id == second.id
    assert first.status is MemoryStatus.CANDIDATE
    assert second.status is MemoryStatus.ACTIVE
    assert second.observation_count == 2
    assert len(store.list_records(include_inactive=True)) == 1
    assert [item.id for item in store.list_memory()] == [second.id]


def test_approved_conflict_supersedes_old_active_record_in_same_scope(tmp_path):
    store = _store(tmp_path)
    old = store.add_memory(_candidate("branch=main"))
    new = store.add_memory(_candidate("branch=feature/final"))

    records = {item.id: item for item in store.list_records(include_inactive=True)}

    assert records[old.id].status is MemoryStatus.SUPERSEDED
    assert records[new.id].status is MemoryStatus.ACTIVE
    assert [item.id for item in store.list_memory()] == [new.id]


def test_same_semantic_key_in_different_scopes_does_not_conflict(tmp_path):
    store = _store(tmp_path)
    global_record = store.add_memory(
        _candidate("language=Python", semantic_key="preference:language", scope="global")
    )
    project_record = store.add_memory(
        _candidate(
            "language=Java",
            semantic_key="preference:language",
            scope="project:minicode",
        )
    )

    assert {item.id for item in store.list_memory()} == {
        global_record.id,
        project_record.id,
    }


def test_expired_rejected_and_forgotten_records_never_enter_normal_retrieval(tmp_path):
    store = _store(tmp_path)
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    expired = store.add_memory(
        _candidate(
            "temporary port 9000",
            semantic_key="runtime:port",
            expiration_policy=MemoryExpirationPolicy.TIME_SCOPED,
            expires_at=past,
        )
    )
    rejected = store.observe_candidate(
        _candidate(
            "temporary command",
            semantic_key="runtime:command",
            memory_type=MemoryType.TRANSIENT_TASK_STATE,
            expiration_policy=MemoryExpirationPolicy.EPHEMERAL,
        )
    )
    active = store.add_memory(_candidate("branch=feature/forget"))
    forgotten = store.forget(semantic_key="project:branch", scope="project:minicode")

    assert expired.status is MemoryStatus.EXPIRED
    assert rejected.status is MemoryStatus.REJECTED
    assert forgotten.status is MemoryStatus.FORGOTTEN
    assert active.id == forgotten.id
    assert store.list_memory() == []
    assert store.search_memory("temporary branch command") == []

    resurrected = store.observe_candidate(_candidate("branch=feature/forget"))
    assert resurrected.status is MemoryStatus.FORGOTTEN
    assert store.list_memory() == []


def test_extractor_classifies_explicit_memory_and_blocks_ephemeral_or_secret_data():
    extractor = MemoryExtractor()
    step = AgentStep(
        index=1,
        thought="Read the synthetic project.",
        tool_call=ToolCall(name="read_file", arguments={"path": "README.md"}),
        tool_result=ToolResult(name="read_file", ok=True, content="read"),
    )

    remembered = extractor.extract_success(
        task="Remember that my preferred language is Python.",
        source_trace_id="trace-remember",
        selected_skill="repo_summary",
        steps=[step],
        final_answer="done",
    )
    temporary = extractor.extract_success(
        task="Remember the temporary port 9000 for this run.",
        source_trace_id="trace-temporary",
        selected_skill="repo_summary",
        steps=[step],
        final_answer="done",
    )
    secret = extractor.extract_success(
        task="Remember that the placeholder API key is sk-test-placeholder.",
        source_trace_id="trace-secret",
        selected_skill="repo_summary",
        steps=[step],
        final_answer="done",
    )

    assert len(remembered) == 1
    assert remembered[0].memory_type is MemoryType.USER_PREFERENCE
    assert remembered[0].status is MemoryStatus.APPROVED
    assert remembered[0].semantic_key == "preference:language"
    assert "preferred language is Python" in remembered[0].content
    assert temporary[0].expiration_policy is MemoryExpirationPolicy.EPHEMERAL
    assert temporary[0].memory_type is MemoryType.TRANSIENT_TASK_STATE
    assert secret == []


def test_sqlite_initialization_additively_migrates_legacy_memory_rows(tmp_path):
    root = tmp_path / ".minicode"
    root.mkdir()
    database = root / "minicode.db"
    with sqlite3.connect(database) as conn:
        conn.execute(
            """
            CREATE TABLE memories (
                id TEXT PRIMARY KEY, memory_type TEXT NOT NULL,
                title TEXT NOT NULL, content TEXT NOT NULL, tags TEXT NOT NULL,
                source_trace_id TEXT NOT NULL, confidence REAL NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "mem_legacy",
                "procedural",
                "legacy workflow",
                "Run focused tests.",
                "[]",
                "trace-legacy",
                0.8,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )

    records = _store(tmp_path).list_memory()

    assert len(records) == 1
    assert records[0].id == "mem_legacy"
    assert records[0].status is MemoryStatus.ACTIVE
    assert records[0].expiration_policy is MemoryExpirationPolicy.LONG_LIVED


def test_memory_metadata_defaults_and_bounds():
    candidate = _candidate("branch=feature/scored-memory")

    assert candidate.importance == 0.5
    assert candidate.source_kind is MemorySourceKind.AGENT_RUN
    assert candidate.use_count == 0

    with pytest.raises(ValidationError):
        candidate.model_copy(update={"importance": 1.1}).model_validate(
            candidate.model_copy(update={"importance": 1.1}).model_dump()
        )


def test_sqlite_migrates_scoring_and_usage_columns(tmp_path):
    root = tmp_path / ".minicode"
    root.mkdir()
    database = root / "minicode.db"
    with sqlite3.connect(database) as conn:
        conn.execute(
            """
            CREATE TABLE memories (
                id TEXT PRIMARY KEY, memory_type TEXT NOT NULL,
                title TEXT NOT NULL, content TEXT NOT NULL, tags TEXT NOT NULL,
                source_trace_id TEXT NOT NULL, confidence REAL NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "mem_legacy_score", "procedural", "legacy", "Run tests.", "[]",
                "trace-old", 0.8, "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )

    record = _store(tmp_path).list_memory()[0]

    assert record.importance == 0.5
    assert record.source_kind is MemorySourceKind.AGENT_RUN
    assert record.last_confirmed_at is None
    assert record.last_used_at is None
    assert record.use_count == 0


def test_mark_used_persists_usage_metadata(tmp_path):
    store = _store(tmp_path)
    record = store.add_memory(_candidate("branch=feature/usage"))

    store.mark_used([record.id], used_at="2026-02-03T04:05:06+00:00")

    updated = store.list_memory()[0]
    assert updated.last_used_at == "2026-02-03T04:05:06+00:00"
    assert updated.use_count == 1
