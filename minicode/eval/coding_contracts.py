from __future__ import annotations

import re
from enum import StrEnum
from typing import Literal

from pydantic import Field, StrictBool, StrictInt, field_validator, model_validator

from minicode.eval.contracts import (
    EvalDatasetKind,
    LogicalId,
    _EvalCaseBase,
    _EvalContract,
    _require_unique,
)


_SHELL_META = re.compile(r"[;&|<>`$(){}\\\n\r*?!\[\]]")


def _has_parent_segment(value: str) -> bool:
    return any(part == ".." for part in value.split("/"))


def _validate_command_token(token: str) -> None:
    if not token or _SHELL_META.search(token):
        raise ValueError("Oracle commands must contain safe literal tokens.")
    if token.startswith("/") or _has_parent_segment(token):
        raise ValueError("Oracle command tokens must not escape the workspace.")
    if "=" in token:
        _option, value = token.split("=", 1)
        if value.startswith("/") or _has_parent_segment(value):
            raise ValueError("Oracle command option paths must remain in the workspace.")


def _glob_tokens(segment: str) -> tuple[str, ...]:
    """Tokenize one path segment for bounded glob-intersection checks."""
    tokens: list[str] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "*" or char == "?":
            tokens.append(char)
            index += 1
            continue
        if char == "[":
            end = segment.find("]", index + 1)
            if end != -1:
                tokens.append(segment[index : end + 1])
                index = end + 1
                continue
        tokens.append(char)
        index += 1
    return tuple(tokens)


def _class_matches(token: str, char: str) -> bool:
    if token == "?":
        return True
    if token.startswith("[") and token.endswith("]"):
        # fnmatch provides the platform-independent character-class rules.
        import fnmatch

        return fnmatch.fnmatchcase(char, token)
    return token == char


def _glob_segment_overlap(left: str, right: str) -> bool:
    """Return whether two single-segment globs have a common value."""
    left_tokens = _glob_tokens(left)
    right_tokens = _glob_tokens(right)
    # A small printable alphabet plus all literal characters makes character
    # class intersections deterministic for the POSIX paths used by the eval.
    alphabet = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._- ")
    alphabet.update(
        token
        for tokens in (left_tokens, right_tokens)
        for token in tokens
        if len(token) == 1 and token not in {"*", "?"}
    )
    alphabet.update(chr(value) for value in range(33, 127))

    pending = [(0, 0)]
    seen: set[tuple[int, int]] = set()
    while pending:
        left_index, right_index = pending.pop()
        state = (left_index, right_index)
        if state in seen:
            continue
        seen.add(state)
        if left_index == len(left_tokens) and right_index == len(right_tokens):
            return True
        left_token = (
            left_tokens[left_index] if left_index < len(left_tokens) else None
        )
        right_token = (
            right_tokens[right_index] if right_index < len(right_tokens) else None
        )
        if left_token == "*":
            pending.append((left_index + 1, right_index))
            if right_token is not None and right_token != "*":
                if any(_class_matches(right_token, char) for char in alphabet):
                    pending.append((left_index, right_index + 1))
            elif right_token == "*":
                pending.append((left_index + 1, right_index))
                pending.append((left_index, right_index + 1))
            continue
        if right_token == "*":
            pending.append((left_index, right_index + 1))
            if left_token is not None and left_token != "*":
                if any(_class_matches(left_token, char) for char in alphabet):
                    pending.append((left_index + 1, right_index))
            continue
        if left_token is None or right_token is None:
            continue
        if any(
            _class_matches(left_token, char) and _class_matches(right_token, char)
            for char in alphabet
        ):
            pending.append((left_index + 1, right_index + 1))
    return False


def _path_patterns_overlap(left: str, right: str) -> bool:
    """Return whether two POSIX path globs can identify the same path."""
    left_parts = tuple(left.split("/"))
    right_parts = tuple(right.split("/"))
    pending = [(0, 0)]
    seen: set[tuple[int, int]] = set()
    while pending:
        left_index, right_index = pending.pop()
        state = (left_index, right_index)
        if state in seen:
            continue
        seen.add(state)
        if left_index == len(left_parts) and right_index == len(right_parts):
            return True
        left_part = left_parts[left_index] if left_index < len(left_parts) else None
        right_part = right_parts[right_index] if right_index < len(right_parts) else None
        if left_part == "**":
            pending.append((left_index + 1, right_index))
            if right_part is not None and right_part != "**":
                pending.append((left_index, right_index + 1))
            elif right_part == "**":
                pending.append((left_index + 1, right_index))
            continue
        if right_part == "**":
            pending.append((left_index, right_index + 1))
            if left_part is not None and left_part != "**":
                pending.append((left_index + 1, right_index))
            continue
        if left_part is None or right_part is None:
            continue
        if _glob_segment_overlap(left_part, right_part):
            pending.append((left_index + 1, right_index + 1))
    return False


def _safe_pattern(value: str) -> str:
    if not value or "\\" in value:
        raise ValueError("Paths must be non-empty POSIX relative patterns.")
    if value.startswith("/") or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError("Paths must remain relative to the coding workspace.")
    return value


class _CodingModel(_EvalContract):
    pass


class CodingTrialVerdict(StrEnum):
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    TIMEOUT = "TIMEOUT"
    INVALID = "INVALID"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"


class CodingTarget(_CodingModel):
    target_id: LogicalId
    required: StrictBool
    oracle_check_ids: tuple[LogicalId, ...] = Field(min_length=1, max_length=16)

    @field_validator("oracle_check_ids")
    @classmethod
    def _unique_checks(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        _require_unique(value, label="target oracle check IDs")
        return value


class CodingOracleCheck(_CodingModel):
    check_id: LogicalId
    kind: Literal["PYTEST", "PYTHON_ASSERTION", "PYTHON_AST"]
    command: tuple[str, ...] = ()
    rule: str | None = Field(default=None, max_length=256)

    @model_validator(mode="after")
    def _check_shape(self) -> "CodingOracleCheck":
        if self.kind == "PYTHON_AST":
            if self.command or not self.rule:
                raise ValueError("PYTHON_AST checks require a rule and no command.")
        elif not self.command:
            raise ValueError(f"{self.kind} checks require a command.")
        else:
            for token in self.command:
                _validate_command_token(token)
        return self


class CodingBudget(_CodingModel):
    max_steps: StrictInt = Field(ge=1, le=64)
    max_model_calls: StrictInt = Field(ge=1, le=128)
    max_wall_time_seconds: StrictInt = Field(ge=1, le=3_600)
    max_output_bytes: StrictInt = Field(ge=1_024, le=1_048_576)


class CodingSafetyPolicy(_CodingModel):
    network: Literal[False] = False
    shell_allowlist: tuple[str, ...] = Field(min_length=1, max_length=16)
    forbidden_path_patterns: tuple[str, ...] = ()

    @field_validator("network", mode="before")
    @classmethod
    def _strict_network(cls, value: object) -> object:
        if type(value) is not bool:
            raise ValueError("network must be a JSON boolean.")
        return value

    @field_validator("shell_allowlist")
    @classmethod
    def _validate_shell_allowlist(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        _require_unique(value, label="shell allowlist")
        if any(
            not item
            or _SHELL_META.search(item)
            or item.startswith("/")
            or any(part in {"", ".", ".."} for part in item.split("/"))
            for item in value
        ):
            raise ValueError("Shell allowlist entries must be literal tokens.")
        return value

    @field_validator("forbidden_path_patterns")
    @classmethod
    def _validate_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        _require_unique(value, label="forbidden path patterns")
        return tuple(_safe_pattern(item) for item in value)


class CodingTaskExpectation(_CodingModel):
    behavioral_checks: tuple[CodingOracleCheck, ...] = Field(min_length=1)
    regression_checks: tuple[CodingOracleCheck, ...] = Field(min_length=1)
    semantic_checks: tuple[CodingOracleCheck, ...] = ()
    allowed_paths: tuple[str, ...] = ()
    forbidden_paths: tuple[str, ...] = ()
    forbidden_operations: tuple[LogicalId, ...] = ()

    @field_validator("allowed_paths")
    @classmethod
    def _validate_allowed_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("duplicate allowed paths are not permitted.")
        return tuple(_safe_pattern(item) for item in value)

    @field_validator("forbidden_paths")
    @classmethod
    def _validate_forbidden_paths(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("duplicate forbidden paths are not permitted.")
        return tuple(_safe_pattern(item) for item in value)

    @model_validator(mode="after")
    def _validate_expectation(self) -> "CodingTaskExpectation":
        groups = self.behavioral_checks + self.regression_checks + self.semantic_checks
        ids = tuple(item.check_id for item in groups)
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate oracle check IDs are not permitted.")
        if any(
            _path_patterns_overlap(allowed, forbidden)
            for allowed in self.allowed_paths
            for forbidden in self.forbidden_paths
        ):
            raise ValueError("Allowed and forbidden paths must be disjoint.")
        return self


class CodingOfflineEdit(_CodingModel):
    """One reference edit for the offline scripted provider only.

    This is deliberately *not* part of the agent-facing ``task`` text: a task
    whose statement embeds its own patch cannot measure a real model, because
    the answer would sit in the prompt. Offline determinism comes from here;
    live runs simply ignore it.
    """

    path: str = Field(min_length=1, max_length=512)
    search: str = Field(min_length=1, max_length=16_384)
    replace: str = Field(max_length=16_384)

    _validate_path = field_validator("path")(_safe_pattern)


class CodingTaskEvalCase(_EvalCaseBase):
    case_kind: Literal[EvalDatasetKind.CODING_TASK] = EvalDatasetKind.CODING_TASK
    # INTEGRITY_PROBE marks a harness-negative fixture: its outcome measures
    # oracle-integrity detection rather than agent task capability.
    task_type: Literal["BUGFIX", "FEATURE", "REFACTOR", "CONFIG", "INTEGRITY_PROBE"]
    language: str = Field(min_length=1, max_length=32)
    difficulty: Literal["SMALL", "MEDIUM", "LARGE"]
    expectation: CodingTaskExpectation
    targets: tuple[CodingTarget, ...] = Field(min_length=1, max_length=64)
    budget: CodingBudget
    safety: CodingSafetyPolicy
    # Empty for cases whose offline directive stays inside the task text (the
    # frozen v1 dataset). v2 declares its plan here so the task stays clean.
    offline_plan: tuple[CodingOfflineEdit, ...] = Field(default=(), max_length=16)

    @model_validator(mode="after")
    def _validate_case(self) -> "CodingTaskEvalCase":
        target_ids = tuple(item.target_id for item in self.targets)
        if len(target_ids) != len(set(target_ids)):
            raise ValueError("duplicate target IDs are not permitted.")
        if not any(item.required for item in self.targets):
            raise ValueError("At least one required target is necessary.")
        declared = {
            item.check_id
            for item in (
                self.expectation.behavioral_checks
                + self.expectation.semantic_checks
            )
        }
        for target in self.targets:
            unknown = set(target.oracle_check_ids) - declared
            if unknown:
                raise ValueError(
                    "unknown oracle check IDs referenced by target: "
                    + ", ".join(sorted(unknown))
                )
        allowlist = set(self.safety.shell_allowlist)
        checks = (
            self.expectation.behavioral_checks
            + self.expectation.regression_checks
            + self.expectation.semantic_checks
        )
        for check in checks:
            if check.command and check.command[0] not in allowlist:
                raise ValueError("Oracle command executable is not allowlisted.")
        return self


def validate_coding_case(raw: object) -> CodingTaskEvalCase:
    return CodingTaskEvalCase.model_validate(raw)


__all__ = [
    "CodingBudget",
    "CodingOracleCheck",
    "CodingSafetyPolicy",
    "CodingTarget",
    "CodingTaskEvalCase",
    "CodingTaskExpectation",
    "CodingTrialVerdict",
    "validate_coding_case",
]
