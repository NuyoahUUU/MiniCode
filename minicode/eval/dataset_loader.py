from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Mapping, Sequence

from minicode.eval.contracts import (
    EvalCase,
    EvalDatasetManifest,
    EvalSuiteManifest,
    validate_eval_case,
)


MAX_MANIFEST_BYTES = 64 * 1024
MAX_CASES_BYTES = 4 * 1024 * 1024
MAX_FIXTURE_FILE_BYTES = 2 * 1024 * 1024
MAX_FIXTURE_TOTAL_BYTES = 16 * 1024 * 1024
MAX_FIXTURE_FILES = 256
MAX_FIXTURE_DIRECTORIES = 256
MAX_FIXTURE_ENTRIES = 512
MAX_FIXTURE_DEPTH = 16

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_FILE_FLAGS = os.O_RDONLY | _NOFOLLOW | _CLOEXEC
_DIRECTORY_FLAGS = os.O_RDONLY | _DIRECTORY | _NOFOLLOW | _CLOEXEC
_HASH_DOMAIN = b"minicode:eval-dataset:v1\0"
_SUITE_HASH_DOMAIN = b"minicode:eval-suite:v1\0"


class EvalDatasetError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class LoadedFixtureFile:
    relative_path: str
    content: bytes
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class LoadedEvalDataset:
    root: Path
    manifest: EvalDatasetManifest
    cases: tuple[EvalCase, ...]
    fixture_files: tuple[LoadedFixtureFile, ...]
    dataset_content_sha256: str
    # Answer-free scoped views carry their exact canonical cases in memory.
    # Full regression datasets retain the existing on-disk verification path.
    cases_bytes: bytes | None = None


@dataclass(frozen=True)
class LoadedEvalSuite:
    root: Path
    manifest: EvalSuiteManifest
    datasets: tuple[LoadedEvalDataset, ...]


LoadedEvalSource = LoadedEvalDataset | LoadedEvalSuite


def compute_suite_digest(manifest: EvalSuiteManifest) -> str:
    semantic = manifest.model_dump(
        mode="json",
        exclude={"suite_digest"},
    )
    encoded = json.dumps(
        semantic,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(_SUITE_HASH_DOMAIN + encoded).hexdigest()


def load_eval_source(manifest_path: Path | str) -> LoadedEvalSource:
    candidate = Path(manifest_path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    root_fd = _open_root_directory(candidate.parent)
    try:
        raw = _read_relative_file(
            root_fd,
            candidate.name,
            limit=MAX_MANIFEST_BYTES,
            label="manifest",
        )
    finally:
        os.close(root_fd)
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise EvalDatasetError(
            "manifest_schema_invalid",
            "Eval source manifest does not satisfy its schema.",
        ) from exc
    if isinstance(decoded, dict) and decoded.get("manifest_kind") == "SUITE":
        return load_eval_suite(candidate)
    return load_eval_dataset(candidate)


def load_eval_suite(manifest_path: Path | str) -> LoadedEvalSuite:
    candidate = Path(manifest_path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    root = candidate.parent
    root_fd = _open_root_directory(root)
    try:
        manifest_bytes = _read_relative_file(
            root_fd,
            candidate.name,
            limit=MAX_MANIFEST_BYTES,
            label="manifest",
        )
    finally:
        os.close(root_fd)
    try:
        manifest = EvalSuiteManifest.model_validate_json(manifest_bytes)
    except (ValueError, RecursionError) as exc:
        raise EvalDatasetError(
            "suite_manifest_schema_invalid",
            "Eval suite manifest does not satisfy its schema.",
        ) from exc
    if compute_suite_digest(manifest) != manifest.suite_digest:
        raise EvalDatasetError(
            "suite_hash_mismatch",
            "Eval suite manifest does not match suite_digest.",
        )
    loaded: list[LoadedEvalDataset] = []
    for reference in manifest.datasets:
        dataset = load_eval_dataset(root / reference.manifest_path)
        identity_matches = (
            dataset.manifest.dataset_id == reference.dataset_id
            and dataset.manifest.dataset_version == reference.dataset_version
            and dataset.dataset_content_sha256 == reference.dataset_digest
            and dataset.manifest.runtime_contract_version
            == manifest.runtime_contract_version
            and dataset.manifest.capability_contract_version
            == manifest.capability_contract_version
        )
        if not identity_matches:
            raise EvalDatasetError(
                "suite_dataset_identity_mismatch",
                "Loaded dataset identity does not match its suite reference.",
            )
        loaded.append(dataset)
    return LoadedEvalSuite(
        root=root,
        manifest=manifest,
        datasets=tuple(loaded),
    )


def compute_dataset_content_sha256(
    manifest: EvalDatasetManifest,
    *,
    cases_bytes: bytes,
    fixture_files: Mapping[str, bytes] | Sequence[LoadedFixtureFile],
) -> str:
    if isinstance(fixture_files, Mapping):
        fixture_items = tuple(
            (str(path), bytes(content))
            for path, content in fixture_files.items()
        )
    else:
        fixture_items = tuple(
            (item.relative_path, item.content) for item in fixture_files
        )
    normalized: list[tuple[str, bytes]] = []
    for relative_path, content in fixture_items:
        normalized.append((_fixture_relative_path(relative_path), content))

    manifest_bytes = json.dumps(
        manifest.model_dump(
            mode="json",
            exclude={"dataset_content_sha256"},
        ),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256()
    digest.update(_HASH_DOMAIN)
    _update_digest(digest, b"manifest", manifest_bytes)
    _update_digest(digest, b"cases", cases_bytes)
    for relative_path, content in sorted(normalized):
        _update_digest(
            digest,
            b"fixture:" + relative_path.encode("utf-8"),
            content,
        )
    return digest.hexdigest()


def load_eval_dataset(manifest_path: Path | str) -> LoadedEvalDataset:
    candidate = Path(manifest_path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    root = candidate.parent
    root_fd = _open_root_directory(root)
    try:
        manifest_bytes = _read_relative_file(
            root_fd,
            candidate.name,
            limit=MAX_MANIFEST_BYTES,
            label="manifest",
        )
        manifest = _decode_manifest(manifest_bytes)
        cases_bytes = _read_relative_file(
            root_fd,
            manifest.cases_path,
            limit=MAX_CASES_BYTES,
            label="cases",
        )
        cases = _decode_cases(cases_bytes, manifest)
        fixture_fd = _open_relative_directory(
            root_fd,
            manifest.fixture_root,
            label="fixture",
        )
        try:
            fixture_files = _read_fixture_tree(fixture_fd)
        finally:
            os.close(fixture_fd)
    finally:
        os.close(root_fd)

    _validate_fixture_references(cases, fixture_files)
    actual_digest = compute_dataset_content_sha256(
        manifest,
        cases_bytes=cases_bytes,
        fixture_files=fixture_files,
    )
    if actual_digest != manifest.dataset_content_sha256:
        raise EvalDatasetError(
            "dataset_hash_mismatch",
            "Dataset content does not match dataset_content_sha256.",
        )
    return LoadedEvalDataset(
        root=root,
        manifest=manifest,
        cases=cases,
        fixture_files=fixture_files,
        dataset_content_sha256=actual_digest,
    )


def _open_root_directory(root: Path) -> int:
    try:
        root_stat = os.lstat(root)
    except OSError as exc:
        raise EvalDatasetError(
            "dataset_root_unavailable",
            "Dataset root cannot be inspected.",
        ) from exc
    if stat.S_ISLNK(root_stat.st_mode):
        raise EvalDatasetError(
            "dataset_root_symlink",
            "Dataset root must not be a symlink.",
        )
    if not stat.S_ISDIR(root_stat.st_mode):
        raise EvalDatasetError(
            "dataset_root_not_directory",
            "Dataset root must be a directory.",
        )
    try:
        descriptor = os.open(root, _DIRECTORY_FLAGS)
    except OSError as exc:
        raise EvalDatasetError(
            "dataset_root_unavailable",
            "Dataset root cannot be opened safely.",
        ) from exc
    opened = os.fstat(descriptor)
    if not stat.S_ISDIR(opened.st_mode):
        os.close(descriptor)
        raise EvalDatasetError(
            "dataset_root_not_directory",
            "Opened dataset root is not a directory.",
        )
    return descriptor


def _read_relative_file(
    root_fd: int,
    relative_path: str,
    *,
    limit: int,
    label: str,
) -> bytes:
    parts = _relative_parts(relative_path)
    parent_fd = _open_directory_parts(root_fd, parts[:-1], label=label)
    try:
        name = parts[-1]
        entry = _entry_stat(parent_fd, name, label=label)
        if stat.S_ISLNK(entry.st_mode):
            raise EvalDatasetError(
                f"{label}_symlink",
                f"{label.capitalize()} file must not be a symlink.",
            )
        if not stat.S_ISREG(entry.st_mode):
            raise EvalDatasetError(
                f"{label}_not_regular",
                f"{label.capitalize()} path must be a regular file.",
            )
        descriptor = _open_file_at(parent_fd, name, label=label)
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise EvalDatasetError(
                    f"{label}_not_regular",
                    f"Opened {label} path is not a regular file.",
                )
            return _read_bounded(
                descriptor,
                limit=limit,
                too_large_code=f"{label}_too_large",
            )
        finally:
            os.close(descriptor)
    finally:
        os.close(parent_fd)


def _open_relative_directory(root_fd: int, relative_path: str, *, label: str) -> int:
    return _open_directory_parts(
        root_fd,
        _relative_parts(relative_path),
        label=label,
    )


def _open_directory_parts(
    root_fd: int,
    parts: tuple[str, ...],
    *,
    label: str,
) -> int:
    current_fd = os.dup(root_fd)
    try:
        for name in parts:
            entry = _entry_stat(current_fd, name, label=label)
            if stat.S_ISLNK(entry.st_mode):
                raise EvalDatasetError(
                    f"{label}_symlink",
                    f"{label.capitalize()} directory must not be a symlink.",
                )
            if not stat.S_ISDIR(entry.st_mode):
                raise EvalDatasetError(
                    f"{label}_not_directory",
                    f"{label.capitalize()} path component is not a directory.",
                )
            try:
                next_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=current_fd)
            except OSError as exc:
                raise EvalDatasetError(
                    f"{label}_unavailable",
                    f"{label.capitalize()} directory cannot be opened safely.",
                ) from exc
            opened = os.fstat(next_fd)
            if not stat.S_ISDIR(opened.st_mode):
                os.close(next_fd)
                raise EvalDatasetError(
                    f"{label}_not_directory",
                    f"Opened {label} path is not a directory.",
                )
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except Exception:
        os.close(current_fd)
        raise


def _entry_stat(parent_fd: int, name: str, *, label: str) -> os.stat_result:
    try:
        return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError as exc:
        raise EvalDatasetError(
            f"{label}_unavailable",
            f"{label.capitalize()} path cannot be inspected.",
        ) from exc


def _open_file_at(parent_fd: int, name: str, *, label: str) -> int:
    try:
        return os.open(name, _FILE_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        code = f"{label}_symlink" if exc.errno == errno.ELOOP else f"{label}_unavailable"
        raise EvalDatasetError(
            code,
            f"{label.capitalize()} file cannot be opened safely.",
        ) from exc


def _read_bounded(descriptor: int, *, limit: int, too_large_code: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(descriptor, min(64 * 1024, limit - total + 1))
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            raise EvalDatasetError(
                too_large_code,
                "Eval input exceeds its configured byte limit.",
            )
        chunks.append(chunk)


def _decode_manifest(raw: bytes) -> EvalDatasetManifest:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EvalDatasetError(
            "manifest_invalid_utf8",
            "Manifest must be valid UTF-8.",
        ) from exc
    try:
        value = json.loads(text)
        return EvalDatasetManifest.model_validate(value)
    except (ValueError, TypeError, RecursionError) as exc:
        raise EvalDatasetError(
            "manifest_schema_invalid",
            "Manifest does not satisfy the C2.1 contract.",
        ) from exc


def _decode_cases(
    raw: bytes,
    manifest: EvalDatasetManifest,
) -> tuple[EvalCase, ...]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EvalDatasetError(
            "cases_invalid_utf8",
            "Case file must be valid UTF-8.",
        ) from exc
    lines = text.splitlines()
    cases: list[EvalCase] = []
    identifiers: set[str] = set()
    for index, line in enumerate(lines, start=1):
        if not line:
            raise EvalDatasetError(
                "cases_blank_line",
                f"Case line {index} is blank.",
            )
        try:
            case = validate_eval_case(json.loads(line))
        except (ValueError, TypeError, RecursionError) as exc:
            raise EvalDatasetError(
                "case_schema_invalid",
                f"Case line {index} does not satisfy the typed contract.",
            ) from exc
        if case.case_kind is not manifest.eval_kind:
            raise EvalDatasetError(
                "case_kind_mismatch",
                f"Case {case.case_id} does not match manifest eval_kind.",
            )
        if case.case_id in identifiers:
            raise EvalDatasetError(
                "duplicate_case_id",
                f"Duplicate Eval case ID: {case.case_id}.",
            )
        identifiers.add(case.case_id)
        cases.append(case)
    if len(cases) != manifest.case_count:
        raise EvalDatasetError(
            "case_count_mismatch",
            "Manifest case_count does not match the decoded case file.",
        )
    return tuple(cases)


def _read_fixture_tree(root_fd: int) -> tuple[LoadedFixtureFile, ...]:
    loaded: list[LoadedFixtureFile] = []
    total_bytes = 0
    directory_count = 0
    entry_count = 0

    def walk(directory_fd: int, prefix: str, depth: int) -> None:
        nonlocal directory_count, entry_count, total_bytes
        try:
            entries = os.scandir(directory_fd)
        except OSError as exc:
            raise EvalDatasetError(
                "fixture_unavailable",
                "Fixture directory cannot be listed safely.",
            ) from exc
        try:
            for directory_entry in entries:
                entry_count += 1
                if entry_count > MAX_FIXTURE_ENTRIES:
                    raise EvalDatasetError(
                        "fixture_entry_count_exceeded",
                        "Fixture tree contains too many entries.",
                    )
                name = directory_entry.name
                entry = _entry_stat(directory_fd, name, label="fixture")
                relative_path = f"{prefix}/{name}" if prefix else name
                if stat.S_ISLNK(entry.st_mode):
                    raise EvalDatasetError(
                        "fixture_symlink",
                        "Fixture trees must not contain symlinks.",
                    )
                if stat.S_ISDIR(entry.st_mode):
                    next_depth = depth + 1
                    if next_depth > MAX_FIXTURE_DEPTH:
                        raise EvalDatasetError(
                            "fixture_depth_exceeded",
                            "Fixture tree exceeds its maximum directory depth.",
                        )
                    if directory_count >= MAX_FIXTURE_DIRECTORIES:
                        raise EvalDatasetError(
                            "fixture_directory_count_exceeded",
                            "Fixture tree contains too many directories.",
                        )
                    directory_count += 1
                    try:
                        child_fd = os.open(
                            name,
                            _DIRECTORY_FLAGS,
                            dir_fd=directory_fd,
                        )
                    except OSError as exc:
                        raise EvalDatasetError(
                            "fixture_unavailable",
                            "Fixture directory cannot be opened safely.",
                        ) from exc
                    try:
                        if not stat.S_ISDIR(os.fstat(child_fd).st_mode):
                            raise EvalDatasetError(
                                "fixture_not_regular",
                                "Fixture directory changed type while loading.",
                            )
                        walk(child_fd, relative_path, next_depth)
                    finally:
                        os.close(child_fd)
                    continue
                if not stat.S_ISREG(entry.st_mode):
                    raise EvalDatasetError(
                        "fixture_not_regular",
                        "Fixture entries must be regular files or directories.",
                    )
                if len(loaded) >= MAX_FIXTURE_FILES:
                    raise EvalDatasetError(
                        "fixture_file_count_exceeded",
                        "Fixture tree contains too many files.",
                    )
                descriptor = _open_file_at(directory_fd, name, label="fixture")
                try:
                    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                        raise EvalDatasetError(
                            "fixture_not_regular",
                            "Opened fixture entry is not a regular file.",
                        )
                    content = _read_bounded(
                        descriptor,
                        limit=MAX_FIXTURE_FILE_BYTES,
                        too_large_code="fixture_file_too_large",
                    )
                finally:
                    os.close(descriptor)
                total_bytes += len(content)
                if total_bytes > MAX_FIXTURE_TOTAL_BYTES:
                    raise EvalDatasetError(
                        "fixture_total_too_large",
                        "Fixture tree exceeds its total byte limit.",
                    )
                loaded.append(
                    LoadedFixtureFile(
                        relative_path=_fixture_relative_path(relative_path),
                        content=content,
                        size_bytes=len(content),
                        sha256=hashlib.sha256(content).hexdigest(),
                    )
                )
        except OSError as exc:
            raise EvalDatasetError(
                "fixture_unavailable",
                "Fixture directory cannot be traversed safely.",
            ) from exc
        finally:
            entries.close()

    walk(root_fd, "", 0)
    return tuple(sorted(loaded, key=lambda item: item.relative_path))


def _validate_fixture_references(
    cases: Sequence[EvalCase],
    fixture_files: Sequence[LoadedFixtureFile],
) -> None:
    paths = {item.relative_path for item in fixture_files}
    for case in cases:
        prefix = case.fixture_ref + "/"
        if case.fixture_ref not in paths and not any(
            path.startswith(prefix) for path in paths
        ):
            raise EvalDatasetError(
                "fixture_reference_missing",
                f"Case {case.case_id} references a missing fixture.",
            )


def _relative_parts(relative_path: str) -> tuple[str, ...]:
    path = PurePosixPath(relative_path)
    if (
        not relative_path
        or "\\" in relative_path
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise EvalDatasetError(
            "path_outside_dataset",
            "Eval path must remain inside the dataset root.",
        )
    return tuple(path.parts)


def _fixture_relative_path(relative_path: str) -> str:
    return "/".join(_relative_parts(relative_path))


def _update_digest(digest, label: bytes, content: bytes) -> None:
    digest.update(len(label).to_bytes(8, "big"))
    digest.update(label)
    digest.update(len(content).to_bytes(8, "big"))
    digest.update(content)
