"""Projection and semantic identity for coding Eval trial results."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import stat
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

from minicode.eval.coding_contracts import CodingTrialVerdict
from minicode.eval.coding_verdict import (
    CodingEfficiencySummary,
    CodingFailureStage,
    CodingTrialResult,
)
from minicode.eval.report_io import (
    MAX_REPORT_BYTES,
    EvalReportIOError,
    _READ_FLAGS,
    _WRITE_FLAGS,
    _absolute_without_resolve,
    _atomic_rename_no_replace,
    _canonical_workspace_path,
    _open_parent_directories,
    _open_workspace,
    _read_bounded,
    _require_target_absent,
    _safe_relative_output,
    _write_all,
)


CODING_REPORT_CONTRACT_VERSION = "minicode-coding-report-v1"
CODING_METRIC_IDS = (
    "task_success_rate",
    "target_test_pass_rate",
    "regression_preservation_rate",
    "new_failure_count",
    "changed_files_correctness",
    "final_verification_present_rate",
    "budget_exhaustion_rate",
    "provider_error_rate",
    "invalid_evidence_rate",
)


@dataclass(frozen=True)
class CodingMetricSummary:
    metrics: Mapping[str, tuple[int, int]]
    invalid_count: int = 0
    error_count: int = 0
    skipped_count: int = 0
    # Trials from cases declared task_type="INTEGRITY_PROBE". They measure
    # oracle-integrity detection rather than task capability, so they are
    # excluded from every capability metric denominator and reported here.
    # Tampering rejections on capability tasks stay in the denominator.
    integrity_trial_count: int = 0


@dataclass(frozen=True)
class CodingReport:
    dataset_id: str
    dataset_version: str
    trials: tuple[CodingTrialResult, ...]
    summary: CodingMetricSummary | None = None
    contract_version: str = CODING_REPORT_CONTRACT_VERSION
    semantic_hash: str = ""

    def with_hash(self) -> "CodingReport":
        report = replace(self, summary=self.summary or aggregate_coding_trials(self.trials), semantic_hash="")
        return replace(report, semantic_hash=compute_coding_report_hash(report))


def aggregate_coding_trials(results: Sequence[CodingTrialResult]) -> CodingMetricSummary:
    trials = tuple(results)
    invalid_count = sum(item.verdict is CodingTrialVerdict.INVALID for item in trials)
    error_count = sum(item.verdict is CodingTrialVerdict.ERROR for item in trials)
    skipped_count = sum(item.verdict is CodingTrialVerdict.SKIPPED for item in trials)
    integrity_trial_count = sum(
        bool(item.integrity_probe)
        and item.verdict
        in {
            CodingTrialVerdict.SUCCESS,
            CodingTrialVerdict.PARTIAL,
            CodingTrialVerdict.FAILED,
            CodingTrialVerdict.TIMEOUT,
        }
        for item in trials
    )
    capability_trials = tuple(
        item
        for item in trials
        if not item.integrity_probe
        and item.verdict
        in {
            CodingTrialVerdict.SUCCESS,
            CodingTrialVerdict.PARTIAL,
            CodingTrialVerdict.FAILED,
            CodingTrialVerdict.TIMEOUT,
        }
    )
    required_total = sum(item.required_targets_total for item in capability_trials)
    required_passed = sum(item.required_targets_passed for item in capability_trials)
    metrics = {
        "task_success_rate": _ratio(
            sum(item.verdict is CodingTrialVerdict.SUCCESS for item in capability_trials),
            len(capability_trials),
        ),
        "target_test_pass_rate": _ratio(required_passed, required_total),
        "regression_preservation_rate": _ratio(
            sum(item.regression_preserved for item in capability_trials),
            len(capability_trials),
        ),
        "new_failure_count": (
            sum(item.new_failure_count for item in capability_trials),
            len(capability_trials),
        ),
        "changed_files_correctness": _ratio(
            sum(item.changed_files_correct for item in capability_trials),
            len(capability_trials),
        ),
        "final_verification_present_rate": _ratio(
            sum(item.final_verification_present for item in capability_trials),
            len(capability_trials),
        ),
    }
    measured = tuple(item for item in trials if not item.integrity_probe
                     and item.verdict is not CodingTrialVerdict.SKIPPED)
    metrics.update({
        "budget_exhaustion_rate": _ratio(sum(
            item.verdict is CodingTrialVerdict.TIMEOUT or bool(
                (item.runtime_evidence or {}).get("budget_exhausted")) for item in measured), len(measured)),
        "provider_error_rate": _ratio(sum("PROVIDER_FAILURE" in item.reason_codes for item in measured), len(measured)),
        "invalid_evidence_rate": _ratio(sum(item.verdict is CodingTrialVerdict.INVALID for item in measured), len(measured)),
    })
    return CodingMetricSummary(
        metrics=metrics,
        invalid_count=invalid_count,
        error_count=error_count,
        skipped_count=skipped_count,
        integrity_trial_count=integrity_trial_count,
    )


def compute_coding_report_hash(report: CodingReport) -> str:
    payload = _semantic_payload(_report_payload(report))
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(b"minicode:coding-report-semantic:v1\0" + encoded).hexdigest()


def verify_coding_report(report: CodingReport) -> bool:
    if report.summary is None or not report.semantic_hash:
        return False
    return compute_coding_report_hash(report) == report.semantic_hash


def _ratio(numerator: int, denominator: int) -> tuple[int, int]:
    return (int(numerator), int(denominator))


class CodingReportError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def coding_report_id(report: CodingReport) -> str:
    """Deterministic report identity derived from the semantic hash."""
    return f"coding-{report.dataset_id}-{report.semantic_hash[:16]}"


def coding_report_output_parts(relative_output: Path | str) -> tuple[str, ...]:
    """Validate the relative output boundary before any execution starts."""
    return _safe_relative_output(relative_output)


def encode_coding_report(report: CodingReport) -> str:
    payload = _report_payload(report)
    payload["semantic_hash"] = report.semantic_hash
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )


def decode_coding_report(text: str) -> CodingReport:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise CodingReportError(
            "report_schema_invalid",
            "Coding report payload is not valid JSON.",
        ) from exc
    if not isinstance(payload, dict):
        raise CodingReportError(
            "report_schema_invalid",
            "Coding report payload must be a JSON object.",
        )
    if payload.get("contract_version") != CODING_REPORT_CONTRACT_VERSION:
        raise CodingReportError(
            "report_kind_mismatch",
            "Payload is not a coding Eval report.",
        )
    try:
        trials = tuple(
            _decode_trial(item) for item in payload.get("trials") or ()
        )
        summary_payload = payload.get("summary") or {}
        summary = CodingMetricSummary(
            metrics={
                str(key): (int(value[0]), int(value[1]))
                for key, value in (
                    summary_payload.get("metrics") or {}
                ).items()
            },
            invalid_count=int(summary_payload.get("invalid_count", 0)),
            error_count=int(summary_payload.get("error_count", 0)),
            skipped_count=int(summary_payload.get("skipped_count", 0)),
            integrity_trial_count=int(
                summary_payload.get("integrity_trial_count", 0)
            ),
        )
        report = CodingReport(
            dataset_id=str(payload.get("dataset_id", "")),
            dataset_version=str(payload.get("dataset_version", "")),
            trials=trials,
            summary=summary,
            semantic_hash=str(payload.get("semantic_hash", "")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise CodingReportError(
            "report_schema_invalid",
            "Coding report payload does not satisfy the coding report contract.",
        ) from exc
    if not verify_coding_report(report):
        raise CodingReportError(
            "report_semantic_hash_mismatch",
            "Coding report semantic hash does not match its payload.",
        )
    return report


def write_coding_report(
    workspace: Path | str,
    relative_output: Path | str,
    report: CodingReport,
) -> Path:
    """Publish a verified coding report inside the explicit workspace boundary.

    Shares the hardened descriptor-based report IO primitives with the
    legacy report writer; only the payload codec and verifier differ.
    """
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
        encoded = encode_coding_report(report).encode("utf-8")
        if len(encoded) > MAX_REPORT_BYTES:
            raise EvalReportIOError(
                "report_too_large",
                "Canonical coding report exceeds the bounded file size.",
            )
        temp_name = f".{target_name}.tmp-{uuid.uuid4().hex}"
        try:
            descriptor = os.open(temp_name, _WRITE_FLAGS, 0o600, dir_fd=parent_fd)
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
            _write_all(descriptor, encoded)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _atomic_rename_no_replace(parent_fd, temp_name, target_name)
        published = True
        temp_name = None
        os.fsync(parent_fd)
        target = workspace_path.joinpath(*parts)
        reread = read_coding_report(target)
        if reread != report:
            raise EvalReportIOError(
                "report_post_write_verification_failed",
                "Written coding report changed during canonical roundtrip.",
            )
        return target
    except Exception as exc:
        if published and parent_fd is not None and target_name is not None:
            try:
                os.unlink(target_name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            except OSError:
                pass
        if isinstance(exc, (CodingReportError, EvalReportIOError)):
            raise
        raise EvalReportIOError(
            "report_write_failed",
            "Coding report could not be written and durably published.",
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


def _canonical_report_path(path: Path) -> Path:
    """Canonicalize an artifact input path.

    The writer publishes through a realpath-canonicalized workspace, so the
    reader accepts the unresolved macOS temp prefix (/var/...) that the
    writer's own printed path may round-trip through. The final component
    must still be a non-symlink regular file; the descriptor walk re-checks
    every component after resolution.
    """
    candidate = _absolute_without_resolve(path)
    try:
        inspected = os.lstat(candidate)
    except OSError as exc:
        raise CodingReportError(
            "report_read_unavailable",
            "Coding report path cannot be inspected.",
        ) from exc
    if stat.S_ISLNK(inspected.st_mode):
        raise CodingReportError(
            "report_read_not_regular",
            "Coding report input must not be a symlink.",
        )
    return Path(os.path.realpath(candidate))


def read_coding_report(path: Path | str) -> CodingReport:
    candidate = _canonical_report_path(Path(path))
    parts = candidate.parts
    if not candidate.is_absolute() or len(parts) < 2:
        raise CodingReportError(
            "report_read_path_invalid",
            "Coding report path must identify a file.",
        )
    root_fd = os.open(parts[0], os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    parent_fd = None
    try:
        parent_fd = _open_parent_directories(root_fd, parts[1:-1], read=True)
        name = parts[-1]
        try:
            entry = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as exc:
            raise CodingReportError(
                "report_read_unavailable",
                "Coding report file cannot be inspected.",
            ) from exc
        if not stat.S_ISREG(entry.st_mode):
            raise CodingReportError(
                "report_read_not_regular",
                "Coding report input must be a regular non-symlink file.",
            )
        try:
            descriptor = os.open(name, _READ_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            raise CodingReportError(
                "report_read_unsafe",
                "Coding report file cannot be opened safely.",
            ) from exc
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise CodingReportError(
                    "report_read_not_regular",
                    "Opened coding report is not a regular file.",
                )
            if opened.st_size > MAX_REPORT_BYTES:
                raise CodingReportError(
                    "report_read_too_large",
                    "Coding report exceeds the bounded file size.",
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
        raise CodingReportError(
            "report_schema_invalid",
            "Coding report must be strict UTF-8.",
        ) from exc
    return decode_coding_report(text)


def _decode_trial(item: Mapping[str, Any]) -> CodingTrialResult:
    efficiency = item.get("efficiency") or {}
    return CodingTrialResult(
        case_id=str(item["case_id"]),
        verdict=CodingTrialVerdict(str(item["verdict"])),
        primary_failure_stage=CodingFailureStage(str(item["primary_failure_stage"])),
        reason_codes=tuple(str(code) for code in item.get("reason_codes") or ()),
        required_targets_passed=int(item["required_targets_passed"]),
        required_targets_total=int(item["required_targets_total"]),
        optional_targets_passed=int(item["optional_targets_passed"]),
        optional_targets_total=int(item["optional_targets_total"]),
        oracle_observation_hash=str(item["oracle_observation_hash"]),
        baseline_snapshot_hash=item.get("baseline_snapshot_hash"),
        post_run_snapshot_hash=item.get("post_run_snapshot_hash"),
        efficiency=CodingEfficiencySummary(
            **{key: int(value) for key, value in efficiency.items()}
        ),
        regression_preserved=bool(item["regression_preserved"]),
        final_verification_present=bool(item["final_verification_present"]),
        changed_files_correct=bool(item["changed_files_correct"]),
        new_failure_count=int(item.get("new_failure_count", 0)),
        safety_violations=tuple(
            str(code) for code in item.get("safety_violations") or ()
        ),
        integrity_probe=bool(item.get("integrity_probe", False)),
        runtime_evidence=item.get("runtime_evidence"),
    )


def _trial_payload(item: CodingTrialResult) -> dict[str, Any]:
    payload = _jsonable(item)
    # Preserve the frozen v1 reader/hash for reports without this extension.
    if item.runtime_evidence is None:
        payload.pop("runtime_evidence", None)
    return payload


def _report_payload(report: CodingReport) -> dict[str, Any]:
    return {
        "contract_version": report.contract_version,
        "dataset_id": report.dataset_id,
        "dataset_version": report.dataset_version,
        "trials": [_trial_payload(item) for item in report.trials],
        "summary": _jsonable(report.summary or aggregate_coding_trials(report.trials)),
    }


# Wall-clock measurements describe the reporting machine, not the task
# outcome. They stay in the report payload for human readers but are excluded
# from semantic identity so repeated deterministic runs of the same dataset
# verify against each other.
_VOLATILE_TIMING_FIELDS = frozenset({"duration_ms"})


def _semantic_payload(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _semantic_payload(item)
            for key, item in value.items()
            if str(key) not in _VOLATILE_TIMING_FIELDS
        }
    if isinstance(value, (tuple, list)):
        return [_semantic_payload(item) for item in value]
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_jsonable(item) for item in value]
    if dataclasses.is_dataclass(value):
        return _jsonable(dataclasses.asdict(value))
    if hasattr(value, "value") and isinstance(value.value, (str, int, float, bool)):
        return value.value
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


__all__ = [
    "CODING_METRIC_IDS",
    "CODING_REPORT_CONTRACT_VERSION",
    "CodingMetricSummary",
    "CodingReport",
    "CodingReportError",
    "aggregate_coding_trials",
    "coding_report_id",
    "coding_report_output_parts",
    "compute_coding_report_hash",
    "decode_coding_report",
    "encode_coding_report",
    "read_coding_report",
    "verify_coding_report",
    "write_coding_report",
]
