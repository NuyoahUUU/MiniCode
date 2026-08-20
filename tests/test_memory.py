from __future__ import annotations

from datetime import datetime, timezone
import json
import subprocess

from typer.testing import CliRunner

from minicode.agent.loop import Agent
from minicode.agent.models import AgentStep, ToolCall, ToolResult
from minicode.cli import app
from minicode.memory.extractor import MemoryExtractor
from minicode.memory.models import MemoryCandidate, MemorySourceKind, MemoryType
from minicode.memory.scoring import MemoryScorer
from minicode.memory.store import MemoryStore, SQLiteStore


def _memory_store(tmp_path):
    sqlite_store = SQLiteStore(tmp_path)
    sqlite_store.initialize()
    return MemoryStore(sqlite_store)


def test_memory_scorer_combines_relevance_confidence_importance_and_scope(tmp_path):
    store = _memory_store(tmp_path)
    current = store.add_memory(
        MemoryCandidate(
            memory_type=MemoryType.USER_PREFERENCE,
            title="response preference",
            content="Prefer concise Chinese answers.",
            tags=["concise", "chinese"],
            source_trace_id="conversation",
            confidence=1.0,
            importance=0.9,
            semantic_key="preference:response-style",
            scope="project:minicode",
            source_kind=MemorySourceKind.CONVERSATION_EXPLICIT,
        )
    )
    other = store.add_memory(
        MemoryCandidate(
            memory_type=MemoryType.USER_PREFERENCE,
            title="response preference",
            content="Prefer verbose English answers.",
            tags=["verbose", "english"],
            source_trace_id="conversation",
            confidence=1.0,
            importance=0.9,
            semantic_key="preference:response-style",
            scope="project:other",
            source_kind=MemorySourceKind.CONVERSATION_EXPLICIT,
        )
    )

    results = store.search_memory(
        "concise Chinese answers",
        scope="project:minicode",
        memory_types={MemoryType.USER_PREFERENCE},
    )

    assert [item.memory.id for item in results] == [current.id]
    assert other.id not in [item.memory.id for item in results]
    assert 0.0 <= results[0].score <= 1.2


def test_mark_used_updates_only_active_selected_memories(tmp_path):
    store = _memory_store(tmp_path)
    active = store.add_memory(
        MemoryCandidate(
            memory_type=MemoryType.USER_FACT,
            title="user fact",
            content="The user writes Python.",
            tags=["python"],
            source_trace_id="conversation",
            confidence=1.0,
        )
    )
    used_at = "2026-08-20T08:00:00+00:00"

    store.mark_used([active.id], used_at=used_at)
    record = {item.id: item for item in store.list_records()}[active.id]

    assert record.use_count == 1
    assert record.last_used_at == used_at


def test_memory_store_add_search_list_delete(tmp_path):
    store = _memory_store(tmp_path)
    record = store.add_memory(
        MemoryCandidate(
            memory_type="procedural",
            title="fix_pytest: import error",
            content="Task type: fix_pytest\nTools used: run_command\nVerification commands: pytest",
            tags=["fix_pytest", "pytest", "run_command"],
            source_trace_id="trace-1",
            confidence=0.9,
        )
    )

    listed = store.list_memory()
    assert listed[0].id == record.id

    results = store.search_memory("pytest 报错")
    assert results
    assert results[0].memory.id == record.id
    assert "pytest" in results[0].matched_terms

    assert store.delete_memory(record.id)
    assert not store.list_memory()


def test_memory_extractor_keeps_procedure_not_code_facts():
    steps = [
        AgentStep(
            index=1,
            thought="Run tests.",
            tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
            tool_result=ToolResult(
                name="run_tests",
                ok=False,
                content="FAILED tests/test_calculator.py:24: AssertionError",
                error="AssertionError at tests/test_calculator.py:24",
                data={
                    "command": "python -m pytest -q",
                    "failure_reports": [
                        {
                            "test_name": "test_average",
                            "file_path": "tests/test_calculator.py",
                            "line_number": 24,
                            "error_type": "AssertionError",
                            "assertion_summary": "assert 1.5 == 2.0",
                        }
                    ],
                },
            ),
        ),
        AgentStep(
            index=2,
            thought="Read source.",
            tool_call=ToolCall(
                name="read_file", arguments={"path": "buggy_math/calculator.py"}
            ),
            tool_result=ToolResult(
                name="read_file",
                ok=True,
                content="return sum(values) / (len(values) + 1)",
            ),
        ),
        AgentStep(
            index=3,
            thought="Apply patch.",
            tool_call=ToolCall(name="apply_patch", arguments={"path": "bug.py"}),
            tool_result=ToolResult(name="apply_patch", ok=True, content="diff --git"),
        ),
        AgentStep(
            index=4,
            thought="Verify.",
            tool_call=ToolCall(name="run_tests", arguments={"path": "."}),
            tool_result=ToolResult(
                name="run_tests",
                ok=True,
                content="4 passed",
                data={"command": "python -m pytest -q"},
            ),
        ),
    ]

    memories = MemoryExtractor().extract_success(
        task="fix failing pytest in buggy_math/calculator.py",
        source_trace_id="trace-memory-hygiene",
        selected_skill="fix_pytest",
        steps=steps,
        final_answer=(
            "changed_files: buggy_math/calculator.py:17\n"
            "return sum(values) / len(values)\n"
            "diff --git a/buggy_math/calculator.py"
        ),
    )

    assert len(memories) == 1
    memory = memories[0]
    assert memory.title == "fix_pytest: successful workflow"
    assert "Procedure: run_tests -> read_file -> apply_patch" in memory.content
    assert "Failure signals: AssertionError" in memory.content
    assert "Verification commands: python -m pytest -q" in memory.content
    assert "calculator.py" not in memory.content
    assert ":17" not in memory.content
    assert "return sum(values)" not in memory.content
    assert "diff --git" not in memory.content


def test_agent_writes_memory_and_retrieves_it_on_similar_task(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n\nSmall demo repo.\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = \"demo\"\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    first = Agent.create(tmp_path).run("summarize this repo")
    assert first.written_memories

    records = _memory_store(tmp_path).list_records(include_inactive=True)
    assert records
    assert records[0].status.value == "CANDIDATE"
    assert "repo_summary" in records[0].tags

    second = Agent.create(tmp_path).run("summarize this repo again")
    assert second.retrieved_memories == []

    third = Agent.create(tmp_path).run("summarize this repo once more")
    assert third.retrieved_memories
    assert third.retrieved_memories[0]["id"] == records[0].id

    trace_events = [
        json.loads(line)
        for line in (tmp_path / third.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    context_events = [event for event in trace_events if event["event_type"] == "context.built"]
    assert context_events
    assert records[0].id not in json.dumps(trace_events)


def test_agent_no_memory_disables_successful_write(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    result = Agent.create(tmp_path).run("summarize this repo", persist_memory=False)

    assert result.success
    assert result.written_memories == []
    assert _memory_store(tmp_path).list_memory() == []


def test_memory_cli_list_search_delete(tmp_path):
    record = _memory_store(tmp_path).add_memory(
        MemoryCandidate(
            memory_type="project",
            title="repo_summary: MiniCode overview",
            content="Use list_files and read_file to summarize this repo.",
            tags=["repo_summary", "summary"],
            source_trace_id="trace-2",
            confidence=0.8,
        )
    )
    runner = CliRunner()

    listed = runner.invoke(app, ["memory", "list", "--workspace", str(tmp_path)])
    assert listed.exit_code == 0
    assert record.id in listed.output

    searched = runner.invoke(
        app,
        ["memory", "search", "summary", "--workspace", str(tmp_path)],
    )
    assert searched.exit_code == 0
    assert record.id in searched.output

    deleted = runner.invoke(
        app,
        ["memory", "delete", record.id, "--workspace", str(tmp_path)],
    )
    assert deleted.exit_code == 0
    assert f"Deleted memory: {record.id}" in deleted.output
    assert _memory_store(tmp_path).list_memory() == []


def test_memory_cli_displays_scores_and_forgets_without_deleting_row(tmp_path):
    record = _memory_store(tmp_path).add_memory(
        MemoryCandidate(
            memory_type="USER_PREFERENCE",
            title="response preference",
            content="Prefer concise answers.",
            tags=["concise"],
            source_trace_id="conversation",
            confidence=1.0,
            importance=0.9,
            semantic_key="preference:response-style",
            scope="global",
        )
    )
    runner = CliRunner()

    listed = runner.invoke(
        app,
        ["memory", "list", "--workspace", str(tmp_path)],
    )
    forgotten = runner.invoke(
        app,
        ["memory", "forget", record.id, "--workspace", str(tmp_path)],
    )

    assert "confidence=1.00" in listed.output
    assert "importance=0.90" in listed.output
    assert "uses=0" in listed.output
    assert forgotten.exit_code == 0
    all_rows = _memory_store(tmp_path).list_records(include_inactive=True)
    assert all_rows[0].id == record.id
    assert all_rows[0].status.value == "FORGOTTEN"
