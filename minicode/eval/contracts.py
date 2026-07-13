from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator


RUNTIME_CONTRACT_VERSION = "minicode-runtime-contract-v1"


class EvalResultStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"


class EvalDatasetKind(StrEnum):
    SKILL = "SKILL"
    TOOL = "TOOL"
    RECOVERY = "RECOVERY"
    RUNTIME = "RUNTIME"


class _EvalContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EvalDatasetManifest(_EvalContract):
    """Version binding for a future C2 dataset; no loading or execution."""

    schema_version: Literal[1] = 1
    dataset_id: str
    dataset_version: str
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    eval_kind: EvalDatasetKind


class EvalSkipReason(_EvalContract):
    reason_code: str
    summary: str


class EvalCaseResult(_EvalContract):
    """Minimal result envelope reserved for the future C2 runner."""

    schema_version: Literal[1] = 1
    dataset_id: str
    dataset_version: str
    case_id: str
    runtime_contract_version: Literal["minicode-runtime-contract-v1"]
    status: EvalResultStatus
    reason_codes: tuple[str, ...] = ()
    skip_reason: EvalSkipReason | None = None

    @model_validator(mode="after")
    def _validate_skip_contract(self) -> "EvalCaseResult":
        if self.status is EvalResultStatus.SKIPPED and self.skip_reason is None:
            raise ValueError("SKIPPED Eval results require a typed skip reason.")
        if self.status is not EvalResultStatus.SKIPPED and self.skip_reason is not None:
            raise ValueError("Only SKIPPED Eval results may include a skip reason.")
        return self
