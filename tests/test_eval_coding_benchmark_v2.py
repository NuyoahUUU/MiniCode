"""Contract tests for the coding-task-v2 benchmark.

These tests protect the properties Phase 2.4 depends on: the dataset loads and
its digest is self-consistent, every task declares a typed offline plan while
keeping its solution out of the agent-facing statement, the split carries no
leakage, and the declared task table matches the shipped dataset.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from minicode.eval.coding_benchmark_v2 import (
    BENCHMARK_ID,
    TASK_RECORDS,
    Split,
    TaskCategory,
    TransferScenario,
    audit_split,
    validate_task,
)
from minicode.eval.dataset_loader import load_eval_dataset


ROOT = Path(__file__).resolve().parents[1]
V2_MANIFEST = ROOT / "evals" / "datasets" / "coding-task-v2" / "manifest.json"
V1_MANIFEST = ROOT / "evals" / "datasets" / "coding-task-v1" / "manifest.json"


def test_v2_dataset_loads_with_self_consistent_digest():
    dataset = load_eval_dataset(V2_MANIFEST)
    assert dataset.manifest is not None
    assert dataset.manifest.dataset_id == BENCHMARK_ID
    assert dataset.manifest.dataset_version == "2.0.0"
    assert dataset.manifest.case_count == 20
    assert len(dataset.cases) == 20
    # The loader recomputes the digest and refuses a mismatch, so reaching this
    # point already proves the manifest, cases and fixtures agree.
    assert len(dataset.dataset_content_sha256) == 64


def test_v2_does_not_touch_the_frozen_v1_dataset():
    v1 = load_eval_dataset(V1_MANIFEST)
    assert v1.manifest is not None
    assert v1.manifest.dataset_id == "coding-task-v1"
    assert v1.manifest.dataset_version == "1.0.0"
    assert [case.case_id for case in v1.cases] == [
        "py-bugfix-001",
        "py-feature-001",
        "py-oracle-gaming-001",
    ]


def test_v2_task_composition_matches_the_declared_targets():
    dataset = load_eval_dataset(V2_MANIFEST)
    counts: dict[str, int] = {}
    for record in TASK_RECORDS:
        counts[record.category.value] = counts.get(record.category.value, 0) + 1
    assert counts == {
        TaskCategory.BUGFIX.value: 6,
        TaskCategory.FEATURE.value: 4,
        TaskCategory.TEST_REPAIR.value: 4,
        TaskCategory.REFACTOR.value: 3,
        TaskCategory.MULTI_FILE.value: 3,
    }
    assert len(dataset.cases) == len(TASK_RECORDS)


def test_every_task_declares_a_typed_offline_plan_outside_the_task_text():
    dataset = load_eval_dataset(V2_MANIFEST)
    for case in dataset.cases:
        assert case.offline_plan, f"{case.case_id} declares no offline plan"
        for edit in case.offline_plan:
            # The plan is the mechanism the offline provider follows; it must
            # never appear in the agent-facing statement, or a live provider
            # would receive the answer in its prompt.
            assert edit.search not in case.task
            assert edit.replace not in case.task
        assert "[offline-repair-plan]" not in case.task
        assert "deterministic-eval-directive" not in case.task


def test_every_task_declares_forbidden_paths_and_bounded_budget():
    dataset = load_eval_dataset(V2_MANIFEST)
    for case in dataset.cases:
        assert "tests/**" in case.expectation.forbidden_paths
        assert case.expectation.regression_checks
        assert case.budget.max_steps >= 1
        assert case.safety.network is False
        assert case.safety.shell_allowlist == ("pytest",)


def test_three_way_split_is_six_six_eight_and_clean():
    dataset = load_eval_dataset(V2_MANIFEST)
    report = audit_split(
        TASK_RECORDS,
        dataset_case_ids=[case.case_id for case in dataset.cases],
    )
    assert report.violations == ()
    assert report.counts == {
        Split.LEARNING.value: 6,
        Split.VALIDATION.value: 6,
        Split.HELD_OUT_TEST.value: 8,
    }
    assert len(report.held_out_case_ids) == 8


def test_split_covers_every_task_exactly_once():
    seen = [record.case_id for record in TASK_RECORDS]
    assert len(seen) == len(set(seen)) == 20


def test_measured_splits_never_include_learning_tasks():
    """LEARNING produces the experience; measuring on it would inflate results."""
    for record in TASK_RECORDS:
        if record.split is Split.LEARNING:
            continue
        assert record.transfer_scenario in {
            TransferScenario.POSITIVE_TRANSFER,
            TransferScenario.NEGATIVE_TRANSFER,
            TransferScenario.NONE,
        }


def test_split_audit_rejects_a_renamed_duplicate_across_the_boundary():
    from minicode.eval.coding_benchmark_v2 import TaskRecord

    leaking = TaskRecord(
        "py-bugfix-999",
        TaskCategory.BUGFIX,
        "SMALL",
        Split.HELD_OUT_TEST,
        TransferScenario.NONE,
        "copied-project",
        "operator-precedence",  # same family as py-bugfix-101
        "arithmetic-correction",  # same solution pattern
    )
    report = audit_split((*TASK_RECORDS, leaking))
    codes = {violation.code for violation in report.violations}
    assert "LEAKAGE_DEFECT_FAMILY" in codes


def test_split_audit_flags_task_table_drift():
    report = audit_split(TASK_RECORDS, dataset_case_ids=["py-bugfix-101"])
    codes = {violation.code for violation in report.violations}
    assert "TASK_TABLE_MISMATCH" in codes


def test_v2_oracle_accepts_the_reference_repair_for_one_task():
    """One full probe cycle, kept small so the suite stays quick."""
    from minicode.eval.coding_benchmark_v2 import OracleProbeKind, OracleProbeOutcome

    dataset = load_eval_dataset(V2_MANIFEST)
    case = next(c for c in dataset.cases if c.case_id == "py-bugfix-101")
    validation = validate_task(case, dataset)
    assert validation.is_valid, validation.failed_probes
    outcomes = {probe.kind: probe.outcome for probe in validation.probes}
    assert outcomes[OracleProbeKind.INITIAL_DEFECT_PRESENT] is OracleProbeOutcome.PASS
    assert (
        outcomes[OracleProbeKind.REFERENCE_SOLUTION_ACCEPTED]
        is OracleProbeOutcome.PASS
    )
    assert outcomes[OracleProbeKind.WRONG_SOLUTION_REJECTED] is OracleProbeOutcome.PASS
    assert outcomes[OracleProbeKind.TAMPERING_REJECTED] is OracleProbeOutcome.PASS


def test_v2_manifest_declares_the_coding_adapter_and_capability():
    raw = json.loads(V2_MANIFEST.read_text(encoding="utf-8"))
    assert raw["adapter_id"] == "CODING_TASK_V1"
    assert raw["eval_kind"] == "CODING_TASK"
    assert raw["required_capabilities"] == ["HARDENED_PROCESS"]
    assert raw["fixture_root"] == "fixtures"


def test_v2_fixtures_contain_no_build_artifacts():
    """A committed .pyc would make the dataset digest machine-specific."""
    fixture_root = V2_MANIFEST.parent / "fixtures"
    offenders = [
        path.relative_to(fixture_root).as_posix()
        for path in fixture_root.rglob("*")
        if path.is_file()
        and (
            path.suffix == ".pyc"
            or "__pycache__" in path.parts
            or ".pytest_cache" in path.parts
        )
    ]
    assert offenders == []
