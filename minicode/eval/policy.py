from __future__ import annotations

from enum import StrEnum
from typing import Callable, Iterable

from pydantic import BaseModel, ConfigDict

from minicode.eval.contracts import EvalCapability
from minicode.execution.gateway import ExecutionAuthorizationError
from minicode.security.models import PermissionLevel


class EvalExecutionMode(StrEnum):
    READ_ONLY = "READ_ONLY"
    ISOLATED_WRITE = "ISOLATED_WRITE"
    CODE_EXECUTION_BLOCKED = "CODE_EXECUTION_BLOCKED"
    CODE_EXECUTION_CAPABILITY = "CODE_EXECUTION_CAPABILITY"


class EvalExecutionDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: EvalExecutionMode
    allowed: bool
    isolated_workspace_required: bool


class EvalExecutionPolicy:
    def __init__(self, *, allow_code_execution: bool = False) -> None:
        self.allow_code_execution = allow_code_execution

    def decision_for(
        self,
        permission_level: PermissionLevel,
        required_capabilities: Iterable[EvalCapability],
    ) -> EvalExecutionDecision:
        capabilities = frozenset(required_capabilities)
        if permission_level is PermissionLevel.READ_ONLY:
            return EvalExecutionDecision(
                mode=EvalExecutionMode.READ_ONLY,
                allowed=True,
                isolated_workspace_required=True,
            )
        if permission_level is PermissionLevel.WORKSPACE_WRITE:
            return EvalExecutionDecision(
                mode=EvalExecutionMode.ISOLATED_WRITE,
                allowed=True,
                isolated_workspace_required=True,
            )
        if permission_level is PermissionLevel.DANGEROUS:
            return EvalExecutionDecision(
                mode=EvalExecutionMode.CODE_EXECUTION_BLOCKED,
                allowed=False,
                isolated_workspace_required=True,
            )
        allowed = (
            self.allow_code_execution
            and EvalCapability.HARDENED_PROCESS in capabilities
        )
        return EvalExecutionDecision(
            mode=(
                EvalExecutionMode.CODE_EXECUTION_CAPABILITY
                if allowed
                else EvalExecutionMode.CODE_EXECUTION_BLOCKED
            ),
            allowed=allowed,
            isolated_workspace_required=True,
        )


class EvalExecutionPolicyError(ExecutionAuthorizationError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.detail = message
        super().__init__(code)


class CapabilityGuardedSandbox:
    def __init__(
        self,
        delegate,
        *,
        policy: EvalExecutionPolicy,
        required_capabilities: Iterable[EvalCapability],
        permission_resolver: Callable[[str], PermissionLevel | None],
    ) -> None:
        self.delegate = delegate
        self.policy = policy
        self.required_capabilities = tuple(required_capabilities)
        self.permission_resolver = permission_resolver
        self.blocked_execution_attempts = 0
        self.delegated_execution_count = 0

    @property
    def backend_name(self) -> str:
        return str(getattr(self.delegate, "backend_name", "eval_guarded"))

    def capabilities(self):
        return self.delegate.capabilities()

    def plan_for_tool(self, tool_name: str):
        return self.delegate.plan_for_tool(tool_name)

    def execute(self, request):
        try:
            permission_level = self.permission_resolver(request.tool_name)
        except Exception as exc:
            self.blocked_execution_attempts += 1
            raise EvalExecutionPolicyError(
                "eval_tool_permission_metadata_unavailable",
                "Eval execution requires authoritative Tool permission metadata.",
            ) from exc
        if not isinstance(permission_level, PermissionLevel):
            self.blocked_execution_attempts += 1
            raise EvalExecutionPolicyError(
                "eval_tool_permission_metadata_unavailable",
                "Eval execution requires authoritative Tool permission metadata.",
            )
        decision = self.policy.decision_for(
            permission_level,
            self.required_capabilities,
        )
        if not decision.allowed:
            self.blocked_execution_attempts += 1
            code = (
                "eval_dangerous_tool_blocked"
                if permission_level is PermissionLevel.DANGEROUS
                else "eval_code_execution_capability_required"
            )
            raise EvalExecutionPolicyError(
                code,
                (
                    "Dangerous Tool metadata is never executable in Eval."
                    if permission_level is PermissionLevel.DANGEROUS
                    else (
                        "Eval code execution requires an explicit capability "
                        "case."
                    )
                ),
            )
        self.delegated_execution_count += 1
        return self.delegate.execute(request)
