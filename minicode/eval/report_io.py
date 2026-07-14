from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
import uuid
from pathlib import Path, PurePosixPath

from minicode.eval.report import (
    EvalReportError,
    EvalReportV1,
    decode_eval_report,
    encode_eval_report,
)


MAX_REPORT_BYTES = 8 * 1024 * 1024
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_DIRECTORY_FLAGS = os.O_RDONLY | _DIRECTORY | _NOFOLLOW | _CLOEXEC
_READ_FLAGS = os.O_RDONLY | _NOFOLLOW | _CLOEXEC | _NONBLOCK
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC


class EvalReportIOError(OSError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def write_eval_report(
    workspace: Path | str,
    relative_output: Path | str,
    report: EvalReportV1,
) -> Path:
    parts = _safe_relative_output(relative_output)
    workspace_path = _canonical_workspace_path(Path(workspace))
    root_fd = _open_workspace(workspace_path)
    parent_fd = None
    temp_name: str | None = None
    published = False
    target_name: str | None = None
    try:
        parent_fd = _open_parent_directories(root_fd, parts[:-1])
        target_name = parts[-1]
        _require_target_absent(parent_fd, target_name)
        encoded = encode_eval_report(report).encode("utf-8")
        if len(encoded) > MAX_REPORT_BYTES:
            raise EvalReportIOError(
                "report_too_large",
                "Canonical Eval report exceeds the bounded file size.",
            )
        temp_name = f".{target_name}.tmp-{uuid.uuid4().hex}"
        try:
            descriptor = os.open(
                temp_name,
                _WRITE_FLAGS,
                0o600,
                dir_fd=parent_fd,
            )
        except OSError as exc:
            raise EvalReportIOError(
                "report_temp_create_failed",
                "Report temporary file cannot be created safely.",
            ) from exc
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise EvalReportIOError(
                    "report_temp_not_regular",
                    "Report temporary target is not a regular file.",
                )
            try:
                os.fchmod(descriptor, 0o600)
            except OSError:
                pass
            _write_all(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _atomic_rename_no_replace(
            parent_fd,
            temp_name,
            target_name,
        )
        published = True
        temp_name = None
        os.fsync(parent_fd)
        target = workspace_path.joinpath(*parts)
        try:
            reread = read_eval_report(target)
        except (EvalReportError, EvalReportIOError) as exc:
            try:
                os.unlink(target_name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            except OSError:
                pass
            raise EvalReportIOError(
                "report_post_write_verification_failed",
                "Written report could not be read and verified.",
            ) from exc
        if reread != report:
            try:
                os.unlink(target_name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            except OSError:
                pass
            raise EvalReportIOError(
                "report_post_write_verification_failed",
                "Written report changed during canonical roundtrip.",
            )
        return target
    except Exception as exc:
        if published and parent_fd is not None and target_name is not None:
            try:
                os.unlink(target_name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            except OSError:
                pass
        if isinstance(exc, (EvalReportError, EvalReportIOError)):
            raise
        raise EvalReportIOError(
            "report_write_failed",
            "Report could not be written and durably published.",
        ) from exc
    finally:
        if temp_name is not None and parent_fd is not None:
            try:
                os.unlink(temp_name, dir_fd=parent_fd)
            except OSError:
                pass
        if parent_fd is not None:
            os.close(parent_fd)
        os.close(root_fd)


def read_eval_report(path: Path | str) -> EvalReportV1:
    candidate = _absolute_without_resolve(Path(path))
    parts = candidate.parts
    if not candidate.is_absolute() or len(parts) < 2:
        raise EvalReportIOError(
            "report_read_path_invalid",
            "Report path must identify a file.",
        )
    root_fd = os.open(parts[0], _DIRECTORY_FLAGS)
    parent_fd = None
    try:
        parent_fd = _open_parent_directories(root_fd, parts[1:-1], read=True)
        name = parts[-1]
        try:
            entry = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as exc:
            raise EvalReportIOError(
                "report_read_unavailable",
                "Report file cannot be inspected.",
            ) from exc
        if not stat.S_ISREG(entry.st_mode):
            raise EvalReportIOError(
                "report_read_not_regular",
                "Report input must be a regular non-symlink file.",
            )
        try:
            descriptor = os.open(name, _READ_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            raise EvalReportIOError(
                "report_read_unsafe",
                "Report file cannot be opened safely.",
            ) from exc
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise EvalReportIOError(
                    "report_read_not_regular",
                    "Opened report is not a regular file.",
                )
            if opened.st_size > MAX_REPORT_BYTES:
                raise EvalReportIOError(
                    "report_read_too_large",
                    "Report exceeds the bounded file size.",
                )
            raw = _read_bounded(descriptor)
        finally:
            os.close(descriptor)
    finally:
        if parent_fd is not None:
            os.close(parent_fd)
        os.close(root_fd)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EvalReportError(
            "report_schema_invalid",
            "Eval report must be strict UTF-8.",
        ) from exc
    return decode_eval_report(text)


def _safe_relative_output(value: Path | str) -> tuple[str, ...]:
    raw = str(value)
    if not raw or "\\" in raw:
        raise EvalReportIOError(
            "report_output_path_invalid",
            "Report output must be a POSIX relative path.",
        )
    path = PurePosixPath(raw)
    if path.is_absolute() or any(
        part in {"", ".", ".."} for part in path.parts
    ):
        raise EvalReportIOError(
            "report_output_path_invalid",
            "Report output must remain inside the workspace.",
        )
    return path.parts


def _absolute_without_resolve(path: Path) -> Path:
    if path.is_absolute():
        return path
    return Path.cwd() / path


def _canonical_workspace_path(path: Path) -> Path:
    candidate = _absolute_without_resolve(path)
    try:
        inspected = os.lstat(candidate)
    except OSError as exc:
        raise EvalReportIOError(
            "report_workspace_unavailable",
            "Report workspace cannot be inspected.",
        ) from exc
    if stat.S_ISLNK(inspected.st_mode) or not stat.S_ISDIR(inspected.st_mode):
        raise EvalReportIOError(
            "report_workspace_unsafe",
            "Report workspace must be a non-symlink directory.",
        )
    return Path(os.path.realpath(candidate))


def _open_workspace(workspace: Path) -> int:
    try:
        inspected = os.lstat(workspace)
    except OSError as exc:
        raise EvalReportIOError(
            "report_workspace_unavailable",
            "Report workspace cannot be inspected.",
        ) from exc
    if stat.S_ISLNK(inspected.st_mode) or not stat.S_ISDIR(inspected.st_mode):
        raise EvalReportIOError(
            "report_workspace_unsafe",
            "Report workspace must be a non-symlink directory.",
        )
    try:
        descriptor = os.open(workspace, _DIRECTORY_FLAGS)
    except OSError as exc:
        raise EvalReportIOError(
            "report_workspace_unavailable",
            "Report workspace cannot be opened safely.",
        ) from exc
    if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise EvalReportIOError(
            "report_workspace_unsafe",
            "Opened report workspace is not a directory.",
        )
    return descriptor


def _open_parent_directories(
    root_fd: int,
    parts,
    *,
    read: bool = False,
) -> int:
    current = os.dup(root_fd)
    try:
        for part in parts:
            try:
                next_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=current)
            except OSError as exc:
                code = (
                    "report_read_parent_unsafe"
                    if read
                    else "report_output_parent_unsafe"
                )
                raise EvalReportIOError(
                    code,
                    "Report parent must be an existing non-symlink directory.",
                ) from exc
            if not stat.S_ISDIR(os.fstat(next_fd).st_mode):
                os.close(next_fd)
                raise EvalReportIOError(
                    "report_output_parent_unsafe",
                    "Opened report parent is not a directory.",
                )
            os.close(current)
            current = next_fd
        return current
    except Exception:
        os.close(current)
        raise


def _require_target_absent(parent_fd: int, name: str) -> None:
    try:
        opened = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise EvalReportIOError(
            "report_output_target_unsafe",
            "Report output target cannot be inspected safely.",
        ) from exc
    if stat.S_ISLNK(opened.st_mode) or not stat.S_ISREG(opened.st_mode):
        raise EvalReportIOError(
            "report_output_target_unsafe",
            "Existing report output is a symlink or non-regular file.",
        )
    raise EvalReportIOError(
        "report_output_exists",
        "Report output already exists and v1 does not overwrite.",
    )


def _write_all(descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        written = os.write(descriptor, content[offset:])
        if written <= 0:
            raise EvalReportIOError(
                "report_write_failed",
                "Report write made no forward progress.",
            )
        offset += written


def _read_bounded(descriptor: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(descriptor, min(64 * 1024, MAX_REPORT_BYTES + 1 - total))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_REPORT_BYTES:
            raise EvalReportIOError(
                "report_read_too_large",
                "Report exceeds the bounded file size.",
            )


def _atomic_rename_no_replace(
    parent_fd: int,
    source_name: str,
    target_name: str,
) -> None:
    try:
        if sys.platform == "darwin":
            _darwin_rename_exclusive(parent_fd, source_name, target_name)
            return
        if sys.platform.startswith("linux"):
            _linux_rename_noreplace(parent_fd, source_name, target_name)
            return
        os.link(
            source_name,
            target_name,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
            follow_symlinks=False,
        )
        os.unlink(source_name, dir_fd=parent_fd)
    except FileExistsError as exc:
        raise EvalReportIOError(
            "report_output_exists",
            "Report output appeared before atomic publication.",
        ) from exc
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise EvalReportIOError(
                "report_output_exists",
                "Report output appeared before atomic publication.",
            ) from exc
        raise EvalReportIOError(
            "report_atomic_rename_failed",
            "Report temporary file could not be atomically published.",
        ) from exc


def _darwin_rename_exclusive(parent_fd: int, source: str, target: str) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    function = libc.renameatx_np
    function.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    function.restype = ctypes.c_int
    result = function(
        parent_fd,
        os.fsencode(source),
        parent_fd,
        os.fsencode(target),
        0x00000004,
    )
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)


def _linux_rename_noreplace(parent_fd: int, source: str, target: str) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    function = getattr(libc, "renameat2", None)
    if function is None:
        os.link(
            source,
            target,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
            follow_symlinks=False,
        )
        os.unlink(source, dir_fd=parent_fd)
        return
    function.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    function.restype = ctypes.c_int
    result = function(
        parent_fd,
        os.fsencode(source),
        parent_fd,
        os.fsencode(target),
        1,
    )
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)
