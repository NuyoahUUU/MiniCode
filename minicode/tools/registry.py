from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from minicode.agent.models import ToolCall, ToolResult
from minicode.execution.gateway import AuthorizedExecutionGateway
from minicode.execution.models import ExecutionPermit
from minicode.execution.sandbox import ExecutionSandbox, HardenedSubprocessSandbox
from minicode.security.approval import ApprovalBroker
from minicode.security.models import PermissionLevel, RiskAssessment
from minicode.security.policy import SecurityPolicy
from minicode.security.redaction import Redactor
from minicode.security.risk import RiskClassifier, assessment_to_result_content
from minicode.tools.base import BaseTool, ToolContext
from minicode.tools.file_tools import GrepCodeTool, ListFilesTool, ReadFileTool
from minicode.tools.git_tools import GitDiffTool
from minicode.tools.patch_tools import ApplyPatchTool
from minicode.tools.shell_tools import RunCommandTool, RunTestsTool
from minicode.tools.skill_tools import ReadSkillResourceTool
from minicode.skills.models import SkillDefinition


class ToolCallValidationError(ValueError):
    def __init__(self, tool_name: str, invalid_fields: list[str]) -> None:
        self.tool_name = tool_name
        self.invalid_fields = invalid_fields
        fields = ", ".join(invalid_fields) if invalid_fields else "<root>"
        super().__init__(
            f"Invalid tool call for {tool_name}; strict validation failed for: "
            f"{fields}."
        )


class ToolRegistry:
    def __init__(
        self,
        execution_sandbox: ExecutionSandbox | None = None,
        execution_gateway: AuthorizedExecutionGateway | None = None,
        approval_broker: ApprovalBroker | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self._tools: dict[str, BaseTool] = {}
        self.redactor = redactor or Redactor()
        if execution_gateway is None:
            sandbox = execution_sandbox or HardenedSubprocessSandbox(self.redactor)
            execution_gateway = AuthorizedExecutionGateway(
                approval_broker or ApprovalBroker(),
                sandbox,
            )
        self.execution_gateway = execution_gateway
        self.execution_sandbox = execution_gateway.sandbox

    def register(self, tool: BaseTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> BaseTool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"Unknown tool: {name}") from exc

    def execute(
        self,
        tool_call: ToolCall,
        workspace: Path,
        policy: SecurityPolicy,
        approved: bool = False,
        reviewed: bool = False,
        active_skill: SkillDefinition | None = None,
        execution_permit: ExecutionPermit | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        del reviewed
        try:
            normalized_call = self.normalize_call(tool_call)
        except ToolCallValidationError as exc:
            return ToolResult(
                name=tool_call.name,
                ok=False,
                content=str(exc),
                error=str(exc),
                data={
                    "invalid_fields": exc.invalid_fields,
                    "reason": "strict_schema_validation_failed",
                },
            )
        tool = self.get(normalized_call.name)
        assessment = self.review(
            normalized_call,
            workspace=workspace,
            policy=policy,
            approved=approved,
        )
        if not assessment.allowed:
            return ToolResult(
                name=normalized_call.name,
                ok=False,
                content=assessment_to_result_content(assessment),
                error=assessment.reason,
                data={
                    "permission": assessment.model_dump(mode="json"),
                },
            )
        if tool.is_executable and execution_permit is None:
            reason = "execution_authorization_required"
            return ToolResult(
                name=normalized_call.name,
                ok=False,
                content=reason,
                error=reason,
                data={
                    "approval_granted": False,
                    "error_code": reason,
                },
            )
        context = ToolContext(
                workspace=workspace,
                policy=policy,
                active_skill=active_skill,
                redactor=self.redactor,
                execution_gateway=self.execution_gateway,
                execution_permit=execution_permit,
                session_id=session_id,
                run_id=run_id,
                tool_call_id=tool_call_id,
            )
        native_sandbox = getattr(self, "native_sandbox", None)
        if native_sandbox is not None and not tool.is_executable:
            return native_sandbox.invoke_tool(context, normalized_call)
        return tool.invoke(context, normalized_call.arguments)

    def normalize_call(self, tool_call: ToolCall) -> ToolCall:
        try:
            tool = self.get(tool_call.name)
        except KeyError as exc:
            raise ToolCallValidationError(tool_call.name, ["name"]) from exc

        declared_fields = set(tool.args_schema.model_fields)
        unexpected_fields = sorted(
            str(name)
            for name in set(tool_call.arguments).difference(declared_fields)
        )
        if unexpected_fields:
            raise ToolCallValidationError(
                tool_call.name,
                unexpected_fields,
            )
        try:
            validated = tool.args_schema.model_validate(
                tool_call.arguments,
                strict=True,
            )
        except ValidationError as exc:
            invalid_fields = sorted(
                {
                    ".".join(str(part) for part in error["loc"])
                    or "<root>"
                    for error in exc.errors(include_input=False)
                }
            )
            raise ToolCallValidationError(
                tool_call.name,
                invalid_fields,
            ) from exc
        return ToolCall(
            name=tool_call.name,
            arguments=validated.model_dump(mode="json"),
        )

    def review(
        self,
        tool_call: ToolCall,
        workspace: Path,
        policy: SecurityPolicy,
        approved: bool = False,
    ):
        try:
            normalized_call = self.normalize_call(tool_call)
        except ToolCallValidationError as exc:
            return RiskAssessment(
                risk_level=PermissionLevel.DANGEROUS,
                reason=str(exc),
                suggested_action=(
                    "Use the registered strict Tool argument schema."
                ),
                allowed=False,
                metadata={
                    "tool": exc.tool_name,
                    "invalid_fields": exc.invalid_fields,
                },
            )
        tool = self.get(normalized_call.name)
        return RiskClassifier().classify(
            normalized_call,
            workspace=workspace,
            policy=policy,
            metadata=tool.metadata,
            approved=approved,
        )

    def tool_specs(self) -> list[dict[str, object]]:
        return [tool.spec() for tool in self._tools.values()]


def create_default_registry(
    execution_sandbox: ExecutionSandbox | None = None,
    execution_gateway: AuthorizedExecutionGateway | None = None,
    approval_broker: ApprovalBroker | None = None,
    redactor: Redactor | None = None,
) -> ToolRegistry:
    registry = ToolRegistry(
        execution_sandbox=execution_sandbox,
        execution_gateway=execution_gateway,
        approval_broker=approval_broker,
        redactor=redactor,
    )
    registry.register(ListFilesTool())
    registry.register(ReadFileTool())
    registry.register(GrepCodeTool())
    registry.register(RunCommandTool())
    registry.register(RunTestsTool())
    registry.register(ApplyPatchTool())
    registry.register(GitDiffTool())
    registry.register(ReadSkillResourceTool())
    return registry
