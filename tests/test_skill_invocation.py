from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.llm.base import BaseLLM
from minicode.skills.invocation import (
    SkillInvocationError,
    SkillInvocationResolver,
)
from minicode.skills.registry import SkillRegistry
from minicode.cli import app


def _package(
    workspace: Path,
    *,
    name: str = "manual-skill",
    user_invocable: bool = True,
    disable_model_invocation: bool = False,
):
    package = workspace / ".minicode" / "skills" / name
    (package / "references").mkdir(parents=True)
    (package / "SKILL.md").write_text(
        f"""---
name: {name}
description: Manual invocation test.
when_to_use: inspect manual resources
allowed-tools:
  - read_skill_resource
permission: read_only
boundary: active package only
user-invocable: {str(user_invocable).lower()}
disable-model-invocation: {str(disable_model_invocation).lower()}
---
# Manual Skill Instructions
""",
        encoding="utf-8",
    )
    (package / "references" / "guide.md").write_text(
        "manual guide", encoding="utf-8"
    )


class ManualCaptureLLM(BaseLLM):
    provider_name = "kimi_code"

    def __init__(self, use_tool: bool = False) -> None:
        self.use_tool = use_tool
        self.selection_calls = 0
        self.contexts = []
        self.tools = []

    def select_skill(self, task, catalog):
        self.selection_calls += 1
        raise AssertionError("manual invocation must not call Skill selection")

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        self.contexts.append(context)
        self.tools.append([item["name"] for item in tools])
        if self.use_tool and not steps:
            return LLMResponse(
                thought="Read the active Skill guide.",
                tool_call=ToolCall(
                    name="read_skill_resource",
                    arguments={"path": "references/guide.md"},
                ),
            )
        return LLMResponse(thought="done", final_answer="manual done")


def test_invocation_resolver_returns_manual_route_and_explicit_task(tmp_path):
    _package(tmp_path)

    resolved = SkillInvocationResolver().resolve(
        "/skill manual-skill review this change",
        SkillRegistry(tmp_path),
    )

    assert resolved is not None
    assert resolved.invocation.skill_name == "manual-skill"
    assert resolved.invocation.task == "review this change"
    assert resolved.route_result.selected_skill.name == "manual-skill"
    assert resolved.route_result.route_source == "manual"


def test_invocation_without_task_uses_skill_intent(tmp_path):
    _package(tmp_path)

    resolved = SkillInvocationResolver().resolve(
        "/skill manual-skill",
        SkillRegistry(tmp_path),
    )

    assert resolved.invocation.task == "inspect manual resources"


@pytest.mark.parametrize("text", ["/skill", "/skill   "])
def test_invocation_requires_skill_name(tmp_path, text):
    with pytest.raises(SkillInvocationError, match="requires a Skill name"):
        SkillInvocationResolver().resolve(text, SkillRegistry(tmp_path))


def test_invocation_rejects_unknown_skill(tmp_path):
    with pytest.raises(SkillInvocationError, match="Unknown Skill"):
        SkillInvocationResolver().resolve(
            "/skill missing do work",
            SkillRegistry(tmp_path),
        )


def test_invocation_rejects_skill_not_user_invocable(tmp_path):
    _package(tmp_path, user_invocable=False)

    with pytest.raises(SkillInvocationError, match="not user-invocable"):
        SkillInvocationResolver().resolve(
            "/skill manual-skill",
            SkillRegistry(tmp_path),
        )


def test_model_disabled_skill_remains_explicitly_invocable(tmp_path):
    _package(tmp_path, disable_model_invocation=True)

    resolved = SkillInvocationResolver().resolve(
        "/skill manual-skill",
        SkillRegistry(tmp_path),
    )

    assert resolved.route_result.selected_skill.disable_model_invocation is True
    assert resolved.route_result.route_source == "manual"


def test_non_skill_input_returns_none(tmp_path):
    assert (
        SkillInvocationResolver().resolve("hello", SkillRegistry(tmp_path))
        is None
    )


def test_agent_manual_invocation_skips_discovery_and_injects_skill(tmp_path):
    _package(tmp_path)
    agent = Agent.create(tmp_path)
    llm = ManualCaptureLLM()
    agent.llm = llm

    result = agent.run(
        "/skill manual-skill review this change",
        persist_memory=False,
    )

    assert result.success is True
    assert result.task == "review this change"
    assert result.selected_skill == "manual-skill"
    assert result.skill_route_source == "manual"
    assert llm.selection_calls == 0
    assert "# Manual Skill Instructions" in llm.contexts[0]
    assert llm.tools[0] == ["read_skill_resource"]
    assert result.collaboration_plan["tasks"]
    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    manual = next(item for item in events if item["event_type"] == "skill.selected")
    assert manual["payload"]["name"] == "manual-skill"
    assert manual["payload"]["selection_source"] == "manual"
    discovery = next(item for item in events if item["event_type"] == "skill.discovered")
    assert discovery["payload"]["route_source"] == "manual"
    assert discovery["payload"]["router_model_call_id"] is None
    assert discovery["model_call_id"] is None


def test_agent_manual_resource_read_still_uses_tool_pipeline(tmp_path):
    _package(tmp_path)
    agent = Agent.create(tmp_path)
    llm = ManualCaptureLLM(use_tool=True)
    agent.llm = llm

    result = agent.run("/skill manual-skill read the guide", persist_memory=False)

    assert result.success is True
    assert len(result.steps) == 1
    assert result.steps[0].tool_result.ok is True
    assert result.steps[0].tool_result.content == "manual guide"
    assert result.permission_events
    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        item["event_type"] == "runtime.notice"
        and item["payload"]["code"] == "tool_executor.skill_resource_loaded"
        for item in events
    )


def test_invalid_manual_invocation_records_failed_run_without_tool_execution(tmp_path):
    agent = Agent.create(tmp_path)
    llm = ManualCaptureLLM()
    agent.llm = llm

    with pytest.raises(SkillInvocationError, match="Unknown Skill"):
        agent.run("/skill missing do work", persist_memory=False)

    assert llm.selection_calls == 0
    assert llm.contexts == []
    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        statuses = conn.execute("SELECT status FROM trace_runs").fetchall()
    assert statuses == [("failed",)]


def test_offline_manual_code_review_uses_visible_review_tools_without_denial(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    agent = Agent.create(tmp_path)

    result = agent.run(
        "/skill code_review review current changes",
        persist_memory=False,
    )

    assert result.skill_route_source == "manual"
    assert result.steps[0].tool_call.name == "git_diff"
    assert all(
        "Collaboration stage denied" not in step.tool_result.content
        for step in result.steps
        if step.tool_result is not None
    )


def test_cli_labels_manual_skill_route_as_manual(tmp_path, monkeypatch):
    monkeypatch.setenv("MINICODE_LLM_ENABLED", "false")
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "run",
            "/skill code_review review current changes",
            "--workspace",
            str(tmp_path),
            "--no-memory",
        ],
    )

    assert result.exit_code == 0
    assert "Selected skill: code_review (manual)" in result.output
