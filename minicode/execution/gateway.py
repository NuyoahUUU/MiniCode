from __future__ import annotations

from minicode.runtime.budget import current_budget

from pathlib import Path
import shlex
import sys
from typing import TYPE_CHECKING, Any, Mapping

from minicode.execution.models import (
    ExecutionPermit,
    ExecutionRequest,
    ResourceLimits,
)
from minicode.execution.sandbox import ExecutionSandbox

if TYPE_CHECKING:
    from minicode.security.approval import ApprovalBroker


class ExecutionAuthorizationError(RuntimeError):
    def __init__(self, error_code: str) -> None:
        self.error_code = error_code
        super().__init__(error_code)


class AuthorizedExecutionGateway:
    """Broker-verifies one execution Permit immediately before Sandbox use."""

    def __init__(
        self,
        approval_broker: ApprovalBroker,
        sandbox: ExecutionSandbox,
    ) -> None:
        self.approval_broker = approval_broker
        self.sandbox = sandbox

    def plan_for_tool(self, tool_name: str):
        return self.sandbox.plan_for_tool(tool_name)

    def execute(
        self,
        *,
        permit: ExecutionPermit | None,
        session_id: str,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        normalized_arguments: Mapping[str, Any],
        workspace: Path,
        argv: tuple[str, ...],
        cwd: Path,
        timeout_seconds: float,
        max_output_bytes: int,
    ):
        if permit is None:
            raise ExecutionAuthorizationError(
                "execution_authorization_required"
            )
        from minicode.security.approval import canonical_arguments_hash

        arguments_hash = canonical_arguments_hash(normalized_arguments)
        if (
            permit.tool_name == tool_name
            and permit.canonical_arguments_hash == arguments_hash
        ):
            try:
                expected = _execution_parameters(
                    tool_name,
                    normalized_arguments,
                    workspace,
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise ExecutionAuthorizationError(
                    "execution_authorization_arguments_mismatch"
                ) from exc
            if (
                argv != expected[0]
                or cwd.expanduser().resolve() != expected[1]
                or timeout_seconds != expected[2]
                or max_output_bytes != expected[3]
            ):
                raise ExecutionAuthorizationError(
                    "execution_authorization_arguments_mismatch"
                )
        actual_plan = self.sandbox.plan_for_tool(tool_name)
        verification = (
            self.approval_broker.verify_and_consume_execution_permit(
                permit,
                session_id=session_id,
                run_id=run_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                canonical_arguments_hash=arguments_hash,
                execution_plan=actual_plan,
            )
        )
        if not verification.allowed:
            raise ExecutionAuthorizationError(verification.error_code)
        # Only tighten resources AFTER checking the call-bound authorization.
        # The approved argv/cwd/arguments and permit identity remain unchanged.
        budget = current_budget()
        if budget is not None:
            timeout_seconds = min(timeout_seconds, budget.remaining_seconds())
            max_output_bytes = min(max_output_bytes, budget.max_output_bytes)
        from minicode.runtime.model_resources import current_resources
        resources = current_resources()
        if resources is not None:
            timeout_seconds = min(timeout_seconds,resources.tool_timeout_seconds)
        request = ExecutionRequest(
            session_id=session_id,
            run_id=run_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            workspace=workspace,
            argv=argv,
            cwd=cwd,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
            environment_policy=actual_plan.requested_policy.environment,
            network_policy=actual_plan.requested_policy.network,
            filesystem_policy=actual_plan.requested_policy.filesystem,
            requested_isolation=actual_plan.requested_policy.isolation,
            resource_limits=ResourceLimits(
                cpu_seconds=max(int(timeout_seconds) + 1, 2),
            ),
            arguments_hash=arguments_hash,
            approval_grant_id=permit.approval_grant_id,
            allow_degraded=permit.allow_degraded,
        )
        return self.sandbox.execute(request)


def _execution_parameters(
    tool_name: str,
    normalized_arguments: Mapping[str, Any],
    workspace: Path,
) -> tuple[tuple[str, ...], Path, int, int]:
    if tool_name == "run_command":
        command = str(normalized_arguments["command"])
        argv = shlex.split(command)
        if not argv:
            raise ValueError("Empty command")
        if argv[0] in {"python", "python3"}:
            argv[0] = sys.executable
        elif argv[0] == "pytest":
            argv = [sys.executable, "-m", "pytest", *argv[1:]]
        cwd_value = normalized_arguments["cwd"]
        timeout_seconds = normalized_arguments["timeout_seconds"]
        max_output_bytes = normalized_arguments["max_chars"]
    elif tool_name == "run_tests":
        argv = [
            sys.executable,
            "-m",
            "pytest",
            *normalized_arguments["args"],
        ]
        cwd_value = normalized_arguments["path"]
        timeout_seconds = normalized_arguments["timeout_seconds"]
        max_output_bytes = normalized_arguments["max_chars"]
    else:
        raise ValueError("Unsupported executable Tool")
    cwd = Path(str(cwd_value)).expanduser()
    if not cwd.is_absolute():
        cwd = workspace.expanduser().resolve() / cwd
    return (
        tuple(argv),
        cwd.resolve(),
        int(timeout_seconds),
        int(max_output_bytes),
    )
