from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from minicode.agent.models import AgentStep, LLMResponse, ToolCall
from minicode.agent.planner import PlannerState
from minicode.context.builder import ContextBuilder
from minicode.llm.base import BaseLLM, TextDeltaCallback
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.models import (
    MemoryAnalysis,
    MemoryAnalysisCandidate,
    MemoryCandidate,
    MemoryCategory,
    MemoryOperation,
    MemoryStatus,
    MemoryType,
)
from minicode.skills.intent import is_basic_greeting


class RuleBasedLLM(BaseLLM):
    """Deterministic offline planner for demos and tests."""

    provider_name = "rule_based"
    model_name = None

    def classify_intent(self, task: str) -> str:
        if self._explicit_memory_candidates(task):
            return "memory"
        return "conversation" if is_basic_greeting(task) else "workspace_task"

    def analyze_memory(
        self,
        task: str,
        answer: str | None = None,
    ) -> MemoryAnalysis:
        del answer
        candidates = self._explicit_memory_candidates(task)
        if not candidates:
            return MemoryAnalysis(operation=MemoryOperation.NONE)
        candidate = candidates[0]
        if candidate.memory_type not in {
            MemoryType.USER_FACT,
            MemoryType.USER_PREFERENCE,
            MemoryType.PROJECT_DECISION,
            MemoryType.LONG_LIVED_CONSTRAINT,
        }:
            return MemoryAnalysis(operation=MemoryOperation.NONE)
        try:
            if candidate.status is MemoryStatus.FORGOTTEN:
                return MemoryAnalysis(
                    operation=MemoryOperation.FORGET,
                    query=candidate.semantic_key,
                    category=self._memory_category(candidate.memory_type),
                )
            return MemoryAnalysis(
                operation=MemoryOperation.REMEMBER,
                category=self._memory_category(candidate.memory_type),
                candidates=[
                    MemoryAnalysisCandidate(
                        memory_type=MemoryType(candidate.memory_type),
                        content=candidate.content,
                        semantic_key=candidate.semantic_key,
                        scope=candidate.scope,
                        confidence=1.0,
                        importance=candidate.importance,
                        explicit=True,
                    )
                ],
            )
        except ValidationError:
            return MemoryAnalysis(operation=MemoryOperation.NONE)

    @staticmethod
    def _memory_category(memory_type: MemoryType | str) -> MemoryCategory:
        if memory_type in {MemoryType.USER_FACT, MemoryType.USER_PREFERENCE}:
            return MemoryCategory.PERSONAL
        return MemoryCategory.PROJECT

    @staticmethod
    def _explicit_memory_candidates(task: str) -> list[MemoryCandidate]:
        return MemoryExtractor().extract_success(
            task=task,
            source_trace_id="conversation",
            selected_skill=None,
            steps=[],
            final_answer="",
        )

    def next_response(
        self,
        task: str,
        context: str,
        steps: list[AgentStep],
        tools: list[dict[str, Any]],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        if not tools:
            greeting = self._offline_greeting(task)
            if greeting is not None:
                return LLMResponse(
                    thought="Answer a basic greeting locally in offline mode.",
                    final_answer=greeting,
                )
            return LLMResponse(
                thought=(
                    "No MiniCode skill matched; return a no-tool fallback answer."
                ),
                final_answer=(
                    "No matching MiniCode skill is available for this request. "
                    "Enable the configured Kimi provider for open conversation."
                ),
            )
        if self._is_fix_pytest_task(task):
            return self._next_fix_pytest_response(task, context, steps)
        tool_names = self._tool_names(tools)
        if tool_names == {"run_command"}:
            return self._next_safe_shell_response(task, steps)
        if tool_names == {"list_files"}:
            return self._next_file_list_response(task, steps)
        if tool_names == {"list_files", "read_file"}:
            return self._next_file_read_response(task, steps)
        if "git_diff" in tool_names and "list_files" not in tool_names:
            if not PlannerState(steps).has_called("git_diff"):
                return LLMResponse(
                    thought="Inspect the current git diff for the requested review.",
                    tool_call=ToolCall(
                        name="git_diff",
                        arguments={"path": "."},
                    ),
                )
            return LLMResponse(
                thought="The review observation is available; summarize it.",
                final_answer=ContextBuilder.from_context_string(context).summarize(
                    task,
                    steps,
                ),
            )

        state = PlannerState(steps)
        files = state.files_from_last_list()

        if not state.has_called("list_files"):
            return LLMResponse(
                thought="Inspect the repository file tree before deciding what to read.",
                tool_call=ToolCall(
                    name="list_files",
                    arguments={"path": ".", "max_files": 160},
                ),
            )

        readme = self._find_file(files, "README.md")
        if readme and not state.has_called("read_file", readme):
            return LLMResponse(
                thought="Read the README to understand the project positioning.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": readme, "max_chars": 10000},
                ),
            )

        pyproject = self._find_file(files, "pyproject.toml")
        if pyproject and not state.has_called("read_file", pyproject):
            return LLMResponse(
                thought="Read packaging metadata to identify dependencies and entry points.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": pyproject, "max_chars": 10000},
                ),
            )

        if not state.has_called("grep_code"):
            return LLMResponse(
                thought="Search for main Python symbols to summarize the runtime shape.",
                tool_call=ToolCall(
                    name="grep_code",
                    arguments={
                        "path": ".",
                        "pattern": r"^(class|def)\s+|app\s*=\s*typer\.Typer",
                        "max_results": 80,
                    },
                ),
            )

        if not state.has_called("git_diff"):
            return LLMResponse(
                thought="Check the current git diff as part of repository observation.",
                tool_call=ToolCall(name="git_diff", arguments={"path": "."}),
            )

        summary = ContextBuilder.from_context_string(context).summarize(task, steps)
        return LLMResponse(
            thought="Enough observations are available; produce the final repository summary.",
            final_answer=summary,
        )

    @staticmethod
    def _offline_greeting(task: str) -> str | None:
        if not is_basic_greeting(task):
            return None
        return (
            "你好！我是 MiniCode 的离线运行时。"
            "你可以让我总结项目、查看文件、运行 pytest，或审查 git diff。"
        )

    def _next_file_list_response(
        self,
        task: str,
        steps: list[AgentStep],
    ) -> LLMResponse:
        path = self._requested_list_path(task)
        if not steps:
            return LLMResponse(
                thought="List the requested workspace path with the read-only tool.",
                tool_call=ToolCall(
                    name="list_files",
                    arguments={"path": path, "max_files": 160},
                ),
            )
        result = steps[-1].tool_result
        if result is None or result.name != "list_files":
            return LLMResponse(
                thought="No file-list observation is available.",
                final_answer="The requested file listing produced no result.",
            )
        return LLMResponse(
            thought="The file-list observation is available; report it directly.",
            final_answer=f"Files under {path}:\n\n{result.content}",
        )

    def _next_file_read_response(
        self,
        task: str,
        steps: list[AgentStep],
    ) -> LLMResponse:
        target = self._requested_file_path(task)
        state = PlannerState(steps)
        if not state.has_called("list_files"):
            return LLMResponse(
                thought="List workspace files before reading the requested path.",
                tool_call=ToolCall(
                    name="list_files",
                    arguments={"path": ".", "max_files": 160},
                ),
            )
        if target and not state.has_called("read_file", target):
            return LLMResponse(
                thought=f"Read the requested workspace file {target}.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": target, "max_chars": 10000},
                ),
            )
        if target:
            for step in reversed(steps):
                result = step.tool_result
                if (
                    result is not None
                    and result.name == "read_file"
                    and result.data.get("path") == target
                ):
                    return LLMResponse(
                        thought="The requested file observation is available.",
                        final_answer=f"Content of {target}:\n\n{result.content}",
                    )
        return LLMResponse(
            thought="The requested path was not present in the workspace listing.",
            final_answer=f"The requested workspace file was not found: {target or '(missing path)' }.",
        )

    def _next_safe_shell_response(
        self,
        task: str,
        steps: list[AgentStep],
    ) -> LLMResponse:
        command = self._safe_shell_command(task)
        if not command:
            return LLMResponse(
                thought="The offline safe-shell request did not contain a command.",
                final_answer="No safe shell command was provided.",
            )
        if not steps:
            return LLMResponse(
                thought="Submit the requested command to Runtime security review.",
                tool_call=ToolCall(
                    name="run_command",
                    arguments={"command": command, "cwd": "."},
                ),
            )

        result = steps[-1].tool_result
        if result is None:
            return LLMResponse(
                thought="The command produced no observation.",
                final_answer="The safe shell command produced no result.",
            )
        status = "completed" if result.ok else "was refused or failed"
        return LLMResponse(
            thought="The command observation is available; report it without retrying.",
            final_answer=f"Safe shell command {status}.\n\n{result.content}",
        )

    @staticmethod
    def _tool_names(tools: list[dict[str, Any]]) -> set[str]:
        return {
            str(tool.get("name"))
            for tool in tools
            if isinstance(tool.get("name"), str)
        }

    @staticmethod
    def _safe_shell_command(task: str) -> str:
        stripped = task.strip()
        lowered = stripped.lower()
        for prefix in ("run safe shell command", "run command", "/safe-shell"):
            if lowered.startswith(prefix):
                return stripped[len(prefix) :].strip()
        return ""

    @staticmethod
    def _requested_list_path(task: str) -> str:
        match = re.search(
            r"\b(?:under|in)\s+([\w./-]+)",
            task,
            flags=re.IGNORECASE,
        )
        if match and match.group(1).lower() not in {"current", "the"}:
            return match.group(1).rstrip(".,:;")
        return "."

    @staticmethod
    def _requested_file_path(task: str) -> str | None:
        match = re.search(
            r"\b(?:read|show|view|cat)\s+([\w./-]+)",
            task,
            flags=re.IGNORECASE,
        )
        if match is None:
            return None
        return match.group(1).rstrip(".,:;")

    def _next_fix_pytest_response(
        self,
        task: str,
        context: str,
        steps: list[AgentStep],
    ) -> LLMResponse:
        state = PlannerState(steps)
        run_tests_count = self._tool_count(steps, "run_tests")

        if run_tests_count == 0:
            return LLMResponse(
                thought="Run pytest first to capture the failing test output.",
                tool_call=ToolCall(
                    name="run_tests",
                    arguments={"path": ".", "args": ["-q"], "timeout_seconds": 60},
                ),
            )

        failure_report = self._first_failure_report(steps)
        if not failure_report:
            return LLMResponse(
                thought="Pytest failed, but no structured failure report was available.",
                final_answer=self._pytest_analysis_report(None, None, None),
            )

        if not state.has_called("list_files"):
            return LLMResponse(
                thought="List files so the failing test can be mapped to source files.",
                tool_call=ToolCall(
                    name="list_files",
                    arguments={"path": ".", "max_files": 120},
                ),
            )

        test_file = str(failure_report.get("file_path") or "")
        if not test_file or test_file not in state.files_from_last_list():
            return LLMResponse(
                thought="The reported test file is not an available workspace file.",
                final_answer=self._pytest_analysis_report(
                    failure_report, test_file or None, None
                ),
            )

        if not state.has_called("read_file", test_file):
            return LLMResponse(
                thought="Read the failing test before locating candidate source code.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": test_file, "max_chars": 8000},
                ),
            )

        identifier = self._failure_identifier(steps, test_file, failure_report)
        if not identifier:
            return LLMResponse(
                thought="The failing test did not provide a safe source search identifier.",
                final_answer=self._pytest_analysis_report(
                    failure_report, test_file, None
                ),
            )

        if not state.has_called("grep_code"):
            return LLMResponse(
                thought="Search for a source definition referenced by the failing assertion.",
                tool_call=ToolCall(
                    name="grep_code",
                    arguments={
                        "path": ".",
                        "pattern": rf"^(def|class)\s+{re.escape(identifier)}\b",
                        "max_results": 80,
                    },
                ),
            )

        source_file = self._candidate_source_file(steps, test_file)
        if not source_file:
            return LLMResponse(
                thought="No candidate source definition was found for the failing test.",
                final_answer=self._pytest_analysis_report(
                    failure_report, test_file, None
                ),
            )

        if not state.has_called("read_file", source_file):
            return LLMResponse(
                thought="Read the candidate source file before considering a patch.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": source_file, "max_chars": 8000},
                ),
            )

        if source_file != "buggy_math/calculator.py":
            return LLMResponse(
                thought="The candidate source does not match the bounded demo patch recipe.",
                final_answer=self._pytest_analysis_report(
                    failure_report, test_file, source_file
                ),
            )

        if not self._has_apply_patch(steps, dry_run=True):
            return LLMResponse(
                thought="Generate a patch preview for the failing average calculation.",
                tool_call=ToolCall(
                    name="apply_patch",
                    arguments={
                        "path": "buggy_math/calculator.py",
                        "search": "return sum(values) / (len(values) + 1)",
                        "replace": "return sum(values) / len(values)",
                        "dry_run": True,
                        "description": "Fix average() to divide by the actual number of values.",
                    },
                ),
            )

        if not self._has_apply_patch(steps, dry_run=False):
            return LLMResponse(
                thought="Request approval to apply the patch to the workspace.",
                tool_call=ToolCall(
                    name="apply_patch",
                    arguments={
                        "path": "buggy_math/calculator.py",
                        "search": "return sum(values) / (len(values) + 1)",
                        "replace": "return sum(values) / len(values)",
                        "dry_run": False,
                        "description": "Fix average() to divide by the actual number of values.",
                    },
                ),
            )

        if not state.has_called("git_diff"):
            return LLMResponse(
                thought="Show the diff so the user can inspect the proposed or applied change.",
                tool_call=ToolCall(name="git_diff", arguments={"path": "."}),
            )

        if self._patch_applied(steps) and run_tests_count < 2:
            return LLMResponse(
                thought="Re-run pytest after applying the patch to verify the fix.",
                tool_call=ToolCall(
                    name="run_tests",
                    arguments={"path": ".", "args": ["-q"], "timeout_seconds": 60},
                ),
            )

        summary = ContextBuilder.from_context_string(context).summarize(task, steps)
        return LLMResponse(
            thought="The pytest repair loop has enough observations for a final report.",
            final_answer=summary,
        )

    @staticmethod
    def _first_failure_report(steps: list[AgentStep]) -> dict[str, object] | None:
        for step in steps:
            result = step.tool_result
            if not result or result.name != "run_tests" or result.ok:
                continue
            reports = result.data.get("failure_reports", [])
            if reports and isinstance(reports[0], dict):
                return reports[0]
        return None

    @staticmethod
    def _failure_identifier(
        steps: list[AgentStep],
        test_file: str,
        failure_report: dict[str, object],
    ) -> str | None:
        test_content = ""
        for step in steps:
            result = step.tool_result
            if (
                result
                and result.name == "read_file"
                and result.ok
                and result.data.get("path") == test_file
            ):
                test_content = result.content
                break

        imported: set[str] = set()
        for match in re.finditer(r"^from\s+[\w.]+\s+import\s+(.+)$", test_content, re.MULTILINE):
            imported.update(
                name.strip().split(" as ", 1)[-1]
                for name in match.group(1).split(",")
                if name.strip()
            )
        assertion = str(failure_report.get("assertion_summary") or "")
        test_name = str(failure_report.get("test_name") or "")
        test_body = ""
        if test_name:
            test_match = re.search(
                rf"^def\s+{re.escape(test_name)}\s*\([^)]*\):(?P<body>.*?)(?=^def\s+|\Z)",
                test_content,
                re.MULTILINE | re.DOTALL,
            )
            if test_match:
                test_body = test_match.group("body")
        calls = re.findall(
            r"\b([A-Za-z_]\w*)\s*\(", f"{assertion}\n{test_body}"
        )
        return next((name for name in calls if name in imported), None)

    @staticmethod
    def _candidate_source_file(
        steps: list[AgentStep], test_file: str
    ) -> str | None:
        for step in reversed(steps):
            result = step.tool_result
            if not result or result.name != "grep_code" or not result.ok:
                continue
            for match in result.data.get("matches", []):
                path = str(match.get("path", ""))
                if (
                    path.endswith(".py")
                    and path != test_file
                    and not path.startswith("tests/")
                ):
                    return path
            return None
        return None

    @staticmethod
    def _pytest_analysis_report(
        failure_report: dict[str, object] | None,
        test_file: str | None,
        source_file: str | None,
    ) -> str:
        reports = [failure_report] if failure_report else []
        return "\n".join(
            [
                f"failure_reports: {json.dumps(reports, ensure_ascii=False)}",
                f"candidate_test_file: {test_file or 'none'}",
                f"candidate_source_file: {source_file or 'none'}",
                "patch_status: not_generated",
                "final_test_status: failed",
            ]
        )

    @staticmethod
    def _find_file(files: list[str], name: str) -> str | None:
        lower = name.lower()
        for file_path in files:
            if file_path.lower() == lower:
                return file_path
        for file_path in files:
            if file_path.lower().endswith("/" + lower):
                return file_path
        return None

    @staticmethod
    def _is_fix_pytest_task(task: str) -> bool:
        lowered = task.lower()
        return (
            "pytest" in lowered
            or "failing test" in lowered
            or "fix test" in lowered
            or "测试" in task
            or "报错" in task
        ) and "summarize" not in lowered

    @staticmethod
    def _tool_count(steps: list[AgentStep], tool_name: str) -> int:
        return sum(1 for step in steps if step.tool_call and step.tool_call.name == tool_name)

    @staticmethod
    def _has_apply_patch(steps: list[AgentStep], dry_run: bool) -> bool:
        for step in steps:
            call = step.tool_call
            if not call or call.name != "apply_patch":
                continue
            if bool(call.arguments.get("dry_run", True)) == dry_run:
                return True
        return False

    @staticmethod
    def _patch_applied(steps: list[AgentStep]) -> bool:
        return any(
            step.tool_result
            and step.tool_result.name == "apply_patch"
            and bool(step.tool_result.data.get("applied"))
            for step in steps
        )
