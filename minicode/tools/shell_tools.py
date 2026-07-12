from __future__ import annotations

import shlex
import sys

from pydantic import BaseModel, Field

from minicode.agent.models import ToolResult
from minicode.execution.gateway import ExecutionAuthorizationError
from minicode.execution.models import policy_to_dict
from minicode.security.models import PermissionLevel, ToolMetadata, ToolRiskProfile
from minicode.tools.base import BaseTool, ToolContext


class RunCommandArgs(BaseModel):
    command: str
    cwd: str = "."
    timeout_seconds: int = Field(default=10, ge=1, le=60)
    max_chars: int = Field(default=12000, ge=1, le=50000)


class RunCommandTool(BaseTool):
    name = "run_command"
    description = "Run a safe local command inside the workspace."
    args_schema = RunCommandArgs
    is_executable = True
    metadata = ToolMetadata(
        permission_level=PermissionLevel.DANGEROUS,
        is_destructive=True,
        approval_required=True,
        risk_profile=ToolRiskProfile.SHELL_COMMAND,
        risk_notes="Command risk is classified dynamically from the validated argv.",
    )

    def run(self, context: ToolContext, args: RunCommandArgs) -> ToolResult:
        cwd = context.policy.resolve_workspace_path(args.cwd)
        if not cwd.exists() or not cwd.is_dir():
            raise NotADirectoryError(args.cwd)
        context.policy.validate_command(args.command, cwd)
        argv = shlex.split(args.command)
        if not argv:
            raise ValueError("Empty command")
        if argv[0] in {"python", "python3"}:
            argv[0] = sys.executable
        elif argv[0] == "pytest":
            argv = [sys.executable, "-m", "pytest", *argv[1:]]
        execution = _execute(
            context,
            tool_name=self.name,
            arguments=args.model_dump(mode="json"),
            argv=tuple(argv),
            cwd=cwd,
            timeout_seconds=args.timeout_seconds,
            max_output_bytes=args.max_chars,
        )
        return ToolResult(
            name=self.name,
            ok=execution.return_code == 0 and not execution.timed_out,
            content=execution.combined_output,
            data={
                "command": context.redactor.redact_text(args.command).sanitized,
                "cwd": str(cwd),
                "returncode": execution.return_code,
                **_execution_data(execution),
            },
            error=(
                None
                if execution.return_code == 0 and not execution.timed_out
                else execution.combined_output
            ),
        )


class RunTestsArgs(BaseModel):
    path: str = "."
    args: list[str] = Field(default_factory=lambda: ["-q"])
    timeout_seconds: int = Field(default=30, ge=1, le=180)
    max_chars: int = Field(default=20000, ge=1, le=80000)


class RunTestsTool(BaseTool):
    name = "run_tests"
    description = "Run pytest inside the workspace and summarize the result."
    args_schema = RunTestsArgs
    is_executable = True
    metadata = ToolMetadata(
        permission_level=PermissionLevel.CODE_EXECUTION,
        approval_required=True,
        risk_profile=ToolRiskProfile.TEST_COMMAND,
        risk_notes="Runs the fixed python -m pytest command inside the workspace.",
    )

    def run(self, context: ToolContext, args: RunTestsArgs) -> ToolResult:
        cwd = context.policy.resolve_workspace_path(args.path)
        if not cwd.exists() or not cwd.is_dir():
            raise NotADirectoryError(args.path)
        context.policy.validate_pytest_args(args.args, cwd)
        command = [sys.executable, "-m", "pytest", *args.args]
        execution = _execute(
            context,
            tool_name=self.name,
            arguments=args.model_dump(mode="json"),
            argv=tuple(command),
            cwd=cwd,
            timeout_seconds=args.timeout_seconds,
            max_output_bytes=args.max_chars,
        )
        summary = _pytest_summary(
            execution.combined_output,
            execution.return_code if execution.return_code is not None else 1,
        )
        return ToolResult(
            name=self.name,
            ok=execution.return_code == 0 and not execution.timed_out,
            content=execution.combined_output,
            data={
                "command": " ".join(command),
                "cwd": str(cwd),
                "returncode": execution.return_code,
                "summary": summary,
                **_execution_data(execution),
            },
            error=(
                None
                if execution.return_code == 0 and not execution.timed_out
                else summary
            ),
        )


def _execute(
    context: ToolContext,
    *,
    tool_name: str,
    arguments: dict[str, object],
    argv: tuple[str, ...],
    cwd,
    timeout_seconds: int,
    max_output_bytes: int,
):
    gateway = context.execution_gateway
    permit = context.execution_permit
    if gateway is None or permit is None:
        raise ExecutionAuthorizationError("execution_authorization_required")
    if (
        context.session_id is None
        or context.run_id is None
        or context.tool_call_id is None
    ):
        raise ExecutionAuthorizationError(
            "execution_authorization_identity_mismatch"
        )
    return gateway.execute(
        permit=permit,
        session_id=context.session_id,
        run_id=context.run_id,
        tool_call_id=context.tool_call_id,
        tool_name=tool_name,
        normalized_arguments=arguments,
        workspace=context.workspace,
        argv=argv,
        cwd=cwd,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
    )


def _execution_data(execution) -> dict[str, object]:
    return {
        "truncated": execution.output_truncated,
        "timed_out": execution.timed_out,
        "termination_reason": execution.termination_reason,
        "duration_seconds": execution.duration_seconds,
        "isolation_level": execution.isolation_level.value,
        "requested_isolation": execution.requested_isolation.value,
        "backend_name": execution.backend_name,
        "capabilities": execution.capabilities.__dict__,
        "requested_execution_policy": policy_to_dict(
            execution.requested_policy
        ),
        "effective_execution_policy": policy_to_dict(
            execution.effective_policy
        ),
        "unavailable_protections": list(execution.unavailable_protections),
        "remaining_risk": execution.remaining_risk,
        "redaction_count": execution.redaction_count,
        "redaction_categories": list(execution.redaction_categories),
        "process_tree_reaped": execution.process_tree_reaped,
        "temporary_root_cleaned": execution.temporary_root_cleaned,
    }


def _pytest_summary(output: str, returncode: int) -> str:
    interesting: list[str] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        lower = stripped.lower()
        if (
            "failed" in lower
            or "passed" in lower
            or "error" in lower
            or stripped.startswith("E   ")
            or stripped.startswith("FAILED ")
        ):
            interesting.append(stripped)
    if interesting:
        return " | ".join(_shorten(line) for line in interesting[-6:])
    return "pytest passed" if returncode == 0 else "pytest failed"


def _shorten(text: str, limit: int = 240) -> str:
    return text if len(text) <= limit else text[: limit - 15] + "... truncated ..."
