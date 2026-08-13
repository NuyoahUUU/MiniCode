from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from typer.testing import CliRunner

from minicode.cli import app
from minicode.skills.builtin import BUILTIN_SKILLS
from minicode.skills.models import SkillDefinition
from minicode.skills.registry import SkillRegistry
from minicode.skills.router import SkillRouter


def test_builtin_skill_metadata_matches_the_strict_definition_schema():
    for builtin in BUILTIN_SKILLS:
        definition = SkillDefinition.model_validate(builtin)
        assert definition.instructions == ""
        assert "body" not in builtin


def test_registry_materializes_seven_builtin_skills(tmp_path):
    registry = SkillRegistry(tmp_path)
    skills = registry.list_skills()

    names = {skill.name for skill in skills}
    assert names == {
        "repo_summary",
        "fix_pytest",
        "code_review",
        "write_doc",
        "file_list",
        "file_read",
        "safe_shell",
    }
    assert (
        tmp_path / ".minicode" / "skills" / "repo_summary" / "SKILL.md"
    ).exists()
    fix_package = tmp_path / ".minicode" / "skills" / "fix_pytest"
    assert (fix_package / "scripts" / "summarize_pytest.py").exists()
    assert (fix_package / "references" / "failure-report.md").exists()
    assert (fix_package / "assets" / "repair-report.md").exists()


def test_registry_concurrent_builtin_loading_is_isolated(tmp_path):
    def load_names() -> set[str]:
        return {skill.name for skill in SkillRegistry(tmp_path).list_skills()}

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(lambda _: load_names(), range(8)))

    assert all(names == results[0] for names in results)
    assert results[0] == {skill["name"] for skill in BUILTIN_SKILLS}


def test_repo_summary_instructions_advance_after_one_root_listing(tmp_path):
    skill = SkillRegistry(tmp_path).get("repo_summary")

    assert "List the workspace root once" in skill.instructions
    assert "read_file" in skill.instructions
    assert "Do not relist" in skill.instructions


def test_registry_refreshes_unchanged_generated_builtin(tmp_path, monkeypatch):
    registry = SkillRegistry(tmp_path)
    registry.list_skills()
    builtin = next(item for item in BUILTIN_SKILLS if item["name"] == "repo_summary")
    monkeypatch.setitem(builtin, "description", "Updated built-in description.")

    refreshed = SkillRegistry(tmp_path).get("repo_summary")

    assert refreshed.description == "Updated built-in description."
    assert (tmp_path / ".minicode" / "builtin-skills-lock.json").exists()


def test_registry_preserves_user_modified_builtin_file(tmp_path, monkeypatch):
    skills_dir = tmp_path / ".minicode" / "skills"
    skills_dir.mkdir(parents=True)
    path = tmp_path / ".minicode" / "skills" / "repo_summary.json"
    customized = dict(
        next(item for item in BUILTIN_SKILLS if item["name"] == "repo_summary")
    )
    customized["description"] = "Workspace customized description."
    path.write_text(json.dumps(customized, indent=2) + "\n", encoding="utf-8")
    registry = SkillRegistry(tmp_path)
    builtin = next(item for item in BUILTIN_SKILLS if item["name"] == "repo_summary")
    monkeypatch.setitem(builtin, "description", "New bundled description.")

    preserved = registry.get("repo_summary")

    assert preserved.description == "Workspace customized description."
    assert not (skills_dir / "repo_summary").exists()


def test_managed_flat_migration_preserves_preexisting_custom_package(tmp_path):
    skills_dir = tmp_path / ".minicode" / "skills"
    package = skills_dir / "repo_summary"
    package.mkdir(parents=True)
    custom_skill = (
        "---\nname: repo_summary\ndescription: Custom package.\n---\n# Custom\n"
    )
    (package / "SKILL.md").write_text(custom_skill, encoding="utf-8")
    builtin = next(item for item in BUILTIN_SKILLS if item["name"] == "repo_summary")
    flat_content = json.dumps(builtin, ensure_ascii=True, indent=2) + "\n"
    flat = skills_dir / "repo_summary.json"
    flat.write_text(flat_content, encoding="utf-8")
    (tmp_path / ".minicode" / "builtin-skills-lock.json").write_text(
        json.dumps(
            {"repo_summary": hashlib.sha256(flat_content.encode()).hexdigest()}
        ),
        encoding="utf-8",
    )

    skill = SkillRegistry(tmp_path).get("repo_summary")

    assert flat.exists()
    assert (package / "SKILL.md").read_text(encoding="utf-8") == custom_skill
    assert skill.description == builtin["description"]


def test_managed_flat_migration_rejects_resource_directory_symlink_without_writing(
    tmp_path,
):
    skills_dir = tmp_path / ".minicode" / "skills"
    package = skills_dir / "fix_pytest"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: fix_pytest\ndescription: Existing package.\n---\n# Existing\n",
        encoding="utf-8",
    )
    outside = tmp_path.parent / f"{tmp_path.name}-outside-scripts"
    outside.mkdir()
    (package / "scripts").symlink_to(outside, target_is_directory=True)
    builtin = next(item for item in BUILTIN_SKILLS if item["name"] == "fix_pytest")
    flat_content = json.dumps(builtin, ensure_ascii=True, indent=2) + "\n"
    flat = skills_dir / "fix_pytest.json"
    flat.write_text(flat_content, encoding="utf-8")
    (tmp_path / ".minicode" / "builtin-skills-lock.json").write_text(
        json.dumps(
            {"fix_pytest": hashlib.sha256(flat_content.encode()).hexdigest()}
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="symlink"):
        SkillRegistry(tmp_path).list_metadata()

    assert flat.exists()
    assert not (outside / "summarize_pytest.py").exists()


def test_registry_migrates_known_legacy_fix_pytest_tools(tmp_path):
    skills_dir = tmp_path / ".minicode" / "skills"
    skills_dir.mkdir(parents=True)
    current = next(item for item in BUILTIN_SKILLS if item["name"] == "fix_pytest")
    legacy = {**current, "tools": [name for name in current["tools"] if name != "grep_code"]}
    (skills_dir / "fix_pytest.json").write_text(
        json.dumps(legacy, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    migrated = SkillRegistry(tmp_path).get("fix_pytest")

    assert "grep_code" in migrated.tools
    assert (skills_dir / "fix_pytest" / "SKILL.md").exists()
    assert not (skills_dir / "fix_pytest.json").exists()
    lock = json.loads(
        (tmp_path / ".minicode" / "builtin-skills-lock.json").read_text(
            encoding="utf-8"
        )
    )
    assert "fix_pytest" in lock


def test_registry_adopts_exact_pre_manifest_builtin_for_future_refresh(tmp_path):
    skills_dir = tmp_path / ".minicode" / "skills"
    skills_dir.mkdir(parents=True)
    current = next(item for item in BUILTIN_SKILLS if item["name"] == "repo_summary")
    (skills_dir / "repo_summary.json").write_text(
        json.dumps(current, ensure_ascii=True, indent=2) + "\n",
        encoding="utf-8",
    )

    SkillRegistry(tmp_path).list_skills()

    lock = json.loads(
        (tmp_path / ".minicode" / "builtin-skills-lock.json").read_text(
            encoding="utf-8"
        )
    )
    assert "repo_summary" in lock
    assert (skills_dir / "repo_summary" / "SKILL.md").exists()
    assert not (skills_dir / "repo_summary.json").exists()


def test_registry_compact_catalog_exposes_only_discovery_metadata(tmp_path):
    registry = SkillRegistry(tmp_path)

    def fail_if_full_definition_is_loaded(name):
        raise AssertionError(f"compact catalog loaded full definition: {name}")

    registry.load_definition = fail_if_full_definition_is_loaded

    catalog = registry.compact_catalog()

    assert catalog
    assert all(set(entry) == {"name", "scenario", "permission"} for entry in catalog)
    repo_summary = next(
        entry for entry in catalog if entry["name"] == "repo_summary"
    )
    assert repo_summary["scenario"].startswith("Use when the user asks")
    assert repo_summary["permission"] == "read_only"
    assert "tools" not in repo_summary
    assert "boundary" not in repo_summary
    assert "examples" not in repo_summary


def test_registry_rejects_external_skill_root_symlink_before_writing(tmp_path):
    workspace = tmp_path / "workspace"
    runtime_dir = workspace / ".minicode"
    external_skills = tmp_path / "external-skills"
    runtime_dir.mkdir(parents=True)
    external_skills.mkdir()
    (runtime_dir / "skills").symlink_to(
        external_skills,
        target_is_directory=True,
    )

    with pytest.raises(ValueError, match="Skill registry root"):
        SkillRegistry(workspace).list_skills()

    assert list(external_skills.iterdir()) == []


def test_registry_rejects_dangling_builtin_skill_symlink_before_writing(tmp_path):
    workspace = tmp_path / "workspace"
    skills_dir = workspace / ".minicode" / "skills"
    external_target = tmp_path / "outside-repo-summary.json"
    skills_dir.mkdir(parents=True)
    (skills_dir / "repo_summary.json").symlink_to(external_target)

    with pytest.raises(ValueError, match="Skill file symlink"):
        SkillRegistry(workspace).list_skills()

    assert not external_target.exists()


def test_router_hits_fix_pytest_for_chinese_pytest_task(tmp_path):
    result = SkillRouter(SkillRegistry(tmp_path)).route("帮我修复 pytest 报错")

    assert result.selected_skill is not None
    assert result.selected_skill.name == "fix_pytest"
    assert result.skill_score > 0


def test_router_hits_code_review_for_chinese_review_task(tmp_path):
    result = SkillRouter(SkillRegistry(tmp_path)).route("帮我审查这次改动")

    assert result.selected_skill is not None
    assert result.selected_skill.name == "code_review"


def test_router_returns_none_when_no_skill_scores_above_zero(tmp_path):
    result = SkillRouter(SkillRegistry(tmp_path)).route("hello")

    assert result.selected_skill is None
    assert result.skill_score == 0.0
    assert result.candidate_skills


@pytest.mark.parametrize(
    ("task", "expected_name", "expected_tools"),
    [
        ("list files", "file_list", ["list_files"]),
        ("list files recursively under src/", "file_list", ["list_files"]),
        ("read example.py", "file_read", ["list_files", "read_file"]),
        (
            "read nonexistent.py and then list all files",
            "file_read",
            ["list_files", "read_file"],
        ),
        ("show docs/guide.md", "file_read", ["list_files", "read_file"]),
    ],
)
def test_router_uses_least_privilege_file_skills(
    tmp_path,
    task,
    expected_name,
    expected_tools,
):
    result = SkillRouter(SkillRegistry(tmp_path)).route(task)

    assert result.selected_skill is not None
    assert result.selected_skill.name == expected_name
    assert result.selected_skill.permission == "read_only"
    assert result.selected_skill.tools == expected_tools


def test_router_keeps_explicit_command_intent_on_safe_shell(tmp_path):
    result = SkillRouter(SkillRegistry(tmp_path)).route(
        "run command python --version"
    )

    assert result.selected_skill is not None
    assert result.selected_skill.name == "safe_shell"
    assert result.selected_skill.tools == ["run_command"]


def test_registry_loads_simple_yaml_skill(tmp_path):
    skills_dir = tmp_path / ".minicode" / "skills"
    skills_dir.mkdir(parents=True)
    (skills_dir / "custom.yaml").write_text(
        """
name: custom_doc
description: Custom docs skill
intent: write documentation
tags:
  - docs
tools:
  - read_file
permission: read_only
boundary: workspace only
examples:
  - write docs
""".strip()
        + "\n",
        encoding="utf-8",
    )

    skill = SkillRegistry(tmp_path).get("custom_doc")
    assert skill.tags == ["docs"]
    assert skill.tools == ["read_file"]


def test_registry_loads_claude_style_package_progressively(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "custom-review"
    (package / "references").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "assets").mkdir()
    (package / "SKILL.md").write_text(
        """---
name: custom-review
description: Review custom code when the user asks for a focused review.
allowed-tools:
  - read_file
  - grep_code
permission: read_only
boundary: workspace only
tags:
  - review
examples:
  - review custom code
---
# Custom Review

Read `references/checklist.md` only when a detailed checklist is needed.
Use `assets/report.md` as the output template.
""",
        encoding="utf-8",
    )
    (package / "references" / "checklist.md").write_text(
        "secret reference body", encoding="utf-8"
    )
    (package / "scripts" / "validate.py").write_text(
        "print('validate')\n", encoding="utf-8"
    )
    (package / "assets" / "report.md").write_text(
        "# Report\n", encoding="utf-8"
    )
    registry = SkillRegistry(tmp_path)

    metadata = next(
        item for item in registry.list_metadata() if item.name == "custom-review"
    )
    definition = registry.load_definition("custom-review")

    assert metadata.instructions == ""
    assert metadata.references == []
    assert definition.instructions.startswith("# Custom Review")
    assert definition.resource_base == ".minicode/skills/custom-review"
    assert definition.tools == ["read_file", "grep_code"]
    assert definition.references == ["references/checklist.md"]
    assert definition.scripts == ["scripts/validate.py"]
    assert definition.assets == ["assets/report.md"]


def test_registry_requires_package_name_in_frontmatter(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "missing-name"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\ndescription: Missing name.\n---\n# Body\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Skill name is required"):
        SkillRegistry(tmp_path).list_metadata()


def test_registry_initializes_builtins_once_per_instance(tmp_path, monkeypatch):
    calls = []

    def record_initialize(root):
        calls.append(root)
        root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr("minicode.skills.registry.write_builtin_skills", record_initialize)
    registry = SkillRegistry(tmp_path)

    registry.list_metadata()
    registry.list_metadata()

    assert calls == [tmp_path / ".minicode" / "skills"]


def test_direct_lexical_router_excludes_model_disabled_skill(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "manual-only"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        """---
name: manual-only
description: Manual-only operation.
when_to_use: Use for manual-only operation.
disable-model-invocation: true
tags:
  - manual-only
---
# Manual
""",
        encoding="utf-8",
    )

    result = SkillRouter(SkillRegistry(tmp_path)).route("manual-only")

    assert result.selected_skill is None
    assert "manual-only" not in {item.name for item in result.candidate_skills}


def test_registry_preserves_custom_builtin_package_with_binary_asset(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "repo_summary"
    (package / "assets").mkdir(parents=True)
    (package / "SKILL.md").write_text(
        """---
name: repo_summary
description: Workspace-customized repository summary.
---
# Custom repository summary
""",
        encoding="utf-8",
    )
    binary_asset = package / "assets" / "logo.png"
    binary_asset.write_bytes(b"\x89PNG\r\n\x1a\n\xff\x00")

    skill = SkillRegistry(tmp_path).get("repo_summary")

    assert skill.description == "Workspace-customized repository summary."
    assert skill.assets == ["assets/logo.png"]
    assert binary_asset.read_bytes() == b"\x89PNG\r\n\x1a\n\xff\x00"


def test_registry_rejects_unsupported_top_level_package_file(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "custom-skill"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: custom-skill\ndescription: Custom skill.\n---\n# Instructions\n",
        encoding="utf-8",
    )
    (package / "extra.txt").write_text("unexpected", encoding="utf-8")

    with pytest.raises(ValueError, match="Unsupported top-level Skill package entry"):
        SkillRegistry(tmp_path).list_metadata()


def test_registry_rejects_duplicate_package_names(tmp_path):
    skills_dir = tmp_path / ".minicode" / "skills"
    for directory in ("first", "second"):
        package = skills_dir / directory
        package.mkdir(parents=True)
        (package / "SKILL.md").write_text(
            "---\nname: duplicate-skill\ndescription: Duplicate.\n---\n# Body\n",
            encoding="utf-8",
        )

    with pytest.raises(ValueError, match="Duplicate Skill name"):
        SkillRegistry(tmp_path).list_metadata()


def test_registry_rejects_oversized_skill_body(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "oversized"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: oversized\ndescription: Too large\n---\n" + "x" * 50_001,
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="50,000"):
        SkillRegistry(tmp_path).load_definition("oversized")


def test_registry_rejects_symlinked_skill_resource(tmp_path):
    package = tmp_path / ".minicode" / "skills" / "linked"
    references = package / "references"
    references.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        "---\nname: linked\ndescription: Linked resource\n---\nUse reference.",
        encoding="utf-8",
    )
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    (references / "outside.md").symlink_to(outside)

    with pytest.raises(ValueError, match="symlink"):
        SkillRegistry(tmp_path).load_definition("linked")


def test_skills_cli_list_show_and_route(tmp_path):
    runner = CliRunner()

    listed = runner.invoke(app, ["skills", "list", "--workspace", str(tmp_path)])
    assert listed.exit_code == 0
    assert "repo_summary" in listed.output
    assert "fix_pytest" in listed.output

    shown = runner.invoke(
        app,
        ["skills", "show", "repo_summary", "--workspace", str(tmp_path)],
    )
    assert shown.exit_code == 0
    assert '"name": "repo_summary"' in shown.output

    routed = runner.invoke(
        app,
        ["skills", "route", "帮我修复 pytest 报错", "--workspace", str(tmp_path)],
    )
    assert routed.exit_code == 0
    assert "Selected skill: fix_pytest" in routed.output
