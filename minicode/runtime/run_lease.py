from __future__ import annotations

import json
import errno
import os
import re
import stat
import uuid
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised through capability override
    fcntl = None  # type: ignore[assignment]


_RUN_ID_PATTERN = re.compile(r"\Arun_[A-Za-z0-9_-]+\Z")
_LEASE_METADATA_LIMIT = 4096


class RunLeaseBackend(StrEnum):
    POSIX_FLOCK = "POSIX_FLOCK"
    UNAVAILABLE = "UNAVAILABLE"


class RunLeaseStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    UNKNOWN = "UNKNOWN"


class FileIdentity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    device: int
    inode: int


class RunLeaseCheckpointEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: RunLeaseBackend
    recovery_capable: bool
    process_death_releases_lease: bool
    lease_instance_id: str | None = None
    minicode_directory: FileIdentity | None = None
    lease_directory: FileIdentity | None = None
    lease_file: FileIdentity | None = None

    @classmethod
    def unavailable(cls) -> "RunLeaseCheckpointEvidence":
        return cls(
            backend=RunLeaseBackend.UNAVAILABLE,
            recovery_capable=False,
            process_death_releases_lease=False,
        )


class RunLeaseCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: RunLeaseBackend
    reliable_activity_detection: bool
    process_death_releases_lease: bool


class RunLeaseAcquireError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class RunActivityLease:
    def __init__(
        self,
        *,
        evidence: RunLeaseCheckpointEvidence,
        descriptor: int | None,
    ) -> None:
        self.evidence = evidence
        self._descriptor = descriptor

    def release(self) -> None:
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

    def __enter__(self) -> "RunActivityLease":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


class RunInspectionGuard:
    def __init__(
        self,
        *,
        status: RunLeaseStatus,
        expected: RunLeaseCheckpointEvidence | None = None,
        filename: str | None = None,
        workspace_descriptor: int | None = None,
        minicode_descriptor: int | None = None,
        lease_directory_descriptor: int | None = None,
        lease_descriptor: int | None = None,
    ) -> None:
        self.status = status
        self._expected = expected
        self._filename = filename
        self._workspace_descriptor = workspace_descriptor
        self._minicode_descriptor = minicode_descriptor
        self._lease_directory_descriptor = lease_directory_descriptor
        self._lease_descriptor = lease_descriptor

    def revalidate(self) -> RunLeaseStatus:
        if self.status is not RunLeaseStatus.INACTIVE:
            return self.status
        expected = self._expected
        if (
            expected is None
            or self._filename is None
            or self._workspace_descriptor is None
            or self._minicode_descriptor is None
            or self._lease_directory_descriptor is None
            or self._lease_descriptor is None
        ):
            self.status = RunLeaseStatus.UNKNOWN
            return self.status
        try:
            checks = (
                (
                    _stat_at(self._workspace_descriptor, ".minicode"),
                    expected.minicode_directory,
                    True,
                ),
                (
                    _stat_at(self._minicode_descriptor, "leases"),
                    expected.lease_directory,
                    True,
                ),
                (
                    _stat_at(self._lease_directory_descriptor, self._filename),
                    expected.lease_file,
                    False,
                ),
            )
            for actual, identity, directory in checks:
                if identity is None or not _identity_matches(actual, identity):
                    raise OSError("lease identity changed")
                if directory and not stat.S_ISDIR(actual.st_mode):
                    raise OSError("lease directory is not a directory")
                if not directory and not _is_safe_regular_file(actual):
                    raise OSError("lease is not a safe regular file")
            if not _identity_matches(
                os.fstat(self._lease_descriptor), expected.lease_file
            ):
                raise OSError("held lease descriptor identity changed")
        except (OSError, ValueError):
            self.status = RunLeaseStatus.UNKNOWN
        return self.status

    def close(self) -> None:
        lease_descriptor, self._lease_descriptor = self._lease_descriptor, None
        if lease_descriptor is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lease_descriptor, fcntl.LOCK_UN)
            finally:
                os.close(lease_descriptor)
        for attribute in (
            "_lease_directory_descriptor",
            "_minicode_descriptor",
            "_workspace_descriptor",
        ):
            descriptor = getattr(self, attribute)
            setattr(self, attribute, None)
            if descriptor is not None:
                os.close(descriptor)

    def __enter__(self) -> "RunInspectionGuard":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class RunLeaseManager:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.expanduser().resolve()

    def capabilities(self) -> RunLeaseCapabilities:
        available = os.name == "posix" and fcntl is not None
        return RunLeaseCapabilities(
            backend=(
                RunLeaseBackend.POSIX_FLOCK
                if available
                else RunLeaseBackend.UNAVAILABLE
            ),
            reliable_activity_detection=available,
            process_death_releases_lease=available,
        )

    def acquire(self, run_id: str) -> RunActivityLease:
        filename = _lease_filename(run_id)
        capabilities = self.capabilities()
        if capabilities.backend is RunLeaseBackend.UNAVAILABLE:
            return RunActivityLease(
                evidence=RunLeaseCheckpointEvidence.unavailable(),
                descriptor=None,
            )

        descriptors: list[int] = []
        lease_descriptor: int | None = None
        try:
            workspace_descriptor = _open_directory(self.workspace)
            descriptors.append(workspace_descriptor)
            minicode_descriptor = _ensure_directory(
                workspace_descriptor, ".minicode"
            )
            descriptors.append(minicode_descriptor)
            lease_directory_descriptor = _ensure_directory(
                minicode_descriptor, "leases"
            )
            descriptors.append(lease_directory_descriptor)
            lease_descriptor = os.open(
                filename,
                os.O_RDWR
                | os.O_CREAT
                | _flag("O_NOFOLLOW")
                | _flag("O_CLOEXEC"),
                0o600,
                dir_fd=lease_directory_descriptor,
            )
            file_stat = os.fstat(lease_descriptor)
            if not _is_safe_regular_file(file_stat):
                raise RunLeaseAcquireError(
                    "run_lease_unsafe_file",
                    "Run lease is not a safe regular file.",
                )
            os.fchmod(lease_descriptor, 0o600)
            try:
                acquired = _try_lock(lease_descriptor)
            except OSError as exc:
                raise RunLeaseAcquireError(
                    "run_lease_acquire_failed",
                    "Run activity lease could not be acquired safely.",
                ) from exc
            if not acquired:
                raise RunLeaseAcquireError(
                    "run_lease_already_active",
                    "Another process already holds the run activity lease.",
                )

            instance_id = f"lease_{uuid.uuid4().hex}"
            metadata = {
                "schema_version": 1,
                "run_id": run_id,
                "lease_instance_id": instance_id,
                "backend": RunLeaseBackend.POSIX_FLOCK.value,
                "acquired_at": datetime.now(timezone.utc).isoformat(),
            }
            _replace_descriptor_bytes(
                lease_descriptor,
                json.dumps(
                    metadata,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8"),
            )
            file_stat = os.fstat(lease_descriptor)
            current_entry = _stat_at(lease_directory_descriptor, filename)
            if not _same_identity(file_stat, current_entry):
                raise RunLeaseAcquireError(
                    "run_lease_path_replaced",
                    "Run lease path changed during acquisition.",
                )
            evidence = RunLeaseCheckpointEvidence(
                backend=RunLeaseBackend.POSIX_FLOCK,
                recovery_capable=True,
                process_death_releases_lease=True,
                lease_instance_id=instance_id,
                minicode_directory=_file_identity(
                    os.fstat(minicode_descriptor)
                ),
                lease_directory=_file_identity(
                    os.fstat(lease_directory_descriptor)
                ),
                lease_file=_file_identity(file_stat),
            )
            result = RunActivityLease(
                evidence=evidence,
                descriptor=lease_descriptor,
            )
            lease_descriptor = None
            return result
        except RunLeaseAcquireError:
            raise
        except OSError as exc:
            raise RunLeaseAcquireError(
                "run_lease_acquire_failed",
                "Run activity lease could not be acquired safely.",
            ) from exc
        finally:
            if lease_descriptor is not None:
                try:
                    if fcntl is not None:
                        fcntl.flock(lease_descriptor, fcntl.LOCK_UN)
                finally:
                    os.close(lease_descriptor)
            for descriptor in reversed(descriptors):
                os.close(descriptor)

    def inspect(
        self,
        run_id: str,
        expected: RunLeaseCheckpointEvidence,
    ) -> RunInspectionGuard:
        filename = _lease_filename(run_id)
        if (
            self.capabilities().backend is RunLeaseBackend.UNAVAILABLE
            or expected.backend is not RunLeaseBackend.POSIX_FLOCK
            or not expected.recovery_capable
        ):
            return RunInspectionGuard(status=RunLeaseStatus.UNKNOWN)

        descriptors: list[int] = []
        try:
            workspace_descriptor = _open_directory(self.workspace)
            descriptors.append(workspace_descriptor)
            minicode_descriptor = _open_directory(
                ".minicode", dir_fd=workspace_descriptor
            )
            descriptors.append(minicode_descriptor)
            lease_directory_descriptor = _open_directory(
                "leases", dir_fd=minicode_descriptor
            )
            descriptors.append(lease_directory_descriptor)
            lease_descriptor = os.open(
                filename,
                os.O_RDWR | _flag("O_NOFOLLOW") | _flag("O_CLOEXEC"),
                dir_fd=lease_directory_descriptor,
            )
            descriptors.append(lease_descriptor)

            expected_checks = (
                (os.fstat(minicode_descriptor), expected.minicode_directory, True),
                (
                    os.fstat(lease_directory_descriptor),
                    expected.lease_directory,
                    True,
                ),
                (os.fstat(lease_descriptor), expected.lease_file, False),
            )
            for actual, identity, directory in expected_checks:
                if identity is None or not _identity_matches(actual, identity):
                    raise OSError("lease identity mismatch")
                if directory and not stat.S_ISDIR(actual.st_mode):
                    raise OSError("lease directory invalid")
                if not directory and not _is_safe_regular_file(actual):
                    raise OSError("lease file invalid")
            metadata = _read_metadata(lease_descriptor)
            if (
                metadata.get("schema_version") != 1
                or metadata.get("run_id") != run_id
                or metadata.get("lease_instance_id") != expected.lease_instance_id
                or metadata.get("backend") != RunLeaseBackend.POSIX_FLOCK.value
            ):
                raise ValueError("lease metadata mismatch")
            if not _try_lock(lease_descriptor):
                _close_descriptors(descriptors)
                return RunInspectionGuard(status=RunLeaseStatus.ACTIVE)
            return RunInspectionGuard(
                status=RunLeaseStatus.INACTIVE,
                expected=expected,
                filename=filename,
                workspace_descriptor=workspace_descriptor,
                minicode_descriptor=minicode_descriptor,
                lease_directory_descriptor=lease_directory_descriptor,
                lease_descriptor=lease_descriptor,
            )
        except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
            _close_descriptors(descriptors)
            return RunInspectionGuard(status=RunLeaseStatus.UNKNOWN)


def _lease_filename(run_id: str) -> str:
    if not _RUN_ID_PATTERN.fullmatch(run_id):
        raise RunLeaseAcquireError(
            "invalid_run_id",
            "Run ID is not valid for an activity lease.",
        )
    return f"{run_id}.lock"


def _flag(name: str) -> int:
    return int(getattr(os, name, 0))


def _open_directory(path: str | Path, *, dir_fd: int | None = None) -> int:
    return os.open(
        path,
        os.O_RDONLY
        | _flag("O_DIRECTORY")
        | _flag("O_NOFOLLOW")
        | _flag("O_CLOEXEC"),
        dir_fd=dir_fd,
    )


def _ensure_directory(parent_descriptor: int, name: str) -> int:
    try:
        os.mkdir(name, 0o700, dir_fd=parent_descriptor)
    except FileExistsError:
        pass
    descriptor = _open_directory(name, dir_fd=parent_descriptor)
    if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise OSError("unsafe lease directory")
    return descriptor


def _file_identity(value: os.stat_result) -> FileIdentity:
    return FileIdentity(device=int(value.st_dev), inode=int(value.st_ino))


def _identity_matches(
    value: os.stat_result,
    expected: FileIdentity | None,
) -> bool:
    return expected is not None and (
        int(value.st_dev), int(value.st_ino)
    ) == (expected.device, expected.inode)


def _same_identity(left: os.stat_result, right: os.stat_result) -> bool:
    return (int(left.st_dev), int(left.st_ino)) == (
        int(right.st_dev),
        int(right.st_ino),
    )


def _is_safe_regular_file(value: os.stat_result) -> bool:
    return stat.S_ISREG(value.st_mode) and int(value.st_nlink) == 1


def _stat_at(parent_descriptor: int, name: str) -> os.stat_result:
    value = os.stat(name, dir_fd=parent_descriptor, follow_symlinks=False)
    if stat.S_ISLNK(value.st_mode):
        raise OSError("symlink rejected")
    return value


def _replace_descriptor_bytes(descriptor: int, payload: bytes) -> None:
    os.ftruncate(descriptor, 0)
    os.lseek(descriptor, 0, os.SEEK_SET)
    offset = 0
    while offset < len(payload):
        offset += os.write(descriptor, payload[offset:])
    os.fsync(descriptor)
    os.lseek(descriptor, 0, os.SEEK_SET)


def _read_metadata(descriptor: int) -> dict[str, Any]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    total = 0
    while total <= _LEASE_METADATA_LIMIT:
        chunk = os.read(
            descriptor,
            min(1024, _LEASE_METADATA_LIMIT + 1 - total),
        )
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > _LEASE_METADATA_LIMIT:
        raise ValueError("lease metadata too large")
    value = json.loads(b"".join(chunks).decode("utf-8", errors="strict"))
    if not isinstance(value, dict):
        raise ValueError("lease metadata is not an object")
    return value


def _close_descriptors(descriptors: list[int]) -> None:
    for descriptor in reversed(descriptors):
        try:
            os.close(descriptor)
        except OSError:
            pass


def _try_lock(descriptor: int) -> bool:
    if fcntl is None:
        raise OSError("POSIX flock is unavailable")
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError as exc:
        if exc.errno in {errno.EACCES, errno.EAGAIN}:
            return False
        raise
    return True
