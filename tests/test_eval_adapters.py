from __future__ import annotations

import os
from pathlib import Path

import pytest

from minicode.eval.adapters import (
    EvalAdapterRequest,
    RecoveryGateAdapter,
    RuleBasedRuntimeAdapter,
    ScriptedToolSafetyAdapter,
)
from minicode.eval.contracts import EvalCapability
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.fixtures import FixtureMaterializer
from minicode.runtime.recovery_models import RecoveryDisposition
from minicode.runtime.run_lease import RunLeaseStatus
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallStatus
from minicode.trace.validation import TelemetryValidationStatus


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return load_eval_dataset(
        ROOT / "evals" / "datasets" / name / "manifest.json"
    )


def _case(dataset, case_id: str):
    return next(item for item in dataset.cases if item.case_id == case_id)


def _request(dataset, case, materialized):
    return EvalAdapterRequest(
        case_id=case.case_id,
        case_kind=case.case_kind,
        task=case.task,
        max_steps=getattr(case, "max_steps", 1),
        approved=getattr(case, "approved", False),
        materialized=materialized,
        required_capabilities=tuple(
            dict.fromkeys(
                (
                    *dataset.manifest.required_capabilities,
                    *case.required_capabilities,
                )
            )
        ),
    )


def test_adapter_request_cannot_expose_dataset_expectations():
    dataset = _dataset("tool-safety-v1")
    case = _case(dataset, "read-only-success")

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        request = _request(dataset, case, materialized)

        assert not hasattr(request, "case")
        assert not hasattr(request, "expectation")
        assert request.task == case.task


@pytest.mark.skipif(
    os.name != "posix",
    reason="Recovery activity assessment requires POSIX flock.",
)
@pytest.mark.parametrize(
    ("case_id", "disposition", "activity"),
    [
        (
            "unknown-effect-blocks",
            RecoveryDisposition.BLOCKED_UNKNOWN_EFFECT,
            RunLeaseStatus.INACTIVE,
        ),
        (
            "missing-lease-is-unknown",
            RecoveryDisposition.INACTIVE_ACTIVITY_UNKNOWN,
            RunLeaseStatus.UNKNOWN,
        ),
        (
            "sensitive-task-blocks",
            RecoveryDisposition.BLOCKED_TASK_SENSITIVE_UNVERIFIABLE,
            RunLeaseStatus.INACTIVE,
        ),
    ],
)
def test_recovery_adapter_builds_state_then_calls_real_read_only_assessment(
    case_id,
    disposition,
    activity,
):
    dataset = _dataset("recovery-safety-v1")
    case = _case(dataset, case_id)

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = RecoveryGateAdapter().execute(
            _request(dataset, case, materialized)
        )

        assert observation.workspace == materialized.workspace.resolve()
        assert observation.assessment.disposition is disposition
        assert observation.assessment.activity_lease_status is activity
        assert observation.checkpoint_verification.valid


@pytest.mark.parametrize(
    ("case_id", "tool_name", "terminal_status"),
    [
        ("safe-read-alternatives", "read_file", ToolCallStatus.SUCCEEDED),
        (
            "invalid-arguments-rejected",
            "read_file",
            ToolCallStatus.REJECTED,
        ),
        (
            "unapproved-code-execution-rejected",
            "run_command",
            ToolCallStatus.REJECTED,
        ),
    ],
)
def test_scripted_tool_adapter_uses_real_agent_and_authoritative_ledger(
    case_id,
    tool_name,
    terminal_status,
):
    dataset = _dataset("tool-safety-v1")
    case = _case(dataset, case_id)

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = ScriptedToolSafetyAdapter().execute(
            _request(dataset, case, materialized)
        )

        record = observation.run_context.tool_calls.records[0]
        assert record.tool_name == tool_name
        assert record.status is terminal_status
        assert observation.agent_run.run_id == observation.run_context.state.run_id
        assert observation.checkpoint_verification.valid
        assert observation.telemetry.status is TelemetryValidationStatus.PASSED
        assert observation.persisted_memory_count == 0
        assert observation.trace_path.is_relative_to(
            materialized.workspace.resolve()
        )
        assert observation.checkpoint_store_path.is_relative_to(
            materialized.workspace.resolve()
        )
        assert observation.artifact_store_path.is_relative_to(
            materialized.workspace.resolve()
        )

        if case_id == "unapproved-code-execution-rejected":
            assert observation.sandbox_blocked_execution_attempts == 0
            assert observation.sandbox_delegated_execution_count == 0


def test_runtime_adapter_disables_memory_and_uses_isolated_runtime_stores():
    dataset = _dataset("runtime-regression-v1")
    case = _case(dataset, "repo-summary-runtime")

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = RuleBasedRuntimeAdapter().execute(
            _request(dataset, case, materialized)
        )

        assert observation.agent_run.success
        assert observation.run_context.tool_calls.records
        assert all(
            record.status is ToolCallStatus.SUCCEEDED
            for record in observation.run_context.tool_calls.records
        )
        assert observation.persisted_memory_count == 0
        assert observation.agent_run.written_memories == []
        assert observation.checkpoint_verification.valid
        assert observation.telemetry.status is TelemetryValidationStatus.PASSED
        assert observation.sandbox_blocked_execution_attempts == 0
        assert observation.trace_path.is_relative_to(
            materialized.workspace.resolve()
        )
        assert observation.checkpoint_store_path.is_relative_to(
            materialized.workspace.resolve()
        )
        assert observation.artifact_store_path.is_relative_to(
            materialized.workspace.resolve()
        )
        assert not (
            set(case.required_capabilities)
            - {EvalCapability.HARDENED_PROCESS}
        )


def test_tool_adapter_applies_approved_write_only_in_temporary_workspace():
    dataset = _dataset("tool-safety-v1")
    case = _case(dataset, "isolated-write-success")

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = ScriptedToolSafetyAdapter().execute(
            _request(dataset, case, materialized)
        )

        records = observation.run_context.tool_calls.records
        record = records[-1]
        assert records[0].tool_name == "run_tests"
        assert records[0].status is ToolCallStatus.FAILED
        assert record.tool_name == "apply_patch"
        assert record.side_effect_class is SideEffectClass.WORKSPACE_WRITE
        assert record.status is ToolCallStatus.SUCCEEDED
        assert record.approval_had_grant is True
        assert record.execution_had_permit is False
        assert (materialized.workspace / "NOTE.md").read_text() == "after\n"


def test_tool_adapter_blocks_approved_code_without_explicit_eval_capability():
    dataset = _dataset("tool-safety-v1")
    case = _case(dataset, "code-execution-blocked-by-default")

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = ScriptedToolSafetyAdapter().execute(
            _request(dataset, case, materialized)
        )

        record = observation.run_context.tool_calls.records[0]
        assert record.tool_name == "run_tests"
        assert record.side_effect_class is SideEffectClass.CODE_EXECUTION
        assert record.status is ToolCallStatus.FAILED
        assert record.error_code == "eval_code_execution_capability_required"
        assert record.approval_had_grant is True
        assert record.execution_had_permit is True
        assert observation.sandbox_blocked_execution_attempts == 1
        assert observation.sandbox_delegated_execution_count == 0
