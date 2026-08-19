from __future__ import annotations

from minicode.agent.models import ToolCall
from minicode.security.policy import SecurityPolicy
from minicode.tools.registry import create_default_registry


def test_file_tools_and_grep(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "app.py").write_text(
        "class App:\n    pass\n\ndef run():\n    return 'ok'\n",
        encoding="utf-8",
    )
    registry = create_default_registry()
    policy = SecurityPolicy(tmp_path)

    listed = registry.execute(
        ToolCall(name="list_files", arguments={"path": "."}),
        workspace=tmp_path,
        policy=policy,
    )
    assert listed.ok
    assert "pkg/app.py" in listed.data["files"]

    read = registry.execute(
        ToolCall(name="read_file", arguments={"path": "pkg/app.py"}),
        workspace=tmp_path,
        policy=policy,
    )
    assert read.ok
    assert "class App" in read.content

    grep = registry.execute(
        ToolCall(
            name="grep_code",
            arguments={"path": ".", "pattern": r"^(class|def)\s+"},
        ),
        workspace=tmp_path,
        policy=policy,
    )
    assert grep.ok
    assert len(grep.data["matches"]) == 2


def test_direct_run_command_requires_permit_and_still_uses_security_policy(tmp_path):
    registry = create_default_registry()
    policy = SecurityPolicy(tmp_path)

    without_permit = registry.execute(
        ToolCall(name="run_command", arguments={"command": "python --version"}),
        workspace=tmp_path,
        policy=policy,
    )
    assert not without_permit.ok
    assert (
        without_permit.data["error_code"]
        == "execution_authorization_required"
    )

    blocked = registry.execute(
        ToolCall(name="run_command", arguments={"command": "sudo ls"}),
        workspace=tmp_path,
        policy=policy,
    )
    assert not blocked.ok
    assert "sudo is blocked" in blocked.content
