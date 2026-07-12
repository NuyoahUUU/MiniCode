from __future__ import annotations

import pytest

from minicode.runtime.tool_ledger import (
    RecoveryState,
    SideEffectClass,
    ToolCallLedger,
    ToolCallStatus,
)


def _propose(ledger: ToolCallLedger, **updates):
    values = {
        "tool_call_id": "tool_1",
        "step_id": "step_1",
        "parent_model_call_id": "model_1",
        "tool_name": "read_file",
        "normalized_arguments_hash": "a" * 64,
        "sanitized_arguments_summary": "path='README.md'",
        "permission_classification": "READ_ONLY",
        "side_effect_class": SideEffectClass.READ_ONLY,
    }
    values.update(updates)
    return ledger.propose(**values)


def test_tool_call_ledger_accepts_success_lifecycle_and_freezes_snapshots():
    ledger = ToolCallLedger(session_id="sess_1", run_id="run_1")
    proposed = _propose(ledger)
    ready = ledger.mark_ready("tool_1")
    started = ledger.mark_started("tool_1")
    succeeded = ledger.mark_succeeded(
        "tool_1",
        artifact_ids=["art_1"],
        result_fingerprint="b" * 64,
    )

    assert proposed.status is ToolCallStatus.PROPOSED
    assert ready.status is ToolCallStatus.READY
    assert started.status is ToolCallStatus.STARTED
    assert succeeded.status is ToolCallStatus.SUCCEEDED
    assert succeeded.result_ok is True
    assert succeeded.artifact_ids == ("art_1",)
    assert succeeded.revision == 3
    assert ledger.records == (succeeded,)
    with pytest.raises(AttributeError):
        ledger.records.append(succeeded)  # type: ignore[attr-defined]


def test_tool_call_ledger_rejects_duplicates_illegal_transitions_and_terminal_overwrite():
    ledger = ToolCallLedger(session_id="sess_1", run_id="run_1")
    _propose(ledger)

    with pytest.raises(ValueError, match="Duplicate"):
        _propose(ledger)
    with pytest.raises(ValueError, match="Illegal"):
        ledger.mark_started("tool_1")

    ledger.reject(
        "tool_1",
        error_code="permission_denied",
        sanitized_error_summary="Permission denied.",
    )
    with pytest.raises(ValueError, match="terminal"):
        ledger.mark_ready("tool_1")


def test_tool_call_ledger_records_failed_and_rejected_calls_without_raw_arguments():
    ledger = ToolCallLedger(session_id="sess_1", run_id="run_1")
    _propose(
        ledger,
        sanitized_arguments_summary="token=[REDACTED:token]",
    )
    ledger.mark_ready("tool_1")
    ledger.mark_started("tool_1")
    failed = ledger.mark_failed(
        "tool_1",
        error_code="tool_exception",
        sanitized_error_summary="RuntimeError: [REDACTED:api_key]",
        result_fingerprint="c" * 64,
    )

    _propose(
        ledger,
        tool_call_id="tool_2",
        normalized_arguments_hash="d" * 64,
    )
    rejected = ledger.reject(
        "tool_2",
        error_code="strict_schema_validation_failed",
        sanitized_error_summary="Invalid max_chars.",
    )

    assert failed.status is ToolCallStatus.FAILED
    assert failed.result_ok is False
    assert rejected.status is ToolCallStatus.REJECTED
    assert not hasattr(rejected, "raw_arguments")
    assert "secret-value" not in str(ledger.snapshot())


def test_started_without_terminal_is_unknown_effect_and_never_retryable():
    ledger = ToolCallLedger(session_id="sess_1", run_id="run_1")
    _propose(ledger, side_effect_class=SideEffectClass.WORKSPACE_WRITE)
    ledger.mark_ready("tool_1")
    started = ledger.mark_started("tool_1")

    recovery = ledger.classify_recovery_state(started)

    assert started.status is ToolCallStatus.STARTED
    assert recovery.state is RecoveryState.UNKNOWN_EFFECT
    assert recovery.retry_allowed is False


def test_idempotency_key_is_stable_and_binds_all_identity_fields():
    base = ToolCallLedger(session_id="sess_1", run_id="run_1")
    again = ToolCallLedger(session_id="sess_2", run_id="run_1")
    first = _propose(base)
    same = _propose(again)

    assert first.idempotency_key == same.idempotency_key

    variants = []
    for field, value in [
        ("tool_call_id", "tool_2"),
        ("tool_name", "grep_code"),
        ("normalized_arguments_hash", "f" * 64),
    ]:
        ledger = ToolCallLedger(session_id="sess_x", run_id="run_1")
        variants.append(_propose(ledger, **{field: value}).idempotency_key)
    other_run = ToolCallLedger(session_id="sess_x", run_id="run_2")
    variants.append(_propose(other_run).idempotency_key)

    assert all(value != first.idempotency_key for value in variants)


def test_two_ledgers_are_isolated_per_run():
    first = ToolCallLedger(session_id="sess_1", run_id="run_1")
    second = ToolCallLedger(session_id="sess_1", run_id="run_2")
    _propose(first)

    assert len(first.records) == 1
    assert second.records == ()
