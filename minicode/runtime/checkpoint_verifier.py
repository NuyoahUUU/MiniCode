from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from minicode.agent.state import RunStatus, TERMINAL_STATUSES
from minicode.runtime.checkpoints import (
    CHECKPOINT_SCHEMA_V1,
    CHECKPOINT_SCHEMA_VERSION,
    CheckpointBoundary,
    CheckpointCodec,
    CheckpointDecodeError,
    CheckpointSnapshot,
    CheckpointSnapshotV2,
)
from minicode.runtime.recovery_models import (
    CheckpointChainVerification,
    CheckpointVerificationIssue,
)
from minicode.runtime.recovery_repository import (
    CheckpointRowEnvelope,
    ReadOnlyRecoverySnapshot,
)
from minicode.runtime.tool_ledger import (
    TERMINAL_TOOL_STATUSES,
    ToolCallRecord,
    ToolCallStatus,
)


_TERMINAL_BOUNDARIES = {
    CheckpointBoundary.RUN_SUCCEEDED,
    CheckpointBoundary.RUN_FAILED,
    CheckpointBoundary.RUN_CANCELLED,
}

_BOUNDARY_STATUS = {
    CheckpointBoundary.RUN_SUCCEEDED: RunStatus.SUCCEEDED,
    CheckpointBoundary.RUN_FAILED: RunStatus.FAILED,
    CheckpointBoundary.RUN_CANCELLED: RunStatus.CANCELLED,
}

_DECODE_CODE_MAP = {
    "corrupt_checkpoint_json": "checkpoint_json_corrupt",
    "unsupported_checkpoint_schema": "checkpoint_schema_unsupported",
    "checkpoint_hash_mismatch": "checkpoint_payload_hash_mismatch",
    "checkpoint_datetime_not_utc": "checkpoint_datetime_invalid",
    "invalid_checkpoint_payload": "checkpoint_payload_invalid",
}


class CheckpointChainVerifier:
    def __init__(self, codec: CheckpointCodec | None = None) -> None:
        self.codec = codec or CheckpointCodec()

    def verify(
        self,
        run_id: str,
        snapshot: ReadOnlyRecoverySnapshot,
    ) -> CheckpointChainVerification:
        rows = snapshot.list_checkpoint_rows(run_id)
        if not rows:
            issue = _issue(
                "checkpoint_not_found",
                summary="No checkpoint exists for the run.",
            )
            return CheckpointChainVerification(
                run_id=run_id,
                checkpoint_count=0,
                valid=False,
                errors=(issue,),
            )

        errors: list[CheckpointVerificationIssue] = []
        self._verify_row_sequence(rows, errors)
        decoded: list[CheckpointSnapshot] = []
        for row in rows:
            raw_payload = _parse_payload_object(row, errors)
            if raw_payload is not None:
                self._verify_row_payload_identity(row, raw_payload, errors)
            try:
                checkpoint = self.codec.decode(row.payload_json)
            except CheckpointDecodeError as exc:
                code = _DECODE_CODE_MAP.get(
                    exc.code, "checkpoint_payload_invalid"
                )
                if (
                    code == "checkpoint_payload_invalid"
                    and raw_payload is not None
                    and not _raw_datetime_is_utc(raw_payload.get("created_at"))
                ):
                    code = "checkpoint_datetime_invalid"
                errors.append(
                    _issue(
                        code,
                        row=row,
                        field="payload_json",
                        summary="Checkpoint payload failed safe decoding.",
                    )
                )
                continue
            decoded.append(checkpoint)

        schema_versions = tuple(sorted({row.schema_version for row in rows}))
        if len(schema_versions) > 1:
            errors.append(
                _issue(
                    "checkpoint_schema_mixed",
                    summary="Checkpoint chain mixes schema versions.",
                )
            )
        if decoded:
            self._verify_decoded_chain(decoded, errors)
            self._verify_source_run(snapshot, decoded[-1], errors)

        return CheckpointChainVerification(
            run_id=run_id,
            session_id=decoded[0].session_id if decoded else rows[0].session_id,
            checkpoint_count=len(rows),
            first_sequence=rows[0].sequence,
            latest_sequence=rows[-1].sequence,
            latest_checkpoint_id=rows[-1].checkpoint_id,
            latest_boundary=rows[-1].boundary,
            schema_versions=schema_versions,
            valid=not errors,
            errors=tuple(errors),
            checkpoints=tuple(decoded),
        )

    @staticmethod
    def _verify_row_sequence(
        rows: list[CheckpointRowEnvelope],
        errors: list[CheckpointVerificationIssue],
    ) -> None:
        if rows[0].sequence != 1:
            errors.append(
                _issue(
                    "checkpoint_sequence_start_invalid",
                    row=rows[0],
                    field="sequence",
                    summary="Checkpoint sequence must start at one.",
                )
            )
        seen: set[int] = set()
        previous: CheckpointRowEnvelope | None = None
        for row in rows:
            if row.sequence in seen:
                errors.append(
                    _issue(
                        "checkpoint_sequence_duplicate",
                        row=row,
                        field="sequence",
                        summary="Checkpoint sequence is duplicated.",
                    )
                )
            seen.add(row.sequence)
            if previous is None:
                if row.previous_checkpoint_id is not None:
                    errors.append(
                        _issue(
                            "checkpoint_previous_link_mismatch",
                            row=row,
                            field="previous_checkpoint_id",
                            summary="First checkpoint must not link backward.",
                        )
                    )
            else:
                if row.sequence != previous.sequence + 1:
                    errors.append(
                        _issue(
                            "checkpoint_sequence_gap",
                            row=row,
                            field="sequence",
                            summary="Checkpoint sequence is not gap-free.",
                        )
                    )
                if row.previous_checkpoint_id != previous.checkpoint_id:
                    errors.append(
                        _issue(
                            "checkpoint_previous_link_mismatch",
                            row=row,
                            field="previous_checkpoint_id",
                            summary="Checkpoint does not link to the prior row.",
                        )
                    )
            previous = row

    @staticmethod
    def _verify_row_payload_identity(
        row: CheckpointRowEnvelope,
        payload: dict[str, Any],
        errors: list[CheckpointVerificationIssue],
    ) -> None:
        expected = {
            "checkpoint_id": row.checkpoint_id,
            "session_id": row.session_id,
            "run_id": row.run_id,
            "sequence": row.sequence,
            "boundary": row.boundary,
            "schema_version": row.schema_version,
            "created_at": row.created_at,
            "payload_hash": row.payload_hash,
            "previous_checkpoint_id": row.previous_checkpoint_id,
        }
        for field, row_value in expected.items():
            payload_value = payload.get(field)
            values_match = payload_value == row_value
            if field == "created_at":
                values_match = _datetime_text_equal(payload_value, row_value)
            if not values_match:
                errors.append(
                    _issue(
                        "checkpoint_identity_mismatch",
                        row=row,
                        field=field,
                        summary="Checkpoint row and payload identity differ.",
                    )
                )

    def _verify_decoded_chain(
        self,
        checkpoints: list[CheckpointSnapshot],
        errors: list[CheckpointVerificationIssue],
    ) -> None:
        expected_session = checkpoints[0].session_id
        expected_run = checkpoints[0].run_id
        previous: CheckpointSnapshot | None = None
        terminal_seen = False
        for checkpoint in checkpoints:
            if (
                checkpoint.session_id != expected_session
                or checkpoint.run_id != expected_run
            ):
                errors.append(
                    _issue(
                        "checkpoint_identity_mismatch",
                        checkpoint=checkpoint,
                        field="session_id/run_id",
                        summary="Checkpoint chain identity is inconsistent.",
                    )
                )
            expected_status = _BOUNDARY_STATUS.get(checkpoint.boundary)
            if expected_status is not None and checkpoint.run_status is not expected_status:
                errors.append(
                    _issue(
                        "checkpoint_terminal_status_mismatch",
                        checkpoint=checkpoint,
                        field="run_status",
                        summary="Terminal boundary and run status disagree.",
                    )
                )
            if (
                expected_status is None
                and checkpoint.run_status is not RunStatus.RUNNING
            ):
                errors.append(
                    _issue(
                        "checkpoint_boundary_status_mismatch",
                        checkpoint=checkpoint,
                        field="run_status",
                        summary="Non-terminal boundary has terminal status.",
                    )
                )
            if terminal_seen:
                errors.append(
                    _issue(
                        "checkpoint_terminal_regression",
                        checkpoint=checkpoint,
                        field="boundary",
                        summary="A checkpoint appears after a terminal boundary.",
                    )
                )
            if checkpoint.boundary in _TERMINAL_BOUNDARIES:
                terminal_seen = True
            if previous is not None:
                if (
                    previous.run_status in TERMINAL_STATUSES
                    and checkpoint.run_status is not previous.run_status
                ):
                    errors.append(
                        _issue(
                            "run_status_regression",
                            checkpoint=checkpoint,
                            field="run_status",
                            summary="Run status regressed from a terminal state.",
                        )
                    )
                self._verify_tool_ledger(previous, checkpoint, errors)
                self._verify_skill(previous, checkpoint, errors)
                self._verify_artifacts(previous, checkpoint, errors)
                if (
                    isinstance(previous, CheckpointSnapshotV2)
                    and isinstance(checkpoint, CheckpointSnapshotV2)
                    and checkpoint.context_revision < previous.context_revision
                ):
                    errors.append(
                        _issue(
                            "checkpoint_context_revision_regression",
                            checkpoint=checkpoint,
                            field="context_revision",
                            summary="RunContext revision regressed.",
                        )
                    )
            previous = checkpoint

    @staticmethod
    def _verify_source_run(
        snapshot: ReadOnlyRecoverySnapshot,
        latest: CheckpointSnapshot,
        errors: list[CheckpointVerificationIssue],
    ) -> None:
        run = snapshot.get_run(latest.run_id)
        if run is None:
            errors.append(
                _issue(
                    "run_not_found",
                    checkpoint=latest,
                    summary="Source run row is missing.",
                )
            )
            return
        persisted_status = {
            "success": RunStatus.SUCCEEDED.value,
        }.get(str(run["status"]), str(run["status"]))
        if persisted_status != latest.run_status.value:
            errors.append(
                _issue(
                    "run_status_mismatch",
                    checkpoint=latest,
                    field="run_status",
                    summary="Source run status and latest checkpoint differ.",
                )
            )

    @staticmethod
    def _verify_tool_ledger(
        previous: CheckpointSnapshot,
        current: CheckpointSnapshot,
        errors: list[CheckpointVerificationIssue],
    ) -> None:
        previous_records = {item.tool_call_id: item for item in previous.tool_calls}
        current_records = {item.tool_call_id: item for item in current.tool_calls}
        for tool_call_id, old in previous_records.items():
            new = current_records.get(tool_call_id)
            if new is None:
                errors.append(
                    _issue(
                        "tool_record_disappeared",
                        checkpoint=current,
                        field="tool_calls",
                        summary="A ToolCall record disappeared from the ledger.",
                    )
                )
                continue
            if _tool_identity(old) != _tool_identity(new):
                errors.append(
                    _issue(
                        "tool_ledger_regression",
                        checkpoint=current,
                        field="tool_calls",
                        summary="A ToolCall identity changed across checkpoints.",
                    )
                )
            if not _tool_status_can_advance(old.status, new.status):
                errors.append(
                    _issue(
                        "tool_ledger_regression",
                        checkpoint=current,
                        field="tool_calls.status",
                        summary="A ToolCall status regressed or changed illegally.",
                    )
                )
            if new.revision < old.revision:
                errors.append(
                    _issue(
                        "tool_ledger_regression",
                        checkpoint=current,
                        field="tool_calls.revision",
                        summary="A ToolCall revision regressed.",
                    )
                )
            if (
                old.status in TERMINAL_TOOL_STATUSES
                and old.model_dump(mode="json") != new.model_dump(mode="json")
            ):
                errors.append(
                    _issue(
                        "tool_ledger_regression",
                        checkpoint=current,
                        field="tool_calls",
                        summary="A terminal ToolCall record changed.",
                    )
                )

    @staticmethod
    def _verify_skill(
        previous: CheckpointSnapshot,
        current: CheckpointSnapshot,
        errors: list[CheckpointVerificationIssue],
    ) -> None:
        old = previous.active_skill
        new = current.active_skill
        if old is not None and new is None:
            errors.append(
                _issue(
                    "skill_revision_regression",
                    checkpoint=current,
                    field="active_skill",
                    summary="Active Skill disappeared from the chain.",
                )
            )
            return
        if old is None or new is None:
            return
        if new.activation_revision < old.activation_revision:
            errors.append(
                _issue(
                    "skill_revision_regression",
                    checkpoint=current,
                    field="active_skill.activation_revision",
                    summary="Active Skill revision regressed.",
                )
            )
        elif (
            new.activation_revision == old.activation_revision
            and new.model_dump(mode="json") != old.model_dump(mode="json")
        ):
            errors.append(
                _issue(
                    "skill_revision_regression",
                    checkpoint=current,
                    field="active_skill",
                    summary="Active Skill changed without a new revision.",
                )
            )

    @staticmethod
    def _verify_artifacts(
        previous: CheckpointSnapshot,
        current: CheckpointSnapshot,
        errors: list[CheckpointVerificationIssue],
    ) -> None:
        old_refs = {item.artifact_id: item for item in previous.artifact_refs}
        new_refs = {item.artifact_id: item for item in current.artifact_refs}
        for artifact_id, old in old_refs.items():
            new = new_refs.get(artifact_id)
            if new is None:
                errors.append(
                    _issue(
                        "artifact_reference_regression",
                        checkpoint=current,
                        field="artifact_refs",
                        summary="Artifact reference disappeared from the chain.",
                    )
                )
            elif (
                old.content_hash != new.content_hash
                or old.artifact_type != new.artifact_type
            ):
                errors.append(
                    _issue(
                        "artifact_fingerprint_regression",
                        checkpoint=current,
                        field="artifact_refs",
                        summary="Artifact identity changed across checkpoints.",
                    )
                )


def _parse_payload_object(
    row: CheckpointRowEnvelope,
    errors: list[CheckpointVerificationIssue],
) -> dict[str, Any] | None:
    try:
        value = json.loads(row.payload_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(value, dict):
        errors.append(
            _issue(
                "checkpoint_json_corrupt",
                row=row,
                field="payload_json",
                summary="Checkpoint payload is not a JSON object.",
            )
        )
        return None
    return value


def _raw_datetime_is_utc(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() == timedelta(0)


def _datetime_text_equal(left: Any, right: Any) -> bool:
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return datetime.fromisoformat(left.replace("Z", "+00:00")) == datetime.fromisoformat(
            right.replace("Z", "+00:00")
        )
    except ValueError:
        return False


def _tool_identity(record: ToolCallRecord) -> tuple[Any, ...]:
    return (
        record.tool_call_id,
        record.step_id,
        record.parent_model_call_id,
        record.session_id,
        record.run_id,
        record.tool_name,
        record.normalized_arguments_hash,
        record.permission_classification,
        record.side_effect_class,
        record.proposed_at,
        record.idempotency_key,
    )


def _tool_status_can_advance(
    previous: ToolCallStatus,
    current: ToolCallStatus,
) -> bool:
    if previous is current:
        return True
    if previous in TERMINAL_TOOL_STATUSES:
        return False
    allowed_later = {
        ToolCallStatus.PROPOSED: {
            ToolCallStatus.READY,
            ToolCallStatus.STARTED,
            *TERMINAL_TOOL_STATUSES,
        },
        ToolCallStatus.READY: {
            ToolCallStatus.STARTED,
            ToolCallStatus.SUCCEEDED,
            ToolCallStatus.FAILED,
            ToolCallStatus.CANCELLED,
        },
        ToolCallStatus.STARTED: set(TERMINAL_TOOL_STATUSES)
        - {ToolCallStatus.REJECTED},
    }
    return current in allowed_later.get(previous, set())


def _issue(
    code: str,
    *,
    row: CheckpointRowEnvelope | None = None,
    checkpoint: CheckpointSnapshot | None = None,
    field: str | None = None,
    summary: str,
) -> CheckpointVerificationIssue:
    return CheckpointVerificationIssue(
        code=code,
        checkpoint_id=(
            row.checkpoint_id
            if row is not None
            else checkpoint.checkpoint_id if checkpoint is not None else None
        ),
        sequence=(
            row.sequence
            if row is not None
            else checkpoint.sequence if checkpoint is not None else None
        ),
        field=field,
        summary=summary,
    )
