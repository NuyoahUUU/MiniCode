from __future__ import annotations

from datetime import datetime, timezone

from minicode.agent.models import AgentStep
from minicode.agent.state import RunState, RunStatus
from minicode.context.models import (
    ContextAuthority,
    ContextSection,
    ContextSectionType,
    ContextUsage,
    ResolvedContext,
)
from minicode.runtime.checkpoints import CheckpointBoundary, CheckpointCodec
from minicode.runtime.continuation import ContinuationPlan
from minicode.runtime.recovery_models import (
    ActiveSkillVerification,
    CheckpointChainVerification,
    RecoveryAssessment,
    RecoveryDisposition,
    SkillVerificationStatus,
    TaskVerification,
    TaskVerificationStatus,
)
from minicode.runtime.run_context import RunContext
from minicode.runtime.run_lease import RunLeaseCheckpointEvidence, RunLeaseStatus
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallStatus
from minicode.security.redaction import Redactor
from minicode.skills.models import SkillDefinition, SkillRouteCandidate, SkillRouteResult
from minicode.trace.projection import (
    project_checkpoint,
    project_context_built,
    project_context_compacted,
    project_continuation_plan,
    project_recovery_assessment,
    project_run_terminal,
    project_skill_discovery,
    project_skill_loaded,
    project_skill_selected,
    project_tool_call,
)
from minicode.trace.schema import TraceEventType


NOW = datetime(2026, 7, 14, 8, 0, tzinfo=timezone.utc)


def _skill(name: str = "fix_pytest") -> SkillDefinition:
    return SkillDefinition(
        name=name,
        description="Fix a deterministic pytest failure",
        intent="repair pytest failures",
        tags=["pytest"],
        tools=["read_file", "run_tests"],
        permission="workspace_write",
        boundary="workspace",
        instructions="Inspect, patch, and verify.",
    )


def _context(tmp_path) -> RunContext:
    state = RunState.create(session_id="sess_projection", run_id="run_projection")
    state.start()
    context = RunContext.create(
        state=state,
        task="secret task must not enter Trace",
        workspace=tmp_path,
        max_steps=4,
    )
    context.set_activity_lease_evidence(RunLeaseCheckpointEvidence.unavailable())
    return context


def test_skill_projection_uses_run_context_as_selected_skill_authority(tmp_path):
    context = _context(tmp_path)
    context.activate_skill(
        _skill("fix_pytest"),
        selection_source="lexical",
        selected_at_step=0,
    )
    route = SkillRouteResult(
        selected_skill=_skill("different_skill"),
        skill_score=12.5,
        route_source="lexical",
        candidate_skills=[
            SkillRouteCandidate(
                name="fix_pytest",
                score=12.5,
                recall_score=3.0,
                reasons=["name"],
            )
        ],
    )

    discovery = project_skill_discovery(route)
    selected = project_skill_selected(context, route)

    assert discovery.event_type is TraceEventType.SKILL_DISCOVERED
    assert discovery.payload.candidates[0].name == "fix_pytest"
    assert selected.event_type is TraceEventType.SKILL_SELECTED
    assert selected.payload.name == "fix_pytest"
    assert selected.payload.activation_revision == 1
    assert "task" not in type(selected.payload).model_fields


def test_skill_loaded_projection_uses_effective_authorized_tools(tmp_path):
    context = _context(tmp_path)
    context.activate_skill(
        _skill("fix_pytest"),
        selection_source="lexical",
        selected_at_step=0,
    )

    loaded = project_skill_loaded(
        context,
        authorized_tool_names=("run_tests",),
    )

    assert loaded.payload.authorized_tool_names == ("run_tests",)


def test_context_compaction_projection_contains_sizes_without_content(tmp_path):
    context = _context(tmp_path)
    context.begin_step(1)

    compacted = project_context_compacted(
        context,
        tool_call_id="tool_compacted",
        tool_name="run_tests",
        artifact_id="art_compacted",
        original_chars=8000,
        stored_size_bytes=7900,
        observation_chars=1200,
    )

    assert compacted.event_type is TraceEventType.CONTEXT_COMPACTED
    assert compacted.payload.artifact_id == "art_compacted"
    assert compacted.payload.original_chars == 8000
    assert "content" not in type(compacted.payload).model_fields


def test_tool_projection_uses_ledger_record_and_never_exposes_authorization_objects(tmp_path):
    context = _context(tmp_path)
    context.begin_step(1)
    context.tool_calls.propose(
        tool_call_id="tool_projection",
        step_id=context.current_step.step_id,
        parent_model_call_id=context.current_step.model_call_id,
        tool_name="run_tests",
        normalized_arguments_hash="a" * 64,
        sanitized_arguments_summary="path='.'",
        permission_classification="CODE_EXECUTION",
        side_effect_class=SideEffectClass.CODE_EXECUTION,
        proposed_at=NOW,
    )
    context.tool_calls.mark_ready(
        "tool_projection",
        approval_had_grant=True,
        execution_had_permit=True,
        approval_source="explicit_user",
    )
    context.tool_calls.mark_started("tool_projection")
    context.tool_calls.mark_failed(
        "tool_projection",
        error_code="tests_failed",
        sanitized_error_summary="2 failed",
    )

    projection = project_tool_call(context.tool_calls.get("tool_projection"))

    assert projection.event_type is TraceEventType.TOOL_FAILED
    assert projection.tool_call_id == "tool_projection"
    assert projection.payload.ledger_status is ToolCallStatus.FAILED
    assert projection.payload.error_code == "tests_failed"
    serialized = projection.payload.model_dump(mode="json")
    assert "approval_had_grant" not in serialized
    assert "execution_had_permit" not in serialized
    assert "permit_id" not in serialized


def test_context_and_checkpoint_projections_use_authoritative_snapshots(tmp_path):
    context = _context(tmp_path)
    section = ContextSection.create(
        type=ContextSectionType.BASE_SYSTEM,
        source="base",
        content="system",
        priority=100,
        pinned=True,
        authority=ContextAuthority.BASE_SYSTEM,
    )
    resolved = ResolvedContext(
        sections=[section],
        usage=ContextUsage(system_tokens=2, total_tokens=2),
        dropped_content_hashes=["b" * 64],
    )
    context.set_context_state_summary(
        {"context_tokens": 2, "truncated": True, "dropped_step_indexes": [1]}
    )
    snapshot = CheckpointCodec().snapshot_from_context(
        context,
        boundary=CheckpointBoundary.RUN_STARTED,
        sequence=1,
        previous_checkpoint_id=None,
        redactor=Redactor(),
    )

    context_projection = project_context_built(context, resolved)
    checkpoint_projection = project_checkpoint(snapshot)

    assert context_projection.event_type is TraceEventType.CONTEXT_BUILT
    assert context_projection.payload.revision == context.revision
    assert context_projection.payload.estimated_tokens == 2
    assert context_projection.payload.section_count == 1
    assert context_projection.payload.dropped_sections == 1
    assert checkpoint_projection.event_type is TraceEventType.CHECKPOINT_CREATED
    assert checkpoint_projection.payload.checkpoint_id == snapshot.checkpoint_id
    assert checkpoint_projection.payload.sequence == 1
    assert checkpoint_projection.payload.snapshot_hash == snapshot.payload_hash


def test_recovery_and_plan_projections_are_non_executable_observations():
    assessment = RecoveryAssessment(
        assessment_id="assessment_projection",
        created_at=NOW,
        source_session_id="sess_projection",
        source_run_id="run_projection",
        latest_checkpoint_id="checkpoint_projection",
        latest_sequence=3,
        latest_boundary="TOOL_STARTED",
        run_status="running",
        activity_lease_status=RunLeaseStatus.INACTIVE,
        chain_verification=CheckpointChainVerification(
            run_id="run_projection",
            session_id="sess_projection",
            checkpoint_count=3,
            valid=True,
        ),
        checkpoint_schema_version=2,
        safe_boundary=False,
        active_skill_verification=ActiveSkillVerification(
            status=SkillVerificationStatus.MATCH,
            name="fix_pytest",
        ),
        task_verification=TaskVerification(
            status=TaskVerificationStatus.VERIFIED,
            verifier_kind="sha256_utf8_domain_separated_v1",
        ),
        evidence_sources=("checkpoint_chain", "activity_lease"),
        blockers=("UNKNOWN_EFFECT_TOOL_CALL",),
        disposition=RecoveryDisposition.BLOCKED_UNKNOWN_EFFECT,
    )
    plan = ContinuationPlan(
        plan_id="plan_projection",
        assessment_id=assessment.assessment_id,
        created_at=NOW,
        source_session_id="sess_projection",
        source_run_id="run_projection",
        source_checkpoint_id="checkpoint_projection",
        source_checkpoint_sequence=3,
        source_boundary="TOOL_STARTED",
        source_run_status="running",
        task_hash="c" * 64,
        task_verified=True,
        required_new_permissions=("fresh review",),
        required_user_actions=("rerun gate",),
        recovery_context_preview={},
        semantic_payload_hash="d" * 64,
        executable=False,
    )

    recovery = project_recovery_assessment(assessment)
    plan_projection = project_continuation_plan(plan)

    assert recovery.event_type is TraceEventType.RECOVERY_ASSESSED
    assert recovery.payload.disposition == "BLOCKED_UNKNOWN_EFFECT"
    assert recovery.payload.can_prepare_plan is False
    assert plan_projection.event_type is TraceEventType.CONTINUATION_PLAN_CREATED
    assert plan_projection.payload.executable is False


def test_terminal_run_projection_uses_run_context_termination(tmp_path):
    context = _context(tmp_path)
    step_identity = context.begin_step(1)
    context.append_step(
        AgentStep(
            index=1,
            step_id=step_identity.step_id,
            model_call_id=step_identity.model_call_id,
            thought="not persisted by projection",
        )
    )
    context.terminate(
        success=True,
        status=RunStatus.SUCCEEDED,
        reason_code="completed",
        sanitized_reason="Run completed.",
        final_answer_present=True,
    )

    projection = project_run_terminal(context)

    assert projection.event_type is TraceEventType.RUN_COMPLETED
    assert projection.payload.status == "SUCCEEDED"
    assert projection.payload.termination_code == "completed"
    assert projection.payload.step_count == 1
    assert "final_answer" not in type(projection.payload).model_fields
