from __future__ import annotations

import difflib

from pydantic import BaseModel

from minicode.agent.models import ToolResult
from minicode.security.models import PermissionLevel, ToolMetadata, ToolRiskProfile
from minicode.tools.base import BaseTool, ToolContext


class ApplyPatchArgs(BaseModel):
    path: str
    search: str
    replace: str
    dry_run: bool = True
    description: str = ""


class ApplyPatchTool(BaseTool):
    name = "apply_patch"
    description = "Preview or apply a simple search/replace patch inside the workspace."
    args_schema = ApplyPatchArgs
    metadata = ToolMetadata(
        permission_level=PermissionLevel.WORKSPACE_WRITE,
        is_destructive=True,
        approval_required=True,
        risk_profile=ToolRiskProfile.PATCH,
        risk_notes="Preview is read-only; applying a patch requires approval.",
    )

    def run(self, context: ToolContext, args: ApplyPatchArgs) -> ToolResult:
        path = context.policy.resolve_workspace_path(args.path)
        context.policy.assert_read_allowed(path)
        if not path.exists():
            raise FileNotFoundError(args.path)
        if not path.is_file():
            raise IsADirectoryError(args.path)

        original = path.read_text(encoding="utf-8", errors="replace")
        if args.search not in original:
            if args.replace in original:
                rel = path.relative_to(context.workspace).as_posix()
                return ToolResult(
                    name=self.name,
                    ok=True,
                    content=f"No patch needed; replacement is already present in {rel}.",
                    data={
                        "changed_files": [],
                        "applied": False,
                        "already_applied": True,
                        "diff": "",
                    },
                )
            raise ValueError("Search text was not found; patch cannot be applied safely")

        updated = original.replace(args.search, args.replace, 1)
        rel_path = path.relative_to(context.workspace).as_posix()
        diff = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                updated.splitlines(keepends=True),
                fromfile=f"a/{rel_path}",
                tofile=f"b/{rel_path}",
            )
        )
        if not args.dry_run:
            path.write_text(updated, encoding="utf-8")
        status = "Patch applied" if not args.dry_run else "Patch preview"
        content = "\n".join(
            [
                f"{status}: {args.description or rel_path}",
                f"changed_files: {rel_path}",
                "diff:",
                diff,
            ]
        )
        return ToolResult(
            name=self.name,
            ok=True,
            content=content,
            data={
                "changed_files": [rel_path],
                "applied": not args.dry_run,
                "already_applied": False,
                "diff": diff,
            },
        )
