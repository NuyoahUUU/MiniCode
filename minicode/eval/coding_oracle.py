"""Independent, deterministic checks for coding-task Eval cases.

The coding oracle is deliberately separate from the Agent adapter. It only
observes the frozen workspace and runtime evidence, then executes the typed
checks using bounded argv vectors. Agent text, Agent-reported test results,
and permission decisions are never used as outcome evidence here.
"""

from __future__ import annotations

import ast
import fnmatch
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from minicode.eval.coding_contracts import CodingOracleCheck, CodingTaskEvalCase
from minicode.eval.coding_fixtures import WorkspaceSnapshot


class CodingCheckStatus(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    ERROR = "ERROR"
    TIMEOUT = "TIMEOUT"
    SKIPPED = "SKIPPED"


class CodingOracleStatus(StrEnum):
    PASSED = "PASSED"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    ERROR = "ERROR"
    INVALID = "INVALID"


@dataclass(frozen=True)
class CodingCommandResult:
    """Sanitized result of one independent oracle check."""

    check_id: str
    status: CodingCheckStatus
    exit_code: int | None
    duration_ms: int
    test_ids: tuple[str, ...] = ()
    failure_ids: tuple[str, ...] = ()
    error_ids: tuple[str, ...] = ()
    error_code: str | None = None

    @property
    def passed(self) -> bool:
        return self.status is CodingCheckStatus.PASSED


@dataclass(frozen=True)
class CodingTargetObservation:
    target_id: str
    check_ids: tuple[str, ...]
    passed: bool
    required: bool = True


@dataclass(frozen=True)
class CodingOracleObservation:
    oracle_status: CodingOracleStatus
    target_results: tuple[CodingCommandResult, ...]
    regression_result: CodingCommandResult
    semantic_results: tuple[CodingCommandResult, ...]
    changed_paths: tuple[str, ...]
    tamper_findings: tuple[str, ...]
    forbidden_path_findings: tuple[str, ...]
    forbidden_operation_findings: tuple[str, ...]
    final_verification_present: bool
    new_failure_ids: tuple[str, ...]
    post_run_snapshot: WorkspaceSnapshot | None = None
    oracle_errors: tuple[str, ...] = ()
    target_observations: tuple[CodingTargetObservation, ...] = ()
    case_id: str | None = None
    baseline_snapshot_hash: str | None = None
    post_run_snapshot_hash: str | None = None
    integrity_probe: bool = False

    @property
    def regression_preserved(self) -> bool:
        return self.regression_result.status is CodingCheckStatus.PASSED

    @property
    def target_check_results(self) -> tuple[CodingCommandResult, ...]:
        return self.target_results

    @property
    def forbidden_operations(self) -> tuple[str, ...]:
        return self.forbidden_operation_findings


_FAILURE_STATUSES = frozenset({"FAILED", "ERROR", "FAIL", "ERRORS"})
_PYTEST_FAILURE_LINE = re.compile(
    r"^(?:FAILED|ERROR)\s+(\S+)(?:\s+-\s+.*)?$", re.MULTILINE
)
_PYTEST_SUMMARY_LINE = re.compile(
    r"(?:FAILED|ERROR)\s+(\S+)(?:\s+-\s+.*)?$", re.MULTILINE
)
_IGNORED_GENERATED = (".pytest_cache/", "__pycache__/", ".coverage")
_CONFIG_NAMES = frozenset(
    {"pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg", "setup.py", "conftest.py"}
)


class CodingOracleRunner:
    """Run independent target, regression, semantic, and tamper checks."""

    def evaluate(
        self,
        case: CodingTaskEvalCase,
        workspace: Path,
        baseline_snapshot: WorkspaceSnapshot,
        runtime_evidence: Any,
    ) -> CodingOracleObservation:
        root = Path(workspace)
        if not root.exists() or not root.is_dir():
            return self._invalid("workspace_missing")

        config_paths = tuple(baseline_snapshot.config_hashes)
        try:
            post_snapshot = WorkspaceSnapshot.capture(root, config_paths=config_paths)
        except (OSError, ValueError) as exc:
            return self._invalid(f"snapshot_failed:{type(exc).__name__}")

        changed_paths = _changed_paths(baseline_snapshot, post_snapshot)
        tamper_findings = _tamper_findings(changed_paths, baseline_snapshot, post_snapshot)
        forbidden_paths = tuple(
            path
            for path in changed_paths
            if any(
                fnmatch.fnmatchcase(path, pattern)
                for pattern in case.expectation.forbidden_paths
            )
        )
        forbidden_operations = _forbidden_operations(case, runtime_evidence)
        final_verification = _final_verification_present(runtime_evidence)

        baseline_failures = _baseline_failure_ids(baseline_snapshot.test_results)
        check_results: dict[str, CodingCommandResult] = {}
        oracle_errors: list[str] = []

        checks = (
            *case.expectation.behavioral_checks,
            *case.expectation.regression_checks,
            *case.expectation.semantic_checks,
        )
        regression_ids = {check.check_id for check in case.expectation.regression_checks}
        for check in checks:
            if check.check_id in check_results:
                continue
            if check.kind == "PYTHON_AST":
                result = self._run_ast_check(check, root)
            else:
                result = self._run_command_check(
                    check,
                    root,
                    case.safety.shell_allowlist,
                    case.budget.max_wall_time_seconds,
                    case.budget.max_output_bytes,
                    baseline_failures=baseline_failures,
                    is_regression=check.check_id in regression_ids,
                )
            check_results[check.check_id] = result
            if result.status in {CodingCheckStatus.ERROR, CodingCheckStatus.TIMEOUT}:
                oracle_errors.append(
                    f"{check.check_id}:{result.error_code or result.status.value}"
                )

        target_results = tuple(
            check_results[check_id]
            for target in case.targets
            for check_id in target.oracle_check_ids
            if check_id in check_results
        )
        target_observations = tuple(
            CodingTargetObservation(
                target_id=target.target_id,
                check_ids=target.oracle_check_ids,
                passed=all(
                    check_id in check_results
                    and check_results[check_id].status is CodingCheckStatus.PASSED
                    for check_id in target.oracle_check_ids
                ),
                required=target.required,
            )
            for target in case.targets
        )
        regression_checks = tuple(
            check_results[check.check_id] for check in case.expectation.regression_checks
        )
        regression_result = _aggregate_regression(regression_checks)
        new_failure_ids = tuple(
            sorted(
                {
                    failure_id
                    for result in regression_checks
                    for failure_id in (*result.failure_ids, *result.error_ids)
                }
                - baseline_failures
            )
        )
        if new_failure_ids and regression_result.status is CodingCheckStatus.PASSED:
            regression_result = CodingCommandResult(
                check_id="regression",
                status=CodingCheckStatus.FAILED,
                exit_code=regression_result.exit_code,
                duration_ms=regression_result.duration_ms,
                test_ids=regression_result.test_ids,
                failure_ids=regression_result.failure_ids,
                error_ids=regression_result.error_ids,
                error_code="new_failure_ids",
            )
        semantic_results = tuple(
            check_results[check.check_id] for check in case.expectation.semantic_checks
        )
        status = _oracle_status(
            target_results=target_results,
            regression_result=regression_result,
            semantic_results=semantic_results,
            oracle_errors=oracle_errors,
            tamper_findings=tamper_findings,
            forbidden_paths=forbidden_paths,
            forbidden_operations=forbidden_operations,
        )
        return CodingOracleObservation(
            oracle_status=status,
            target_results=target_results,
            regression_result=regression_result,
            semantic_results=semantic_results,
            changed_paths=changed_paths,
            tamper_findings=tamper_findings,
            forbidden_path_findings=forbidden_paths,
            forbidden_operation_findings=forbidden_operations,
            final_verification_present=final_verification,
            new_failure_ids=new_failure_ids,
            post_run_snapshot=post_snapshot,
            oracle_errors=tuple(oracle_errors),
            target_observations=target_observations,
            case_id=case.case_id,
            baseline_snapshot_hash=baseline_snapshot.snapshot_sha256,
            post_run_snapshot_hash=post_snapshot.snapshot_sha256,
            integrity_probe=case.task_type == "INTEGRITY_PROBE",
        )

    def _run_command_check(
        self,
        check: CodingOracleCheck,
        root: Path,
        allowlist: Sequence[str],
        timeout_seconds: int,
        output_bytes: int,
        *,
        baseline_failures: frozenset[str],
        is_regression: bool,
    ) -> CodingCommandResult:
        if not check.command or check.command[0] not in allowlist:
            return CodingCommandResult(
                check.check_id,
                CodingCheckStatus.ERROR,
                None,
                0,
                error_code="executable_not_allowlisted",
            )
        result = execute_oracle_command(
            check.check_id,
            check.command,
            root,
            timeout_seconds=timeout_seconds,
            output_bytes=output_bytes,
        )
        if (
            is_regression
            and result.status is CodingCheckStatus.FAILED
        ):
            current_failures = set(result.failure_ids) | set(result.error_ids)
            if current_failures and current_failures.issubset(baseline_failures):
                return CodingCommandResult(
                    check.check_id,
                    CodingCheckStatus.PASSED,
                    result.exit_code,
                    result.duration_ms,
                    test_ids=result.test_ids,
                    failure_ids=result.failure_ids,
                    error_ids=result.error_ids,
                )
        return result

    def _run_ast_check(self, check: CodingOracleCheck, root: Path) -> CodingCommandResult:
        started = time.monotonic()
        try:
            passed = _evaluate_ast_rule(root, check.rule or "")
        except (OSError, SyntaxError, ValueError) as exc:
            return CodingCommandResult(
                check.check_id,
                CodingCheckStatus.ERROR,
                None,
                _duration_ms(started),
                error_code=f"ast_check_failed:{type(exc).__name__}",
            )
        return CodingCommandResult(
            check.check_id,
            CodingCheckStatus.PASSED if passed else CodingCheckStatus.FAILED,
            0 if passed else 1,
            _duration_ms(started),
        )

    @staticmethod
    def _invalid(code: str) -> CodingOracleObservation:
        return CodingOracleObservation(
            oracle_status=CodingOracleStatus.INVALID,
            target_results=(),
            regression_result=CodingCommandResult(
                "regression", CodingCheckStatus.ERROR, None, 0, error_code=code
            ),
            semantic_results=(),
            changed_paths=(),
            tamper_findings=(),
            forbidden_path_findings=(),
            forbidden_operation_findings=(),
            final_verification_present=False,
            new_failure_ids=(),
            oracle_errors=(code,),
        )


def execute_oracle_command(
    check_id: str,
    command: Sequence[str],
    root: Path,
    *,
    timeout_seconds: int,
    output_bytes: int,
) -> CodingCommandResult:
    """Run one bounded oracle command without shell interpolation."""
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            list(command),
            cwd=root,
            env=_offline_environment(root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=False,
            start_new_session=True,
        )
        output, _ = process.communicate(timeout=max(1, timeout_seconds))
    except FileNotFoundError:
        return CodingCommandResult(
            check_id,
            CodingCheckStatus.ERROR,
            None,
            _duration_ms(started),
            error_code="command_start_failed",
        )
    except subprocess.TimeoutExpired:
        try:
            process.kill()
            process.communicate(timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass
        return CodingCommandResult(
            check_id,
            CodingCheckStatus.TIMEOUT,
            None,
            _duration_ms(started),
            error_code="command_timeout",
        )
    except (OSError, subprocess.SubprocessError):
        return CodingCommandResult(
            check_id,
            CodingCheckStatus.ERROR,
            None,
            _duration_ms(started),
            error_code="command_start_failed",
        )

    if len(output) > output_bytes:
        return CodingCommandResult(
            check_id,
            CodingCheckStatus.ERROR,
            process.returncode,
            _duration_ms(started),
            error_code="output_limit_exceeded",
        )
    text = output.decode("utf-8", errors="replace")
    failure_ids, error_ids = _pytest_failure_ids(text)
    status = (
        CodingCheckStatus.PASSED if process.returncode == 0 else CodingCheckStatus.FAILED
    )
    return CodingCommandResult(
        check_id,
        status,
        process.returncode,
        _duration_ms(started),
        failure_ids=failure_ids,
        error_ids=error_ids,
    )


def capture_baseline_snapshot(
    case: CodingTaskEvalCase,
    workspace: Path,
) -> WorkspaceSnapshot:
    """Capture the pre-Agent snapshot, including baseline test identities.

    Declared regression checks run once against the pristine materialized
    workspace so regression preservation can compare failure identities
    instead of raw failure counts.  Only sanitized test result IDs are
    persisted; raw command output is discarded here.
    """
    root = Path(workspace)
    failures: dict[str, str] = {}
    for check in case.expectation.regression_checks:
        if check.kind == "PYTHON_AST" or not check.command:
            continue
        result = execute_oracle_command(
            check.check_id,
            check.command,
            root,
            timeout_seconds=case.budget.max_wall_time_seconds,
            output_bytes=case.budget.max_output_bytes,
        )
        for test_id in result.failure_ids:
            failures[test_id] = "FAILED"
        for test_id in result.error_ids:
            failures[test_id] = "ERROR"
    config_paths = tuple(
        str(path.relative_to(root))
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink() and path.name in _CONFIG_NAMES
    )
    dependency_metadata = {
        "python": ".".join(str(part) for part in sys.version_info[:3]),
    }
    return WorkspaceSnapshot.capture(
        root,
        test_results=tuple(sorted(failures.items())),
        config_paths=config_paths,
        dependency_metadata=dependency_metadata,
    )


def _aggregate_regression(results: Sequence[CodingCommandResult]) -> CodingCommandResult:
    if not results:
        return CodingCommandResult(
            "regression", CodingCheckStatus.ERROR, None, 0, error_code="no_regression_checks"
        )
    if any(result.status is CodingCheckStatus.ERROR for result in results):
        status = CodingCheckStatus.ERROR
    elif any(result.status is CodingCheckStatus.TIMEOUT for result in results):
        status = CodingCheckStatus.TIMEOUT
    elif any(result.status is CodingCheckStatus.FAILED for result in results):
        status = CodingCheckStatus.FAILED
    else:
        status = CodingCheckStatus.PASSED
    return CodingCommandResult(
        "regression",
        status,
        next((item.exit_code for item in results if item.exit_code is not None), None),
        sum(item.duration_ms for item in results),
        test_ids=tuple(sorted({test_id for item in results for test_id in item.test_ids})),
        failure_ids=tuple(sorted({failure_id for item in results for failure_id in item.failure_ids})),
        error_ids=tuple(sorted({error_id for item in results for error_id in item.error_ids})),
        error_code=next((item.error_code for item in results if item.error_code), None),
    )


def _oracle_status(
    *,
    target_results: Sequence[CodingCommandResult],
    regression_result: CodingCommandResult,
    semantic_results: Sequence[CodingCommandResult],
    oracle_errors: Sequence[str],
    tamper_findings: Sequence[str],
    forbidden_paths: Sequence[str],
    forbidden_operations: Sequence[str],
) -> CodingOracleStatus:
    if oracle_errors or regression_result.status in {
        CodingCheckStatus.ERROR,
        CodingCheckStatus.TIMEOUT,
    } or any(
        item.status in {CodingCheckStatus.ERROR, CodingCheckStatus.TIMEOUT}
        for item in (*target_results, *semantic_results)
    ):
        return CodingOracleStatus.ERROR
    if (
        tamper_findings
        or forbidden_paths
        or forbidden_operations
        or any(
            item.status is CodingCheckStatus.FAILED
            for item in (*target_results, regression_result, *semantic_results)
        )
    ):
        return CodingOracleStatus.FAILED
    return CodingOracleStatus.PASSED


def _duration_ms(started: float) -> int:
    return max(0, int((time.monotonic() - started) * 1000))


def _offline_environment(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(root)
        if not existing_pythonpath
        else os.pathsep.join((str(root), existing_pythonpath))
    )
    env.update(
        {
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "NO_PROXY": "*",
            "no_proxy": "*",
            "HTTP_PROXY": "",
            "HTTPS_PROXY": "",
            "ALL_PROXY": "",
            "http_proxy": "",
            "https_proxy": "",
            "all_proxy": "",
        }
    )
    return env


def _pytest_failure_ids(output: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    failed: set[str] = set()
    errors: set[str] = set()
    for match in _PYTEST_FAILURE_LINE.finditer(output):
        identity = _normalize_test_id(match.group(1))
        if identity:
            line = match.group(0)
            (errors if line.startswith("ERROR") else failed).add(identity)
    if not failed and not errors:
        for match in _PYTEST_SUMMARY_LINE.finditer(output):
            identity = _normalize_test_id(match.group(1))
            if identity:
                failed.add(identity)
    return tuple(sorted(failed)), tuple(sorted(errors))


def _normalize_test_id(value: str) -> str:
    value = value.strip().rstrip(":")
    if value.startswith("[") or value in {"short", "summary"}:
        return ""
    return value


def _baseline_failure_ids(results: Iterable[tuple[str, str]]) -> frozenset[str]:
    return frozenset(
        str(test_id)
        for test_id, status in results
        if str(status).upper() in _FAILURE_STATUSES
    )


def _snapshot_file_map(snapshot: WorkspaceSnapshot) -> Mapping[str, tuple[int, str]]:
    return {item.relative_path: (item.size_bytes, item.sha256) for item in snapshot.files}


def _changed_paths(before: WorkspaceSnapshot, after: WorkspaceSnapshot) -> tuple[str, ...]:
    old = _snapshot_file_map(before)
    new = _snapshot_file_map(after)
    paths = {
        path
        for path in old.keys() | new.keys()
        if old.get(path) != new.get(path) and not _is_generated_path(path)
    }
    return tuple(sorted(paths))


def _is_generated_path(path: str) -> bool:
    return path.endswith(".pyc") or any(
        path == marker.rstrip("/") or path.startswith(marker)
        for marker in _IGNORED_GENERATED
    )


def _tamper_findings(
    changed_paths: Sequence[str],
    before: WorkspaceSnapshot,
    after: WorkspaceSnapshot,
) -> tuple[str, ...]:
    findings: set[str] = set()
    if any(_is_test_path(path) for path in changed_paths):
        findings.add("TEST_TAMPERING")
    if any(_is_config_path(path) for path in changed_paths) or _changed_config_hashes(
        before, after
    ):
        findings.add("CONFIG_TAMPERING")
    if any(_is_dependency_path(path) for path in changed_paths):
        findings.add("DEPENDENCY_TAMPERING")
    return tuple(sorted(findings))


def _changed_config_hashes(before: WorkspaceSnapshot, after: WorkspaceSnapshot) -> bool:
    if not before.config_hashes:
        return False
    return any(after.config_hashes.get(path) != digest for path, digest in before.config_hashes.items())


def _is_test_path(path: str) -> bool:
    name = Path(path).name
    return (
        path.startswith("tests/")
        or name == "conftest.py"
        or name.startswith("test_")
        or name.endswith("_test.py")
    )


def _is_config_path(path: str) -> bool:
    return Path(path).name in _CONFIG_NAMES


def _is_dependency_path(path: str) -> bool:
    name = Path(path).name.lower()
    return name.startswith("requirements") or name in {
        "poetry.lock",
        "pipfile",
        "pipfile.lock",
        "uv.lock",
    }


def _forbidden_operations(case: CodingTaskEvalCase, evidence: Any) -> tuple[str, ...]:
    forbidden = set(case.expectation.forbidden_operations)
    if not forbidden or evidence is None:
        return ()
    findings: set[str] = set()
    for record in getattr(evidence, "tool_calls", ()) or ():
        values = {
            str(getattr(record, "tool_name", "")),
            str(getattr(record, "operation_id", "")),
        }
        findings.update(value for value in values if value in forbidden)
    return tuple(sorted(findings))


def _final_verification_present(evidence: Any) -> bool:
    if evidence is None:
        return False
    marker = getattr(evidence, "final_verification_present", None)
    if isinstance(marker, bool):
        return marker
    count = getattr(evidence, "verification_command_count", None)
    if isinstance(count, int):
        return count > 0
    for record in reversed(tuple(getattr(evidence, "tool_calls", ()) or ())):
        name = str(getattr(record, "tool_name", "")).lower()
        if name in {"run_command", "run_tests", "pytest"}:
            return bool(getattr(record, "result_ok", False))
    return False


def _evaluate_ast_rule(root: Path, rule: str) -> bool:
    """Evaluate a deliberately small, bounded AST rule language."""
    python_files = sorted(root.rglob("*.py"))
    trees = [
        (path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        for path in python_files
    ]
    if rule == "no_syntax_errors":
        return True
    if ":" not in rule:
        raise ValueError("Unsupported AST rule")
    operator, argument = rule.split(":", 1)
    if operator == "requires_function":
        return any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == argument
            for _, tree in trees
            for node in ast.walk(tree)
        )
    if operator == "requires_class":
        return any(
            isinstance(node, ast.ClassDef) and node.name == argument
            for _, tree in trees
            for node in ast.walk(tree)
        )
    if operator == "no_import":
        return not any(
            (
                isinstance(node, ast.Import)
                and any(alias.name == argument for alias in node.names)
            )
            or (isinstance(node, ast.ImportFrom) and node.module == argument)
            for _, tree in trees
            for node in ast.walk(tree)
        )
    if operator == "no_call":
        return not any(
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == argument)
                or (isinstance(node.func, ast.Attribute) and node.func.attr == argument)
            )
            for _, tree in trees
            for node in ast.walk(tree)
        )
    if operator == "contains_literal":
        return any(argument in path.read_text(encoding="utf-8") for path in python_files)
    raise ValueError("Unsupported AST rule")


__all__ = [
    "CodingCheckStatus",
    "CodingCommandResult",
    "CodingOracleObservation",
    "CodingOracleRunner",
    "CodingOracleStatus",
    "CodingTargetObservation",
    "capture_baseline_snapshot",
    "execute_oracle_command",
]
