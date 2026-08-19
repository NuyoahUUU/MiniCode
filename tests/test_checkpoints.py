from __future__ import annotations

import json
import hashlib
import sqlite3
from datetime import datetime, timezone

import pytest

from minicode.agent.state import RunState, RunStatus
from minicode.memory.store import SQLiteStore
from minicode.runtime.checkpoints import (
    CHECKPOINT_SCHEMA_VERSION,
    CheckpointSnapshotV1,
    CheckpointBoundary,
    CheckpointCodec,
    CheckpointDecodeError,
    SQLiteCheckpointStore,
    TASK_VERIFIER_KIND,
)
from minicode.runtime.run_context import (
    PermissionStateSummary,
    RunArtifactRef,
    RunContext,
)
from minicode.runtime.tool_ledger import SideEffectClass
from minicode.security.redaction import Redactor
from minicode.skills.models import SkillDefinition


def _context(tmp_path, *, run_id: str = "run_1", task: str = "inspect repo"):
    state = RunState.create(session_id="sess_1", run_id=run_id)
    state.start()
    context = RunContext.create(
        state=state,
        task=task,
        workspace=tmp_path,
        max_steps=5,
    )
    identity = context.begin_step(1)
    context.tool_calls.propose(
        tool_call_id="tool_1",
        step_id=identity.step_id,
        parent_model_call_id=identity.model_call_id,
        tool_name="read_file",
        normalized_arguments_hash="a" * 64,
        sanitized_arguments_summary="path='README.md'",
        permission_classification="READ_ONLY",
        side_effect_class=SideEffectClass.READ_ONLY,
    )
    return context


def _snapshot(context, boundary=CheckpointBoundary.TOOL_PROPOSED):
    return CheckpointCodec().snapshot_from_context(
        context,
        boundary=boundary,
        sequence=context.increment_checkpoint_sequence(),
        previous_checkpoint_id=None,
        redactor=Redactor(),
    )


def test_checkpoint_codec_is_stable_round_trips_and_uses_utc(tmp_path):
    snapshot = _snapshot(_context(tmp_path))
    codec = CheckpointCodec()

    first = codec.encode(snapshot)
    second = codec.encode(snapshot)
    loaded = codec.decode(first)

    assert snapshot.schema_version == CHECKPOINT_SCHEMA_VERSION == 2
    assert first == second
    assert json.loads(first)["payload_hash"] == snapshot.payload_hash
    assert loaded == snapshot
    assert loaded.created_at.tzinfo == timezone.utc
    assert "pickle" not in first.lower()

    naive = snapshot.model_copy(
        update={"created_at": datetime(2026, 7, 13, 12, 0, 0)}
    )
    with pytest.raises(CheckpointDecodeError) as invalid_timezone:
        codec.seal(naive)
    assert invalid_timezone.value.code == "checkpoint_datetime_not_utc"


def test_checkpoint_codec_reads_v1_without_fabricating_recovery_evidence(tmp_path):
    codec = CheckpointCodec()
    current = _snapshot(_context(tmp_path))
    payload = current.model_dump(
        mode="python",
        exclude={
            "schema_version",
            "context_revision",
            "activity_lease",
            "task_verifier_kind",
            "task_verifier_digest",
            "task_recovery_capable",
            "sanitized_task_hash",
            "payload_hash",
        },
    )
    legacy = codec.seal(
        CheckpointSnapshotV1(
            schema_version=1,
            payload_hash="",
            **payload,
        )
    )

    loaded = codec.decode(codec.encode(legacy))

    assert isinstance(loaded, CheckpointSnapshotV1)
    assert loaded.schema_version == 1
    assert not hasattr(loaded, "activity_lease")
    assert not hasattr(loaded, "task_verifier_digest")


def test_v2_task_verifier_is_domain_separated_for_non_sensitive_task(tmp_path):
    task = "line one\r\nline two\n"
    snapshot = _snapshot(_context(tmp_path, task=task))

    assert snapshot.task_verifier_kind == TASK_VERIFIER_KIND
    assert snapshot.task_verifier_digest == hashlib.sha256(
        b"minicode:task-verifier:v2\0" + task.encode("utf-8")
    ).hexdigest()
    assert snapshot.task_recovery_capable is True


def test_v2_sensitive_task_never_persists_raw_task_digest(tmp_path):
    task = "use token=synthetic-sensitive-value"
    raw_digest = hashlib.sha256(
        b"minicode:task-verifier:v2\0" + task.encode("utf-8")
    ).hexdigest()

    encoded = CheckpointCodec().encode(_snapshot(_context(tmp_path, task=task)))
    payload = json.loads(encoded)

    assert payload["task_recovery_capable"] is False
    assert payload["task_verifier_digest"] is None
    assert payload["task_verifier_kind"] == "redacted_task_unverifiable_v1"
    assert raw_digest not in encoded
    assert "synthetic-sensitive-value" not in encoded


def test_checkpoint_codec_rejects_tampering_unknown_schema_and_corrupt_json(tmp_path):
    snapshot = _snapshot(_context(tmp_path))
    codec = CheckpointCodec()
    payload = json.loads(codec.encode(snapshot))
    payload["sanitized_task"] = "tampered"

    with pytest.raises(CheckpointDecodeError) as tampered:
        codec.decode(json.dumps(payload))
    assert tampered.value.code == "checkpoint_hash_mismatch"

    payload["schema_version"] = 99
    with pytest.raises(CheckpointDecodeError) as unknown:
        codec.decode(json.dumps(payload))
    assert unknown.value.code == "unsupported_checkpoint_schema"

    with pytest.raises(CheckpointDecodeError) as corrupt:
        codec.decode("{broken")
    assert corrupt.value.code == "corrupt_checkpoint_json"


def test_checkpoint_snapshot_contains_only_sanitized_contract_fields(tmp_path):
    secret = "sk-abcdefghijklmnopqrstuv"
    context = _context(tmp_path, task=f"inspect repo api_key={secret}")
    context.set_permission_summary(
        PermissionStateSummary(
            approved_count=1,
            last_decision_category=f"token={secret}",
        )
    )
    context.terminate(
        success=False,
        status=RunStatus.FAILED,
        reason_code="tool_execution_failed",
        sanitized_reason=f"failed password={secret}",
        final_answer_present=False,
    )

    encoded = CheckpointCodec().encode(
        _snapshot(context, CheckpointBoundary.RUN_FAILED)
    )

    assert secret not in encoded
    assert "[REDACTED:" in encoded
    assert "ExecutionPermit" not in encoded
    assert "ApprovalGrant" not in encoded
    assert "permit_id" not in encoded
    assert "instructions" not in encoded
    assert str(tmp_path) not in encoded


def test_checkpoint_codec_redacts_entire_snapshot_before_store_boundary(tmp_path):
    secret = "sk-abcdefghijklmnopqrstuv"
    context = _context(tmp_path)
    context.activate_skill(
        SkillDefinition(
            name="secret_skill",
            description="test",
            intent="test",
            tools=["read_file"],
            permission="read_only",
            boundary=f"password={secret}",
            instructions="safe body",
        ),
        selection_source="manual",
        selected_at_step=0,
    )
    context.tool_calls.propose(
        tool_call_id="tool_secret",
        step_id=context.current_step.step_id,
        parent_model_call_id=context.current_step.model_call_id,
        tool_name="read_file",
        normalized_arguments_hash="c" * 64,
        sanitized_arguments_summary=f"token={secret}",
        permission_classification="READ_ONLY",
        side_effect_class=SideEffectClass.READ_ONLY,
    )
    context.add_artifact_ref(
        RunArtifactRef(
            artifact_id="art_secret",
            tool_call_id="tool_1",
            artifact_type="read_file_output",
            sanitized_summary=f"api_key={secret}",
            content_hash="b" * 64,
            created_at=datetime.now(timezone.utc),
        )
    )

    encoded = CheckpointCodec().encode(_snapshot(context))

    assert secret not in encoded
    assert encoded.count("[REDACTED:") >= 3


def test_sqlite_checkpoint_store_saves_loads_and_orders_by_sequence(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    store = SQLiteCheckpointStore(sqlite_store.db_path, redactor=Redactor())
    context = _context(tmp_path)
    first = _snapshot(context, CheckpointBoundary.RUN_STARTED)
    second = _snapshot(context, CheckpointBoundary.TOOL_PROPOSED)

    saved_first = store.save(first)
    saved_second = store.save(second)

    assert store.load(saved_first.checkpoint_id) == saved_first
    assert store.load_latest("run_1") == saved_second
    assert [item.sequence for item in store.list_for_run("run_1")] == [1, 2]
    with sqlite3.connect(sqlite_store.db_path) as conn:
        rows = conn.execute(
            "SELECT sequence, boundary, payload_hash FROM run_checkpoints "
            "ORDER BY sequence"
        ).fetchall()
        memory_table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='memories'"
        ).fetchone()
    assert rows == [
        (1, "RUN_STARTED", saved_first.payload_hash),
        (2, "TOOL_PROPOSED", saved_second.payload_hash),
    ]
    assert memory_table == ("memories",)


def test_checkpoint_sequence_is_unique_per_run_but_can_restart_for_another_run(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    store = SQLiteCheckpointStore(sqlite_store.db_path, redactor=Redactor())
    first = _snapshot(_context(tmp_path, run_id="run_1"))
    store.save(first)

    with pytest.raises(ValueError, match="monotonic"):
        duplicate_sequence = first.model_copy(
            update={"checkpoint_id": "checkpoint_duplicate"}
        )
        store.save(CheckpointCodec().seal(duplicate_sequence))

    other = _snapshot(_context(tmp_path, run_id="run_2"))
    assert other.sequence == 1
    store.save(other)
    assert store.load_latest("run_2") == other


def test_sqlite_checkpoint_store_rejects_out_of_order_sequence(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    store = SQLiteCheckpointStore(sqlite_store.db_path, redactor=Redactor())
    context = _context(tmp_path)
    sequence_one = _snapshot(context, CheckpointBoundary.RUN_STARTED)
    sequence_two = _snapshot(context, CheckpointBoundary.TOOL_PROPOSED)

    store.save(sequence_two)
    with pytest.raises(ValueError, match="monotonic"):
        store.save(sequence_one)

    assert [item.sequence for item in store.list_for_run("run_1")] == [2]


def test_sqlite_store_defense_in_depth_redacts_before_writing(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    store = SQLiteCheckpointStore(sqlite_store.db_path, redactor=Redactor())
    context = _context(tmp_path, task="token=synthetic-secret-value")
    unsafe = _snapshot(context).model_copy(
        update={"sanitized_task": "token=synthetic-secret-value"}
    )
    saved = store.save(CheckpointCodec().seal(unsafe))

    with sqlite3.connect(sqlite_store.db_path) as conn:
        payload = conn.execute(
            "SELECT payload_json FROM run_checkpoints WHERE checkpoint_id = ?",
            (saved.checkpoint_id,),
        ).fetchone()[0]

    assert "synthetic-secret-value" not in payload
    assert "[REDACTED:" in payload
