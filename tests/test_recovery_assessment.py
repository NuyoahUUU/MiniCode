from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from minicode.agent.state import RunState, RunStatus
from minicode.context.artifact_store import ArtifactStore
from minicode.memory.store import SQLiteStore
from minicode.runtime.checkpoints import (
    CheckpointBoundary,
    CheckpointCodec,
    CheckpointSnapshotV1,
    SQLiteCheckpointStore,
)
from minicode.runtime.recovery import RunRecoveryService
from minicode.runtime.recovery_inputs import (
    MAX_TASK_BYTES,
    TaskInputError,
    TaskVerificationInput,
    read_task_file,
)
from minicode.runtime.recovery_models import (
    ArtifactVerificationStatus,
    RecoveryDisposition,
    SkillVerificationStatus,
    TaskVerificationStatus,
)
from minicode.runtime.run_context import RunArtifactRef, RunContext
from minicode.runtime.run_lease import RunLeaseManager, RunLeaseStatus
from minicode.runtime.tool_ledger import SideEffectClass
from minicode.security.redaction import Redactor
from minicode.skills.registry import SkillRegistry


def _persist_run(
    tmp_path: Path,
    *,
    task: str = "inspect repo",
    boundary: CheckpointBoundary = CheckpointBoundary.RUN_STARTED,
    terminal_status: RunStatus | None = None,
    active_skill: bool = False,
    started_tool: bool = False,
    artifact: bool = False,
    keep_lease: bool = False,
):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    sqlite_store.start_run(task, "trace.jsonl", run_id="run_recovery")
    state = RunState.create(session_id="sess_recovery", run_id="run_recovery")
    state.start()
    context = RunContext.create(
        state=state,
        task=task,
        workspace=tmp_path,
        max_steps=5,
    )
    lease = RunLeaseManager(tmp_path).acquire("run_recovery")
    context.set_activity_lease_evidence(lease.evidence)

    skill_path = None
    if active_skill:
        registry = SkillRegistry(tmp_path)
        skill = registry.get("repo_summary")
        context.activate_skill(
            skill,
            selection_source="manual",
            selected_at_step=0,
        )
        skill_path = Path(skill.source)

    if started_tool:
        identity = context.begin_step(1)
        context.tool_calls.propose(
            tool_call_id="tool_unknown",
            step_id=identity.step_id,
            parent_model_call_id=identity.model_call_id,
            tool_name="read_file",
            normalized_arguments_hash="a" * 64,
            sanitized_arguments_summary="path README.md",
            permission_classification="READ_ONLY",
            side_effect_class=SideEffectClass.READ_ONLY,
        )
        context.tool_calls.mark_ready("tool_unknown")
        context.tool_calls.mark_started("tool_unknown")

    artifact_record = None
    if artifact:
        artifact_store = ArtifactStore(tmp_path, sqlite_store)
        artifact_record = artifact_store.write_text(
            "tool_output",
            "stored artifact bytes\n",
            "artifact summary",
        )
        context.add_artifact_ref(
            RunArtifactRef(
                artifact_id=artifact_record.id,
                tool_call_id="tool_artifact",
                artifact_type=artifact_record.type,
                sanitized_summary=artifact_record.summary,
                content_hash=str(
                    artifact_record.metadata["stored_content_sha256"]
                ),
                created_at=datetime.fromisoformat(artifact_record.created_at),
            )
        )

    if terminal_status is not None:
        context.terminate(
            success=terminal_status is RunStatus.SUCCEEDED,
            status=terminal_status,
            reason_code="terminal",
            sanitized_reason="terminal",
            final_answer_present=terminal_status is RunStatus.SUCCEEDED,
        )
        sqlite_store.finish_run(
            "run_recovery",
            "success" if terminal_status is RunStatus.SUCCEEDED else "failed",
        )

    checkpoint = CheckpointCodec().snapshot_from_context(
        context,
        boundary=boundary,
        sequence=context.increment_checkpoint_sequence(),
        previous_checkpoint_id=None,
        redactor=Redactor(),
    )
    SQLiteCheckpointStore(sqlite_store.db_path).save(checkpoint)
    if not keep_lease:
        lease.release()
    return {
        "store": sqlite_store,
        "context": context,
        "lease": lease,
        "checkpoint": checkpoint,
        "skill_path": skill_path,
        "artifact": artifact_record,
    }


def _task(value: str = "inspect repo") -> TaskVerificationInput:
    return TaskVerificationInput.from_bytes(value.encode("utf-8"))


def test_inactive_valid_v2_safe_boundary_with_matching_task_can_prepare_plan(tmp_path):
    _persist_run(tmp_path)

    assessment = RunRecoveryService(tmp_path).inspect_run(
        "run_recovery", _task()
    )

    assert assessment.disposition is RecoveryDisposition.INACTIVE_SAFE_BOUNDARY
    assert assessment.activity_lease_status is RunLeaseStatus.INACTIVE
    assert assessment.chain_verification.valid is True
    assert assessment.safe_boundary is True
    assert assessment.task_verification.status is TaskVerificationStatus.VERIFIED
    assert assessment.active_skill_verification.status is SkillVerificationStatus.NOT_APPLICABLE
    assert assessment.can_prepare_continuation_plan is True
    assert assessment.blockers == ()


def test_active_and_unknown_activity_block_plan(tmp_path):
    active = _persist_run(tmp_path, keep_lease=True)
    try:
        assessment = RunRecoveryService(tmp_path).inspect_run(
            "run_recovery", _task()
        )
        assert assessment.disposition is RecoveryDisposition.ACTIVE_RUN
        assert assessment.can_prepare_continuation_plan is False
    finally:
        active["lease"].release()

    lease_path = tmp_path / ".minicode" / "leases" / "run_recovery.lock"
    lease_path.unlink()
    unknown = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert unknown.disposition is RecoveryDisposition.INACTIVE_ACTIVITY_UNKNOWN
    assert unknown.activity_lease_status is RunLeaseStatus.UNKNOWN
    assert unknown.can_prepare_continuation_plan is False


def test_unknown_effect_blocks_even_for_read_only_tool(tmp_path):
    _persist_run(
        tmp_path,
        boundary=CheckpointBoundary.TOOL_STARTED,
        started_tool=True,
    )

    assessment = RunRecoveryService(tmp_path).inspect_run(
        "run_recovery", _task()
    )

    assert assessment.disposition is RecoveryDisposition.BLOCKED_UNKNOWN_EFFECT
    assert len(assessment.unknown_effect_tool_calls) == 1
    assert assessment.unknown_effect_tool_calls[0].side_effect_class == "READ_ONLY"
    assert assessment.unknown_effect_tool_calls[0].retry_allowed is False
    assert assessment.can_prepare_continuation_plan is False


def test_corrupt_chain_and_succeeded_run_have_stable_dispositions(tmp_path):
    persisted = _persist_run(tmp_path)
    with sqlite3.connect(persisted["store"].db_path) as conn:
        conn.execute(
            "UPDATE run_checkpoints SET payload_json = '{broken' "
            "WHERE run_id = 'run_recovery'"
        )
    corrupt = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert corrupt.disposition is RecoveryDisposition.BLOCKED_CORRUPT_CHECKPOINT_CHAIN

    succeeded_path = tmp_path / "succeeded"
    succeeded_path.mkdir()
    _persist_run(
        succeeded_path,
        boundary=CheckpointBoundary.RUN_SUCCEEDED,
        terminal_status=RunStatus.SUCCEEDED,
    )
    succeeded = RunRecoveryService(succeeded_path).inspect_run(
        "run_recovery", _task()
    )
    assert succeeded.disposition is RecoveryDisposition.NOT_RESUMABLE_SUCCEEDED
    assert succeeded.can_prepare_continuation_plan is False


def test_task_unverified_mismatch_and_sensitive_are_fail_closed(tmp_path):
    _persist_run(tmp_path)
    service = RunRecoveryService(tmp_path)

    unverified = service.inspect_run("run_recovery")
    mismatch = service.inspect_run("run_recovery", _task("inspect another repo"))

    assert unverified.disposition is RecoveryDisposition.BLOCKED_TASK_UNVERIFIED
    assert unverified.task_verification.status is TaskVerificationStatus.UNVERIFIED
    assert mismatch.disposition is RecoveryDisposition.BLOCKED_TASK_MISMATCH
    assert mismatch.task_verification.status is TaskVerificationStatus.MISMATCH

    sensitive_path = tmp_path / "sensitive"
    sensitive_path.mkdir()
    sensitive_task = "inspect token=synthetic-sensitive-value"
    _persist_run(sensitive_path, task=sensitive_task)
    sensitive = RunRecoveryService(sensitive_path).inspect_run(
        "run_recovery",
        TaskVerificationInput.from_bytes(sensitive_task.encode("utf-8")),
    )
    serialized = sensitive.model_dump_json()
    assert sensitive.disposition is RecoveryDisposition.BLOCKED_TASK_SENSITIVE_UNVERIFIABLE
    assert sensitive.task_verification.actual_digest is None
    assert "synthetic-sensitive-value" not in serialized


def test_task_input_preserves_exact_bytes_and_rejects_invalid_or_oversize(tmp_path):
    crlf = TaskVerificationInput.from_bytes(b"line one\r\nline two\n")
    lf = TaskVerificationInput.from_bytes(b"line one\nline two\n")
    composed = TaskVerificationInput.from_bytes("é".encode("utf-8"))
    decomposed = TaskVerificationInput.from_bytes("e\u0301".encode("utf-8"))

    assert crlf.raw_bytes != lf.raw_bytes
    assert composed.raw_bytes != decomposed.raw_bytes
    assert TaskVerificationInput.from_bytes(b"trailing\n").text.endswith("\n")
    with pytest.raises(TaskInputError) as invalid:
        TaskVerificationInput.from_bytes(b"\xff")
    assert invalid.value.code == "task_invalid_utf8"
    with pytest.raises(TaskInputError) as oversized:
        TaskVerificationInput.from_bytes(b"x" * (MAX_TASK_BYTES + 1))
    assert oversized.value.code == "task_too_large"
    assert len(TaskVerificationInput.from_bytes(b"x" * MAX_TASK_BYTES).raw_bytes) == MAX_TASK_BYTES

    target = tmp_path / "task.txt"
    target.write_bytes(b"inspect repo")
    symlink = tmp_path / "task-link.txt"
    symlink.symlink_to(target)
    with pytest.raises(TaskInputError) as unsafe:
        read_task_file(symlink)
    assert unsafe.value.code == "task_file_unsafe"


def test_skill_match_drift_missing_and_source_invalid(tmp_path):
    persisted = _persist_run(tmp_path, active_skill=True)
    skill_path = persisted["skill_path"]
    before = {
        path.relative_to(tmp_path).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (tmp_path / ".minicode" / "skills").rglob("*")
        if path.is_file()
    }

    matched = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    after = {
        path.relative_to(tmp_path).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (tmp_path / ".minicode" / "skills").rglob("*")
        if path.is_file()
    }
    assert matched.active_skill_verification.status is SkillVerificationStatus.MATCH
    assert before == after

    original = skill_path.read_text(encoding="utf-8")
    skill_path.write_text(original + "\nchanged\n", encoding="utf-8")
    drifted = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert drifted.disposition is RecoveryDisposition.BLOCKED_SKILL_DRIFT

    skill_path.unlink()
    missing = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert missing.disposition is RecoveryDisposition.BLOCKED_SKILL_MISSING

    outside = tmp_path / "outside-skill.md"
    outside.write_text(original, encoding="utf-8")
    skill_path.symlink_to(outside)
    invalid = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert invalid.disposition is RecoveryDisposition.BLOCKED_SKILL_SOURCE_INVALID


def test_artifact_match_missing_drift_and_invalid_db_path(tmp_path):
    persisted = _persist_run(tmp_path, artifact=True)
    artifact = persisted["artifact"]
    artifact_path = Path(artifact.path)

    matched = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert matched.artifact_verifications[0].status is ArtifactVerificationStatus.MATCH
    assert matched.can_prepare_continuation_plan is True

    artifact_path.write_text("drifted bytes", encoding="utf-8")
    drifted = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert drifted.disposition is RecoveryDisposition.BLOCKED_ARTIFACT_DRIFT

    artifact_path.unlink()
    missing = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert missing.disposition is RecoveryDisposition.BLOCKED_ARTIFACT_MISSING

    artifact_path.write_text("stored artifact bytes\n", encoding="utf-8")
    with sqlite3.connect(persisted["store"].db_path) as conn:
        metadata = json.loads(
            conn.execute(
                "SELECT metadata FROM artifacts WHERE id = ?",
                (artifact.id,),
            ).fetchone()[0]
        )
        original_metadata = dict(metadata)
        metadata["stored_content_sha256"] = "f" * 64
        conn.execute(
            "UPDATE artifacts SET metadata = ? WHERE id = ?",
            (json.dumps(metadata), artifact.id),
        )
    metadata_drift = RunRecoveryService(tmp_path).inspect_run(
        "run_recovery", _task()
    )
    assert metadata_drift.disposition is RecoveryDisposition.BLOCKED_ARTIFACT_DRIFT

    with sqlite3.connect(persisted["store"].db_path) as conn:
        conn.execute(
            "UPDATE artifacts SET path = ?, metadata = ? WHERE id = ?",
            (
                str(tmp_path / "outside.txt"),
                json.dumps(original_metadata),
                artifact.id,
            ),
        )
    invalid = RunRecoveryService(tmp_path).inspect_run("run_recovery", _task())
    assert invalid.disposition is RecoveryDisposition.BLOCKED_ARTIFACT_INVALID_PATH


def test_artifact_symlink_is_invalid_and_never_followed(tmp_path):
    persisted = _persist_run(tmp_path, artifact=True)
    artifact = persisted["artifact"]
    artifact_path = Path(artifact.path)
    outside = tmp_path / "outside.txt"
    outside.write_text("stored artifact bytes\n", encoding="utf-8")
    artifact_path.unlink()
    artifact_path.symlink_to(outside)

    assessment = RunRecoveryService(tmp_path).inspect_run(
        "run_recovery", _task()
    )

    assert assessment.artifact_verifications[0].status is ArtifactVerificationStatus.INVALID_PATH
    assert assessment.can_prepare_continuation_plan is False


def test_artifact_directory_symlink_is_invalid_and_never_followed(tmp_path):
    _persist_run(tmp_path, artifact=True)
    artifacts_root = tmp_path / ".minicode" / "artifacts"
    real_root = tmp_path / ".minicode" / "artifacts-real"
    artifacts_root.rename(real_root)
    artifacts_root.symlink_to(real_root, target_is_directory=True)

    assessment = RunRecoveryService(tmp_path).inspect_run(
        "run_recovery", _task()
    )

    assert assessment.artifact_verifications[0].status is ArtifactVerificationStatus.INVALID_PATH
    assert assessment.disposition is RecoveryDisposition.BLOCKED_ARTIFACT_INVALID_PATH


def test_run_not_found_and_no_checkpoint_are_explained(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    service = RunRecoveryService(tmp_path)
    assert service.inspect_run("run_missing").disposition is RecoveryDisposition.RUN_NOT_FOUND

    sqlite_store.start_run("inspect repo", "trace.jsonl", run_id="run_empty")
    empty = service.inspect_run("run_empty")
    assert empty.disposition is RecoveryDisposition.NOT_RESUMABLE_NO_CHECKPOINT


def test_v1_checkpoint_is_inspectable_without_fabricated_recovery_metadata(tmp_path):
    persisted = _persist_run(tmp_path)
    current = persisted["checkpoint"]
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
    legacy = CheckpointCodec().seal(
        CheckpointSnapshotV1(
            schema_version=1,
            payload_hash="",
            **legacy_payload,
        )
    )
    with sqlite3.connect(persisted["store"].db_path) as conn:
        conn.execute(
            "UPDATE run_checkpoints SET schema_version = 1, payload_json = ?, "
            "payload_hash = ? WHERE checkpoint_id = ?",
            (
                CheckpointCodec().encode(legacy),
                legacy.payload_hash,
                legacy.checkpoint_id,
            ),
        )

    assessment = RunRecoveryService(tmp_path).inspect_run(
        "run_recovery", _task()
    )

    assert assessment.checkpoint_schema_version == 1
    assert assessment.disposition is RecoveryDisposition.BLOCKED_UNSUPPORTED_SCHEMA
    assert assessment.activity_lease_status is RunLeaseStatus.UNKNOWN
    assert assessment.can_prepare_continuation_plan is False


def test_artifact_record_missing_and_type_mismatch_are_blocked(tmp_path):
    missing_root = tmp_path / "missing-record"
    missing_root.mkdir()
    missing = _persist_run(missing_root, artifact=True)
    with sqlite3.connect(missing["store"].db_path) as conn:
        conn.execute(
            "DELETE FROM artifacts WHERE id = ?",
            (missing["artifact"].id,),
        )
    missing_assessment = RunRecoveryService(missing_root).inspect_run(
        "run_recovery", _task()
    )
    assert missing_assessment.artifact_verifications[0].status is ArtifactVerificationStatus.MISSING_RECORD
    assert missing_assessment.disposition is RecoveryDisposition.BLOCKED_ARTIFACT_MISSING

    mismatch_root = tmp_path / "type-mismatch"
    mismatch_root.mkdir()
    mismatch = _persist_run(mismatch_root, artifact=True)
    with sqlite3.connect(mismatch["store"].db_path) as conn:
        conn.execute(
            "UPDATE artifacts SET type = 'different' WHERE id = ?",
            (mismatch["artifact"].id,),
        )
    mismatch_assessment = RunRecoveryService(mismatch_root).inspect_run(
        "run_recovery", _task()
    )
    assert mismatch_assessment.artifact_verifications[0].status is ArtifactVerificationStatus.TYPE_MISMATCH
    assert mismatch_assessment.disposition is RecoveryDisposition.BLOCKED_ARTIFACT_DRIFT
