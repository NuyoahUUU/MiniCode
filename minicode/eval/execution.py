from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalAdapterId,
    EvalCaseResult,
    EvalDatasetKind,
    EvalResultStatus,
)
from minicode.eval.evidence import EvalEvidenceResult, EvalEvidenceStatus
from minicode.trace.validation import TelemetryValidationStatus


_SHA256_PATTERN = r"^[0-9a-f]{64}$"


class _ExecutionModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EvalCaseCheckStatus(StrEnum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    NOT_OBSERVED = "NOT_OBSERVED"


class EvalCaseCheck(_ExecutionModel):
    check_code: str = Field(min_length=1, max_length=128)
    status: EvalCaseCheckStatus
    sanitized_summary: str = Field(min_length=1, max_length=500)


class EvalEvidenceBundle(_ExecutionModel):
    authoritative: tuple[EvalEvidenceResult, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _require_available_authorities(self) -> "EvalEvidenceBundle":
        if any(
            item.status is not EvalEvidenceStatus.AVAILABLE
            for item in self.authoritative
        ):
            raise ValueError("Execution evidence must be AVAILABLE.")
        return self


class EvalCaseExecutionResult(_ExecutionModel):
    schema_version: Literal[1] = 1
    dataset_id: str
    dataset_version: str
    dataset_content_sha256: str = Field(pattern=_SHA256_PATTERN)
    runtime_contract_version: Literal["minicode-runtime-contract-v1"] = (
        RUNTIME_CONTRACT_VERSION
    )
    capability_contract_version: Literal[
        "minicode-capability-contract-v1"
    ] = CAPABILITY_CONTRACT_VERSION
    case_id: str
    case_kind: EvalDatasetKind
    adapter_id: EvalAdapterId
    result: EvalCaseResult
    evidence: EvalEvidenceBundle | None = None
    checks: tuple[EvalCaseCheck, ...] = ()
    telemetry_validation_status: TelemetryValidationStatus | None = None
    execution_semantic_hash: str = Field(pattern=_SHA256_PATTERN)

    @model_validator(mode="after")
    def _validate_execution_result(self) -> "EvalCaseExecutionResult":
        if (
            self.result.dataset_id != self.dataset_id
            or self.result.dataset_version != self.dataset_version
            or self.result.case_id != self.case_id
            or self.result.runtime_contract_version
            != self.runtime_contract_version
        ):
            raise ValueError("Nested case result identity does not match execution.")
        if self.result.status in {
            EvalResultStatus.PASSED,
            EvalResultStatus.FAILED,
        }:
            if self.evidence is None or not self.checks:
                raise ValueError(
                    "PASSED/FAILED execution requires evidence and checks."
                )
        if self.result.status is EvalResultStatus.PASSED and any(
            item.status is not EvalCaseCheckStatus.MATCH
            for item in self.checks
        ):
            raise ValueError("PASSED execution requires every check to MATCH.")
        if (
            self.result.status is EvalResultStatus.PASSED
            and self.result.reason_codes
        ):
            raise ValueError("PASSED execution cannot include reason codes.")
        if self.result.status is EvalResultStatus.FAILED and all(
            item.status is EvalCaseCheckStatus.MATCH for item in self.checks
        ):
            raise ValueError("FAILED execution requires a non-matching check.")
        non_matching_codes = tuple(
            item.check_code
            for item in self.checks
            if item.status is not EvalCaseCheckStatus.MATCH
        )
        if (
            self.result.status is EvalResultStatus.FAILED
            and self.result.reason_codes != non_matching_codes
        ):
            raise ValueError(
                "FAILED execution reason codes must match non-matching checks."
            )
        if self.result.status in {
            EvalResultStatus.SKIPPED,
            EvalResultStatus.ERROR,
        }:
            if self.evidence is not None or self.checks:
                raise ValueError(
                    "SKIPPED/ERROR execution cannot include evidence/checks."
                )
        if (
            self.result.status is EvalResultStatus.SKIPPED
            and self.result.skip_reason is not None
            and self.result.reason_codes
            != (self.result.skip_reason.reason_code,)
        ):
            raise ValueError(
                "SKIPPED execution reason code must match its skip reason."
            )
        if (
            self.result.status is EvalResultStatus.ERROR
            and not self.result.reason_codes
        ):
            raise ValueError("ERROR execution requires a reason code.")
        return self
