from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel, Field

from minicode.agent.models import AgentStep


class ContextBuildResult(BaseModel):
    content: str
    included_step_indexes: list[int] = Field(default_factory=list)
    dropped_step_indexes: list[int] = Field(default_factory=list)
    truncated: bool = False


class ContextBuilder:
    """Legacy context serializer retained for compatibility paths.

    The primary runtime prompt path is ``ContextResolver -> ContextBudgeter
    -> PromptBuilder``. This helper remains responsible for legacy text
    serialization, final-answer summarization, and compatibility tests; it is
    not an owner of the typed Context authority or budget decisions.
    """

    def __init__(self, workspace: Path, max_chars: int = 16000) -> None:
        if max_chars < 128:
            raise ValueError("max_chars must be at least 128")
        self.workspace = workspace
        self.max_chars = max_chars

    @classmethod
    def from_context_string(cls, context: str) -> "ContextBuilder":
        for line in context.splitlines():
            if line.startswith("Workspace: "):
                return cls(Path(line.removeprefix("Workspace: ")))
        return cls(Path("."))

    def build(
        self,
        task: str,
        steps: list[AgentStep],
        memories: list[dict[str, object]] | None = None,
        collaboration_plan: dict[str, object] | None = None,
        approved: bool = False,
        project_instructions: str | None = None,
        conversation_history: list[dict[str, str]] | None = None,
        skill_catalog: list[dict[str, str]] | None = None,
        active_skill: dict[str, object] | None = None,
    ) -> str:
        return self.build_with_metadata(
            task=task,
            steps=steps,
            memories=memories,
            collaboration_plan=collaboration_plan,
            approved=approved,
            project_instructions=project_instructions,
            conversation_history=conversation_history,
            skill_catalog=skill_catalog,
            active_skill=active_skill,
        ).content

    def build_with_metadata(
        self,
        task: str,
        steps: list[AgentStep],
        memories: list[dict[str, object]] | None = None,
        collaboration_plan: dict[str, object] | None = None,
        approved: bool = False,
        project_instructions: str | None = None,
        conversation_history: list[dict[str, str]] | None = None,
        skill_catalog: list[dict[str, str]] | None = None,
        active_skill: dict[str, object] | None = None,
    ) -> ContextBuildResult:
        core_chunks = [
            f"Task: {task}",
            f"Workspace: {self.workspace}",
            f"Approved: {str(approved).lower()}",
        ]
        support_chunks: list[str] = []
        if project_instructions:
            support_chunks.append(
                "Project instructions:\n" + project_instructions[:3000]
            )
        if active_skill:
            scalar_fields = [
                "name",
                "description",
                "intent",
                "permission",
                "boundary",
                "resource_base",
            ]
            list_fields = [
                "tags",
                "tools",
                "examples",
                "scripts",
                "references",
                "assets",
            ]
            active_lines = ["Active skill definition:"]
            active_lines.extend(
                f"{field}: {active_skill.get(field, '')}"
                for field in scalar_fields
            )
            active_lines.extend(
                f"{field}: "
                + ", ".join(
                    str(value) for value in active_skill.get(field, [])
                )
                for field in list_fields
            )
            instructions = str(active_skill.get("instructions") or "").strip()
            if instructions:
                active_lines.extend(["instructions:", instructions])
            support_chunks.append(
                "\n".join(active_lines)
            )
        if memories:
            memory_chunks = ["Retrieved memories:"]
            for memory in memories[:5]:
                memory_chunks.append(
                    "\n".join(
                        [
                            f"- id: {memory.get('id')}",
                            f"  type: {memory.get('memory_type')}",
                            f"  title: {memory.get('title')}",
                            f"  content: {str(memory.get('content', ''))[:1200]}",
                            f"  tags: {', '.join(str(tag) for tag in memory.get('tags', []))}",
                        ]
                    )
                )
            support_chunks.append("\n".join(memory_chunks))
        if collaboration_plan:
            collaboration_chunks = ["Collaboration plan:"]
            collaboration_chunks.append(
                f"coordinator: {collaboration_plan.get('coordinator', 'main_agent')}"
            )
            for item in list(collaboration_plan.get("tasks", []))[:6]:
                collaboration_chunks.append(
                    "- "
                    + f"{item.get('role')}: {item.get('objective')} "
                    + f"tools={','.join(str(tool) for tool in item.get('tools', []))} "
                    + f"approval_required={item.get('approval_required', False)}"
                )
            support_chunks.append("\n".join(collaboration_chunks))
        if skill_catalog:
            support_chunks.append(
                "Skill catalog (metadata only; not authorization):\n"
                + "\n".join(
                    f"- skill {item['name']}: "
                    f"scenario={item.get('scenario', '')}; "
                    f"permission={item.get('permission', '')}"
                    for item in skill_catalog
                )
            )
        if conversation_history:
            support_chunks.append(
                "Conversation history:\n"
                + "\n".join(
                    f"{item['role']}: {item['content']}"
                    for item in conversation_history
                )
            )

        observation_blocks = [
            (
                step.index,
                f"[{step.index}] {step.tool_result.name} "
                f"ok={step.tool_result.ok}\n{step.tool_result.content}",
            )
            for step in steps
            if step.tool_result
        ]
        prefix, support_truncated = self._build_prefix(
            core_chunks=core_chunks,
            support_chunks=support_chunks,
            has_observations=bool(observation_blocks),
        )
        available = self.max_chars - len(prefix)
        selected, included, dropped, observation_truncated = (
            self._select_observations(observation_blocks, available)
        )
        chunks = [prefix]
        if dropped:
            chunks.append(
                "[context compacted] dropped observation steps: "
                + ", ".join(str(index) for index in dropped)
            )
        chunks.extend(selected)
        content = "\n\n".join(chunk for chunk in chunks if chunk)
        if len(content) > self.max_chars:
            raise AssertionError("context budgeting exceeded max_chars")
        return ContextBuildResult(
            content=content,
            included_step_indexes=included,
            dropped_step_indexes=dropped,
            truncated=support_truncated or observation_truncated or bool(dropped),
        )

    def _build_prefix(
        self,
        *,
        core_chunks: list[str],
        support_chunks: list[str],
        has_observations: bool,
    ) -> tuple[str, bool]:
        observation_reserve = min(200, self.max_chars // 2) if has_observations else 0
        observations_header = "Observations:"
        fixed_tail = f"\n\n{observations_header}"
        core = "\n\n".join(core_chunks)
        core_limit = self.max_chars - len(fixed_tail) - observation_reserve
        if len(core) > core_limit:
            core = self._truncate_core(core_chunks, max(core_limit, 1))

        support = "\n\n".join(support_chunks)
        support_separator = 2 if support else 0
        support_limit = max(
            self.max_chars
            - len(core)
            - support_separator
            - len(fixed_tail)
            - observation_reserve,
            0,
        )
        support_truncated = len(support) > support_limit
        if support_truncated and support_limit:
            marker = "\n[context section truncated]"
            if support_limit > len(marker):
                support = support[: support_limit - len(marker)] + marker
            else:
                support = ""
        elif support_truncated:
            support = ""

        prefix_chunks = [core]
        if support:
            prefix_chunks.append(support)
        prefix_chunks.append(observations_header)
        return "\n\n".join(prefix_chunks), support_truncated

    @staticmethod
    def _truncate_core(core_chunks: list[str], limit: int) -> str:
        approved = core_chunks[-1]
        task_value = core_chunks[0].removeprefix("Task: ")
        workspace_value = core_chunks[1].removeprefix("Workspace: ")
        labels = f"Task: \n\nWorkspace: \n\n{approved}"
        value_budget = max(limit - len(labels), 0)
        workspace_budget = min(
            len(workspace_value),
            max((value_budget * 2) // 3, 0),
        )
        task_budget = max(value_budget - workspace_budget, 0)
        if len(workspace_value) > workspace_budget and workspace_budget > 3:
            workspace_value = "..." + workspace_value[-(workspace_budget - 3) :]
        else:
            workspace_value = workspace_value[:workspace_budget]
        task_value = task_value[:task_budget]
        return (
            f"Task: {task_value}\n\n"
            f"Workspace: {workspace_value}\n\n"
            f"{approved}"
        )

    @staticmethod
    def _select_observations(
        blocks: list[tuple[int, str]], available: int
    ) -> tuple[list[str], list[int], list[int], bool]:
        if not blocks or available <= 0:
            return [], [], [index for index, _ in blocks], bool(blocks)

        def select(budget: int) -> tuple[list[tuple[int, str]], list[int], bool]:
            chosen: list[tuple[int, str]] = []
            dropped_indexes: list[int] = []
            partial = False
            remaining = budget
            for index, block in reversed(blocks):
                separator_cost = 2 if chosen else 0
                if len(block) + separator_cost <= remaining:
                    chosen.append((index, block))
                    remaining -= len(block) + separator_cost
                    continue
                if not chosen and remaining > 48:
                    header, _, body = block.partition("\n")
                    middle_marker = "\n...[observation middle compacted]...\n"
                    body_budget = (
                        remaining - len(header) - len(middle_marker) - 1
                    )
                    head_budget = min(60, max(body_budget // 2, 0))
                    tail_budget = body_budget - head_budget
                    if tail_budget > 0:
                        chosen.append(
                            (
                                index,
                                header
                                + "\n"
                                + body[:head_budget]
                                + middle_marker
                                + body[-tail_budget:],
                            )
                        )
                        partial = True
                        continue
                dropped_indexes.append(index)
            return chosen, dropped_indexes, partial

        chosen, dropped, partial = select(max(available - 2, 0))
        if dropped:
            all_indexes = sorted(index for index, _ in blocks)
            notice = (
                "[context compacted] dropped observation steps: "
                + ", ".join(str(index) for index in all_indexes)
            )
            chosen, dropped, partial = select(
                max(available - len(notice) - 4, 0)
            )

        chosen.sort(key=lambda item: item[0])
        included = [index for index, _ in chosen]
        dropped = sorted(set(dropped))
        return [block for _, block in chosen], included, dropped, partial

    def summarize(self, task: str, steps: list[AgentStep]) -> str:
        if any(step.tool_call and step.tool_call.name == "run_tests" for step in steps):
            return self._summarize_fix_pytest(task, steps)

        files = self._files(steps)
        reads = self._read_files(steps)
        matches = self._grep_matches(steps)
        diff = self._git_diff(steps)
        project_name = self._project_name(reads) or self.workspace.name
        packages = sorted({path.split("/", 1)[0] for path in files if "/" in path})
        test_files = [path for path in files if path.startswith("tests/")]

        lines = [
            f"Repository summary for task: {task}",
            f"- Project: {project_name}",
            f"- Files inspected: {len(files)} file(s) listed by MiniCode tools.",
        ]
        if packages:
            lines.append(f"- Top-level packages/directories: {', '.join(packages[:8])}.")
        if "pyproject.toml" in reads:
            lines.append("- Packaging: pyproject.toml is present, so editable install and console scripts can be configured there.")
        if test_files:
            lines.append(f"- Tests: {len(test_files)} test file(s) under tests/.")
        if "README.md" in reads:
            headings = self._markdown_headings(reads["README.md"])
            if headings:
                lines.append(f"- README topics: {', '.join(headings[:5])}.")
        if matches:
            symbols = [
                f"{item['path']}:{item['line']} {item['text']}"
                for item in matches[:8]
            ]
            lines.append("- Key code symbols found by grep:")
            lines.extend(f"  - {symbol}" for symbol in symbols)
        if diff:
            clean = "(working tree has no tracked diff)" in diff
            lines.append(
                "- Git state: no tracked diff was reported."
                if clean
                else "- Git state: there are tracked working-tree changes."
            )
        lines.append("- Runtime shape: CLI -> Agent query loop -> RuleBasedLLM -> Tool registry -> security-checked tools -> trace and SQLite memory.")
        return "\n".join(lines)

    def _summarize_fix_pytest(self, task: str, steps: list[AgentStep]) -> str:
        run_results = [
            step.tool_result
            for step in steps
            if step.tool_result and step.tool_result.name == "run_tests"
        ]
        first_test = run_results[0] if run_results else None
        final_test = run_results[-1] if run_results else None
        changed_files: list[str] = []
        patch_diff = ""
        applied = False
        for step in steps:
            result = step.tool_result
            if not result or result.name != "apply_patch":
                continue
            changed_files.extend(str(path) for path in result.data.get("changed_files", []))
            if result.data.get("diff"):
                patch_diff = str(result.data["diff"])
            applied = applied or bool(result.data.get("applied"))
        git_diff = self._git_diff(steps)

        failed_summary = "no failing pytest output observed"
        if first_test:
            failed_summary = str(first_test.data.get("summary") or first_test.content[:800])
        final_status = "unknown"
        if final_test:
            final_status = "passed" if final_test.ok else "failed"
        display_diff = git_diff
        if not display_diff or "(working tree has no tracked diff)" in display_diff:
            display_diff = patch_diff or display_diff
        lines = [
            f"fix_pytest_summary: {task}",
            f"failed_test_summary: {failed_summary}",
            f"changed_files: {', '.join(sorted(set(changed_files))) if changed_files else '(none)'}",
            f"patch_applied: {applied}",
            "git_diff:",
            display_diff or "(no diff available)",
            f"final_test_status: {final_status}",
        ]
        return "\n".join(lines)

    @staticmethod
    def _files(steps: list[AgentStep]) -> list[str]:
        for step in reversed(steps):
            result = step.tool_result
            if result and result.name == "list_files" and result.ok:
                return [str(item) for item in result.data.get("files", [])]
        return []

    @staticmethod
    def _read_files(steps: list[AgentStep]) -> dict[str, str]:
        reads: dict[str, str] = {}
        for step in steps:
            result = step.tool_result
            if result and result.name == "read_file" and result.ok:
                path = str(result.data.get("path", ""))
                reads[path] = result.content
        return reads

    @staticmethod
    def _grep_matches(steps: list[AgentStep]) -> list[dict[str, object]]:
        for step in reversed(steps):
            result = step.tool_result
            if result and result.name == "grep_code" and result.ok:
                return list(result.data.get("matches", []))
        return []

    @staticmethod
    def _git_diff(steps: list[AgentStep]) -> str:
        for step in reversed(steps):
            result = step.tool_result
            if result and result.name == "git_diff":
                return result.content
        return ""

    @staticmethod
    def _project_name(reads: dict[str, str]) -> str | None:
        pyproject = reads.get("pyproject.toml", "")
        match = re.search(r'^name\s*=\s*"([^"]+)"', pyproject, flags=re.MULTILINE)
        return match.group(1) if match else None

    @staticmethod
    def _markdown_headings(text: str) -> list[str]:
        headings: list[str] = []
        for line in text.splitlines():
            if line.startswith("#"):
                headings.append(line.lstrip("#").strip())
        return headings
