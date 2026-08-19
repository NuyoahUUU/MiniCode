from __future__ import annotations

from minicode.agent.state import RunState
from minicode.runtime.run_context import ActiveSkillState, RunContext
from minicode.skills.models import SkillDefinition


def _skill(*, instructions: str = "Read the repository.") -> SkillDefinition:
    return SkillDefinition(
        name="repo_summary",
        description="Summarize a repository.",
        intent="Use for repository summaries.",
        tags=["summary"],
        tools=["list_files", "read_file"],
        permission="read_only",
        boundary="Do not modify files.",
        instructions=instructions,
        references=["references/checklist.md"],
        source=".minicode/skills/repo_summary/SKILL.md",
        resource_base=".minicode/skills/repo_summary",
    )


def test_active_skill_hash_is_stable_and_tracks_definition_changes(tmp_path):
    first = ActiveSkillState.from_definition(
        _skill(),
        selection_source="lexical",
        selected_at_step=0,
        activation_revision=1,
        workspace=tmp_path,
    )
    same = ActiveSkillState.from_definition(
        _skill(),
        selection_source="lexical",
        selected_at_step=0,
        activation_revision=1,
        workspace=tmp_path,
    )
    changed = ActiveSkillState.from_definition(
        _skill(instructions="Changed instructions."),
        selection_source="lexical",
        selected_at_step=0,
        activation_revision=1,
        workspace=tmp_path,
    )

    assert first.definition_hash == same.definition_hash
    assert first.definition_hash != changed.definition_hash
    assert first.definition_hash != hash(repr(_skill()))

    forged_first = _skill().model_copy(update={"content_hash": "f" * 64})
    forged_changed = _skill(instructions="Forged change.").model_copy(
        update={"content_hash": "f" * 64}
    )
    first_state = ActiveSkillState.from_definition(
        forged_first,
        selection_source="lexical",
        selected_at_step=0,
        activation_revision=1,
        workspace=tmp_path,
    )
    changed_state = ActiveSkillState.from_definition(
        forged_changed,
        selection_source="lexical",
        selected_at_step=0,
        activation_revision=1,
        workspace=tmp_path,
    )
    assert first_state.definition_hash != changed_state.definition_hash


def test_active_skill_checkpoint_snapshot_excludes_full_body(tmp_path):
    state = ActiveSkillState.from_definition(
        _skill(instructions="SENSITIVE FULL SKILL BODY"),
        selection_source="manual",
        selected_at_step=0,
        activation_revision=1,
        workspace=tmp_path,
    )

    snapshot = state.to_checkpoint_snapshot()
    payload = snapshot.model_dump(mode="json")

    assert payload["name"] == "repo_summary"
    assert payload["allowed_tools"] == ["list_files", "read_file"]
    assert payload["permission"] == "read_only"
    assert payload["boundary"] == "Do not modify files."
    assert "instructions" not in payload
    assert "SENSITIVE FULL SKILL BODY" not in str(payload)
    assert type(snapshot).model_validate(payload) == snapshot


def test_skill_activation_and_reroute_share_one_run_context(tmp_path):
    run_state = RunState.create(session_id="sess_test", run_id="run_test")
    run_state.start()
    context = RunContext.create(
        state=run_state,
        task="inspect repo",
        workspace=tmp_path,
        max_steps=5,
    )

    first = context.activate_skill(
        _skill(),
        selection_source="lexical",
        selected_at_step=0,
    )
    second_definition = _skill(instructions="Review the diff.").model_copy(
        update={"name": "code_review"}
    )
    second = context.activate_skill(
        second_definition,
        selection_source="reroute",
        selected_at_step=3,
    )

    assert first.activation_revision == 1
    assert second.activation_revision == 2
    assert context.active_skill is second
    assert context.attempted_skills == ("repo_summary", "code_review")
    assert context.skill_transitions[0].previous_skill is None
    assert context.skill_transitions[1].previous_skill == "repo_summary"
    assert context.skill_transitions[1].active_skill == "code_review"
    assert context.active_skill_definition is second_definition
