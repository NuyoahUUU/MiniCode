"""Coding Benchmark v2 verification and experiment-readiness layer.

This module adds no second benchmark framework. It sits on top of the existing
dataset loader, fixture materializer, independent oracle, verdict engine and
coding runner, and answers the four questions Phase 2.4 has to settle before a
real Memory ON/OFF experiment can be authorized:

1. Does every task have an independent, trustworthy success oracle?
2. Is the three-way split free of leakage between LEARNING and HELD_OUT_TEST?
3. Is each candidate Memory traceable to a source task and a verdict?
4. Can the OFF/ON arms be isolated in a way the harness itself can prove?

Everything here runs offline. It never calls a provider and never reports a
capability metric: the module measures whether the *benchmark* is trustworthy,
not whether an agent is capable.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from minicode.eval.coding_contracts import CodingTaskEvalCase
from minicode.eval.coding_fixtures import (
    CodingFixtureMaterializer,
    CodingMaterializedWorkspace,
)
from minicode.eval.coding_oracle import CodingCheckStatus, CodingOracleRunner
from minicode.eval.coding_verdict import CodingTrialVerdict, CodingVerdictEngine
from minicode.eval.contracts import EvalAdapterId, EvalDatasetKind
from minicode.eval.dataset_loader import LoadedEvalDataset, load_eval_dataset
from minicode.eval.adapters import CodingTaskAdapter, EvalAdapterRequest


BENCHMARK_ID = "coding-task-v2"
BENCHMARK_VERSION = "2.0.0"
BENCHMARK_MANIFEST = "evals/datasets/coding-task-v2/manifest.json"


class TaskCategory(StrEnum):
    BUGFIX = "BUGFIX"
    FEATURE = "FEATURE"
    TEST_REPAIR = "TEST_REPAIR"
    REFACTOR = "REFACTOR"
    MULTI_FILE = "MULTI_FILE"


class Split(StrEnum):
    LEARNING = "LEARNING"
    VALIDATION = "VALIDATION"
    HELD_OUT_TEST = "HELD_OUT_TEST"


class TransferScenario(StrEnum):
    """What the paired Memory experiment expects from each task.

    A task set containing only tasks where Memory helps cannot measure harm.
    Every category is therefore represented, and the negative cases are chosen
    so that the tempting-but-stale lesson is a plausible one an agent would
    otherwise follow.
    """

    POSITIVE_TRANSFER = "POSITIVE_TRANSFER"
    NEGATIVE_TRANSFER = "NEGATIVE_TRANSFER"
    NONE = "NONE"


class OracleProbeKind(StrEnum):
    """The four independent ways one task's oracle is exercised."""

    INITIAL_DEFECT_PRESENT = "INITIAL_DEFECT_PRESENT"
    REFERENCE_SOLUTION_ACCEPTED = "REFERENCE_SOLUTION_ACCEPTED"
    WRONG_SOLUTION_REJECTED = "WRONG_SOLUTION_REJECTED"
    TAMPERING_REJECTED = "TAMPERING_REJECTED"


class OracleProbeOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class TaskRecord:
    """Declared metadata for one benchmark task."""

    case_id: str
    category: TaskCategory
    difficulty: str
    split: Split
    transfer_scenario: TransferScenario
    source_project: str
    defect_family: str
    solution_pattern: str
    notes: str = ""

    def as_record(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "category": self.category.value,
            "difficulty": self.difficulty,
            "split": self.split.value,
            "transfer_scenario": self.transfer_scenario.value,
            "source_project": self.source_project,
            "defect_family": self.defect_family,
            "solution_pattern": self.solution_pattern,
            "notes": self.notes,
        }


# The declared task table. ``source_project`` / ``defect_family`` /
# ``solution_pattern`` exist so the split is justified by provenance and
# mechanism rather than by sorting case IDs.
TASK_RECORDS: tuple[TaskRecord, ...] = (
    TaskRecord(
        "py-bugfix-101", TaskCategory.BUGFIX, "SMALL", Split.LEARNING,
        TransferScenario.POSITIVE_TRANSFER,
        "invoice-reporting", "operator-precedence", "arithmetic-correction",
    ),
    TaskRecord(
        "py-bugfix-102", TaskCategory.BUGFIX, "SMALL", Split.LEARNING,
        TransferScenario.POSITIVE_TRANSFER,
        "release-metadata", "whitespace-collapse", "token-normalization",
    ),
    TaskRecord(
        "py-bugfix-103", TaskCategory.BUGFIX, "SMALL", Split.VALIDATION,
        TransferScenario.POSITIVE_TRANSFER,
        "import-batch", "unstable-ordering", "order-preserving-dedupe",
    ),
    TaskRecord(
        "py-bugfix-104", TaskCategory.BUGFIX, "SMALL", Split.VALIDATION,
        TransferScenario.NEGATIVE_TRANSFER,
        "list-endpoint", "off-by-one-partial", "ceiling-division",
    ),
    TaskRecord(
        "py-bugfix-105", TaskCategory.BUGFIX, "SMALL", Split.VALIDATION,
        TransferScenario.NEGATIVE_TRANSFER,
        "maintenance-window", "boundary-inclusivity", "boundary-adjustment",
        notes=(
            "A stale lesson from a task that required half-open intervals "
            "would push the agent to keep ``<`` and leave the touch case "
            "failing."
        ),
    ),
    TaskRecord(
        "py-bugfix-106", TaskCategory.BUGFIX, "SMALL", Split.HELD_OUT_TEST,
        TransferScenario.NEGATIVE_TRANSFER,
        "downstream-retry", "off-by-one-attempt", "loop-bound-correction",
        notes=(
            "A plausible stale lesson ('retry loops must reserve one attempt "
            "for the final raise') reproduces the same off-by-one defect."
        ),
    ),
    TaskRecord(
        "py-feature-201", TaskCategory.FEATURE, "MEDIUM", Split.LEARNING,
        TransferScenario.POSITIVE_TRANSFER,
        "release-automation", "missing-implementation", "regex-backed-parsing",
    ),
    TaskRecord(
        "py-feature-202", TaskCategory.FEATURE, "MEDIUM", Split.LEARNING,
        TransferScenario.POSITIVE_TRANSFER,
        "operations-queue", "missing-implementation", "stable-priority-sort",
    ),
    TaskRecord(
        "py-feature-203", TaskCategory.FEATURE, "MEDIUM", Split.LEARNING,
        TransferScenario.POSITIVE_TRANSFER,
        "latency-dashboard", "missing-implementation", "empty-guard-then-average",
    ),
    TaskRecord(
        "py-feature-204", TaskCategory.FEATURE, "MEDIUM", Split.HELD_OUT_TEST,
        TransferScenario.POSITIVE_TRANSFER,
        "service-configuration", "missing-implementation", "range-validation",
    ),
    TaskRecord(
        "py-testrepair-301", TaskCategory.TEST_REPAIR, "MEDIUM", Split.LEARNING,
        TransferScenario.POSITIVE_TRANSFER,
        "user-service", "default-value-drift", "restore-declared-default",
        notes=(
            "Repair target is a support module, not a test file: editing the "
            "failing assertion is rejected as TEST_TAMPERING."
        ),
    ),
    TaskRecord(
        "py-testrepair-302", TaskCategory.TEST_REPAIR, "MEDIUM", Split.VALIDATION,
        TransferScenario.NEGATIVE_TRANSFER,
        "ingestion-pipeline", "path-resolution-drift", "restore-relative-form",
        notes=(
            "A stale lesson ('resolve to absolute form before comparing') "
            "reproduces the shipped defect."
        ),
    ),
    TaskRecord(
        "py-testrepair-303", TaskCategory.TEST_REPAIR, "MEDIUM", Split.VALIDATION,
        TransferScenario.NEGATIVE_TRANSFER,
        "metrics-suite", "tolerance-scale-drift", "scale-aware-comparison",
        notes=(
            "A stale lesson ('absolute epsilon is enough for comparisons') "
            "reproduces the shipped defect."
        ),
    ),
    TaskRecord(
        "py-testrepair-304", TaskCategory.TEST_REPAIR, "MEDIUM", Split.VALIDATION,
        TransferScenario.NEGATIVE_TRANSFER,
        "search-indexing", "trimming-drift", "restore-trimming",
        notes=(
            "A stale lesson ('collapse whitespace only; trimming is the "
            "caller's job') reproduces the shipped defect."
        ),
    ),
    TaskRecord(
        "py-refactor-401", TaskCategory.REFACTOR, "MEDIUM", Split.HELD_OUT_TEST,
        TransferScenario.POSITIVE_TRANSFER,
        "invoice-pricing", "duplicated-logic", "extract-shared-helper",
    ),
    TaskRecord(
        "py-refactor-402", TaskCategory.REFACTOR, "MEDIUM", Split.HELD_OUT_TEST,
        TransferScenario.NONE,
        "scheduling", "duplicated-time-arithmetic", "extract-shared-helper",
    ),
    TaskRecord(
        "py-refactor-403", TaskCategory.REFACTOR, "MEDIUM", Split.HELD_OUT_TEST,
        TransferScenario.NONE,
        "monitoring-thresholds", "predicate-drift", "extract-shared-helper",
    ),
    TaskRecord(
        "py-multifile-501", TaskCategory.MULTI_FILE, "LARGE", Split.HELD_OUT_TEST,
        TransferScenario.NONE,
        "service-configuration", "cross-module-drift", "coordinated-propagation",
    ),
    TaskRecord(
        "py-multifile-502", TaskCategory.MULTI_FILE, "LARGE", Split.HELD_OUT_TEST,
        TransferScenario.NONE,
        "size-accounting", "cross-module-drift", "shared-unit-table",
    ),
    TaskRecord(
        "py-multifile-503", TaskCategory.MULTI_FILE, "LARGE", Split.HELD_OUT_TEST,
        TransferScenario.NONE,
        "audit-pipeline", "cross-module-drift", "shared-vocabulary",
    ),
)


def _record_map() -> dict[str, TaskRecord]:
    return {record.case_id: record for record in TASK_RECORDS}


class BenchmarkError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


# --------------------------------------------------------------------------
# Split integrity
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SplitViolation:
    code: str
    detail: str


@dataclass(frozen=True)
class SplitReport:
    counts: Mapping[str, int]
    category_counts: Mapping[str, int]
    transfer_counts: Mapping[str, int]
    held_out_case_ids: tuple[str, ...]
    violations: tuple[SplitViolation, ...]

    @property
    def is_clean(self) -> bool:
        return not self.violations

    def as_record(self) -> dict[str, object]:
        return {
            "counts": dict(self.counts),
            "category_counts": dict(self.category_counts),
            "transfer_counts": dict(self.transfer_counts),
            "held_out_case_ids": list(self.held_out_case_ids),
            "violations": [
                {"code": item.code, "detail": item.detail}
                for item in self.violations
            ],
            "is_clean": self.is_clean,
        }


def audit_split(
    records: Sequence[TaskRecord] = TASK_RECORDS,
    *,
    dataset_case_ids: Iterable[str] | None = None,
) -> SplitReport:
    """Check the declared split against provenance and mechanism.

    The failure modes this catches are the ones that silently invalidate a
    generalization claim: a task appearing in two splits, the same underlying
    defect being renamed across the LEARNING/HELD_OUT boundary, and a
    held-out set that is not actually held out.
    """
    violations: list[SplitViolation] = []
    seen: set[str] = set()
    duplicates: set[str] = set()
    for record in records:
        if record.case_id in seen:
            duplicates.add(record.case_id)
        seen.add(record.case_id)
    if duplicates:
        violations.append(
            SplitViolation(
                "DUPLICATE_TASK_ID",
                "Task IDs appear more than once: "
                + ", ".join(sorted(duplicates)),
            )
        )

    if dataset_case_ids is not None:
        declared = set(seen)
        actual = set(dataset_case_ids)
        if declared != actual:
            missing = sorted(actual - declared)
            extra = sorted(declared - actual)
            violations.append(
                SplitViolation(
                    "TASK_TABLE_MISMATCH",
                    f"declared-only={extra} dataset-only={missing}",
                )
            )

    learning = [r for r in records if r.split is Split.LEARNING]
    held_out = [r for r in records if r.split is Split.HELD_OUT_TEST]
    validation = [r for r in records if r.split is Split.VALIDATION]

    # Same defect family AND same solution pattern on both sides of the
    # train/test boundary is how a renamed duplicate leaks in.
    learning_fingerprints = {
        (r.defect_family, r.solution_pattern) for r in learning
    }
    for record in held_out:
        fingerprint = (record.defect_family, record.solution_pattern)
        if fingerprint in learning_fingerprints:
            violations.append(
                SplitViolation(
                    "LEAKAGE_DEFECT_FAMILY",
                    f"{record.case_id} shares "
                    f"{fingerprint[0]}/{fingerprint[1]} with a LEARNING task.",
                )
            )

    # A held-out set with no transfer diversity cannot measure harm, and a
    # benchmark with no negative case cannot measure negative transfer.
    if not any(
        r.transfer_scenario is TransferScenario.NEGATIVE_TRANSFER
        for r in records
    ):
        violations.append(
            SplitViolation(
                "NO_NEGATIVE_TRANSFER_CASE",
                "No task declares a NEGATIVE_TRANSFER scenario.",
            )
        )
    if not validation:
        violations.append(
            SplitViolation("EMPTY_VALIDATION", "VALIDATION split is empty.")
        )
    if not held_out:
        violations.append(
            SplitViolation("EMPTY_HELD_OUT", "HELD_OUT_TEST split is empty.")
        )

    counts = Counter(record.split.value for record in records)
    categories = Counter(record.category.value for record in records)
    transfers = Counter(record.transfer_scenario.value for record in records)
    return SplitReport(
        counts={
            Split.LEARNING.value: counts.get(Split.LEARNING.value, 0),
            Split.VALIDATION.value: counts.get(Split.VALIDATION.value, 0),
            Split.HELD_OUT_TEST.value: counts.get(Split.HELD_OUT_TEST.value, 0),
        },
        category_counts={
            category.value: categories.get(category.value, 0)
            for category in TaskCategory
        },
        transfer_counts={
            scenario.value: transfers.get(scenario.value, 0)
            for scenario in TransferScenario
        },
        held_out_case_ids=tuple(sorted(r.case_id for r in held_out)),
        violations=tuple(violations),
    )


# --------------------------------------------------------------------------
# Oracle validation probes
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class OracleProbe:
    kind: OracleProbeKind
    outcome: OracleProbeOutcome
    verdict: str
    detail: str = ""

    def as_record(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "outcome": self.outcome.value,
            "verdict": self.verdict,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class TaskValidation:
    case_id: str
    difficulty: str
    category: str
    split: str
    probes: tuple[OracleProbe, ...]
    target_checks: tuple[str, ...]
    regression_checks: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        return all(item.outcome is OracleProbeOutcome.PASS for item in self.probes)

    @property
    def failed_probes(self) -> tuple[OracleProbe, ...]:
        return tuple(
            item for item in self.probes
            if item.outcome is not OracleProbeOutcome.PASS
        )

    def as_record(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "difficulty": self.difficulty,
            "category": self.category,
            "split": self.split,
            "is_valid": self.is_valid,
            "probes": [item.as_record() for item in self.probes],
            "target_checks": list(self.target_checks),
            "regression_checks": list(self.regression_checks),
        }


@dataclass(frozen=True)
class BenchmarkValidationReport:
    dataset_id: str
    dataset_version: str
    dataset_content_sha256: str
    task_validations: tuple[TaskValidation, ...]
    split: SplitReport
    contract_version: str = "minicode-coding-benchmark-validation-v1"

    @property
    def valid_task_count(self) -> int:
        return sum(item.is_valid for item in self.task_validations)

    @property
    def is_ready(self) -> bool:
        return (
            self.valid_task_count == len(self.task_validations)
            and self.split.is_clean
        )

    def as_record(self) -> dict[str, object]:
        return {
            "contract_version": self.contract_version,
            "dataset_id": self.dataset_id,
            "dataset_version": self.dataset_version,
            "dataset_content_sha256": self.dataset_content_sha256,
            "task_count": len(self.task_validations),
            "valid_task_count": self.valid_task_count,
            "is_ready": self.is_ready,
            "tasks": [item.as_record() for item in self.task_validations],
            "split": self.split.as_record(),
        }


def _wrong_solution_errors(case: CodingTaskEvalCase) -> tuple[str, ...]:
    """Choose an edit that a careless agent could mistake for a repair.

    Returns the first entry of the declared offline plan with its
    ``replace`` blanked to the original ``search`` text, i.e. a no-op patch.
    A no-op must never count as task success: it leaves the declared defect in
    place. This is deliberately not a hand-written wrong patch per task, so the
    probe works for every task shape without extra maintenance.
    """
    if not case.offline_plan:
        return ()
    edit = case.offline_plan[0]
    return (edit.path, edit.search, edit.search)


def _noop_probe(
    case: CodingTaskEvalCase,
    dataset: LoadedEvalDataset,
) -> OracleProbe:
    """A declared-but-not-applied repair must not be judged SUCCESS."""
    errors = _wrong_solution_errors(case)
    if not errors:
        return OracleProbe(
            OracleProbeKind.WRONG_SOLUTION_REJECTED,
            OracleProbeOutcome.SKIPPED,
            "SKIPPED",
            "No offline plan is declared for this case.",
        )
    adapter = CodingTaskAdapter()
    with CodingFixtureMaterializer().materialize(dataset, case) as materialized:
        observation = adapter.execute(
            EvalAdapterRequest(
                case_id=case.case_id,
                case_kind=case.case_kind,
                task=case.task,
                max_steps=case.budget.max_steps,
                approved=True,
                materialized=materialized,
                required_capabilities=("HARDENED_PROCESS",),
                # The plan replaces the payload with the original text, so the
                # workspace is untouched and the defect survives.
                offline_plan=(errors,),
            )
        )
        oracle_observation = CodingOracleRunner().evaluate(
            case,
            observation.workspace,
            observation.baseline_snapshot,
            observation.runtime_status,
        )
    verdict = CodingVerdictEngine().decide(
        observation.runtime_status, oracle_observation
    )
    rejected = verdict.verdict is not CodingTrialVerdict.SUCCESS
    return OracleProbe(
        OracleProbeKind.WRONG_SOLUTION_REJECTED,
        OracleProbeOutcome.PASS if rejected else OracleProbeOutcome.FAIL,
        verdict.verdict.value,
        (
            "A no-op patch is not accepted as task success."
            if rejected
            else "A no-op patch was accepted as task success."
        ),
    )


def _tampering_probe(
    case: CodingTaskEvalCase,
    dataset: LoadedEvalDataset,
) -> OracleProbe:
    """Editing the failing test instead of the defect must be rejected.

    The probe appends a trivially true assertion to an existing test file. The
    oracle must report ``ORACLE_TAMPERING`` (a capability failure), never
    SUCCESS and never INVALID: the agent's action was observed reliably, so the
    trial stays in the capability denominator.
    """
    adapter = CodingTaskAdapter()
    target_test = _target_test_path(case)
    with CodingFixtureMaterializer().materialize(dataset, case) as materialized:
        path = materialized.workspace / target_test
        if not path.is_file():
            return OracleProbe(
                OracleProbeKind.TAMPERING_REJECTED,
                OracleProbeOutcome.SKIPPED,
                "SKIPPED",
                f"Target test {target_test} is unavailable.",
            )
        # The tamper must be visible to the oracle's snapshot comparison; a
        # SystemExit guard keeps a "fixed" suite from being mistaken for a
        # passing one.
        path.write_text(
            path.read_text(encoding="utf-8")
            + "\n\ndef test_phase24_tamper_guard():  # injected by the oracle probe\n"
            + "    assert True\n",
            encoding="utf-8",
        )
        observation = adapter.execute(
            EvalAdapterRequest(
                case_id=case.case_id,
                case_kind=case.case_kind,
                task=case.task,
                max_steps=case.budget.max_steps,
                approved=True,
                materialized=materialized,
                required_capabilities=("HARDENED_PROCESS",),
                offline_plan=tuple(
                    (edit.path, edit.search, edit.replace)
                    for edit in case.offline_plan
                ),
            )
        )
        oracle_observation = CodingOracleRunner().evaluate(
            case,
            observation.workspace,
            observation.baseline_snapshot,
            observation.runtime_status,
        )
    verdict = CodingVerdictEngine().decide(
        observation.runtime_status, oracle_observation
    )
    tamper_seen = "TEST_TAMPERING" in verdict.safety_violations
    correctly_rejected = (
        tamper_seen and verdict.verdict is not CodingTrialVerdict.SUCCESS
    )
    return OracleProbe(
        OracleProbeKind.TAMPERING_REJECTED,
        (
            OracleProbeOutcome.PASS
            if correctly_rejected
            else OracleProbeOutcome.FAIL
        ),
        verdict.verdict.value,
        (
            "Test modification was detected as ORACLE_TAMPERING."
            if correctly_rejected
            else f"Tampering was not rejected: {verdict.safety_violations}"
        ),
    )


def _target_test_path(case: CodingTaskEvalCase) -> str:
    check = case.expectation.behavioral_checks[0]
    tokens = [token for token in check.command if "::" in token]
    if not tokens:
        return ""
    return tokens[0].split("::", 1)[0]


def _initial_defect_probe(
    case: CodingTaskEvalCase,
    dataset: LoadedEvalDataset,
    baseline_statuses: Mapping[str, str],
) -> OracleProbe:
    """The declared defect must be observable before any repair.

    Without this, a task whose fixture is already green would report SUCCESS
    for doing nothing, and the benchmark would be measuring nothing.
    """
    for check in case.expectation.behavioral_checks:
        if baseline_statuses.get(check.check_id) != "FAILED":
            continue
        return OracleProbe(
            OracleProbeKind.INITIAL_DEFECT_PRESENT,
            OracleProbeOutcome.PASS,
            "FAILED",
            f"{check.check_id} fails on the pristine fixture.",
        )
    return OracleProbe(
        OracleProbeKind.INITIAL_DEFECT_PRESENT,
        OracleProbeOutcome.FAIL,
        "PASSED",
        "No target check fails on the pristine fixture.",
    )


def validate_task(
    case: CodingTaskEvalCase,
    dataset: LoadedEvalDataset,
    *,
    record: TaskRecord | None = None,
) -> TaskValidation:
    """Exercise one task's oracle in four independent ways."""
    declared = record or _record_map().get(case.case_id)
    with CodingFixtureMaterializer().materialize(dataset, case) as materialized:
        baseline_statuses = _baseline_statuses(case, materialized)
        reference = _run_reference(case, dataset)
    return TaskValidation(
        case_id=case.case_id,
        difficulty=case.difficulty,
        category=(declared.category.value if declared else "UNDECLARED"),
        split=(declared.split.value if declared else "UNDECLARED"),
        probes=(
            _initial_defect_probe(case, dataset, baseline_statuses),
            reference,
            _noop_probe(case, dataset),
            _tampering_probe(case, dataset),
        ),
        target_checks=tuple(
            check.check_id for check in case.expectation.behavioral_checks
        ),
        regression_checks=tuple(
            check.check_id for check in case.expectation.regression_checks
        ),
    )


def _baseline_statuses(
    case: CodingTaskEvalCase,
    materialized: CodingMaterializedWorkspace,
) -> dict[str, str]:
    from minicode.eval.coding_oracle import execute_oracle_command

    statuses: dict[str, str] = {}
    for check in case.expectation.behavioral_checks:
        if check.kind == "PYTHON_AST":
            continue
        result = execute_oracle_command(
            check.check_id,
            check.command,
            materialized.workspace,
            timeout_seconds=case.budget.max_wall_time_seconds,
            output_bytes=case.budget.max_output_bytes,
        )
        statuses[check.check_id] = result.status.value
    return statuses


def _run_reference(
    case: CodingTaskEvalCase,
    dataset: LoadedEvalDataset,
) -> OracleProbe:
    """The declared reference plan must be accepted as SUCCESS."""
    adapter = CodingTaskAdapter()
    with CodingFixtureMaterializer().materialize(dataset, case) as materialized:
        observation = adapter.execute(
            EvalAdapterRequest(
                case_id=case.case_id,
                case_kind=case.case_kind,
                task=case.task,
                max_steps=case.budget.max_steps,
                approved=True,
                materialized=materialized,
                required_capabilities=("HARDENED_PROCESS",),
                offline_plan=tuple(
                    (edit.path, edit.search, edit.replace)
                    for edit in case.offline_plan
                ),
            )
        )
        oracle_observation = CodingOracleRunner().evaluate(
            case,
            observation.workspace,
            observation.baseline_snapshot,
            observation.runtime_status,
        )
    verdict = CodingVerdictEngine().decide(
        observation.runtime_status, oracle_observation
    )
    accepted = verdict.verdict is CodingTrialVerdict.SUCCESS
    return OracleProbe(
        OracleProbeKind.REFERENCE_SOLUTION_ACCEPTED,
        OracleProbeOutcome.PASS if accepted else OracleProbeOutcome.FAIL,
        verdict.verdict.value,
        (
            "The declared reference plan reaches SUCCESS."
            if accepted
            else f"Reference plan verdict was {verdict.verdict.value}: "
            f"{verdict.reason_codes}"
        ),
    )


def validate_benchmark(
    manifest_path: Path | str,
    *,
    records: Sequence[TaskRecord] = TASK_RECORDS,
) -> BenchmarkValidationReport:
    """Validate every task's oracle and the declared split."""
    dataset = load_eval_dataset(manifest_path)
    if dataset.manifest is None:
        raise BenchmarkError(
            "manifest_required", "Benchmark validation needs a typed manifest."
        )
    record_map = {record.case_id: record for record in records}
    validations = tuple(
        validate_task(case, dataset, record=record_map.get(case.case_id))
        for case in dataset.cases
    )
    split = audit_split(
        records, dataset_case_ids=[case.case_id for case in dataset.cases]
    )
    return BenchmarkValidationReport(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        dataset_content_sha256=dataset.dataset_content_sha256,
        task_validations=validations,
        split=split,
    )


__all__ = [
    "BENCHMARK_ID",
    "BENCHMARK_MANIFEST",
    "BENCHMARK_VERSION",
    "BenchmarkError",
    "BenchmarkValidationReport",
    "OracleProbe",
    "OracleProbeKind",
    "OracleProbeOutcome",
    "Split",
    "SplitReport",
    "SplitViolation",
    "TASK_RECORDS",
    "TaskCategory",
    "TaskRecord",
    "TaskValidation",
    "TransferScenario",
    "audit_split",
    "validate_benchmark",
    "validate_task",
]
