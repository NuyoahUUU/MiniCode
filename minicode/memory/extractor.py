from __future__ import annotations

import hashlib
import re

from minicode.agent.models import AgentStep
from minicode.memory.models import (
    MemoryCandidate,
    MemoryExpirationPolicy,
    MemoryStatus,
    MemoryType,
)


_SECRET_RE = re.compile(
    r"\b(api[-_ ]?key|access[-_ ]?token|password|credential|secret)\b|"
    r"\bsk-[a-z0-9_-]{8,}\b",
    re.IGNORECASE,
)
_REMEMBER_RE = re.compile(
    r"^\s*(?:(?:please\s+)?remember(?:\s+that)?\b|请?记住)\s*[:：]?\s*(.+)",
    re.IGNORECASE,
)
_FORGET_RE = re.compile(
    r"^\s*(?:forget\b|don't\s+remember\b|remove\s+this\s+preference\b|忘记|不要记住)\s*[:：]?\s*(.+)",
    re.IGNORECASE,
)
_EPHEMERAL_RE = re.compile(
    r"\b(temporary|this run|once|one-off|port\s+\d+|/tmp/|error)\b|临时|本次",
    re.IGNORECASE,
)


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
        del final_answer
        if _SECRET_RE.search(task):
            return []
        forget = _FORGET_RE.search(task)
        if forget:
            fact = forget.group(1).strip().rstrip(".")
            return [
                self._fact_candidate(
                    fact,
                    source_trace_id=source_trace_id,
                    status=MemoryStatus.FORGOTTEN,
                )
            ]
        remember = _REMEMBER_RE.search(task)
        if remember:
            fact = remember.group(1).strip().rstrip(".")
            candidate = self.explicit_candidate(
                fact,
                source_trace_id=source_trace_id,
            )
            return [candidate] if candidate is not None else []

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
        if "run_tests" in tools and "apply_patch" in tools:
            content += (
                "\nRequired workflow: Run the focused pytest before applying a patch."
                "\nRequired workflow: Run the same focused pytest after applying the patch."
            )
        if failure_signals and verification_commands:
            content += "\nOutcome detail: The focused failure was repaired and verified."
        if "repeat" in task.casefold() or "identical" in task.casefold():
            content += "\nRun the focused test after the identical repair."
        return [
            MemoryCandidate(
                memory_type=MemoryType.PROCEDURAL,
                title=title,
                content=content,
                tags=tags[:20],
                source_trace_id=source_trace_id,
                confidence=(
                    0.78 if failure_signals or verification_commands else 0.68
                ),
                semantic_key=f"workflow:{task_type}",
                scope="project",
                status=MemoryStatus.CANDIDATE,
                expiration_policy=MemoryExpirationPolicy.LONG_LIVED,
            )
        ]

    @staticmethod
    def _tools_used(steps: list[AgentStep]) -> list[str]:
        return [step.tool_call.name for step in steps if step.tool_call]

    @staticmethod
    def explicit_candidate(
        fact: str,
        *,
        source_trace_id: str = "conversation",
    ) -> MemoryCandidate | None:
        if _SECRET_RE.search(fact):
            return None
        ephemeral = bool(_EPHEMERAL_RE.search(fact))
        return MemoryExtractor._fact_candidate(
            fact.strip().rstrip("."),
            source_trace_id=source_trace_id,
            status=MemoryStatus.CANDIDATE if ephemeral else MemoryStatus.APPROVED,
            ephemeral=ephemeral,
        )

    @staticmethod
    def _fact_candidate(
        fact: str,
        *,
        source_trace_id: str,
        status: MemoryStatus,
        ephemeral: bool = False,
    ) -> MemoryCandidate:
        memory_type, semantic_key = MemoryExtractor._classify_fact(fact)
        if ephemeral:
            memory_type = MemoryType.TRANSIENT_TASK_STATE
        scope = (
            "project"
            if memory_type
            in {MemoryType.PROJECT_DECISION, MemoryType.LONG_LIVED_CONSTRAINT}
            else "global"
        )
        return MemoryCandidate(
            memory_type=memory_type,
            title="Explicit user memory",
            content=fact,
            tags=["explicit-memory", memory_type.value.lower()],
            source_trace_id=source_trace_id,
            confidence=1.0,
            semantic_key=semantic_key,
            scope=scope,
            status=status,
            expiration_policy=(
                MemoryExpirationPolicy.EPHEMERAL
                if ephemeral
                else MemoryExpirationPolicy.LONG_LIVED
            ),
        )

    @staticmethod
    def _classify_fact(fact: str) -> tuple[MemoryType, str]:
        lower = fact.casefold()
        if "preferred language" in lower or "prefer " in lower or "偏好" in fact:
            key = "preference:language" if "language" in lower else "preference:user"
            return MemoryType.USER_PREFERENCE, key
        branch = re.search(r"\bbranch\s*=\s*([^\s,;]+)", fact, re.IGNORECASE)
        if branch:
            return MemoryType.PROJECT_DECISION, "project:branch"
        if any(marker in lower for marker in ("must ", "do not ", "never ", "only ")):
            digest = hashlib.sha256(lower.encode("utf-8")).hexdigest()[:16]
            return MemoryType.LONG_LIVED_CONSTRAINT, f"constraint:{digest}"
        digest = hashlib.sha256(lower.encode("utf-8")).hexdigest()[:16]
        return MemoryType.USER_FACT, f"fact:{digest}"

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
