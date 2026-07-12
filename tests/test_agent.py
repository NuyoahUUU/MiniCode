from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from minicode.agent.loop import Agent
from minicode.agent.models import AgentStep, LLMResponse, ToolCall, ToolResult
from minicode.collaboration.models import CollaborationQualityGateResult
from minicode.llm.base import (
    BaseLLM,
    SkillSelectionInvalid,
    SkillSelectionUnavailable,
)
from minicode.llm.factory import FallbackLLM


class CaptureLLM(BaseLLM):
    provider_name = "capture"

    def __init__(self):
        self.tools = None
        self.context = ""

    def next_response(self, task, context, steps, tools):
        self.tools = tools
        self.context = context
        return LLMResponse(thought="direct", final_answer="hello")


class ModelSelectingCaptureLLM(CaptureLLM):
    provider_name = "kimi_code"

    def __init__(self, selected_skill):
        super().__init__()
        self.selected_skill = selected_skill
        self.skill_catalog = None

    def select_skill(self, task, catalog):
        self.skill_catalog = catalog
        return self.selected_skill


class UnavailableSelectionCaptureLLM(ModelSelectingCaptureLLM):
    def select_skill(self, task, catalog):
        raise SkillSelectionUnavailable("Kimi selection unavailable")


class InvalidSelectionCaptureLLM(ModelSelectingCaptureLLM):
    def select_skill(self, task, catalog):
        raise SkillSelectionInvalid("malformed Kimi selection")


class RepeatingEmptyGrepLLM(BaseLLM):
    provider_name = "repeating-empty-grep"

    def __init__(self, workspace):
        self.workspace = workspace
        self.calls = 0

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.calls += 1
        include_hidden = self.calls != 2
        path = "." if self.calls < 3 else str(self.workspace)
        arguments = {
            "pattern": "missing_widget",
            "path": path,
            "max_results": 100,
            "include_hidden": include_hidden,
        }
        return LLMResponse(
            thought="Search for a missing widget in the current workspace.",
            tool_call=ToolCall(name="grep_code", arguments=arguments),
        )


class InterruptingLLM(BaseLLM):
    provider_name = "interrupting"

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        raise KeyboardInterrupt


class InterruptingSkillRouter:
    def route(self, task):
        raise KeyboardInterrupt


class ExplodingSkillRegistry:
    def list_skills(self):
        raise RuntimeError("skill discovery setup failed")


class OneToolThenFinalLLM(BaseLLM):
    provider_name = "one-tool-then-final"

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
                thought="Search once.",
                tool_call=ToolCall(
                    name="grep_code",
                    arguments={"pattern": "missing_widget", "path": "."},
                ),
            )
        return LLMResponse(thought="done", final_answer="review complete")


class RepeatingLargeReadLLM(BaseLLM):
    provider_name = "repeating-large-read"

    def __init__(self, workspace):
        self.workspace = workspace
        self.calls = 0

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.calls += 1
        path = "README.md" if self.calls == 1 else str(self.workspace / "README.md")
        return LLMResponse(
            thought="Read the same large file again.",
            tool_call=ToolCall(
                name="read_file",
                arguments={"path": path, "max_chars": 50_000},
            ),
        )


class CoercibleReadArgsLLM(BaseLLM):
    provider_name = "coercible-read-args"

    def __init__(self):
        self.calls = 0

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.calls += 1
        return LLMResponse(
            thought="Read with a string max_chars value.",
            tool_call=ToolCall(
                name="read_file",
                arguments={"path": "README.md", "max_chars": "10"},
            ),
        )


class MissingReadThenFinalLLM(BaseLLM):
    provider_name = "missing-read-then-final"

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
                thought="Read a missing file.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": "missing.py"},
                ),
            )
        return LLMResponse(thought="done", final_answer="review complete")


class RepeatingMissingReadLLM(BaseLLM):
    provider_name = "repeating-missing-read"

    def __init__(self):
        self.calls = 0

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.calls += 1
        return LLMResponse(
            thought="Retry the same missing file.",
            tool_call=ToolCall(
                name="read_file",
                arguments={"path": "missing.py"},
            ),
        )


class DuplicateListThenFinalLLM(BaseLLM):
    provider_name = "duplicate-list-then-final"

    def __init__(self):
        self.calls = 0

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.calls += 1
        if self.calls <= 2:
            return LLMResponse(
                thought="List the workspace.",
                tool_call=ToolCall(
                    name="list_files",
                    arguments={"path": "."},
                ),
            )
        return LLMResponse(thought="done", final_answer="summary complete")


class RepeatingBlockedCommandLLM(BaseLLM):
    provider_name = "repeating-blocked-command"

    def __init__(self):
        self.calls = 0

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.calls += 1
        return LLMResponse(
            thought="Retry a blocked command.",
            tool_call=ToolCall(
                name="run_command",
                arguments={"command": "sudo ls"},
            ),
        )


class NoProgressThenRerouteLLM(BaseLLM):
    provider_name = "kimi_code"

    def __init__(self, reroute_selection="code_review"):
        self.reroute_selection = reroute_selection
        self.selection_catalogs = []
        self.executor_tool_names = []
        self.executor_contexts = []

    def select_skill(self, task, catalog):
        self.selection_catalogs.append(catalog)
        if len(self.selection_catalogs) == 1:
            return "repo_summary"
        return self.reroute_selection

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        self.executor_tool_names.append({str(item["name"]) for item in tools})
        self.executor_contexts.append(context)
        if len(self.selection_catalogs) >= 2 and self.reroute_selection is not None:
            return LLMResponse(
                thought="The new Skill has enough existing evidence.",
                final_answer="rerouted review complete",
            )
        return LLMResponse(
            thought="Repeat one unchanged repository search.",
            tool_call=ToolCall(
                name="grep_code",
                arguments={"pattern": "missing_widget", "path": "."},
            ),
        )


def test_agent_summarize_repo_creates_trace_and_db(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n\nSmall demo repo.\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = \"demo\"\n",
        encoding="utf-8",
    )
    (tmp_path / "demo.py").write_text(
        "class Demo:\n    pass\n\ndef main():\n    return Demo()\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    agent = Agent.create(tmp_path)
    result = agent.run("summarize this repo")

    assert result.success
    assert "Repository summary" in result.final_answer
    assert "demo" in result.final_answer
    assert result.selected_skill == "repo_summary"
    assert result.skill_score > 0
    assert len(result.steps) >= 4
    assert (tmp_path / ".minicode" / "minicode.db").exists()
    assert result.trace_path.endswith(".jsonl")

    trace_lines = [
        json.loads(line)
        for line in (tmp_path / result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert any(line["event"] == "tool_call" for line in trace_lines)
    assert any(line["event"] == "skill_selected" for line in trace_lines)
    assert any(line["event"] == "permission_events" for line in trace_lines)
    assert any(line["event"] == "run_finished" for line in trace_lines)
    run_started = next(line for line in trace_lines if line["event"] == "run_started")
    available_tools = run_started["payload"]["available_tools"]
    assert available_tools
    assert all("metadata" in tool for tool in available_tools)
    assert all("risk_profile" in tool["metadata"] for tool in available_tools)
    context_events = [
        line for line in trace_lines if line["event"] == "context_built"
    ]
    assert context_events
    for event in context_events:
        payload = event["payload"]
        assert "included_step_indexes" in payload
        assert "dropped_step_indexes" in payload
        assert "truncated" in payload
        assert payload["context_chars"] <= agent.context_builder.max_chars

    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        rows = conn.execute("SELECT status FROM trace_runs").fetchall()
        permission_rows = conn.execute("SELECT allowed FROM permission_events").fetchall()
    assert rows == [("success",)]
    assert permission_rows
    assert all(row == (1,) for row in permission_rows)


def test_agent_marks_run_failed_when_max_steps_are_exhausted(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n\nSmall demo repo.\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    result = Agent.create(tmp_path, max_steps=1).run("summarize this repo")

    assert not result.success
    assert "maximum step budget exhausted" in result.final_answer
    assert result.written_memories == []

    trace_lines = [
        json.loads(line)
        for line in (tmp_path / result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    finished = [line for line in trace_lines if line["event"] == "run_finished"]
    assert finished[-1]["payload"]["success"] is False
    assert finished[-1]["payload"]["failure_reason"] == "max_steps_exhausted"

    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        rows = conn.execute("SELECT status FROM trace_runs").fetchall()
        memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()
    assert rows == [("failed",)]
    assert memories == (0,)


def test_agent_stops_after_repeated_empty_workspace_searches(tmp_path):
    agent = Agent.create(tmp_path, max_steps=10)
    repeating_llm = RepeatingEmptyGrepLLM(tmp_path.resolve())
    agent.llm = repeating_llm

    result = agent.run("审查一下 missing widget 这个工具")

    assert not result.success
    assert repeating_llm.calls == 4
    assert len(result.steps) == 4
    assert "repeated workspace searches" in result.final_answer
    assert f"Current workspace: {tmp_path.resolve()}" in result.final_answer
    assert "minicode --workspace /absolute/path/to/project" in result.final_answer
    assert "maximum step budget exhausted" not in result.final_answer
    assert result.written_memories == []

    trace_lines = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    stopped = [line for line in trace_lines if line["event"] == "agent_loop_stopped"]
    assert stopped[-1]["payload"]["tool_name"] == "grep_code"
    assert stopped[-1]["payload"]["reason"] == "unchanged_observation"
    assert stopped[-1]["payload"]["prior_step"] == 1
    assert stopped[-1]["payload"]["current_step"] == 4
    finished = [line for line in trace_lines if line["event"] == "run_finished"]
    assert (
        finished[-1]["payload"]["failure_reason"]
        == "no_progress_unchanged_observation"
    )

    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        statuses = conn.execute("SELECT status FROM trace_runs").fetchall()
        memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()
    assert statuses == [("failed",)]
    assert memories == (0,)


def test_agent_reroutes_once_after_no_progress_and_continues(tmp_path):
    agent = Agent.create(tmp_path, max_steps=6)
    llm = NoProgressThenRerouteLLM()
    agent.llm = llm

    result = agent.run("summarize and review this repo", persist_memory=False)

    assert result.success
    assert result.selected_skill == "code_review"
    assert result.skill_route_source == "model"
    assert result.final_answer == "rerouted review complete"
    assert len(result.steps) == 3
    assert len(llm.selection_catalogs) == 2
    assert "repo_summary" not in {
        item["name"] for item in llm.selection_catalogs[1]
    }
    assert "list_files" in llm.executor_tool_names[0]
    assert "list_files" not in llm.executor_tool_names[-1]
    assert "# Repository Summary" in llm.executor_contexts[0]
    assert "# Code Review" in llm.executor_contexts[-1]
    assert "references: references/checklist.md" in llm.executor_contexts[-1]
    assert "# Repository Summary" not in llm.executor_contexts[-1]

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    requested = [item for item in events if item["event"] == "skill_reroute_requested"]
    selected = [item for item in events if item["event"] == "skill_reroute_selected"]
    assert len(requested) == 1
    assert len(selected) == 1
    assert selected[0]["payload"]["previous_skill"] == "repo_summary"
    assert selected[0]["payload"]["selected_skill"] == "code_review"
    assert selected[0]["payload"]["model_call_id"].startswith("model_")


def test_agent_rejects_no_progress_reroute_without_a_new_skill(tmp_path):
    agent = Agent.create(tmp_path, max_steps=6)
    llm = NoProgressThenRerouteLLM(reroute_selection=None)
    agent.llm = llm

    result = agent.run("summarize this repo", persist_memory=False)

    assert not result.success
    assert result.selected_skill == "repo_summary"
    assert "repeated workspace searches" in result.final_answer
    assert len(llm.selection_catalogs) == 2
    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert len([item for item in events if item["event"] == "skill_reroute_requested"]) == 1
    assert len([item for item in events if item["event"] == "skill_reroute_rejected"]) == 1
    assert not [item for item in events if item["event"] == "skill_reroute_selected"]


def test_agent_records_keyboard_interrupt_as_cancelled(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = InterruptingLLM()

    with pytest.raises(KeyboardInterrupt):
        agent.run("hello")

    trace_lines = [
        json.loads(line)
        for line in agent.trace.path.read_text(encoding="utf-8").splitlines()
    ]
    cancelled = [line for line in trace_lines if line["event"] == "run_cancelled"]
    assert len(cancelled) == 1

    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        rows = conn.execute(
            "SELECT status, finished_at FROM trace_runs"
        ).fetchall()
        memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()
    assert rows[0][0] == "cancelled"
    assert rows[0][1] is not None
    assert memories == (0,)


def test_agent_cancels_run_interrupted_during_skill_routing(tmp_path):
    agent = Agent.create(tmp_path)
    agent.skill_router = InterruptingSkillRouter()

    with pytest.raises(KeyboardInterrupt):
        agent.run("hello")

    assert agent.trace.path.exists()
    events = [
        json.loads(line)["event"]
        for line in agent.trace.path.read_text(encoding="utf-8").splitlines()
    ]
    assert "run_cancelled" in events
    assert "run_finished" in events
    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        rows = conn.execute(
            "SELECT status, finished_at FROM trace_runs"
        ).fetchall()
    assert rows[0][0] == "cancelled"
    assert rows[0][1] is not None


def test_agent_marks_early_skill_discovery_error_as_failed(tmp_path):
    agent = Agent.create(tmp_path)
    agent.skill_registry = ExplodingSkillRegistry()

    with pytest.raises(RuntimeError, match="skill discovery setup failed"):
        agent.run("hello")

    events = [
        json.loads(line)
        for line in agent.trace.path.read_text(encoding="utf-8").splitlines()
    ]
    failed = [event for event in events if event["event"] == "run_failed"]
    assert len(failed) == 1
    assert "skill discovery setup failed" in failed[0]["payload"]["error"]
    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        rows = conn.execute(
            "SELECT status, finished_at FROM trace_runs"
        ).fetchall()
    assert rows[0][0] == "failed"
    assert rows[0][1] is not None


def test_agent_removes_memory_when_cancelled_after_memory_write(
    tmp_path,
    monkeypatch,
):
    agent = Agent.create(tmp_path)
    agent.llm = OneToolThenFinalLLM()
    original_record = agent.trace.record

    def interrupt_after_memory_write(event_type, payload):
        if event_type == "memories_written":
            raise KeyboardInterrupt
        original_record(event_type, payload)

    monkeypatch.setattr(agent.trace, "record", interrupt_after_memory_write)

    with pytest.raises(KeyboardInterrupt):
        agent.run("审查 missing widget")

    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        statuses = conn.execute("SELECT status FROM trace_runs").fetchall()
        memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()
    assert statuses == [("cancelled",)]
    assert memories == (0,)


def test_agent_removes_memory_when_failure_occurs_after_memory_write(
    tmp_path,
    monkeypatch,
):
    agent = Agent.create(tmp_path)
    agent.llm = OneToolThenFinalLLM()
    original_record = agent.trace.record

    def fail_after_memory_write(event_type, payload):
        if event_type == "memories_written":
            raise RuntimeError("trace write failed")
        original_record(event_type, payload)

    monkeypatch.setattr(agent.trace, "record", fail_after_memory_write)

    with pytest.raises(RuntimeError, match="trace write failed"):
        agent.run("review missing widget")

    with sqlite3.connect(tmp_path / ".minicode" / "minicode.db") as conn:
        statuses = conn.execute("SELECT status FROM trace_runs").fetchall()
        memories = conn.execute("SELECT COUNT(*) FROM memories").fetchone()
    assert statuses == [("failed",)]
    assert memories == (0,)


def test_no_progress_guard_uses_raw_fingerprint_for_compressed_observations(
    tmp_path,
):
    (tmp_path / "README.md").write_text("large output\n" * 600, encoding="utf-8")
    agent = Agent.create(tmp_path, max_steps=3)
    repeating_llm = RepeatingLargeReadLLM(tmp_path.resolve())
    agent.llm = repeating_llm

    result = agent.run("审查 README")

    assert not result.success
    assert "repeated workspace searches" in result.final_answer
    assert "maximum step budget exhausted" not in result.final_answer
    assert len(result.steps) == 3
    fingerprints = [
        step.tool_result.data["raw_content_fingerprint"]
        for step in result.steps
        if step.tool_result is not None
    ]
    assert len(fingerprints) == 3
    assert len(set(fingerprints)) == 1


def test_agent_no_skill_exposes_no_callable_tools_or_memory(tmp_path):
    agent = Agent.create(tmp_path)
    capture = CaptureLLM()
    agent.llm = capture

    result = agent.run("hello")

    assert result.success
    assert result.selected_skill is None
    assert result.collaboration_plan["tasks"] == []
    assert capture.tools == []
    assert "Skill catalog (metadata only; not authorization):" in capture.context
    assert "Active skill definition:" not in capture.context
    assert "Available tools" not in capture.context
    assert result.retrieved_memories == []
    assert result.written_memories == []


def test_agent_model_selection_expands_only_selected_skill(tmp_path):
    agent = Agent.create(tmp_path)
    capture = ModelSelectingCaptureLLM("repo_summary")
    agent.llm = capture

    result = agent.run("please orient me", persist_memory=False)

    assert result.success
    assert result.selected_skill == "repo_summary"
    assert result.skill_route_source == "model"
    assert result.skill_score == 0.0
    assert capture.skill_catalog
    assert all(
        set(entry) == {"name", "scenario", "permission"}
        for entry in capture.skill_catalog
    )
    assert "Active skill definition:" in capture.context
    assert "name: repo_summary" in capture.context
    assert "tools: list_files, read_file, grep_code, git_diff" in capture.context
    assert "resource_base: .minicode/skills/repo_summary" in capture.context
    assert "# Repository Summary" in capture.context
    assert "assets: assets/summary-template.md" in capture.context
    assert "Only inspect files inside the workspace" in capture.context
    assert "Analyze pytest failures and propose" not in capture.context
    assert "May run safe test commands" not in capture.context
    assert {tool["name"] for tool in capture.tools} == {
        "list_files",
        "read_file",
        "grep_code",
        "git_diff",
        "read_skill_resource",
    }

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    discovery = next(event for event in events if event["event"] == "skill_discovery")
    assert discovery["payload"]["route_source"] == "model"
    assert discovery["payload"]["selected_skill"] == "repo_summary"


def test_agent_model_no_match_continues_normal_no_tool_conversation(tmp_path):
    agent = Agent.create(tmp_path)
    capture = ModelSelectingCaptureLLM(None)
    agent.llm = capture

    result = agent.run("review current changes", persist_memory=True)

    assert result.success
    assert result.final_answer == "hello"
    assert result.selected_skill is None
    assert result.skill_route_source == "model_no_match"
    assert capture.tools == []
    assert result.retrieved_memories == []
    assert result.written_memories == []

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    discovery = next(event for event in events if event["event"] == "skill_discovery")
    assert discovery["payload"]["route_source"] == "model_no_match"
    assert discovery["payload"]["selected_skill"] is None


def test_agent_invalid_model_skill_fails_closed_and_records_trace(tmp_path):
    agent = Agent.create(tmp_path)
    capture = ModelSelectingCaptureLLM("unknown_skill")
    agent.llm = capture

    result = agent.run("review current changes", persist_memory=True)

    assert result.success
    assert result.selected_skill is None
    assert result.skill_route_source == "model_invalid"
    assert capture.tools == []
    assert result.retrieved_memories == []
    assert result.written_memories == []

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    discovery = next(event for event in events if event["event"] == "skill_discovery")
    assert discovery["payload"]["route_source"] == "model_invalid"
    assert discovery["payload"]["selected_skill"] is None


def test_agent_fallback_llm_invalid_selection_fails_closed_without_lexical_route(
    tmp_path,
):
    agent = Agent.create(tmp_path)
    primary = InvalidSelectionCaptureLLM(None)
    fallback = CaptureLLM()
    agent.llm = FallbackLLM(primary=primary, fallback=fallback)

    result = agent.run("review current changes", persist_memory=True)

    assert result.success
    assert result.final_answer == "hello"
    assert result.selected_skill is None
    assert result.skill_route_source == "model_invalid"
    assert primary.tools == []
    assert fallback.tools is None
    assert result.retrieved_memories == []
    assert result.written_memories == []

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    discovery = next(event for event in events if event["event"] == "skill_discovery")
    assert discovery["payload"]["route_source"] == "model_invalid"
    assert discovery["payload"]["selected_skill"] is None
    assert (
        discovery["payload"]["fallback_reason"]
        == "Model Skill selection response was invalid."
    )


def test_agent_unavailable_model_selection_records_lexical_fallback(tmp_path):
    agent = Agent.create(tmp_path)
    capture = UnavailableSelectionCaptureLLM(None)
    agent.llm = capture

    result = agent.run("review current changes", persist_memory=False)

    assert result.success
    assert result.selected_skill == "code_review"
    assert result.skill_route_source == "lexical_fallback"
    assert "Active skill definition:" in capture.context

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    discovery = next(event for event in events if event["event"] == "skill_discovery")
    assert discovery["payload"]["route_source"] == "lexical_fallback"
    assert (
        discovery["payload"]["fallback_reason"]
        == "Model Skill selection unavailable."
    )


def test_agent_passes_conversation_history_to_llm_context(tmp_path):
    agent = Agent.create(tmp_path)
    capture = CaptureLLM()
    agent.llm = capture

    agent.run(
        "what did I say",
        persist_memory=False,
        conversation_history=[
            {"role": "user", "content": "call it MiniCode"},
            {"role": "assistant", "content": "understood"},
        ],
    )

    assert "Conversation history:" in capture.context
    assert "user: call it MiniCode" in capture.context
    assert "assistant: understood" in capture.context


def test_agent_injects_agents_md_into_final_model_context(tmp_path):
    (tmp_path / "AGENTS.md").write_text(
        "Always cite concrete files in architecture reports.",
        encoding="utf-8",
    )
    agent = Agent.create(tmp_path)
    capture = ModelSelectingCaptureLLM(None)
    agent.llm = capture

    result = agent.run("hello", persist_memory=False)

    assert result.success
    assert "source=AGENTS.md" in capture.context
    assert "Always cite concrete files" in capture.context
    assert "authority=project_rule" in capture.context


def test_agent_rejects_coercible_tool_arguments_before_review(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    agent = Agent.create(tmp_path)
    llm = CoercibleReadArgsLLM()
    agent.llm = llm

    result = agent.run("review current code changes")

    assert not result.success
    assert llm.calls == 1
    assert result.steps == []
    assert result.permission_events == []
    assert result.written_memories == []
    assert "invalid tool call" in result.final_answer.lower()

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    rejected = [event for event in events if event["event"] == "tool_call_rejected"]
    assert rejected[-1]["payload"]["tool_name"] == "read_file"
    assert rejected[-1]["payload"]["invalid_fields"] == ["max_chars"]
    assert set(rejected[-1]["payload"]) == {
        "step",
        "tool_name",
        "invalid_fields",
        "reason",
    }


def test_agent_final_tool_failure_cannot_be_overridden_by_final_answer(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = MissingReadThenFinalLLM()

    result = agent.run("review current code changes")

    assert not result.success
    assert result.steps[-1].tool_result is not None
    assert not result.steps[-1].tool_result.ok
    assert "tool execution failed" in result.final_answer.lower()
    assert result.written_memories == []

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    finished = [event for event in events if event["event"] == "run_finished"]
    assert finished[-1]["payload"]["failure_reason"] == "tool_execution_failed"


def test_agent_stops_after_repeated_identical_read_failures(tmp_path):
    agent = Agent.create(tmp_path, max_steps=5)
    llm = RepeatingMissingReadLLM()
    agent.llm = llm

    result = agent.run("review current code changes")

    assert not result.success
    assert llm.calls == 3
    assert len(result.steps) == 3
    assert "repeated workspace searches" in result.final_answer.lower()
    assert "maximum step budget" not in result.final_answer.lower()
    assert result.written_memories == []


def test_agent_tolerates_one_duplicate_read_before_final_answer(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    agent = Agent.create(tmp_path, max_steps=4)
    llm = DuplicateListThenFinalLLM()
    agent.llm = llm

    result = agent.run("summarize this repo", persist_memory=False)

    assert result.success
    assert llm.calls == 3
    assert len(result.steps) == 2
    assert result.final_answer == "summary complete"


def test_fix_pytest_fails_when_a_later_non_test_tool_fails():
    gate_results = [
        CollaborationQualityGateResult(
            gate_id=gate_id,
            passed=True,
            reason="passed",
        )
        for gate_id in [
            "initial_pytest_failure",
            "patch_preview_before_write",
            "workspace_write_approved",
            "final_pytest_passed",
        ]
    ]
    steps = [
        AgentStep(
            index=1,
            thought="initial failure",
            tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
            tool_result=ToolResult(
                name="run_tests",
                ok=False,
                content="failed",
            ),
        ),
        AgentStep(
            index=2,
            thought="verification passed",
            tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
            tool_result=ToolResult(
                name="run_tests",
                ok=True,
                content="passed",
            ),
        ),
        AgentStep(
            index=3,
            thought="diff failed",
            tool_call=ToolCall(name="git_diff", arguments={"path": "."}),
            tool_result=ToolResult(
                name="git_diff",
                ok=False,
                content="not a git repository",
            ),
        ),
    ]

    reason = Agent._critical_failure_reason(
        selected_skill="fix_pytest",
        steps=steps,
        gate_results=gate_results,
        collaboration_denied=False,
        permission_denied=False,
    )

    assert reason == "tool_execution_failed"


def test_permission_denial_takes_precedence_over_max_steps(tmp_path):
    agent = Agent.create(tmp_path, max_steps=2)
    llm = RepeatingBlockedCommandLLM()
    agent.llm = llm

    result = agent.run("run command sudo ls", persist_memory=False)

    assert not result.success
    assert llm.calls == 2
    assert "permission review" in result.final_answer.lower()
    assert "maximum step budget" not in result.final_answer.lower()

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    finished = [event for event in events if event["event"] == "run_finished"]
    assert finished[-1]["payload"]["failure_reason"] == "permission_denied"
    assert not [event for event in events if event["event"].startswith("skill_reroute_")]


def test_fix_pytest_permission_denial_takes_precedence_over_passing_tests():
    gate_results = [
        CollaborationQualityGateResult(
            gate_id=gate_id,
            passed=True,
            reason="passed",
        )
        for gate_id in [
            "initial_pytest_failure",
            "patch_preview_before_write",
            "workspace_write_approved",
            "final_pytest_passed",
        ]
    ]
    steps = [
        AgentStep(
            index=1,
            thought="initial failure",
            tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
            tool_result=ToolResult(
                name="run_tests",
                ok=False,
                content="failed",
            ),
        ),
        AgentStep(
            index=2,
            thought="verification passed",
            tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
            tool_result=ToolResult(
                name="run_tests",
                ok=True,
                content="passed",
            ),
        ),
    ]

    reason = Agent._critical_failure_reason(
        selected_skill="fix_pytest",
        steps=steps,
        gate_results=gate_results,
        collaboration_denied=False,
        permission_denied=True,
    )

    assert reason == "permission_denied"


def test_rule_based_safe_shell_executes_the_authorized_command(tmp_path):
    result = Agent.create(tmp_path).run(
        "run command pwd",
        persist_memory=False,
    )

    assert result.success
    assert result.selected_skill == "safe_shell"
    assert [step.tool_call.name for step in result.steps] == ["run_command"]
    assert result.steps[0].tool_call.arguments["command"] == "pwd"
    assert result.steps[0].tool_result is not None
    assert result.steps[0].tool_result.ok
    assert (
        result.steps[0].tool_result.data["approval_origin"]
        == "policy_auto_approved"
    )


def test_rule_based_safe_shell_reports_permission_denial(tmp_path):
    result = Agent.create(tmp_path).run(
        "run command sudo ls",
        persist_memory=False,
    )

    assert not result.success
    assert result.selected_skill == "safe_shell"
    assert [step.tool_call.name for step in result.steps] == ["run_command"]
    assert "permission review" in result.final_answer.lower()

    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    finished = [event for event in events if event["event"] == "run_finished"]
    assert finished[-1]["payload"]["failure_reason"] == "permission_denied"
