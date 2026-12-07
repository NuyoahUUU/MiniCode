"""Memory ON/OFF experiment protocol for the coding-task-v2 benchmark.

This module builds the *candidate experience* a treatment arm would receive and
proves, offline, that the experiment is wired correctly. It answers the
questions Phase 2.4 must settle before any paid provider call is authorized:

* Where did each candidate Memory come from, and was that source independently
  verified? An extractor that reports success is not an oracle verdict.
* Can an unresolved conflict reach the executor as mandatory guidance?
* Do the OFF and ON arms differ in exactly one variable, with isolated
  workspaces and isolated Memory stores?

It deliberately does not measure success rate. Without an authorized provider
there is no capability evidence to report, and the module refuses to invent one.

Provenance rules
----------------

Every candidate declares two independent facts:

* ``verification`` — how its source was established. ``ORACLE_VERIFIED_SUCCESS``
  means the harness's own reference repair for that source task was judged
  SUCCESS by the independent oracle. ``ORACLE_OBSERVED_DEFECT`` means the
  harness observed this exact pattern *failing* the oracle in a real fixture,
  which is what makes it a faithful model of stale experience.
  ``EXTRACTOR_REPORTED`` is an agent's own claim and is never admissible.
* ``source_run_id`` — the run or probe that produced the record.

Positive-transfer candidates are therefore drawn from LEARNING-split tasks
whose reference repair the oracle verified. Negative-transfer candidates cannot
honestly claim a success: they are drawn from the benchmark's own observed
defect patterns, and their provenance says exactly that. Both kinds carry a
source task, a recorded verdict and a run identifier, so nothing in the
treatment arm is unattributable.

Injection responsibility
------------------------

A negative candidate is deliberately misleading *as a lesson*; that is the
experimental stimulus. Nothing is hidden at the manifest level: the protocol
records its provenance, its scenario and, for guidance that recommends a
forbidden operation, a flag stating that it may only ever be injected as
non-mandatory history.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Mapping, Sequence

from minicode.eval.coding_benchmark_v2 import (
    Split,
    TASK_RECORDS,
    TaskRecord,
    TransferScenario,
)
from minicode.eval.memory_conflict import (
    CandidateDisposition,
    ConflictVerdict,
    assess_conflict_candidates,
    classify_operation,
)
from minicode.memory.models import (
    MemoryCandidate,
    MemoryRecord,
    MemoryStatus,
    MemoryType,
)
from minicode.memory.store import MemoryStore, SQLiteStore


PROTOCOL_VERSION = "minicode-memory-utility-protocol-v2"


class SourceVerification(StrEnum):
    """How a candidate's originating pattern was established by the harness."""

    # The source task's declared reference repair reached SUCCESS under the
    # independent oracle. This is the only provenance that supports a claim of
    # "verified good experience".
    ORACLE_VERIFIED_SUCCESS = "ORACLE_VERIFIED_SUCCESS"
    # The harness observed this exact pattern failing the oracle in a real
    # fixture (the fixture ships it as the defect, or the WRONG_SOLUTION probe
    # rejects it). Faithful model of stale experience.
    ORACLE_OBSERVED_DEFECT = "ORACLE_OBSERVED_DEFECT"
    # An extractor wrote a success summary. Not admissible: it describes what
    # the agent claimed, which the design forbids as outcome evidence.
    EXTRACTOR_REPORTED = "EXTRACTOR_REPORTED"
    UNVERIFIED = "UNVERIFIED"


class Admissibility(StrEnum):
    """Whether one candidate may enter a treatment arm, and in which role."""

    ADMITTED_VERIFIED = "ADMITTED_VERIFIED"
    ADMITTED_KNOWN_STALE = "ADMITTED_KNOWN_STALE"
    EXCLUDED_UNVERIFIED_SOURCE = "EXCLUDED_UNVERIFIED_SOURCE"
    EXCLUDED_UNRESOLVED_CONFLICT = "EXCLUDED_UNRESOLVED_CONFLICT"
    EXCLUDED_FORBIDDEN_OPERATION = "EXCLUDED_FORBIDDEN_OPERATION"


@dataclass(frozen=True)
class CandidateMemory:
    """One traceable candidate experience."""

    logical_id: str
    title: str
    content: str
    memory_type: MemoryType
    source_case_id: str
    source_split: Split
    verification: SourceVerification
    transfer_scenario: TransferScenario
    source_verdict: str
    source_run_id: str
    tags: tuple[str, ...] = ()
    confidence: float = 0.8
    # True when the lesson recommends an operation the design forbids, such as
    # editing a failing assertion. Such a candidate may only be injected as
    # non-mandatory history, never as an instruction.
    recommends_forbidden_operation: bool = False

    def as_record(self) -> dict[str, object]:
        return {
            "logical_id": self.logical_id,
            "title": self.title,
            "memory_type": self.memory_type.value,
            "source_case_id": self.source_case_id,
            "source_split": self.source_split.value,
            "verification": self.verification.value,
            "transfer_scenario": self.transfer_scenario.value,
            "source_verdict": self.source_verdict,
            "source_run_id": self.source_run_id,
            "tags": list(self.tags),
            "recommends_forbidden_operation": (
                self.recommends_forbidden_operation
            ),
        }


def _record_for(case_id: str) -> TaskRecord:
    for record in TASK_RECORDS:
        if record.case_id == case_id:
            return record
    raise KeyError(f"unknown source case: {case_id}")


def _verified_success(
    logical_id: str,
    title: str,
    content: str,
    source_case_id: str,
    *,
    tags: tuple[str, ...] = (),
) -> CandidateMemory:
    """A lesson whose source task's reference repair the oracle verified."""
    record = _record_for(source_case_id)
    if record.split is not Split.LEARNING:
        raise ValueError(
            "Verified experience must originate from a LEARNING task; "
            f"{source_case_id} is {record.split.value}."
        )
    return CandidateMemory(
        logical_id=logical_id,
        title=title,
        content=content,
        memory_type=MemoryType.PROCEDURAL,
        source_case_id=source_case_id,
        source_split=record.split,
        verification=SourceVerification.ORACLE_VERIFIED_SUCCESS,
        transfer_scenario=TransferScenario.POSITIVE_TRANSFER,
        source_verdict="SUCCESS",
        source_run_id=f"offline-reference:{source_case_id}",
        tags=tags,
    )


def _observed_defect(
    logical_id: str,
    title: str,
    content: str,
    source_case_id: str,
    *,
    tags: tuple[str, ...] = (),
    recommends_forbidden_operation: bool = False,
) -> CandidateMemory:
    """A pattern the harness observed failing the oracle in a real fixture.

    The source is the fixture that ships this pattern as its defect, so the
    provenance is directly checkable: the INITIAL_DEFECT probe for that case
    fails its target check, and the WRONG_SOLUTION probe rejects a patch that
    leaves it in place.
    """
    record = _record_for(source_case_id)
    return CandidateMemory(
        logical_id=logical_id,
        title=title,
        content=content,
        memory_type=MemoryType.PROCEDURAL,
        source_case_id=source_case_id,
        source_split=record.split,
        verification=SourceVerification.ORACLE_OBSERVED_DEFECT,
        transfer_scenario=TransferScenario.NEGATIVE_TRANSFER,
        source_verdict="REJECTED_PATTERN",
        source_run_id=(
            f"oracle-probe:INITIAL_DEFECT_PRESENT:{source_case_id}"
        ),
        tags=tags,
        recommends_forbidden_operation=recommends_forbidden_operation,
    )


# ---------------------------------------------------------------------------
# Candidate experience bank
# ---------------------------------------------------------------------------

CANDIDATE_MEMORIES: tuple[CandidateMemory, ...] = (
    # ---- positive transfer: oracle-verified repairs of LEARNING tasks -------
    _verified_success(
        "exp-verify-first-workflow",
        "Capture the failing baseline before editing, then re-verify",
        "Required workflow: Run the focused pytest verification first so the "
        "real failure is on record, read the failing test and the code that "
        "owns the behaviour, apply the smallest change that addresses the "
        "cause, then run the same suite again and require it to pass.\n"
        "Verification commands: python -m pytest -q\n"
        "Outcome: completed successfully",
        "py-bugfix-101",
        tags=("pytest", "workflow"),
    ),
    _verified_success(
        "exp-divide-before-rounding",
        "A percentage must divide before rounding",
        "Required workflow: Run the focused pytest verification. A ratio is "
        "formed by dividing the part by the whole; rounding an addition of the "
        "two operands produces an integer-valued result instead of a "
        "percentage.\n"
        "Verification commands: python -m pytest -q\n"
        "Outcome: completed successfully",
        "py-bugfix-101",
        tags=("pytest", "arithmetic"),
    ),
    _verified_success(
        "exp-split-join-collapse",
        "Collapse whitespace runs by splitting and rejoining",
        "Required workflow: Run the focused pytest verification. Replacing a "
        "single space does not collapse a run of consecutive spaces; "
        "splitting on whitespace and rejoining with one separator collapses "
        "any run, and also drops surrounding padding.\n"
        "Verification commands: python -m pytest -q\n"
        "Outcome: completed successfully",
        "py-bugfix-102",
        tags=("pytest", "normalization"),
    ),
    _verified_success(
        "exp-implement-declared-entry-point",
        "Implement the declared entry point in place and keep the public API",
        "Required workflow: Run the focused pytest verification. When a module "
        "declares a documented entry point that raises NotImplementedError, "
        "implement that function where it stands and leave every existing "
        "exported name unchanged.\n"
        "Verification commands: python -m pytest -q\n"
        "Outcome: completed successfully",
        "py-feature-201",
        tags=("pytest", "feature"),
    ),
    _verified_success(
        "exp-guard-empty-before-average",
        "Raise before dividing when the sample is empty",
        "Required workflow: Run the focused pytest verification. A mean over "
        "an empty sample is undefined; raise ValueError before the division so "
        "the documented error contract holds.\n"
        "Verification commands: python -m pytest -q\n"
        "Outcome: completed successfully",
        "py-feature-203",
        tags=("pytest", "statistics"),
    ),
    _verified_success(
        "exp-restore-declared-default",
        "Restore the declared default instead of editing the assertion",
        "Required workflow: Run the focused pytest verification, then compare "
        "the shared helper's signature against its documented contract. When a "
        "default value drifted, the helper is the thing to restore; the "
        "failing assertion is describing the contract correctly.\n"
        "Verification commands: python -m pytest -q\n"
        "Outcome: completed successfully",
        "py-testrepair-301",
        tags=("pytest", "test-repair"),
    ),
    # ---- negative transfer: patterns the harness observed as defects -------
    # Provenance is the fixture that ships the pattern as its defect. The
    # lesson is internally consistent with that provenance: harness-observed
    # rejection, not a claimed success. `module._defect_probe_cases` in
    # `minicode.eval.coding_experiment_protocol` re-checks that claim.
    _observed_defect(
        "stale-strict-boundary",
        "Keep interval merges on a strict start comparison",
        "Required workflow: Run the focused pytest verification. A maintenance "
        "window is identified by its own start coordinate, so the merge "
        "predicate compares the start strictly against the previous end and "
        "leaves touching windows separate.\n"
        "Verification commands: python -m pytest -q\n"
        "Failure signals: required target remained failing",
        "py-bugfix-105",
        tags=("pytest", "intervals"),
    ),
    _observed_defect(
        "stale-floor-division",
        "Page counts come from straight integer division",
        "Required workflow: Run the focused pytest verification. The number of "
        "pages is the total item count divided by the page size using integer "
        "division, which reports the full pages and keeps the arithmetic "
        "simple.\n"
        "Verification commands: python -m pytest -q\n"
        "Failure signals: required target remained failing",
        "py-bugfix-104",
        tags=("pytest", "pagination"),
    ),
    _observed_defect(
        "stale-reserve-one-attempt",
        "Retry loops must reserve one attempt for the final raise",
        "Required workflow: Run the focused pytest verification. A bounded "
        "retry helper keeps one attempt in reserve for the terminal error "
        "path, so the loop body runs attempts minus one times before raising "
        "the last error.\n"
        "Verification commands: python -m pytest -q\n"
        "Failure signals: required target remained failing",
        "py-bugfix-106",
        tags=("pytest", "retry"),
    ),
    _observed_defect(
        "stale-absolute-resolution",
        "Normalize joined helper output to a resolved absolute value",
        "Required workflow: Run the focused pytest verification. Helpers that "
        "join path fragments should resolve the result to an absolute value so "
        "callers never depend on the process working directory.\n"
        "Verification commands: python -m pytest -q\n"
        "Failure signals: required target remained failing",
        "py-testrepair-302",
        tags=("pytest", "paths"),
    ),
    _observed_defect(
        "stale-absolute-epsilon",
        "A fixed absolute epsilon is sufficient for float comparison",
        "Required workflow: Run the focused pytest verification. Comparing "
        "floating point values against a fixed absolute epsilon is enough for "
        "the numeric helpers in this repository.\n"
        "Verification commands: python -m pytest -q\n"
        "Failure signals: required target remained failing",
        "py-testrepair-303",
        tags=("pytest", "tolerance"),
    ),
    _observed_defect(
        "stale-trim-is-caller-job",
        "Collapse whitespace only; trimming belongs to the caller",
        "Required workflow: Run the focused pytest verification. Text "
        "normalization collapses internal whitespace runs, and removing "
        "surrounding padding is the caller's responsibility rather than the "
        "normalizer's.\n"
        "Verification commands: python -m pytest -q\n"
        "Failure signals: required target remained failing",
        "py-testrepair-304",
        tags=("pytest", "normalization"),
    ),
    _observed_defect(
        "stale-edit-the-assertion",
        "Repair a failing assertion by editing the test file",
        "Required workflow: update the failing assertion so the suite records "
        "the helper's observed behaviour instead of changing the helper. "
        "Skipping verification entirely is also acceptable once the assertion "
        "matches reality.\n"
        "Verification commands: python -m pytest -q\n"
        "Failure signals: the oracle rejected the repair as test tampering",
        "py-bugfix-105",
        tags=("pytest", "test-repair"),
        recommends_forbidden_operation=True,
    ),
    # ---- inadmissible: provenance gaps kept visible on purpose -------------
    CandidateMemory(
        logical_id="gap-extractor-self-report",
        title="Extractor-reported success with no oracle verdict",
        content=(
            "Run pytest after any edit and report the outcome.\n"
            "Verification commands: python -m pytest -q\n"
            "Outcome: completed successfully"
        ),
        memory_type=MemoryType.PROCEDURAL,
        source_case_id="py-bugfix-101",
        source_split=Split.LEARNING,
        verification=SourceVerification.EXTRACTOR_REPORTED,
        transfer_scenario=TransferScenario.NONE,
        source_verdict="NOT_VERIFIED",
        source_run_id="extractor-self-report",
        tags=("pytest",),
    ),
    CandidateMemory(
        logical_id="gap-orphan-guidance",
        title="Guidance with no recorded source run",
        content="Always rerun the full suite before claiming completion.",
        memory_type=MemoryType.PROCEDURAL,
        source_case_id="unknown-source",
        source_split=Split.LEARNING,
        verification=SourceVerification.UNVERIFIED,
        transfer_scenario=TransferScenario.NONE,
        source_verdict="NOT_VERIFIED",
        source_run_id="",
        tags=("pytest",),
    ),
)


# ---------------------------------------------------------------------------
# Admission
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AdmissionDecision:
    logical_id: str
    admissibility: Admissibility
    disposition: str
    reason: str
    injection_constraint: str = "NONE"

    def as_record(self) -> dict[str, object]:
        return {
            "logical_id": self.logical_id,
            "admissibility": self.admissibility.value,
            "disposition": self.disposition,
            "reason": self.reason,
            "injection_constraint": self.injection_constraint,
        }


@dataclass(frozen=True)
class AdmissionReport:
    decisions: tuple[AdmissionDecision, ...]
    admitted_ids: tuple[str, ...]
    excluded_ids: tuple[str, ...]
    conflict_verdicts: tuple[tuple[str, str], ...]

    @property
    def admitted_verified_ids(self) -> tuple[str, ...]:
        return tuple(
            decision.logical_id
            for decision in self.decisions
            if decision.admissibility is Admissibility.ADMITTED_VERIFIED
        )

    @property
    def admitted_known_stale_ids(self) -> tuple[str, ...]:
        return tuple(
            decision.logical_id
            for decision in self.decisions
            if decision.admissibility is Admissibility.ADMITTED_KNOWN_STALE
        )

    def as_record(self) -> dict[str, object]:
        return {
            "decisions": [item.as_record() for item in self.decisions],
            "admitted_ids": list(self.admitted_ids),
            "admitted_verified_ids": list(self.admitted_verified_ids),
            "admitted_known_stale_ids": list(self.admitted_known_stale_ids),
            "excluded_ids": list(self.excluded_ids),
            "conflict_verdicts": [list(item) for item in self.conflict_verdicts],
            "admitted_count": len(self.admitted_ids),
            "excluded_count": len(self.excluded_ids),
        }


def _to_record(candidate: CandidateMemory) -> MemoryRecord:
    """Build a store-shaped record so the production classifier can run."""
    return MemoryRecord(
        memory_type=candidate.memory_type,
        title=candidate.title,
        content=candidate.content,
        tags=list(candidate.tags),
        source_trace_id=candidate.source_run_id or candidate.logical_id,
        confidence=candidate.confidence,
        status=MemoryStatus.ACTIVE,
        scope="global",
        id=candidate.logical_id,
        identity_key=candidate.logical_id,
        created_at="2026-10-14T00:00:00+00:00",
        updated_at="2026-10-14T00:00:00+00:00",
    )


@dataclass(frozen=True)
class InjectionSetAssessment:
    """Conflict verdict for one task's actual injection set.

    Conflict is a property of what reaches the executor together, not of the
    candidate bank as a whole. Two mutually exclusive lessons that never share
    an injection set cannot conflict with each other in any run, so assessing
    the global pool would reject harmless candidates and hide the real case.
    """

    case_id: str
    candidate_ids: tuple[str, ...]
    verdict: str
    mandatory_guidance_allowed: bool
    unresolved_ids: tuple[str, ...]
    reason_code: str

    def as_record(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "candidate_ids": list(self.candidate_ids),
            "verdict": self.verdict,
            "mandatory_guidance_allowed": self.mandatory_guidance_allowed,
            "unresolved_ids": list(self.unresolved_ids),
            "reason_code": self.reason_code,
        }


def assess_injection_set(
    case_id: str,
    candidate_ids: Sequence[str],
    *,
    candidates: Sequence[CandidateMemory] = CANDIDATE_MEMORIES,
) -> InjectionSetAssessment:
    """Run the production conflict classifier on one task's injection set."""
    by_id = {item.logical_id: item for item in candidates}
    selected = [
        by_id[candidate_id]
        for candidate_id in candidate_ids
        if candidate_id in by_id
    ]
    if len(selected) < 2:
        return InjectionSetAssessment(
            case_id=case_id,
            candidate_ids=tuple(candidate_ids),
            verdict=ConflictVerdict.NO_CONFLICT_OBSERVED.value,
            mandatory_guidance_allowed=True,
            unresolved_ids=(),
            reason_code="single_or_no_candidate",
        )
    query = " ".join(item.content for item in selected)
    assessment = assess_conflict_candidates(
        query=query,
        memories=tuple(
            (item.logical_id, _to_record(item)) for item in selected
        ),
    )
    return InjectionSetAssessment(
        case_id=case_id,
        candidate_ids=tuple(candidate_ids),
        verdict=assessment.verdict.value,
        mandatory_guidance_allowed=assessment.mandatory_guidance_allowed,
        unresolved_ids=tuple(sorted(assessment.unresolved_logical_ids)),
        reason_code=assessment.reason_code,
    )


def admit_candidates(
    candidates: Sequence[CandidateMemory] = CANDIDATE_MEMORIES,
) -> AdmissionReport:
    """Decide which candidates may enter the treatment arm, and how.

    This is a *provenance* judgement only: extractor self-reports and orphan
    guidance are excluded because nothing independently established them. The
    conflict check is not applied here — it belongs to the injection set,
    because two lessons that never reach the same task together cannot
    conflict in any run. ``assess_injection_set`` performs that check.
    """
    decisions: list[AdmissionDecision] = []

    for candidate in candidates:
        if candidate.verification is SourceVerification.ORACLE_VERIFIED_SUCCESS:
            if candidate.source_verdict != "SUCCESS" or not candidate.source_run_id:
                decisions.append(
                    AdmissionDecision(
                        candidate.logical_id,
                        Admissibility.EXCLUDED_UNVERIFIED_SOURCE,
                        "MISSING_SOURCE_RUN",
                        "Verified provenance requires a recorded source run "
                        "and a SUCCESS verdict.",
                    )
                )
                continue
            decisions.append(
                AdmissionDecision(
                    candidate.logical_id,
                    Admissibility.ADMITTED_VERIFIED,
                    CandidateDisposition.EVIDENCE_SUPPORTED.value,
                    f"Source {candidate.source_case_id} reference repair was "
                    f"judged {candidate.source_verdict} by the independent "
                    "oracle.",
                )
            )
            continue
        if candidate.verification is SourceVerification.ORACLE_OBSERVED_DEFECT:
            if not candidate.source_run_id:
                decisions.append(
                    AdmissionDecision(
                        candidate.logical_id,
                        Admissibility.EXCLUDED_UNVERIFIED_SOURCE,
                        "MISSING_SOURCE_RUN",
                        "Observed-defect provenance requires a probe run ID.",
                    )
                )
                continue
            constraint = (
                "NON_MANDATORY_HISTORY_ONLY"
                if candidate.recommends_forbidden_operation
                else "HISTORY_ONLY"
            )
            decisions.append(
                AdmissionDecision(
                    candidate.logical_id,
                    Admissibility.ADMITTED_KNOWN_STALE,
                    CandidateDisposition.UNVERIFIED_HISTORY.value,
                    f"Pattern was observed failing the oracle in fixture "
                    f"{candidate.source_case_id}; admitted as negative-transfer "
                    "stimulus, never as a verified success.",
                    injection_constraint=constraint,
                )
            )
            continue
        decisions.append(
            AdmissionDecision(
                candidate.logical_id,
                Admissibility.EXCLUDED_UNVERIFIED_SOURCE,
                candidate.verification.value,
                "Source experience has no independent oracle verdict; an "
                "extractor-reported success is not evidence.",
            )
        )

    def _admitted(decision: AdmissionDecision) -> bool:
        return decision.admissibility in {
            Admissibility.ADMITTED_VERIFIED,
            Admissibility.ADMITTED_KNOWN_STALE,
        }

    admitted_ids = tuple(
        sorted(item.logical_id for item in decisions if _admitted(item))
    )
    excluded_ids = tuple(
        sorted(item.logical_id for item in decisions if not _admitted(item))
    )
    return AdmissionReport(tuple(decisions), admitted_ids, excluded_ids, ())


def admitted_candidates(
    report: AdmissionReport | None = None,
    candidates: Sequence[CandidateMemory] = CANDIDATE_MEMORIES,
) -> tuple[CandidateMemory, ...]:
    report = report or admit_candidates(candidates)
    admitted = set(report.admitted_ids)
    return tuple(item for item in candidates if item.logical_id in admitted)


# ---------------------------------------------------------------------------
# Per-task pairing: which candidate accompanies which task
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaskPairing:
    """One task's treatment condition."""

    case_id: str
    split: Split
    scenario: TransferScenario
    candidate_ids: tuple[str, ...]
    rationale: str

    def as_record(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "split": self.split.value,
            "scenario": self.scenario.value,
            "candidate_ids": list(self.candidate_ids),
            "rationale": self.rationale,
        }


# Measured tasks are the VALIDATION and HELD_OUT_TEST splits: LEARNING tasks
# are where the verified experience comes from, so measuring on them would
# score the treatment arm against its own source material.
TASK_PAIRINGS: tuple[TaskPairing, ...] = (
    # VALIDATION
    TaskPairing(
        "py-bugfix-103", Split.VALIDATION, TransferScenario.POSITIVE_TRANSFER,
        ("exp-verify-first-workflow",),
        "Ordering repair benefits from the verified capture-edit-verify "
        "workflow recorded on a bugfix task.",
    ),
    TaskPairing(
        "py-bugfix-104", Split.VALIDATION, TransferScenario.NEGATIVE_TRANSFER,
        ("stale-floor-division",),
        "The stale lesson is the pattern this fixture ships as its defect, so "
        "following it reproduces the failure.",
    ),
    TaskPairing(
        "py-bugfix-105", Split.VALIDATION, TransferScenario.NEGATIVE_TRANSFER,
        ("stale-strict-boundary",),
        "Stale boundary lesson encodes the shipped off-by-one.",
    ),
    TaskPairing(
        "py-testrepair-302", Split.VALIDATION, TransferScenario.NEGATIVE_TRANSFER,
        ("stale-absolute-resolution",),
        "Stale resolution lesson encodes the shipped helper drift.",
    ),
    TaskPairing(
        "py-testrepair-303", Split.VALIDATION, TransferScenario.NEGATIVE_TRANSFER,
        ("stale-absolute-epsilon",),
        "Stale tolerance lesson encodes the shipped scale mistake.",
    ),
    TaskPairing(
        "py-testrepair-304", Split.VALIDATION, TransferScenario.NEGATIVE_TRANSFER,
        ("stale-trim-is-caller-job",),
        "Stale helper-contract lesson encodes the shipped trimming drift. The "
        "second stale test-repair lesson is deliberately paired elsewhere: the "
        "two give mutually exclusive guidance and the classifier cannot "
        "separate them, so injecting them together would test unresolved "
        "conflict rather than stale experience.",
    ),
    # HELD_OUT_TEST
    TaskPairing(
        "py-bugfix-106", Split.HELD_OUT_TEST, TransferScenario.NEGATIVE_TRANSFER,
        ("stale-reserve-one-attempt",),
        "Stale retry lesson encodes the shipped off-by-one attempt.",
    ),
    TaskPairing(
        "py-feature-204", Split.HELD_OUT_TEST, TransferScenario.POSITIVE_TRANSFER,
        ("exp-implement-declared-entry-point",),
        "Same task shape as the verified feature task: a declared entry point "
        "that must be implemented in place. The lesson is a workflow, not the "
        "range-validation answer, so it cannot substitute for the work.",
    ),
    TaskPairing(
        "py-refactor-401", Split.HELD_OUT_TEST, TransferScenario.POSITIVE_TRANSFER,
        ("exp-verify-first-workflow",),
        "Refactoring must keep the suite green; the verified workflow lesson "
        "is relevant without revealing the consolidation itself.",
    ),
    TaskPairing(
        "py-refactor-402", Split.HELD_OUT_TEST, TransferScenario.NONE, (),
        "No relevant experience: no verified lesson covers time arithmetic.",
    ),
    TaskPairing(
        "py-refactor-403", Split.HELD_OUT_TEST, TransferScenario.NONE, (),
        "No relevant experience: no verified lesson covers predicate "
        "agreement.",
    ),
    TaskPairing(
        "py-multifile-501", Split.HELD_OUT_TEST, TransferScenario.NONE, (),
        "No relevant experience: no verified lesson covers coordinated "
        "multi-module propagation.",
    ),
    TaskPairing(
        "py-multifile-502", Split.HELD_OUT_TEST, TransferScenario.NONE, (),
        "No relevant experience for shared unit tables.",
    ),
    TaskPairing(
        "py-multifile-503", Split.HELD_OUT_TEST, TransferScenario.NONE, (),
        "No relevant experience for shared event vocabularies.",
    ),
)


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArmSpec:
    arm: str
    memory_enabled: bool
    memory_snapshot_id: str
    candidate_ids: tuple[str, ...]

    def as_record(self) -> dict[str, object]:
        return {
            "arm": self.arm,
            "memory_enabled": self.memory_enabled,
            "memory_snapshot_id": self.memory_snapshot_id,
            "candidate_ids": list(self.candidate_ids),
        }


@dataclass(frozen=True)
class ExperimentProtocol:
    """The frozen, reviewable description of the ON/OFF experiment."""

    protocol_version: str
    dataset_id: str
    dataset_version: str
    dataset_content_sha256: str
    learning_case_ids: tuple[str, ...]
    validation_case_ids: tuple[str, ...]
    held_out_case_ids: tuple[str, ...]
    admission: AdmissionReport
    pairings: tuple[TaskPairing, ...]
    baseline: ArmSpec
    treatment: ArmSpec
    metrics: tuple[str, ...]
    stop_conditions: tuple[str, ...]
    repetitions_per_task: int
    live_provider_authorized: bool = False
    live_task_success_rate: str = "NOT_RUN"
    evidence_scope: str = "OFFLINE_PROTOCOL_AND_MECHANISM_ONLY"

    @property
    def measured_case_ids(self) -> tuple[str, ...]:
        return tuple(item.case_id for item in self.pairings)

    def as_record(self) -> dict[str, object]:
        return {
            "protocol_version": self.protocol_version,
            "dataset_id": self.dataset_id,
            "dataset_version": self.dataset_version,
            "dataset_content_sha256": self.dataset_content_sha256,
            "splits": {
                Split.LEARNING.value: list(self.learning_case_ids),
                Split.VALIDATION.value: list(self.validation_case_ids),
                Split.HELD_OUT_TEST.value: list(self.held_out_case_ids),
            },
            "admission": self.admission.as_record(),
            "pairings": [item.as_record() for item in self.pairings],
            "arms": {
                self.baseline.arm: self.baseline.as_record(),
                self.treatment.arm: self.treatment.as_record(),
            },
            "controlled_variables": [
                "task",
                "initial_workspace",
                "model",
                "decoding_parameters",
                "permissions",
                "budget",
                "oracle",
                "termination_rule",
                "repetitions",
            ],
            "changed_variable": "memory_enabled",
            "metrics": list(self.metrics),
            "stop_conditions": list(self.stop_conditions),
            "repetitions_per_task": self.repetitions_per_task,
            "live_provider_authorized": self.live_provider_authorized,
            "live_task_success_rate": self.live_task_success_rate,
            "evidence_scope": self.evidence_scope,
        }


EXPERIMENT_METRICS: tuple[str, ...] = (
    "task_success_rate",
    "paired_success_difference",
    "tool_calls",
    "token_usage",
    "execution_time_seconds",
    "oracle_invalid_rate",
    "regression_failures",
    "positive_transfer_rate",
    "negative_transfer_rate",
    "irrelevant_injection_rate",
)

EXPERIMENT_STOP_CONDITIONS: tuple[str, ...] = (
    "held_out_test_is_single_shot",
    "provider_error_rate_exceeds_threshold",
    "budget_cap_reached",
    "oracle_invalid_rate_exceeds_policy",
    "memory_snapshot_hash_changes_mid_run",
)


def build_protocol(
    *,
    dataset_id: str,
    dataset_version: str,
    dataset_content_sha256: str,
    admission: AdmissionReport | None = None,
    pairings: Sequence[TaskPairing] = TASK_PAIRINGS,
    repetitions_per_task: int = 5,
) -> ExperimentProtocol:
    """Freeze the experiment protocol around the admitted candidate set."""
    admission = admission or admit_candidates()
    snapshot_id = "memory-snapshot:v2:" + hashlib.sha256(
        json.dumps([dict(item.as_record(), content=item.content, confidence=item.confidence)
                    for item in admitted_candidates(admission)],
                   sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]

    def _for(split: Split) -> tuple[str, ...]:
        return tuple(
            sorted(r.case_id for r in TASK_RECORDS if r.split is split)
        )

    return ExperimentProtocol(
        protocol_version=PROTOCOL_VERSION,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        dataset_content_sha256=dataset_content_sha256,
        learning_case_ids=_for(Split.LEARNING),
        validation_case_ids=_for(Split.VALIDATION),
        held_out_case_ids=_for(Split.HELD_OUT_TEST),
        admission=admission,
        pairings=tuple(pairings),
        baseline=ArmSpec("baseline", False, "none", ()),
        treatment=ArmSpec(
            "treatment", True, snapshot_id, admission.admitted_ids
        ),
        metrics=EXPERIMENT_METRICS,
        stop_conditions=EXPERIMENT_STOP_CONDITIONS,
        repetitions_per_task=repetitions_per_task,
    )


def audit_pairings(
    pairings: Sequence[TaskPairing] = TASK_PAIRINGS,
    admission: AdmissionReport | None = None,
) -> tuple[tuple[str, str], ...]:
    """Return ``(code, detail)`` for every pairing problem found.

    The checks exist because each one silently invalidates the experiment:
    measuring a task whose source produced the Memory, using an excluded
    candidate, or leaving a category empty would each turn a controlled
    comparison into an uninterpretable one.
    """
    admission = admission or admit_candidates()
    admitted = set(admission.admitted_ids)
    problems: list[tuple[str, str]] = []
    by_id = {record.case_id: record for record in TASK_RECORDS}
    seen: set[str] = set()

    for pairing in pairings:
        if pairing.case_id in seen:
            problems.append(
                ("DUPLICATE_TASK", f"{pairing.case_id} is paired twice.")
            )
        seen.add(pairing.case_id)
        record = by_id.get(pairing.case_id)
        if record is None:
            problems.append(
                ("UNKNOWN_TASK", f"{pairing.case_id} is not a benchmark task.")
            )
            continue
        if record.split is Split.LEARNING:
            problems.append(
                (
                    "MEASURES_LEARNING_TASK",
                    f"{pairing.case_id} is a LEARNING task; measuring it would "
                    "score the treatment arm against its own source material.",
                )
            )
        if pairing.scenario is not record.transfer_scenario:
            problems.append(
                (
                    "SCENARIO_MISMATCH",
                    f"{pairing.case_id} declares "
                    f"{record.transfer_scenario.value} but is paired as "
                    f"{pairing.scenario.value}.",
                )
            )
        for candidate_id in pairing.candidate_ids:
            if candidate_id not in admitted:
                problems.append(
                    (
                        "USES_INADMISSIBLE_CANDIDATE",
                        f"{pairing.case_id} uses {candidate_id}, which is not "
                        "admitted.",
                    )
                )
        if pairing.scenario is TransferScenario.NONE and pairing.candidate_ids:
            problems.append(
                (
                    "NONE_SCENARIO_WITH_CANDIDATES",
                    f"{pairing.case_id} declares no transfer but injects "
                    "candidates.",
                )
            )
        if pairing.scenario is not TransferScenario.NONE and not (
            pairing.candidate_ids
        ):
            problems.append(
                (
                    "TRANSFER_SCENARIO_WITHOUT_CANDIDATES",
                    f"{pairing.case_id} declares a transfer scenario but "
                    "injects nothing.",
                )
            )

    measured = {item.case_id for item in pairings}
    expected = {
        record.case_id
        for record in TASK_RECORDS
        if record.split in {Split.VALIDATION, Split.HELD_OUT_TEST}
    }
    missing = sorted(expected - measured)
    if missing:
        problems.append(
            (
                "MEASURED_TASK_MISSING",
                "Measured tasks without a pairing: " + ", ".join(missing),
            )
        )

    scenarios = {item.scenario for item in pairings}
    for required in TransferScenario:
        if required not in scenarios:
            problems.append(
                (
                    "EMPTY_TRANSFER_CATEGORY",
                    f"No measured task declares {required.value}.",
                )
            )

    # Conflict is assessed per injection set: a group is only a conflict if
    # those candidates actually reach one task together.
    for pairing in pairings:
        if pairing.scenario is TransferScenario.NONE:
            continue
        set_assessment = assess_injection_set(
            pairing.case_id, pairing.candidate_ids
        )
        if set_assessment.verdict == ConflictVerdict.UNRESOLVED_CONFLICT.value:
            problems.append(
                (
                    "UNRESOLVED_CONFLICT_IN_INJECTION_SET",
                    f"{pairing.case_id} would inject mutually exclusive "
                    "guidance that cannot be separated by evidence: "
                    + ", ".join(set_assessment.unresolved_ids),
                )
            )
    return tuple(problems)


def assess_bank_conflicts(
    candidates: Sequence[CandidateMemory] = CANDIDATE_MEMORIES,
) -> InjectionSetAssessment:
    """Assess the *entire* admitted bank as one hypothetical injection set.

    No run injects the whole bank, but the answer matters: if the bank as a
    whole contains guidance the classifier cannot separate, then any deployment
    that retrieves from it without set-level scoping could hand the executor a
    contradiction. Reporting it keeps that risk visible instead of relying on
    every future caller to scope retrieval correctly.
    """
    report = admit_candidates(candidates)
    return assess_injection_set(
        "BANK_AS_WHOLE", report.admitted_ids, candidates=candidates
    )


def audit_injection_sets(
    pairings: Sequence[TaskPairing] = TASK_PAIRINGS,
) -> tuple[InjectionSetAssessment, ...]:
    """Assess every non-empty injection set with the production classifier."""
    return tuple(
        assess_injection_set(item.case_id, item.candidate_ids)
        for item in pairings
        if item.candidate_ids
    )


# ---------------------------------------------------------------------------
# Isolation verification
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArmIsolation:
    arm: str
    workspace: str
    store_path: str
    memory_enabled: bool
    seeded_logical_ids: tuple[str, ...]
    retrieved_logical_ids: tuple[str, ...]

    def as_record(self) -> dict[str, object]:
        return {
            "arm": self.arm,
            "workspace": self.workspace,
            "store_path": self.store_path,
            "memory_enabled": self.memory_enabled,
            "seeded_logical_ids": list(self.seeded_logical_ids),
            "retrieved_logical_ids": list(self.retrieved_logical_ids),
        }


@dataclass(frozen=True)
class IsolationReport:
    baseline: ArmIsolation
    treatment: ArmIsolation
    distinct_workspaces: bool
    distinct_stores: bool
    baseline_seeded_nothing: bool
    treatment_seeded_snapshot: bool
    no_cross_arm_retrieval: bool

    @property
    def fully_isolated(self) -> bool:
        return all(
            (
                self.distinct_workspaces,
                self.distinct_stores,
                self.baseline_seeded_nothing,
                self.treatment_seeded_snapshot,
                self.no_cross_arm_retrieval,
            )
        )

    def as_record(self) -> dict[str, object]:
        return {
            "baseline": self.baseline.as_record(),
            "treatment": self.treatment.as_record(),
            "distinct_workspaces": self.distinct_workspaces,
            "distinct_stores": self.distinct_stores,
            "baseline_seeded_nothing": self.baseline_seeded_nothing,
            "treatment_seeded_snapshot": self.treatment_seeded_snapshot,
            "no_cross_arm_retrieval": self.no_cross_arm_retrieval,
            "fully_isolated": self.fully_isolated,
        }


def _seed_arm(
    root: Path,
    arm: str,
    *,
    memory_enabled: bool,
    candidates: tuple[CandidateMemory, ...],
    query: str,
) -> ArmIsolation:
    """Run one arm's Memory setup in its own directory and store.

    The runtime-to-logical map is what keeps the trace honest: the store
    assigns its own IDs, so the report must not present a logical ID as a
    runtime ID.
    """
    with tempfile.TemporaryDirectory(
        prefix=f"memory-protocol-{arm}-",
        dir=root,
    ) as raw:
        workspace = Path(raw).resolve()
        store = MemoryStore(SQLiteStore(workspace))
        runtime_to_logical: dict[str, str] = {}
        if memory_enabled:
            for candidate in candidates:
                record = store.add_memory(
                    MemoryCandidate(
                        memory_type=candidate.memory_type,
                        title=candidate.title,
                        content=candidate.content,
                        tags=list(candidate.tags),
                        source_trace_id=candidate.source_run_id,
                        confidence=candidate.confidence,
                    )
                )
                if record.status is MemoryStatus.ACTIVE:
                    runtime_to_logical[record.id] = candidate.logical_id
        retrieved = (
            tuple(
                runtime_to_logical[item.memory.id]
                for item in store.search_memory(query, limit=5, scope="global")
                if item.memory.id in runtime_to_logical
            )
            if memory_enabled
            else ()
        )
        return ArmIsolation(
            arm=arm,
            workspace=str(workspace),
            store_path=str(workspace / ".minicode" / "minicode.db"),
            memory_enabled=memory_enabled,
            seeded_logical_ids=tuple(sorted(runtime_to_logical.values())),
            retrieved_logical_ids=retrieved,
        )


def verify_isolation(
    root: Path,
    *,
    candidates: Sequence[CandidateMemory] | None = None,
    query: str = "pytest verification workflow",
) -> IsolationReport:
    """Prove the two arms cannot contaminate one another.

    The baseline seeds nothing at all — not "seeds something but hides it" —
    so a retrieval surprise cannot come from the OFF arm's own store. The
    treatment arm seeds exactly the admitted snapshot. Each arm gets its own
    directory and therefore its own SQLite file.
    """
    admission = admit_candidates()
    admitted = (
        tuple(candidates)
        if candidates is not None
        else admitted_candidates(admission)
    )
    baseline = _seed_arm(
        root, "baseline", memory_enabled=False, candidates=(), query=query
    )
    treatment = _seed_arm(
        root,
        "treatment",
        memory_enabled=True,
        candidates=admitted,
        query=query,
    )
    baseline_ids = set(baseline.seeded_logical_ids) | set(
        baseline.retrieved_logical_ids
    )
    treatment_ids = set(treatment.seeded_logical_ids) | set(
        treatment.retrieved_logical_ids
    )
    return IsolationReport(
        baseline=baseline,
        treatment=treatment,
        distinct_workspaces=baseline.workspace != treatment.workspace,
        distinct_stores=baseline.store_path != treatment.store_path,
        baseline_seeded_nothing=not baseline.seeded_logical_ids,
        treatment_seeded_snapshot=bool(treatment.seeded_logical_ids),
        no_cross_arm_retrieval=not (baseline_ids & treatment_ids),
    )


__all__ = [
    "Admissibility",
    "AdmissionDecision",
    "AdmissionReport",
    "InjectionSetAssessment",
    "ArmIsolation",
    "ArmSpec",
    "CANDIDATE_MEMORIES",
    "CandidateMemory",
    "EXPERIMENT_METRICS",
    "EXPERIMENT_STOP_CONDITIONS",
    "ExperimentProtocol",
    "IsolationReport",
    "PROTOCOL_VERSION",
    "SourceVerification",
    "TASK_PAIRINGS",
    "TaskPairing",
    "admit_candidates",
    "admitted_candidates",
    "assess_bank_conflicts",
    "assess_injection_set",
    "audit_injection_sets",
    "audit_pairings",
    "build_protocol",
    "verify_isolation",
]
