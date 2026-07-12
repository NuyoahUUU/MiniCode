from __future__ import annotations

import subprocess

from pydantic import BaseModel, Field

from minicode.agent.models import ToolResult
from minicode.security.models import PermissionLevel, ToolMetadata, ToolRiskProfile
from minicode.security.policy import SecurityError
from minicode.tools.base import BaseTool, ToolContext


class GitDiffArgs(BaseModel):
    path: str = "."
    max_chars: int = Field(default=12000, ge=1, le=50000)


class GitDiffTool(BaseTool):
    name = "git_diff"
    description = "Show the current git diff for the workspace."
    args_schema = GitDiffArgs
    metadata = ToolMetadata(
        permission_level=PermissionLevel.READ_ONLY,
        is_read_only=True,
        is_concurrency_safe=True,
        approval_required=False,
        risk_profile=ToolRiskProfile.WORKSPACE_READ,
        risk_notes="Reads the tracked workspace diff without modifying Git state.",
    )

    def run(self, context: ToolContext, args: GitDiffArgs) -> ToolResult:
        cwd = context.policy.resolve_workspace_path(args.path)
        if not cwd.exists() or not cwd.is_dir():
            raise NotADirectoryError(args.path)

        git = [
            "git",
            "-c",
            "core.fsmonitor=false",
            "--literal-pathspecs",
        ]
        tracked = subprocess.run(
            [*git, "ls-files", "--cached", "-z", "--"],
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if tracked.returncode != 0:
            output = tracked.stdout
            if tracked.stderr:
                output += ("\n" if output else "") + tracked.stderr
            return self._result(
                output=output or "(git ls-files failed without output)",
                returncode=tracked.returncode,
                max_chars=args.max_chars,
                omitted_sensitive_paths=0,
                omitted_filter_paths=0,
            )

        policy_allowed_paths: list[str] = []
        omitted_sensitive_paths = 0
        for relative_path in tracked.stdout.split("\0"):
            if not relative_path:
                continue
            try:
                context.policy.assert_read_allowed(cwd / relative_path)
            except SecurityError:
                omitted_sensitive_paths += 1
                continue
            policy_allowed_paths.append(relative_path)

        allowed_paths: list[str] = []
        omitted_filter_paths = 0
        if policy_allowed_paths:
            attributes = subprocess.run(
                [
                    *git,
                    "check-attr",
                    "-z",
                    "--all",
                    "--",
                    *policy_allowed_paths,
                ],
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            if attributes.returncode != 0:
                output = attributes.stdout
                if attributes.stderr:
                    output += ("\n" if output else "") + attributes.stderr
                return self._result(
                    output=output or "(git check-attr failed without output)",
                    returncode=attributes.returncode,
                    max_chars=args.max_chars,
                    omitted_sensitive_paths=omitted_sensitive_paths,
                    omitted_filter_paths=0,
                )
            fields = attributes.stdout.split("\0")
            if fields and fields[-1] == "":
                fields.pop()
            if len(fields) % 3:
                return self._result(
                    output="(git check-attr returned malformed output)",
                    returncode=1,
                    max_chars=args.max_chars,
                    omitted_sensitive_paths=omitted_sensitive_paths,
                    omitted_filter_paths=0,
                )
            filter_bound_paths = {
                fields[index]
                for index in range(0, len(fields), 3)
                if fields[index + 1] == "filter"
            }
            for relative_path in policy_allowed_paths:
                if relative_path in filter_bound_paths:
                    omitted_filter_paths += 1
                    continue
                allowed_paths.append(relative_path)

        if not allowed_paths:
            message = "(working tree has no tracked diff)"
            if omitted_sensitive_paths or omitted_filter_paths:
                message = "(tracked diffs for policy-blocked paths were omitted)"
            return self._result(
                output=message,
                returncode=0,
                max_chars=args.max_chars,
                omitted_sensitive_paths=omitted_sensitive_paths,
                omitted_filter_paths=omitted_filter_paths,
            )

        completed = subprocess.run(
            [
                *git,
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--ignore-submodules=all",
                "--relative",
                "--",
                *allowed_paths,
            ],
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        output = completed.stdout
        if completed.stderr:
            output += ("\n" if output else "") + completed.stderr
        if completed.returncode == 0 and not output:
            output = "(working tree has no tracked diff)"
        return self._result(
            output=output,
            returncode=completed.returncode,
            max_chars=args.max_chars,
            omitted_sensitive_paths=omitted_sensitive_paths,
            omitted_filter_paths=omitted_filter_paths,
        )

    def _result(
        self,
        *,
        output: str,
        returncode: int,
        max_chars: int,
        omitted_sensitive_paths: int,
        omitted_filter_paths: int,
    ) -> ToolResult:
        truncated = len(output) > max_chars
        if truncated:
            output = output[:max_chars] + "\n... truncated ..."

        return ToolResult(
            name=self.name,
            ok=returncode == 0,
            content=output,
            data={
                "returncode": returncode,
                "truncated": truncated,
                "omitted_sensitive_paths": omitted_sensitive_paths,
                "omitted_filter_paths": omitted_filter_paths,
            },
            error=None if returncode == 0 else output,
        )
