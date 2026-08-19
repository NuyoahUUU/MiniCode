from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import overload

from minicode.agent.state import RunStatus
from minicode.runtime.checkpoint_verifier import CheckpointChainVerifier
from minicode.runtime.checkpoints import (
    CheckpointBoundary,
    CheckpointCodec,
    CheckpointDecodeError,
    CheckpointSnapshot,
    CheckpointSnapshotV2,
)
from minicode.runtime.continuation import (
    ContinuationPlan,
    ContinuationPlanCodec,
)
from minicode.runtime.recovery_dependencies import (
    ActiveSkillVerifier,
    ArtifactVerifier,
    verify_task,
)
from minicode.runtime.recovery_inputs import TaskVerificationInput
from minicode.runtime.recovery_models import (
    ActiveSkillVerification,
    ArtifactVerification,
    ArtifactVerificationStatus,
    CheckpointChainVerification,
    RecoveryAssessment,
    RecoveryDisposition,
    RunRecoverySummary,
    SkillVerificationStatus,
    TaskVerification,
    TaskVerificationStatus,
    ToolCallAssessmentSummary,
    UnknownEffectToolCall,
)
from minicode.runtime.recovery_repository import (
    ReadOnlyRecoveryRepository,
    ReadOnlyRecoverySnapshot,
)
from minicode.runtime.run_lease import (
    RunInspectionGuard,
    RunLeaseManager,
    RunLeaseStatus,
)
from minicode.runtime.tool_ledger import ToolCallStatus
from minicode.security.redaction import Redactor


_SAFE_BOUNDARIES = {
    CheckpointBoundary.RUN_STARTED,
    CheckpointBoundary.SKILL_ACTIVATED,
    CheckpointBoundary.SKILL_REROUTED,
    CheckpointBoundary.TOOL_PROPOSED,
    CheckpointBoundary.TOOL_TERMINAL,
    CheckpointBoundary.RUN_FAILED,
    CheckpointBoundary.RUN_CANCELLED,
}


class RunRecoveryService:
    def __init__(
        self,
        workspace: Path,
        *,
        redactor: Redactor | None = None,
    ) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.redactor = redactor or Redactor()
        self.repository = ReadOnlyRecoveryRepository(self.workspace)
        self.codec = CheckpointCodec()
        self.chain_verifier = CheckpointChainVerifier(self.codec)
        self.lease_manager = RunLeaseManager(self.workspace)
        self.skill_verifier = ActiveSkillVerifier(self.workspace)
        self.artifact_verifier = ArtifactVerifier(
            self.workspace,
            redactor=self.redactor,
        )
        self.plan_codec = ContinuationPlanCodec()

    def list_runs(self) -> list[RunRecoverySummary]:
        with self.repository.snapshot() as snapshot:
            rows = snapshot.list_runs()
        summaries: list[RunRecoverySummary] = []
        for row in rows:
            assessment = self.inspect_run(str(row["id"]))
            summaries.append(
                RunRecoverySummary(
                    run_id=str(row["id"]),
                    status=str(row["status"]),
                    latest_sequence=assessment.latest_sequence,
                    latest_boundary=assessment.latest_boundary,
                    activity=assessment.activity_lease_status,
                    disposition=assessment.disposition,
                )
            )
        return summaries

    def verify_checkpoint_chain(
        self,
        run_id: str,
    ) -> CheckpointChainVerification:
        with self.repository.snapshot() as snapshot:
            return self.chain_verifier.verify(run_id, snapshot)

    def inspect_run(
        self,
        run_id: str,
        task: TaskVerificationInput | None = None,
    ) -> RecoveryAssessment:
        with self.repository.snapshot() as snapshot:
            return self._evaluate(snapshot, run_id, task, build_plan=False)

    def prepare_plan(
        self,
        run_id: str,
        task: TaskVerificationInput,
    ) -> ContinuationPlan:
        with self.repository.snapshot() as snapshot:
            return self._evaluate(snapshot, run_id, task, build_plan=True)

    def build_continuation_plan(
        self,
        assessment: RecoveryAssessment,
    ) -> ContinuationPlan:
        return self.plan_codec.build(assessment)

    @overload
    def _evaluate(
        self,
        snapshot: ReadOnlyRecoverySnapshot,
        run_id: str,
        task: TaskVerificationInput | None,
        *,
        build_plan: bool,
    ) -> RecoveryAssessment | ContinuationPlan: ...

    def _evaluate(
        self,
        snapshot: ReadOnlyRecoverySnapshot,
        run_id: str,
        task: TaskVerificationInput | None,
        *,
        build_plan: bool,
    ) -> RecoveryAssessment | ContinuationPlan:
        run = snapshot.get_run(run_id)
        if run is None:
            assessment = self._empty_assessment(
                run_id,
                self.chain_verifier.verify(run_id, snapshot),
                RecoveryDisposition.RUN_NOT_FOUND,
                blocker="run_not_found",
            )
            return self.plan_codec.build(assessment) if build_plan else assessment

        rows = snapshot.list_checkpoint_rows(run_id)
        if not rows:
            assessment = self._empty_assessment(
                run_id,
                self.chain_verifier.verify(run_id, snapshot),
                RecoveryDisposition.NOT_RESUMABLE_NO_CHECKPOINT,
                blocker="checkpoint_not_found",
                run_status=str(run["status"]),
            )
            return self.plan_codec.build(assessment) if build_plan else assessment

        preliminary = self._decode_latest(rows[-1].payload_json)
        guard = self._inspection_guard(run_id, preliminary)
        try:
            chain = self.chain_verifier.verify(run_id, snapshot)
            latest = chain.checkpoints[-1] if chain.checkpoints else preliminary
            assessment = self._build_assessment(
                run_id=run_id,
                run=run,
                snapshot=snapshot,
                chain=chain,
                latest=latest,
                guard=guard,
                task=task,
            )
            if build_plan:
                return self.plan_codec.build(assessment)
            return assessment
        finally:
            guard.close()

    def _build_assessment(
        self,
        *,
        run_id: str,
        run: dict[str, object],
        snapshot: ReadOnlyRecoverySnapshot,
        chain: CheckpointChainVerification,
        latest: CheckpointSnapshot | None,
        guard: RunInspectionGuard,
        task: TaskVerificationInput | None,
    ) -> RecoveryAssessment:
        activity = guard.status
        dependencies_checkable = (
            chain.valid
            and latest is not None
            and activity is RunLeaseStatus.INACTIVE
        )
        if latest is None:
            skill = ActiveSkillVerification(
                status=SkillVerificationStatus.NOT_CHECKED
            )
            artifacts: tuple[ArtifactVerification, ...] = ()
            task_verification = TaskVerification(
                status=TaskVerificationStatus.UNSUPPORTED_SCHEMA
            )
            unknown_effects: tuple[UnknownEffectToolCall, ...] = ()
            tool_summaries: tuple[ToolCallAssessmentSummary, ...] = ()
        else:
            if dependencies_checkable:
                skill = self.skill_verifier.verify(latest)
                artifacts = tuple(
                    self.artifact_verifier.verify(reference, snapshot)
                    for reference in latest.artifact_refs
                )
            else:
                skill = ActiveSkillVerification(
                    status=(
                        SkillVerificationStatus.NOT_APPLICABLE
                        if latest.active_skill is None
                        else SkillVerificationStatus.NOT_CHECKED
                    ),
                    name=(latest.active_skill.name if latest.active_skill else None),
                    stable_source=(
                        latest.active_skill.stable_source
                        if latest.active_skill
                        else None
                    ),
                    expected_hash=(
                        latest.active_skill.definition_hash
                        if latest.active_skill
                        else None
                    ),
                    activation_revision=(
                        latest.active_skill.activation_revision
                        if latest.active_skill
                        else None
                    ),
                )
                artifacts = tuple(
                    ArtifactVerification(
                        artifact_id=reference.artifact_id,
                        artifact_type=reference.artifact_type,
                        status=ArtifactVerificationStatus.NOT_CHECKED,
                        expected_fingerprint=reference.content_hash,
                        sanitized_summary=reference.sanitized_summary,
                    )
                    for reference in latest.artifact_refs
                )
            task_verification = verify_task(latest, task, self.redactor)
            unknown_effects = tuple(
                UnknownEffectToolCall(
                    tool_call_id=record.tool_call_id,
                    tool_name=record.tool_name,
                    side_effect_class=record.side_effect_class.value,
                    started_at=record.started_at,
                    sanitized_arguments_summary=record.sanitized_arguments_summary,
                    normalized_arguments_hash=record.normalized_arguments_hash,
                    idempotency_key=record.idempotency_key,
                    retry_allowed=False,
                )
                for record in latest.tool_calls
                if record.status is ToolCallStatus.STARTED
            )
            tool_summaries = tuple(
                ToolCallAssessmentSummary(
                    tool_call_id=record.tool_call_id,
                    tool_name=record.tool_name,
                    status=record.status.value,
                    side_effect_class=record.side_effect_class.value,
                    result_ok=record.result_ok,
                    error_code=record.error_code,
                    artifact_ids=record.artifact_ids,
                )
                for record in latest.tool_calls
            )

        if activity is RunLeaseStatus.INACTIVE:
            activity = guard.revalidate()
        safe_boundary = bool(
            latest is not None and latest.boundary in _SAFE_BOUNDARIES
        )
        blockers = _blockers(
            chain=chain,
            latest=latest,
            activity=activity,
            safe_boundary=safe_boundary,
            unknown_effects=unknown_effects,
            skill=skill,
            artifacts=artifacts,
            task=task_verification,
        )
        disposition = _disposition(
            chain=chain,
            latest=latest,
            activity=activity,
            safe_boundary=safe_boundary,
            unknown_effects=unknown_effects,
            skill=skill,
            artifacts=artifacts,
            task=task_verification,
        )
        ledger_counts = (
            dict(Counter(record.status.value for record in latest.tool_calls))
            if latest is not None
            else {}
        )
        permission = (
            latest.permission_summary.model_dump(mode="json")
            if latest is not None
            else {}
        )
        termination = (
            latest.termination_summary.model_dump(mode="json")
            if latest is not None and latest.termination_summary is not None
            else None
        )
        return RecoveryAssessment(
            assessment_id=f"assessment_{uuid.uuid4().hex}",
            created_at=datetime.now(timezone.utc),
            source_session_id=latest.session_id if latest is not None else None,
            source_run_id=run_id,
            latest_checkpoint_id=(
                latest.checkpoint_id if latest is not None else None
            ),
            latest_sequence=latest.sequence if latest is not None else None,
            latest_boundary=(
                latest.boundary.value if latest is not None else None
            ),
            run_status=latest.run_status.value if latest is not None else str(run["status"]),
            activity_lease_status=activity,
            chain_verification=chain,
            checkpoint_schema_version=(
                latest.schema_version if latest is not None else None
            ),
            safe_boundary=safe_boundary,
            unknown_effect_tool_calls=unknown_effects,
            active_skill_verification=skill,
            artifact_verifications=artifacts,
            task_verification=task_verification,
            ledger_status_counts=ledger_counts,
            tool_call_summaries=tool_summaries,
            attempted_skills=(
                tuple(latest.attempted_skills) if latest is not None else ()
            ),
            termination_reason_code=(
                latest.termination_summary.reason_code
                if latest is not None and latest.termination_summary is not None
                else None
            ),
            permission_history_summary=permission,
            termination_summary=termination,
            evidence_sources=(
                "sqlite:trace_runs",
                "sqlite:run_checkpoints",
                "checkpoint:canonical_hash",
                "lease:posix_flock_or_unavailable",
                "filesystem:skill_definition",
                "filesystem:artifact_stored_bytes",
                "input:task_verifier",
            ),
            blockers=blockers,
            warnings=(
                "Assessment is a time-point judgment; a future continuation must rerun the complete Recovery Gate.",
            ),
            disposition=disposition,
        )

    def _inspection_guard(
        self,
        run_id: str,
        latest: CheckpointSnapshot | None,
    ) -> RunInspectionGuard:
        if isinstance(latest, CheckpointSnapshotV2):
            return self.lease_manager.inspect(run_id, latest.activity_lease)
        return RunInspectionGuard(status=RunLeaseStatus.UNKNOWN)

    def _decode_latest(self, payload_json: str) -> CheckpointSnapshot | None:
        try:
            return self.codec.decode(payload_json)
        except CheckpointDecodeError:
            return None

    @staticmethod
    def _empty_assessment(
        run_id: str,
        chain: CheckpointChainVerification,
        disposition: RecoveryDisposition,
        *,
        blocker: str,
        run_status: str | None = None,
    ) -> RecoveryAssessment:
        return RecoveryAssessment(
            assessment_id=f"assessment_{uuid.uuid4().hex}",
            created_at=datetime.now(timezone.utc),
            source_run_id=run_id,
            run_status=run_status,
            activity_lease_status=RunLeaseStatus.UNKNOWN,
            chain_verification=chain,
            active_skill_verification=ActiveSkillVerification(
                status=SkillVerificationStatus.NOT_CHECKED
            ),
            task_verification=TaskVerification(
                status=TaskVerificationStatus.UNVERIFIED
            ),
            blockers=(blocker,),
            disposition=disposition,
        )


def _blockers(
    *,
    chain: CheckpointChainVerification,
    latest: CheckpointSnapshot | None,
    activity: RunLeaseStatus,
    safe_boundary: bool,
    unknown_effects: tuple[UnknownEffectToolCall, ...],
    skill: ActiveSkillVerification,
    artifacts: tuple[ArtifactVerification, ...],
    task: TaskVerification,
) -> tuple[str, ...]:
    blockers: list[str] = []
    blockers.extend(issue.code for issue in chain.errors)
    if latest is not None and latest.run_status is RunStatus.SUCCEEDED:
        blockers.append("run_already_succeeded")
    if activity is RunLeaseStatus.ACTIVE:
        blockers.append("run_activity_active")
    elif activity is RunLeaseStatus.UNKNOWN:
        blockers.append("run_activity_unknown")
    if unknown_effects:
        blockers.append("unknown_effect_tool_calls")
    if not safe_boundary:
        blockers.append("unsafe_checkpoint_boundary")
    if skill.status not in {
        SkillVerificationStatus.MATCH,
        SkillVerificationStatus.NOT_APPLICABLE,
    }:
        blockers.append(f"skill_{skill.status.value.lower()}")
    blockers.extend(
        f"artifact_{item.artifact_id}_{item.status.value.lower()}"
        for item in artifacts
        if item.status is not ArtifactVerificationStatus.MATCH
    )
    if task.status is not TaskVerificationStatus.VERIFIED:
        blockers.append(f"task_{task.status.value.lower()}")
    return tuple(dict.fromkeys(blockers))


def _disposition(
    *,
    chain: CheckpointChainVerification,
    latest: CheckpointSnapshot | None,
    activity: RunLeaseStatus,
    safe_boundary: bool,
    unknown_effects: tuple[UnknownEffectToolCall, ...],
    skill: ActiveSkillVerification,
    artifacts: tuple[ArtifactVerification, ...],
    task: TaskVerification,
) -> RecoveryDisposition:
    chain_codes = {issue.code for issue in chain.errors}
    if (
        "checkpoint_schema_unsupported" in chain_codes
        or "checkpoint_schema_mixed" in chain_codes
        or (latest is not None and not isinstance(latest, CheckpointSnapshotV2))
    ):
        return RecoveryDisposition.BLOCKED_UNSUPPORTED_SCHEMA
    if not chain.valid:
        return RecoveryDisposition.BLOCKED_CORRUPT_CHECKPOINT_CHAIN
    if latest is not None and latest.run_status is RunStatus.SUCCEEDED:
        return RecoveryDisposition.NOT_RESUMABLE_SUCCEEDED
    if activity is RunLeaseStatus.ACTIVE:
        return RecoveryDisposition.ACTIVE_RUN
    if activity is RunLeaseStatus.UNKNOWN:
        return RecoveryDisposition.INACTIVE_ACTIVITY_UNKNOWN
    if unknown_effects:
        return RecoveryDisposition.BLOCKED_UNKNOWN_EFFECT
    if skill.status is SkillVerificationStatus.MISSING:
        return RecoveryDisposition.BLOCKED_SKILL_MISSING
    if skill.status is SkillVerificationStatus.DRIFTED:
        return RecoveryDisposition.BLOCKED_SKILL_DRIFT
    if skill.status not in {
        SkillVerificationStatus.MATCH,
        SkillVerificationStatus.NOT_APPLICABLE,
    }:
        return RecoveryDisposition.BLOCKED_SKILL_SOURCE_INVALID
    artifact_statuses = {item.status for item in artifacts}
    if artifact_statuses & {
        ArtifactVerificationStatus.MISSING_RECORD,
        ArtifactVerificationStatus.MISSING_FILE,
    }:
        return RecoveryDisposition.BLOCKED_ARTIFACT_MISSING
    if artifact_statuses & {
        ArtifactVerificationStatus.HASH_MISMATCH,
        ArtifactVerificationStatus.TYPE_MISMATCH,
    }:
        return RecoveryDisposition.BLOCKED_ARTIFACT_DRIFT
    if ArtifactVerificationStatus.INVALID_PATH in artifact_statuses:
        return RecoveryDisposition.BLOCKED_ARTIFACT_INVALID_PATH
    if artifact_statuses - {ArtifactVerificationStatus.MATCH}:
        return RecoveryDisposition.BLOCKED_ARTIFACT_UNREADABLE
    if task.status is TaskVerificationStatus.SENSITIVE_UNVERIFIABLE:
        return RecoveryDisposition.BLOCKED_TASK_SENSITIVE_UNVERIFIABLE
    if task.status in {
        TaskVerificationStatus.UNVERIFIED,
        TaskVerificationStatus.UNSUPPORTED_SCHEMA,
    }:
        return RecoveryDisposition.BLOCKED_TASK_UNVERIFIED
    if task.status is TaskVerificationStatus.MISMATCH:
        return RecoveryDisposition.BLOCKED_TASK_MISMATCH
    if not safe_boundary:
        return RecoveryDisposition.BLOCKED_UNSAFE_BOUNDARY
    return RecoveryDisposition.INACTIVE_SAFE_BOUNDARY
