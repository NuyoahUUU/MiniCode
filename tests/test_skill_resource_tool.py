from __future__ import annotations

import json

from minicode.agent.models import ToolCall
from minicode.agent.tool_executor import ToolExecutionRequest, ToolExecutor
from minicode.collaboration.coordinator import CollaborationCoordinator
from minicode.collaboration.models import CollaborationPlan
from minicode.memory.store import SQLiteStore
from minicode.runtime.hooks import HookManager
from minicode.runtime.permissions import PermissionBroker
from minicode.security.policy import SecurityPolicy
from minicode.skills.models import SkillDefinition
from minicode.skills.registry import SkillRegistry
from minicode.tools.registry import create_default_registry
from minicode.trace.logger import JSONLTraceLogger


def _skill(tmp_path, name="resource-skill") -> SkillDefinition:
    package = tmp_path / ".minicode" / "skills" / name
    (package / "references").mkdir(parents=True)
    (package / "SKILL.md").write_text(
        f"""---
name: {name}
description: Resource Tool test.
allowed-tools:
  - read_skill_resource
permission: read_only
boundary: active package only
---
# Resource Tool
""",
        encoding="utf-8",
    )
    (package / "references" / "guide.md").write_text(
        "resource guide", encoding="utf-8"
    )
    return SkillRegistry(tmp_path).get(name)


def test_default_registry_reads_resource_from_execution_scoped_active_skill(tmp_path):
    skill = _skill(tmp_path)
    registry = create_default_registry()

    result = registry.execute(
        ToolCall(
            name="read_skill_resource",
            arguments={"path": "references/guide.md", "max_chars": 100},
        ),
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        active_skill=skill,
    )

    assert result.ok is True
    assert result.content == "resource guide"
    assert result.data["skill_name"] == "resource-skill"
    assert result.data["resource_type"] == "reference"
    assert result.data["relative_path"] == "references/guide.md"
    assert result.data["content_hash"]


def test_resource_tool_rejects_missing_active_skill(tmp_path):
    _skill(tmp_path)
    registry = create_default_registry()

    result = registry.execute(
        ToolCall(
            name="read_skill_resource",
            arguments={"path": "references/guide.md"},
        ),
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
    )

    assert result.ok is False
    assert "active Skill" in result.error


def test_resource_tool_does_not_accept_model_supplied_skill_name(tmp_path):
    skill = _skill(tmp_path)
    registry = create_default_registry()

    result = registry.execute(
        ToolCall(
            name="read_skill_resource",
            arguments={
                "skill_name": "other",
                "path": "references/guide.md",
            },
        ),
        workspace=tmp_path,
        policy=SecurityPolicy(tmp_path),
        active_skill=skill,
    )

    assert result.ok is False
    assert result.data["reason"] == "strict_schema_validation_failed"
    assert result.data["invalid_fields"] == ["skill_name"]


def test_collaboration_denial_never_invokes_resource_tool(tmp_path, monkeypatch):
    skill = _skill(tmp_path)
    registry = create_default_registry()
    tool = registry.get("read_skill_resource")
    monkeypatch.setattr(
        tool,
        "invoke",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("resource Tool invoked before authorization")
        ),
    )
    store = SQLiteStore(tmp_path)
    store.initialize()
    trace = JSONLTraceLogger.create(tmp_path, session_id="sess_resource")
    trace.bind_run("run_resource")
    executor = ToolExecutor(
        registry=registry,
        collaboration=CollaborationCoordinator(),
        permission_broker=PermissionBroker(store, trace),
        hooks=HookManager.create(tmp_path),
        trace=trace,
        policy=SecurityPolicy(tmp_path),
        workspace=tmp_path,
    )

    outcome = executor.execute(
        ToolExecutionRequest(
            session_id="sess_resource",
            run_id="run_resource",
            step_index=1,
            step_id="step_resource",
            model_call_id="model_resource",
            tool_call_id="tool_resource",
            parent_call_id="model_resource",
            tool_call=ToolCall(
                name="read_skill_resource",
                arguments={"path": "references/guide.md"},
            ),
            collaboration_plan=CollaborationPlan(task="denied"),
            collaboration_stage_index=-1,
            approved=False,
            active_skill=skill,
        )
    )

    assert outcome.collaboration_denied is True
    assert outcome.tool_executed is False


def test_resource_tool_is_visible_only_when_active_skill_declares_it(tmp_path):
    coordinator = CollaborationCoordinator()

    visible = coordinator.visible_tool_names(
        coordinator.plan(
            task="use a guide",
            selected_skill="custom",
            skill_tools=["read_skill_resource"],
        ),
        -1,
    )
    hidden = coordinator.visible_tool_names(
        coordinator.plan(
            task="inspect",
            selected_skill="custom",
            skill_tools=["read_file"],
        ),
        -1,
    )

    assert visible == ["read_skill_resource"]
    assert "read_skill_resource" not in hidden


def test_resource_using_builtins_declare_tool_but_safe_shell_does_not(tmp_path):
    skills = {skill.name: skill for skill in SkillRegistry(tmp_path).list_skills()}

    for name in ("repo_summary", "fix_pytest", "code_review", "write_doc"):
        assert "read_skill_resource" in skills[name].tools
    assert "read_skill_resource" not in skills["safe_shell"].tools


def test_successful_resource_tool_records_linked_trace_identity(tmp_path):
    skill = _skill(tmp_path)
    registry = create_default_registry()
    store = SQLiteStore(tmp_path)
    store.initialize()
    trace = JSONLTraceLogger.create(tmp_path, session_id="sess_resource")
    trace.bind_run("run_resource")
    plan = CollaborationCoordinator().plan(
        task="read guide",
        selected_skill=skill.name,
        skill_tools=skill.tools,
    )
    executor = ToolExecutor(
        registry=registry,
        collaboration=CollaborationCoordinator(),
        permission_broker=PermissionBroker(store, trace),
        hooks=HookManager.create(tmp_path),
        trace=trace,
        policy=SecurityPolicy(tmp_path),
        workspace=tmp_path,
    )
    request = ToolExecutionRequest(
        session_id="sess_resource",
        run_id="run_resource",
        step_index=2,
        step_id="step_resource",
        model_call_id="model_resource",
        tool_call_id="tool_resource",
        parent_call_id="model_resource",
        tool_call=ToolCall(
            name="read_skill_resource",
            arguments={"path": "references/guide.md"},
        ),
        collaboration_plan=plan,
        collaboration_stage_index=-1,
        approved=False,
        active_skill=skill,
    )

    outcome = executor.execute(request)

    assert outcome.result.ok is True
    executor.after_tool(request, outcome.result)
    events = [
        json.loads(line)
        for line in trace.path.read_text(encoding="utf-8").splitlines()
    ]
    loaded = next(
        item
        for item in events
        if item["event_type"] == "runtime.notice"
        and item["payload"]["code"] == "tool_executor.skill_resource_loaded"
    )
    assert loaded["step_id"] == "step_resource"
    assert loaded["model_call_id"] == "model_resource"
    assert loaded["tool_call_id"] == "tool_resource"
    assert outcome.result.data["relative_path"] == "references/guide.md"
