from __future__ import annotations

import hashlib
import os
import stat
from enum import Enum
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field

from minicode.security.policy import SecurityError, SecurityPolicy
from minicode.skills.models import SkillDefinition


class SkillResourceError(ValueError):
    """A bundled Skill resource failed closed validation."""


class SkillResourceType(str, Enum):
    SCRIPT = "script"
    REFERENCE = "reference"
    ASSET = "asset"


class ResolvedSkillResource(BaseModel):
    skill_name: str
    resource_type: SkillResourceType
    relative_path: str
    workspace_path: str
    size_bytes: int
    content_hash: str | None = None
    text_content: str | None = None
    binary: bool = False
    truncated: bool = False
    resolved_path: Path = Field(exclude=True, repr=False)
    package_path: Path = Field(exclude=True, repr=False)


class SkillResourceResolver:
    MAX_RESOURCE_BYTES = 50_000

    def __init__(self, workspace: Path, policy: SecurityPolicy) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.policy = policy
        self.skills_root = self.workspace / ".minicode" / "skills"

    def resolve(
        self,
        skill: SkillDefinition,
        path: str,
    ) -> ResolvedSkillResource:
        normalized = self._normalized_relative_path(path)
        resource_type = self._declared_type(skill, normalized)
        if not skill.resource_base:
            raise SkillResourceError(
                f"Skill has no package resource base: {skill.name}"
            )
        resource_base = self._normalized_relative_path(skill.resource_base)
        package_path = self.workspace / Path(resource_base)
        resolved_path = package_path / Path(normalized)
        self._validate_path(package_path, resolved_path)
        size_bytes = self._verified_file_size(resolved_path)
        return ResolvedSkillResource(
            skill_name=skill.name,
            resource_type=resource_type,
            relative_path=normalized,
            workspace_path=resolved_path.relative_to(self.workspace).as_posix(),
            resolved_path=resolved_path,
            package_path=package_path,
            size_bytes=size_bytes,
        )

    def read_text(
        self,
        resource: ResolvedSkillResource,
        max_chars: int = 8_000,
    ) -> ResolvedSkillResource:
        if not 1 <= max_chars <= self.MAX_RESOURCE_BYTES:
            raise SkillResourceError("max_chars must be between 1 and 50,000")
        self._validate_path(resource.package_path, resource.resolved_path)
        raw = self._read_verified_bytes(resource.resolved_path)
        if len(raw) > self.MAX_RESOURCE_BYTES:
            raise SkillResourceError(
                "Skill resource exceeds 50,000 bytes: " + resource.relative_path
            )
        content_hash = hashlib.sha256(raw).hexdigest()
        if self._looks_binary(raw):
            if resource.resource_type is SkillResourceType.ASSET:
                return resource.model_copy(
                    update={
                        "size_bytes": len(raw),
                        "content_hash": content_hash,
                        "text_content": None,
                        "binary": True,
                        "truncated": False,
                    }
                )
            raise SkillResourceError(
                "Skill scripts and references must be prompt-readable text: "
                + resource.relative_path
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            if resource.resource_type is SkillResourceType.ASSET:
                return resource.model_copy(
                    update={
                        "size_bytes": len(raw),
                        "content_hash": content_hash,
                        "text_content": None,
                        "binary": True,
                        "truncated": False,
                    }
                )
            raise SkillResourceError(
                "Skill scripts and references must be prompt-readable text: "
                + resource.relative_path
            ) from exc
        truncated = len(text) > max_chars
        return resource.model_copy(
            update={
                "size_bytes": len(raw),
                "content_hash": content_hash,
                "text_content": text[:max_chars],
                "binary": False,
                "truncated": truncated,
            }
        )

    @staticmethod
    def _looks_binary(raw: bytes) -> bool:
        if b"\x00" in raw:
            return True
        return any(
            byte < 32 and byte not in {9, 10, 13}
            for byte in raw
        )

    def _read_verified_bytes(self, path: Path) -> bytes:
        file_fd, relative, metadata = self._open_verified_file(path)
        try:
            if metadata.st_size > self.MAX_RESOURCE_BYTES:
                raise SkillResourceError(
                    "Skill resource exceeds 50,000 bytes: " + relative.as_posix()
                )
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(file_fd, 16_384)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.MAX_RESOURCE_BYTES:
                    raise SkillResourceError(
                        "Skill resource exceeds 50,000 bytes: "
                        + relative.as_posix()
                    )
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(file_fd)

    def _verified_file_size(self, path: Path) -> int:
        file_fd, relative, metadata = self._open_verified_file(path)
        try:
            if metadata.st_size > self.MAX_RESOURCE_BYTES:
                raise SkillResourceError(
                    "Skill resource exceeds 50,000 bytes: " + relative.as_posix()
                )
            return metadata.st_size
        finally:
            os.close(file_fd)

    def _open_verified_file(self, path: Path) -> tuple[int, Path, os.stat_result]:
        if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
            raise SkillResourceError(
                "Platform cannot provide no-follow Skill resource reads"
            )
        try:
            relative = path.relative_to(self.workspace)
        except ValueError as exc:
            raise SkillResourceError("Skill resource escapes the workspace") from exc
        parts = relative.parts
        if not parts:
            raise SkillResourceError("Skill resource must be a regular file")
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        file_flags = os.O_RDONLY | os.O_NOFOLLOW
        directory_fd: int | None = None
        file_fd: int | None = None
        try:
            directory_fd = os.open(self.workspace, directory_flags)
            for part in parts[:-1]:
                next_fd = os.open(part, directory_flags, dir_fd=directory_fd)
                os.close(directory_fd)
                directory_fd = next_fd
            file_fd = os.open(parts[-1], file_flags, dir_fd=directory_fd)
            metadata = os.fstat(file_fd)
            if not stat.S_ISREG(metadata.st_mode):
                raise SkillResourceError("Skill resource must be a regular file")
            opened_fd = file_fd
            file_fd = None
            return opened_fd, relative, metadata
        except OSError as exc:
            raise SkillResourceError(
                f"No-follow Skill resource read failed: {relative.as_posix()}"
            ) from exc
        finally:
            if file_fd is not None:
                os.close(file_fd)
            if directory_fd is not None:
                os.close(directory_fd)

    @staticmethod
    def _normalized_relative_path(value: str) -> str:
        if not value or value != value.strip() or "\\" in value:
            raise SkillResourceError("Skill resource must use a relative normalized path")
        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or any(part in {"", ".", ".."} for part in path.parts)
            or path.as_posix() != value
        ):
            raise SkillResourceError("Skill resource must use a relative normalized path")
        return path.as_posix()

    @staticmethod
    def _declared_type(
        skill: SkillDefinition,
        path: str,
    ) -> SkillResourceType:
        matches = [
            kind
            for kind, inventory in (
                (SkillResourceType.SCRIPT, skill.scripts),
                (SkillResourceType.REFERENCE, skill.references),
                (SkillResourceType.ASSET, skill.assets),
            )
            if path in inventory
        ]
        if len(matches) != 1:
            raise SkillResourceError(
                f"Resource is not declared by active Skill {skill.name}: {path}"
            )
        return matches[0]

    def _validate_path(self, package_path: Path, resource_path: Path) -> None:
        self._assert_no_symlink_components(package_path)
        self._assert_no_symlink_components(resource_path)
        resolved_package = package_path.resolve(strict=False)
        resolved_resource = resource_path.resolve(strict=False)
        try:
            resolved_package.relative_to(self.skills_root.resolve(strict=False))
            resolved_resource.relative_to(resolved_package)
        except ValueError as exc:
            raise SkillResourceError("Skill resource escapes the active package") from exc
        try:
            self.policy.assert_read_allowed(resolved_resource)
        except SecurityError as exc:
            raise SkillResourceError(str(exc)) from exc
        if not resolved_resource.exists() or not resolved_resource.is_file():
            raise SkillResourceError("Skill resource must be a regular file")

    def _assert_no_symlink_components(self, path: Path) -> None:
        try:
            relative = path.relative_to(self.workspace)
        except ValueError as exc:
            raise SkillResourceError("Skill resource escapes the workspace") from exc
        current = self.workspace
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise SkillResourceError(
                    f"Skill resource symlink is not allowed: {current}"
                )
