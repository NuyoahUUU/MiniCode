from __future__ import annotations

from minicode.agent.models import AgentStep
from minicode.memory.models import MemoryCandidate


class MemoryExtractor:
    """Rule-based extractor for lightweight execution memories."""

    def extract_success(
        self,
        *,
        task: str,
        source_trace_id: str,
        selected_skill: str | None,
        steps: list[AgentStep],
        final_answer: str,
    ) -> list[MemoryCandidate]:
        tools = self._tools_used(steps)
        if not tools:
            return []

        task_type = selected_skill or self._task_type(task)
        failure_signals = self._failure_signals(steps)
        verification_commands = self._verification_commands(steps)
        tags = sorted({task_type, *tools})
        title = f"{task_type}: successful workflow"
        content = "\n".join(
            [
                f"Task type: {task_type}",
                f"Procedure: {' -> '.join(tools)}",
                "Failure signals: "
                + (
                    ", ".join(failure_signals)
                    if failure_signals
                    else "none observed"
                ),
                "Outcome: completed successfully with required verification",
                "Verification commands: "
                + (
                    ", ".join(verification_commands)
                    if verification_commands
                    else "none observed"
                ),
            ]
        )
        return [
            MemoryCandidate(
                memory_type="procedural",
                title=title,
                content=content,
                tags=tags[:20],
                source_trace_id=source_trace_id,
                confidence=(
                    0.78 if failure_signals or verification_commands else 0.68
                ),
            )
        ]

    @staticmethod
    def _tools_used(steps: list[AgentStep]) -> list[str]:
        tools: list[str] = []
        for step in steps:
            if step.tool_call and step.tool_call.name not in tools:
                tools.append(step.tool_call.name)
        return tools

    @staticmethod
    def _verification_commands(steps: list[AgentStep]) -> list[str]:
        commands: list[str] = []
        for step in steps:
            call = step.tool_call
            result = step.tool_result
            if not call or not result:
                continue
            if call.name == "run_tests":
                command = str(result.data.get("command", ""))
            elif call.name == "run_command":
                command = str(call.arguments.get("command", ""))
            else:
                continue
            if not command:
                continue
            lower = command.lower()
            if (
                "pytest" in lower
                or "test" in lower
                or call.name == "run_command" and result.ok
            ) and command not in commands:
                commands.append(command)
        return commands

    @staticmethod
    def _failure_signals(steps: list[AgentStep]) -> list[str]:
        signals: list[str] = []
        for step in steps:
            result = step.tool_result
            if not result or result.name != "run_tests":
                continue
            for report in result.data.get("failure_reports", []):
                if not isinstance(report, dict):
                    continue
                error_type = str(report.get("error_type") or "").strip()
                if error_type and error_type not in signals:
                    signals.append(error_type)
        return signals

    @staticmethod
    def _task_type(task: str) -> str:
        lower = task.lower()
        if "pytest" in lower or "test" in lower or "报错" in task:
            return "fix_pytest"
        if "review" in lower or "diff" in lower or "审查" in task:
            return "code_review"
        if "readme" in lower or "doc" in lower or "文档" in task:
            return "write_doc"
        if "run" in lower or "命令" in task:
            return "safe_shell"
        return "repo_summary"
