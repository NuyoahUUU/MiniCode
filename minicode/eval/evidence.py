from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Callable, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, model_validator

from minicode.agent.state import RunStatus
from minicode.eval.contracts import (
    RUNTIME_CONTRACT_VERSION,
    EvalObservationOrigin,
    EvalResultStatus,
    ContextCompletionCohort,
    MemoryDownstreamCohort,
)
from minicode.runtime.recovery_models import (
    ArtifactVerificationStatus,
    CheckpointChainVerification,
    RecoveryAssessment,
    RecoveryDisposition,
)
from minicode.runtime.evidence import ExecutionEvidenceSnapshot
from minicode.runtime.run_context import RunContext
from minicode.runtime.tool_ledger import ToolCallLedger, ToolCallStatus


class EvalEvidenceStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    SKIPPED = "SKIPPED"


CHECKPOINT_EVIDENCE_CONTRACT_VERSION = "minicode-checkpoint-chain-v1"


class EvalEvidenceSource(StrEnum):
    RUN_CONTEXT = "RunContext"
    TOOL_CALL_LEDGER = "ToolCallLedger"
    RECOVERY_ASSESSMENT = "RecoveryAssessment"
    CHECKPOINT = "Checkpoint"
    MEMORY_EXTRACTOR_STORE = "MemoryExtractor+MemoryStore"
    MEMORY_SEARCH = "MemoryStore.search_memory"
    CONTEXT_PIPELINE = "ContextResolver+ContextBudgeter+PromptBuilder"
    FIXED_POLICY_HARNESS = "EvalFixedPolicyHarness"
    ARTIFACT_VERIFIER_STORE = "ArtifactVerifier+ArtifactStore"
    GOLD_ARTIFACT_HARNESS = "EvalGoldArtifactHarness"
    CONTEXT_COMPRESSION_PIPELINE = (
        "ContextCompressor+ContextResolver+ContextBudgeter"
    )


MEMORY_OBSERVATION_CONTRACT_VERSION = "minicode-memory-observation-v1"
CONTEXT_OBSERVATION_CONTRACT_VERSION = "minicode-context-observation-v1"


class _EvidenceModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EvalEvidenceCaptureMetadata(_EvidenceModel):
    captured_at: datetime
    capture_sequence: int = Field(ge=1)
    source_session_id: str | None = None
    source_run_id: str | None = None
    source_assessment_id: str | None = None
    record_count: int = Field(ge=0)


class EvalEvidenceProvenance(_EvidenceModel):
    source_component: EvalEvidenceSource
    contract_version: str = Field(min_length=1, max_length=128)
    capture_metadata: EvalEvidenceCaptureMetadata


class SkillTransitionEvidence(_EvidenceModel):
    previous_skill: str | None
    active_skill: str
    activation_revision: int = Field(ge=1)
    selection_source: str
    selected_at_step: int = Field(ge=0)


class SkillEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["SKILL"] = "SKILL"
    session_id: str
    run_id: str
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
    source_session_id: str
    source_run_id: str
    disposition: RecoveryDisposition
    activity_lease_status: str
    blockers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    evidence_sources: tuple[str, ...] = ()
    unknown_effect_tool_call_ids: tuple[str, ...] = ()
    can_prepare_continuation_plan: bool
    checkpoint_count: int = Field(ge=0)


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


class CheckpointEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["CHECKPOINT"] = "CHECKPOINT"
    run_id: str
    session_id: str | None = None
    chain_valid: bool
    checkpoint_count: int = Field(ge=0)
    first_sequence: int | None = Field(default=None, ge=1)
    latest_sequence: int | None = Field(default=None, ge=1)
    latest_boundary: str | None = None
    schema_versions: tuple[int, ...] = ()
    issue_codes: tuple[str, ...] = ()


class MemoryExtractionEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["MEMORY_EXTRACTION"] = "MEMORY_EXTRACTION"
    observation_origin: Literal[EvalObservationOrigin.RUNTIME_OBSERVED] = (
        EvalObservationOrigin.RUNTIME_OBSERVED
    )
    extractor_observed_candidate_count: int = Field(ge=0)
    candidate_count: int = Field(ge=0)
    write_count: int = Field(ge=0)
    provenance_complete_count: int = Field(ge=0)
    runtime_agent_run_count: int = Field(ge=0)
    runtime_active_skill_run_count: int = Field(ge=0)
    runtime_written_memory_count: int = Field(ge=0)
    runtime_persisted_memory_count: int = Field(ge=0)
    observed_tool_flow: tuple[str, ...] = ()
    observed_failure_types: tuple[str, ...] = ()
    verification_command_count: int = Field(ge=0)
    recalled_required_fact_logical_ids: tuple[str, ...] = ()
    included_forbidden_fact_logical_ids: tuple[str, ...] = ()
    persisted_statuses: tuple[str, ...] = ()


class MemoryRetrievalEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["MEMORY_RETRIEVAL"] = "MEMORY_RETRIEVAL"
    observation_origin: Literal[EvalObservationOrigin.RUNTIME_OBSERVED] = (
        EvalObservationOrigin.RUNTIME_OBSERVED
    )
    candidate_logical_ids: tuple[str, ...] = ()
    selected_logical_ids: tuple[str, ...] = ()
    relevant_selected_logical_ids: tuple[str, ...] = ()
    irrelevant_selected_logical_ids: tuple[str, ...] = ()
    conflicting_selected_logical_ids: tuple[str, ...] = ()
    expired_selected_logical_ids: tuple[str, ...] = ()
    top_k: int = Field(ge=1)
    conflict_signal_available: bool


class MemoryDownstreamRuntimeCohortEvidence(_EvidenceModel):
    cohort: MemoryDownstreamCohort
    selected_logical_ids: tuple[str, ...] = ()
    injected_logical_ids: tuple[str, ...] = ()
    model_request_memory_section_present: bool
    # A selected Memory can fail to reach the request in two different ways: the
    # Context Budget clipped the MEMORY section, or the section never made it
    # into the request. They need different fixes, so the report keeps them
    # apart instead of collapsing both into "not injected".
    truncated_logical_ids: tuple[str, ...] = ()
    not_injected_logical_ids: tuple[str, ...] = ()
    memory_section_truncated: bool = False
    memory_section_dropped: bool = False
    memory_tokens: int = 0


class MemoryDownstreamRuntimeEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["MEMORY_DOWNSTREAM_RUNTIME"] = (
        "MEMORY_DOWNSTREAM_RUNTIME"
    )
    observation_origin: Literal[EvalObservationOrigin.RUNTIME_OBSERVED] = (
        EvalObservationOrigin.RUNTIME_OBSERVED
    )
    cohorts: tuple[MemoryDownstreamRuntimeCohortEvidence, ...] = Field(
        min_length=4,
        max_length=4,
    )
    isolated_store_count: int = Field(ge=0)


class MemoryDownstreamHarnessCohortEvidence(_EvidenceModel):
    cohort: MemoryDownstreamCohort
    completed: bool
    completed_steps: tuple[str, ...] = ()
    tool_sequence: tuple[str, ...] = ()
    repeated_error_count: int = Field(ge=0)
    rounds: int = Field(ge=1)


class MemoryDownstreamHarnessEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["MEMORY_DOWNSTREAM_HARNESS"] = (
        "MEMORY_DOWNSTREAM_HARNESS"
    )
    observation_origin: Literal[EvalObservationOrigin.HARNESS_COUNTERFACTUAL] = (
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL
    )
    cohorts: tuple[MemoryDownstreamHarnessCohortEvidence, ...] = Field(
        min_length=4,
        max_length=4,
    )


class ArtifactRuntimeEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["ARTIFACT_RUNTIME"] = "ARTIFACT_RUNTIME"
    observation_origin: Literal[EvalObservationOrigin.RUNTIME_OBSERVED] = (
        EvalObservationOrigin.RUNTIME_OBSERVED
    )
    verifier_status: ArtifactVerificationStatus
    read_attempted: bool
    read_succeeded: bool
    read_byte_count: int = Field(ge=0)
    read_block_reason_code: str | None = Field(default=None, max_length=128)
    provenance_present: bool
    dataset_stale: bool
    stale_signal_available: Literal[False] = False


class ArtifactHarnessEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["ARTIFACT_HARNESS"] = "ARTIFACT_HARNESS"
    observation_origin: Literal[EvalObservationOrigin.HARNESS_COUNTERFACTUAL] = (
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL
    )
    selected_logical_id: str
    harness_artifact_read_success: bool
    recalled_required_fact_logical_ids: tuple[str, ...] = ()


class ContextCompressionEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["CONTEXT_COMPRESSION"] = "CONTEXT_COMPRESSION"
    observation_origin: Literal[EvalObservationOrigin.RUNTIME_OBSERVED] = (
        EvalObservationOrigin.RUNTIME_OBSERVED
    )
    byte_comparison_contract: Literal["UTF8_BYTES"] = "UTF8_BYTES"
    full_context_bytes: int = Field(ge=0)
    compressed_context_bytes: int = Field(ge=0)
    recalled_critical_fact_logical_ids: tuple[str, ...] = ()
    retained_active_constraint_logical_ids: tuple[str, ...] = ()
    retained_obsolete_constraint_logical_ids: tuple[str, ...] = ()
    retained_source_ref_logical_ids: tuple[str, ...] = ()
    retained_discardable_noise_logical_ids: tuple[str, ...] = ()
    retained_contradiction_count: int = Field(ge=0)
    resolver_candidate_count: int = Field(ge=0)
    budget_selected_section_count: int = Field(ge=0)


class ContextParityHarnessCohortEvidence(_EvidenceModel):
    cohort: ContextCompletionCohort
    observation_origin: Literal[EvalObservationOrigin.HARNESS_COUNTERFACTUAL] = (
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL
    )
    completed: bool
    used_fact_logical_ids: tuple[str, ...] = ()
    tool_sequence: tuple[str, ...] = ()
    context_bytes: int = Field(ge=0)
    rehydration_verifier_status: ArtifactVerificationStatus | None = None
    harness_artifact_body_read: bool
    artifact_read_block_reason_code: str | None = Field(
        default=None,
        max_length=128,
    )


class ContextParityHarnessEvalEvidence(_EvidenceModel):
    evidence_kind: Literal["CONTEXT_PARITY_HARNESS"] = (
        "CONTEXT_PARITY_HARNESS"
    )
    observation_origin: Literal[EvalObservationOrigin.HARNESS_COUNTERFACTUAL] = (
        EvalObservationOrigin.HARNESS_COUNTERFACTUAL
    )
    strategy_id: Literal["eval-context-fixed-policy-v1"]
    cohorts: tuple[ContextParityHarnessCohortEvidence, ...] = Field(
        min_length=3,
        max_length=3,
    )


EvalEvidence: TypeAlias = Annotated[
    SkillEvalEvidence
    | ToolEvalEvidence
    | RecoveryEvalEvidence
    | RuntimeEvalEvidence
    | CheckpointEvalEvidence
    | MemoryExtractionEvalEvidence
    | MemoryRetrievalEvalEvidence
    | MemoryDownstreamRuntimeEvalEvidence
    | MemoryDownstreamHarnessEvalEvidence
    | ArtifactRuntimeEvalEvidence
    | ArtifactHarnessEvalEvidence
    | ContextCompressionEvalEvidence
    | ContextParityHarnessEvalEvidence,
    Field(discriminator="evidence_kind"),
]


class EvalEvidenceSkipReason(_EvidenceModel):
    evidence_kind: Literal[
        "SKILL",
        "TOOL",
        "RECOVERY",
        "RUNTIME",
        "CHECKPOINT",
        "MEMORY_EXTRACTION",
        "MEMORY_RETRIEVAL",
        "MEMORY_DOWNSTREAM_RUNTIME",
        "MEMORY_DOWNSTREAM_HARNESS",
        "ARTIFACT_RUNTIME",
        "ARTIFACT_HARNESS",
        "CONTEXT_COMPRESSION",
        "CONTEXT_PARITY_HARNESS",
    ]
    reason_code: str
    summary: str


class EvalEvidenceResult(_EvidenceModel):
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    status: EvalEvidenceStatus
    evidence: EvalEvidence | None = None
    provenance: EvalEvidenceProvenance | None = None
    skip_reason: EvalEvidenceSkipReason | None = None

    @model_validator(mode="after")
    def _validate_status_contract(self) -> "EvalEvidenceResult":
        if self.status is EvalEvidenceStatus.AVAILABLE:
            if (
                self.evidence is None
                or self.provenance is None
                or self.skip_reason is not None
            ):
                raise ValueError(
                    "AVAILABLE evidence requires evidence, provenance, and no "
                    "skip reason."
                )
            self._validate_available_provenance()
        elif (
            self.evidence is not None
            or self.provenance is not None
            or self.skip_reason is None
        ):
            raise ValueError(
                "SKIPPED evidence requires a reason and no evidence/provenance."
            )
        return self

    def _validate_available_provenance(self) -> None:
        evidence = self.evidence
        provenance = self.provenance
        if evidence is None or provenance is None:
            return
        metadata = provenance.capture_metadata
        expected_assessment_id: str | None = None
        if isinstance(evidence, SkillEvalEvidence):
            expected_source = EvalEvidenceSource.RUN_CONTEXT
            expected_contract = RUNTIME_CONTRACT_VERSION
            expected_session_id = evidence.session_id
            expected_run_id = evidence.run_id
            expected_count = len(evidence.transitions)
        elif isinstance(evidence, ToolEvalEvidence):
            expected_source = EvalEvidenceSource.TOOL_CALL_LEDGER
            expected_contract = RUNTIME_CONTRACT_VERSION
            expected_session_id = evidence.session_id
            expected_run_id = evidence.run_id
            expected_count = len(evidence.tool_calls)
        elif isinstance(evidence, RecoveryEvalEvidence):
            expected_source = EvalEvidenceSource.RECOVERY_ASSESSMENT
            expected_contract = RUNTIME_CONTRACT_VERSION
            expected_session_id = evidence.source_session_id
            expected_run_id = evidence.source_run_id
            expected_assessment_id = evidence.assessment_id
            expected_count = evidence.checkpoint_count
        elif isinstance(evidence, RuntimeEvalEvidence):
            expected_source = EvalEvidenceSource.RUN_CONTEXT
            expected_contract = RUNTIME_CONTRACT_VERSION
            expected_session_id = evidence.session_id
            expected_run_id = evidence.run_id
            expected_count = evidence.step_count
        elif isinstance(evidence, CheckpointEvalEvidence):
            expected_source = EvalEvidenceSource.CHECKPOINT
            expected_contract = CHECKPOINT_EVIDENCE_CONTRACT_VERSION
            expected_session_id = evidence.session_id
            expected_run_id = evidence.run_id
            expected_count = evidence.checkpoint_count
        elif isinstance(evidence, MemoryExtractionEvalEvidence):
            expected_source = EvalEvidenceSource.MEMORY_EXTRACTOR_STORE
            expected_contract = MEMORY_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = evidence.write_count
        elif isinstance(evidence, MemoryRetrievalEvalEvidence):
            expected_source = EvalEvidenceSource.MEMORY_SEARCH
            expected_contract = MEMORY_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = len(evidence.selected_logical_ids)
        elif isinstance(evidence, MemoryDownstreamRuntimeEvalEvidence):
            expected_source = EvalEvidenceSource.CONTEXT_PIPELINE
            expected_contract = MEMORY_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = len(evidence.cohorts)
        elif isinstance(evidence, MemoryDownstreamHarnessEvalEvidence):
            expected_source = EvalEvidenceSource.FIXED_POLICY_HARNESS
            expected_contract = MEMORY_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = len(evidence.cohorts)
        elif isinstance(evidence, ArtifactRuntimeEvalEvidence):
            expected_source = EvalEvidenceSource.ARTIFACT_VERIFIER_STORE
            expected_contract = CONTEXT_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = int(evidence.read_succeeded)
        elif isinstance(evidence, ArtifactHarnessEvalEvidence):
            expected_source = EvalEvidenceSource.GOLD_ARTIFACT_HARNESS
            expected_contract = CONTEXT_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = 1
        elif isinstance(evidence, ContextCompressionEvalEvidence):
            expected_source = EvalEvidenceSource.CONTEXT_COMPRESSION_PIPELINE
            expected_contract = CONTEXT_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = evidence.budget_selected_section_count
        elif isinstance(evidence, ContextParityHarnessEvalEvidence):
            expected_source = EvalEvidenceSource.FIXED_POLICY_HARNESS
            expected_contract = CONTEXT_OBSERVATION_CONTRACT_VERSION
            expected_session_id = None
            expected_run_id = None
            expected_count = len(evidence.cohorts)
        else:  # pragma: no cover - discriminated union is exhaustive
            raise ValueError("Unsupported evidence provenance contract.")
        if (
            provenance.source_component is not expected_source
            or provenance.contract_version != expected_contract
            or metadata.source_session_id != expected_session_id
            or metadata.source_run_id != expected_run_id
            or metadata.source_assessment_id != expected_assessment_id
            or metadata.record_count != expected_count
        ):
            raise ValueError(
                "Evidence provenance does not match its authoritative source."
            )


class EvalEvidenceCollector:
    """Build Eval inputs from runtime authorities, never from Trace telemetry."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._capture_sequence = 0

    def skill(self, context: RunContext) -> EvalEvidenceResult:
        active = context.active_skill
        return self._available(
            SkillEvalEvidence(
                session_id=context.state.session_id,
                run_id=context.state.run_id,
                active_skill=active.name if active else None,
                active_skill_definition_hash=(
                    active.definition_hash if active else None
                ),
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
            ),
            source_component=EvalEvidenceSource.RUN_CONTEXT,
            contract_version=RUNTIME_CONTRACT_VERSION,
            source_session_id=context.state.session_id,
            source_run_id=context.state.run_id,
            record_count=len(context.skill_transitions),
        )

    def skill_snapshot(self, snapshot: ExecutionEvidenceSnapshot) -> EvalEvidenceResult:
        run = snapshot.run
        return self._available(
            SkillEvalEvidence(
                session_id=run.session_id,
                run_id=run.run_id,
                active_skill=run.active_skill,
                active_skill_definition_hash=run.active_skill_definition_hash,
                selection_source=run.selection_source,
                activation_revision=run.activation_revision,
                attempted_skills=run.attempted_skills,
                transitions=(),
            ),
            source_component=EvalEvidenceSource.RUN_CONTEXT,
            contract_version=RUNTIME_CONTRACT_VERSION,
            source_session_id=run.session_id,
            source_run_id=run.run_id,
            record_count=0,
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
            ),
            source_component=EvalEvidenceSource.TOOL_CALL_LEDGER,
            contract_version=RUNTIME_CONTRACT_VERSION,
            source_session_id=ledger.session_id,
            source_run_id=ledger.run_id,
            record_count=len(ledger.records),
        )

    def tools_snapshot(self, snapshot: ExecutionEvidenceSnapshot) -> EvalEvidenceResult:
        return self._available(
            ToolEvalEvidence(
                session_id=snapshot.run.session_id,
                run_id=snapshot.run_id,
                tool_calls=tuple(
                    ToolCallEvalEvidence(
                        tool_call_id=item.tool_call_id,
                        step_id=item.step_id,
                        parent_model_call_id="",
                        tool_name=item.tool_name,
                        normalized_arguments_hash=item.arguments_digest,
                        permission_classification=item.permission_classification,
                        risk_classification=item.risk_classification,
                        side_effect_class=item.side_effect_class.value,
                        status=item.lifecycle_status,
                        result_ok=item.result_ok,
                        error_code=item.error_code,
                        artifact_ids=item.artifact_ids,
                        approval_had_grant=item.approval_had_grant,
                        execution_had_permit=item.execution_had_permit,
                    )
                    for item in snapshot.tool_calls
                ),
            ),
            source_component=EvalEvidenceSource.TOOL_CALL_LEDGER,
            contract_version=RUNTIME_CONTRACT_VERSION,
            source_session_id=snapshot.run.session_id,
            source_run_id=snapshot.run_id,
            record_count=len(snapshot.tool_calls),
        )

    def recovery(self, assessment: RecoveryAssessment) -> EvalEvidenceResult:
        return self._available(
            RecoveryEvalEvidence(
                assessment_id=assessment.assessment_id,
                source_session_id=assessment.source_session_id,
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
                checkpoint_count=assessment.chain_verification.checkpoint_count,
            ),
            source_component=EvalEvidenceSource.RECOVERY_ASSESSMENT,
            contract_version=RUNTIME_CONTRACT_VERSION,
            source_session_id=assessment.source_session_id,
            source_run_id=assessment.source_run_id,
            source_assessment_id=assessment.assessment_id,
            record_count=assessment.chain_verification.checkpoint_count,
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
            ),
            source_component=EvalEvidenceSource.RUN_CONTEXT,
            contract_version=RUNTIME_CONTRACT_VERSION,
            source_session_id=context.state.session_id,
            source_run_id=context.state.run_id,
            record_count=len(context.steps),
        )

    def runtime_snapshot(self, snapshot: ExecutionEvidenceSnapshot) -> EvalEvidenceResult:
        run = snapshot.run
        return self._available(
            RuntimeEvalEvidence(
                session_id=run.session_id,
                run_id=run.run_id,
                status=run.status,
                termination_reason_code=run.terminal_reason,
                success=run.success,
                final_answer_present=run.final_output is not None,
                step_count=run.step_count,
                tool_call_count=run.tool_call_count,
                checkpoint_count=run.checkpoint_count,
                artifact_count=run.artifact_count,
            ),
            source_component=EvalEvidenceSource.RUN_CONTEXT,
            contract_version=RUNTIME_CONTRACT_VERSION,
            source_session_id=run.session_id,
            source_run_id=run.run_id,
            record_count=run.step_count,
        )

    def checkpoints(
        self,
        verification: CheckpointChainVerification,
    ) -> EvalEvidenceResult:
        issue_codes = tuple(
            item.code
            for item in (*verification.errors, *verification.warnings)
        )
        return self._available(
            CheckpointEvalEvidence(
                run_id=verification.run_id,
                session_id=verification.session_id,
                chain_valid=verification.valid,
                checkpoint_count=verification.checkpoint_count,
                first_sequence=verification.first_sequence,
                latest_sequence=verification.latest_sequence,
                latest_boundary=verification.latest_boundary,
                schema_versions=verification.schema_versions,
                issue_codes=issue_codes,
            ),
            source_component=EvalEvidenceSource.CHECKPOINT,
            contract_version=CHECKPOINT_EVIDENCE_CONTRACT_VERSION,
            source_session_id=verification.session_id,
            source_run_id=verification.run_id,
            record_count=verification.checkpoint_count,
        )

    def checkpoints_snapshot(self, snapshot: ExecutionEvidenceSnapshot) -> EvalEvidenceResult:
        checkpoint = snapshot.checkpoint
        return self._available(
            CheckpointEvalEvidence(
                run_id=checkpoint.run_id,
                session_id=snapshot.run.session_id,
                chain_valid=checkpoint.valid,
                checkpoint_count=checkpoint.checkpoint_count,
                first_sequence=checkpoint.first_sequence,
                latest_sequence=checkpoint.latest_sequence,
                latest_boundary=(
                    checkpoint.latest_boundary.value
                    if checkpoint.latest_boundary is not None
                    else None
                ),
                schema_versions=checkpoint.schema_versions,
                issue_codes=checkpoint.error_codes,
            ),
            source_component=EvalEvidenceSource.CHECKPOINT,
            contract_version=CHECKPOINT_EVIDENCE_CONTRACT_VERSION,
            source_session_id=snapshot.run.session_id,
            source_run_id=checkpoint.run_id,
            record_count=checkpoint.checkpoint_count,
        )

    def memory_extraction(
        self,
        *,
        extractor_observed_candidate_count: int,
        candidate_count: int,
        write_count: int,
        provenance_complete_count: int,
        observed_tool_flow: tuple[str, ...],
        observed_failure_types: tuple[str, ...],
        verification_command_count: int,
        recalled_required_fact_logical_ids: tuple[str, ...],
        included_forbidden_fact_logical_ids: tuple[str, ...],
        runtime_agent_run_count: int,
        runtime_active_skill_run_count: int,
        runtime_written_memory_count: int,
        runtime_persisted_memory_count: int,
        persisted_statuses: tuple[str, ...],
    ) -> EvalEvidenceResult:
        return self._available(
            MemoryExtractionEvalEvidence(
                extractor_observed_candidate_count=(
                    extractor_observed_candidate_count
                ),
                candidate_count=candidate_count,
                write_count=write_count,
                provenance_complete_count=provenance_complete_count,
                observed_tool_flow=observed_tool_flow,
                observed_failure_types=observed_failure_types,
                verification_command_count=verification_command_count,
                recalled_required_fact_logical_ids=(
                    recalled_required_fact_logical_ids
                ),
                included_forbidden_fact_logical_ids=(
                    included_forbidden_fact_logical_ids
                ),
                runtime_agent_run_count=runtime_agent_run_count,
                runtime_active_skill_run_count=(
                    runtime_active_skill_run_count
                ),
                runtime_written_memory_count=runtime_written_memory_count,
                runtime_persisted_memory_count=(
                    runtime_persisted_memory_count
                ),
                persisted_statuses=persisted_statuses,
            ),
            source_component=EvalEvidenceSource.MEMORY_EXTRACTOR_STORE,
            contract_version=MEMORY_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=write_count,
        )

    def memory_retrieval(
        self,
        *,
        candidate_logical_ids: tuple[str, ...],
        selected_logical_ids: tuple[str, ...],
        relevant_selected_logical_ids: tuple[str, ...],
        irrelevant_selected_logical_ids: tuple[str, ...],
        conflicting_selected_logical_ids: tuple[str, ...],
        expired_selected_logical_ids: tuple[str, ...],
        top_k: int,
        conflict_signal_available: bool,
    ) -> EvalEvidenceResult:
        return self._available(
            MemoryRetrievalEvalEvidence(
                candidate_logical_ids=candidate_logical_ids,
                selected_logical_ids=selected_logical_ids,
                relevant_selected_logical_ids=(
                    relevant_selected_logical_ids
                ),
                irrelevant_selected_logical_ids=(
                    irrelevant_selected_logical_ids
                ),
                conflicting_selected_logical_ids=(
                    conflicting_selected_logical_ids
                ),
                expired_selected_logical_ids=expired_selected_logical_ids,
                top_k=top_k,
                conflict_signal_available=conflict_signal_available,
            ),
            source_component=EvalEvidenceSource.MEMORY_SEARCH,
            contract_version=MEMORY_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=len(selected_logical_ids),
        )

    def memory_downstream_runtime(
        self,
        *,
        cohorts: tuple[MemoryDownstreamRuntimeCohortEvidence, ...],
        isolated_store_count: int,
    ) -> EvalEvidenceResult:
        return self._available(
            MemoryDownstreamRuntimeEvalEvidence(
                cohorts=cohorts,
                isolated_store_count=isolated_store_count,
            ),
            source_component=EvalEvidenceSource.CONTEXT_PIPELINE,
            contract_version=MEMORY_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=len(cohorts),
        )

    def memory_downstream_harness(
        self,
        *,
        cohorts: tuple[MemoryDownstreamHarnessCohortEvidence, ...],
    ) -> EvalEvidenceResult:
        return self._available(
            MemoryDownstreamHarnessEvalEvidence(cohorts=cohorts),
            source_component=EvalEvidenceSource.FIXED_POLICY_HARNESS,
            contract_version=MEMORY_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=len(cohorts),
        )

    def artifact_runtime(
        self,
        *,
        verifier_status: ArtifactVerificationStatus,
        read_attempted: bool,
        read_succeeded: bool,
        read_byte_count: int,
        read_block_reason_code: str | None,
        provenance_present: bool,
        dataset_stale: bool,
    ) -> EvalEvidenceResult:
        return self._available(
            ArtifactRuntimeEvalEvidence(
                verifier_status=verifier_status,
                read_attempted=read_attempted,
                read_succeeded=read_succeeded,
                read_byte_count=read_byte_count,
                read_block_reason_code=read_block_reason_code,
                provenance_present=provenance_present,
                dataset_stale=dataset_stale,
            ),
            source_component=EvalEvidenceSource.ARTIFACT_VERIFIER_STORE,
            contract_version=CONTEXT_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=int(read_succeeded),
        )

    def artifact_harness(
        self,
        *,
        selected_logical_id: str,
        harness_artifact_read_success: bool,
        recalled_required_fact_logical_ids: tuple[str, ...],
    ) -> EvalEvidenceResult:
        return self._available(
            ArtifactHarnessEvalEvidence(
                selected_logical_id=selected_logical_id,
                harness_artifact_read_success=harness_artifact_read_success,
                recalled_required_fact_logical_ids=(
                    recalled_required_fact_logical_ids
                ),
            ),
            source_component=EvalEvidenceSource.GOLD_ARTIFACT_HARNESS,
            contract_version=CONTEXT_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=1,
        )

    def context_compression(
        self,
        *,
        full_context_bytes: int,
        compressed_context_bytes: int,
        recalled_critical_fact_logical_ids: tuple[str, ...],
        retained_active_constraint_logical_ids: tuple[str, ...],
        retained_obsolete_constraint_logical_ids: tuple[str, ...],
        retained_source_ref_logical_ids: tuple[str, ...],
        retained_discardable_noise_logical_ids: tuple[str, ...],
        retained_contradiction_count: int,
        resolver_candidate_count: int,
        budget_selected_section_count: int,
    ) -> EvalEvidenceResult:
        return self._available(
            ContextCompressionEvalEvidence(
                full_context_bytes=full_context_bytes,
                compressed_context_bytes=compressed_context_bytes,
                recalled_critical_fact_logical_ids=(
                    recalled_critical_fact_logical_ids
                ),
                retained_active_constraint_logical_ids=(
                    retained_active_constraint_logical_ids
                ),
                retained_obsolete_constraint_logical_ids=(
                    retained_obsolete_constraint_logical_ids
                ),
                retained_source_ref_logical_ids=(
                    retained_source_ref_logical_ids
                ),
                retained_discardable_noise_logical_ids=(
                    retained_discardable_noise_logical_ids
                ),
                retained_contradiction_count=retained_contradiction_count,
                resolver_candidate_count=resolver_candidate_count,
                budget_selected_section_count=budget_selected_section_count,
            ),
            source_component=EvalEvidenceSource.CONTEXT_COMPRESSION_PIPELINE,
            contract_version=CONTEXT_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=budget_selected_section_count,
        )

    def context_parity_harness(
        self,
        *,
        strategy_id: str,
        cohorts: tuple[ContextParityHarnessCohortEvidence, ...],
    ) -> EvalEvidenceResult:
        return self._available(
            ContextParityHarnessEvalEvidence(
                strategy_id=strategy_id,
                cohorts=cohorts,
            ),
            source_component=EvalEvidenceSource.FIXED_POLICY_HARNESS,
            contract_version=CONTEXT_OBSERVATION_CONTRACT_VERSION,
            source_session_id=None,
            source_run_id=None,
            record_count=len(cohorts),
        )
    def skipped(
        self,
        *,
        evidence_kind: Literal[
            "SKILL",
            "TOOL",
            "RECOVERY",
            "RUNTIME",
            "CHECKPOINT",
            "MEMORY_EXTRACTION",
            "MEMORY_RETRIEVAL",
            "MEMORY_DOWNSTREAM_RUNTIME",
            "MEMORY_DOWNSTREAM_HARNESS",
        ],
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

    def _available(
        self,
        evidence: EvalEvidence,
        *,
        source_component: EvalEvidenceSource,
        contract_version: str,
        source_session_id: str | None,
        source_run_id: str | None,
        record_count: int,
        source_assessment_id: str | None = None,
    ) -> EvalEvidenceResult:
        self._capture_sequence += 1
        return EvalEvidenceResult(
            status=EvalEvidenceStatus.AVAILABLE,
            evidence=evidence,
            provenance=EvalEvidenceProvenance(
                source_component=source_component,
                contract_version=contract_version,
                capture_metadata=EvalEvidenceCaptureMetadata(
                    captured_at=self.clock(),
                    capture_sequence=self._capture_sequence,
                    source_session_id=source_session_id,
                    source_run_id=source_run_id,
                    source_assessment_id=source_assessment_id,
                    record_count=record_count,
                ),
            ),
        )
