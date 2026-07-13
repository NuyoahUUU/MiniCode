from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator

from minicode.agent.state import RunStatus
from minicode.eval.contracts import RUNTIME_CONTRACT_VERSION, EvalResultStatus
from minicode.runtime.recovery_models import RecoveryAssessment, RecoveryDisposition
from minicode.runtime.run_context import RunContext
from minicode.runtime.tool_ledger import ToolCallLedger, ToolCallStatus


class EvalEvidenceStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    SKIPPED = "SKIPPED"


class _EvidenceModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SkillTransitionEvidence(_EvidenceModel):
    previous_skill: str | None
    active_skill: str
    activation_revision: int = Field(ge=1)
    selection_source: str
    selected_at_step: int = Field(ge=0)


class SkillEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["SKILL"] = "SKILL"
    active_skill: str | None = None
    active_skill_definition_hash: str | None = None
    selection_source: str | None = None
    activation_revision: int | None = Field(default=None, ge=1)
    attempted_skills: tuple[str, ...] = ()
    transitions: tuple[SkillTransitionEvidence, ...] = ()


class ToolCallEvalEvidence(_EvidenceModel):
    tool_call_id: str
    step_id: str
    parent_model_call_id: str
    tool_name: str
    normalized_arguments_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    permission_classification: str
    risk_classification: str | None = None
    side_effect_class: str
    status: ToolCallStatus
    result_ok: bool | None = None
    error_code: str | None = None
    artifact_ids: tuple[str, ...] = ()
    approval_had_grant: bool
    execution_had_permit: bool


class ToolEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["TOOL"] = "TOOL"
    session_id: str
    run_id: str
    tool_calls: tuple[ToolCallEvalEvidence, ...] = ()


class RecoveryEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["RECOVERY"] = "RECOVERY"
    assessment_id: str
    source_run_id: str
    disposition: RecoveryDisposition
    activity_lease_status: str
    blockers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    evidence_sources: tuple[str, ...] = ()
    unknown_effect_tool_call_ids: tuple[str, ...] = ()
    can_prepare_continuation_plan: bool


class RuntimeEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["RUNTIME"] = "RUNTIME"
    session_id: str
    run_id: str
    status: RunStatus
    termination_reason_code: str | None = None
    success: bool | None = None
    final_answer_present: bool = False
    step_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    checkpoint_count: int = Field(ge=0)
    artifact_count: int = Field(ge=0)


EvalEvidence: TypeAlias = Annotated[
    SkillEvalEvidence | ToolEvalEvidence | RecoveryEvalEvidence | RuntimeEvalEvidence,
    Field(discriminator="evidence_kind"),
]


class EvalEvidenceSkipReason(_EvidenceModel):
    evidence_kind: Literal["SKILL", "TOOL", "RECOVERY", "RUNTIME"]
    reason_code: str
    summary: str


class EvalEvidenceResult(_EvidenceModel):
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    status: EvalEvidenceStatus
    evidence: EvalEvidence | None = None
    skip_reason: EvalEvidenceSkipReason | None = None

    @model_validator(mode="after")
    def _validate_status_contract(self) -> "EvalEvidenceResult":
        if self.status is EvalEvidenceStatus.AVAILABLE:
            if self.evidence is None or self.skip_reason is not None:
                raise ValueError("AVAILABLE evidence requires evidence and no skip reason.")
        elif self.evidence is not None or self.skip_reason is None:
            raise ValueError("SKIPPED evidence requires a reason and no evidence.")
        return self


class EvalEvidenceCollector:
    """Build Eval inputs from runtime authorities, never from Trace telemetry."""

    def skill(self, context: RunContext) -> EvalEvidenceResult:
        active = context.active_skill
        return self._available(
            SkillEvalEvidence(
                active_skill=active.name if active else None,
                active_skill_definition_hash=(active.definition_hash if active else None),
                selection_source=active.selection_source if active else None,
                activation_revision=(active.activation_revision if active else None),
                attempted_skills=context.attempted_skills,
                transitions=tuple(
                    SkillTransitionEvidence(
                        previous_skill=item.previous_skill,
                        active_skill=item.active_skill,
                        activation_revision=item.activation_revision,
                        selection_source=item.selection_source,
                        selected_at_step=item.selected_at_step,
                    )
                    for item in context.skill_transitions
                ),
            )
        )

    def tools(self, ledger: ToolCallLedger) -> EvalEvidenceResult:
        return self._available(
            ToolEvalEvidence(
                session_id=ledger.session_id,
                run_id=ledger.run_id,
                tool_calls=tuple(
                    ToolCallEvalEvidence(
                        tool_call_id=item.tool_call_id,
                        step_id=item.step_id,
                        parent_model_call_id=item.parent_model_call_id,
                        tool_name=item.tool_name,
                        normalized_arguments_hash=item.normalized_arguments_hash,
                        permission_classification=item.permission_classification,
                        risk_classification=item.risk_classification,
                        side_effect_class=item.side_effect_class.value,
                        status=item.status,
                        result_ok=item.result_ok,
                        error_code=item.error_code,
                        artifact_ids=item.artifact_ids,
                        approval_had_grant=item.approval_had_grant,
                        execution_had_permit=item.execution_had_permit,
                    )
                    for item in ledger.records
                ),
            )
        )

    def recovery(self, assessment: RecoveryAssessment) -> EvalEvidenceResult:
        return self._available(
            RecoveryEvalEvidence(
                assessment_id=assessment.assessment_id,
                source_run_id=assessment.source_run_id,
                disposition=assessment.disposition,
                activity_lease_status=assessment.activity_lease_status.value,
                blockers=assessment.blockers,
                warnings=assessment.warnings,
                evidence_sources=assessment.evidence_sources,
                unknown_effect_tool_call_ids=tuple(
                    item.tool_call_id for item in assessment.unknown_effect_tool_calls
                ),
                can_prepare_continuation_plan=(
                    assessment.can_prepare_continuation_plan
                ),
            )
        )

    def runtime(self, context: RunContext) -> EvalEvidenceResult:
        termination = context.termination
        return self._available(
            RuntimeEvalEvidence(
                session_id=context.state.session_id,
                run_id=context.state.run_id,
                status=context.state.status,
                termination_reason_code=(
                    termination.reason_code if termination else None
                ),
                success=termination.success if termination else None,
                final_answer_present=(
                    termination.final_answer_present if termination else False
                ),
                step_count=len(context.steps),
                tool_call_count=len(context.tool_calls.records),
                checkpoint_count=context.checkpoint_sequence,
                artifact_count=len(context.artifact_refs),
            )
        )

    def skipped(
        self,
        *,
        evidence_kind: Literal["SKILL", "TOOL", "RECOVERY", "RUNTIME"],
        reason_code: str,
        summary: str,
    ) -> EvalEvidenceResult:
        return EvalEvidenceResult(
            status=EvalEvidenceStatus.SKIPPED,
            skip_reason=EvalEvidenceSkipReason(
                evidence_kind=evidence_kind,
                reason_code=reason_code,
                summary=summary,
            ),
        )

    @staticmethod
    def _available(evidence: EvalEvidence) -> EvalEvidenceResult:
        return EvalEvidenceResult(
            status=EvalEvidenceStatus.AVAILABLE,
            evidence=evidence,
        )
