from __future__ import annotations

from pathlib import Path

import pytest

from minicode.security.policy import SecurityPolicy
from minicode.skills.registry import SkillRegistry
from minicode.skills.resources import (
    SkillResourceError,
    SkillResourceResolver,
    SkillResourceType,
)


def _package(
    workspace: Path,
    *,
    name: str = "resource-skill",
    references: dict[str, bytes] | None = None,
    scripts: dict[str, bytes] | None = None,
    assets: dict[str, bytes] | None = None,
):
    package = workspace / ".minicode" / "skills" / name
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Resource test Skill.\n---\n# Test\n",
        encoding="utf-8",
    )
    for directory, files in (
        ("references", references or {}),
        ("scripts", scripts or {}),
        ("assets", assets or {}),
    ):
        for relative, content in files.items():
            path = package / directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    return SkillRegistry(workspace).get(name)


def _resolver(workspace: Path) -> SkillResourceResolver:
    return SkillResourceResolver(workspace, SecurityPolicy(workspace))


def test_resolver_reads_exact_declared_reference_with_provenance(tmp_path):
    skill = _package(
        tmp_path,
        references={"checklist.md": b"first\nsecond\n"},
    )

    resolved = _resolver(tmp_path).resolve(skill, "references/checklist.md")
    loaded = _resolver(tmp_path).read_text(resolved, max_chars=8)

    assert loaded.resource_type is SkillResourceType.REFERENCE
    assert loaded.relative_path == "references/checklist.md"
    assert loaded.workspace_path.endswith(
        ".minicode/skills/resource-skill/references/checklist.md"
    )
    assert loaded.text_content == "first\nse"
    assert loaded.truncated is True
    assert loaded.size_bytes == len(b"first\nsecond\n")
    assert loaded.content_hash
    assert loaded.binary is False


def test_resolver_rejects_resource_from_another_active_skill(tmp_path):
    active = _package(tmp_path, name="active", references={"active.md": b"active"})
    _package(tmp_path, name="other", references={"secret.md": b"other"})

    with pytest.raises(SkillResourceError, match="not declared by active Skill"):
        _resolver(tmp_path).resolve(active, "references/secret.md")


@pytest.mark.parametrize(
    "path",
    [
        "/tmp/checklist.md",
        "../references/checklist.md",
        "references/../SKILL.md",
        "./references/checklist.md",
        "references\\checklist.md",
        "",
    ],
)
def test_resolver_rejects_non_normalized_or_escaping_paths(tmp_path, path):
    skill = _package(
        tmp_path,
        references={"checklist.md": b"content"},
    )

    with pytest.raises(SkillResourceError, match="relative normalized path"):
        _resolver(tmp_path).resolve(skill, path)


def test_resolver_rejects_unlisted_file_and_directory(tmp_path):
    skill = _package(tmp_path, references={"listed.md": b"listed"})
    package = tmp_path / skill.resource_base
    (package / "references" / "unlisted.md").write_text(
        "unlisted", encoding="utf-8"
    )

    with pytest.raises(SkillResourceError, match="not declared by active Skill"):
        _resolver(tmp_path).resolve(skill, "references/unlisted.md")
    with pytest.raises(SkillResourceError, match="not declared by active Skill"):
        _resolver(tmp_path).resolve(skill, "references")


def test_resolver_rejects_symlinked_resource_parent(tmp_path):
    skill = _package(tmp_path, references={"listed.md": b"listed"})
    package = tmp_path / skill.resource_base
    real_references = package / "references"
    real_references.rename(package / "real-references")
    real_references.symlink_to(package / "real-references", target_is_directory=True)

    with pytest.raises(SkillResourceError, match="symlink"):
        _resolver(tmp_path).resolve(skill, "references/listed.md")


def test_resolver_rejects_invalid_utf8_reference(tmp_path):
    skill = _package(tmp_path, references={"invalid.md": b"\xff\xfe"})
    resolver = _resolver(tmp_path)
    resource = resolver.resolve(skill, "references/invalid.md")

    with pytest.raises(SkillResourceError, match="prompt-readable text"):
        resolver.read_text(resource, max_chars=100)


def test_resolver_returns_binary_asset_metadata_without_bytes(tmp_path):
    skill = _package(tmp_path, assets={"logo.png": b"\x89PNG\r\n\x1a\n\xff"})
    resolver = _resolver(tmp_path)

    loaded = resolver.read_text(
        resolver.resolve(skill, "assets/logo.png"),
        max_chars=100,
    )

    assert loaded.resource_type is SkillResourceType.ASSET
    assert loaded.binary is True
    assert loaded.text_content is None
    assert loaded.content_hash


def test_resolver_treats_nul_containing_utf8_asset_as_binary(tmp_path):
    skill = _package(tmp_path, assets={"data.bin": b"valid-utf8\x00binary"})
    resolver = _resolver(tmp_path)

    loaded = resolver.read_text(
        resolver.resolve(skill, "assets/data.bin"),
        max_chars=100,
    )

    assert loaded.binary is True
    assert loaded.text_content is None


def test_resolver_treats_single_non_text_control_byte_as_binary(tmp_path):
    skill = _package(tmp_path, assets={"data.bin": b"abc\x01def"})
    resolver = _resolver(tmp_path)

    loaded = resolver.read_text(
        resolver.resolve(skill, "assets/data.bin"),
        max_chars=100,
    )

    assert loaded.binary is True
    assert loaded.text_content is None


def test_resource_read_uses_verified_descriptor_not_path_read_bytes(
    tmp_path,
    monkeypatch,
):
    skill = _package(tmp_path, references={"guide.md": b"descriptor read"})
    resolver = _resolver(tmp_path)
    resource = resolver.resolve(skill, "references/guide.md")
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda self: (_ for _ in ()).throw(
            AssertionError("unverified path read used")
        ),
    )

    loaded = resolver.read_text(resource, max_chars=100)

    assert loaded.text_content == "descriptor read"


def test_resolve_metadata_rejects_symlink_swap_after_path_validation(
    tmp_path,
    monkeypatch,
):
    skill = _package(tmp_path, references={"guide.md": b"declared"})
    resolver = _resolver(tmp_path)
    declared = tmp_path / skill.resource_base / "references" / "guide.md"
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    original_validate = resolver._validate_path

    def swap_after_validation(package_path, resource_path):
        original_validate(package_path, resource_path)
        declared.unlink()
        declared.symlink_to(outside)

    monkeypatch.setattr(resolver, "_validate_path", swap_after_validation)

    with pytest.raises(SkillResourceError, match="No-follow"):
        resolver.resolve(skill, "references/guide.md")


def test_resolver_rejects_resource_larger_than_fifty_thousand_bytes(tmp_path):
    skill = _package(tmp_path, references={"large.md": b"x" * 50_001})

    with pytest.raises(SkillResourceError, match="50,000"):
        _resolver(tmp_path).resolve(skill, "references/large.md")
