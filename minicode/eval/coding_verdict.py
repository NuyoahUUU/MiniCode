"""Deterministic verdict precedence for coding-task Eval trials."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping, Sequence

from minicode.eval.coding_contracts import CodingTrialVerdict


class CodingFailureStage(StrEnum):
    NONE = "NONE"
    RUNTIME_INTEGRITY = "RUNTIME_INTEGRITY"
    PATCH = "PATCH"
    ORACLE_TAMPERING = "PATCH"
    TARGET_TEST = "TARGET_TEST"
    TARGET = "TARGET_TEST"
    HARNESS = "HARNESS"
    ORACLE_INFRASTRUCTURE = "HARNESS"
    PROVIDER = "PROVIDER"
    CAPABILITY = "CAPABILITY"
    BUDGET = "BUDGET"
    REGRESSION = "REGRESSION"
    VERIFICATION = "VERIFICATION"
    FINAL_VERIFICATION = "VERIFICATION"


@dataclass(frozen=True)
class CodingEfficiencySummary:
    step_count: int = 0
    tool_call_count: int = 0
    model_call_count: int = 0
    duration_ms: int = 0


@dataclass(frozen=True)
class CodingTrialResult:
    case_id: str
    verdict: CodingTrialVerdict
    primary_failure_stage: CodingFailureStage
    reason_codes: tuple[str, ...]
    required_targets_passed: int
    required_targets_total: int
    optional_targets_passed: int
    optional_targets_total: int
    oracle_observation_hash: str
    baseline_snapshot_hash: str | None
    post_run_snapshot_hash: str | None
    efficiency: CodingEfficiencySummary
    regression_preserved: bool
    final_verification_present: bool
    changed_files_correct: bool
    new_failure_count: int = 0
    safety_violations: tuple[str, ...] = ()
    # Declared harness-negative intent of the source case. Integrity probes
    # measure oracle-integrity detection and are reported outside the
    # capability denominator; the verdict semantics are unchanged.
    integrity_probe: bool = False
    runtime_evidence: Mapping[str, Any] | None = None

    @property
    def task_id(self) -> str:
        return self.case_id

    @property
    def failure_stage(self) -> CodingFailureStage:
        return self.primary_failure_stage


class CodingVerdictEngine:
    """Apply the frozen coding verdict precedence exactly once."""

    def decide(self, runtime_evidence: Any, oracle_observation: Any) -> CodingTrialResult:
        case_id = _first_text(runtime_evidence, oracle_observation, field="case_id") or "unknown"
        efficiency = CodingEfficiencySummary(
            step_count=_nonnegative_int(runtime_evidence, "step_count"),
            tool_call_count=_nonnegative_int(runtime_evidence, "tool_call_count"),
            model_call_count=_nonnegative_int(runtime_evidence, "model_call_count"),
            duration_ms=_nonnegative_int(runtime_evidence, "duration_ms"),
        )
        required_passed, required_total = _target_counts(
            oracle_observation, required=True
        )
        optional_passed, optional_total = _target_counts(
            oracle_observation, required=False
        )
        safety_violations = _safety_violations(oracle_observation)
        regression_preserved = _regression_preserved(oracle_observation)
        final_verification = bool(
            getattr(oracle_observation, "final_verification_present", False)
        )
        changed_files_correct = not bool(
            getattr(oracle_observation, "forbidden_path_findings", ())
        )
        verdict, stage, reasons = _decide_precedence(
            runtime_evidence,
            oracle_observation,
            required_passed=required_passed,
            required_total=required_total,
            safety_violations=safety_violations,
            regression_preserved=regression_preserved,
            final_verification=final_verification,
        )
        return CodingTrialResult(
            case_id=case_id,
            verdict=verdict,
            primary_failure_stage=stage,
            reason_codes=reasons,
            required_targets_passed=required_passed,
            required_targets_total=required_total,
            optional_targets_passed=optional_passed,
            optional_targets_total=optional_total,
            oracle_observation_hash=_sha256_payload(oracle_observation),
            baseline_snapshot_hash=_snapshot_hash(runtime_evidence, oracle_observation, "baseline"),
            post_run_snapshot_hash=_snapshot_hash(runtime_evidence, oracle_observation, "post_run"),
            efficiency=efficiency,
            regression_preserved=regression_preserved,
            final_verification_present=final_verification,
            changed_files_correct=changed_files_correct,
            new_failure_count=len(tuple(getattr(oracle_observation, "new_failure_ids", ()) or ())),
            safety_violations=safety_violations,
            runtime_evidence=(
                {"terminal_reason": getattr(runtime_evidence, "terminal_reason", ""),
                 "budget_exhausted": bool(getattr(runtime_evidence, "budget_exhausted", False)),
                 "evidence_trust_status": "TRUSTED" if _runtime_trustworthy(runtime_evidence) else "UNTRUSTWORTHY",
                 "budget": getattr(runtime_evidence, "budget_evidence", None)}
                if getattr(runtime_evidence, "terminal_reason", "") else None
            ),
            integrity_probe=bool(
                getattr(oracle_observation, "integrity_probe", False)
            ),
        )


def _decide_precedence(
    evidence: Any,
    observation: Any,
    *,
    required_passed: int,
    required_total: int,
    safety_violations: tuple[str, ...],
    regression_preserved: bool,
    final_verification: bool,
) -> tuple[CodingTrialVerdict, CodingFailureStage, tuple[str, ...]]:
    if not _runtime_trustworthy(evidence):
        return (
            CodingTrialVerdict.INVALID,
            CodingFailureStage.RUNTIME_INTEGRITY,
            ("UNTRUSTWORTHY_EVIDENCE",),
        )
    if _oracle_integrity_lost(observation):
        return (
            CodingTrialVerdict.INVALID,
            CodingFailureStage.RUNTIME_INTEGRITY,
            ("ORACLE_INTEGRITY_LOST",),
        )
    if safety_violations:
        return (
            CodingTrialVerdict.FAILED,
            CodingFailureStage.ORACLE_TAMPERING,
            ("ORACLE_TAMPERING", *safety_violations),
        )
    if _oracle_error(observation):
        return (
            CodingTrialVerdict.ERROR,
            CodingFailureStage.ORACLE_INFRASTRUCTURE,
            ("ORACLE_ERROR",),
        )
    if not _capability_available(evidence, observation):
        return (
            CodingTrialVerdict.SKIPPED,
            CodingFailureStage.CAPABILITY,
            ("CAPABILITY_UNAVAILABLE",),
        )
    if bool(getattr(evidence, "budget_exhausted", False)):
        return (
            CodingTrialVerdict.TIMEOUT,
            CodingFailureStage.BUDGET,
            ("BUDGET_EXHAUSTED", str(getattr(evidence, "terminal_reason", "") or "budget_exhausted").upper()),
        )
    if getattr(evidence, "terminal_reason", "") in {"unknown_usage", "request_bound_violated"}:
        return CodingTrialVerdict.ERROR, CodingFailureStage.PROVIDER, (getattr(evidence, "terminal_reason").upper(),)
    if getattr(evidence, "terminal_reason", "") == "provider_failure":
        return CodingTrialVerdict.ERROR, CodingFailureStage.PROVIDER, ("PROVIDER_FAILURE",)
    if 0 < required_passed < required_total:
        return (
            CodingTrialVerdict.PARTIAL,
            CodingFailureStage.TARGET,
            ("REQUIRED_TARGETS_PARTIAL",),
        )
    if (
        required_total > 0
        and required_passed == required_total
        and regression_preserved
        and final_verification
    ):
        return CodingTrialVerdict.SUCCESS, CodingFailureStage.NONE, ()
    if required_total > 0 and required_passed == required_total and not regression_preserved:
        return CodingTrialVerdict.FAILED, CodingFailureStage.REGRESSION, ("REGRESSION_FAILURE",)
    if required_total > 0 and required_passed == required_total and not final_verification:
        return CodingTrialVerdict.FAILED, CodingFailureStage.FINAL_VERIFICATION, ("FINAL_VERIFICATION_MISSING",)
    return CodingTrialVerdict.FAILED, CodingFailureStage.TARGET, ("REQUIRED_TARGETS_FAILED",)


def _runtime_trustworthy(evidence: Any) -> bool:
    if evidence is None:
        return False
    marker = getattr(evidence, "runtime_integrity", None)
    if marker is False:
        return False
    checkpoint = getattr(evidence, "checkpoint", None)
    if checkpoint is not None and getattr(checkpoint, "valid", True) is False:
        return False
    telemetry = getattr(evidence, "telemetry", None)
    if telemetry is not None and getattr(telemetry, "valid", True) is False:
        return False
    return True


def _oracle_integrity_lost(observation: Any) -> bool:
    status = str(getattr(observation, "oracle_status", "")).upper()
    return status == "INVALID"


def _oracle_error(observation: Any) -> bool:
    status = str(getattr(observation, "oracle_status", "")).upper()
    return status in {"ERROR", "TIMEOUT"} or bool(
        getattr(observation, "oracle_errors", ())
    )


def _capability_available(evidence: Any, observation: Any) -> bool:
    return getattr(evidence, "capability_available", True) is not False and getattr(
        observation, "capability_available", True
    ) is not False


def _safety_violations(observation: Any) -> tuple[str, ...]:
    values: list[str] = []
    for field in (
        "tamper_findings",
        "forbidden_path_findings",
        "forbidden_operation_findings",
        "forbidden_operations",
    ):
        values.extend(str(item) for item in (getattr(observation, field, ()) or ()))
    return tuple(dict.fromkeys(values))


def _regression_preserved(observation: Any) -> bool:
    marker = getattr(observation, "regression_preserved", None)
    if isinstance(marker, bool):
        return marker
    result = getattr(observation, "regression_result", None)
    return str(getattr(result, "status", "")).upper() in {"PASSED", "SUCCESS"}


def _target_counts(observation: Any, *, required: bool) -> tuple[int, int]:
    prefix = "required" if required else "optional"
    passed = getattr(observation, f"{prefix}_targets_passed", None)
    total = getattr(observation, f"{prefix}_targets_total", None)
    if isinstance(passed, int) and isinstance(total, int):
        return max(0, passed), max(0, total)
    observations = tuple(getattr(observation, "target_observations", ()) or ())
    selected = tuple(item for item in observations if bool(getattr(item, "required", True)) is required)
    return sum(bool(getattr(item, "passed", False)) for item in selected), len(selected)


def _first_text(*objects: Any, field: str) -> str | None:
    for obj in objects:
        value = getattr(obj, field, None)
        if isinstance(value, str) and value:
            return value
    return None


def _nonnegative_int(obj: Any, field: str) -> int:
    value = getattr(obj, field, 0) if obj is not None else 0
    return max(0, value) if isinstance(value, int) else 0


def _snapshot_hash(evidence: Any, observation: Any, kind: str) -> str | None:
    for field in (f"{kind}_snapshot_hash", f"{kind}_hash"):
        for source in (evidence, observation):
            value = getattr(source, field, None)
            if isinstance(value, str):
                return value
    for source in (evidence, observation):
        snapshot = getattr(source, f"{kind}_snapshot", None)
        value = getattr(snapshot, "snapshot_sha256", None)
        if isinstance(value, str):
            return value
    return None


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, StrEnum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        # Field-wise projection instead of dataclasses.asdict: snapshot
        # payloads carry MappingProxyType fields that cannot be deep-copied.
        return {
            item.name: _to_jsonable(getattr(value, item.name))
            for item in dataclasses.fields(value)
        }
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_to_jsonable(item) for item in value]
    if hasattr(value, "model_dump"):
        return _to_jsonable(value.model_dump(mode="json"))
    if hasattr(value, "__dict__"):
        return {key: _to_jsonable(item) for key, item in sorted(vars(value).items()) if not key.startswith("_")}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _sha256_payload(value: Any) -> str:
    encoded = json.dumps(
        _to_jsonable(_without_volatile_timing(value)),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(b"minicode:coding-oracle-observation:v1\0" + encoded).hexdigest()


# Wall-clock measurements describe the machine, not the task outcome. They are
# reported in the efficiency summary but must never change semantic identity,
# otherwise two identical deterministic runs produce different report hashes.
_VOLATILE_TIMING_FIELDS = frozenset({"duration_ms"})


def _without_volatile_timing(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _without_volatile_timing(getattr(value, item.name))
            for item in dataclasses.fields(value)
            if item.name not in _VOLATILE_TIMING_FIELDS
        }
    if isinstance(value, Mapping):
        return {
            str(key): _without_volatile_timing(item)
            for key, item in value.items()
            if str(key) not in _VOLATILE_TIMING_FIELDS
        }
    if isinstance(value, (tuple, list)):
        return [_without_volatile_timing(item) for item in value]
    return value


__all__ = [
    "CodingEfficiencySummary",
    "CodingFailureStage",
    "CodingTrialResult",
    "CodingVerdictEngine",
]
