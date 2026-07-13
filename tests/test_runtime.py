from __future__ import annotations

import json
import subprocess
import sys

from typer.testing import CliRunner

from minicode.agent.loop import Agent
from minicode.cli import app
from minicode.runtime.commands import SlashCommandRegistry
from minicode.runtime.config import ProjectConfigLoader
from minicode.runtime.hooks import HookManager
from minicode.runtime.session import RuntimeSession


def test_runtime_session_can_be_imported_directly_without_cycle():
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from minicode.runtime.session import RuntimeSession; "
                "print(RuntimeSession.__name__)"
            ),
        ],
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "RuntimeSession"


def test_runtime_session_centralizes_workspace_services(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")

    session = RuntimeSession.create(tmp_path)
    state = session.state()

    assert state.workspace == str(tmp_path.resolve())
    assert state.project_name == tmp_path.name
    assert "/summary" in state.slash_commands
    assert session.registry.get("list_files")
    assert session.permission_broker.trace.path == session.trace.path
    assert (tmp_path / ".minicode" / "minicode.db").exists()
    assert (
        tmp_path / ".minicode" / "skills" / "repo_summary" / "SKILL.md"
    ).exists()


def test_project_config_loader_reads_project_instruction_files(tmp_path):
    (tmp_path / "MINICODE.md").write_text(
        "# Instructions\n\nAlways prefer deterministic demos.\n",
        encoding="utf-8",
    )

    config = ProjectConfigLoader().load(tmp_path)

    assert config.project_name == tmp_path.name
    assert "MINICODE.md" in config.config_files[0]
    assert "Always prefer deterministic demos" in config.project_instructions


def test_slash_command_registry_resolves_builtin_commands():
    registry = SlashCommandRegistry()
    command, task = registry.resolve("/fix-pytest calculator") or (None, "")

    assert command is not None
    assert command.name == "/fix-pytest"
    assert task == "fix failing pytest calculator"


def test_commands_cli_list_and_show():
    runner = CliRunner()

    listed = runner.invoke(app, ["commands", "list"])
    assert listed.exit_code == 0
    assert "/summary" in listed.output
    assert "/fix-pytest" in listed.output

    shown = runner.invoke(app, ["commands", "show", "/summary"])
    assert shown.exit_code == 0
    assert '"name": "/summary"' in shown.output


def test_hook_manager_loads_safe_metadata_hooks(tmp_path):
    hooks_dir = tmp_path / ".minicode"
    hooks_dir.mkdir()
    (hooks_dir / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": [
                    {
                        "name": "audit-tool",
                        "event": "before_tool",
                        "description": "Record tool call metadata.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    manager = HookManager.create(tmp_path)
    emitted = manager.emit("before_tool", {"tool_name": "list_files"})

    assert manager.list_hooks()[0].name == "audit-tool"
    assert emitted[0]["status"] == "recorded"
    assert emitted[0]["payload_keys"] == ["tool_name"]


def test_agent_records_runtime_session_and_slash_command_in_trace(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n\nSmall demo repo.\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    result = Agent.create(tmp_path).run("/summary", persist_memory=False)

    assert result.success
    assert result.task.startswith("summarize this repo")
    trace_events = [
        json.loads(line)
        for line in (tmp_path / result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    assert any(event["event_type"] == "run.started" for event in trace_events)
    selected = next(
        event for event in trace_events if event["event_type"] == "skill.selected"
    )
    assert selected["payload"]["selection_source"] == "slash_command"
