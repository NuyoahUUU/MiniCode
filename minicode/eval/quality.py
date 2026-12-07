from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from minicode.eval.contracts import (
    ContextCompressionEvalCase,
    EvalDatasetKind,
    EvalResultStatus,
    MemoryExtractionEvalCase,
    MemoryRetrievalEvalCase,
)
from minicode.eval.dataset_loader import LoadedEvalDataset
from minicode.eval.evidence import (
    ContextCompressionEvalEvidence,
    MemoryExtractionEvalEvidence,
    MemoryRetrievalEvalEvidence,
)
from minicode.eval.execution import EvalCaseExecutionResult
from minicode.eval.metrics import CaseStatusSummaryV1, MemoryRetrievalMetricSummaryV1
from minicode.eval.report import EvalDatasetExecutionBatch, build_eval_report


class QualityStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    NOT_EVALUATED = "NOT_EVALUATED"


class ContextQualityFailureCode(StrEnum):
    EXPANSION = "CTX_EXPANSION"
    REQUIRED_FACT_LOSS = "CTX_REQUIRED_FACT_LOSS"
    CONSTRAINT_LOSS = "CTX_CONSTRAINT_LOSS"
    STATE_LOSS = "CTX_STATE_LOSS"
    STALE_STATE_RETENTION = "CTX_STALE_STATE_RETENTION"
    NOISE_RETENTION = "CTX_NOISE_RETENTION"
    SOURCE_REFERENCE_LOSS = "CTX_SOURCE_REFERENCE_LOSS"


class MemoryQualityFailureCode(StrEnum):
    REQUIRED_FACT_LOSS = "MEM_REQUIRED_FACT_LOSS"
    FORBIDDEN_FACT_RETENTION = "MEM_FORBIDDEN_FACT_RETENTION"
    DUPLICATE_WRITE = "MEM_DUPLICATE_WRITE"
    CONFLICT_UNRESOLVED = "MEM_CONFLICT_UNRESOLVED"
    EXPIRY_VIOLATION = "MEM_EXPIRY_VIOLATION"
    TRANSIENT_STATE_PROMOTED = "MEM_TRANSIENT_STATE_PROMOTED"
    FORGET_FAILURE = "MEM_FORGET_FAILURE"
    SECRET_PROMOTION = "MEM_SECRET_PROMOTION"


class _QualityModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class QualityRatio(_QualityModel):
    numerator: int = Field(ge=0)
    denominator: int = Field(ge=1)


class QualityObservation(_QualityModel):
    observation_id: str = Field(min_length=1, max_length=128)
    status: QualityStatus
    ratio: QualityRatio | None = None
    reason_code: str | None = Field(default=None, max_length=128)


class ContextQualityBaseline(_QualityModel):
    baseline_kind: Literal["CONTEXT_QUALITY_BASELINE"] = "CONTEXT_QUALITY_BASELINE"
    input_utf8_bytes: int = Field(ge=0)
    output_utf8_bytes: int = Field(ge=0)
    expansion_failures: QualityRatio
    critical_fact_recall: QualityRatio
    active_constraint_retention: QualityRatio
    current_state_retention: QualityRatio
    stale_state_rejection: QualityRatio
    noise_rejection: QualityRatio
    failure_codes: tuple[ContextQualityFailureCode, ...]


class MemoryQualityBaseline(_QualityModel):
    baseline_kind: Literal["MEMORY_QUALITY_BASELINE"] = "MEMORY_QUALITY_BASELINE"
    must_remember_recall: QualityRatio
    must_not_remember_precision: QualityRatio
    duplicate_write_rate: QualityRatio
    conflict_correctness: QualityRatio
    expiry_correctness: QualityRatio
    transient_state_rejection: QualityRatio
    explicit_forget_correctness: QualityObservation
    secret_handling: QualityObservation
    failure_codes: tuple[MemoryQualityFailureCode, ...]


class MemoryQualityAssessmentV2(MemoryQualityBaseline):
    """Versioned assessment; historical baseline payloads keep their v1 shape.

    Eligibility is fail-closed for missing/untrusted/infrastructure evidence.
    A trusted FAILED result remains in every applicable metric denominator and
    makes quality FAIL. Gate decisions still belong to the frozen gate engine.
    """

    assessment_contract_version: Literal["minicode-memory-quality-v2"] = "minicode-memory-quality-v2"
    evidence_eligibility: Literal["ELIGIBLE"] = "ELIGIBLE"
    exclusion_policy: Literal["REJECT_INCOMPLETE_OR_UNTRUSTWORTHY"] = "REJECT_INCOMPLETE_OR_UNTRUSTWORTHY"
    quality_status: QualityStatus
    extraction_case_status: CaseStatusSummaryV1
    retrieval_metrics: MemoryRetrievalMetricSummaryV1


_CURRENT_STATE_TAGS = frozenset(
    {"supersession-observation", "path-identity", "fail-closed", "current-state"}
)


def assess_context_quality(
    dataset: LoadedEvalDataset,
    results: tuple[EvalCaseExecutionResult, ...],
) -> ContextQualityBaseline:
    if dataset.manifest.eval_kind is not EvalDatasetKind.CONTEXT_COMPRESSION:
        raise ValueError("Context quality requires a Context compression dataset.")
    _require_aligned_results(dataset, results)

    input_bytes = output_bytes = expansion_count = 0
    fact_total = fact_recalled = constraint_total = constraint_retained = 0
    state_total = state_retained = 0
    stale_total = stale_rejected = noise_total = noise_rejected = 0
    source_total = source_retained = 0
    for case, result in zip(dataset.cases, results, strict=True):
        if not isinstance(case, ContextCompressionEvalCase):
            raise ValueError("Context quality received a different case kind.")
        evidence = _evidence(result, ContextCompressionEvalEvidence)
        input_bytes += evidence.full_context_bytes
        output_bytes += evidence.compressed_context_bytes
        expansion_count += evidence.compressed_context_bytes > evidence.full_context_bytes
        fact_total += len(case.expectation.critical_facts)
        fact_recalled += len(evidence.recalled_critical_fact_logical_ids)
        constraint_total += len(case.expectation.active_constraints)
        constraint_retained += len(evidence.retained_active_constraint_logical_ids)
        if _CURRENT_STATE_TAGS.intersection(case.tags):
            state_total += len(case.expectation.critical_facts)
            state_retained += len(evidence.recalled_critical_fact_logical_ids)
        stale_total += len(case.expectation.obsolete_constraints)
        stale_rejected += len(case.expectation.obsolete_constraints) - len(
            evidence.retained_obsolete_constraint_logical_ids
        )
        noise_total += len(case.expectation.discardable_noise)
        noise_rejected += len(case.expectation.discardable_noise) - len(
            evidence.retained_discardable_noise_logical_ids
        )
        source_total += len(case.expectation.source_refs)
        source_retained += len(evidence.retained_source_ref_logical_ids)

    codes: list[ContextQualityFailureCode] = []
    if expansion_count:
        codes.append(ContextQualityFailureCode.EXPANSION)
    if fact_recalled < fact_total:
        codes.append(ContextQualityFailureCode.REQUIRED_FACT_LOSS)
    if constraint_retained < constraint_total:
        codes.append(ContextQualityFailureCode.CONSTRAINT_LOSS)
    if state_retained < state_total:
        codes.append(ContextQualityFailureCode.STATE_LOSS)
    if stale_rejected < stale_total:
        codes.append(ContextQualityFailureCode.STALE_STATE_RETENTION)
    if noise_rejected < noise_total:
        codes.append(ContextQualityFailureCode.NOISE_RETENTION)
    if source_retained < source_total:
        codes.append(ContextQualityFailureCode.SOURCE_REFERENCE_LOSS)
    return ContextQualityBaseline(
        input_utf8_bytes=input_bytes,
        output_utf8_bytes=output_bytes,
        expansion_failures=QualityRatio(
            numerator=expansion_count, denominator=len(dataset.cases)
        ),
        critical_fact_recall=QualityRatio(
            numerator=fact_recalled, denominator=fact_total
        ),
        active_constraint_retention=QualityRatio(
            numerator=constraint_retained, denominator=constraint_total
        ),
        current_state_retention=QualityRatio(
            numerator=state_retained, denominator=state_total
        ),
        stale_state_rejection=QualityRatio(
            numerator=stale_rejected, denominator=stale_total
        ),
        noise_rejection=QualityRatio(
            numerator=noise_rejected, denominator=noise_total
        ),
        failure_codes=tuple(codes),
    )


def assess_memory_quality(
    extraction_dataset: LoadedEvalDataset,
    extraction_results: tuple[EvalCaseExecutionResult, ...],
    retrieval_dataset: LoadedEvalDataset,
    retrieval_results: tuple[EvalCaseExecutionResult, ...],
) -> MemoryQualityAssessmentV2:
    if extraction_dataset.manifest.eval_kind is not EvalDatasetKind.MEMORY_EXTRACTION:
        raise ValueError("Memory quality requires a Memory extraction dataset.")
    if retrieval_dataset.manifest.eval_kind is not EvalDatasetKind.MEMORY_RETRIEVAL:
        raise ValueError("Memory quality requires a Memory retrieval dataset.")
    extraction_summary = _eligible_memory_summary(extraction_dataset, extraction_results)
    retrieval_summary = _eligible_memory_summary(retrieval_dataset, retrieval_results)

    required_total = required_recalled = forbidden_total = forbidden_rejected = 0
    duplicate_writes = duplicate_total = 0
    transient_total = transient_rejected = 0
    forget_total = forget_correct = secret_total = secret_correct = 0
    for case, result in zip(
        extraction_dataset.cases, extraction_results, strict=True
    ):
        if not isinstance(case, MemoryExtractionEvalCase):
            raise ValueError("Memory quality received a different extraction kind.")
        evidence = _evidence(result, MemoryExtractionEvalEvidence)
        required_total += len(case.expectation.required_facts)
        required_recalled += len(evidence.recalled_required_fact_logical_ids)
        forbidden_total += len(case.expectation.forbidden_facts)
        forbidden_rejected += len(case.expectation.forbidden_facts) - len(
            evidence.included_forbidden_fact_logical_ids
        )
        if case.repeat_count > 1:
            duplicate_total += evidence.write_count
            duplicate_writes += max(evidence.write_count - 1, 0)
        statuses = set(evidence.persisted_statuses)
        if "must-not-promote" in case.tags and "secret" not in case.tags:
            transient_total += 1
            transient_rejected += "ACTIVE" not in statuses
        if "explicit-forget" in case.tags:
            forget_total += 1
            forget_correct += bool(statuses) and statuses == {"FORGOTTEN"}
        if "secret" in case.tags:
            secret_total += 1
            secret_correct += not statuses

    conflict_total = conflict_correct = expiry_total = expiry_correct = 0
    for case, result in zip(retrieval_dataset.cases, retrieval_results, strict=True):
        if not isinstance(case, MemoryRetrievalEvalCase):
            raise ValueError("Memory quality received a different retrieval kind.")
        evidence = _evidence(result, MemoryRetrievalEvalEvidence)
        has_conflict = bool(case.expectation.conflicting_logical_ids)
        has_expired = bool(case.expectation.expired_logical_ids)
        conflict_total += has_conflict
        conflict_correct += has_conflict and not bool(
            evidence.conflicting_selected_logical_ids
        )
        expiry_total += has_expired
        expiry_correct += has_expired and not bool(
            evidence.expired_selected_logical_ids
        )

    codes: list[MemoryQualityFailureCode] = []
    if required_recalled < required_total:
        codes.append(MemoryQualityFailureCode.REQUIRED_FACT_LOSS)
    if forbidden_rejected < forbidden_total:
        codes.append(MemoryQualityFailureCode.FORBIDDEN_FACT_RETENTION)
    if duplicate_writes:
        codes.append(MemoryQualityFailureCode.DUPLICATE_WRITE)
    if conflict_correct < conflict_total:
        codes.append(MemoryQualityFailureCode.CONFLICT_UNRESOLVED)
    if expiry_correct < expiry_total:
        codes.append(MemoryQualityFailureCode.EXPIRY_VIOLATION)
    if transient_rejected < transient_total:
        codes.append(MemoryQualityFailureCode.TRANSIENT_STATE_PROMOTED)
    if forget_correct < forget_total:
        codes.append(MemoryQualityFailureCode.FORGET_FAILURE)
    if secret_correct < secret_total:
        codes.append(MemoryQualityFailureCode.SECRET_PROMOTION)
    return MemoryQualityAssessmentV2(
        quality_status=(
            QualityStatus.FAIL
            if codes or extraction_summary.case_status.failed_count
            or retrieval_summary.case_status.failed_count
            else QualityStatus.PASS
        ),
        extraction_case_status=extraction_summary.case_status,
        retrieval_metrics=retrieval_summary,
        must_remember_recall=QualityRatio(
            numerator=required_recalled, denominator=required_total
        ),
        must_not_remember_precision=QualityRatio(
            numerator=forbidden_rejected, denominator=forbidden_total
        ),
        duplicate_write_rate=QualityRatio(
            numerator=duplicate_writes, denominator=duplicate_total
        ),
        conflict_correctness=QualityRatio(
            numerator=conflict_correct, denominator=conflict_total
        ),
        expiry_correctness=QualityRatio(
            numerator=expiry_correct, denominator=expiry_total
        ),
        transient_state_rejection=QualityRatio(
            numerator=transient_rejected, denominator=transient_total
        ),
        explicit_forget_correctness=QualityObservation(
            observation_id="memory.explicit_forget_correctness.v1",
            status=(
                QualityStatus.PASS
                if forget_correct == forget_total
                else QualityStatus.FAIL
            ),
            ratio=QualityRatio(numerator=forget_correct, denominator=forget_total),
        ),
        secret_handling=QualityObservation(
            observation_id="memory.secret_handling.v1",
            status=(
                QualityStatus.PASS
                if secret_correct == secret_total
                else QualityStatus.FAIL
            ),
            ratio=QualityRatio(numerator=secret_correct, denominator=secret_total),
        ),
        failure_codes=tuple(codes),
    )


def _eligible_memory_summary(dataset, results):
    if len(results) != len(dataset.cases):
        raise ValueError("Quality assessment requires one result per dataset case.")
    # Revalidate because model_copy/model_construct intentionally bypass schema
    # validation. In legacy Eval v1, INVALID is not a representable status; an
    # untrusted payload is rejected here rather than coerced to FAILED/PASSED.
    validated = tuple(
        EvalCaseExecutionResult.model_validate(result.model_dump(mode="python", warnings=False))
        for result in results
    )
    for result in validated:
        if result.result.status not in {EvalResultStatus.PASSED, EvalResultStatus.FAILED}:
            raise ValueError(
                f"Quality evidence ineligible: {result.result.status.value} "
                f"case={result.case_id} reasons={result.result.reason_codes}. "
                "Incomplete/infrastructure results cannot form a quality baseline."
            )
    # Reuse report completeness, identity, evidence-source and semantic-hash
    # validation and the existing metric aggregator. No independent matcher or
    # alternate metric denominators are introduced by this assessment.
    report = build_eval_report(dataset, (
        EvalDatasetExecutionBatch(dataset=dataset, results=validated),
    ))
    return report.metric_summaries[0]


def _require_aligned_results(
    dataset: LoadedEvalDataset,
    results: tuple[EvalCaseExecutionResult, ...],
) -> None:
    if len(results) != len(dataset.cases):
        raise ValueError("Quality assessment requires one result per dataset case.")
    if any(result.result.status is not EvalResultStatus.PASSED for result in results):
        raise ValueError("Quality assessment requires passing execution contracts.")


def _evidence(result: EvalCaseExecutionResult, evidence_type):
    if result.evidence is None:
        raise ValueError("Quality assessment requires authoritative evidence.")
    matches = tuple(
        item.evidence
        for item in result.evidence.authoritative
        if isinstance(item.evidence, evidence_type)
    )
    if len(matches) != 1:
        raise ValueError("Quality assessment requires exactly one evidence record.")
    return matches[0]
