from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.cli import app
from minicode.context.artifact_store import ArtifactStore
from minicode.memory.store import MemoryStore, SQLiteStore


ROOT = Path(__file__).resolve().parents[1]
BUGGY_PROJECT = ROOT / "examples" / "buggy_project"
BUGGY_DISCOUNT_PROJECT = ROOT / "examples" / "buggy_discount_project"


class ImmediateFinalLLM:
    def next_response(self, task, context, steps, tools):
        return LLMResponse(
            thought="Stop before pytest verification.",
            final_answer="pretend pytest repair report",
        )


class OutOfOrderFixLLM:
    def next_response(self, task, context, steps, tools):
        if not steps:
            return LLMResponse(
                thought="Skip test collection and read source immediately.",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": "buggy_math/calculator.py"},
                ),
            )
        return LLMResponse(
            thought="Stop after the denied call.",
            final_answer="out-of-order workflow stopped",
        )


def test_buggy_project_starts_with_failing_pytest():
    completed = subprocess.run(
        ["python", "-m", "pytest", "-q"],
        cwd=BUGGY_PROJECT,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode != 0
    assert "test_average_uses_actual_item_count" in completed.stdout


def test_minicode_fix_pytest_demo_closes_loop(tmp_path):
    workspace = tmp_path / "buggy_project"
    shutil.copytree(BUGGY_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True, capture_output=True)

    result = Agent.create(workspace).run("fix failing pytest", approved=True)

    assert result.selected_skill == "fix_pytest"
    assert "failed_test_summary:" in result.final_answer
    assert "changed_files: buggy_math/calculator.py" in result.final_answer
    assert "git_diff:" in result.final_answer
    assert "final_test_status: passed" in result.final_answer
    assert "return sum(values) / len(values)" in (
        workspace / "buggy_math" / "calculator.py"
    ).read_text(encoding="utf-8")

    first_test_step = next(
        step
        for step in result.steps
        if step.tool_result and step.tool_result.name == "run_tests"
    )
    assert first_test_step.tool_result is not None
    assert first_test_step.tool_result.data["failure_reports"] == [
        {
            "test_name": "test_average_uses_actual_item_count",
            "file_path": "tests/test_calculator.py",
            "line_number": 24,
            "error_type": "AssertionError",
            "assertion_summary": "assert 1.5 == 2.0",
        }
    ]

    tool_calls = [step.tool_call for step in result.steps if step.tool_call]
    discovery_calls = [
        (call.name, call.arguments.get("path")) for call in tool_calls[:5]
    ]
    assert discovery_calls == [
        ("run_tests", "."),
        ("list_files", "."),
        ("read_file", "tests/test_calculator.py"),
        ("grep_code", "."),
        ("read_file", "buggy_math/calculator.py"),
    ]
    source_read_index = next(
        index
        for index, call in enumerate(tool_calls)
        if call.name == "read_file"
        and call.arguments.get("path") == "buggy_math/calculator.py"
    )
    patch_index = next(
        index for index, call in enumerate(tool_calls) if call.name == "apply_patch"
    )
    assert source_read_index < patch_index

    completed = subprocess.run(
        ["python", "-m", "pytest", "-q"],
        cwd=workspace,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0
    assert "4 passed" in completed.stdout

    trace_events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert any(event["event"] == "permission_events" for event in trace_events)
    analyzed_events = [
        event
        for event in trace_events
        if event["event"] == "pytest_failure_analyzed"
    ]
    assert analyzed_events[0]["payload"]["step"] == first_test_step.index
    assert analyzed_events[0]["payload"]["tool_name"] == "run_tests"
    assert analyzed_events[0]["payload"]["reports"] == (
        first_test_step.tool_result.data["failure_reports"]
    )
    assert any(
        event["event"] == "tool_result"
        and event["payload"].get("raw_output_artifact_id")
        for event in trace_events
    )
    stage_events = [
        event
        for event in trace_events
        if event["event"] == "collaboration_stage_reviewed"
    ]
    assert stage_events
    assert all(event["payload"]["decision"]["allowed"] for event in stage_events)
    gate_event = next(
        event
        for event in trace_events
        if event["event"] == "collaboration_quality_gates"
    )
    assert [gate["gate_id"] for gate in gate_event["payload"]["gates"]] == [
        "initial_pytest_failure",
        "patch_preview_before_write",
        "workspace_write_approved",
        "final_pytest_passed",
    ]
    assert all(gate["passed"] for gate in gate_event["payload"]["gates"])


def test_rule_based_interactive_approval_closes_pytest_repair_loop(tmp_path):
    workspace = tmp_path / "buggy_project"
    shutil.copytree(BUGGY_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True, capture_output=True)
    requests = []

    result = Agent.create(workspace).run(
        "fix failing pytest",
        approval_callback=lambda request: requests.append(request) or True,
    )

    assert result.success
    assert [request.tool_name for request in requests] == [
        "run_tests",
        "apply_patch",
        "run_tests",
    ]
    assert len({request.tool_call_id for request in requests}) == 3
    assert len({request.canonical_arguments_hash for request in requests}) == 2
    assert "final_test_status: passed" in result.final_answer
    assert "return sum(values) / len(values)" in (
        workspace / "buggy_math" / "calculator.py"
    ).read_text(encoding="utf-8")

    sqlite_store = SQLiteStore(workspace)
    sqlite_store.initialize()
    assert ArtifactStore(workspace, sqlite_store).list()
    assert MemoryStore(sqlite_store).list_memory()


def test_cli_fix_pytest_default_step_budget_closes_loop(tmp_path):
    workspace = tmp_path / "buggy_project"
    shutil.copytree(BUGGY_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True, capture_output=True)

    result = CliRunner().invoke(
        app,
        ["run", "fix failing pytest", "--workspace", str(workspace), "--yes"],
    )

    assert result.exit_code == 0
    assert "final_test_status: passed" in result.output
    assert "maximum step budget exhausted" not in result.output
    assert "return sum(values) / len(values)" in (
        workspace / "buggy_math" / "calculator.py"
    ).read_text(encoding="utf-8")


def test_fix_pytest_without_final_passing_tests_is_not_success(tmp_path):
    workspace = tmp_path / "buggy_project"
    shutil.copytree(BUGGY_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=workspace, check=True, capture_output=True)

    result = Agent.create(workspace).run("fix failing pytest", approved=False)

    assert result.selected_skill == "fix_pytest"
    assert not result.success
    assert "final_test_status: failed" in result.final_answer
    assert "critical verification failed" in result.final_answer
    assert result.written_memories == []
    assert "return sum(values) / (len(values) + 1)" in (
        workspace / "buggy_math" / "calculator.py"
    ).read_text(encoding="utf-8")

    sqlite_store = SQLiteStore(workspace)
    sqlite_store.initialize()
    assert MemoryStore(sqlite_store).list_memory() == []


def test_fix_pytest_missing_verification_is_not_success(tmp_path):
    workspace = tmp_path / "buggy_project"
    shutil.copytree(BUGGY_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)

    agent = Agent.create(workspace)
    agent.llm = ImmediateFinalLLM()

    result = agent.run("fix failing pytest")

    assert result.selected_skill == "fix_pytest"
    assert not result.success
    assert "critical verification missing" in result.final_answer
    assert result.written_memories == []

    trace_events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    finished = [event for event in trace_events if event["event"] == "run_finished"]
    assert finished[-1]["payload"]["success"] is False
    assert finished[-1]["payload"]["failure_reason"] == "critical_verification_missing"

    sqlite_store = SQLiteStore(workspace)
    sqlite_store.initialize()
    assert MemoryStore(sqlite_store).list_memory() == []


def test_fix_pytest_stage_denial_blocks_tool_before_permission_review(tmp_path):
    workspace = tmp_path / "buggy_project"
    shutil.copytree(BUGGY_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
    agent = Agent.create(workspace)
    agent.llm = OutOfOrderFixLLM()

    result = agent.run("fix failing pytest", approved=True)

    assert not result.success
    assert "collaboration stage plan" in result.final_answer.lower()
    assert result.permission_events == []
    assert result.written_memories == []
    assert result.steps[0].tool_result is not None
    assert not result.steps[0].tool_result.ok
    assert "Collaboration stage denied" in result.steps[0].tool_result.content

    trace_events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    decision = next(
        event
        for event in trace_events
        if event["event"] == "collaboration_stage_reviewed"
    )
    assert decision["payload"]["decision"]["allowed"] is False


def test_fix_pytest_without_source_candidate_only_reports_analysis(tmp_path):
    workspace = tmp_path / "analysis_only_project"
    tests_dir = workspace / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "__init__.py").write_text("", encoding="utf-8")
    (tests_dir / "helpers.py").write_text(
        "def unknown_behavior():\n    return 1\n",
        encoding="utf-8",
    )
    (tests_dir / "test_unknown.py").write_text(
        "from tests.helpers import unknown_behavior\n\n"
        "def test_unknown_behavior():\n"
        "    assert unknown_behavior() == 2\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)

    result = Agent.create(workspace).run("fix failing pytest", approved=True)

    assert not result.success
    assert "failure_reports:" in result.final_answer
    assert "candidate_test_file: tests/test_unknown.py" in result.final_answer
    assert "candidate_source_file: none" in result.final_answer
    assert "patch_status: not_generated" in result.final_answer
    assert "final_test_status: failed" in result.final_answer
    assert any(
        step.tool_call and step.tool_call.name == "grep_code"
        for step in result.steps
    )
    assert not any(
        step.tool_call and step.tool_call.name == "apply_patch"
        for step in result.steps
    )
    assert result.written_memories == []

    trace_events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        event["event"] == "pytest_failure_analyzed" for event in trace_events
    )

    sqlite_store = SQLiteStore(workspace)
    sqlite_store.initialize()
    assert MemoryStore(sqlite_store).list_memory() == []


def test_fix_pytest_on_passing_suite_fails_initial_failure_gate(tmp_path):
    workspace = tmp_path / "passing_project"
    tests_dir = workspace / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_passing.py").write_text(
        "def test_passing():\n    assert 2 + 2 == 4\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)

    result = Agent.create(workspace).run("fix failing pytest", approved=True)

    assert not result.success
    assert "initial pytest failure" in result.final_answer.lower()
    assert result.written_memories == []

    trace_events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    gate_event = next(
        event
        for event in trace_events
        if event["event"] == "collaboration_quality_gates"
    )
    gates = {
        gate["gate_id"]: gate for gate in gate_event["payload"]["gates"]
    }
    assert gates["initial_pytest_failure"]["passed"] is False

    sqlite_store = SQLiteStore(workspace)
    sqlite_store.initialize()
    assert MemoryStore(sqlite_store).list_memory() == []


def test_discount_demo_locates_source_without_generating_patch(tmp_path):
    workspace = tmp_path / "buggy_discount_project"
    shutil.copytree(BUGGY_DISCOUNT_PROJECT, workspace)
    subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)

    original_source = (workspace / "pricing" / "discount.py").read_text(
        encoding="utf-8"
    )
    initial = subprocess.run(
        ["python", "-m", "pytest", "-q"],
        cwd=workspace,
        text=True,
        capture_output=True,
        check=False,
    )
    result = Agent.create(workspace).run("fix failing pytest", approved=True)

    assert initial.returncode != 0
    assert "test_discount_price_applies_rate" in initial.stdout
    assert not result.success
    assert "candidate_test_file: tests/test_discount.py" in result.final_answer
    assert "candidate_source_file: pricing/discount.py" in result.final_answer
    assert "patch_status: not_generated" in result.final_answer
    assert "final_test_status: failed" in result.final_answer

    tool_calls = [step.tool_call for step in result.steps if step.tool_call]
    assert [
        (call.name, call.arguments.get("path")) for call in tool_calls[:5]
    ] == [
        ("run_tests", "."),
        ("list_files", "."),
        ("read_file", "tests/test_discount.py"),
        ("grep_code", "."),
        ("read_file", "pricing/discount.py"),
    ]
    assert not any(call.name == "apply_patch" for call in tool_calls)
    assert (workspace / "pricing" / "discount.py").read_text(
        encoding="utf-8"
    ) == original_source
    assert result.written_memories == []

    first_test_result = next(
        step.tool_result
        for step in result.steps
        if step.tool_result and step.tool_result.name == "run_tests"
    )
    assert first_test_result.data["failure_reports"][0]["file_path"] == (
        "tests/test_discount.py"
    )
    assert first_test_result.data["failure_reports"][0]["error_type"] == (
        "AssertionError"
    )

    trace_events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        event["event"] == "pytest_failure_analyzed" for event in trace_events
    )

    sqlite_store = SQLiteStore(workspace)
    sqlite_store.initialize()
    assert MemoryStore(sqlite_store).list_memory() == []
