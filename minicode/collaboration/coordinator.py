from __future__ import annotations

from collections.abc import Mapping, Sequence

from minicode.collaboration.models import (
    AgentRole,
    CollaborationPlan,
    CollaborationQualityGateResult,
    CollaborationStageDecision,
    CollaborationTask,
)
from minicode.agent.models import AgentStep, ToolCall


class CollaborationCoordinator:
    """Centralized collaboration planner for controlled tool-call stages.

    This is intentionally lightweight: the main agent remains the executor, while
    the coordinator records role-like responsibilities and quality gates.
    """

    def __init__(
        self,
        stage_tool_overrides: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    ) -> None:
        self._stage_tool_overrides: dict[str, dict[str, list[str]]] = (
            {
                skill_name: {
                    stage_id: list(tools)
                    for stage_id, tools in stage_map.items()
                }
                for skill_name, stage_map in stage_tool_overrides.items()
            }
            if stage_tool_overrides
            else {}
        )

    def plan(
        self,
        task: str,
        selected_skill: str | None,
        skill_tools: list[str] | None = None,
    ) -> CollaborationPlan:
        if selected_skill is None:
            return CollaborationPlan(selected_skill=None, task=task)

        skill = selected_skill
        enforced_gate_ids: list[str] = []
        if skill == "fix_pytest":
            tasks = [
                CollaborationTask(
                    id="test-collect",
                    role=AgentRole.TESTER,
                    objective="Run pytest and capture failing output.",
                    tools=["run_tests"],
                ),
                CollaborationTask(
                    id="source-localize",
                    role=AgentRole.READER,
                    objective="Map failing tests to relevant source files.",
                    tools=[
                        "list_files",
                        "read_file",
                        "grep_code",
                        "read_skill_resource",
                    ],
                ),
                CollaborationTask(
                    id="patch-propose",
                    role=AgentRole.PATCHER,
                    objective="Generate a patch preview without writing files.",
                    tools=["apply_patch"],
                ),
                CollaborationTask(
                    id="patch-apply",
                    role=AgentRole.PATCHER,
                    objective="Apply the patch only after explicit approval.",
                    tools=["apply_patch"],
                    approval_required=True,
                ),
                CollaborationTask(
                    id="verify",
                    role=AgentRole.TESTER,
                    objective="Re-run pytest to verify the fix.",
                    tools=["run_tests", "git_diff"],
                ),
            ]
            gates = [
                "initial pytest failure captured",
                "patch preview generated before write",
                "--yes required for workspace write",
                "final pytest run must pass",
            ]
            enforced_gate_ids = [
                "initial_pytest_failure",
                "patch_preview_before_write",
                "workspace_write_approved",
                "final_pytest_passed",
            ]
        elif skill == "code_review":
            tasks = [
                CollaborationTask(
                    id="diff-review",
                    role=AgentRole.REVIEWER,
                    objective="Inspect current git diff and identify behavioral risks.",
                    tools=[
                        "git_diff",
                        "read_file",
                        "grep_code",
                        "read_skill_resource",
                    ],
                )
            ]
            gates = ["findings must reference changed files", "no file writes"]
        elif skill == "write_doc":
            tasks = [
                CollaborationTask(
                    id="doc-context",
                    role=AgentRole.DOC_WRITER,
                    objective="Inspect project structure and suggest documentation updates.",
                    tools=[
                        "list_files",
                        "read_file",
                        "grep_code",
                        "read_skill_resource",
                    ],
                )
            ]
            gates = ["suggest documentation from observed code only"]
        elif skill == "safe_shell":
            tasks = [
                CollaborationTask(
                    id="safe-command",
                    role=AgentRole.SHELL_OPERATOR,
                    objective="Execute only commands approved by the security policy.",
                    tools=["run_command"],
                )
            ]
            gates = ["dangerous commands are refused before subprocess execution"]
        elif skill == "evolve_mutate":
            tasks = [
                CollaborationTask(
                    id="evolve-mutate",
                    role=AgentRole.PATCHER,
                    objective="Inspect solver/training artifacts and apply a mutation to solver.py.",
                    tools=["list_files", "read_file", "grep_code", "apply_patch"],
                    approval_required=True,
                ),
                CollaborationTask(
                    id="evolve-verify",
                    role=AgentRole.TESTER,
                    objective="Run training-set verification tests and refine solver.py if needed.",
                    tools=["run_tests", "read_file", "apply_patch"],
                    approval_required=True,
                ),
            ]
            gates = [
                "--yes required for workspace write",
                "train-set self-test verification",
            ]
        else:
            tasks = [
                CollaborationTask(
                    id="repo-inspect",
                    role=AgentRole.READER,
                    objective="Inspect repository files and summarize runtime shape.",
                    tools=(
                        list(skill_tools)
                        if skill_tools is not None
                        else ["list_files", "read_file", "grep_code", "git_diff"]
                    ),
                )
            ]
            gates = ["read-only workspace inspection"]

        stage_overrides = self._stage_tool_overrides.get(skill)
        if stage_overrides:
            tasks = [
                item.model_copy(
                    update={"tools": list(stage_overrides[item.id])}
                )
                if item.id in stage_overrides
                else item
                for item in tasks
            ]

        if skill_tools is not None:
            allowed = set(skill_tools)
            tasks = [
                item.model_copy(
                    update={
                        "tools": [name for name in item.tools if name in allowed]
                    }
                )
                for item in tasks
            ]

        return CollaborationPlan(
            selected_skill=selected_skill,
            task=task,
            tasks=tasks,
            quality_gates=gates,
            enforced_gate_ids=enforced_gate_ids,
        )

    @staticmethod
    def visible_tool_names(
        plan: CollaborationPlan,
        current_stage_index: int,
    ) -> list[str]:
        if not plan.tasks:
            return []
        indexes = (
            [0]
            if current_stage_index < 0
            else [
                current_stage_index,
                min(current_stage_index + 1, len(plan.tasks) - 1),
            ]
        )
        names: list[str] = []
        for index in indexes:
            for name in plan.tasks[index].tools:
                if name not in names:
                    names.append(name)
        return names

    def review_tool_call(
        self,
        *,
        plan: CollaborationPlan,
        current_stage_index: int,
        tool_call: ToolCall,
        approved: bool,
    ) -> CollaborationStageDecision:
        candidates = [
            (index, task)
            for index, task in enumerate(plan.tasks)
            if index >= max(current_stage_index, 0)
            and self._task_accepts_call(task, tool_call)
        ]
        if not candidates:
            return CollaborationStageDecision(
                allowed=False,
                stage_index=current_stage_index,
                reason=(
                    f"Tool {tool_call.name} is not allowed in the current or "
                    "remaining collaboration stages."
                ),
            )

        target_index, target = candidates[0]
        first_allowed_index = (
            0 if current_stage_index < 0 else current_stage_index + 1
        )
        intermediate = plan.tasks[first_allowed_index:target_index]
        skipped_required = [
            task
            for task in intermediate
            if not (task.approval_required and not approved)
        ]
        if skipped_required:
            return CollaborationStageDecision(
                allowed=False,
                stage_index=current_stage_index,
                stage_id=target.id,
                role=target.role,
                reason=(
                    f"Tool {tool_call.name} cannot skip required stage "
                    f"{skipped_required[0].id}."
                ),
            )
        if target.approval_required and not approved:
            return CollaborationStageDecision(
                allowed=False,
                stage_index=current_stage_index,
                stage_id=target.id,
                role=target.role,
                approval_required=True,
                reason=f"Stage {target.id} requires explicit approval.",
            )
        return CollaborationStageDecision(
            allowed=True,
            stage_index=target_index,
            stage_id=target.id,
            role=target.role,
            advanced=target_index > current_stage_index,
            reason=f"Tool {tool_call.name} is allowed in stage {target.id}.",
        )

    @staticmethod
    def _task_accepts_call(
        task: CollaborationTask,
        tool_call: ToolCall,
    ) -> bool:
        if tool_call.name not in task.tools:
            return False
        if tool_call.name != "apply_patch":
            return True
        if task.id in {"evolve-mutate", "evolve-verify"}:
            return True
        dry_run = bool(tool_call.arguments.get("dry_run", True))
        if task.id == "patch-propose":
            return dry_run
        if task.id == "patch-apply":
            return not dry_run
        return False

    @staticmethod
    def evaluate_quality_gates(
        *,
        plan: CollaborationPlan,
        steps: list[AgentStep],
        approved: bool,
    ) -> list[CollaborationQualityGateResult]:
        if not plan.enforced_gate_ids:
            return []

        test_steps = [
            step
            for step in steps
            if step.tool_result and step.tool_result.name == "run_tests"
        ]
        preview_steps = [
            step
            for step in steps
            if step.tool_call
            and step.tool_call.name == "apply_patch"
            and bool(step.tool_call.arguments.get("dry_run", True))
            and step.tool_result
            and step.tool_result.ok
        ]
        write_steps = [
            step
            for step in steps
            if step.tool_result
            and step.tool_result.name == "apply_patch"
            and bool(step.tool_result.data.get("applied"))
        ]
        initial_failure = bool(test_steps and not test_steps[0].tool_result.ok)
        preview_before_write = not write_steps or bool(
            preview_steps and preview_steps[0].index < write_steps[0].index
        )
        write_approved = not write_steps or all(
            bool(
                step.tool_result
                and step.tool_result.data.get("approval_granted")
            )
            for step in write_steps
        )
        final_test_passed = bool(
            test_steps
            and test_steps[-1].tool_result.ok
            and (
                not write_steps
                or test_steps[-1].index > write_steps[-1].index
            )
        )
        results = [
            CollaborationQualityGateResult(
                gate_id="initial_pytest_failure",
                passed=initial_failure,
                reason=(
                    "Initial pytest failure was captured."
                    if initial_failure
                    else "No initial pytest failure was captured."
                ),
            ),
            CollaborationQualityGateResult(
                gate_id="patch_preview_before_write",
                passed=preview_before_write,
                reason=(
                    "Patch preview preceded workspace write or no write occurred."
                    if preview_before_write
                    else "Workspace write occurred without an earlier patch preview."
                ),
            ),
            CollaborationQualityGateResult(
                gate_id="workspace_write_approved",
                passed=write_approved,
                reason=(
                    "Workspace write was approved or no write occurred."
                    if write_approved
                    else "Workspace write occurred without approval."
                ),
            ),
            CollaborationQualityGateResult(
                gate_id="final_pytest_passed",
                passed=final_test_passed,
                reason=(
                    "Final pytest verification passed."
                    if final_test_passed
                    else "Final pytest verification did not pass."
                ),
            ),
        ]
        enforced = set(plan.enforced_gate_ids)
        return [result for result in results if result.gate_id in enforced]
