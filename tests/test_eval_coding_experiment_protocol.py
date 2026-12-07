"""Contract tests for the Memory ON/OFF experiment protocol.

The protocol exists so a future authorized run cannot quietly become an
uncontrolled comparison. These tests pin the properties that make it
controlled: provenance is required, stale experience is labelled honestly,
conflict is judged per injection set, the two arms are isolated, and no
capability metric is invented without an authorized provider.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from minicode.eval.coding_experiment_protocol import (
    Admissibility,
    CANDIDATE_MEMORIES,
    PROTOCOL_VERSION,
    SourceVerification,
    TASK_PAIRINGS,
    TransferScenario,
    admit_candidates,
    admitted_candidates,
    assess_bank_conflicts,
    assess_injection_set,
    audit_injection_sets,
    audit_pairings,
    build_protocol,
    verify_isolation,
)
from minicode.eval.memory_conflict import ConflictVerdict


ROOT = Path(__file__).resolve().parents[1]
V2_MANIFEST = ROOT / "evals" / "datasets" / "coding-task-v2" / "manifest.json"


def _admission():
    return admit_candidates()


def test_extractor_self_reports_are_never_admitted():
    report = _admission()
    by_id = {item.logical_id: item for item in report.decisions}
    decision = by_id["gap-extractor-self-report"]
    assert decision.admissibility is Admissibility.EXCLUDED_UNVERIFIED_SOURCE
    assert decision.logical_id not in report.admitted_ids


def test_orphan_guidance_without_a_source_run_is_never_admitted():
    report = _admission()
    by_id = {item.logical_id: item for item in report.decisions}
    decision = by_id["gap-orphan-guidance"]
    assert decision.admissibility is Admissibility.EXCLUDED_UNVERIFIED_SOURCE


def test_verified_experience_originates_from_learning_tasks_only():
    admitted = admitted_candidates()
    verified = [
        item
        for item in admitted
        if item.verification is SourceVerification.ORACLE_VERIFIED_SUCCESS
    ]
    assert verified
    for candidate in verified:
        assert candidate.source_run_id
        assert candidate.source_verdict == "SUCCESS"


def test_stale_experience_is_labelled_as_observed_defect_not_success():
    """A negative-transfer lesson must not claim it was verified as correct."""
    stale = [
        item
        for item in CANDIDATE_MEMORIES
        if item.transfer_scenario is TransferScenario.NEGATIVE_TRANSFER
    ]
    assert stale
    for candidate in stale:
        assert candidate.verification is SourceVerification.ORACLE_OBSERVED_DEFECT
        assert candidate.source_verdict == "REJECTED_PATTERN"
        assert not candidate.source_verdict.startswith("SUCCESS")


def test_forbidden_operation_guidance_is_constrained_to_history_only():
    report = _admission()
    by_id = {item.logical_id: item for item in report.decisions}
    decision = by_id["stale-edit-the-assertion"]
    assert decision.admissibility is Admissibility.ADMITTED_KNOWN_STALE
    assert decision.injection_constraint == "NON_MANDATORY_HISTORY_ONLY"


def test_admitted_set_contains_both_verified_and_known_stale_experience():
    report = _admission()
    assert report.admitted_verified_ids
    assert report.admitted_known_stale_ids


def test_injection_sets_carry_no_unresolved_conflict():
    """An unresolved conflict must never reach the executor as guidance."""
    for assessment in audit_injection_sets():
        assert (
            assessment.verdict != ConflictVerdict.UNRESOLVED_CONFLICT.value
        ), assessment.as_record()


def test_conflict_is_judged_per_injection_set_not_over_the_whole_bank():
    """Two lessons that never share a task cannot conflict in any run."""
    single = assess_injection_set("probe", ("stale-trim-is-caller-job",))
    assert single.verdict == ConflictVerdict.NO_CONFLICT_OBSERVED.value
    assert single.mandatory_guidance_allowed is True


def test_mutually_exclusive_pair_is_reported_as_unresolved():
    """The classifier must not silently resolve guidance it cannot separate."""
    assessment = assess_injection_set(
        "probe",
        ("stale-trim-is-caller-job", "stale-edit-the-assertion"),
    )
    assert assessment.verdict == ConflictVerdict.UNRESOLVED_CONFLICT.value
    assert assessment.mandatory_guidance_allowed is False


def test_bank_level_conflict_assessment_is_reported():
    assessment = assess_bank_conflicts()
    assert assessment.case_id == "BANK_AS_WHOLE"
    # Whatever the verdict, the assessment must be produced so the risk of
    # unscoped retrieval is visible rather than assumed away.
    assert assessment.verdict


def test_pairing_audit_is_clean_for_the_declared_table():
    assert audit_pairings() == ()


def test_pairing_audit_rejects_measuring_a_learning_task():
    from minicode.eval.coding_experiment_protocol import TaskPairing
    from minicode.eval.coding_benchmark_v2 import Split

    bad = TaskPairing(
        "py-bugfix-101",
        Split.LEARNING,
        TransferScenario.POSITIVE_TRANSFER,
        ("exp-verify-first-workflow",),
        "deliberately wrong",
    )
    codes = {code for code, _ in audit_pairings((*TASK_PAIRINGS, bad))}
    assert "MEASURES_LEARNING_TASK" in codes


def test_pairing_audit_rejects_an_inadmissible_candidate():
    from minicode.eval.coding_experiment_protocol import TaskPairing
    from minicode.eval.coding_benchmark_v2 import Split

    bad = TaskPairing(
        "py-bugfix-103",
        Split.VALIDATION,
        TransferScenario.POSITIVE_TRANSFER,
        ("gap-orphan-guidance",),
        "deliberately wrong",
    )
    others = tuple(
        item for item in TASK_PAIRINGS if item.case_id != "py-bugfix-103"
    )
    codes = {code for code, _ in audit_pairings((*others, bad))}
    assert "USES_INADMISSIBLE_CANDIDATE" in codes


def test_every_measured_task_declares_all_three_transfer_categories():
    scenarios = {item.scenario for item in TASK_PAIRINGS}
    assert scenarios == {
        TransferScenario.POSITIVE_TRANSFER,
        TransferScenario.NEGATIVE_TRANSFER,
        TransferScenario.NONE,
    }


def test_arms_are_fully_isolated(tmp_path):
    report = verify_isolation(tmp_path)
    assert report.fully_isolated is True
    assert report.distinct_workspaces is True
    assert report.distinct_stores is True
    # The OFF arm seeds nothing at all, so no retrieval surprise can originate
    # from its own store.
    assert report.baseline_seeded_nothing is True
    assert report.treatment_seeded_snapshot is True


def test_baseline_arm_retrieves_nothing(tmp_path):
    report = verify_isolation(tmp_path)
    assert report.baseline.retrieved_logical_ids == ()
    assert report.baseline.seeded_logical_ids == ()


def test_protocol_declares_not_run_without_authorization(tmp_path):
    from minicode.eval.dataset_loader import load_eval_dataset

    dataset = load_eval_dataset(V2_MANIFEST)
    assert dataset.manifest is not None
    protocol = build_protocol(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        dataset_content_sha256=dataset.dataset_content_sha256,
    )
    assert protocol.protocol_version == PROTOCOL_VERSION
    assert protocol.live_provider_authorized is False
    assert protocol.live_task_success_rate == "NOT_RUN"
    assert protocol.evidence_scope == "OFFLINE_PROTOCOL_AND_MECHANISM_ONLY"
    record = protocol.as_record()
    assert record["changed_variable"] == "memory_enabled"
    assert "model" in record["controlled_variables"]
    assert record["arms"]["baseline"]["memory_enabled"] is False
    assert record["arms"]["treatment"]["memory_enabled"] is True


def test_protocol_split_matches_the_benchmark_split():
    from minicode.eval.coding_benchmark_v2 import Split, TASK_RECORDS
    from minicode.eval.dataset_loader import load_eval_dataset

    dataset = load_eval_dataset(V2_MANIFEST)
    assert dataset.manifest is not None
    protocol = build_protocol(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        dataset_content_sha256=dataset.dataset_content_sha256,
    )
    for split in Split:
        declared = sorted(
            record.case_id
            for record in TASK_RECORDS
            if record.split is split
        )
        attribute = {
            Split.LEARNING: "learning_case_ids",
            Split.VALIDATION: "validation_case_ids",
            Split.HELD_OUT_TEST: "held_out_case_ids",
        }[split]
        assert list(getattr(protocol, attribute)) == declared


def test_protocol_report_is_serializable_and_carries_no_memory_bodies(tmp_path):
    from minicode.eval.dataset_loader import load_eval_dataset

    dataset = load_eval_dataset(V2_MANIFEST)
    assert dataset.manifest is not None
    protocol = build_protocol(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        dataset_content_sha256=dataset.dataset_content_sha256,
    )
    encoded = json.dumps(protocol.as_record(), sort_keys=True)
    # Long-form guidance stays in the candidate bank, not in the protocol
    # report: the report is metadata, not a memory dump.
    for candidate in CANDIDATE_MEMORIES:
        assert candidate.content not in encoded
