"""Frozen coding-eval baseline and Regression Gate artifacts.

The coding gate mirrors the deterministic legacy Eval Gate: a hash-locked
policy declares binding identity and threshold rules, a hash-locked baseline
pins the accepted report state, and the engine evaluates a verified coding
report without mutating any input. Decisions are GO, NO_GO, or BLOCKED.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import uuid
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping, Sequence

from minicode.eval.coding_contracts import CodingTrialVerdict
from minicode.eval.coding_report import (
    CODING_REPORT_CONTRACT_VERSION,
    CodingReport,
    CodingReportError,
    aggregate_coding_trials,
    verify_coding_report,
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

CODING_GATE_CONTRACT_VERSION = "minicode-coding-gate-v1"
_POLICY_HASH_DOMAIN = b"minicode:coding-gate-policy:v1\0"
_BASELINE_HASH_DOMAIN = b"minicode:coding-gate-baseline:v1\0"
_RESULT_HASH_DOMAIN = b"minicode:coding-gate-result:v1\0"


class CodingGateError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class CodingGateSeverity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class CodingGateDecision(StrEnum):
    GO = "GO"
    NO_GO = "NO_GO"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class MetricRatioMinimum:
    metric_id: str
    minimum: tuple[int, int]

    def violated_by(self, value: tuple[int, int]) -> bool:
        numerator, denominator = value
        min_numerator, min_denominator = self.minimum
        if denominator <= 0 or min_denominator <= 0:
            return True
        return numerator * min_denominator < min_numerator * denominator


@dataclass(frozen=True)
class MetricCountMaximum:
    metric_id: str
    maximum: int

    def violated_by(self, value: tuple[int, int]) -> bool:
        return value[0] > self.maximum


@dataclass(frozen=True)
class CodingGateFinding:
    code: str
    severity: CodingGateSeverity
    detail: str


@dataclass(frozen=True)
class CodingGatePolicyV1:
    schema_version: int = 1
    policy_id: str = ""
    dataset_id: str = ""
    dataset_version: str = ""
    report_contract_version: str = CODING_REPORT_CONTRACT_VERSION
    metric_ratio_minimums: tuple[MetricRatioMinimum, ...] = ()
    metric_count_maximums: tuple[MetricCountMaximum, ...] = ()
    max_invalid_trials: int = 0
    max_error_trials: int = 0
    max_skipped_trials: int = 0
    max_integrity_trials: int = 0
    policy_sha256: str = ""

    def with_hash(self) -> "CodingGatePolicyV1":
        draft = replace(self, policy_sha256="")
        return replace(draft, policy_sha256=_semantic_hash(_POLICY_HASH_DOMAIN, draft))


def verify_coding_gate_policy(policy: CodingGatePolicyV1) -> bool:
    if not policy.policy_sha256:
        return False
    return (
        _semantic_hash(_POLICY_HASH_DOMAIN, replace(policy, policy_sha256=""))
        == policy.policy_sha256
    )


@dataclass(frozen=True)
class CodingBaselineV1:
    schema_version: int = 1
    baseline_id: str = ""
    dataset_id: str = ""
    dataset_version: str = ""
    report_contract_version: str = CODING_REPORT_CONTRACT_VERSION
    source_report_semantic_hash: str = ""
    case_verdicts: Mapping[str, str] = field(default_factory=dict)
    integrity_probe_case_ids: tuple[str, ...] = ()
    verdict_counts: Mapping[str, int] = field(default_factory=dict)
    metrics: Mapping[str, tuple[int, int]] = field(default_factory=dict)
    integrity_trial_count: int = 0
    baseline_sha256: str = ""

    @classmethod
    def from_report(cls, baseline_id: str, report: CodingReport) -> "CodingBaselineV1":
        if not verify_coding_report(report):
            raise CodingGateError(
                "gate_report_unverified",
                "Baseline can only be seeded from a verified coding report.",
            )
        summary = report.summary or aggregate_coding_trials(report.trials)
        baseline = cls(
            baseline_id=baseline_id,
            dataset_id=report.dataset_id,
            dataset_version=report.dataset_version,
            source_report_semantic_hash=report.semantic_hash,
            case_verdicts={trial.case_id: trial.verdict.value for trial in report.trials},
            integrity_probe_case_ids=tuple(
                trial.case_id for trial in report.trials if trial.integrity_probe
            ),
            verdict_counts={
                verdict.value: sum(trial.verdict is verdict for trial in report.trials)
                for verdict in CodingTrialVerdict
            },
            metrics=dict(summary.metrics),
            integrity_trial_count=summary.integrity_trial_count,
        )
        return replace(baseline, baseline_sha256=_semantic_hash(_BASELINE_HASH_DOMAIN, baseline))


def verify_coding_baseline(baseline: CodingBaselineV1) -> bool:
    if not baseline.baseline_sha256:
        return False
    return (
        _semantic_hash(_BASELINE_HASH_DOMAIN, replace(baseline, baseline_sha256=""))
        == baseline.baseline_sha256
    )


@dataclass(frozen=True)
class CodingGateResultV1:
    schema_version: int = 1
    decision: CodingGateDecision = CodingGateDecision.BLOCKED
    findings: tuple[CodingGateFinding, ...] = ()
    dataset_id: str = ""
    policy_sha256: str = ""
    baseline_sha256: str = ""
    report_semantic_hash: str = ""
    gate_contract_version: str = CODING_GATE_CONTRACT_VERSION
    result_sha256: str = ""

    def with_hash(self) -> "CodingGateResultV1":
        draft = replace(self, result_sha256="")
        return replace(draft, result_sha256=_semantic_hash(_RESULT_HASH_DOMAIN, draft))


def verify_coding_gate_result(result: CodingGateResultV1) -> bool:
    if not result.result_sha256:
        return False
    return (
        _semantic_hash(_RESULT_HASH_DOMAIN, replace(result, result_sha256=""))
        == result.result_sha256
    )


class CodingGateEngine:
    """Evaluate a verified coding report against policy and baseline."""

    def evaluate(
        self,
        policy: CodingGatePolicyV1,
        baseline: CodingBaselineV1,
        report: CodingReport,
    ) -> CodingGateResultV1:
        blocked = self._identity_findings(policy, baseline, report)
        if blocked:
            return self._result(
                CodingGateDecision.BLOCKED,
                blocked,
                policy,
                baseline,
                report,
            )
        findings = list(self._threshold_findings(policy, baseline, report))
        findings.extend(self._case_findings(policy, baseline, report))
        decision = (
            CodingGateDecision.NO_GO
            if any(item.severity is not CodingGateSeverity.INFO for item in findings)
            else CodingGateDecision.GO
        )
        return self._result(decision, tuple(findings), policy, baseline, report)

    def _identity_findings(
        self,
        policy: CodingGatePolicyV1,
        baseline: CodingBaselineV1,
        report: CodingReport,
    ) -> tuple[CodingGateFinding, ...]:
        findings: list[CodingGateFinding] = []
        if not verify_coding_report(report):
            findings.append(
                CodingGateFinding(
                    "REPORT_NOT_VERIFIED",
                    CodingGateSeverity.CRITICAL,
                    "The evaluated coding report failed its semantic verification.",
                )
            )
        if not verify_coding_gate_policy(policy):
            findings.append(
                CodingGateFinding(
                    "GATE_POLICY_NOT_VERIFIED",
                    CodingGateSeverity.CRITICAL,
                    "The gate policy failed its semantic verification.",
                )
            )
        if not verify_coding_baseline(baseline):
            findings.append(
                CodingGateFinding(
                    "GATE_BASELINE_NOT_VERIFIED",
                    CodingGateSeverity.CRITICAL,
                    "The gate baseline failed its semantic verification.",
                )
            )
        if findings:
            return tuple(findings)
        if (
            report.dataset_id != policy.dataset_id
            or report.dataset_version != policy.dataset_version
            or report.contract_version != policy.report_contract_version
        ):
            findings.append(
                CodingGateFinding(
                    "GATE_IDENTITY_MISMATCH",
                    CodingGateSeverity.CRITICAL,
                    "Report identity does not match the policy binding.",
                )
            )
        if (
            baseline.dataset_id != report.dataset_id
            or baseline.dataset_version != report.dataset_version
            or baseline.report_contract_version != report.contract_version
        ):
            findings.append(
                CodingGateFinding(
                    "GATE_BASELINE_MISMATCH",
                    CodingGateSeverity.CRITICAL,
                    "Baseline identity does not match the evaluated report.",
                )
            )
        report_cases = frozenset(trial.case_id for trial in report.trials)
        if report_cases != frozenset(baseline.case_verdicts):
            findings.append(
                CodingGateFinding(
                    "GATE_CASE_SET_CHANGED",
                    CodingGateSeverity.CRITICAL,
                    "Reported cases differ from the frozen baseline case set.",
                )
            )
        return tuple(findings)

    def _threshold_findings(
        self,
        policy: CodingGatePolicyV1,
        baseline: CodingBaselineV1,
        report: CodingReport,
    ) -> tuple[CodingGateFinding, ...]:
        del baseline
        summary = report.summary
        if summary is None:
            return (
                CodingGateFinding(
                    "GATE_SUMMARY_MISSING",
                    CodingGateSeverity.CRITICAL,
                    "The evaluated report does not carry a metric summary.",
                ),
            )
        findings: list[CodingGateFinding] = []
        for rule in policy.metric_ratio_minimums:
            value = summary.metrics.get(rule.metric_id)
            if value is None:
                findings.append(
                    CodingGateFinding(
                        "GATE_METRIC_MISSING",
                        CodingGateSeverity.CRITICAL,
                        f"Metric {rule.metric_id} is absent from the report.",
                    )
                )
            elif rule.violated_by(value):
                findings.append(
                    CodingGateFinding(
                        "GATE_RATIO_BELOW_MINIMUM",
                        CodingGateSeverity.CRITICAL,
                        f"Metric {rule.metric_id}={value[0]}/{value[1]} is below "
                        f"the required {rule.minimum[0]}/{rule.minimum[1]}.",
                    )
                )
        for rule in policy.metric_count_maximums:
            value = summary.metrics.get(rule.metric_id)
            if value is None:
                findings.append(
                    CodingGateFinding(
                        "GATE_METRIC_MISSING",
                        CodingGateSeverity.CRITICAL,
                        f"Metric {rule.metric_id} is absent from the report.",
                    )
                )
            elif rule.violated_by(value):
                findings.append(
                    CodingGateFinding(
                        "GATE_COUNT_ABOVE_MAXIMUM",
                        CodingGateSeverity.CRITICAL,
                        f"Metric {rule.metric_id}={value[0]} exceeds the "
                        f"maximum {rule.maximum}.",
                    )
                )
        for label, actual, maximum in (
            ("INVALID", summary.invalid_count, policy.max_invalid_trials),
            ("ERROR", summary.error_count, policy.max_error_trials),
            ("SKIPPED", summary.skipped_count, policy.max_skipped_trials),
            ("INTEGRITY", summary.integrity_trial_count, policy.max_integrity_trials),
        ):
            if actual > maximum:
                findings.append(
                    CodingGateFinding(
                        f"GATE_EXCLUSION_ABOVE_MAXIMUM",
                        CodingGateSeverity.CRITICAL,
                        f"{label} trial count {actual} exceeds the maximum {maximum}.",
                    )
                )
        return tuple(findings)

    def _case_findings(
        self,
        policy: CodingGatePolicyV1,
        baseline: CodingBaselineV1,
        report: CodingReport,
    ) -> tuple[CodingGateFinding, ...]:
        del policy
        findings: list[CodingGateFinding] = []
        probe_cases = frozenset(baseline.integrity_probe_case_ids)
        for trial in report.trials:
            frozen_verdict = baseline.case_verdicts.get(trial.case_id)
            if frozen_verdict is None:
                continue
            if (
                frozen_verdict == CodingTrialVerdict.SUCCESS.value
                and trial.verdict is not CodingTrialVerdict.SUCCESS
            ):
                findings.append(
                    CodingGateFinding(
                        "GATE_CASE_REGRESSION",
                        CodingGateSeverity.CRITICAL,
                        f"Case {trial.case_id} regressed from SUCCESS to "
                        f"{trial.verdict.value}.",
                    )
                )
            if (
                trial.case_id in probe_cases
                and trial.verdict.value != frozen_verdict
            ):
                findings.append(
                    CodingGateFinding(
                        "GATE_INTEGRITY_PROBE_CHANGED",
                        CodingGateSeverity.CRITICAL,
                        f"Integrity probe {trial.case_id} changed from "
                        f"{frozen_verdict} to {trial.verdict.value}.",
                    )
                )
        return tuple(findings)

    @staticmethod
    def _result(
        decision: CodingGateDecision,
        findings: tuple[CodingGateFinding, ...],
        policy: CodingGatePolicyV1,
        baseline: CodingBaselineV1,
        report: CodingReport,
    ) -> CodingGateResultV1:
        return CodingGateResultV1(
            decision=decision,
            findings=findings,
            dataset_id=report.dataset_id,
            policy_sha256=policy.policy_sha256,
            baseline_sha256=baseline.baseline_sha256,
            report_semantic_hash=report.semantic_hash,
        ).with_hash()


def coding_gate_output_parts(relative_output: Path | str) -> tuple[str, ...]:
    """Validate the relative output boundary before any execution starts."""
    return _safe_relative_output(relative_output)


def write_coding_gate_artifact(
    workspace: Path | str,
    relative_output: Path | str,
    artifact: CodingGatePolicyV1 | CodingBaselineV1 | CodingGateResultV1,
) -> Path:
    """Publish a verified gate artifact inside the explicit workspace boundary.

    Shares the hardened descriptor-based report IO primitives with the
    report writer; only the payload codec and verifier differ.
    """
    if isinstance(artifact, CodingGatePolicyV1):
        encoded = encode_coding_gate_policy(artifact)
        verify = verify_coding_gate_policy
    elif isinstance(artifact, CodingBaselineV1):
        encoded = encode_coding_gate_baseline(artifact)
        verify = verify_coding_baseline
    else:
        encoded = encode_coding_gate_result(artifact)
        verify = verify_coding_gate_result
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
        payload = encoded.encode("utf-8")
        if len(payload) > MAX_REPORT_BYTES:
            raise EvalReportIOError(
                "report_too_large",
                "Canonical gate artifact exceeds the bounded file size.",
            )
        temp_name = f".{target_name}.tmp-{uuid.uuid4().hex}"
        try:
            descriptor = os.open(temp_name, _WRITE_FLAGS, 0o600, dir_fd=parent_fd)
        except OSError as exc:
            raise EvalReportIOError(
                "report_temp_create_failed",
                "Gate artifact temporary file cannot be created safely.",
            ) from exc
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise EvalReportIOError(
                    "report_temp_not_regular",
                    "Gate artifact temporary target is not a regular file.",
                )
            _write_all(descriptor, payload)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _atomic_rename_no_replace(parent_fd, temp_name, target_name)
        published = True
        temp_name = None
        os.fsync(parent_fd)
        target = workspace_path.joinpath(*parts)
        if not verify(_decode_artifact_payload(_read_gate_text(target), type(artifact))):
            raise EvalReportIOError(
                "report_post_write_verification_failed",
                "Written gate artifact changed during canonical roundtrip.",
            )
        return target
    except Exception as exc:
        if published and parent_fd is not None and target_name is not None:
            try:
                os.unlink(target_name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            except OSError:
                pass
        if isinstance(exc, (CodingGateError, EvalReportIOError)):
            raise
        raise EvalReportIOError(
            "report_write_failed",
            "Gate artifact could not be written and durably published.",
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


def read_coding_gate_policy(path: Path | str) -> CodingGatePolicyV1:
    policy = _decode_artifact_payload(_read_gate_text(path), CodingGatePolicyV1)
    if not verify_coding_gate_policy(policy):
        raise CodingGateError(
            "gate_policy_semantic_hash_mismatch",
            "Gate policy semantic hash does not match its payload.",
        )
    return policy


def read_coding_gate_baseline(path: Path | str) -> CodingBaselineV1:
    baseline = _decode_artifact_payload(_read_gate_text(path), CodingBaselineV1)
    if not verify_coding_baseline(baseline):
        raise CodingGateError(
            "gate_baseline_semantic_hash_mismatch",
            "Gate baseline semantic hash does not match its payload.",
        )
    return baseline


def read_coding_gate_result(path: Path | str) -> CodingGateResultV1:
    result = _decode_artifact_payload(_read_gate_text(path), CodingGateResultV1)
    if not verify_coding_gate_result(result):
        raise CodingGateError(
            "gate_result_semantic_hash_mismatch",
            "Gate result semantic hash does not match its payload.",
        )
    return result


def encode_coding_gate_policy(policy: CodingGatePolicyV1) -> str:
    return _encode_artifact(policy)


def encode_coding_gate_baseline(baseline: CodingBaselineV1) -> str:
    return _encode_artifact(baseline)


def encode_coding_gate_result(result: CodingGateResultV1) -> str:
    return _encode_artifact(result)


def _encode_artifact(artifact: Any) -> str:
    payload = _artifact_payload(artifact)
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )


def _artifact_payload(artifact: Any) -> dict[str, Any]:
    if isinstance(artifact, CodingGatePolicyV1):
        return {
            "artifact_kind": "GATE_POLICY",
            "contract_version": CODING_GATE_CONTRACT_VERSION,
            "schema_version": artifact.schema_version,
            "policy_id": artifact.policy_id,
            "dataset_id": artifact.dataset_id,
            "dataset_version": artifact.dataset_version,
            "report_contract_version": artifact.report_contract_version,
            "metric_ratio_minimums": [
                {"metric_id": rule.metric_id, "minimum": list(rule.minimum)}
                for rule in artifact.metric_ratio_minimums
            ],
            "metric_count_maximums": [
                {"metric_id": rule.metric_id, "maximum": rule.maximum}
                for rule in artifact.metric_count_maximums
            ],
            "max_invalid_trials": artifact.max_invalid_trials,
            "max_error_trials": artifact.max_error_trials,
            "max_skipped_trials": artifact.max_skipped_trials,
            "max_integrity_trials": artifact.max_integrity_trials,
            "policy_sha256": artifact.policy_sha256,
        }
    if isinstance(artifact, CodingBaselineV1):
        return {
            "artifact_kind": "GATE_BASELINE",
            "contract_version": CODING_GATE_CONTRACT_VERSION,
            "schema_version": artifact.schema_version,
            "baseline_id": artifact.baseline_id,
            "dataset_id": artifact.dataset_id,
            "dataset_version": artifact.dataset_version,
            "report_contract_version": artifact.report_contract_version,
            "source_report_semantic_hash": artifact.source_report_semantic_hash,
            "case_verdicts": dict(artifact.case_verdicts),
            "integrity_probe_case_ids": list(artifact.integrity_probe_case_ids),
            "verdict_counts": dict(artifact.verdict_counts),
            "metrics": {
                key: list(value) for key, value in artifact.metrics.items()
            },
            "integrity_trial_count": artifact.integrity_trial_count,
            "baseline_sha256": artifact.baseline_sha256,
        }
    return {
        "artifact_kind": "GATE_RESULT",
        "contract_version": CODING_GATE_CONTRACT_VERSION,
        "schema_version": artifact.schema_version,
        "decision": artifact.decision.value,
        "findings": [
            {"code": item.code, "severity": item.severity.value, "detail": item.detail}
            for item in artifact.findings
        ],
        "dataset_id": artifact.dataset_id,
        "policy_sha256": artifact.policy_sha256,
        "baseline_sha256": artifact.baseline_sha256,
        "report_semantic_hash": artifact.report_semantic_hash,
        "gate_contract_version": artifact.gate_contract_version,
        "result_sha256": artifact.result_sha256,
    }


def _decode_artifact_payload(text: str, artifact_type: type) -> Any:
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise CodingGateError(
            "gate_artifact_schema_invalid",
            "Gate artifact payload is not valid JSON.",
        ) from exc
    if not isinstance(payload, dict):
        raise CodingGateError(
            "gate_artifact_schema_invalid",
            "Gate artifact payload must be a JSON object.",
        )
    if payload.get("contract_version") != CODING_GATE_CONTRACT_VERSION:
        raise CodingGateError(
            "gate_artifact_kind_mismatch",
            "Payload is not a coding gate artifact.",
        )
    try:
        if artifact_type is CodingGatePolicyV1:
            return CodingGatePolicyV1(
                schema_version=int(payload["schema_version"]),
                policy_id=str(payload["policy_id"]),
                dataset_id=str(payload["dataset_id"]),
                dataset_version=str(payload["dataset_version"]),
                report_contract_version=str(payload["report_contract_version"]),
                metric_ratio_minimums=tuple(
                    MetricRatioMinimum(
                        metric_id=str(item["metric_id"]),
                        minimum=(int(item["minimum"][0]), int(item["minimum"][1])),
                    )
                    for item in payload["metric_ratio_minimums"]
                ),
                metric_count_maximums=tuple(
                    MetricCountMaximum(
                        metric_id=str(item["metric_id"]),
                        maximum=int(item["maximum"]),
                    )
                    for item in payload["metric_count_maximums"]
                ),
                max_invalid_trials=int(payload["max_invalid_trials"]),
                max_error_trials=int(payload["max_error_trials"]),
                max_skipped_trials=int(payload["max_skipped_trials"]),
                max_integrity_trials=int(payload["max_integrity_trials"]),
                policy_sha256=str(payload["policy_sha256"]),
            )
        if artifact_type is CodingBaselineV1:
            return CodingBaselineV1(
                schema_version=int(payload["schema_version"]),
                baseline_id=str(payload["baseline_id"]),
                dataset_id=str(payload["dataset_id"]),
                dataset_version=str(payload["dataset_version"]),
                report_contract_version=str(payload["report_contract_version"]),
                source_report_semantic_hash=str(payload["source_report_semantic_hash"]),
                case_verdicts={
                    str(key): str(value)
                    for key, value in payload["case_verdicts"].items()
                },
                integrity_probe_case_ids=tuple(
                    str(item) for item in payload["integrity_probe_case_ids"]
                ),
                verdict_counts={
                    str(key): int(value)
                    for key, value in payload["verdict_counts"].items()
                },
                metrics={
                    str(key): (int(value[0]), int(value[1]))
                    for key, value in payload["metrics"].items()
                },
                integrity_trial_count=int(payload["integrity_trial_count"]),
                baseline_sha256=str(payload["baseline_sha256"]),
            )
        return CodingGateResultV1(
            schema_version=int(payload["schema_version"]),
            decision=CodingGateDecision(str(payload["decision"])),
            findings=tuple(
                CodingGateFinding(
                    code=str(item["code"]),
                    severity=CodingGateSeverity(str(item["severity"])),
                    detail=str(item["detail"]),
                )
                for item in payload["findings"]
            ),
            dataset_id=str(payload["dataset_id"]),
            policy_sha256=str(payload["policy_sha256"]),
            baseline_sha256=str(payload["baseline_sha256"]),
            report_semantic_hash=str(payload["report_semantic_hash"]),
            gate_contract_version=str(payload["gate_contract_version"]),
            result_sha256=str(payload["result_sha256"]),
        )
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise CodingGateError(
            "gate_artifact_schema_invalid",
            "Gate artifact payload does not satisfy the gate contract.",
        ) from exc


def _canonical_gate_path(path: Path) -> Path:
    """Canonicalize a gate artifact input path (see coding_report reader)."""
    candidate = _absolute_without_resolve(path)
    try:
        inspected = os.lstat(candidate)
    except OSError as exc:
        raise CodingGateError(
            "gate_artifact_read_unavailable",
            "Gate artifact path cannot be inspected.",
        ) from exc
    if stat.S_ISLNK(inspected.st_mode):
        raise CodingGateError(
            "gate_artifact_read_not_regular",
            "Gate artifact input must not be a symlink.",
        )
    return Path(os.path.realpath(candidate))


def _read_gate_text(path: Path | str) -> str:
    candidate = _canonical_gate_path(Path(path))
    parts = candidate.parts
    if not candidate.is_absolute() or len(parts) < 2:
        raise CodingGateError(
            "gate_artifact_read_path_invalid",
            "Gate artifact path must identify a file.",
        )
    root_fd = os.open(
        parts[0],
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0),
    )
    parent_fd = None
    try:
        parent_fd = _open_parent_directories(root_fd, parts[1:-1], read=True)
        name = parts[-1]
        try:
            entry = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as exc:
            raise CodingGateError(
                "gate_artifact_read_unavailable",
                "Gate artifact file cannot be inspected.",
            ) from exc
        if not stat.S_ISREG(entry.st_mode):
            raise CodingGateError(
                "gate_artifact_read_not_regular",
                "Gate artifact input must be a regular non-symlink file.",
            )
        try:
            descriptor = os.open(name, _READ_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            raise CodingGateError(
                "gate_artifact_read_unsafe",
                "Gate artifact file cannot be opened safely.",
            ) from exc
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode):
                raise CodingGateError(
                    "gate_artifact_read_not_regular",
                    "Opened gate artifact is not a regular file.",
                )
            if opened.st_size > MAX_REPORT_BYTES:
                raise CodingGateError(
                    "gate_artifact_read_too_large",
                    "Gate artifact exceeds the bounded file size.",
                )
            raw = _read_bounded(descriptor)
        finally:
            os.close(descriptor)
    finally:
        if parent_fd is not None:
            os.close(parent_fd)
        os.close(root_fd)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CodingGateError(
            "gate_artifact_schema_invalid",
            "Gate artifact must be strict UTF-8.",
        ) from exc


def _semantic_hash(domain: bytes, artifact: Any) -> str:
    payload = _artifact_payload(artifact)
    if isinstance(artifact, CodingGatePolicyV1):
        payload.pop("policy_sha256", None)
    elif isinstance(artifact, CodingBaselineV1):
        payload.pop("baseline_sha256", None)
    else:
        payload.pop("result_sha256", None)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(domain + encoded).hexdigest()


__all__ = [
    "CODING_GATE_CONTRACT_VERSION",
    "CodingBaselineV1",
    "CodingGateDecision",
    "CodingGateEngine",
    "CodingGateError",
    "CodingGateFinding",
    "CodingGatePolicyV1",
    "CodingGateResultV1",
    "CodingGateSeverity",
    "MetricCountMaximum",
    "MetricRatioMinimum",
    "coding_gate_output_parts",
    "encode_coding_gate_baseline",
    "encode_coding_gate_policy",
    "encode_coding_gate_result",
    "read_coding_gate_baseline",
    "read_coding_gate_policy",
    "read_coding_gate_result",
    "verify_coding_baseline",
    "verify_coding_gate_policy",
    "verify_coding_gate_result",
    "write_coding_gate_artifact",
]
