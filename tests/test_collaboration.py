from __future__ import annotations

import json
import subprocess

from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.collaboration.coordinator import CollaborationCoordinator
from minicode.llm.base import BaseLLM


class CaptureCallableToolsLLM(BaseLLM):
    provider_name = "capture-callable-tools"

    def __init__(self):
        self.tools = []

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.tools = tools
        return LLMResponse(thought="done", final_answer="custom inspection done")


class UndeclaredRegisteredToolLLM(BaseLLM):
    provider_name = "rule_based"

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        if not steps:
            return LLMResponse(
                thought="Attempt an undeclared registered search tool.",
                tool_call=ToolCall(
                    name="grep_code",
                    arguments={"pattern": "secret", "path": "."},
                ),
            )
        return LLMResponse(thought="done", final_answer="custom inspection done")


def test_fix_pytest_collaboration_plan_has_controlled_roles():
    plan = CollaborationCoordinator().plan(
        task="fix failing pytest",
        selected_skill="fix_pytest",
    )

    roles = [task.role.value for task in plan.tasks]
    assert roles == ["tester", "reader", "patcher", "patcher", "tester"]
    assert any(task.approval_required for task in plan.tasks)
    assert "final pytest run must pass" in plan.quality_gates
    assert plan.enforced_gate_ids == [
        "initial_pytest_failure",
        "patch_preview_before_write",
        "workspace_write_approved",
        "final_pytest_passed",
    ]


def test_no_skill_collaboration_plan_has_no_tasks_or_gates():
    plan = CollaborationCoordinator().plan("hello", None)

    assert plan.selected_skill is None
    assert plan.tasks == []
    assert plan.quality_gates == []


def test_visible_tools_only_include_active_and_next_stage():
    coordinator = CollaborationCoordinator()
    plan = coordinator.plan("fix failing pytest", "fix_pytest")

    assert coordinator.visible_tool_names(plan, -1) == ["run_tests"]
    assert coordinator.visible_tool_names(plan, 0) == [
        "run_tests",
        "list_files",
        "read_file",
        "grep_code",
        "read_skill_resource",
    ]
    assert coordinator.visible_tool_names(plan, 1) == [
        "list_files",
        "read_file",
        "grep_code",
        "read_skill_resource",
        "apply_patch",
    ]
    assert "run_command" not in coordinator.visible_tool_names(plan, 1)


def test_collaboration_stage_review_enforces_order_and_approval():
    coordinator = CollaborationCoordinator()
    plan = coordinator.plan("fix failing pytest", "fix_pytest")

    out_of_order = coordinator.review_tool_call(
        plan=plan,
        current_stage_index=-1,
        tool_call=ToolCall(name="read_file", arguments={"path": "test.py"}),
        approved=False,
    )
    assert not out_of_order.allowed
    assert out_of_order.stage_id == "source-localize"

    collect = coordinator.review_tool_call(
        plan=plan,
        current_stage_index=-1,
        tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
        approved=False,
    )
    assert collect.allowed
    assert collect.stage_index == 0

    localize = coordinator.review_tool_call(
        plan=plan,
        current_stage_index=collect.stage_index,
        tool_call=ToolCall(name="list_files", arguments={"path": "."}),
        approved=False,
    )
    assert localize.allowed
    assert localize.stage_index == 1
    assert localize.advanced

    preview = coordinator.review_tool_call(
        plan=plan,
        current_stage_index=localize.stage_index,
        tool_call=ToolCall(name="apply_patch", arguments={"dry_run": True}),
        approved=False,
    )
    assert preview.allowed
    assert preview.stage_index == 2

    denied_write = coordinator.review_tool_call(
        plan=plan,
        current_stage_index=preview.stage_index,
        tool_call=ToolCall(name="apply_patch", arguments={"dry_run": False}),
        approved=False,
    )
    assert not denied_write.allowed
    assert denied_write.stage_id == "patch-apply"
    assert "approval" in denied_write.reason.lower()

    approved_write = coordinator.review_tool_call(
        plan=plan,
        current_stage_index=preview.stage_index,
        tool_call=ToolCall(name="apply_patch", arguments={"dry_run": False}),
        approved=True,
    )
    assert approved_write.allowed
    assert approved_write.stage_index == 3

    regression = coordinator.review_tool_call(
        plan=plan,
        current_stage_index=approved_write.stage_index,
        tool_call=ToolCall(name="read_file", arguments={"path": "source.py"}),
        approved=True,
    )
    assert not regression.allowed


def test_agent_records_collaboration_plan_in_trace(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    result = Agent.create(tmp_path).run("summarize this repo", persist_memory=False)

    assert result.collaboration_plan
    assert result.collaboration_plan["coordinator"] == "main_agent"
    trace_events = [
        json.loads(line)
        for line in (tmp_path / result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert not any(event["event_type"] == "collaboration_plan" for event in trace_events)
    stage_events = [
        event
        for event in trace_events
        if event["event_type"] == "runtime.notice"
        and event["payload"]["code"]
        == "tool_executor.collaboration_stage_reviewed"
    ]
    assert stage_events
    assert all(event["payload"]["outcome"] == "allowed" for event in stage_events)


def test_custom_skill_only_authorizes_declared_registered_tools(tmp_path):
    skills_dir = tmp_path / ".minicode" / "skills"
    skills_dir.mkdir(parents=True)
    (skills_dir / "custom_reader.json").write_text(
        json.dumps(
            {
                "name": "custom_reader",
                "description": "Read one file for a custom audit.",
                "intent": "customaudit",
                "tags": ["customaudit"],
                "tools": ["read_file", "missing_tool"],
                "permission": "read_only",
                "boundary": "workspace only",
                "examples": ["customaudit"],
            }
        ),
        encoding="utf-8",
    )
    agent = Agent.create(tmp_path)
    capture = CaptureCallableToolsLLM()
    agent.llm = capture

    result = agent.run("customaudit", persist_memory=False)

    assert result.success
    assert result.selected_skill == "custom_reader"
    assert [tool["name"] for tool in capture.tools] == ["read_file"]
    planned_tools = {
        name
        for task in result.collaboration_plan["tasks"]
        for name in task["tools"]
    }
    assert planned_tools == {"read_file"}

    events = [
        json.loads(line)
        for line in (tmp_path / result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert agent.last_run_context is not None
    assert agent.last_run_context.active_skill is not None
    assert agent.last_run_context.active_skill.allowed_tools == (
        "read_file",
        "missing_tool",
    )
    authorization = next(event for event in events if event["event_type"] == "skill.loaded")
    assert authorization["payload"]["authorized_tool_names"] == ["read_file"]


def test_agent_denies_registered_tool_not_declared_by_selected_skill(tmp_path):
    skills_dir = tmp_path / ".minicode" / "skills"
    skills_dir.mkdir(parents=True)
    (skills_dir / "custom_reader.json").write_text(
        json.dumps(
            {
                "name": "custom_reader",
                "description": "Read one file for a custom audit.",
                "intent": "customaudit",
                "tags": ["customaudit"],
                "tools": ["read_file", "missing_tool"],
                "permission": "read_only",
                "boundary": "workspace only",
                "examples": ["customaudit"],
            }
        ),
        encoding="utf-8",
    )
    agent = Agent.create(tmp_path)
    agent.llm = UndeclaredRegisteredToolLLM()

    result = agent.run("customaudit", persist_memory=False)

    assert not result.success
    assert result.selected_skill == "custom_reader"
    assert result.skill_route_source == "lexical"
    assert len(result.steps) == 1
    assert result.steps[0].tool_call.name == "grep_code"
    assert result.steps[0].tool_result is not None
    assert not result.steps[0].tool_result.ok
    assert "Collaboration stage denied" in result.steps[0].tool_result.content
    assert result.permission_events == []

    events = [
        json.loads(line)
        for line in (tmp_path / result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert agent.last_run_context is not None
    assert agent.last_run_context.active_skill is not None
    assert agent.last_run_context.active_skill.allowed_tools == (
        "read_file",
        "missing_tool",
    )
    authorization = next(event for event in events if event["event_type"] == "skill.loaded")
    assert authorization["payload"]["authorized_tool_names"] == ["read_file"]
    stage_review = next(
        event
        for event in events
        if event["event_type"] == "runtime.notice"
        and event["payload"]["code"]
        == "tool_executor.collaboration_stage_reviewed"
    )
    assert stage_review["payload"]["outcome"] == "denied"
    assert not any(event["event_type"] == "permission.granted" for event in events)
    finished = next(event for event in events if event["event_type"] == "run.failed")
    assert finished["payload"]["termination_code"] == "collaboration_stage_denied"
