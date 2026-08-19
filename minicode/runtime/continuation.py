from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from minicode.runtime.recovery_models import (
    ArtifactVerification,
    RecoveryAssessment,
    ToolCallAssessmentSummary,
)


class ContinuationPlanError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class ContinuationPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_id: str
    assessment_id: str
    created_at: datetime
    source_session_id: str
    source_run_id: str
    source_checkpoint_id: str
    source_checkpoint_sequence: int
    source_boundary: str
    source_run_status: str
    task_hash: str
    task_verified: bool
    active_skill: dict[str, Any] | None = None
    attempted_skills: tuple[str, ...] = ()
    completed_tool_calls: tuple[ToolCallAssessmentSummary, ...] = ()
    failed_tool_calls: tuple[ToolCallAssessmentSummary, ...] = ()
    rejected_tool_calls: tuple[ToolCallAssessmentSummary, ...] = ()
    artifact_refs: tuple[ArtifactVerification, ...] = ()
    permission_history_summary: dict[str, Any] = Field(default_factory=dict)
    termination_summary: dict[str, Any] | None = None
    required_new_permissions: tuple[str, ...]
    required_user_actions: tuple[str, ...]
    recovery_context_preview: dict[str, Any]
    semantic_payload_hash: str
    executable: Literal[False] = False


class ContinuationPlanCodec:
    _NON_SEMANTIC_FIELDS = {
        "plan_id",
        "created_at",
        "assessment_id",
        "semantic_payload_hash",
    }

    def build(self, assessment: RecoveryAssessment) -> ContinuationPlan:
        if not assessment.can_prepare_continuation_plan:
            raise ContinuationPlanError(
                "continuation_plan_blocked",
                "Recovery assessment does not satisfy the safe continuation gate.",
            )
        required = (
            assessment.source_session_id,
            assessment.latest_checkpoint_id,
            assessment.latest_sequence,
            assessment.latest_boundary,
            assessment.run_status,
            assessment.task_verification.expected_digest,
        )
        if any(value is None for value in required):
            raise ContinuationPlanError(
                "continuation_plan_evidence_incomplete",
                "Recovery assessment is missing required persisted evidence.",
            )
        active = assessment.active_skill_verification
        active_skill = (
            {
                "name": active.name,
                "stable_source": active.stable_source,
                "definition_hash": active.expected_hash,
                "activation_revision": active.activation_revision,
            }
            if active.name is not None
            else None
        )
        tools = assessment.tool_call_summaries
        completed = tuple(item for item in tools if item.status == "SUCCEEDED")
        failed = tuple(
            item for item in tools if item.status in {"FAILED", "CANCELLED"}
        )
        rejected = tuple(item for item in tools if item.status == "REJECTED")
        preview = {
            "source_run_id": assessment.source_run_id,
            "last_safe_boundary": assessment.latest_boundary,
            "active_skill_name": active.name,
            "active_skill_hash": active.expected_hash,
            "tool_terminal_states": [
                {"tool_name": item.tool_name, "status": item.status}
                for item in tools
                if item.status in {"SUCCEEDED", "FAILED", "CANCELLED", "REJECTED"}
            ],
            "artifact_ids": [
                item.artifact_id for item in assessment.artifact_verifications
            ],
            "termination_code": assessment.termination_reason_code,
            "continuation_executed": False,
        }
        plan = ContinuationPlan(
            plan_id=f"plan_{uuid.uuid4().hex}",
            assessment_id=assessment.assessment_id,
            created_at=datetime.now(timezone.utc),
            source_session_id=str(assessment.source_session_id),
            source_run_id=assessment.source_run_id,
            source_checkpoint_id=str(assessment.latest_checkpoint_id),
            source_checkpoint_sequence=int(assessment.latest_sequence),
            source_boundary=str(assessment.latest_boundary),
            source_run_status=str(assessment.run_status),
            task_hash=str(assessment.task_verification.expected_digest),
            task_verified=True,
            active_skill=active_skill,
            attempted_skills=assessment.attempted_skills,
            completed_tool_calls=completed,
            failed_tool_calls=failed,
            rejected_tool_calls=rejected,
            artifact_refs=assessment.artifact_verifications,
            permission_history_summary=dict(
                assessment.permission_history_summary
            ),
            termination_summary=(
                dict(assessment.termination_summary)
                if assessment.termination_summary is not None
                else None
            ),
            required_new_permissions=(
                "Every future executable ToolCall requires fresh permission review, explicit approval when required, and a newly issued single-use ExecutionPermit.",
            ),
            required_user_actions=(
                "Re-run the complete Recovery Gate immediately before any future continuation.",
                "Review UNKNOWN_EFFECT and dependency evidence if the gate later changes.",
            ),
            recovery_context_preview=preview,
            semantic_payload_hash="",
            executable=False,
        )
        return self.seal(plan)

    def seal(self, plan: ContinuationPlan) -> ContinuationPlan:
        payload = plan.model_dump(
            mode="json",
            exclude=self._NON_SEMANTIC_FIELDS,
        )
        return plan.model_copy(
            update={"semantic_payload_hash": _payload_hash(payload)}
        )

    def encode(self, plan: ContinuationPlan) -> str:
        expected = self.seal(plan).semantic_payload_hash
        if plan.semantic_payload_hash != expected:
            raise ContinuationPlanError(
                "continuation_plan_hash_mismatch",
                "Continuation plan semantic payload hash is invalid.",
            )
        return _canonical_json(plan.model_dump(mode="json"))

    def decode(self, payload_json: str) -> ContinuationPlan:
        try:
            payload = json.loads(payload_json)
            plan = ContinuationPlan.model_validate(payload)
        except (json.JSONDecodeError, TypeError, ValidationError) as exc:
            raise ContinuationPlanError(
                "continuation_plan_invalid",
                "Continuation plan JSON is invalid.",
            ) from exc
        if plan.semantic_payload_hash != self.seal(plan).semantic_payload_hash:
            raise ContinuationPlanError(
                "continuation_plan_hash_mismatch",
                "Continuation plan semantic payload hash is invalid.",
            )
        return plan


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
