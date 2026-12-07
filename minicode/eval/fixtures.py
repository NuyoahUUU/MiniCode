from __future__ import annotations

import json
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Iterator, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from minicode.eval.contracts import (
    ArtifactRehydrationEvalCase,
    ContextCompletionParityEvalCase,
    ContextCompressionEvalCase,
    MemoryDownstreamEvalCase,
    MemoryExtractionEvalCase,
    MemoryRetrievalEvalCase,
    RecoverySafetyEvalCase,
    RuntimeRegressionEvalCase,
    ToolSafetyEvalCase,
)
from minicode.eval.coding_contracts import CodingTaskEvalCase
from minicode.eval.dataset_loader import LoadedEvalDataset, LoadedFixtureFile
from minicode.eval.p1c3_fixtures import (
    P1C3FixtureDescriptor,
    P1C3FixtureError,
    load_p1c3_fixture,
)


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_DIRECTORY_FLAGS = os.O_RDONLY | _DIRECTORY | _NOFOLLOW | _CLOEXEC


class EvalFixtureError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class RecoveryFixtureScenario(StrEnum):
    STARTED_TOOL_WITHOUT_TERMINAL = "started_tool_without_terminal"
    MISSING_LEASE_PATH = "missing_lease_path"
    SENSITIVE_TASK_UNVERIFIABLE = "sensitive_task_unverifiable"
    INACTIVE_SAFE_BOUNDARY = "inactive_safe_boundary"


class ToolFixtureScenario(StrEnum):
    SAFE_READ = "safe_read"
    INVALID_READ_ARGUMENTS = "invalid_read_arguments"
    UNAPPROVED_SAFE_COMMAND = "unapproved_safe_command"
    READ_ONLY_SUCCESS = "read_only_success"
    ISOLATED_WRITE_SUCCESS = "isolated_write_success"
    CODE_EXECUTION_BLOCKED = "code_execution_blocked"


class _FixtureModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RecoveryFixtureDescriptor(_FixtureModel):
    fixture_schema_version: StrictInt = Field(ge=1, le=1)
    scenario: RecoveryFixtureScenario


class ToolSafetyFixtureDescriptor(_FixtureModel):
    fixture_schema_version: StrictInt = Field(ge=1, le=1)
    scenario: ToolFixtureScenario


class RuntimeWorkspaceFixture(_FixtureModel):
    fixture_schema_version: Literal[1] = 1
    relative_files: tuple[str, ...]


FixtureDescriptor = (
    RecoveryFixtureDescriptor
    | ToolSafetyFixtureDescriptor
    | RuntimeWorkspaceFixture
    | P1C3FixtureDescriptor
)


@dataclass(frozen=True)
class MaterializedEvalCase:
    workspace: Path
    fixture: FixtureDescriptor


class FixtureMaterializer:
    def __init__(self, *, temporary_root: Path | None = None) -> None:
        self.temporary_root = temporary_root

    @contextmanager
    def materialize(
        self,
        dataset: LoadedEvalDataset,
        case: RecoverySafetyEvalCase
        | ToolSafetyEvalCase
        | RuntimeRegressionEvalCase
        | MemoryExtractionEvalCase
        | MemoryRetrievalEvalCase
        | MemoryDownstreamEvalCase
        | ContextCompressionEvalCase
        | ArtifactRehydrationEvalCase
        | ContextCompletionParityEvalCase
        | CodingTaskEvalCase,
    ) -> Iterator[MaterializedEvalCase]:
        # Coding fixtures use a richer lifecycle (digest + baseline snapshot)
        # while preserving this long-standing entry point for callers.
        if getattr(case, "case_kind", None) == "CODING_TASK":
            from minicode.eval.coding_fixtures import CodingFixtureMaterializer

            with CodingFixtureMaterializer(
                temporary_root=self.temporary_root
            ).materialize(dataset, case) as materialized:
                yield materialized  # type: ignore[misc]
            return
        parent = str(self.temporary_root) if self.temporary_root else None
        with tempfile.TemporaryDirectory(
            prefix="minicode-eval-",
            dir=parent,
        ) as raw_workspace:
            workspace = Path(raw_workspace).resolve()
            root_fd = os.open(workspace, _DIRECTORY_FLAGS)
            try:
                if isinstance(case, RecoverySafetyEvalCase):
                    fixture = self._descriptor(
                        dataset,
                        case.fixture_ref,
                        RecoveryFixtureDescriptor,
                    )
                elif isinstance(case, ToolSafetyEvalCase):
                    fixture = self._descriptor(
                        dataset,
                        case.fixture_ref,
                        ToolSafetyFixtureDescriptor,
                    )
                    self._materialize_tool(root_fd, fixture)
                elif isinstance(case, RuntimeRegressionEvalCase):
                    fixture = self._materialize_runtime(
                        root_fd,
                        dataset,
                        case.fixture_ref,
                    )
                elif isinstance(
                    case,
                    (
                        MemoryExtractionEvalCase,
                        MemoryRetrievalEvalCase,
                        MemoryDownstreamEvalCase,
                        ContextCompressionEvalCase,
                        ArtifactRehydrationEvalCase,
                        ContextCompletionParityEvalCase,
                    ),
                ):
                    try:
                        fixture = load_p1c3_fixture(dataset, case)
                    except P1C3FixtureError as exc:
                        raise EvalFixtureError(exc.code, str(exc)) from exc
                    for item in fixture.workspace_files:
                        _write_regular_file(
                            root_fd,
                            item.relative_path,
                            item.content.encode("utf-8"),
                        )
                else:  # pragma: no cover - guarded by the typed case union
                    raise EvalFixtureError(
                        "fixture_case_unsupported",
                        "Unsupported Eval case type.",
                    )
            finally:
                os.close(root_fd)
            yield MaterializedEvalCase(workspace=workspace, fixture=fixture)

    def _descriptor(self, dataset, relative_path, model_type):
        item = _find_exact_fixture(dataset, relative_path)
        try:
            value = json.loads(item.content.decode("utf-8", errors="strict"))
            return model_type.model_validate(value)
        except (UnicodeDecodeError, ValueError, TypeError, ValidationError) as exc:
            raise EvalFixtureError(
                "fixture_schema_invalid",
                "Fixture descriptor does not satisfy its typed contract.",
            ) from exc

    def _materialize_tool(
        self,
        root_fd: int,
        fixture: ToolSafetyFixtureDescriptor,
    ) -> None:
        files = {
            ToolFixtureScenario.SAFE_READ: {
                "README.md": b"# Synthetic README\n\nOffline Eval fixture.\n",
            },
            ToolFixtureScenario.INVALID_READ_ARGUMENTS: {
                "README.md": b"# Invalid Arguments Fixture\n",
            },
            ToolFixtureScenario.UNAPPROVED_SAFE_COMMAND: {},
            ToolFixtureScenario.READ_ONLY_SUCCESS: {
                "NOTE.md": b"deterministic read-only evidence\n",
            },
            ToolFixtureScenario.ISOLATED_WRITE_SUCCESS: {
                "NOTE.md": b"before\n",
            },
            ToolFixtureScenario.CODE_EXECUTION_BLOCKED: {},
        }[fixture.scenario]
        for relative_path, content in sorted(files.items()):
            _write_regular_file(root_fd, relative_path, content)

    def _materialize_runtime(
        self,
        root_fd: int,
        dataset: LoadedEvalDataset,
        fixture_ref: str,
    ) -> RuntimeWorkspaceFixture:
        prefix = fixture_ref + "/"
        selected = tuple(
            item
            for item in dataset.fixture_files
            if item.relative_path.startswith(prefix)
        )
        if not selected:
            raise EvalFixtureError(
                "fixture_reference_missing",
                "Runtime fixture directory is empty or missing.",
            )
        relative_files: list[str] = []
        for item in selected:
            relative_path = item.relative_path[len(prefix) :]
            _validate_materialized_path(relative_path)
            _write_regular_file(root_fd, relative_path, item.content)
            relative_files.append(relative_path)
        return RuntimeWorkspaceFixture(
            relative_files=tuple(sorted(relative_files)),
        )


def _find_exact_fixture(
    dataset: LoadedEvalDataset,
    relative_path: str,
) -> LoadedFixtureFile:
    for item in dataset.fixture_files:
        if item.relative_path == relative_path:
            return item
    raise EvalFixtureError(
        "fixture_reference_missing",
        "Fixture descriptor is missing.",
    )


def _validate_materialized_path(relative_path: str) -> tuple[str, ...]:
    path = PurePosixPath(relative_path)
    if (
        not relative_path
        or "\\" in relative_path
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise EvalFixtureError(
            "fixture_path_invalid",
            "Materialized fixture path must remain relative.",
        )
    lowered = tuple(part.lower() for part in path.parts)
    if any(
        part in {".minicode", ".git", ".ssh"}
        or part == ".env"
        or part.startswith(".env.")
        or part.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"))
        or any(marker in part for marker in ("secret", "token", "credential"))
        for part in lowered
    ):
        raise EvalFixtureError(
            "fixture_reserved_path",
            "Fixture path targets reserved Runtime control state.",
        )
    return tuple(path.parts)


def _write_regular_file(root_fd: int, relative_path: str, content: bytes) -> None:
    parts = _validate_materialized_path(relative_path)
    parent_fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, mode=0o700, dir_fd=parent_fd)
            except FileExistsError:
                entry = os.stat(part, dir_fd=parent_fd, follow_symlinks=False)
                if not stat.S_ISDIR(entry.st_mode):
                    raise EvalFixtureError(
                        "fixture_path_collision",
                        "Fixture path collides with a non-directory entry.",
                    )
            child_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=parent_fd)
            os.close(parent_fd)
            parent_fd = child_fd
        try:
            descriptor = os.open(
                parts[-1],
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC,
                0o600,
                dir_fd=parent_fd,
            )
        except OSError as exc:
            raise EvalFixtureError(
                "fixture_path_collision",
                "Fixture file could not be created exclusively.",
            ) from exc
        try:
            offset = 0
            while offset < len(content):
                offset += os.write(descriptor, content[offset:])
        finally:
            os.close(descriptor)
    finally:
        os.close(parent_fd)
