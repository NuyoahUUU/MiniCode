from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


BUILTIN_SKILLS: list[dict[str, Any]] = [
    {
        "name": "repo_summary",
        "description": "Summarize repository structure, entry points, tests, and runtime shape.",
        "intent": "Use when the user asks for a repo overview, project summary, architecture summary, or file structure explanation.",
        "tags": ["repo", "summary", "summarize", "structure", "architecture", "overview", "项目", "总结", "结构"],
        "tools": [
            "list_files",
            "read_file",
            "grep_code",
            "git_diff",
            "read_skill_resource",
        ],
        "permission": "read_only",
        "boundary": "Only inspect files inside the workspace; do not modify files or run arbitrary commands.",
        "examples": [
            "summarize this repo",
            "帮我总结这个项目",
            "解释一下项目结构",
        ],
    },
    {
        "name": "fix_pytest",
        "description": "Analyze pytest failures and propose a focused repair plan.",
        "intent": "Use when tests fail, pytest reports errors, or the user asks for debugging and fix suggestions.",
        "tags": ["pytest", "test", "failure", "debug", "fix", "修复", "报错", "失败", "测试"],
        "tools": [
            "run_tests",
            "list_files",
            "read_file",
            "grep_code",
            "apply_patch",
            "git_diff",
            "read_skill_resource",
        ],
        "permission": "workspace_command",
        "boundary": "May run safe test commands inside the workspace only; must obey the security policy before shell execution.",
        "examples": [
            "帮我修复 pytest 报错",
            "pytest is failing, find the cause",
            "fix the failing tests",
        ],
    },
    {
        "name": "code_review",
        "description": "Review current code changes using git diff and nearby source context.",
        "intent": "Use when the user asks for code review, change review, risk analysis, or diff inspection.",
        "tags": ["review", "diff", "git", "change", "审查", "代码审查", "改动", "风险"],
        "tools": [
            "git_diff",
            "read_file",
            "grep_code",
            "read_skill_resource",
        ],
        "permission": "read_only",
        "boundary": "Only inspect tracked changes and relevant source context; do not edit files.",
        "examples": [
            "帮我审查这次改动",
            "review my git diff",
            "检查这次代码变更有没有风险",
        ],
    },
    {
        "name": "write_doc",
        "description": "Generate README and documentation improvement suggestions.",
        "intent": "Use when the user asks to write docs, improve README, explain usage, or produce project documentation.",
        "tags": ["doc", "docs", "readme", "documentation", "文档", "说明", "教程"],
        "tools": [
            "list_files",
            "read_file",
            "grep_code",
            "read_skill_resource",
        ],
        "permission": "read_only",
        "boundary": "Inspect project files and suggest documentation content; writing files should be explicit in later phases.",
        "examples": [
            "帮我写 README",
            "generate documentation suggestions",
            "补充项目使用说明",
            "fix the documentation",
        ],
    },
    {
        "name": "file_list",
        "description": "List files under a workspace path with the read-only file tool.",
        "intent": "Use for simple file listings, recursive listings, or listing files under a workspace-relative path.",
        "tags": ["list", "files", "recursive", "directory", "目录", "文件列表"],
        "tools": ["list_files"],
        "permission": "read_only",
        "boundary": "List non-sensitive files inside the workspace without executing shell commands.",
        "examples": [
            "list files",
            "list files recursively",
            "list files under src/",
        ],
    },
    {
        "name": "file_read",
        "description": "Read a requested workspace-relative text file with read-only tools.",
        "intent": "Use when the user asks to read, show, view, or cat a named workspace-relative file.",
        "tags": ["read", "show", "view", "cat", "file", "读取", "查看文件"],
        "tools": ["list_files", "read_file"],
        "permission": "read_only",
        "boundary": "List and read non-sensitive files inside the workspace without executing shell commands.",
        "examples": [
            "read example.py",
            "read a file and then list all files",
            "show docs/guide.md",
            "cat README.md",
        ],
    },
    {
        "name": "safe_shell",
        "description": "Run a safe command inside the workspace through the security policy.",
        "intent": "Use when the user explicitly asks to run a local shell command, install check, test command, or CLI command.",
        "tags": ["shell", "command", "terminal", "run", "execute", "命令", "执行", "终端"],
        "tools": ["run_command"],
        "permission": "workspace_command",
        "boundary": "Commands must stay inside the workspace and pass blocked-pattern checks for sudo, rm -rf, curl pipes, sensitive files, and external paths.",
        "examples": [
            "运行 pytest",
            "run python --version",
            "执行这个安全命令",
        ],
    },
]

BUILTIN_INSTRUCTIONS = {
    "repo_summary": """# Repository Summary

List the workspace root once, then advance to evidence inspection. Read project
rules, dependency metadata, entrypoints, and representative tests with
`read_file`; use `grep_code` for focused symbol location. Do not relist the same
workspace tree with different listing options. Load `assets/summary-template.md`
only when its structure is useful, then produce the final answer from observed
facts.
""",
    "fix_pytest": """# Fix Pytest

1. Run pytest and preserve the real failing output.
2. Use the structured FailureReport to read the failing test and locate a
   non-test source candidate with list/read/grep tools.
3. If no source candidate exists, stop with analysis and do not patch.
4. Preview the patch before requesting approval for a workspace write.
5. Re-run pytest. Only a passing final run may succeed.

Read `references/failure-report.md` when interpreting analyzer fields. Use
`assets/repair-report.md` for the final report. `scripts/summarize_pytest.py` is
a deterministic helper and may run only through reviewed Runtime tools.
""",
    "code_review": """# Code Review

Inspect git diff and nearby source context. Report findings by severity with
specific file evidence. Do not edit files. Read `references/checklist.md` when a
full review checklist is needed.
""",
    "write_doc": """# Write Documentation

Inspect the real project structure and implementation before proposing
documentation. Do not claim features that are absent. Use
`assets/readme-outline.md` when a README outline is requested.
""",
    "file_list": """# List Workspace Files

Use `list_files` once for the requested workspace-relative path. Report the
observed file names directly. Do not use a shell command for file inspection.
""",
    "file_read": """# Read Workspace File

Use `list_files` to verify the requested workspace-relative path, then use
`read_file` for that exact file. Report the observed file content directly. Do
not use a shell command for file inspection.
""",
    "safe_shell": """# Safe Shell

Run only the explicit workspace-local command requested by the user. Every
command remains subject to ToolExecutor, RiskClassifier, PermissionBroker, and
SecurityPolicy. Skill instructions never pre-approve shell execution.
""",
}

BUILTIN_RESOURCES: dict[str, dict[str, str]] = {
    "repo_summary": {
        "assets/summary-template.md": "# Repository Summary\n\n## Structure\n\n## Runtime\n\n## Tests\n",
    },
    "fix_pytest": {
        "references/failure-report.md": (
            "# FailureReport fields\n\nUse test_name, test_file, error_type, "
            "message, traceback, and candidate_source_hints as evidence.\n"
        ),
        "assets/repair-report.md": (
            "# Pytest Repair Report\n\n## Failure\n\n## Source Candidate\n\n"
            "## Patch\n\n## Verification\n"
        ),
        "scripts/summarize_pytest.py": (
            "#!/usr/bin/env python3\n"
            "import sys\n\n"
            "for line in sys.stdin:\n"
            "    if any(term in line.lower() for term in ('failed', 'error', 'assert')):\n"
            "        print(line.rstrip())\n"
        ),
    },
    "code_review": {
        "references/checklist.md": (
            "# Review checklist\n\nCheck correctness, security boundaries, "
            "error handling, tests, and compatibility.\n"
        ),
    },
    "write_doc": {
        "assets/readme-outline.md": (
            "# Project\n\n## Purpose\n\n## Architecture\n\n## Usage\n\n## Tests\n"
        ),
    },
}


def write_builtin_skills(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root.parent / "builtin-skills-lock.json"
    if lock_path.is_symlink():
        raise ValueError("Built-in Skill lock symlink is not allowed.")
    lock = _load_builtin_lock(lock_path)
    for skill in BUILTIN_SKILLS:
        name = str(skill["name"])
        flat_path = root / f"{name}.json"
        package = root / name
        desired_files = _builtin_package_files(skill)
        desired_hash = _files_hash(desired_files)
        previous_hash = lock.get(name)

        if flat_path.is_symlink():
            raise ValueError(f"Skill file symlink is not allowed: {flat_path.name}")
        if package.is_symlink():
            raise ValueError(f"Skill package symlink is not allowed: {name}")
        if flat_path.exists():
            current = flat_path.read_text(encoding="utf-8")
            managed_flat = (
                previous_hash == _content_hash(current)
                or previous_hash is None and _matches_builtin(current, skill)
                or previous_hash is None and _is_known_legacy_builtin(current, skill)
            )
            if not managed_flat:
                continue
            if package.exists():
                continue
            _write_package(package, desired_files)
            flat_path.unlink()
            lock[name] = desired_hash
            continue

        if package.exists():
            current_package_hash = _package_hash(package)
            if previous_hash == current_package_hash:
                _write_package(package, desired_files)
                lock[name] = desired_hash
            elif previous_hash is None and current_package_hash == desired_hash:
                lock[name] = desired_hash
            continue

        _write_package(package, desired_files)
        lock[name] = desired_hash
    _write_builtin_lock(lock_path, lock)


def _builtin_package_files(skill: dict[str, Any]) -> dict[str, str]:
    lines = [
        "---",
        f"name: {skill['name']}",
        f"description: {skill['description']}",
        f"when_to_use: {skill['intent']}",
        "allowed-tools:",
        *[f"  - {name}" for name in skill.get("tools", [])],
        f"permission: {skill['permission']}",
        f"boundary: {skill['boundary']}",
        "tags:",
        *[f"  - {tag}" for tag in skill.get("tags", [])],
        "examples:",
        *[f"  - {example}" for example in skill.get("examples", [])],
        "---",
        BUILTIN_INSTRUCTIONS[str(skill["name"])].strip(),
        "",
    ]
    return {
        "SKILL.md": "\n".join(lines),
        **BUILTIN_RESOURCES.get(str(skill["name"]), {}),
    }


def _write_package(package: Path, files: dict[str, str]) -> None:
    package.mkdir(parents=True, exist_ok=True)
    for relative, content in files.items():
        path = package / relative
        if path.is_symlink():
            raise ValueError(f"Skill resource symlink is not allowed: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _files_hash(files: dict[str, str]) -> str:
    digest = hashlib.sha256()
    for relative, content in sorted(files.items()):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _package_hash(package: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(package.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Skill resource symlink is not allowed: {path}")
        if path.is_file():
            digest.update(path.relative_to(package).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _serialized_skill(skill: dict[str, Any]) -> str:
    return json.dumps(skill, ensure_ascii=True, indent=2) + "\n"


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _load_builtin_lock(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError("Built-in Skill lock must be a JSON object.")
    return {
        str(name): str(content_hash)
        for name, content_hash in loaded.items()
        if isinstance(name, str) and isinstance(content_hash, str)
    }


def _write_builtin_lock(path: Path, lock: dict[str, str]) -> None:
    path.write_text(
        json.dumps(lock, ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _is_known_legacy_builtin(
    content: str,
    current: dict[str, Any],
) -> bool:
    if current.get("name") != "fix_pytest":
        return False
    try:
        loaded = json.loads(content)
    except json.JSONDecodeError:
        return False
    legacy = {
        **current,
        "tools": [
            name
            for name in list(current.get("tools", []))
            if name != "grep_code"
        ],
    }
    return loaded == legacy


def _matches_builtin(content: str, current: dict[str, Any]) -> bool:
    try:
        return json.loads(content) == current
    except json.JSONDecodeError:
        return False
