from __future__ import annotations

import shlex
from pathlib import Path
from minicode.agent.models import ToolCall
from minicode.security.models import (
    PermissionLevel,
    RiskAssessment,
    ToolMetadata,
    ToolRiskProfile,
)
from minicode.security.policy import SecurityError, SecurityPolicy


WRITE_COMMANDS = {
    "mkdir",
    "touch",
}

SAFE_READ_COMMANDS = {
    "echo",
    "pwd",
    "which",
}

class RiskClassifier:
    """Small rule-based permission classifier for tool calls."""

    def classify(
        self,
        tool_call: ToolCall,
        *,
        workspace: Path,
        policy: SecurityPolicy,
        metadata: ToolMetadata,
        approved: bool = False,
    ) -> RiskAssessment:
        profile = metadata.risk_profile
        if profile == ToolRiskProfile.BLOCKED:
            return self._blocked_tool(tool_call, workspace, metadata.risk_notes)
        if profile == ToolRiskProfile.WORKSPACE_READ:
            if (
                metadata.permission_level != PermissionLevel.READ_ONLY
                or not metadata.is_read_only
            ):
                return self._blocked_tool(
                    tool_call,
                    workspace,
                    "Workspace-read metadata is incomplete or inconsistent.",
                )
            return self._classify_read_tool(tool_call, policy)
        if profile == ToolRiskProfile.TEST_COMMAND:
            if metadata.permission_level != PermissionLevel.CODE_EXECUTION:
                return self._blocked_tool(
                    tool_call,
                    workspace,
                    "Test-command metadata has an invalid permission baseline.",
                )
            return self._classify_workspace_command_tool(
                tool_call,
                policy,
                approved=approved,
            )
        if profile == ToolRiskProfile.PATCH:
            if metadata.permission_level != PermissionLevel.WORKSPACE_WRITE:
                return self._blocked_tool(
                    tool_call,
                    workspace,
                    "Patch metadata has an invalid permission baseline.",
                )
            return self._classify_apply_patch(tool_call, policy, approved=approved)
        if profile == ToolRiskProfile.SHELL_COMMAND:
            return self._classify_command(tool_call, policy, approved=approved)
        return self._blocked_tool(
            tool_call,
            workspace,
            f"Unsupported tool risk profile: {profile}",
        )

    @staticmethod
    def _blocked_tool(
        tool_call: ToolCall,
        workspace: Path,
        reason: str,
    ) -> RiskAssessment:
        return RiskAssessment(
            risk_level=PermissionLevel.DANGEROUS,
            reason=reason,
            suggested_action="Register the tool with explicit permission rules before use.",
            allowed=False,
            metadata={"tool": tool_call.name, "workspace": str(workspace)},
        )

    def _classify_read_tool(
        self,
        tool_call: ToolCall,
        policy: SecurityPolicy,
    ) -> RiskAssessment:
        path_value = tool_call.arguments.get("path", ".")
        try:
            policy.resolve_workspace_path(str(path_value))
        except SecurityError as exc:
            return RiskAssessment(
                risk_level=PermissionLevel.DANGEROUS,
                reason=str(exc),
                suggested_action="Use a path inside the workspace and avoid sensitive files.",
                allowed=False,
                metadata={"path": path_value},
            )
        return RiskAssessment(
            risk_level=PermissionLevel.READ_ONLY,
            reason="Read-only workspace access approved.",
            suggested_action="Proceed.",
            allowed=True,
            metadata={"path": path_value},
        )

    def _classify_workspace_command_tool(
        self,
        tool_call: ToolCall,
        policy: SecurityPolicy,
        *,
        approved: bool,
    ) -> RiskAssessment:
        path_value = tool_call.arguments.get("path", ".")
        try:
            cwd = policy.resolve_workspace_path(str(path_value))
            raw_args = tool_call.arguments.get("args", ["-q"])
            if not isinstance(raw_args, list):
                raise SecurityError("Pytest args must be a list")
            policy.validate_pytest_args(
                [str(item) for item in raw_args],
                cwd,
            )
        except SecurityError as exc:
            return RiskAssessment(
                risk_level=PermissionLevel.DANGEROUS,
                reason=str(exc),
                suggested_action="Use a workspace-local test path.",
                allowed=False,
                metadata={"path": path_value},
            )
        if not approved:
            return RiskAssessment(
                risk_level=PermissionLevel.CODE_EXECUTION,
                reason=(
                    "Workspace pytest code executes with current-user host "
                    "filesystem and network access; explicit approval is required."
                ),
                suggested_action=(
                    "Approve this single call only after reviewing the degraded "
                    "HARDENED_PROCESS isolation policy."
                ),
                allowed=False,
                approval_required=True,
                metadata={"path": path_value},
            )
        return RiskAssessment(
            risk_level=PermissionLevel.CODE_EXECUTION,
            reason="Workspace pytest code execution received call-bound approval.",
            suggested_action="Proceed through the configured execution boundary.",
            allowed=True,
            approval_required=True,
            metadata={"path": path_value},
        )

    def _classify_apply_patch(
        self,
        tool_call: ToolCall,
        policy: SecurityPolicy,
        *,
        approved: bool,
    ) -> RiskAssessment:
        path_value = tool_call.arguments.get("path", ".")
        dry_run = bool(tool_call.arguments.get("dry_run", True))
        try:
            policy.resolve_workspace_path(str(path_value))
        except SecurityError as exc:
            return RiskAssessment(
                risk_level=PermissionLevel.DANGEROUS,
                reason=str(exc),
                suggested_action="Patch only files inside the workspace.",
                allowed=False,
                metadata={"path": path_value, "dry_run": dry_run},
            )
        if dry_run:
            return RiskAssessment(
                risk_level=PermissionLevel.READ_ONLY,
                reason="Patch preview is read-only.",
                suggested_action="Proceed.",
                allowed=True,
                metadata={"path": path_value, "dry_run": dry_run},
            )
        if not approved:
            return RiskAssessment(
                risk_level=PermissionLevel.WORKSPACE_WRITE,
                reason="Applying a patch writes to the workspace and requires approval.",
                suggested_action="Re-run with --yes to apply the patch.",
                allowed=False,
                approval_required=True,
                metadata={"path": path_value, "dry_run": dry_run},
            )
        return RiskAssessment(
            risk_level=PermissionLevel.WORKSPACE_WRITE,
            reason="Workspace patch application approved.",
            suggested_action="Proceed.",
            allowed=True,
            approval_required=True,
            metadata={"path": path_value, "dry_run": dry_run},
        )

    def _classify_command(
        self,
        tool_call: ToolCall,
        policy: SecurityPolicy,
        *,
        approved: bool,
    ) -> RiskAssessment:
        command = str(tool_call.arguments.get("command", ""))
        cwd = str(tool_call.arguments.get("cwd", "."))
        try:
            resolved_cwd = policy.resolve_workspace_path(cwd)
            policy.validate_command(command, resolved_cwd)
            tokens = shlex.split(command)
            executable = Path(tokens[0]).name if tokens else ""
            if executable == "pytest":
                policy.validate_pytest_args(tokens[1:], resolved_cwd)
            elif (
                executable in {"python", "python3"}
                and len(tokens) >= 3
                and tokens[1:3] == ["-m", "pytest"]
            ):
                policy.validate_pytest_args(tokens[3:], resolved_cwd)
        except SecurityError as exc:
            return RiskAssessment(
                risk_level=PermissionLevel.DANGEROUS,
                reason=str(exc),
                suggested_action="Refuse execution and rewrite the command safely.",
                allowed=False,
                metadata={"command": command, "cwd": cwd},
            )

        permission = self._command_permission(command)
        if permission == PermissionLevel.DANGEROUS:
            return RiskAssessment(
                risk_level=permission,
                reason="Command executable or invocation form is not allowlisted.",
                suggested_action=(
                    "Use a built-in Tool or an explicitly supported safe command."
                ),
                allowed=False,
                metadata={"command": command, "cwd": cwd},
            )
        if permission in {
            PermissionLevel.WORKSPACE_WRITE,
            PermissionLevel.CODE_EXECUTION,
        } and not approved:
            return RiskAssessment(
                risk_level=permission,
                reason=(
                    "Command execution requires explicit call-bound approval."
                    if permission is PermissionLevel.CODE_EXECUTION
                    else "Workspace write command requires explicit approval."
                ),
                suggested_action="Re-run with --yes if this action is intended.",
                allowed=False,
                approval_required=True,
                metadata={"command": command, "cwd": cwd},
            )
        return RiskAssessment(
            risk_level=permission,
            reason="Command passed security policy.",
            suggested_action="Proceed.",
            allowed=True,
            approval_required=permission
            in {PermissionLevel.WORKSPACE_WRITE, PermissionLevel.CODE_EXECUTION},
            metadata={"command": command, "cwd": cwd},
        )

    @staticmethod
    def _command_permission(command: str) -> PermissionLevel:
        parts = command.strip().split()
        executable = Path(parts[0]).name if parts else ""
        if executable == "pytest":
            return PermissionLevel.CODE_EXECUTION
        if executable in {"python", "python3"}:
            if "--version" in parts or "-V" in parts:
                return PermissionLevel.COMMAND_SAFE
            if len(parts) >= 3 and parts[1:3] == ["-m", "pytest"]:
                return PermissionLevel.CODE_EXECUTION
            return PermissionLevel.DANGEROUS
        if executable in SAFE_READ_COMMANDS:
            return PermissionLevel.COMMAND_SAFE
        if executable in WRITE_COMMANDS:
            return PermissionLevel.WORKSPACE_WRITE
        return PermissionLevel.DANGEROUS


def assessment_to_result_content(assessment: RiskAssessment) -> str:
    return (
        f"Permission denied: {assessment.risk_level}. "
        f"{assessment.reason} Suggested action: {assessment.suggested_action}"
    )
