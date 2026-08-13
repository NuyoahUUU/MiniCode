from __future__ import annotations

import json
import hashlib
import re
import threading
from pathlib import Path
from typing import Any

from minicode.skills.builtin import write_builtin_skills
from minicode.skills.models import SkillDefinition


_REGISTRY_LOCK = threading.RLock()


class SkillRegistry:
    MAX_SKILL_BYTES = 50_000
    MAX_SKILL_LINES = 500
    MAX_RESOURCE_FILES = 200
    RESOURCE_DIRS = ("scripts", "references", "assets")
    def __init__(self, workspace: Path, *, read_only: bool = False) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.root = self.workspace / ".minicode" / "skills"
        self.read_only = read_only
        self._initialized = False

    def initialize(self) -> None:
        with _REGISTRY_LOCK:
            if self._initialized:
                return
            self._validate_root()
            if not self.read_only:
                write_builtin_skills(self.root)
            self._initialized = True

    def list_skills(self) -> list[SkillDefinition]:
        with _REGISTRY_LOCK:
            return [
                self.load_definition(item.name) for item in self.list_metadata()
            ]

    def list_metadata(self) -> list[SkillDefinition]:
        with _REGISTRY_LOCK:
            sources = self._discover_sources()
            return [
                self._load_source(path, metadata_only=True)
                for _, path in sorted(sources.items())
            ]

    def compact_catalog(
        self,
        skills: list[SkillDefinition] | None = None,
    ) -> list[dict[str, str]]:
        snapshot = self.list_metadata() if skills is None else skills
        return [
            skill.catalog_entry().model_dump()
            for skill in snapshot
        ]

    def get(self, name: str) -> SkillDefinition:
        return self.load_definition(name)

    def load_definition(self, name: str) -> SkillDefinition:
        with _REGISTRY_LOCK:
            sources = self._discover_sources()
            try:
                path = sources[name]
            except KeyError as exc:
                raise KeyError(f"Unknown skill: {name}") from exc
            return self._load_source(path, metadata_only=False)

    def _discover_sources(self) -> dict[str, Path]:
        self.initialize()
        sources: dict[str, Path] = {}
        flat_paths = [
            path
            for path in sorted(self.root.iterdir())
            if path.suffix.lower() in {".json", ".yaml", ".yml"}
        ]
        for path in flat_paths:
            if path.is_symlink():
                raise ValueError(f"Skill file symlink is not allowed: {path.name}")
            if not path.is_file():
                continue
            skill = self._load_skill(path)
            sources[skill.name] = path
        for path in sorted(self.root.iterdir()):
            if not path.is_dir():
                continue
            if path.is_symlink():
                raise ValueError(f"Skill package symlink is not allowed: {path.name}")
            skill_file = path / "SKILL.md"
            if not skill_file.exists():
                raise ValueError(f"Skill package is missing SKILL.md: {path.name}")
            metadata = self._load_package(path, metadata_only=True)
            existing = sources.get(metadata.name)
            if existing is not None and existing.is_dir():
                raise ValueError(
                    f"Duplicate Skill name: {metadata.name} "
                    f"({existing.name}, {path.name})"
                )
            sources.setdefault(metadata.name, path)
        return sources

    def _load_source(self, path: Path, *, metadata_only: bool) -> SkillDefinition:
        if path.is_dir():
            return self._load_package(path, metadata_only=metadata_only)
        return self._load_skill(path)

    def _load_skill(self, path: Path) -> SkillDefinition:
        suffix = path.suffix.lower()
        if suffix == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
        else:
            data = _parse_simple_yaml(path.read_text(encoding="utf-8"))
        return SkillDefinition(**data, source=str(path))

    def _load_package(
        self,
        package: Path,
        *,
        metadata_only: bool,
    ) -> SkillDefinition:
        allowed_entries = {"SKILL.md", *self.RESOURCE_DIRS}
        for entry in package.iterdir():
            if entry.is_symlink():
                raise ValueError(f"Skill package entry symlink is not allowed: {entry}")
            if entry.name not in allowed_entries:
                raise ValueError(
                    "Unsupported top-level Skill package entry: "
                    f"{package.name}/{entry.name}"
                )
        skill_file = package / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            raise ValueError(f"Skill SKILL.md must be a regular file: {package.name}")
        frontmatter, body = _read_skill_markdown(
            skill_file,
            include_body=not metadata_only,
            max_bytes=self.MAX_SKILL_BYTES,
            max_lines=self.MAX_SKILL_LINES,
        )
        raw_name = frontmatter.get("name")
        if raw_name is None or not str(raw_name).strip():
            raise ValueError(f"Skill name is required: {package.name}")
        name = str(raw_name).strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name):
            raise ValueError(f"Invalid Skill name: {name}")
        description = str(frontmatter.get("description") or "").strip()
        if not description:
            raise ValueError(f"Skill description is required: {name}")
        tools = _string_list(frontmatter.get("allowed-tools", []))
        definition = SkillDefinition(
            name=name,
            description=description,
            intent=str(frontmatter.get("when_to_use") or description),
            tags=_string_list(frontmatter.get("tags", [])),
            tools=tools,
            permission=str(frontmatter.get("permission") or "read_only"),
            boundary=str(
                frontmatter.get("boundary")
                or "Must obey Runtime SecurityPolicy and PermissionBroker."
            ),
            examples=_string_list(frontmatter.get("examples", [])),
            instructions=body.strip() if not metadata_only else "",
            source=str(skill_file),
            content_hash=(
                hashlib.sha256(skill_file.read_bytes()).hexdigest()
                if not metadata_only
                else None
            ),
            disable_model_invocation=_as_bool(
                frontmatter.get("disable-model-invocation", False)
            ),
            user_invocable=_as_bool(frontmatter.get("user-invocable", True)),
            resource_base=package.relative_to(self.workspace).as_posix(),
        )
        if metadata_only:
            return definition
        resources = self._resource_inventory(package)
        return definition.model_copy(
            update={name: resources[name] for name in self.RESOURCE_DIRS}
        )

    def _resource_inventory(self, package: Path) -> dict[str, list[str]]:
        inventory = {name: [] for name in self.RESOURCE_DIRS}
        total = 0
        for directory_name in self.RESOURCE_DIRS:
            directory = package / directory_name
            if not directory.exists():
                continue
            if directory.is_symlink() or not directory.is_dir():
                raise ValueError(f"Skill resource directory symlink is not allowed: {directory}")
            for path in sorted(directory.rglob("*")):
                if path.is_symlink():
                    raise ValueError(f"Skill resource symlink is not allowed: {path}")
                if not path.is_file():
                    continue
                total += 1
                if total > self.MAX_RESOURCE_FILES:
                    raise ValueError("Skill package exceeds 200 resource files.")
                inventory[directory_name].append(
                    path.relative_to(package).as_posix()
                )
        return inventory

    def _validate_root(self) -> None:
        if self.root.is_symlink():
            raise ValueError("Skill registry root symlink is not allowed.")
        resolved_root = self.root.resolve()
        if not resolved_root.is_relative_to(self.workspace):
            raise ValueError("Skill registry root must stay inside the workspace.")


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    """Parse the small YAML subset supported for skill definitions."""

    data: dict[str, Any] = {}
    current_key: str | None = None
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        line = raw_line.rstrip()
        stripped = line.strip()
        if stripped.startswith("- "):
            if current_key is None:
                raise ValueError("YAML list item without a key")
            data.setdefault(current_key, []).append(_clean_yaml_scalar(stripped[2:]))
            continue
        if ":" not in stripped:
            raise ValueError(f"Unsupported YAML line: {raw_line}")
        key, value = stripped.split(":", 1)
        key = key.strip()
        value = value.strip()
        if value == "":
            data[key] = []
            current_key = key
        else:
            data[key] = _clean_yaml_scalar(value)
            current_key = None
    return data


def _clean_yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _read_skill_markdown(
    path: Path,
    *,
    include_body: bool,
    max_bytes: int,
    max_lines: int,
) -> tuple[dict[str, Any], str]:
    if path.stat().st_size > max_bytes:
        raise ValueError("SKILL.md exceeds 50,000 UTF-8 bytes.")
    with path.open("r", encoding="utf-8") as handle:
        first = handle.readline()
        if first.strip() != "---":
            raise ValueError(f"SKILL.md frontmatter is required: {path}")
        frontmatter_lines: list[str] = []
        for line in handle:
            if line.strip() == "---":
                break
            frontmatter_lines.append(line)
        else:
            raise ValueError(f"SKILL.md frontmatter is not closed: {path}")
        body = handle.read() if include_body else ""
    if include_body and len(body.splitlines()) > max_lines:
        raise ValueError("SKILL.md body exceeds 500 lines.")
    return _parse_simple_yaml("".join(frontmatter_lines)), body


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        return [item for item in re.split(r"[\s,]+", value.strip()) if item]
    return []


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}
