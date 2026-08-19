from __future__ import annotations

import json
import sqlite3

import pytest

from minicode.agent.state import RunState
from minicode.memory.store import SQLiteStore
from minicode.runtime.checkpoints import (
    CheckpointBoundary,
    CheckpointCodec,
    SQLiteCheckpointStore,
)
from minicode.runtime.continuation import (
    ContinuationPlanCodec,
    ContinuationPlanError,
)
from minicode.runtime.recovery import RunRecoveryService
from minicode.runtime.recovery_inputs import TaskVerificationInput
from minicode.runtime.run_context import RunContext
from minicode.runtime.run_lease import RunLeaseManager
from minicode.security.redaction import Redactor


def _safe_run(tmp_path):
    store = SQLiteStore(tmp_path)
    store.initialize()
    store.start_run("inspect repo", "trace.jsonl", run_id="run_plan")
    state = RunState.create(session_id="sess_plan", run_id="run_plan")
    state.start()
    context = RunContext.create(
        state=state,
        task="inspect repo",
        workspace=tmp_path,
        max_steps=5,
    )
    lease = RunLeaseManager(tmp_path).acquire("run_plan")
    context.set_activity_lease_evidence(lease.evidence)
    checkpoint = CheckpointCodec().snapshot_from_context(
        context,
        boundary=CheckpointBoundary.RUN_STARTED,
        sequence=context.increment_checkpoint_sequence(),
        previous_checkpoint_id=None,
        redactor=Redactor(),
    )
    SQLiteCheckpointStore(store.db_path).save(checkpoint)
    lease.release()
    return store, checkpoint


def _task():
    return TaskVerificationInput.from_bytes(b"inspect repo")


def test_only_safe_assessment_builds_non_executable_plan_without_source_mutation(tmp_path):
    store, source_checkpoint = _safe_run(tmp_path)
    before_db = store.db_path.read_bytes()
    service = RunRecoveryService(tmp_path)

    plan = service.prepare_plan("run_plan", _task())

    assert plan.executable is False
    assert plan.source_run_id == "run_plan"
    assert plan.source_checkpoint_id == source_checkpoint.checkpoint_id
    assert "fresh permission review" in " ".join(plan.required_new_permissions).lower()
    assert store.db_path.read_bytes() == before_db
    with sqlite3.connect(store.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM trace_runs").fetchone()[0] == 1
        assert conn.execute("SELECT status FROM trace_runs").fetchone()[0] == "running"


def test_same_assessment_has_random_plan_ids_and_stable_semantic_hash(tmp_path):
    _safe_run(tmp_path)
    service = RunRecoveryService(tmp_path)
    assessment = service.inspect_run("run_plan", _task())

    first = service.build_continuation_plan(assessment)
    second = service.build_continuation_plan(assessment)

    assert first.plan_id != second.plan_id
    assert first.semantic_payload_hash == second.semantic_payload_hash


def test_plan_codec_round_trip_and_semantic_mutation_detection(tmp_path):
    _safe_run(tmp_path)
    plan = RunRecoveryService(tmp_path).prepare_plan("run_plan", _task())
    codec = ContinuationPlanCodec()

    encoded = codec.encode(plan)
    loaded = codec.decode(encoded)

    assert loaded == plan
    mutated = plan.model_copy(
        update={"required_user_actions": ("ignore the recovery gate",)}
    )
    with pytest.raises(ContinuationPlanError) as invalid:
        codec.encode(mutated)
    assert invalid.value.code == "continuation_plan_hash_mismatch"
    resealed = codec.seal(mutated)
    assert resealed.semantic_payload_hash != plan.semantic_payload_hash


def test_unsafe_assessment_cannot_build_plan(tmp_path):
    _safe_run(tmp_path)
    service = RunRecoveryService(tmp_path)
    unsafe = service.inspect_run("run_plan")

    with pytest.raises(ContinuationPlanError) as blocked:
        service.build_continuation_plan(unsafe)

    assert blocked.value.code == "continuation_plan_blocked"


def test_plan_json_contains_no_authorization_or_sensitive_runtime_payload(tmp_path):
    _safe_run(tmp_path)
    plan = RunRecoveryService(tmp_path).prepare_plan("run_plan", _task())
    payload = ContinuationPlanCodec().encode(plan)
    parsed = json.loads(payload)

    forbidden = (
        "ApprovalGrant",
        '"permit_id"',
        '"grant_id"',
        "inspect repo",
        "raw_arguments",
        "tool_output",
        "instructions",
    )
    assert all(item not in payload for item in forbidden)
    assert parsed["executable"] is False
