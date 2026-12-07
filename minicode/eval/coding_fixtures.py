from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Mapping, Sequence
from types import MappingProxyType

from minicode.eval.coding_contracts import CodingTaskEvalCase
from minicode.eval.dataset_loader import (
    LoadedEvalDataset,
    LoadedFixtureFile,
    compute_dataset_content_sha256,
)
from minicode.eval.fixtures import EvalFixtureError, _write_regular_file


_DIGEST_DOMAIN = b"minicode:coding-fixture:v1\0"
_SNAPSHOT_DOMAIN = b"minicode:coding-snapshot:v1\0"


@dataclass(frozen=True)
class SnapshotFile:
    relative_path: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class WorkspaceSnapshot:
    snapshot_sha256: str
    files: tuple[SnapshotFile, ...]
    git_status: tuple[str, ...]
    test_results: tuple[tuple[str, str], ...]
    config_hashes: Mapping[str, str]
    dependency_metadata: Mapping[str, str]

    @classmethod
    def capture(
        cls,
        workspace: Path,
        *,
        test_results: Mapping[str, object] | Sequence[tuple[str, object]] = (),
        config_paths: Sequence[str | Path] = (),
        dependency_metadata: Mapping[str, object] | Sequence[tuple[str, object]] = (),
    ) -> "WorkspaceSnapshot":
        root = Path(workspace).resolve()
        files: list[SnapshotFile] = []
        for current, directories, names in os.walk(root, followlinks=False):
            directories[:] = sorted(
                name for name in directories
                if name not in {".git", ".minicode"}
                and not (Path(current) / name).is_symlink()
            )
            for name in sorted(names):
                path = Path(current) / name
                if path.is_symlink() or not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                data = path.read_bytes()
                files.append(SnapshotFile(relative, len(data), hashlib.sha256(data).hexdigest()))

        normalized_results = _pairs(test_results)
        config_hashes: dict[str, str] = {}
        for configured in config_paths:
            path = Path(configured)
            if not path.is_absolute():
                path = root / path
            path = path.resolve()
            try:
                relative = path.relative_to(root).as_posix()
            except ValueError:
                continue
            if path.is_file() and not path.is_symlink():
                config_hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()

        metadata = dict(_pairs(dependency_metadata))
        git_status = _git_status(root)
        semantic = {
            "files": [file.__dict__ for file in files],
            "git_status": list(git_status),
            "test_results": [list(item) for item in normalized_results],
            "config_hashes": config_hashes,
            "dependency_metadata": metadata,
        }
        encoded = json.dumps(semantic, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(_SNAPSHOT_DOMAIN + encoded).hexdigest()
        return cls(
            digest,
            tuple(files),
            git_status,
            normalized_results,
            MappingProxyType(dict(config_hashes)),
            MappingProxyType(dict(metadata)),
        )


@dataclass(frozen=True)
class CodingMaterializedWorkspace:
    workspace: Path
    fixture_digest: str
    baseline_snapshot: WorkspaceSnapshot
    case: CodingTaskEvalCase

    @property
    def case_identity(self) -> CodingTaskEvalCase:
        """Typed case identity alias used by downstream coding evaluators."""
        return self.case


class CodingFixtureMaterializer:
    def __init__(self, *, temporary_root: Path | None = None, baseline_capture=None,
                 retain_workspace=False, workspace_created=None) -> None:
        if retain_workspace and temporary_root is None:
            raise ValueError("retained_workspace_requires_evidence_root")
        self.retain_workspace = retain_workspace
        self.workspace_created = workspace_created
        self.temporary_root = temporary_root
        self.baseline_capture = baseline_capture or _capture_baseline

    @contextmanager
    def materialize(
        self,
        dataset: LoadedEvalDataset,
        case: CodingTaskEvalCase,
    ) -> Iterator[CodingMaterializedWorkspace]:
        selected = _select_fixture_files(dataset.fixture_files, case.fixture_ref)
        _verify_dataset_digest(dataset)
        fixture_digest = _fixture_digest(selected)
        parent = str(self.temporary_root) if self.temporary_root else None
        with ExitStack() as stack:
            raw = (tempfile.mkdtemp(prefix="minicode-coding-",dir=parent) if self.retain_workspace
                   else stack.enter_context(tempfile.TemporaryDirectory(prefix="minicode-coding-",dir=parent)))
            workspace = Path(raw).resolve()
            # Use the same descriptor-relative, no-follow writer as legacy fixtures.
            root_fd = os.open(workspace, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            try:
                for item in selected:
                    relative = item.relative_path[len(case.fixture_ref) + 1 :]
                    _write_regular_file(root_fd, relative, item.content)
            finally:
                os.close(root_fd)
            if self.workspace_created is not None:
                self.workspace_created(workspace)
            baseline = self.baseline_capture(case, workspace)
            yield CodingMaterializedWorkspace(workspace, fixture_digest, baseline, case)


def _capture_baseline(case: CodingTaskEvalCase, workspace: Path) -> WorkspaceSnapshot:
    """Run baseline regression checks and snapshot the pristine workspace.

    Deferred import: the oracle module depends on this module's snapshot
    types, so the baseline runner is resolved only at materialization time.
    """
    from minicode.eval.coding_oracle import capture_baseline_snapshot

    return capture_baseline_snapshot(case, workspace)


def _select_fixture_files(files: Sequence[LoadedFixtureFile], fixture_ref: str) -> tuple[LoadedFixtureFile, ...]:
    prefix = fixture_ref.rstrip("/") + "/"
    selected = tuple(item for item in files if item.relative_path.startswith(prefix))
    if not selected:
        raise EvalFixtureError("fixture_reference_missing", "Coding fixture directory is empty or missing.")
    for item in selected:
        actual = hashlib.sha256(item.content).hexdigest()
        if item.size_bytes != len(item.content) or item.sha256 != actual:
            raise EvalFixtureError("fixture_digest_mismatch", "Coding fixture content digest does not match its manifest metadata.")
    return tuple(sorted(selected, key=lambda item: item.relative_path))


def _fixture_digest(files: Sequence[LoadedFixtureFile]) -> str:
    digest = hashlib.sha256(_DIGEST_DOMAIN)
    for item in files:
        relative = item.relative_path.encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(len(item.content).to_bytes(8, "big"))
        digest.update(item.content)
    return digest.hexdigest()


def _verify_dataset_digest(dataset: LoadedEvalDataset) -> None:
    """Recompute the loader's canonical dataset identity before execution.

    Loaded datasets normally carry a typed manifest.  The defensive fallback
    keeps hand-built datasets useful in unit tests while still checking the
    per-file metadata in ``_select_fixture_files``.
    """
    manifest = dataset.manifest
    if manifest is None:
        return
    actual = compute_dataset_content_sha256(
        manifest,
        cases_bytes=_cases_bytes(dataset),
        fixture_files=dataset.fixture_files,
    )
    if actual != dataset.dataset_content_sha256:
        raise EvalFixtureError(
            "fixture_digest_mismatch",
            "Coding fixture dataset digest does not match its manifest metadata.",
        )


def _cases_bytes(dataset: LoadedEvalDataset) -> bytes:
    """Read the immutable cases payload through the already loaded root.

    Dataset loading has verified this file before returning.  Materialization
    only needs the exact bytes to recompute the canonical identity; failures
    are reported as fixture identity failures rather than leaking I/O details.
    """
    if dataset.cases_bytes is not None:
        return dataset.cases_bytes
    if dataset.manifest is None:
        return b""
    try:
        return (dataset.root / dataset.manifest.cases_path).read_bytes()
    except OSError as exc:
        raise EvalFixtureError(
            "fixture_digest_mismatch",
            "Coding fixture cases payload cannot be read for identity verification.",
        ) from exc


def _pairs(value: Mapping[str, object] | Sequence[tuple[str, object]]) -> tuple[tuple[str, str], ...]:
    items = value.items() if isinstance(value, Mapping) else value
    return tuple(sorted((str(key), _sanitize_value(item)) for key, item in items))


def _sanitize_value(value: object) -> str:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return str(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _git_status(root: Path) -> tuple[str, ...]:
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    if result.returncode != 0:
        return ()
    return tuple(line.strip() for line in result.stdout.splitlines() if line.strip())


__all__ = [
    "CodingFixtureMaterializer",
    "CodingMaterializedWorkspace",
    "SnapshotFile",
    "WorkspaceSnapshot",
]
