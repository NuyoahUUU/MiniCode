from __future__ import annotations

from pathlib import Path

from minicode.agent.models import AgentStep, ToolResult
from minicode.context.builder import ContextBuildResult, ContextBuilder


def _step(index: int, marker: str) -> AgentStep:
    return AgentStep(
        index=index,
        thought=f"Observe {marker}",
        tool_result=ToolResult(
            name="read_file",
            ok=True,
            content=f"{marker}: " + marker.lower() * 90,
        ),
    )


def test_context_budget_keeps_latest_observation_and_core_fields():
    builder = ContextBuilder(Path("/workspace"), max_chars=360)
    steps = [_step(1, "OLD_RESULT"), _step(2, "NEW_RESULT")]

    result = builder.build_with_metadata(task="inspect repo", steps=steps)

    assert isinstance(result, ContextBuildResult)
    assert "Task: inspect repo" in result.content
    assert "Workspace: /workspace" in result.content
    assert "Approved: false" in result.content
    assert "NEW_RESULT" in result.content
    assert "OLD_RESULT" not in result.content
    assert "[context compacted]" in result.content
    assert result.included_step_indexes == [2]
    assert result.dropped_step_indexes == [1]
    assert result.truncated is True
    assert len(result.content) <= builder.max_chars


def test_context_build_remains_string_compatible():
    builder = ContextBuilder(Path("/workspace"), max_chars=360)

    context = builder.build(task="inspect repo", steps=[_step(1, "RESULT")])

    assert isinstance(context, str)
    assert "RESULT" in context


def test_context_budget_preserves_core_labels_with_long_values():
    builder = ContextBuilder(
        Path("/workspace/" + "nested/" * 30),
        max_chars=160,
    )

    result = builder.build_with_metadata(
        task="inspect " + "very-long-task " * 80,
        steps=[_step(1, "LATEST")],
        approved=True,
    )

    assert "Task:" in result.content
    assert "Workspace:" in result.content
    assert "Approved: true" in result.content
    assert len(result.content) <= builder.max_chars


def test_context_keeps_compact_catalog_and_expands_only_active_skill():
    context = ContextBuilder(Path("/workspace")).build(
        task="list capabilities",
        steps=[],
        skill_catalog=[
            {
                "name": "repo_summary",
                "scenario": "Use for repository overviews",
                "permission": "read_only",
            },
            {
                "name": "fix_pytest",
                "scenario": "Use for failing pytest tests",
                "permission": "workspace_command",
            },
        ],
        active_skill={
            "name": "repo_summary",
            "description": "Summarize repository structure",
            "intent": "Use for repository overviews",
            "tags": ["repo", "summary"],
            "tools": ["list_files", "read_file", "grep_code"],
            "permission": "read_only",
            "boundary": "workspace only",
            "examples": ["summarize this repo"],
        },
    )

    assert "Skill catalog (metadata only; not authorization):" in context
    assert "skill repo_summary" in context
    assert "skill fix_pytest" in context
    assert "Active skill definition:" in context
    assert "description: Summarize repository structure" in context
    assert "tools: list_files, read_file, grep_code" in context
    assert "boundary: workspace only" in context
    assert "examples: summarize this repo" in context
    assert "Use for failing pytest tests" in context
    assert "workspace_command" in context
    assert "Analyze pytest failures" not in context


def test_context_without_active_skill_exposes_no_full_skill_definition():
    context = ContextBuilder(Path("/workspace")).build(
        task="hello",
        steps=[],
        skill_catalog=[
            {
                "name": "repo_summary",
                "scenario": "Use for repository overviews",
                "permission": "read_only",
            }
        ],
    )

    assert "Skill catalog (metadata only; not authorization):" in context
    assert "skill repo_summary" in context
    assert "Active skill definition:" not in context
    assert "boundary:" not in context
    assert "tools:" not in context


def test_context_budget_prioritizes_active_skill_over_long_history():
    builder = ContextBuilder(Path("/workspace"), max_chars=16_000)

    result = builder.build_with_metadata(
        task="summarize repository",
        steps=[],
        project_instructions="P" * 3_000,
        conversation_history=[
            {"role": "user", "content": "H" * 14_000}
        ],
        skill_catalog=[
            {
                "name": "repo_summary",
                "scenario": "Use for repository overviews",
                "permission": "read_only",
            }
        ],
        active_skill={
            "name": "repo_summary",
            "description": "Summarize repository structure",
            "intent": "Use for repository overviews",
            "tags": ["repo", "summary"],
            "tools": ["list_files", "read_file", "grep_code"],
            "permission": "read_only",
            "boundary": "workspace only",
            "examples": ["summarize this repo"],
        },
    )

    assert len(result.content) <= builder.max_chars
    assert result.truncated is True
    assert "Active skill definition:" in result.content
    assert "tools: list_files, read_file, grep_code" in result.content
    assert "boundary: workspace only" in result.content


def test_context_includes_conversation_history():
    context = ContextBuilder(Path("/workspace")).build(
        task="what did I say",
        steps=[],
        conversation_history=[
            {"role": "user", "content": "call it MiniCode"},
            {"role": "assistant", "content": "understood"},
        ],
    )

    assert "Conversation history:" in context
    assert "user: call it MiniCode" in context
    assert "assistant: understood" in context
