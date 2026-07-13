from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

from minicode.context.models import ResolvedContext
from minicode.agent.models import LLMResponse
from minicode.context.models import ModelRole, estimate_tokens
from minicode.runtime.run_context import RunContext
from minicode.runtime.tool_ledger import ToolCallRecord, ToolCallStatus
from minicode.skills.models import SkillRouteResult
from minicode.trace.schema import (
    CheckpointCreatedPayload,
    ContextBuiltPayload,
    ContextCompactedPayload,
    ContextSectionCount,
    ContinuationPlanCreatedPayload,
    ModelCompletedPayload,
    ModelStartedPayload,
    RecoveryAssessedPayload,
    RunCancelledPayload,
    RunCompletedPayload,
    RunFailedPayload,
    SkillCandidatePayload,
    SkillDiscoveredPayload,
    SkillLoadedPayload,
    SkillReroutedPayload,
    SkillSelectedPayload,
    ToolCancelledPayload,
    ToolCompletedPayload,
    ToolFailedPayload,
    ToolProposedPayload,
    ToolRejectedPayload,
    ToolStartedPayload,
    TraceEventType,
    TracePayload,
)

if TYPE_CHECKING:
    from minicode.runtime.checkpoints import CheckpointSnapshot
    from minicode.runtime.continuation import ContinuationPlan
    from minicode.runtime.recovery_models import RecoveryAssessment


@dataclass(frozen=True)
class TraceProjection:
    event_type: TraceEventType
    payload: TracePayload
    step_id: str | None = None
    model_call_id: str | None = None
    tool_call_id: str | None = None
    duration_ms: int | None = None


def project_model_started(
    context: RunContext,
    resolved: ResolvedContext,
    *,
    provider: str,
    model: str | None,
    role: ModelRole,
) -> TraceProjection:
    current_step = context.current_step
    return TraceProjection(
        event_type=TraceEventType.MODEL_STARTED,
        step_id=current_step.step_id if current_step else None,
        model_call_id=current_step.model_call_id if current_step else None,
        payload=ModelStartedPayload(
            provider=provider,
            model=model,
            role=role.value,
            context_revision=context.revision,
            input_tokens_estimated=resolved.usage.total_tokens,
        ),
    )


def project_model_completed(
    context: RunContext,
    resolved: ResolvedContext,
    response: LLMResponse,
    *,
    role: ModelRole,
    duration_ms: int,
) -> TraceProjection:
    if response.tool_call is not None:
        response_kind = "TOOL_CALL"
        output_text = response.tool_call.name
    elif response.final_answer is not None:
        response_kind = "FINAL_ANSWER"
        output_text = response.final_answer
    else:
        response_kind = "NO_OUTPUT"
        output_text = ""
    current_step = context.current_step
    return TraceProjection(
        event_type=TraceEventType.MODEL_COMPLETED,
        step_id=current_step.step_id if current_step else None,
        model_call_id=current_step.model_call_id if current_step else None,
        duration_ms=duration_ms,
        payload=ModelCompletedPayload(
            provider=response.provider or "unknown",
            model=response.model,
            role=role.value,
            response_kind=response_kind,
            usage_source="ESTIMATED",
            input_tokens_estimated=resolved.usage.total_tokens,
            output_tokens_estimated=estimate_tokens(output_text),
            ignored_tool_call_count=response.ignored_tool_call_count,
        ),
    )


def project_skill_discovery(route: SkillRouteResult) -> TraceProjection:
    return TraceProjection(
        event_type=TraceEventType.SKILL_DISCOVERED,
        model_call_id=route.router_model_call_id,
        payload=SkillDiscoveredPayload(
            route_source=route.route_source,
            candidates=tuple(
                SkillCandidatePayload(
                    name=item.name,
                    score=item.score,
                    recall_score=item.recall_score,
                    reason_codes=tuple(item.reasons),
                )
                for item in route.candidate_skills
            ),
            fallback_reason=route.fallback_reason,
            router_model_call_id=route.router_model_call_id,
        ),
    )


def project_skill_selected(
    context: RunContext,
    route: SkillRouteResult,
) -> TraceProjection:
    active = context.active_skill
    return TraceProjection(
        event_type=TraceEventType.SKILL_SELECTED,
        payload=SkillSelectedPayload(
            name=active.name if active is not None else None,
            score=route.skill_score,
            selection_source=(
                active.selection_source if active is not None else route.route_source
            ),
            activation_revision=(
                active.activation_revision if active is not None else None
            ),
            selected_at_step=active.selected_at_step if active is not None else None,
        ),
    )


def project_skill_loaded(
    context: RunContext,
    *,
    authorized_tool_names: Sequence[str] | None = None,
) -> TraceProjection:
    active = context.active_skill
    if active is None:
        raise ValueError("RunContext has no active Skill to project.")
    return TraceProjection(
        event_type=TraceEventType.SKILL_LOADED,
        payload=SkillLoadedPayload(
            name=active.name,
            stable_source=active.stable_source,
            definition_hash=active.definition_hash,
            activation_revision=active.activation_revision,
            resource_count=len(active.resource_inventory),
            authorized_tool_names=tuple(
                active.allowed_tools
                if authorized_tool_names is None
                else authorized_tool_names
            ),
        ),
    )


def project_skill_rerouted(
    context: RunContext,
    *,
    trigger_code: str,
    reroute_attempt: int,
) -> TraceProjection:
    if not context.skill_transitions:
        raise ValueError("RunContext has no Skill transition to project.")
    transition = context.skill_transitions[-1]
    return TraceProjection(
        event_type=TraceEventType.SKILL_REROUTED,
        payload=SkillReroutedPayload(
            previous_skill=transition.previous_skill,
            active_skill=transition.active_skill,
            trigger_code=trigger_code,
            reroute_attempt=reroute_attempt,
            activation_revision=transition.activation_revision,
        ),
    )


def project_tool_call(record: ToolCallRecord) -> TraceProjection:
    common = {
        "step_id": record.step_id,
        "model_call_id": record.parent_model_call_id,
        "tool_call_id": record.tool_call_id,
    }
    if record.status is ToolCallStatus.PROPOSED:
        return TraceProjection(
            event_type=TraceEventType.TOOL_PROPOSED,
            payload=ToolProposedPayload(
                tool_name=record.tool_name,
                ledger_status=record.status.value,
                normalized_arguments_hash=record.normalized_arguments_hash,
                sanitized_arguments_summary=record.sanitized_arguments_summary,
                permission_classification=record.permission_classification,
                risk_classification=record.risk_classification,
                side_effect_class=record.side_effect_class.value,
            ),
            **common,
        )
    if record.status is ToolCallStatus.STARTED:
        return TraceProjection(
            event_type=TraceEventType.TOOL_STARTED,
            payload=ToolStartedPayload(
                tool_name=record.tool_name,
                ledger_status=record.status.value,
                side_effect_class=record.side_effect_class.value,
            ),
            **common,
        )
    if record.status is ToolCallStatus.SUCCEEDED:
        return TraceProjection(
            event_type=TraceEventType.TOOL_COMPLETED,
            payload=ToolCompletedPayload(
                tool_name=record.tool_name,
                ledger_status=record.status.value,
                result_ok=True,
                artifact_ids=record.artifact_ids,
            ),
            **common,
        )
    if record.status is ToolCallStatus.FAILED:
        return TraceProjection(
            event_type=TraceEventType.TOOL_FAILED,
            payload=ToolFailedPayload(
                tool_name=record.tool_name,
                ledger_status=record.status.value,
                result_ok=False,
                error_code=record.error_code or "tool_execution_failed",
                sanitized_error_summary=record.sanitized_error_summary or "",
                artifact_ids=record.artifact_ids,
            ),
            **common,
        )
    if record.status is ToolCallStatus.REJECTED:
        return TraceProjection(
            event_type=TraceEventType.TOOL_REJECTED,
            payload=ToolRejectedPayload(
                tool_name=record.tool_name,
                ledger_status=record.status.value,
                result_ok=False,
                error_code=record.error_code or "tool_rejected",
                sanitized_error_summary=record.sanitized_error_summary or "",
            ),
            **common,
        )
    if record.status is ToolCallStatus.CANCELLED:
        return TraceProjection(
            event_type=TraceEventType.TOOL_CANCELLED,
            payload=ToolCancelledPayload(
                tool_name=record.tool_name,
                ledger_status=record.status.value,
                result_ok=False,
                error_code=record.error_code or "cancelled",
                sanitized_error_summary=record.sanitized_error_summary or "",
            ),
            **common,
        )
    raise ValueError(f"ToolCall status has no direct Trace projection: {record.status}.")


def project_context_built(
    context: RunContext,
    resolved: ResolvedContext,
) -> TraceProjection:
    counts: dict[str, int] = {}
    for section in resolved.sections:
        counts[section.type.value] = counts.get(section.type.value, 0) + 1
    return TraceProjection(
        event_type=TraceEventType.CONTEXT_BUILT,
        step_id=context.current_step.step_id if context.current_step else None,
        model_call_id=(
            context.current_step.model_call_id if context.current_step else None
        ),
        payload=ContextBuiltPayload(
            revision=context.revision,
            estimated_tokens=resolved.usage.total_tokens,
            section_count=len(resolved.sections),
            sections_by_type=tuple(
                ContextSectionCount(section_type=name, count=count)
                for name, count in sorted(counts.items())
            ),
            dropped_sections=len(resolved.dropped_content_hashes),
            truncated=bool(context.context_state_summary.get("truncated", False)),
        ),
    )


def project_context_compacted(
    context: RunContext,
    *,
    tool_call_id: str,
    tool_name: str,
    artifact_id: str,
    original_chars: int,
    stored_size_bytes: int,
    observation_chars: int,
) -> TraceProjection:
    current_step = context.current_step
    return TraceProjection(
        event_type=TraceEventType.CONTEXT_COMPACTED,
        step_id=current_step.step_id if current_step else None,
        model_call_id=current_step.model_call_id if current_step else None,
        tool_call_id=tool_call_id,
        payload=ContextCompactedPayload(
            revision=context.revision,
            tool_name=tool_name,
            artifact_id=artifact_id,
            original_chars=original_chars,
            stored_size_bytes=stored_size_bytes,
            observation_chars=observation_chars,
        ),
    )


def project_checkpoint(snapshot: CheckpointSnapshot) -> TraceProjection:
    return TraceProjection(
        event_type=TraceEventType.CHECKPOINT_CREATED,
        tool_call_id=(
            snapshot.tool_calls[-1].tool_call_id if snapshot.tool_calls else None
        ),
        payload=CheckpointCreatedPayload(
            checkpoint_id=snapshot.checkpoint_id,
            schema_version=snapshot.schema_version,
            sequence=snapshot.sequence,
            boundary=snapshot.boundary.value,
            snapshot_hash=snapshot.payload_hash,
            run_status=snapshot.run_status.value,
        ),
    )


def project_recovery_assessment(
    assessment: RecoveryAssessment,
) -> TraceProjection:
    return TraceProjection(
        event_type=TraceEventType.RECOVERY_ASSESSED,
        payload=RecoveryAssessedPayload(
            assessment_id=assessment.assessment_id,
            source_run_id=assessment.source_run_id,
            disposition=assessment.disposition.value,
            activity=assessment.activity_lease_status.value,
            blockers=assessment.blockers,
            warnings=assessment.warnings,
            evidence_sources=assessment.evidence_sources,
            can_prepare_plan=assessment.can_prepare_continuation_plan,
        ),
    )


def project_continuation_plan(plan: ContinuationPlan) -> TraceProjection:
    return TraceProjection(
        event_type=TraceEventType.CONTINUATION_PLAN_CREATED,
        payload=ContinuationPlanCreatedPayload(
            plan_id=plan.plan_id,
            source_run_id=plan.source_run_id,
            source_checkpoint_id=plan.source_checkpoint_id,
            semantic_payload_hash=plan.semantic_payload_hash,
            executable=plan.executable,
        ),
    )


def project_run_terminal(context: RunContext) -> TraceProjection:
    termination = context.termination
    if termination is None:
        raise ValueError("RunContext must be terminal before terminal projection.")
    common = {
        "termination_code": termination.reason_code,
        "step_count": len(context.steps),
        "tool_call_count": len(context.tool_calls.records),
        "checkpoint_count": context.checkpoint_sequence,
    }
    if termination.status.value == "succeeded":
        return TraceProjection(
            event_type=TraceEventType.RUN_COMPLETED,
            payload=RunCompletedPayload(
                status="SUCCEEDED",
                artifact_count=len(context.artifact_refs),
                final_answer_present=termination.final_answer_present,
                **common,
            ),
        )
    if termination.status.value == "cancelled":
        return TraceProjection(
            event_type=TraceEventType.RUN_CANCELLED,
            payload=RunCancelledPayload(status="CANCELLED", **common),
        )
    return TraceProjection(
        event_type=TraceEventType.RUN_FAILED,
        payload=RunFailedPayload(
            status="FAILED",
            stable_error_code=termination.reason_code,
            sanitized_error_summary=termination.sanitized_reason,
            **common,
        ),
    )
