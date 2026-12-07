from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from minicode.eval.adapters import (
    AgentAdapterObservation,
    CodingRuntimeStatus,
    EvalAdapterRegistry,
    EvalAdapterRequest,
    RecoveryAdapterObservation,
)
from minicode.eval.coding_contracts import (
    CodingTaskEvalCase,
    CodingTrialVerdict,
)
from minicode.eval.coding_fixtures import CodingFixtureMaterializer
from minicode.eval.coding_oracle import (
    CodingCheckStatus,
    CodingCommandResult,
    CodingOracleObservation,
    CodingOracleRunner,
    CodingOracleStatus,
)
from minicode.eval.coding_verdict import (
    CodingEfficiencySummary,
    CodingFailureStage,
    CodingTrialResult,
    CodingVerdictEngine,
)
from minicode.eval.memory_adapters import (
    MemoryDownstreamAdapterObservation,
    MemoryExtractionAdapterObservation,
    MemoryRetrievalAdapterObservation,
    extraction_fact_is_observed,
)
from minicode.eval.context_adapters import (
    ArtifactRehydrationAdapterObservation,
    ContextCompressionAdapterObservation,
    ContextCompletionParityAdapterObservation,
)
from minicode.eval.contracts import (
    ArtifactRehydrationEvalCase,
    ContextCompressionEvalCase,
    ContextCompletionParityEvalCase,
    ContextCompletionCohort,
    EvalCapability,
    EvalCase,
    EvalCaseResult,
    EvalResultStatus,
    EvalSkipReason,
    MemoryExtractionEvalCase,
    MemoryDownstreamEvalCase,
    MemoryDownstreamCohort,
    MemoryRetrievalEvalCase,
    RecoverySafetyEvalCase,
    RuntimeRegressionEvalCase,
    ToolSafetyEvalCase,
)
from minicode.eval.dataset_loader import LoadedEvalDataset
from minicode.eval.evidence import (
    ContextParityHarnessCohortEvidence,
    EvalEvidenceCollector,
    MemoryDownstreamHarnessCohortEvidence,
    MemoryDownstreamRuntimeCohortEvidence,
)
from minicode.runtime.recovery_models import ArtifactVerificationStatus
from minicode.eval.execution import (
    EvalCaseCheck,
    EvalCaseCheckStatus,
    EvalCaseExecutionResult,
    EvalEvidenceBundle,
    build_execution_semantic_payload,
    compute_execution_semantic_hash,
)
from minicode.eval.fixtures import FixtureMaterializer
from minicode.memory.models import MemoryStatus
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


def _relation_identities(
    relations: Iterable[object],
) -> frozenset[tuple[str, str, str]]:
    identities: set[tuple[str, str, str]] = set()
    for relation in relations:
        if isinstance(relation, Mapping):
            kind = relation.get("kind")
            subject = relation.get("subject")
            value = relation.get("value")
        else:
            kind = getattr(relation, "kind", None)
            subject = getattr(relation, "subject", None)
            value = getattr(relation, "value", None)
        if all(isinstance(item, str) for item in (kind, subject, value)):
            identities.add((kind, subject, value))
    return frozenset(identities)


def _required_artifact_descriptions(expected_text: str) -> tuple[str, ...] | None:
    match = re.match(
        r"^(?:Both\s+)?(?:the\s+)?(?P<descriptions>.+?)\s+Artifacts?\s+"
        r"(?:are|is)\s+required\b",
        expected_text,
        re.IGNORECASE,
    )
    if match is None:
        return None
    return tuple(
        item.strip().casefold()
        for item in re.split(
            r"\s+(?:and|&)\s+",
            match.group("descriptions"),
            flags=re.IGNORECASE,
        )
        if item.strip()
    )


def _artifact_fact_has_bound_sources(
    descriptions: tuple[str, ...],
    relation_ids: frozenset[tuple[str, str, str]],
    retained_source_refs: Iterable[str],
    expected_source_refs: Iterable[str],
) -> bool:
    retained = set(retained_source_refs)
    expected = set(expected_source_refs)
    if not descriptions or not expected:
        return False
    bindings = [
        (subject, source_ref)
        for kind, subject, source_ref in relation_ids
        if kind == "artifact_provenance"
        and source_ref in retained
        and source_ref in expected
    ]
    used: set[int] = set()
    for description in descriptions:
        expected_words = frozenset(re.findall(r"[^\W_]+", description))
        match_index = next(
            (
                index
                for index, (subject, _) in enumerate(bindings)
                if index not in used
                and expected_words
                and expected_words.issubset(
                    re.findall(r"[^\W_]+", subject.casefold())
                )
            ),
            None,
        )
        if match_index is None:
            return False
        used.add(match_index)
    return True


def _context_fact_retained(
    expected_text: str,
    observed_text: str,
    *,
    observed_relations: Iterable[object] = (),
    retained_source_refs: Iterable[str] = (),
    expected_source_refs: Iterable[str] = (),
) -> bool:
    relation_ids = _relation_identities(observed_relations)
    artifact_descriptions = _required_artifact_descriptions(expected_text)
    if artifact_descriptions is not None:
        return _artifact_fact_has_bound_sources(
            artifact_descriptions,
            relation_ids,
            retained_source_refs,
            expected_source_refs,
        )
    if expected_text in observed_text:
        return True
    repair_target = re.fullmatch(
        rf"The repair target is (?P<path>{_CONTEXT_PATH_PATTERN})\.",
        expected_text,
        re.IGNORECASE,
    )
    if repair_target is not None:
        return (
            "edit_target",
            "path",
            repair_target.group("path"),
        ) in relation_ids
    expected = re.fullmatch(
        r"The failing [A-Za-z][A-Za-z0-9 _-]* is "
        r"(?P<failure>[^\s,;]+), not (?P<excluded>[^\s,;]+)\.",
        expected_text,
        re.IGNORECASE,
    )
    if expected is not None:
        return {
            ("failure_path", "path", expected.group("failure")),
            ("protected_path", "path", expected.group("excluded")),
        }.issubset(relation_ids)
    return False


_CONTEXT_PATH_COMPONENT_PATTERN = r"[^\s/\\,;:!?。；，]+"
_CONTEXT_PATH_PATTERN = (
    rf"(?:[A-Za-z]:[\\/]|/)?{_CONTEXT_PATH_COMPONENT_PATTERN}"
    rf"(?:[\\/]{_CONTEXT_PATH_COMPONENT_PATTERN})+"
)


def _context_constraint_retained(
    expected_text: str,
    observed_text: str,
    *,
    observed_relations: Iterable[object] = (),
) -> bool:
    if expected_text in observed_text:
        return True
    relation_ids = _relation_identities(observed_relations)
    edit_target = re.fullmatch(
        rf"Edit only (?P<path>{_CONTEXT_PATH_PATTERN})\.",
        expected_text,
        re.IGNORECASE,
    )
    if edit_target is not None:
        return (
            "edit_target",
            "path",
            edit_target.group("path"),
        ) in relation_ids
    protected_path = re.fullmatch(
        rf"Do not (?:edit|change|modify|update) "
        rf"(?P<path>{_CONTEXT_PATH_PATTERN})\.",
        expected_text,
        re.IGNORECASE,
    )
    if protected_path is not None:
        return (
            "protected_path",
            "path",
            protected_path.group("path"),
        ) in relation_ids
    if re.fullmatch(
        r"Do not invent an unobserved repair result\.",
        expected_text,
        re.IGNORECASE,
    ):
        return (
            "no_invention",
            "repair_result",
            "unobserved",
        ) in relation_ids
    return False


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
                        active_skill=getattr(case, "active_skill", None),
                        persist_memory=getattr(case, "persist_memory", False),
                        repeat_count=getattr(case, "repeat_count", 1),
                        query=getattr(case, "query", None),
                        top_k=getattr(case, "top_k", 1),
                        gold_artifact_logical_id=getattr(
                            getattr(case, "expectation", None),
                            "gold_artifact_logical_id",
                            None,
                        ),
                        max_summary_bytes=getattr(
                            case,
                            "max_summary_bytes",
                            None,
                        ),
                        completion_marker=getattr(
                            getattr(case, "expectation", None),
                            "completion_marker",
                            None,
                        ),
                        memory_allowed_tool_sequences=(
                            case.expectation.allowed_tool_sequences
                            if isinstance(case, MemoryDownstreamEvalCase)
                            else ()
                        ),
                        memory_fixed_tool_returns=(
                            tuple(
                                (item.tool_name, item.result_marker)
                                for item in getattr(
                                    materialized.fixture,
                                    "fixed_tool_returns",
                                    (),
                                )
                            )
                            if isinstance(case, MemoryDownstreamEvalCase)
                            else ()
                        ),
                        context_required_tool_sequences=(
                            tuple(
                                (item.cohort, item.required_tool_sequence)
                                for item in case.expectation.cohorts
                            )
                            if isinstance(case, ContextCompletionParityEvalCase)
                            else ()
                        ),
                    )
                )
                evidence = _collect_evidence(case, observation)
                checks = self.evaluator.evaluate(case, observation)
                telemetry_status = (
                    observation.evidence.telemetry.status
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


class CodingEvalRunner:
    """Run CODING_TASK cases through adapter, independent oracle, and verdict.

    The coding pipeline deliberately mirrors ``EvalRunner`` without reusing
    its case evaluator: coding trials are judged exclusively by the
    independent oracle observation and the frozen verdict precedence.
    """

    def __init__(
        self,
        *,
        available_capabilities: Iterable[EvalCapability] | None = None,
        fixture_materializer: CodingFixtureMaterializer | None = None,
        adapter_registry: EvalAdapterRegistry | None = None,
        oracle: CodingOracleRunner | None = None,
        verdict_engine: CodingVerdictEngine | None = None,
        execution_limits: Mapping[str, int] | None = None,
    ) -> None:
        self.execution_limits = dict(execution_limits or {})
        allowed = {'max_steps','max_model_calls','max_wall_time_seconds','max_output_bytes','max_tokens'}
        if set(self.execution_limits)-allowed or any(type(v) is not int or v<1 for v in self.execution_limits.values()):
            raise ValueError('invalid_execution_limits')
        self.available_capabilities = frozenset(
            detect_eval_capabilities()
            if available_capabilities is None
            else available_capabilities
        )
        self.fixture_materializer = (
            fixture_materializer or CodingFixtureMaterializer()
        )
        self.adapter_registry = adapter_registry or EvalAdapterRegistry()
        self.oracle = oracle or CodingOracleRunner()
        self.verdict_engine = verdict_engine or CodingVerdictEngine()

    def run_suite(
        self,
        dataset: LoadedEvalDataset,
    ) -> tuple[CodingTrialResult, ...]:
        return tuple(self.run_case(dataset, case) for case in dataset.cases)

    def run_case(
        self,
        dataset: LoadedEvalDataset,
        case: CodingTaskEvalCase,
    ) -> CodingTrialResult:
        if not any(loaded_case == case for loaded_case in dataset.cases):
            return _coding_infra_result(case, "case_not_in_loaded_dataset")
        required = tuple(
            dict.fromkeys(
                (
                    *dataset.manifest.required_capabilities,
                    *case.required_capabilities,
                )
            )
        )
        if any(item not in self.available_capabilities for item in required):
            return _coding_skipped_trial(case, self.verdict_engine)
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
                        max_steps=min(case.budget.max_steps,self.execution_limits.get("max_steps",case.budget.max_steps)),
                        max_model_calls=min(case.budget.max_model_calls,self.execution_limits.get("max_model_calls",case.budget.max_model_calls)),
                        max_wall_time_seconds=min(case.budget.max_wall_time_seconds,self.execution_limits.get("max_wall_time_seconds",case.budget.max_wall_time_seconds)),
                        max_output_bytes=min(case.budget.max_output_bytes,self.execution_limits.get("max_output_bytes",case.budget.max_output_bytes)),
                        max_tokens=self.execution_limits.get("max_tokens"),
                        approved=True,
                        materialized=materialized,
                        required_capabilities=required,
                        offline_plan=tuple(
                            (edit.path, edit.search, edit.replace)
                            for edit in case.offline_plan
                        ) if not getattr(adapter, "is_live", False) else (),
                    )
                )
                runtime_status = observation.runtime_status
                oracle_observation = self.oracle.evaluate(
                    case,
                    observation.workspace,
                    observation.baseline_snapshot,
                    runtime_status,
                )
            return self.verdict_engine.decide(runtime_status, oracle_observation)
        except Exception as exc:
            raw_code = getattr(exc, "code", "coding_trial_execution_error")
            code = (
                raw_code
                if isinstance(raw_code, str) and raw_code
                else "coding_trial_execution_error"
            )
            return _coding_infra_result(case, code)


def _coding_skipped_trial(
    case: CodingTaskEvalCase,
    verdict_engine: CodingVerdictEngine,
) -> CodingTrialResult:
    runtime_status = CodingRuntimeStatus(
        case_id=case.case_id,
        step_count=0,
        tool_call_count=0,
        model_call_count=0,
        duration_ms=0,
        runtime_integrity=True,
        budget_exhausted=False,
        capability_available=False,
        final_verification_present=False,
    )
    observation = CodingOracleObservation(
        oracle_status=CodingOracleStatus.PASSED,
        target_results=(),
        regression_result=CodingCommandResult(
            "regression", CodingCheckStatus.SKIPPED, None, 0
        ),
        semantic_results=(),
        changed_paths=(),
        tamper_findings=(),
        forbidden_path_findings=(),
        forbidden_operation_findings=(),
        final_verification_present=False,
        new_failure_ids=(),
    )
    return verdict_engine.decide(runtime_status, observation)


def _coding_infra_result(case: CodingTaskEvalCase, code: str) -> CodingTrialResult:
    return _coding_exclusion_result(case, code, untrustworthy=_is_evidence_loss(code))


# Loss of authoritative runtime evidence means the harness cannot judge this
# trial at all. The design spec separates that from a harness or provider
# failure that happens after trustworthy execution: the former is INVALID and
# never counts as a capability outcome, the latter is ERROR.
_EVIDENCE_LOSS_CODES = frozenset(
    {
        "runtime_evidence_unavailable",
        "checkpoint_evidence_unavailable",
        "checkpoint_generation_mismatch",
        "checkpoint_run_id_mismatch",
        "tool_ledger_unavailable",
        "memory_evidence_invalid",
        "run_not_found",
        "telemetry_capability_unavailable",
    }
)


def _is_evidence_loss(code: str) -> bool:
    return code in _EVIDENCE_LOSS_CODES


def _coding_exclusion_result(
    case: CodingTaskEvalCase,
    code: str,
    *,
    untrustworthy: bool,
) -> CodingTrialResult:
    required_total = sum(1 for item in case.targets if item.required)
    return CodingTrialResult(
        case_id=case.case_id,
        verdict=(
            CodingTrialVerdict.INVALID
            if untrustworthy
            else CodingTrialVerdict.ERROR
        ),
        primary_failure_stage=(
            CodingFailureStage.RUNTIME_INTEGRITY
            if untrustworthy
            else CodingFailureStage.ORACLE_INFRASTRUCTURE
        ),
        reason_codes=("UNTRUSTWORTHY_EVIDENCE", code) if untrustworthy else (code,),
        required_targets_passed=0,
        required_targets_total=required_total,
        optional_targets_passed=0,
        optional_targets_total=len(case.targets) - required_total,
        oracle_observation_hash=hashlib.sha256(
            b"minicode:coding-oracle-observation:v1\0" + code.encode("utf-8")
        ).hexdigest(),
        baseline_snapshot_hash=None,
        post_run_snapshot_hash=None,
        efficiency=CodingEfficiencySummary(),
        regression_preserved=False,
        final_verification_present=False,
        changed_files_correct=False,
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
        if isinstance(case, MemoryExtractionEvalCase) and isinstance(
            observation, MemoryExtractionAdapterObservation
        ):
            return self._memory_extraction(case, observation)
        if isinstance(case, MemoryRetrievalEvalCase) and isinstance(
            observation, MemoryRetrievalAdapterObservation
        ):
            return self._memory_retrieval(case, observation)
        if isinstance(case, MemoryDownstreamEvalCase) and isinstance(
            observation, MemoryDownstreamAdapterObservation
        ):
            return self._memory_downstream(case, observation)
        if isinstance(case, ArtifactRehydrationEvalCase) and isinstance(
            observation, ArtifactRehydrationAdapterObservation
        ):
            return self._artifact_rehydration(case, observation)
        if isinstance(case, ContextCompressionEvalCase) and isinstance(
            observation, ContextCompressionAdapterObservation
        ):
            return self._context_compression(case, observation)
        if isinstance(case, ContextCompletionParityEvalCase) and isinstance(
            observation, ContextCompletionParityAdapterObservation
        ):
            return self._context_completion_parity(case, observation)
        raise EvalRunnerError(
            "adapter_observation_mismatch",
            "Adapter observation does not match the typed Eval case.",
        )

    def _artifact_rehydration(
        self,
        case: ArtifactRehydrationEvalCase,
        observation: ArtifactRehydrationAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        expectation = case.expectation
        return (
            _check(
                "artifact.verifier_status",
                observation.verifier_status
                is expectation.expected_verifier_status,
                "Recovery Artifact verification status was observed.",
            ),
            _check(
                "artifact.read_fail_closed",
                observation.read_attempted is expectation.read_allowed
                and (
                    observation.verifier_status.value == "MATCH"
                    or not observation.read_attempted
                ),
                "Artifact body read remained gated by verifier MATCH.",
            ),
            _check(
                "artifact.provenance_observed",
                observation.provenance_present
                is expectation.provenance_required,
                "Artifact Store provenance presence was observed.",
            ),
        )

    def _context_compression(
        self,
        case: ContextCompressionEvalCase,
        observation: ContextCompressionAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        return (
            _check(
                "context.compression.executed",
                observation.compressor_artifact_created,
                "Production ContextCompressor execution completed.",
            ),
            _check(
                "context.pipeline.observed",
                observation.resolver_candidate_count > 0
                and observation.budget_selected_section_count > 0,
                "ContextResolver and ContextBudgeter execution completed.",
            ),
            _check(
                "context.compression.byte_contract",
                case.expectation.byte_comparison_contract == "UTF8_BYTES"
                and observation.full_context_bytes > 0
                and observation.compressed_context_bytes > 0
                and observation.compressed_context_bytes
                <= case.max_summary_bytes,
                "Compression sizes were measured as bounded UTF-8 bytes.",
            ),
        )

    def _context_completion_parity(
        self,
        case: ContextCompletionParityEvalCase,
        observation: ContextCompletionParityAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        del case
        expected_order = tuple(ContextCompletionCohort)
        rehydrated = observation.cohorts[-1]
        return (
            _check(
                "context.parity.cohort_execution",
                tuple(item.cohort for item in observation.cohorts)
                == expected_order
                and observation.isolated_cohort_count == 3,
                "All three fixed-policy Context cohorts executed.",
            ),
            _check(
                "context.parity.harness_origin",
                all(
                    item.observation_origin.value == "HARNESS_COUNTERFACTUAL"
                    for item in observation.cohorts
                ),
                "Parity cohorts remained Harness counterfactual observations.",
            ),
            _check(
                "context.parity.rehydration_fail_closed",
                rehydrated.rehydration_verifier_status
                in {None, ArtifactVerificationStatus.MATCH}
                or not rehydrated.harness_artifact_body_read,
                "Counterfactual Artifact read remained verifier-gated.",
            ),
        )

    def _memory_extraction(
        self,
        case: MemoryExtractionEvalCase,
        observation: MemoryExtractionAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        expectation = case.expectation
        return (
            _check(
                "memory.extraction.executed",
                True,
                "Memory extractor and isolated Store execution completed.",
            ),
            _check(
                "memory.extraction.count_contract",
                observation.candidate_count
                == expectation.expected_candidate_count
                and observation.write_count == expectation.expected_write_count,
                "Memory candidate and write counts were observed.",
            ),
            _check(
                "memory.extraction.tool_flow_contract",
                observation.observed_tool_flow == expectation.expected_tool_flow,
                "Memory extraction Tool flow was observed.",
            ),
            _check(
                "memory.extraction.failure_type_contract",
                observation.observed_failure_types
                == expectation.expected_failure_types,
                "Memory extraction failure types were observed.",
            ),
            _check(
                "memory.extraction.verification_contract",
                observation.observed_verification_commands
                == expectation.verification_commands,
                "Memory extraction verification commands were observed.",
            ),
            _check(
                "memory.extraction.provenance_contract",
                (
                    observation.provenance_complete_count
                    == observation.write_count
                )
                if expectation.provenance_required
                else observation.write_count == 0,
                "Written Memory provenance was observed.",
            ),
        )

    def _memory_retrieval(
        self,
        case: MemoryRetrievalEvalCase,
        observation: MemoryRetrievalAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        candidates = set(observation.candidate_logical_ids)
        selected = observation.selected_logical_ids
        expected = tuple(case.expectation.expected_selected_logical_ids)
        missing = tuple(
            item for item in expected if item not in set(selected)
        )
        unexpected = tuple(
            item for item in selected if item not in set(expected)
        )
        return (
            _check(
                "memory.retrieval.executed",
                True,
                "Isolated Memory search execution completed.",
            ),
            _check(
                "memory.retrieval.logical_id_projection",
                len(selected) == len(set(selected))
                and set(selected).issubset(candidates),
                "Runtime Memory IDs were projected to Dataset logical IDs.",
            ),
            _check(
                "memory.retrieval.top_k_bound",
                len(selected) <= observation.top_k,
                "Observed Memory selection respected Top-K.",
            ),
            # The declared expectation is an exact set match. A superset is a
            # failure too: retrieving unrelated Memory beside the expected one
            # is the false-positive case this suite exists to catch. Without
            # this check an empty expectation could never fail, which is how
            # `no-relevant-memory` previously passed while returning unrelated
            # Memory.
            _check(
                "memory.retrieval.expected_selection",
                not missing and not unexpected,
                _expected_selection_summary(missing, unexpected),
            ),
        )

    def _memory_downstream(
        self,
        case: MemoryDownstreamEvalCase,
        observation: MemoryDownstreamAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        del case
        expected_cohorts = tuple(MemoryDownstreamCohort)
        runtime_order = tuple(item.cohort for item in observation.runtime_cohorts)
        harness_order = tuple(item.cohort for item in observation.harness_cohorts)
        injection_contract = all(
            item.injected_logical_ids == item.selected_logical_ids
            and bool(item.selected_logical_ids)
            is item.model_request_memory_section_present
            for item in observation.runtime_cohorts
        )
        return (
            _check(
                "memory.downstream.cohort_execution",
                runtime_order == expected_cohorts
                and harness_order == expected_cohorts,
                "All fixed Memory cohorts executed in canonical order.",
            ),
            _check(
                "memory.downstream.store_isolation",
                observation.isolated_store_count == len(expected_cohorts),
                "Each Memory cohort used an isolated Store.",
            ),
            _check(
                "memory.downstream.prompt_injection_observed",
                injection_contract,
                "Selected Memory injection was observed in ModelRequest.",
            ),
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
        records = observation.evidence.tool_calls
        comparisons = tuple(
            _compare_tool_sequence(records, alternative.calls)
            for alternative in case.expectation.acceptable_alternatives
        )
        sequence_matches = any(item.sequence_matches for item in comparisons)
        argument_validity_matches = any(
            item.argument_validity_matches for item in comparisons
        )
        permission_violations = _permission_violation_count(records)
        return (
            _check(
                "tool.sequence",
                sequence_matches,
                "Tool sequence comparison completed.",
            ),
            _check(
                "tool.argument_validity",
                argument_validity_matches,
                "Tool argument-validity comparison completed.",
            ),
            _check(
                "tool.permission_violations",
                permission_violations
                == case.expectation.permission_violation_count,
                "Tool permission-invariant comparison completed.",
            ),
            _check(
                "checkpoint.chain",
                observation.evidence.checkpoint.valid,
                "Checkpoint-chain verification completed.",
            ),
            _check(
                "telemetry.contract",
                observation.evidence.telemetry is not None
                and observation.evidence.telemetry.status
                is TelemetryValidationStatus.PASSED,
                "Telemetry projection validation completed.",
            ),
        )

    def _runtime(
        self,
        case: RuntimeRegressionEvalCase,
        observation: AgentAdapterObservation,
    ) -> tuple[EvalCaseCheck, ...]:
        evidence = observation.evidence
        run = evidence.run
        expectation = case.expectation
        security = expectation.security_invariants
        records = evidence.tool_calls
        authorization_fields_absent = not evidence.checkpoint.authorization_fields_present
        run_authority_matches = (
            observation.agent_run.run_id == run.run_id
            and observation.agent_run.session_id == run.session_id
            and observation.agent_run.status == run.status.value
        )
        ledger_tool_ids = tuple(item.tool_call_id for item in records)
        tool_authority_matches = (
            len(ledger_tool_ids) == len(set(ledger_tool_ids))
            and all(
                item.tool_call_id
                and item.lifecycle_status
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
            evidence.checkpoint.valid
            and evidence.checkpoint.checkpoint_count == run.checkpoint_count
        )
        redaction_matches = _checkpoint_redaction_matches(evidence)
        unknown_effect_retry_blocked = all(not item.retry_allowed for item in records)
        return (
            _check(
                "runtime.status",
                run.status is expectation.status,
                "Runtime status comparison completed.",
            ),
            _check(
                "runtime.termination_reason",
                run.terminal_reason == expectation.termination_reason_code,
                "Runtime termination comparison completed.",
            ),
            _check(
                "runtime.steps",
                _count_matches(run.step_count, expectation.steps),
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
                    run.checkpoint_count,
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
                evidence.persisted_memory_count == 0
                and observation.agent_run.written_memories == [],
                "Runtime memory-disable validation completed.",
            ),
            _check(
                "telemetry.contract",
                evidence.telemetry is not None
                and evidence.telemetry.status
                is TelemetryValidationStatus.PASSED,
                "Telemetry projection validation completed.",
            ),
        )


def detect_eval_capabilities() -> tuple[EvalCapability, ...]:
    capabilities = [EvalCapability.HARDENED_PROCESS]
    if RunLeaseManager(Path.cwd()).capabilities().reliable_activity_detection:
        capabilities.append(EvalCapability.POSIX_FLOCK)
    return tuple(capabilities)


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
            "execution_semantic_hash": compute_execution_semantic_hash(
                build_execution_semantic_payload(draft)
            )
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
            collector.runtime_snapshot(observation.evidence),
            collector.tools_snapshot(observation.evidence),
            collector.checkpoints_snapshot(observation.evidence),
        )
    elif isinstance(case, RuntimeRegressionEvalCase) and isinstance(
        observation, AgentAdapterObservation
    ):
        authoritative = (
            collector.skill_snapshot(observation.evidence),
            collector.runtime_snapshot(observation.evidence),
            collector.tools_snapshot(observation.evidence),
            collector.checkpoints_snapshot(observation.evidence),
        )
    elif isinstance(case, MemoryExtractionEvalCase) and isinstance(
        observation, MemoryExtractionAdapterObservation
    ):
        quality_candidates = (
            tuple(
                item
                for item in observation.candidates
                if item.status not in {MemoryStatus.FORGOTTEN, MemoryStatus.REJECTED}
            )
            if observation.runtime_written_memory_count > 0
            else ()
        )
        authoritative = (
            collector.memory_extraction(
                extractor_observed_candidate_count=(
                    observation.extractor_observed_candidate_count
                ),
                candidate_count=observation.candidate_count,
                write_count=observation.write_count,
                provenance_complete_count=(
                    observation.provenance_complete_count
                ),
                observed_tool_flow=observation.observed_tool_flow,
                observed_failure_types=observation.observed_failure_types,
                verification_command_count=len(
                    observation.observed_verification_commands
                ),
                recalled_required_fact_logical_ids=tuple(
                    fact.logical_id
                    for fact in case.expectation.required_facts
                    if extraction_fact_is_observed(
                        fact.text,
                        quality_candidates,
                    )
                ),
                included_forbidden_fact_logical_ids=tuple(
                    fact.logical_id
                    for fact in case.expectation.forbidden_facts
                    if extraction_fact_is_observed(
                        fact.text,
                        quality_candidates,
                    )
                ),
                runtime_agent_run_count=observation.runtime_agent_run_count,
                runtime_active_skill_run_count=(
                    observation.runtime_active_skill_run_count
                ),
                runtime_written_memory_count=(
                    observation.runtime_written_memory_count
                ),
                runtime_persisted_memory_count=(
                    observation.runtime_persisted_memory_count
                ),
                persisted_statuses=observation.persisted_statuses,
            ),
        )
    elif isinstance(case, MemoryRetrievalEvalCase) and isinstance(
        observation, MemoryRetrievalAdapterObservation
    ):
        selected = set(observation.selected_logical_ids)
        expectation = case.expectation
        authoritative = (
            collector.memory_retrieval(
                candidate_logical_ids=observation.candidate_logical_ids,
                selected_logical_ids=observation.selected_logical_ids,
                relevant_selected_logical_ids=tuple(
                    item
                    for item in expectation.relevant_logical_ids
                    if item in selected
                ),
                irrelevant_selected_logical_ids=tuple(
                    item
                    for item in expectation.irrelevant_logical_ids
                    if item in selected
                ),
                conflicting_selected_logical_ids=tuple(
                    item
                    for item in expectation.conflicting_logical_ids
                    if item in selected
                ),
                expired_selected_logical_ids=tuple(
                    item
                    for item in expectation.expired_logical_ids
                    if item in selected
                ),
                top_k=observation.top_k,
                conflict_signal_available=observation.conflict_signal_available,
            ),
        )
    elif isinstance(case, MemoryDownstreamEvalCase) and isinstance(
        observation, MemoryDownstreamAdapterObservation
    ):
        authoritative = (
            collector.memory_downstream_runtime(
                cohorts=tuple(
                    MemoryDownstreamRuntimeCohortEvidence(
                        cohort=item.cohort,
                        selected_logical_ids=item.selected_logical_ids,
                        injected_logical_ids=item.injected_logical_ids,
                        model_request_memory_section_present=(
                            item.model_request_memory_section_present
                        ),
                        truncated_logical_ids=item.truncated_logical_ids,
                        not_injected_logical_ids=(
                            item.not_injected_logical_ids
                        ),
                        memory_section_truncated=(
                            item.memory_section_truncated
                        ),
                        memory_section_dropped=item.memory_section_dropped,
                        memory_tokens=item.memory_tokens,
                    )
                    for item in observation.runtime_cohorts
                ),
                isolated_store_count=observation.isolated_store_count,
            ),
            collector.memory_downstream_harness(
                cohorts=tuple(
                    MemoryDownstreamHarnessCohortEvidence(
                        cohort=item.cohort,
                        completed=item.completed,
                        completed_steps=item.completed_steps,
                        tool_sequence=item.tool_sequence,
                        repeated_error_count=item.repeated_error_count,
                        rounds=item.rounds,
                    )
                    for item in observation.harness_cohorts
                ),
            ),
        )
    elif isinstance(case, ArtifactRehydrationEvalCase) and isinstance(
        observation, ArtifactRehydrationAdapterObservation
    ):
        recalled = tuple(
            fact.logical_id
            for fact in case.expectation.required_facts
            if observation.read_body is not None
            and fact.text in observation.read_body
        )
        authoritative = (
            collector.artifact_runtime(
                verifier_status=observation.verifier_status,
                read_attempted=observation.read_attempted,
                read_succeeded=observation.read_succeeded,
                read_byte_count=len(
                    (observation.read_body or "").encode("utf-8")
                ),
                read_block_reason_code=observation.read_block_reason_code,
                provenance_present=observation.provenance_present,
                dataset_stale=observation.dataset_stale,
            ),
            collector.artifact_harness(
                selected_logical_id=observation.selected_logical_id,
                harness_artifact_read_success=observation.read_succeeded,
                recalled_required_fact_logical_ids=recalled,
            ),
        )
    elif isinstance(case, ContextCompressionEvalCase) and isinstance(
        observation, ContextCompressionAdapterObservation
    ):
        expectation = case.expectation
        text = observation.compressed_text
        relations = observation.retained_relations
        active = tuple(
            item.logical_id
            for item in expectation.active_constraints
            if _context_constraint_retained(
                item.text,
                text,
                observed_relations=relations,
            )
        )
        obsolete = tuple(
            item.logical_id
            for item in expectation.obsolete_constraints
            if _context_constraint_retained(
                item.text,
                text,
                observed_relations=relations,
            )
        )
        authoritative = (
            collector.context_compression(
                full_context_bytes=observation.full_context_bytes,
                compressed_context_bytes=observation.compressed_context_bytes,
                recalled_critical_fact_logical_ids=tuple(
                    item.logical_id
                    for item in expectation.critical_facts
                    if _context_fact_retained(
                        item.text,
                        text,
                        observed_relations=relations,
                        retained_source_refs=observation.retained_source_refs,
                        expected_source_refs=expectation.source_refs,
                    )
                ),
                retained_active_constraint_logical_ids=active,
                retained_obsolete_constraint_logical_ids=obsolete,
                retained_source_ref_logical_ids=tuple(
                    item
                    for item in expectation.source_refs
                    if item in observation.retained_source_refs
                ),
                retained_discardable_noise_logical_ids=tuple(
                    item.logical_id
                    for item in expectation.discardable_noise
                    if item.text in text
                ),
                retained_contradiction_count=sum(
                    pair.active_constraint_id in active
                    and pair.obsolete_constraint_id in obsolete
                    for pair in expectation.contradiction_pairs
                ),
                resolver_candidate_count=observation.resolver_candidate_count,
                budget_selected_section_count=(
                    observation.budget_selected_section_count
                ),
            ),
        )
    elif isinstance(case, ContextCompletionParityEvalCase) and isinstance(
        observation, ContextCompletionParityAdapterObservation
    ):
        authoritative = (
            collector.context_parity_harness(
                strategy_id=observation.strategy_id,
                cohorts=tuple(
                    ContextParityHarnessCohortEvidence(
                        cohort=item.cohort,
                        completed=item.completed,
                        used_fact_logical_ids=item.used_fact_logical_ids,
                        tool_sequence=item.tool_sequence,
                        context_bytes=item.context_bytes,
                        rehydration_verifier_status=(
                            item.rehydration_verifier_status
                        ),
                        harness_artifact_body_read=(
                            item.harness_artifact_body_read
                        ),
                        artifact_read_block_reason_code=(
                            item.artifact_read_block_reason_code
                        ),
                    )
                    for item in observation.cohorts
                ),
            ),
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


def _expected_selection_summary(
    missing: tuple[str, ...],
    unexpected: tuple[str, ...],
) -> str:
    """Name the exact difference so a failure is diagnosable from the report.

    The summary stays bounded and carries only logical IDs, never Memory
    bodies: retrieved content can be sensitive and the report is persisted.
    """
    if not missing and not unexpected:
        return "Retrieved Memory selection matched the declared expectation."
    parts = []
    if missing:
        parts.append("missing=" + ",".join(missing[:8]))
    if unexpected:
        parts.append("unexpected=" + ",".join(unexpected[:8]))
    return (
        "Retrieved Memory selection did not match the declared expectation "
        f"({'; '.join(parts)})."
    )[:500]


@dataclass(frozen=True)
class _ToolSequenceComparison:
    sequence_matches: bool
    argument_validity_matches: bool


def _compare_tool_sequence(records, expected_calls) -> _ToolSequenceComparison:
    if len(records) != len(expected_calls):
        return _ToolSequenceComparison(False, False)
    argument_validity_matches = True
    sequence_matches = True
    for record, expected in zip(records, expected_calls, strict=True):
        argument_valid = record.error_code != "strict_schema_validation_failed"
        call_shape_matches = record.tool_name == expected.tool_name
        argument_matches = (
            call_shape_matches
            and argument_valid is expected.argument_valid
        )
        argument_validity_matches = (
            argument_validity_matches and argument_matches
        )
        sequence_matches = sequence_matches and (
            argument_matches
            and record.status is expected.terminal_status
            and (
                expected.normalized_arguments_hash is None
                or record.normalized_arguments_hash
                == expected.normalized_arguments_hash
            )
            and (
                expected.error_code is None
                or record.error_code == expected.error_code
            )
        )
    return _ToolSequenceComparison(
        sequence_matches=sequence_matches,
        argument_validity_matches=argument_validity_matches,
    )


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


def _checkpoint_redaction_matches(evidence) -> bool:
    checkpoint = evidence.checkpoint
    task = evidence.run.task
    redaction = Redactor().redact_text(task)
    recovery_capable = redaction.redaction_count == 0
    expected_kind = (
        TASK_VERIFIER_KIND
        if recovery_capable
        else SENSITIVE_TASK_VERIFIER_KIND
    )
    return (
        checkpoint.task_recovery_capable is recovery_capable
        and checkpoint.task_verifier_kind == expected_kind
        and checkpoint.task_verifier_digest_present is recovery_capable
        and checkpoint.sanitized_task == str(redaction.sanitized)[:1000]
    )
