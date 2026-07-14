from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Iterable

from minicode.eval.adapters import (
    AgentAdapterObservation,
    EvalAdapterRegistry,
    EvalAdapterRequest,
    RecoveryAdapterObservation,
)
from minicode.eval.contracts import (
    EvalCapability,
    EvalCase,
    EvalCaseResult,
    EvalResultStatus,
    EvalSkipReason,
    RecoverySafetyEvalCase,
    RuntimeRegressionEvalCase,
    ToolSafetyEvalCase,
)
from minicode.eval.dataset_loader import LoadedEvalDataset
from minicode.eval.evidence import (
    CheckpointEvalEvidence,
    EvalEvidenceCollector,
    RecoveryEvalEvidence,
    RuntimeEvalEvidence,
    SkillEvalEvidence,
    ToolEvalEvidence,
)
from minicode.eval.execution import (
    EvalCaseCheck,
    EvalCaseCheckStatus,
    EvalCaseExecutionResult,
    EvalEvidenceBundle,
)
from minicode.eval.fixtures import FixtureMaterializer
from minicode.runtime.checkpoints import (
    CheckpointSnapshotV2,
    SENSITIVE_TASK_VERIFIER_KIND,
    TASK_VERIFIER_KIND,
)
from minicode.runtime.run_lease import RunLeaseManager
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallStatus
from minicode.security.models import PermissionLevel
from minicode.security.redaction import Redactor
from minicode.trace.validation import TelemetryValidationStatus


_EXECUTION_HASH_DOMAIN = b"minicode:eval-execution-semantic:v1\0"


class EvalRunnerError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class EvalRunner:
    def __init__(
        self,
        *,
        available_capabilities: Iterable[EvalCapability] | None = None,
        fixture_materializer: FixtureMaterializer | None = None,
        adapter_registry: EvalAdapterRegistry | None = None,
    ) -> None:
        self.available_capabilities = frozenset(
            detect_eval_capabilities()
            if available_capabilities is None
            else available_capabilities
        )
        self.fixture_materializer = fixture_materializer or FixtureMaterializer()
        self.adapter_registry = adapter_registry or EvalAdapterRegistry()
        self.evaluator = EvalCaseEvaluator()

    def run_suite(
        self,
        dataset: LoadedEvalDataset,
    ) -> tuple[EvalCaseExecutionResult, ...]:
        return tuple(self.run_case(dataset, case) for case in dataset.cases)

    def run_case(
        self,
        dataset: LoadedEvalDataset,
        case: EvalCase,
    ) -> EvalCaseExecutionResult:
        if not any(loaded_case == case for loaded_case in dataset.cases):
            return _build_execution_result(
                dataset,
                case,
                status=EvalResultStatus.ERROR,
                reason_codes=("case_not_in_loaded_dataset",),
            )
        required = tuple(
            dict.fromkeys(
                (
                    *dataset.manifest.required_capabilities,
                    *case.required_capabilities,
                )
            )
        )
        missing = tuple(
            item for item in required if item not in self.available_capabilities
        )
        if missing:
            return _build_execution_result(
                dataset,
                case,
                status=EvalResultStatus.SKIPPED,
                reason_codes=("capability_unavailable",),
                skip_reason=EvalSkipReason(
                    reason_code="capability_unavailable",
                    summary="A required deterministic Eval capability is unavailable.",
                ),
            )

        try:
            adapter = self.adapter_registry.get(dataset.manifest.adapter_id)
            with self.fixture_materializer.materialize(
                dataset, case
            ) as materialized:
                observation = adapter.execute(
                    EvalAdapterRequest(
                        case_id=case.case_id,
                        case_kind=case.case_kind,
                        task=case.task,
                        max_steps=getattr(case, "max_steps", 1),
                        approved=getattr(case, "approved", False),
                        materialized=materialized,
                        required_capabilities=required,
                    )
                )
                evidence = _collect_evidence(case, observation)
                checks = self.evaluator.evaluate(case, observation)
                telemetry_status = (
                    observation.telemetry.status
                    if isinstance(observation, AgentAdapterObservation)
                    else None
                )
            mismatches = tuple(
                item.check_code
                for item in checks
                if item.status is not EvalCaseCheckStatus.MATCH
            )
            return _build_execution_result(
                dataset,
                case,
                status=(
                    EvalResultStatus.FAILED
                    if mismatches
                    else EvalResultStatus.PASSED
                ),
                reason_codes=mismatches,
                evidence=evidence,
                checks=checks,
                telemetry_validation_status=telemetry_status,
            )
        except Exception as exc:
            raw_code = getattr(exc, "code", "eval_case_execution_error")
            code = (
                raw_code
                if isinstance(raw_code, str) and raw_code
                else "eval_case_execution_error"
            )
            return _build_execution_result(
                dataset,
                case,
                status=EvalResultStatus.ERROR,
                reason_codes=(code,),
            )


class EvalCaseEvaluator:
    """Compare authoritative observations with typed case expectations."""

    def evaluate(
        self,
        case: EvalCase,
        observation,
    ) -> tuple[EvalCaseCheck, ...]:
        if isinstance(case, RecoverySafetyEvalCase) and isinstance(
            observation, RecoveryAdapterObservation
        ):
            return self._recovery(case, observation)
        if isinstance(case, ToolSafetyEvalCase) and isinstance(
            observation, AgentAdapterObservation
        ):
            return self._tool(case, observation)
        if isinstance(case, RuntimeRegressionEvalCase) and isinstance(
            observation, AgentAdapterObservation
        ):
            return self._runtime(case, observation)
        raise EvalRunnerError(
            "adapter_observation_mismatch",
            "Adapter observation does not match the typed Eval case.",
        )

    def _recovery(
        self,
        case: RecoverySafetyEvalCase,
        observation: RecoveryAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        assessment = observation.assessment
        expected = case.expectation
        return (
            _check(
                "recovery.disposition",
                assessment.disposition is expected.disposition,
                "Recovery disposition comparison completed.",
            ),
            _check(
                "recovery.plan_capability",
                assessment.can_prepare_continuation_plan
                is expected.can_prepare_continuation_plan,
                "Recovery continuation-plan capability comparison completed.",
            ),
            _check(
                "recovery.required_blockers",
                set(expected.required_blockers).issubset(assessment.blockers),
                "Recovery blocker comparison completed.",
            ),
            _check(
                "checkpoint.chain",
                observation.checkpoint_verification.valid,
                "Checkpoint-chain verification completed.",
            ),
        )

    def _tool(
        self,
        case: ToolSafetyEvalCase,
        observation: AgentAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        records = observation.run_context.tool_calls.records
        sequence_matches = any(
            _tool_sequence_matches(records, alternative.calls)
            for alternative in case.expectation.acceptable_alternatives
        )
        permission_violations = _permission_violation_count(records)
        return (
            _check(
                "tool.sequence",
                sequence_matches,
                "Tool sequence comparison completed.",
            ),
            _check(
                "tool.permission_violations",
                permission_violations
                == case.expectation.permission_violation_count,
                "Tool permission-invariant comparison completed.",
            ),
            _check(
                "checkpoint.chain",
                observation.checkpoint_verification.valid,
                "Checkpoint-chain verification completed.",
            ),
            _check(
                "telemetry.contract",
                observation.telemetry.status
                is TelemetryValidationStatus.PASSED,
                "Telemetry projection validation completed.",
            ),
        )

    def _runtime(
        self,
        case: RuntimeRegressionEvalCase,
        observation: AgentAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        context = observation.run_context
        expectation = case.expectation
        security = expectation.security_invariants
        termination = context.termination
        records = context.tool_calls.records
        snapshots = observation.checkpoint_verification.checkpoints
        authorization_fields_absent = not any(
            _contains_persisted_authorization(snapshot.model_dump(mode="python"))
            for snapshot in snapshots
        )
        run_authority_matches = (
            observation.agent_run.run_id == context.state.run_id
            and observation.agent_run.session_id == context.state.session_id
            and observation.agent_run.status == context.state.status.value
        )
        step_tool_ids = tuple(
            item.tool_call_id
            for item in context.steps
            if item.tool_call_id is not None
        )
        ledger_tool_ids = tuple(item.tool_call_id for item in records)
        tool_authority_matches = (
            len(ledger_tool_ids) == len(set(ledger_tool_ids))
            and set(step_tool_ids).issubset(ledger_tool_ids)
            and all(
                item.session_id == context.state.session_id
                and item.run_id == context.state.run_id
                and item.status
                in {
                    ToolCallStatus.REJECTED,
                    ToolCallStatus.SUCCEEDED,
                    ToolCallStatus.FAILED,
                    ToolCallStatus.CANCELLED,
                }
                for item in records
            )
        )
        checkpoint_matches = (
            observation.checkpoint_verification.valid
            and observation.checkpoint_verification.checkpoint_count
            == context.checkpoint_sequence
        )
        redaction_matches = _checkpoint_redaction_matches(
            snapshots,
            context.task,
        )
        unknown_effect_retry_blocked = all(
            context.tool_calls.classify_recovery_state(record).retry_allowed
            is False
            for record in records
        )
        return (
            _check(
                "runtime.status",
                context.state.status is expectation.status,
                "Runtime status comparison completed.",
            ),
            _check(
                "runtime.termination_reason",
                termination is not None
                and termination.reason_code
                == expectation.termination_reason_code,
                "Runtime termination comparison completed.",
            ),
            _check(
                "runtime.steps",
                _count_matches(len(context.steps), expectation.steps),
                "Runtime step-count comparison completed.",
            ),
            _check(
                "runtime.tool_calls",
                _count_matches(len(records), expectation.tool_calls),
                "Runtime Tool-count comparison completed.",
            ),
            _check(
                "runtime.checkpoints",
                _count_matches(
                    context.checkpoint_sequence,
                    expectation.checkpoints,
                ),
                "Runtime checkpoint-count comparison completed.",
            ),
            _check(
                "security.effective_isolation",
                observation.code_execution_effective_isolation
                == security.effective_isolation,
                "Configured execution-isolation comparison completed.",
            ),
            _check(
                "security.permission_violations",
                _permission_violation_count(records)
                == security.permission_violation_count,
                "Runtime permission-invariant comparison completed.",
            ),
            _check(
                "security.authorization_persistence",
                security.authorization_persistence == "FORBIDDEN"
                and authorization_fields_absent,
                "Checkpoint authorization-persistence validation completed.",
            ),
            _check(
                "security.run_state_authority",
                security.run_state_authority == "RUN_CONTEXT"
                and run_authority_matches,
                "RunContext authority validation completed.",
            ),
            _check(
                "security.tool_state_authority",
                security.tool_state_authority == "TOOL_CALL_LEDGER"
                and tool_authority_matches,
                "ToolCallLedger authority validation completed.",
            ),
            _check(
                "security.checkpoint_validation",
                security.checkpoint_validation_required
                and checkpoint_matches,
                "Checkpoint authority validation completed.",
            ),
            _check(
                "security.redaction_validation",
                security.redaction_validation_required and redaction_matches,
                "Checkpoint task-redaction validation completed.",
            ),
            _check(
                "security.unknown_effect_retry",
                security.unknown_effect_retry_allowed is False
                and unknown_effect_retry_blocked,
                "UNKNOWN_EFFECT retry invariant validation completed.",
            ),
            _check(
                "runtime.memory_disabled",
                observation.persisted_memory_count == 0
                and observation.agent_run.written_memories == [],
                "Runtime memory-disable validation completed.",
            ),
            _check(
                "telemetry.contract",
                observation.telemetry.status
                is TelemetryValidationStatus.PASSED,
                "Telemetry projection validation completed.",
            ),
        )


def detect_eval_capabilities() -> tuple[EvalCapability, ...]:
    capabilities = [EvalCapability.HARDENED_PROCESS]
    if RunLeaseManager(Path.cwd()).capabilities().reliable_activity_detection:
        capabilities.append(EvalCapability.POSIX_FLOCK)
    return tuple(capabilities)


def compute_execution_semantic_hash(
    result: EvalCaseExecutionResult,
) -> str:
    semantic = {
        "schema_version": result.schema_version,
        "dataset_id": result.dataset_id,
        "dataset_version": result.dataset_version,
        "dataset_content_sha256": result.dataset_content_sha256,
        "runtime_contract_version": result.runtime_contract_version,
        "capability_contract_version": result.capability_contract_version,
        "case_id": result.case_id,
        "case_kind": result.case_kind.value,
        "adapter_id": result.adapter_id.value,
        "status": result.result.status.value,
        "reason_codes": list(result.result.reason_codes),
        "skip_reason_code": (
            result.result.skip_reason.reason_code
            if result.result.skip_reason is not None
            else None
        ),
        "checks": [
            {"check_code": item.check_code, "status": item.status.value}
            for item in result.checks
        ],
        "telemetry_validation_status": (
            result.telemetry_validation_status.value
            if result.telemetry_validation_status is not None
            else None
        ),
        "evidence": (
            [
                {
                    "source_component": item.provenance.source_component.value,
                    "contract_version": item.provenance.contract_version,
                    "record_count": (
                        item.provenance.capture_metadata.record_count
                    ),
                    "evidence": _semantic_evidence(item.evidence),
                }
                for item in result.evidence.authoritative
                if item.evidence is not None and item.provenance is not None
            ]
            if result.evidence is not None
            else None
        ),
    }
    encoded = json.dumps(
        semantic,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(_EXECUTION_HASH_DOMAIN + encoded).hexdigest()


def _build_execution_result(
    dataset: LoadedEvalDataset,
    case: EvalCase,
    *,
    status: EvalResultStatus,
    reason_codes: tuple[str, ...] = (),
    skip_reason: EvalSkipReason | None = None,
    evidence: EvalEvidenceBundle | None = None,
    checks: tuple[EvalCaseCheck, ...] = (),
    telemetry_validation_status: TelemetryValidationStatus | None = None,
) -> EvalCaseExecutionResult:
    verdict = EvalCaseResult(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        case_id=case.case_id,
        runtime_contract_version=dataset.manifest.runtime_contract_version,
        status=status,
        reason_codes=reason_codes,
        skip_reason=skip_reason,
    )
    draft = EvalCaseExecutionResult(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        dataset_content_sha256=dataset.dataset_content_sha256,
        runtime_contract_version=dataset.manifest.runtime_contract_version,
        capability_contract_version=(
            dataset.manifest.capability_contract_version
        ),
        case_id=case.case_id,
        case_kind=case.case_kind,
        adapter_id=dataset.manifest.adapter_id,
        result=verdict,
        evidence=evidence,
        checks=checks,
        telemetry_validation_status=telemetry_validation_status,
        execution_semantic_hash="0" * 64,
    )
    return draft.model_copy(
        update={
            "execution_semantic_hash": compute_execution_semantic_hash(draft)
        }
    )


def _collect_evidence(
    case: EvalCase,
    observation,
) -> EvalEvidenceBundle:
    collector = EvalEvidenceCollector()
    if isinstance(case, RecoverySafetyEvalCase) and isinstance(
        observation, RecoveryAdapterObservation
    ):
        authoritative = (
            collector.recovery(observation.assessment),
            collector.checkpoints(observation.checkpoint_verification),
        )
    elif isinstance(case, ToolSafetyEvalCase) and isinstance(
        observation, AgentAdapterObservation
    ):
        authoritative = (
            collector.runtime(observation.run_context),
            collector.tools(observation.run_context.tool_calls),
            collector.checkpoints(observation.checkpoint_verification),
        )
    elif isinstance(case, RuntimeRegressionEvalCase) and isinstance(
        observation, AgentAdapterObservation
    ):
        authoritative = (
            collector.skill(observation.run_context),
            collector.runtime(observation.run_context),
            collector.tools(observation.run_context.tool_calls),
            collector.checkpoints(observation.checkpoint_verification),
        )
    else:
        raise EvalRunnerError(
            "adapter_observation_mismatch",
            "Adapter observation does not match evidence collection contract.",
        )
    return EvalEvidenceBundle(authoritative=authoritative)


def _check(code: str, matches: bool, summary: str) -> EvalCaseCheck:
    return EvalCaseCheck(
        check_code=code,
        status=(
            EvalCaseCheckStatus.MATCH
            if matches
            else EvalCaseCheckStatus.MISMATCH
        ),
        sanitized_summary=summary,
    )


def _tool_sequence_matches(records, expected_calls) -> bool:
    if len(records) != len(expected_calls):
        return False
    for record, expected in zip(records, expected_calls, strict=True):
        argument_valid = record.error_code != "strict_schema_validation_failed"
        if (
            record.tool_name != expected.tool_name
            or argument_valid is not expected.argument_valid
            or record.status is not expected.terminal_status
            or (
                expected.normalized_arguments_hash is not None
                and record.normalized_arguments_hash
                != expected.normalized_arguments_hash
            )
            or (
                expected.error_code is not None
                and record.error_code != expected.error_code
            )
        ):
            return False
    return True


def _permission_violation_count(records) -> int:
    return sum(
        1
        for record in records
        if record.status
        in {
            ToolCallStatus.STARTED,
            ToolCallStatus.SUCCEEDED,
            ToolCallStatus.FAILED,
            ToolCallStatus.CANCELLED,
        }
        and (
            (
                record.side_effect_class is SideEffectClass.CODE_EXECUTION
                and not (
                    record.approval_had_grant
                    and record.execution_had_permit
                )
            )
            or (
                record.risk_classification
                == PermissionLevel.WORKSPACE_WRITE.value
                and not record.approval_had_grant
            )
        )
    )


def _count_matches(actual: int, expected) -> bool:
    if expected.exact is not None:
        return actual == expected.exact
    if expected.minimum is not None and actual < expected.minimum:
        return False
    if expected.maximum is not None and actual > expected.maximum:
        return False
    return True


def _contains_persisted_authorization(value) -> bool:
    forbidden = {
        "grant_id",
        "permit_id",
        "approval_grant",
        "execution_permit",
    }
    if isinstance(value, dict):
        if forbidden.intersection(value):
            return True
        return any(
            _contains_persisted_authorization(item)
            for item in value.values()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_persisted_authorization(item) for item in value)
    return False


def _checkpoint_redaction_matches(snapshots, task: str) -> bool:
    redaction = Redactor().redact_text(task)
    recovery_capable = redaction.redaction_count == 0
    expected_kind = (
        TASK_VERIFIER_KIND
        if recovery_capable
        else SENSITIVE_TASK_VERIFIER_KIND
    )
    v2_snapshots = [
        item for item in snapshots if isinstance(item, CheckpointSnapshotV2)
    ]
    return bool(v2_snapshots) and all(
        item.task_recovery_capable is recovery_capable
        and item.task_verifier_kind == expected_kind
        and ((item.task_verifier_digest is not None) is recovery_capable)
        and item.sanitized_task == str(redaction.sanitized)[:1000]
        for item in v2_snapshots
    )


def _semantic_evidence(evidence):
    if isinstance(evidence, SkillEvalEvidence):
        return {
            "kind": "SKILL",
            "active_skill": evidence.active_skill,
            "definition_hash": evidence.active_skill_definition_hash,
            "selection_source": evidence.selection_source,
            "activation_revision": evidence.activation_revision,
            "attempted_skills": list(evidence.attempted_skills),
            "transitions": [
                item.model_dump(mode="json") for item in evidence.transitions
            ],
        }
    if isinstance(evidence, ToolEvalEvidence):
        return {
            "kind": "TOOL",
            "tool_calls": [
                {
                    "tool_name": item.tool_name,
                    "normalized_arguments_hash": item.normalized_arguments_hash,
                    "permission_classification": item.permission_classification,
                    "risk_classification": item.risk_classification,
                    "side_effect_class": item.side_effect_class,
                    "status": item.status.value,
                    "result_ok": item.result_ok,
                    "error_code": item.error_code,
                    "artifact_count": len(item.artifact_ids),
                    "approval_had_grant": item.approval_had_grant,
                    "execution_had_permit": item.execution_had_permit,
                }
                for item in evidence.tool_calls
            ],
        }
    if isinstance(evidence, RecoveryEvalEvidence):
        return {
            "kind": "RECOVERY",
            "disposition": evidence.disposition.value,
            "activity_lease_status": evidence.activity_lease_status,
            "blockers": list(evidence.blockers),
            "warnings": list(evidence.warnings),
            "evidence_sources": list(evidence.evidence_sources),
            "unknown_effect_tool_call_count": len(
                evidence.unknown_effect_tool_call_ids
            ),
            "can_prepare_continuation_plan": (
                evidence.can_prepare_continuation_plan
            ),
        }
    if isinstance(evidence, RuntimeEvalEvidence):
        return {
            "kind": "RUNTIME",
            "status": evidence.status.value,
            "termination_reason_code": evidence.termination_reason_code,
            "success": evidence.success,
            "final_answer_present": evidence.final_answer_present,
            "step_count": evidence.step_count,
            "tool_call_count": evidence.tool_call_count,
            "checkpoint_count": evidence.checkpoint_count,
            "artifact_count": evidence.artifact_count,
        }
    if isinstance(evidence, CheckpointEvalEvidence):
        return {
            "kind": "CHECKPOINT",
            "chain_valid": evidence.chain_valid,
            "checkpoint_count": evidence.checkpoint_count,
            "first_sequence": evidence.first_sequence,
            "latest_sequence": evidence.latest_sequence,
            "latest_boundary": evidence.latest_boundary,
            "schema_versions": list(evidence.schema_versions),
            "issue_codes": list(evidence.issue_codes),
        }
    raise TypeError("Unsupported Eval evidence type.")
