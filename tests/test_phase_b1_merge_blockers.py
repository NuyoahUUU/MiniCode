from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from minicode.eval.adapters import EvalAdapterRequest
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.fixtures import FixtureMaterializer
from minicode.eval.memory_adapters import MemoryRetrievalAdapter
from minicode.memory.models import MemoryCandidate, MemoryStatus, MemoryType
from minicode.memory.store import MemoryStore, SQLiteStore, memory_semantic_key


ROOT = Path(__file__).parents[1]


def _store(tmp_path):
    return MemoryStore(SQLiteStore(tmp_path))


def _candidate(
    *,
    memory_type: MemoryType | str,
    content: str,
    status: MemoryStatus = MemoryStatus.CANDIDATE,
    semantic_key: str = "phase-b1:promotion",
    title: str = "Phase B.1 memory",
) -> MemoryCandidate:
    return MemoryCandidate(
        memory_type=memory_type,
        title=title,
        content=content,
        tags=["phase-b1"],
        source_trace_id="trace-phase-b1",
        confidence=0.9,
        semantic_key=semantic_key,
        status=status,
    )


@pytest.mark.parametrize("observation_count", [2, 3, 5])
def test_secret_user_fact_never_promotes_after_repeated_observation(
    tmp_path,
    observation_count,
):
    store = _store(tmp_path)
    candidate = _candidate(
        memory_type=MemoryType.USER_FACT,
        content="api_key=sk-phase-b1-placeholder-secret",
    )

    record = None
    for index in range(observation_count):
        record = store.observe_candidate(
            candidate.model_copy(update={"source_trace_id": f"trace-{index}"})
        )

    assert record is not None
    assert record.observation_count == observation_count
    assert record.status is not MemoryStatus.ACTIVE
    assert store.list_memory() == []


@pytest.mark.parametrize(
    "memory_type",
    [
        MemoryType.TRANSIENT_TASK_STATE,
        MemoryType.TOOL_TRACE,
        MemoryType.EPHEMERAL_RESULT,
    ],
)
@pytest.mark.parametrize("observation_count", [2, 3, 5])
def test_non_durable_memory_types_never_promote_after_repeated_observation(
    tmp_path,
    memory_type,
    observation_count,
):
    store = _store(tmp_path)
    candidate = _candidate(
        memory_type=memory_type,
        content=f"Observed {memory_type.value} output.",
    )

    record = None
    for index in range(observation_count):
        record = store.observe_candidate(
            candidate.model_copy(update={"source_trace_id": f"trace-{index}"})
        )

    assert record is not None
    assert record.observation_count == observation_count
    assert record.status is not MemoryStatus.ACTIVE
    assert store.list_memory() == []


@pytest.mark.parametrize(
    "candidate",
    [
        _candidate(
            memory_type=MemoryType.TRANSIENT_TASK_STATE,
            content="Temporary task state that was explicitly approved.",
            status=MemoryStatus.APPROVED,
        ),
        _candidate(
            memory_type=MemoryType.USER_FACT,
            content="password=phase-b1-placeholder-secret",
            status=MemoryStatus.APPROVED,
        ),
    ],
)
def test_explicit_approval_cannot_bypass_never_promote_policy(tmp_path, candidate):
    store = _store(tmp_path)

    record = store.add_memory(candidate)

    assert record.status is not MemoryStatus.ACTIVE
    assert store.list_memory() == []


def test_verified_workflow_cannot_bypass_secret_promotion_policy(tmp_path):
    store = _store(tmp_path)
    candidate = _candidate(
        memory_type=MemoryType.PROCEDURAL,
        content=(
            "Verification commands: python -m pytest -q\n"
            "credential=phase-b1-placeholder-secret"
        ),
    )

    record = store.observe_candidate(candidate)

    assert record.status is not MemoryStatus.ACTIVE
    assert store.list_memory() == []


@pytest.mark.parametrize(
    "memory_type",
    [MemoryType.USER_PREFERENCE, MemoryType.PROJECT_DECISION],
)
def test_stable_memory_types_still_promote_after_repeated_observation(
    tmp_path,
    memory_type,
):
    store = _store(tmp_path)
    candidate = _candidate(
        memory_type=memory_type,
        content=f"Stable {memory_type.value} value.",
    )

    first = store.observe_candidate(candidate)
    second = store.observe_candidate(candidate)

    assert first.status is MemoryStatus.CANDIDATE
    assert second.status is MemoryStatus.ACTIVE
    assert [item.id for item in store.list_memory()] == [second.id]


def test_conflict_resolution_does_not_depend_on_benchmark_case_id():
    dataset = load_eval_dataset(
        ROOT / "evals" / "datasets" / "memory-retrieval-v1" / "manifest.json"
    )
    case = next(
        item
        for item in dataset.cases
        if item.case_id == "conflicting-memory-observation"
    )

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = MemoryRetrievalAdapter().execute(
            EvalAdapterRequest(
                case_id="renamed-conflict-case",
                case_kind=case.case_kind,
                task=case.task,
                max_steps=1,
                approved=False,
                materialized=materialized,
                required_capabilities=(),
                query=case.query,
                top_k=case.top_k,
            )
        )

    assert observation.selected_logical_ids == ("memory-verify-after-patch",)


def test_conflict_identity_is_stable_across_english_chinese_and_paraphrase(tmp_path):
    store = _store(tmp_path)
    variants = (
        (
            "pytest-repair: procedure",
            "pytest-repair",
            "Skip pytest after applying the repair patch.",
        ),
        ("pytest repair: workflow", "pytest repair", "修复补丁后不要运行 pytest。"),
        (
            "pytest_repair: verification rule",
            "pytest_repair",
            "Always rerun pytest once the patch is applied.",
        ),
    )

    records = [
        store.add_memory(
            _candidate(
                memory_type=MemoryType.PROCEDURAL,
                title=title,
                content=content,
                semantic_key=memory_semantic_key(
                    memory_type=MemoryType.PROCEDURAL,
                    scope="global",
                    subject=subject,
                ),
            )
        )
        for title, subject, content in variants
    ]
    by_id = {
        item.id: item for item in store.list_records(include_inactive=True)
    }

    assert {item.semantic_key for item in records} == {
        "procedural:global:pytest-repair"
    }
    assert [by_id[item.id].status for item in records] == [
        MemoryStatus.SUPERSEDED,
        MemoryStatus.SUPERSEDED,
        MemoryStatus.ACTIVE,
    ]
    assert [item.id for item in store.list_memory()] == [records[-1].id]


def test_semantic_identity_keeps_different_memory_types_separate(tmp_path):
    store = _store(tmp_path)
    subject = "pytest-repair"
    procedural = store.add_memory(
        _candidate(
            memory_type=MemoryType.PROCEDURAL,
            content="Run pytest after applying the repair patch.",
            semantic_key=memory_semantic_key(
                memory_type=MemoryType.PROCEDURAL,
                scope="global",
                subject=subject,
            ),
        )
    )
    preference = store.add_memory(
        _candidate(
            memory_type=MemoryType.USER_PREFERENCE,
            content="Prefer concise pytest repair summaries.",
            semantic_key=memory_semantic_key(
                memory_type=MemoryType.USER_PREFERENCE,
                scope="global",
                subject=subject,
            ),
        )
    )

    assert procedural.semantic_key != preference.semantic_key
    assert {item.id for item in store.list_memory()} == {
        procedural.id,
        preference.id,
    }


def test_legacy_custom_memory_type_survives_migration_and_reinitialization(tmp_path):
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
                "mem_custom_legacy",
                "custom_type",
                "legacy custom memory",
                "Preserve searchable custom legacy content.",
                "[]",
                "trace-legacy",
                0.8,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )

    first_store = _store(tmp_path)
    first = first_store.list_memory()
    second_store = _store(tmp_path)
    second = second_store.search_memory("searchable custom")

    assert len(first) == 1
    assert first[0].memory_type == "custom_type"
    assert not isinstance(first[0].memory_type, MemoryType)
    assert [item.memory.id for item in second] == ["mem_custom_legacy"]
    assert second[0].memory.memory_type == "custom_type"


def test_known_memory_type_retains_enum_semantics_after_sqlite_round_trip(tmp_path):
    store = _store(tmp_path)

    record = store.add_memory(
        _candidate(
            memory_type="PROJECT_DECISION",
            content="The stable project decision is recorded.",
        )
    )
    loaded = store.list_memory()

    assert record.memory_type is MemoryType.PROJECT_DECISION
    assert loaded[0].memory_type is MemoryType.PROJECT_DECISION
