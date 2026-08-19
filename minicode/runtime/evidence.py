from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from minicode.agent.models import AgentRun
from minicode.agent.state import RunStatus
from minicode.runtime.checkpoints import CheckpointBoundary
from minicode.runtime.recovery_models import CheckpointChainVerification
from minicode.runtime.run_context import RunContext
from minicode.runtime.tool_ledger import (
    SideEffectClass,
    ToolCallRecord,
    ToolCallStatus,
)
from minicode.trace.validation import TelemetryValidationReport


class RuntimeEvidenceError(RuntimeError):
    """Typed failure raised when authoritative runtime evidence is unavailable."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class RunEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    session_id: str
    status: RunStatus
    success: bool
    terminal_reason: str | None = None
    final_output: str | None = None
    task: str
    step_count: int = Field(ge=0)
    tool_call_count: int = Field(ge=0)
    checkpoint_count: int = Field(ge=0)
    artifact_count: int = Field(ge=0)
    checkpoint_degraded: bool = False
    active_skill: str | None = None
    active_skill_definition_hash: str | None = None
    selection_source: str | None = None
    activation_revision: int | None = None
    attempted_skills: tuple[str, ...] = ()


class ToolCallEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str
    step_id: str
    tool_name: str
    arguments_digest: str
    arguments_summary: str
    lifecycle_status: ToolCallStatus
    result_ok: bool | None
    side_effect_class: SideEffectClass
    permission_classification: str
    risk_classification: str | None = None
    artifact_ids: tuple[str, ...] = ()
    error_code: str | None = None
    retry_allowed: bool = False
    approval_had_grant: bool = False
    execution_had_permit: bool = False

    @property
    def status(self) -> ToolCallStatus:
        return self.lifecycle_status

    @property
    def normalized_arguments_hash(self) -> str:
        return self.arguments_digest

    @classmethod
    def from_record(cls, record: ToolCallRecord) -> "ToolCallEvidence":
        return cls(
            tool_call_id=record.tool_call_id,
            step_id=record.step_id,
            tool_name=record.tool_name,
            arguments_digest=record.normalized_arguments_hash,
            arguments_summary=record.sanitized_arguments_summary,
            lifecycle_status=record.status,
            result_ok=record.result_ok,
            side_effect_class=record.side_effect_class,
            permission_classification=record.permission_classification,
            risk_classification=record.risk_classification,
            artifact_ids=record.artifact_ids,
            error_code=record.error_code,
            retry_allowed=False,
            approval_had_grant=record.approval_had_grant,
            execution_had_permit=record.execution_had_permit,
        )


class ArtifactEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact_id: str
    tool_call_id: str
    artifact_type: str
    content_hash: str
    provenance: str
    created_at: datetime


class CheckpointEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    checkpoint_count: int = Field(ge=0)
    first_sequence: int | None = None
    latest_sequence: int | None = None
    latest_checkpoint_id: str | None = None
    latest_boundary: CheckpointBoundary | None = None
    schema_versions: tuple[int, ...] = ()
    valid: bool
    error_codes: tuple[str, ...] = ()
    authorization_fields_present: bool = False
    sanitized_task: str | None = None
    task_recovery_capable: bool | None = None
    task_verifier_kind: str | None = None
    task_verifier_digest_present: bool | None = None

    @classmethod
    def from_verification(
        cls,
        verification: CheckpointChainVerification,
    ) -> "CheckpointEvidence":
        boundary = None
        if verification.latest_boundary is not None:
            try:
                boundary = CheckpointBoundary(verification.latest_boundary)
            except ValueError:
                boundary = None
        return cls(
            run_id=verification.run_id,
            checkpoint_count=verification.checkpoint_count,
            first_sequence=verification.first_sequence,
            latest_sequence=verification.latest_sequence,
            latest_checkpoint_id=verification.latest_checkpoint_id,
            latest_boundary=boundary,
            schema_versions=verification.schema_versions,
            valid=verification.valid,
            error_codes=tuple(issue.code for issue in verification.errors),
            authorization_fields_present=any(
                _contains_authorization_fields(item.model_dump(mode="python"))
                for item in verification.checkpoints
            ),
            sanitized_task=(
                verification.checkpoints[-1].sanitized_task
                if verification.checkpoints
                else None
            ),
            task_recovery_capable=(
                verification.checkpoints[-1].task_recovery_capable
                if verification.checkpoints
                and hasattr(verification.checkpoints[-1], "task_recovery_capable")
                else None
            ),
            task_verifier_kind=(
                verification.checkpoints[-1].task_verifier_kind
                if verification.checkpoints
                and hasattr(verification.checkpoints[-1], "task_verifier_kind")
                else None
            ),
            task_verifier_digest_present=(
                verification.checkpoints[-1].task_verifier_digest is not None
                if verification.checkpoints
                and hasattr(verification.checkpoints[-1], "task_verifier_digest")
                else None
            ),
        )


class ExecutionEvidenceSnapshot(BaseModel):
    """Immutable projection of runtime facts for post-run consumers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    run: RunEvidence
    tool_calls: tuple[ToolCallEvidence, ...] = ()
    artifacts: tuple[ArtifactEvidence, ...] = ()
    checkpoint: CheckpointEvidence
    telemetry: TelemetryValidationReport | None = None
    persisted_memory_count: int | None = Field(default=None, ge=0)


@dataclass(frozen=True)
class RuntimeEvidenceReader:
    """Read-only projector assembled by the Runtime composition root."""

    checkpoint_reader: Callable[[str], CheckpointChainVerification | None]
    telemetry_reader: Callable[[RunContext], TelemetryValidationReport] | None = None
    memory_count_reader: Callable[[str], int] | None = None

    def snapshot(
        self,
        run_id: str,
        *,
        run_context: RunContext,
        agent_run: AgentRun,
    ) -> ExecutionEvidenceSnapshot:
        self._validate_run_identity(run_id, run_context, agent_run)
        verification = self.checkpoint_reader(run_id)
        if verification is None:
            raise RuntimeEvidenceError(
                "checkpoint_evidence_unavailable",
                f"Checkpoint evidence is unavailable for run {run_id}.",
            )
        if verification.run_id != run_id:
            raise RuntimeEvidenceError(
                "checkpoint_run_id_mismatch",
                "Checkpoint evidence belongs to another run.",
            )
        if verification.checkpoint_count != run_context.checkpoint_sequence:
            raise RuntimeEvidenceError(
                "checkpoint_generation_mismatch",
                "Checkpoint evidence does not match the run generation.",
            )
        if run_context.tool_calls is None:
            raise RuntimeEvidenceError(
                "tool_ledger_unavailable",
                "Tool lifecycle evidence is unavailable.",
            )

        termination = run_context.termination
        run = RunEvidence(
            run_id=run_id,
            session_id=run_context.state.session_id,
            status=run_context.state.status,
            success=(termination.success if termination is not None else agent_run.success),
            terminal_reason=(
                termination.reason_code if termination is not None else None
            ),
            final_output=agent_run.final_answer,
            task=run_context.task,
            step_count=len(run_context.steps),
            tool_call_count=len(run_context.tool_calls.records),
            checkpoint_count=run_context.checkpoint_sequence,
            artifact_count=len(run_context.artifact_refs),
            checkpoint_degraded=run_context.checkpoint_degraded,
            active_skill=(
                run_context.active_skill.name
                if run_context.active_skill is not None
                else None
            ),
            active_skill_definition_hash=(
                run_context.active_skill.definition_hash
                if run_context.active_skill is not None
                else None
            ),
            selection_source=(
                run_context.active_skill.selection_source
                if run_context.active_skill is not None
                else None
            ),
            activation_revision=(
                run_context.active_skill.activation_revision
                if run_context.active_skill is not None
                else None
            ),
            attempted_skills=run_context.attempted_skills,
        )
        tool_calls = tuple(
            ToolCallEvidence.from_record(record)
            for record in run_context.tool_calls.records
        )
        tool_call_ids = {item.tool_call_id for item in tool_calls}
        if any(
            artifact.tool_call_id not in tool_call_ids
            for artifact in run_context.artifact_refs
        ):
            raise RuntimeEvidenceError(
                "artifact_provenance_mismatch",
                "Artifact evidence is not attributable to this run's tool ledger.",
            )
        artifacts = tuple(
            ArtifactEvidence(
                artifact_id=artifact.artifact_id,
                tool_call_id=artifact.tool_call_id,
                artifact_type=artifact.artifact_type,
                content_hash=artifact.content_hash,
                provenance=artifact.sanitized_summary,
                created_at=artifact.created_at,
            )
            for artifact in run_context.artifact_refs
        )
        memory_count = (
            self.memory_count_reader(run_id)
            if self.memory_count_reader is not None
            else None
        )
        if memory_count is not None and memory_count < 0:
            raise RuntimeEvidenceError(
                "memory_evidence_invalid",
                "Persisted memory evidence cannot be negative.",
            )
        telemetry = (
            self.telemetry_reader(run_context)
            if self.telemetry_reader is not None
            else None
        )
        return ExecutionEvidenceSnapshot(
            run_id=run_id,
            run=run,
            tool_calls=tool_calls,
            artifacts=artifacts,
            checkpoint=CheckpointEvidence.from_verification(verification),
            telemetry=telemetry,
            persisted_memory_count=memory_count,
        )

    @staticmethod
    def _validate_run_identity(
        run_id: str,
        run_context: RunContext,
        agent_run: AgentRun,
    ) -> None:
        if run_context.state.run_id != run_id or agent_run.run_id != run_id:
            raise RuntimeEvidenceError(
                "run_id_mismatch",
                "Runtime authorities do not describe the requested run.",
            )


def _contains_authorization_fields(value: object) -> bool:
    forbidden = {"grant_id", "permit_id", "approval_grant", "execution_permit"}
    if isinstance(value, dict):
        return bool(forbidden.intersection(value)) or any(
            _contains_authorization_fields(item) for item in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_authorization_fields(item) for item in value)
    return False
