from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO


MAX_TASK_BYTES = 1_048_576


class TaskInputError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, repr=False)
class TaskVerificationInput:
    raw_bytes: bytes = field(repr=False)
    text: str = field(repr=False)

    @classmethod
    def from_bytes(cls, value: bytes) -> "TaskVerificationInput":
        if len(value) > MAX_TASK_BYTES:
            raise TaskInputError(
                "task_too_large",
                "Task input exceeds the maximum byte count.",
            )
        try:
            text = value.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise TaskInputError(
                "task_invalid_utf8",
                "Task input is not valid UTF-8.",
            ) from exc
        return cls(raw_bytes=bytes(value), text=text)

    def __repr__(self) -> str:
        return f"TaskVerificationInput(byte_count={len(self.raw_bytes)})"


def read_task_file(path: Path) -> TaskVerificationInput:
    descriptor: int | None = None
    try:
        descriptor = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
        )
        file_stat = os.fstat(descriptor)
        if not stat.S_ISREG(file_stat.st_mode):
            raise TaskInputError(
                "task_file_unsafe",
                "Task file must be a regular file.",
            )
        if int(file_stat.st_size) > MAX_TASK_BYTES:
            raise TaskInputError(
                "task_too_large",
                "Task input exceeds the maximum byte count.",
            )
        return TaskVerificationInput.from_bytes(_read_bounded_descriptor(descriptor))
    except TaskInputError:
        raise
    except OSError as exc:
        raise TaskInputError(
            "task_file_unsafe",
            "Task file could not be opened safely.",
        ) from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def read_task_stream(stream: BinaryIO) -> TaskVerificationInput:
    value = stream.read(MAX_TASK_BYTES + 1)
    if not isinstance(value, bytes):
        raise TaskInputError(
            "task_stream_not_binary",
            "Task stdin must be read as bytes.",
        )
    return TaskVerificationInput.from_bytes(value)


def _read_bounded_descriptor(descriptor: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= MAX_TASK_BYTES:
        chunk = os.read(
            descriptor,
            min(64 * 1024, MAX_TASK_BYTES + 1 - total),
        )
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    value = b"".join(chunks)
    if len(value) > MAX_TASK_BYTES:
        raise TaskInputError(
            "task_too_large",
            "Task input exceeds the maximum byte count.",
        )
    return value
