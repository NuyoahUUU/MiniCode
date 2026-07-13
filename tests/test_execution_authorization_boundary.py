from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import sys
import threading

import pytest

from minicode.agent.loop import Agent
from minicode.agent.models import ToolCall
from minicode.execution.gateway import (
    AuthorizedExecutionGateway,
    ExecutionAuthorizationError,
)
from minicode.execution.models import (
    EnvironmentPolicy,
    ExecutionBackendCapabilities,
    ExecutionPlan,
    ExecutionPolicy,
    ExecutionResult,
    FilesystemPolicy,
    IsolationLevel,
    NetworkPolicy,
    policy_to_dict,
)
from minicode.security.approval import (
    ApprovalBroker,
    ApprovalOrigin,
    ApprovalRequest,
    canonical_arguments_hash,
)
from minicode.security.policy import SecurityPolicy
from minicode.tools.base import ToolContext
from minicode.tools.registry import ToolRegistry
from minicode.tools.shell_tools import RunCommandTool, RunTestsTool


def _capabilities() -> ExecutionBackendCapabilities:
    return ExecutionBackendCapabilities(
        environment_isolation=True,
        temporary_home=True,
        cwd_containment=True,
        process_group_termination=True,
        cpu_limit=True,
        memory_limit=False,
        process_count_limit=True,
        output_limit=True,
        network_isolation=False,
        filesystem_read_only_isolation=False,
        writable_overlay=False,
        symlink_safe_workspace_isolation=False,
    )


def _run_command_plan() -> ExecutionPlan:
    policy = ExecutionPolicy(
        isolation=IsolationLevel.HARDENED_PROCESS,
        environment=EnvironmentPolicy.MINIMAL,
        network=NetworkPolicy.INHERIT,
        filesystem=FilesystemPolicy.WORKSPACE_CWD,
    )
    return ExecutionPlan(
        requested_policy=policy,
        effective_policy=policy,
        unavailable_protections=(),
        remaining_risk="host access remains",
    )


def _run_tests_plan() -> ExecutionPlan:
    requested = ExecutionPolicy(
        isolation=IsolationLevel.STRICT,
        environment=EnvironmentPolicy.MINIMAL,
        network=NetworkPolicy.DENY,
        filesystem=FilesystemPolicy.READ_ONLY_WORKSPACE,
    )
    effective = ExecutionPolicy(
        isolation=IsolationLevel.HARDENED_PROCESS,
        environment=EnvironmentPolicy.MINIMAL,
        network=NetworkPolicy.INHERIT,
        filesystem=FilesystemPolicy.WORKSPACE_CWD,
    )
    return ExecutionPlan(
        requested_policy=requested,
        effective_policy=effective,
        unavailable_protections=(
            "network_isolation",
            "filesystem_read_only_isolation",
            "symlink_safe_workspace_isolation",
        ),
        remaining_risk="host access remains",
    )


class RecordingSandbox:
    backend_name = "recording"

    def __init__(self) -> None:
        self.calls = []
        self.plans = {
            "run_command": _run_command_plan(),
            "run_tests": _run_tests_plan(),
        }
        self.raise_on_execute = False
        self._lock = threading.Lock()

    def capabilities(self):
        return _capabilities()

    def plan_for_tool(self, tool_name: str) -> ExecutionPlan:
        return self.plans[tool_name]

    def execute(self, request):
        with self._lock:
            self.calls.append(request)
        if self.raise_on_execute:
            raise RuntimeError("recording sandbox failed")
        plan = self.plans[request.tool_name]
        return ExecutionResult(
            argv_summary="fake (1 args)",
            return_code=0,
            stdout="ok",
            stderr="",
            combined_output="ok",
            timed_out=False,
            output_truncated=False,
            duration_seconds=0.0,
            termination_reason="completed",
            requested_isolation=plan.requested_policy.isolation,
            isolation_level=plan.effective_policy.isolation,
            backend_name=self.backend_name,
            capabilities=_capabilities(),
            requested_policy=plan.requested_policy,
            effective_policy=plan.effective_policy,
            unavailable_protections=plan.unavailable_protections,
            remaining_risk=plan.remaining_risk,
            redaction_count=0,
            redaction_categories=(),
            process_tree_reaped=True,
            temporary_root="/tmp/fake",
            temporary_root_cleaned=True,
        )


class DriftingRecordingSandbox(RecordingSandbox):
    def __init__(self) -> None:
        super().__init__()
        self.plan_calls = 0

    def plan_for_tool(self, tool_name: str) -> ExecutionPlan:
        self.plan_calls += 1
        plan = self.plans[tool_name]
        if self.plan_calls == 1:
            return plan
        return replace(
            plan,
            effective_policy=replace(
                plan.effective_policy,
                isolation=IsolationLevel.NONE,
            ),
        )


def _request(
    *,
    now: datetime,
    tool_name: str,
    arguments: dict[str, object],
    plan: ExecutionPlan,
    session_id: str = "sess_one",
    run_id: str = "run_one",
    tool_call_id: str = "tool_one",
) -> ApprovalRequest:
    return ApprovalRequest(
        session_id=session_id,
        run_id=run_id,
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        risk_level="CODE_EXECUTION",
        reason="Execution requires a bound permit.",
        arguments_summary="redacted summary",
        canonical_arguments_hash=canonical_arguments_hash(arguments),
        requested_execution_policy=policy_to_dict(plan.requested_policy),
        effective_execution_policy=policy_to_dict(plan.effective_policy),
        requested_isolation_level=plan.requested_policy.isolation.value,
        effective_isolation_level=plan.effective_policy.isolation.value,
        unavailable_protections=list(plan.unavailable_protections),
        degraded=plan.degraded,
        created_at=now,
        expires_at=now + timedelta(minutes=5),
    )


def _permit(
    broker: ApprovalBroker,
    sandbox: RecordingSandbox,
    *,
    tool_name: str = "run_command",
    arguments: dict[str, object] | None = None,
    origin: ApprovalOrigin = ApprovalOrigin.EXPLICIT_USER,
):
    normalized = arguments or {
        "command": "echo ok",
        "cwd": ".",
        "timeout_seconds": 10,
        "max_chars": 12000,
    }
    now = datetime(2026, 7, 12, tzinfo=timezone.utc)
    request = _request(
        now=now,
        tool_name=tool_name,
        arguments=normalized,
        plan=sandbox.plan_for_tool(tool_name),
    )
    grant = broker.issue(request, origin=origin)
    return broker.issue_execution_permit(grant), normalized


def _tool_context(tmp_path: Path, sandbox: RecordingSandbox) -> ToolContext:
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    return ToolContext(
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        execution_gateway=AuthorizedExecutionGateway(broker, sandbox),
    )


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        (RunTestsTool(), {"path": "."}),
        (RunCommandTool(), {"command": "echo ok"}),
    ],
)
def test_direct_executable_tool_without_permit_fails_before_sandbox(
    tmp_path,
    tool,
    arguments,
):
    sandbox = RecordingSandbox()

    result = tool.invoke(_tool_context(tmp_path, sandbox), arguments)

    assert result.ok is False
    assert result.data["error_code"] == "execution_authorization_required"
    assert sandbox.calls == []


def test_direct_executable_tool_rejects_schema_coercion_before_gateway(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    context = ToolContext(
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        execution_gateway=AuthorizedExecutionGateway(broker, sandbox),
        execution_permit=permit,
        session_id="sess_one",
        run_id="run_one",
        tool_call_id="tool_one",
    )

    result = RunCommandTool().invoke(
        context,
        {**arguments, "timeout_seconds": "10"},
    )

    assert result.ok is False
    assert sandbox.calls == []
    assert broker.execution_permit_status(permit.permit_id) == "issued"


def test_direct_executable_tool_rejects_unknown_fields_before_gateway(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    context = ToolContext(
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        execution_gateway=AuthorizedExecutionGateway(broker, sandbox),
        execution_permit=permit,
        session_id="sess_one",
        run_id="run_one",
        tool_call_id="tool_one",
    )

    result = RunCommandTool().invoke(
        context,
        {**arguments, "unexpected": "ignored before P0.1"},
    )

    assert result.ok is False
    assert sandbox.calls == []
    assert broker.execution_permit_status(permit.permit_id) == "issued"


def test_registry_approved_bool_without_permit_cannot_execute(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    registry = ToolRegistry(
        execution_gateway=AuthorizedExecutionGateway(broker, sandbox)
    )
    registry.register(RunTestsTool())

    result = registry.execute(
        ToolCall(name="run_tests", arguments={"path": "."}),
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        approved=True,
    )

    assert result.ok is False
    assert result.data["error_code"] == "execution_authorization_required"
    assert sandbox.calls == []


def test_fabricated_permit_is_rejected_by_current_broker(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    real_permit, arguments = _permit(broker, sandbox)
    fabricated = replace(real_permit, permit_id="permit_fabricated")
    registry = ToolRegistry(
        execution_gateway=AuthorizedExecutionGateway(broker, sandbox)
    )
    registry.register(RunCommandTool())

    result = registry.execute(
        ToolCall(name="run_command", arguments=arguments),
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        execution_permit=fabricated,
        session_id="sess_one",
        run_id="run_one",
        tool_call_id="tool_one",
    )

    assert fabricated.approval_grant_id == real_permit.approval_grant_id
    assert result.ok is False
    assert result.data["error_code"] == "execution_authorization_unknown"
    assert sandbox.calls == []


def test_registry_actual_identity_must_match_registered_permit(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    registry = ToolRegistry(
        execution_gateway=AuthorizedExecutionGateway(broker, sandbox)
    )
    registry.register(RunCommandTool())

    result = registry.execute(
        ToolCall(name="run_command", arguments=arguments),
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        execution_permit=permit,
        session_id="sess_other",
        run_id="run_one",
        tool_call_id="tool_one",
    )

    assert result.ok is False
    assert (
        result.data["error_code"]
        == "execution_authorization_identity_mismatch"
    )
    assert sandbox.calls == []


def test_expired_permit_is_rejected_before_sandbox(tmp_path):
    now = datetime(2026, 7, 12, tzinfo=timezone.utc)
    current = [now]
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(clock=lambda: current[0])
    permit, arguments = _permit(broker, sandbox)
    current[0] = now + timedelta(minutes=6)

    with pytest.raises(
        ExecutionAuthorizationError,
        match="execution_authorization_expired",
    ):
        AuthorizedExecutionGateway(broker, sandbox).execute(
            permit=permit,
            session_id="sess_one",
            run_id="run_one",
            tool_call_id="tool_one",
            tool_name="run_command",
            normalized_arguments=arguments,
            workspace=tmp_path,
            argv=("echo", "ok"),
            cwd=tmp_path,
            timeout_seconds=10,
            max_output_bytes=12000,
        )

    assert sandbox.calls == []


def test_registered_permit_executes_once_then_replay_fails(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    gateway = AuthorizedExecutionGateway(broker, sandbox)
    kwargs = dict(
        permit=permit,
        session_id="sess_one",
        run_id="run_one",
        tool_call_id="tool_one",
        tool_name="run_command",
        normalized_arguments=arguments,
        workspace=tmp_path,
        argv=("echo", "ok"),
        cwd=tmp_path,
        timeout_seconds=10,
        max_output_bytes=12000,
    )

    result = gateway.execute(**kwargs)
    with pytest.raises(
        ExecutionAuthorizationError,
        match="execution_authorization_consumed",
    ):
        gateway.execute(**kwargs)

    assert result.return_code == 0
    assert len(sandbox.calls) == 1


def test_gateway_rejects_argv_not_derived_from_approved_arguments(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)

    with pytest.raises(
        ExecutionAuthorizationError,
        match="execution_authorization_arguments_mismatch",
    ):
        AuthorizedExecutionGateway(broker, sandbox).execute(
            permit=permit,
            session_id="sess_one",
            run_id="run_one",
            tool_call_id="tool_one",
            tool_name="run_command",
            normalized_arguments=arguments,
            workspace=tmp_path,
            argv=(sys.executable, "-c", "print('changed')"),
            cwd=tmp_path,
            timeout_seconds=10,
            max_output_bytes=12000,
        )

    assert sandbox.calls == []
    assert broker.execution_permit_status(permit.permit_id) == "issued"


@pytest.mark.parametrize(
    ("changed", "error_code"),
    [
        ({"session_id": "sess_other"}, "execution_authorization_identity_mismatch"),
        ({"run_id": "run_other"}, "execution_authorization_identity_mismatch"),
        ({"tool_call_id": "tool_other"}, "execution_authorization_identity_mismatch"),
        ({"tool_name": "run_tests"}, "execution_authorization_identity_mismatch"),
        (
            {"normalized_arguments": {"command": "echo changed"}},
            "execution_authorization_arguments_mismatch",
        ),
    ],
)
def test_permit_is_bound_to_identity_and_normalized_arguments(
    tmp_path,
    changed,
    error_code,
):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    kwargs = dict(
        permit=permit,
        session_id="sess_one",
        run_id="run_one",
        tool_call_id="tool_one",
        tool_name="run_command",
        normalized_arguments=arguments,
        workspace=tmp_path,
        argv=("echo", "ok"),
        cwd=tmp_path,
        timeout_seconds=10,
        max_output_bytes=12000,
    )
    kwargs.update(changed)

    with pytest.raises(ExecutionAuthorizationError, match=error_code):
        AuthorizedExecutionGateway(broker, sandbox).execute(**kwargs)

    assert sandbox.calls == []


@pytest.mark.parametrize(
    "field_update",
    [
        {"canonical_arguments_hash": "f" * 64},
        {"requested_isolation_level": IsolationLevel.NONE},
        {"effective_isolation_level": IsolationLevel.NONE},
        {"allow_degraded": True},
        {"expires_at": datetime(2030, 1, 1, tzinfo=timezone.utc)},
    ],
)
def test_mutated_permit_object_is_not_treated_as_broker_state(
    tmp_path,
    field_update,
):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    mutated = replace(permit, **field_update)

    with pytest.raises(
        ExecutionAuthorizationError,
        match="execution_authorization_unknown",
    ):
        AuthorizedExecutionGateway(broker, sandbox).execute(
            permit=mutated,
            session_id="sess_one",
            run_id="run_one",
            tool_call_id="tool_one",
            tool_name="run_command",
            normalized_arguments=arguments,
            workspace=tmp_path,
            argv=("echo", "ok"),
            cwd=tmp_path,
            timeout_seconds=10,
            max_output_bytes=12000,
        )

    assert sandbox.calls == []


def test_execution_plan_drift_is_rejected_before_sandbox(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    sandbox.plans["run_command"] = replace(
        _run_command_plan(),
        effective_policy=replace(
            _run_command_plan().effective_policy,
            isolation=IsolationLevel.NONE,
        ),
        unavailable_protections=("new_protection_gap",),
    )

    with pytest.raises(
        ExecutionAuthorizationError,
        match="execution_authorization_policy_mismatch",
    ):
        AuthorizedExecutionGateway(broker, sandbox).execute(
            permit=permit,
            session_id="sess_one",
            run_id="run_one",
            tool_call_id="tool_one",
            tool_name="run_command",
            normalized_arguments=arguments,
            workspace=tmp_path,
            argv=("echo", "ok"),
            cwd=tmp_path,
            timeout_seconds=10,
            max_output_bytes=12000,
        )

    assert sandbox.calls == []


def test_agent_trace_records_policy_drift_rejection_category(tmp_path):
    agent = Agent.create(tmp_path)
    sandbox = DriftingRecordingSandbox()
    gateway = AuthorizedExecutionGateway(
        agent.session.approval_broker,
        sandbox,
    )
    agent.session.execution_sandbox = sandbox
    agent.session.execution_gateway = gateway
    agent.session.registry.execution_gateway = gateway
    agent.session.registry.execution_sandbox = sandbox

    result = agent.run("run command pwd", persist_memory=False)

    assert result.steps[0].tool_result is not None
    assert (
        result.steps[0].tool_result.data["error_code"]
        == "execution_authorization_policy_mismatch"
    )
    assert sandbox.calls == []
    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    rejected = [
        event
        for event in events
        if event["event_type"] == "runtime.notice"
        and event["payload"]["code"]
        == "tool_executor.execution_authorization_rejected"
    ]
    assert rejected[-1]["payload"]["outcome"] == (
        "execution_authorization_policy_mismatch"
    )
    assert "normalized_arguments" not in rejected[-1]["payload"]


def test_concurrent_consumers_allow_exactly_one_sandbox_call(tmp_path):
    sandbox = RecordingSandbox()
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    gateway = AuthorizedExecutionGateway(broker, sandbox)
    barrier = threading.Barrier(3)
    outcomes: list[str] = []
    outcome_lock = threading.Lock()

    def consume() -> None:
        barrier.wait()
        try:
            gateway.execute(
                permit=permit,
                session_id="sess_one",
                run_id="run_one",
                tool_call_id="tool_one",
                tool_name="run_command",
                normalized_arguments=arguments,
                workspace=tmp_path,
                argv=("echo", "ok"),
                cwd=tmp_path,
                timeout_seconds=10,
                max_output_bytes=12000,
            )
        except ExecutionAuthorizationError as exc:
            outcome = exc.error_code
        else:
            outcome = "executed"
        with outcome_lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=consume) for _ in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["executed", "execution_authorization_consumed"]
    assert len(sandbox.calls) == 1


def test_sandbox_failure_does_not_restore_consumed_permit(tmp_path):
    sandbox = RecordingSandbox()
    sandbox.raise_on_execute = True
    broker = ApprovalBroker(
        clock=lambda: datetime(2026, 7, 12, tzinfo=timezone.utc)
    )
    permit, arguments = _permit(broker, sandbox)
    gateway = AuthorizedExecutionGateway(broker, sandbox)
    kwargs = dict(
        permit=permit,
        session_id="sess_one",
        run_id="run_one",
        tool_call_id="tool_one",
        tool_name="run_command",
        normalized_arguments=arguments,
        workspace=tmp_path,
        argv=("echo", "ok"),
        cwd=tmp_path,
        timeout_seconds=10,
        max_output_bytes=12000,
    )

    with pytest.raises(RuntimeError, match="recording sandbox failed"):
        gateway.execute(**kwargs)
    with pytest.raises(
        ExecutionAuthorizationError,
        match="execution_authorization_consumed",
    ):
        gateway.execute(**kwargs)

    assert len(sandbox.calls) == 1
