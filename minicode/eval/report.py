from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Literal, TypeAlias

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    model_validator,
)

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalAdapterId,
    EvalDatasetKind,
    EvalResultStatus,
)
from minicode.eval.dataset_loader import (
    LoadedEvalDataset,
    LoadedEvalSource,
    LoadedEvalSuite,
)
from minicode.eval.execution import (
    EvalCaseExecutionResult,
    EvalExecutionSemanticPayloadV1,
    SemanticEvidenceRecordV1,
    build_execution_semantic_payload,
    verify_execution_semantic_hash,
)
from minicode.eval.metrics import (
    METRIC_CONTRACT_VERSION,
    CaseStatusSummaryV1,
    DatasetMetricSummaryV1,
    aggregate_dataset_metrics,
)
from minicode.security.redaction import Redactor
from minicode.trace.validation import TelemetryValidationStatus


REPORT_CONTRACT_VERSION = "minicode-eval-report-v1"
_REPORT_HASH_DOMAIN = b"minicode:eval-report-semantic:v1\0"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class EvalReportError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class _ReportModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DatasetIdentityV1(_ReportModel):
    dataset_id: str
    dataset_version: str
    dataset_digest: str = Field(pattern=_SHA256_PATTERN)
    eval_kind: EvalDatasetKind
    adapter_id: EvalAdapterId
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ]
    ordered_case_ids: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_cases(self) -> "DatasetIdentityV1":
        if len(self.ordered_case_ids) != len(set(self.ordered_case_ids)):
            raise ValueError("Dataset report case IDs must be unique.")
        return self


class ScopedCaseIdentityV1(_ReportModel):
    dataset_id: str
    case_id: str


class DatasetReportScopeV1(_ReportModel):
    scope_kind: Literal["DATASET"] = "DATASET"
    dataset_id: str
    dataset_version: str
    dataset_digest: str = Field(pattern=_SHA256_PATTERN)
    eval_kind: EvalDatasetKind
    adapter_id: EvalAdapterId
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ]
    ordered_case_ids: tuple[str, ...] = Field(min_length=1)


class SuiteReportScopeV1(_ReportModel):
    scope_kind: Literal["SUITE"] = "SUITE"
    suite_id: str
    suite_version: str
    suite_digest: str = Field(pattern=_SHA256_PATTERN)
    ordered_datasets: tuple[DatasetIdentityV1, ...] = Field(min_length=1)
    ordered_case_ids: tuple[ScopedCaseIdentityV1, ...] = Field(min_length=1)


ReportScopeV1: TypeAlias = Annotated[
    DatasetReportScopeV1 | SuiteReportScopeV1,
    Field(discriminator="scope_kind"),
]


class CaseExecutionRecordV1(_ReportModel):
    semantic_payload: EvalExecutionSemanticPayloadV1
    execution_semantic_hash: str = Field(pattern=_SHA256_PATTERN)


class TelemetryStatusSummaryV1(_ReportModel):
    total_case_count: StrictInt = Field(ge=0)
    passed_count: StrictInt = Field(ge=0)
    failed_count: StrictInt = Field(ge=0)
    skipped_count: StrictInt = Field(ge=0)
    not_available_count: StrictInt = Field(ge=0)
    not_applicable_count: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def _validate_total(self) -> "TelemetryStatusSummaryV1":
        if (
            self.passed_count
            + self.failed_count
            + self.skipped_count
            + self.not_available_count
            + self.not_applicable_count
            != self.total_case_count
        ):
            raise ValueError("Telemetry status counts must equal total_case_count.")
        return self


class EvalReportSemanticPayloadV1(_ReportModel):
    schema_version: Literal[1] = 1
    report_contract_version: Literal["minicode-eval-report-v1"] = (
        REPORT_CONTRACT_VERSION
    )
    metric_contract_version: Literal["minicode-eval-metrics-v1"] = (
        METRIC_CONTRACT_VERSION
    )
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ] = CAPABILITY_CONTRACT_VERSION
    scope: ReportScopeV1
    case_execution_records: tuple[CaseExecutionRecordV1, ...] = Field(
        min_length=1
    )
    case_status: CaseStatusSummaryV1
    telemetry_status: TelemetryStatusSummaryV1
    metric_summaries: tuple[DatasetMetricSummaryV1, ...] = Field(min_length=1)
    skill_metrics_status: Literal["NOT_AVAILABLE"] = "NOT_AVAILABLE"


class EvalReportV1(_ReportModel):
    schema_version: Literal[1] = 1
    report_contract_version: Literal["minicode-eval-report-v1"] = (
        REPORT_CONTRACT_VERSION
    )
    metric_contract_version: Literal["minicode-eval-metrics-v1"] = (
        METRIC_CONTRACT_VERSION
    )
    report_id: str = Field(pattern=r"^evalrpt_[0-9a-f]{16}$")
    generation_id: str = Field(pattern=r"^evalgen_[0-9a-f]{32}$")
    created_at: AwareDatetime
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ] = CAPABILITY_CONTRACT_VERSION
    scope: ReportScopeV1
    case_execution_records: tuple[CaseExecutionRecordV1, ...] = Field(
        min_length=1
    )
    case_status: CaseStatusSummaryV1
    telemetry_status: TelemetryStatusSummaryV1
    metric_summaries: tuple[DatasetMetricSummaryV1, ...] = Field(min_length=1)
    skill_metrics_status: Literal["NOT_AVAILABLE"] = "NOT_AVAILABLE"
    report_semantic_hash: str = Field(pattern=_SHA256_PATTERN)


@dataclass(frozen=True)
class EvalDatasetExecutionBatch:
    dataset: LoadedEvalDataset
    results: tuple[EvalCaseExecutionResult, ...]


def build_eval_report(
    source: LoadedEvalSource,
    batches: tuple[EvalDatasetExecutionBatch, ...],
) -> EvalReportV1:
    datasets = (
        source.datasets if isinstance(source, LoadedEvalSuite) else (source,)
    )
    if len(batches) != len(datasets):
        raise EvalReportError(
            "report_dataset_batch_count_mismatch",
            "Report requires exactly one execution batch per source dataset.",
        )

    records: list[CaseExecutionRecordV1] = []
    summaries: list[DatasetMetricSummaryV1] = []
    for expected, batch in zip(datasets, batches, strict=True):
        if not _same_dataset(expected, batch.dataset):
            raise EvalReportError(
                "report_dataset_order_mismatch",
                "Execution batches must follow source dataset order.",
            )
        _validate_batch(batch)
        summaries.append(
            aggregate_dataset_metrics(batch.dataset, batch.results)
        )
        for result in batch.results:
            payload = build_execution_semantic_payload(result)
            if not verify_execution_semantic_hash(
                payload,
                result.execution_semantic_hash,
            ):
                raise EvalReportError(
                    "execution_semantic_hash_invalid",
                    "Case execution semantic hash verification failed.",
                )
            records.append(
                CaseExecutionRecordV1(
                    semantic_payload=payload,
                    execution_semantic_hash=result.execution_semantic_hash,
                )
            )

    case_records = tuple(records)
    scope = _build_scope(source, datasets)
    case_status = _case_status(case_records)
    telemetry = _telemetry_status(case_records)
    draft = EvalReportV1(
        report_id="evalrpt_" + "0" * 16,
        generation_id="evalgen_" + uuid.uuid4().hex,
        created_at=datetime.now(timezone.utc),
        scope=scope,
        case_execution_records=case_records,
        case_status=case_status,
        telemetry_status=telemetry,
        metric_summaries=tuple(summaries),
        report_semantic_hash="0" * 64,
    )
    semantic_hash = compute_report_semantic_hash(
        build_report_semantic_payload(draft)
    )
    report = draft.model_copy(
        update={
            "report_id": "evalrpt_" + semantic_hash[:16],
            "report_semantic_hash": semantic_hash,
        }
    )
    verify_eval_report(report)
    return report


def build_report_semantic_payload(
    report: EvalReportV1,
) -> EvalReportSemanticPayloadV1:
    return EvalReportSemanticPayloadV1(
        schema_version=report.schema_version,
        report_contract_version=report.report_contract_version,
        metric_contract_version=report.metric_contract_version,
        runtime_contract_version=report.runtime_contract_version,
        capability_contract_version=report.capability_contract_version,
        scope=report.scope,
        case_execution_records=report.case_execution_records,
        case_status=report.case_status,
        telemetry_status=report.telemetry_status,
        metric_summaries=report.metric_summaries,
        skill_metrics_status=report.skill_metrics_status,
    )


def compute_report_semantic_hash(
    payload: EvalReportSemanticPayloadV1,
) -> str:
    encoded = json.dumps(
        payload.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(_REPORT_HASH_DOMAIN + encoded).hexdigest()


def verify_eval_report(report: EvalReportV1) -> bool:
    _verify_scope_and_records(report)
    for record in report.case_execution_records:
        if not verify_execution_semantic_hash(
            record.semantic_payload,
            record.execution_semantic_hash,
        ):
            raise EvalReportError(
                "execution_semantic_hash_invalid",
                "Embedded execution semantic hash verification failed.",
            )
    if report.case_status != _case_status(report.case_execution_records):
        raise EvalReportError(
            "report_case_status_mismatch",
            "Report case status summary is not derived from its case records.",
        )
    if report.telemetry_status != _telemetry_status(
        report.case_execution_records
    ):
        raise EvalReportError(
            "report_telemetry_status_mismatch",
            "Report telemetry summary is not derived from its case records.",
        )
    actual_hash = compute_report_semantic_hash(
        build_report_semantic_payload(report)
    )
    if not hmac.compare_digest(actual_hash, report.report_semantic_hash):
        raise EvalReportError(
            "report_semantic_hash_invalid",
            "Report semantic hash verification failed.",
        )
    expected_id = "evalrpt_" + report.report_semantic_hash[:16]
    if not hmac.compare_digest(expected_id, report.report_id):
        raise EvalReportError(
            "report_id_mismatch",
            "Report ID is not derived from report_semantic_hash.",
        )
    _validate_report_safety(report)
    return True


def encode_eval_report(report: EvalReportV1) -> str:
    verify_eval_report(report)
    return json.dumps(
        report.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n"


def decode_eval_report(encoded: str | bytes) -> EvalReportV1:
    try:
        report = EvalReportV1.model_validate_json(encoded)
    except (ValidationError, ValueError, TypeError) as exc:
        raise EvalReportError(
            "report_schema_invalid",
            "Eval report does not satisfy EvalReportV1.",
        ) from exc
    verify_eval_report(report)
    return report


def _build_scope(source, datasets):
    identities = tuple(_dataset_identity(item) for item in datasets)
    if isinstance(source, LoadedEvalSuite):
        ordered_cases = tuple(
            ScopedCaseIdentityV1(
                dataset_id=identity.dataset_id,
                case_id=case_id,
            )
            for identity in identities
            for case_id in identity.ordered_case_ids
        )
        return SuiteReportScopeV1(
            suite_id=source.manifest.suite_id,
            suite_version=source.manifest.suite_version,
            suite_digest=source.manifest.suite_digest,
            ordered_datasets=identities,
            ordered_case_ids=ordered_cases,
        )
    identity = identities[0]
    return DatasetReportScopeV1(
        dataset_id=identity.dataset_id,
        dataset_version=identity.dataset_version,
        dataset_digest=identity.dataset_digest,
        eval_kind=identity.eval_kind,
        adapter_id=identity.adapter_id,
        runtime_contract_version=identity.runtime_contract_version,
        capability_contract_version=identity.capability_contract_version,
        ordered_case_ids=identity.ordered_case_ids,
    )


def _dataset_identity(dataset: LoadedEvalDataset) -> DatasetIdentityV1:
    return DatasetIdentityV1(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        dataset_digest=dataset.dataset_content_sha256,
        eval_kind=dataset.manifest.eval_kind,
        adapter_id=dataset.manifest.adapter_id,
        runtime_contract_version=dataset.manifest.runtime_contract_version,
        capability_contract_version=(
            dataset.manifest.capability_contract_version
        ),
        ordered_case_ids=tuple(item.case_id for item in dataset.cases),
    )


def _validate_batch(batch: EvalDatasetExecutionBatch) -> None:
    if (
        len(batch.dataset.cases) != batch.dataset.manifest.case_count
        or batch.dataset.dataset_content_sha256
        != batch.dataset.manifest.dataset_content_sha256
    ):
        raise EvalReportError(
            "report_dataset_manifest_mismatch",
            "Dataset cases and digest must match the complete manifest.",
        )
    expected = tuple(item.case_id for item in batch.dataset.cases)
    actual = tuple(item.case_id for item in batch.results)
    if actual != expected or len(actual) != len(set(actual)):
        raise EvalReportError(
            "report_case_completeness_invalid",
            "Every dataset case must appear exactly once and in order.",
        )
    for case, result in zip(
        batch.dataset.cases,
        batch.results,
        strict=True,
    ):
        if (
            result.dataset_id != batch.dataset.manifest.dataset_id
            or result.dataset_version
            != batch.dataset.manifest.dataset_version
            or result.dataset_content_sha256
            != batch.dataset.dataset_content_sha256
            or result.runtime_contract_version
            != batch.dataset.manifest.runtime_contract_version
            or result.capability_contract_version
            != batch.dataset.manifest.capability_contract_version
            or result.case_id != case.case_id
            or result.case_kind is not case.case_kind
            or result.adapter_id is not batch.dataset.manifest.adapter_id
        ):
            raise EvalReportError(
                "report_case_identity_mismatch",
                "Case execution result is mixed across dataset contracts.",
            )


def _verify_scope_and_records(report: EvalReportV1) -> None:
    records = report.case_execution_records
    if isinstance(report.scope, DatasetReportScopeV1):
        expected = tuple(report.scope.ordered_case_ids)
        actual = tuple(item.semantic_payload.case_id for item in records)
        if actual != expected or len(actual) != len(set(actual)):
            raise EvalReportError(
                "report_case_completeness_invalid",
                "Dataset report case membership is incomplete or duplicated.",
            )
        for item in records:
            payload = item.semantic_payload
            if (
                payload.runtime_contract_version
                != report.runtime_contract_version
                or payload.capability_contract_version
                != report.capability_contract_version
                or payload.runtime_contract_version
                != report.scope.runtime_contract_version
                or payload.capability_contract_version
                != report.scope.capability_contract_version
            ):
                raise EvalReportError(
                    "report_case_contract_mismatch",
                    "Dataset case contract versions do not match the report.",
                )
            if (
                payload.dataset_id != report.scope.dataset_id
                or payload.dataset_version != report.scope.dataset_version
                or payload.dataset_content_sha256
                != report.scope.dataset_digest
                or payload.case_kind is not report.scope.eval_kind
                or payload.adapter_id is not report.scope.adapter_id
            ):
                raise EvalReportError(
                    "report_case_identity_mismatch",
                    "Dataset report contains a cross-dataset case record.",
                )
        expected_summaries = (report.scope.dataset_id,)
    else:
        expected_scoped = tuple(report.scope.ordered_case_ids)
        actual_scoped = tuple(
            ScopedCaseIdentityV1(
                dataset_id=item.semantic_payload.dataset_id,
                case_id=item.semantic_payload.case_id,
            )
            for item in records
        )
        if actual_scoped != expected_scoped or len(actual_scoped) != len(
            set((item.dataset_id, item.case_id) for item in actual_scoped)
        ):
            raise EvalReportError(
                "report_case_completeness_invalid",
                "Suite report case membership is incomplete or duplicated.",
            )
        by_id = {item.dataset_id: item for item in report.scope.ordered_datasets}
        if len(by_id) != len(report.scope.ordered_datasets):
            raise EvalReportError(
                "report_dataset_identity_duplicate",
                "Suite report dataset identities must be unique.",
            )
        for record in records:
            payload = record.semantic_payload
            identity = by_id.get(payload.dataset_id)
            if identity is not None and (
                identity.runtime_contract_version
                != report.runtime_contract_version
                or identity.capability_contract_version
                != report.capability_contract_version
            ):
                raise EvalReportError(
                    "report_case_contract_mismatch",
                    "Suite dataset contract versions do not match the report.",
                )
            if identity is None or (
                payload.runtime_contract_version
                != report.runtime_contract_version
                or payload.capability_contract_version
                != report.capability_contract_version
            ):
                raise EvalReportError(
                    "report_case_contract_mismatch",
                    "Suite case contract versions do not match the report.",
                )
            if (
                payload.dataset_version != identity.dataset_version
                or payload.dataset_content_sha256 != identity.dataset_digest
                or payload.case_kind is not identity.eval_kind
                or payload.adapter_id is not identity.adapter_id
            ):
                raise EvalReportError(
                    "report_case_identity_mismatch",
                    "Suite report contains a cross-dataset case record.",
                )
        expected_summaries = tuple(
            item.dataset_id for item in report.scope.ordered_datasets
        )
    actual_summaries = tuple(item.dataset_id for item in report.metric_summaries)
    if actual_summaries != expected_summaries:
        raise EvalReportError(
            "report_metric_summary_identity_mismatch",
            "Report requires one ordered metric summary per dataset.",
        )
    for summary in report.metric_summaries:
        matching_records = tuple(
            item
            for item in records
            if item.semantic_payload.dataset_id == summary.dataset_id
        )
        matching = tuple(item.semantic_payload for item in matching_records)
        if not matching or any(
            item.dataset_version != summary.dataset_version
            or item.dataset_content_sha256 != summary.dataset_digest
            or item.case_kind is not summary.eval_kind
            for item in matching
        ):
            raise EvalReportError(
                "report_metric_summary_identity_mismatch",
                "Metric summary does not match its dataset case records.",
            )
        if summary.case_status != _case_status(matching_records):
            raise EvalReportError(
                "report_metric_case_status_mismatch",
                "Metric case status does not match its dataset case records.",
            )
        _verify_metric_descriptor_origins(summary, matching_records)


def _verify_metric_descriptor_origins(summary, records) -> None:
    descriptors = getattr(summary, "metric_descriptors", None)
    if descriptors is None:
        return
    expected = {
        getattr(item.observation_origin, "value", item.observation_origin)
        for item in descriptors
        if getattr(item.observation_origin, "value", item.observation_origin)
        != "NOT_OBSERVED"
    }
    evidence_records = tuple(
        evidence
        for record in records
        for evidence in (record.semantic_payload.evidence or ())
    )
    try:
        validated_evidence = tuple(
            SemanticEvidenceRecordV1.model_validate(
                evidence.model_dump(mode="python", warnings=False)
            )
            for evidence in evidence_records
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise EvalReportError(
            "report_metric_origin_mismatch",
            "Semantic evidence does not satisfy its declared origin contract.",
        ) from exc
    observed = {
        getattr(
            evidence.evidence.observation_origin,
            "value",
            evidence.evidence.observation_origin,
        )
        for evidence in validated_evidence
        if hasattr(evidence.evidence, "observation_origin")
    }
    if observed != expected:
        raise EvalReportError(
            "report_metric_origin_mismatch",
            "Metric descriptor origins do not match authoritative evidence origins.",
        )


def _case_status(records) -> CaseStatusSummaryV1:
    statuses = tuple(item.semantic_payload.status for item in records)
    passed = statuses.count(EvalResultStatus.PASSED)
    failed = statuses.count(EvalResultStatus.FAILED)
    error = statuses.count(EvalResultStatus.ERROR)
    skipped = statuses.count(EvalResultStatus.SKIPPED)
    return CaseStatusSummaryV1(
        expected_case_count=len(records),
        passed_count=passed,
        failed_count=failed,
        error_count=error,
        skipped_count=skipped,
        evaluable_case_count=passed + failed,
    )


def _telemetry_status(records) -> TelemetryStatusSummaryV1:
    passed = failed = skipped = unavailable = not_applicable = 0
    for record in records:
        payload = record.semantic_payload
        if payload.case_kind is EvalDatasetKind.RECOVERY:
            not_applicable += 1
        elif payload.telemetry_validation_status is TelemetryValidationStatus.PASSED:
            passed += 1
        elif payload.telemetry_validation_status is TelemetryValidationStatus.FAILED:
            failed += 1
        elif payload.telemetry_validation_status is TelemetryValidationStatus.SKIPPED:
            skipped += 1
        else:
            unavailable += 1
    return TelemetryStatusSummaryV1(
        total_case_count=len(records),
        passed_count=passed,
        failed_count=failed,
        skipped_count=skipped,
        not_available_count=unavailable,
        not_applicable_count=not_applicable,
    )


def _same_dataset(left: LoadedEvalDataset, right: LoadedEvalDataset) -> bool:
    return (
        left.manifest.dataset_id == right.manifest.dataset_id
        and left.manifest.dataset_version == right.manifest.dataset_version
        and left.dataset_content_sha256 == right.dataset_content_sha256
    )


_FORBIDDEN_REPORT_FIELDS = {
    "task",
    "prompt",
    "reasoning",
    "final_answer",
    "tool_arguments",
    "tool_output",
    "artifact_body",
    "skill_body",
    "grant_id",
    "permit_id",
    "approval_grant",
    "execution_permit",
    "broker_internal_state",
    "bearer_token",
    "capability_value",
    "secret",
}


def _validate_report_safety(report: EvalReportV1) -> None:
    payload = report.model_dump(mode="json")
    forbidden = _find_forbidden_fields(payload)
    if forbidden:
        raise EvalReportError(
            "report_forbidden_field",
            "Report contains a forbidden persisted field.",
        )
    redaction = Redactor().redact_value(payload)
    if redaction.redaction_count:
        raise EvalReportError(
            "report_sensitive_content_detected",
            "Report content would require redaction and cannot be persisted.",
        )


def _find_forbidden_fields(value) -> tuple[str, ...]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
            if normalized in _FORBIDDEN_REPORT_FIELDS:
                found.add(normalized)
            found.update(_find_forbidden_fields(nested))
    elif isinstance(value, (list, tuple)):
        for nested in value:
            found.update(_find_forbidden_fields(nested))
    return tuple(sorted(found))
