from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone

from minicode.agent.state import RunState, RunStatus
from minicode.memory.store import SQLiteStore
from minicode.runtime.checkpoint_verifier import CheckpointChainVerifier
from minicode.runtime.checkpoints import (
    CheckpointBoundary,
    CheckpointCodec,
    CheckpointSnapshotV1,
    SQLiteCheckpointStore,
)
from minicode.runtime.recovery_repository import ReadOnlyRecoveryRepository
from minicode.runtime.run_context import RunArtifactRef, RunContext
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallStatus
from minicode.security.redaction import Redactor
from minicode.skills.models import SkillDefinition


def _runtime(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    sqlite_store.start_run("inspect repo", "trace.jsonl", run_id="run_chain")
    checkpoint_store = SQLiteCheckpointStore(sqlite_store.db_path)
    state = RunState.create(session_id="sess_chain", run_id="run_chain")
    state.start()
    context = RunContext.create(
        state=state,
        task="inspect repo",
        workspace=tmp_path,
        max_steps=5,
    )
    return sqlite_store, checkpoint_store, context


def _snapshot(
    context,
    *,
    boundary: CheckpointBoundary,
    previous: str | None,
    sequence: int | None = None,
):
    return CheckpointCodec().snapshot_from_context(
        context,
        boundary=boundary,
        sequence=sequence or context.increment_checkpoint_sequence(),
        previous_checkpoint_id=previous,
        redactor=Redactor(),
    )


def _verify(tmp_path):
    repository = ReadOnlyRecoveryRepository(tmp_path)
    with repository.snapshot() as snapshot:
        return CheckpointChainVerifier().verify("run_chain", snapshot)


def _error_codes(verification):
    return {item.code for item in verification.errors}


def _canonical_hash(payload: dict) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def test_valid_real_sqlite_chain_passes_without_writes(tmp_path):
    sqlite_store, store, context = _runtime(tmp_path)
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_STARTED, previous=None)
    )
    store.save(
        _snapshot(
            context,
            boundary=CheckpointBoundary.TOOL_PROPOSED,
            previous=first.checkpoint_id,
        )
    )
    before = sqlite_store.db_path.read_bytes()

    verification = _verify(tmp_path)

    assert verification.valid is True
    assert verification.checkpoint_count == 2
    assert verification.first_sequence == 1
    assert verification.latest_sequence == 2
    assert verification.schema_versions == (2,)
    assert sqlite_store.db_path.read_bytes() == before


def test_sequence_gap_and_previous_link_mismatch_fail(tmp_path):
    _, store, context = _runtime(tmp_path)
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_STARTED, previous=None)
    )
    store.save(
        _snapshot(
            context,
            boundary=CheckpointBoundary.TOOL_PROPOSED,
            previous="checkpoint_wrong",
            sequence=3,
        )
    )

    verification = _verify(tmp_path)

    assert verification.valid is False
    assert {
        "checkpoint_sequence_gap",
        "checkpoint_previous_link_mismatch",
    } <= _error_codes(verification)


def test_duplicate_sequence_is_detected_from_raw_rows(tmp_path):
    sqlite_store, store, context = _runtime(tmp_path)
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_STARTED, previous=None)
    )
    second = _snapshot(
        context,
        boundary=CheckpointBoundary.TOOL_PROPOSED,
        previous=first.checkpoint_id,
    )
    with sqlite3.connect(sqlite_store.db_path) as conn:
        conn.execute("ALTER TABLE run_checkpoints RENAME TO original_checkpoints")
        conn.execute(
            """
            CREATE TABLE run_checkpoints (
                checkpoint_id TEXT,
                session_id TEXT,
                run_id TEXT,
                sequence INTEGER,
                boundary TEXT,
                schema_version INTEGER,
                created_at TEXT,
                payload_json TEXT,
                payload_hash TEXT,
                previous_checkpoint_id TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO run_checkpoints SELECT * FROM original_checkpoints"
        )
        payload = CheckpointCodec().encode(second)
        conn.execute(
            """
            INSERT INTO run_checkpoints VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                second.checkpoint_id,
                second.session_id,
                second.run_id,
                1,
                second.boundary.value,
                second.schema_version,
                second.created_at.isoformat(),
                payload,
                second.payload_hash,
                second.previous_checkpoint_id,
            ),
        )

    assert "checkpoint_sequence_duplicate" in _error_codes(_verify(tmp_path))


def test_payload_hash_row_identity_and_corrupt_json_are_detected(tmp_path):
    sqlite_store, store, context = _runtime(tmp_path)
    checkpoint = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_STARTED, previous=None)
    )
    with sqlite3.connect(sqlite_store.db_path) as conn:
        payload = json.loads(
            conn.execute(
                "SELECT payload_json FROM run_checkpoints WHERE checkpoint_id = ?",
                (checkpoint.checkpoint_id,),
            ).fetchone()[0]
        )
        payload["sanitized_task"] = "tampered"
        conn.execute(
            "UPDATE run_checkpoints SET payload_json = ?, session_id = ? "
            "WHERE checkpoint_id = ?",
            (json.dumps(payload), "sess_wrong", checkpoint.checkpoint_id),
        )

    codes = _error_codes(_verify(tmp_path))
    assert "checkpoint_payload_hash_mismatch" in codes
    assert "checkpoint_identity_mismatch" in codes

    with sqlite3.connect(sqlite_store.db_path) as conn:
        conn.execute(
            "UPDATE run_checkpoints SET payload_json = ? WHERE checkpoint_id = ?",
            ("{broken", checkpoint.checkpoint_id),
        )
    assert "checkpoint_json_corrupt" in _error_codes(_verify(tmp_path))


def test_unsupported_schema_and_invalid_datetime_fail_closed(tmp_path):
    sqlite_store, store, context = _runtime(tmp_path)
    checkpoint = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_STARTED, previous=None)
    )
    with sqlite3.connect(sqlite_store.db_path) as conn:
        payload = json.loads(
            conn.execute(
                "SELECT payload_json FROM run_checkpoints"
            ).fetchone()[0]
        )
        payload["schema_version"] = 99
        conn.execute(
            "UPDATE run_checkpoints SET schema_version = 99, payload_json = ?",
            (json.dumps(payload),),
        )
    assert "checkpoint_schema_unsupported" in _error_codes(_verify(tmp_path))

    with sqlite3.connect(sqlite_store.db_path) as conn:
        payload["schema_version"] = 2
        payload["created_at"] = "not-a-datetime"
        payload_without_hash = dict(payload)
        payload_without_hash.pop("payload_hash", None)
        payload["payload_hash"] = _canonical_hash(payload_without_hash)
        conn.execute(
            "UPDATE run_checkpoints SET schema_version = 2, created_at = ?, "
            "payload_json = ?, payload_hash = ? WHERE checkpoint_id = ?",
            (
                "not-a-datetime",
                json.dumps(payload),
                payload["payload_hash"],
                checkpoint.checkpoint_id,
            ),
        )
    assert "checkpoint_datetime_invalid" in _error_codes(_verify(tmp_path))


def test_terminal_boundary_followed_by_tool_boundary_is_rejected(tmp_path):
    sqlite_store, store, context = _runtime(tmp_path)
    context.terminate(
        success=False,
        status=RunStatus.FAILED,
        reason_code="failed",
        sanitized_reason="failed",
        final_answer_present=False,
    )
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_FAILED, previous=None)
    )
    second = CheckpointCodec().seal(
        first.model_copy(
            update={
                "checkpoint_id": "checkpoint_after_terminal",
                "sequence": 2,
                "previous_checkpoint_id": first.checkpoint_id,
                "boundary": CheckpointBoundary.TOOL_PROPOSED,
                "payload_hash": "",
            }
        )
    )
    store.save(second)
    sqlite_store.finish_run("run_chain", "failed")

    assert "checkpoint_terminal_regression" in _error_codes(_verify(tmp_path))


def test_run_status_cannot_regress_from_terminal_to_running(tmp_path):
    sqlite_store, store, context = _runtime(tmp_path)
    context.terminate(
        success=False,
        status=RunStatus.FAILED,
        reason_code="failed",
        sanitized_reason="failed",
        final_answer_present=False,
    )
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_FAILED, previous=None)
    )
    second = CheckpointCodec().seal(
        first.model_copy(
            update={
                "checkpoint_id": "checkpoint_status_regression",
                "sequence": 2,
                "previous_checkpoint_id": first.checkpoint_id,
                "run_status": RunStatus.RUNNING,
                "boundary": CheckpointBoundary.RUN_STARTED,
                "payload_hash": "",
            }
        )
    )
    store.save(second)
    sqlite_store.finish_run("run_chain", "running")

    assert "run_status_regression" in _error_codes(_verify(tmp_path))


def test_tool_record_cannot_disappear_or_change_identity(tmp_path):
    _, store, context = _runtime(tmp_path)
    identity = context.begin_step(1)
    context.tool_calls.propose(
        tool_call_id="tool_chain",
        step_id=identity.step_id,
        parent_model_call_id=identity.model_call_id,
        tool_name="read_file",
        normalized_arguments_hash="a" * 64,
        sanitized_arguments_summary="path README.md",
        permission_classification="READ_ONLY",
        side_effect_class=SideEffectClass.READ_ONLY,
    )
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.TOOL_PROPOSED, previous=None)
    )
    changed_record = first.tool_calls[0].model_copy(update={"tool_name": "grep_code"})
    changed = CheckpointCodec().seal(
        first.model_copy(
            update={
                "checkpoint_id": "checkpoint_tool_changed",
                "sequence": 2,
                "previous_checkpoint_id": first.checkpoint_id,
                "tool_calls": [changed_record],
                "payload_hash": "",
            }
        )
    )
    store.save(changed)
    disappeared = CheckpointCodec().seal(
        changed.model_copy(
            update={
                "checkpoint_id": "checkpoint_tool_disappeared",
                "sequence": 3,
                "previous_checkpoint_id": changed.checkpoint_id,
                "tool_calls": [],
                "payload_hash": "",
            }
        )
    )
    store.save(disappeared)

    codes = _error_codes(_verify(tmp_path))
    assert "tool_ledger_regression" in codes
    assert "tool_record_disappeared" in codes


def test_terminal_tool_record_cannot_return_to_started(tmp_path):
    _, store, context = _runtime(tmp_path)
    identity = context.begin_step(1)
    context.tool_calls.propose(
        tool_call_id="tool_terminal",
        step_id=identity.step_id,
        parent_model_call_id=identity.model_call_id,
        tool_name="read_file",
        normalized_arguments_hash="a" * 64,
        sanitized_arguments_summary="path README.md",
        permission_classification="READ_ONLY",
        side_effect_class=SideEffectClass.READ_ONLY,
    )
    context.tool_calls.mark_ready("tool_terminal")
    context.tool_calls.mark_started("tool_terminal")
    context.tool_calls.mark_succeeded("tool_terminal")
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.TOOL_TERMINAL, previous=None)
    )
    regressed_record = first.tool_calls[0].model_copy(
        update={
            "status": ToolCallStatus.STARTED,
            "finished_at": None,
            "result_ok": None,
            "revision": first.tool_calls[0].revision + 1,
        }
    )
    regressed = CheckpointCodec().seal(
        first.model_copy(
            update={
                "checkpoint_id": "checkpoint_tool_regressed",
                "sequence": 2,
                "previous_checkpoint_id": first.checkpoint_id,
                "tool_calls": [regressed_record],
                "payload_hash": "",
            }
        )
    )
    store.save(regressed)

    assert "tool_ledger_regression" in _error_codes(_verify(tmp_path))


def test_skill_revision_and_same_revision_hash_are_monotonic(tmp_path):
    _, store, context = _runtime(tmp_path)
    context.activate_skill(
        SkillDefinition(
            name="review",
            description="review",
            intent="review",
            tools=["read_file"],
            permission="read_only",
            boundary="workspace",
            instructions="review",
        ),
        selection_source="manual",
        selected_at_step=0,
    )
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.SKILL_ACTIVATED, previous=None)
    )
    changed_skill = first.active_skill.model_copy(update={"definition_hash": "f" * 64})
    changed = CheckpointCodec().seal(
        first.model_copy(
            update={
                "checkpoint_id": "checkpoint_skill_changed",
                "sequence": 2,
                "previous_checkpoint_id": first.checkpoint_id,
                "active_skill": changed_skill,
                "payload_hash": "",
            }
        )
    )
    store.save(changed)

    codes = _error_codes(_verify(tmp_path))
    assert "skill_revision_regression" in codes


def test_artifact_reference_cannot_drift_or_disappear(tmp_path):
    _, store, context = _runtime(tmp_path)
    context.add_artifact_ref(
        RunArtifactRef(
            artifact_id="art_chain",
            tool_call_id="tool_chain",
            artifact_type="tool_output",
            sanitized_summary="summary",
            content_hash="a" * 64,
            created_at=datetime.now(timezone.utc),
        )
    )
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.TOOL_TERMINAL, previous=None)
    )
    drifted_ref = first.artifact_refs[0].model_copy(update={"content_hash": "b" * 64})
    drifted = CheckpointCodec().seal(
        first.model_copy(
            update={
                "checkpoint_id": "checkpoint_artifact_drifted",
                "sequence": 2,
                "previous_checkpoint_id": first.checkpoint_id,
                "artifact_refs": [drifted_ref],
                "payload_hash": "",
            }
        )
    )
    store.save(drifted)
    removed = CheckpointCodec().seal(
        drifted.model_copy(
            update={
                "checkpoint_id": "checkpoint_artifact_removed",
                "sequence": 3,
                "previous_checkpoint_id": drifted.checkpoint_id,
                "artifact_refs": [],
                "payload_hash": "",
            }
        )
    )
    store.save(removed)

    codes = _error_codes(_verify(tmp_path))
    assert "artifact_fingerprint_regression" in codes
    assert "artifact_reference_regression" in codes


def test_read_only_repository_uses_query_only_transaction_snapshot(tmp_path):
    _runtime(tmp_path)
    repository = ReadOnlyRecoveryRepository(tmp_path)

    with repository.snapshot() as snapshot:
        assert snapshot.query_only is True
        assert snapshot.in_transaction is True
        assert snapshot.get_run("run_chain")["status"] == "running"
        try:
            snapshot._connection.execute("UPDATE trace_runs SET status = 'failed'")
        except sqlite3.OperationalError as exc:
            assert "readonly" in str(exc).lower()
        else:  # pragma: no cover - protects the read-only product contract
            raise AssertionError("read-only snapshot accepted a write")


def test_mixed_schema_chain_is_inspectable_but_invalid(tmp_path):
    _, store, context = _runtime(tmp_path)
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_STARTED, previous=None)
    )
    current = _snapshot(
        context,
        boundary=CheckpointBoundary.TOOL_PROPOSED,
        previous=first.checkpoint_id,
    )
    legacy_payload = current.model_dump(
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
    store.save(
        CheckpointCodec().seal(
            CheckpointSnapshotV1(
                schema_version=1,
                payload_hash="",
                **legacy_payload,
            )
        )
    )

    verification = _verify(tmp_path)

    assert verification.schema_versions == (1, 2)
    assert "checkpoint_schema_mixed" in _error_codes(verification)


def test_session_identity_and_context_revision_cannot_regress(tmp_path):
    sqlite_store, store, context = _runtime(tmp_path)
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.RUN_STARTED, previous=None)
    )
    second = _snapshot(
        context,
        boundary=CheckpointBoundary.TOOL_PROPOSED,
        previous=first.checkpoint_id,
    )
    second = CheckpointCodec().seal(
        second.model_copy(
            update={
                "session_id": "sess_other",
                "context_revision": max(0, first.context_revision - 1),
                "payload_hash": "",
            }
        )
    )
    store.save(second)
    with sqlite3.connect(sqlite_store.db_path) as conn:
        conn.execute(
            "UPDATE run_checkpoints SET session_id = ? WHERE checkpoint_id = ?",
            ("sess_other", second.checkpoint_id),
        )

    codes = _error_codes(_verify(tmp_path))
    assert "checkpoint_identity_mismatch" in codes
    assert "checkpoint_context_revision_regression" in codes


def test_active_skill_revision_cannot_decrease(tmp_path):
    _, store, context = _runtime(tmp_path)
    context.activate_skill(
        SkillDefinition(
            name="review",
            description="review",
            intent="review",
            tools=["read_file"],
            permission="read_only",
            boundary="workspace",
            instructions="review",
        ),
        selection_source="manual",
        selected_at_step=0,
    )
    first = store.save(
        _snapshot(context, boundary=CheckpointBoundary.SKILL_ACTIVATED, previous=None)
    )
    regressed_skill = first.active_skill.model_copy(update={"activation_revision": 0})
    second = CheckpointCodec().seal(
        first.model_copy(
            update={
                "checkpoint_id": "checkpoint_skill_regressed",
                "sequence": 2,
                "previous_checkpoint_id": first.checkpoint_id,
                "active_skill": regressed_skill,
                "payload_hash": "",
            }
        )
    )
    store.save(second)

    assert "skill_revision_regression" in _error_codes(_verify(tmp_path))
