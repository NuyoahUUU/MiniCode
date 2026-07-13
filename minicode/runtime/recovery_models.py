from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from minicode.runtime.checkpoints import CheckpointSnapshot


class CheckpointVerificationIssue(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    checkpoint_id: str | None = None
    sequence: int | None = None
    field: str | None = None
    summary: str


class CheckpointChainVerification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str
    session_id: str | None = None
    checkpoint_count: int
    first_sequence: int | None = None
    latest_sequence: int | None = None
    latest_checkpoint_id: str | None = None
    latest_boundary: str | None = None
    schema_versions: tuple[int, ...] = ()
    valid: bool
    errors: tuple[CheckpointVerificationIssue, ...] = ()
    warnings: tuple[CheckpointVerificationIssue, ...] = ()
    checkpoints: tuple[CheckpointSnapshot, ...] = Field(
        default=(),
        exclude=True,
        repr=False,
    )
