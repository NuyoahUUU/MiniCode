"""Contract tests for the coding-benchmark budget-enforcement audit.

The audit exists because "the budget is written in the manifest" and "the
runner obeys the budget" are different claims. These tests pin the measured
findings so a future change that closes a gap — or opens a new one — has to
update this contract deliberately.
"""

from __future__ import annotations

from pathlib import Path

from minicode.eval.coding_budget_audit import (
    Enforcement,
    audit_budget_enforcement,
)


ROOT = Path(__file__).resolve().parents[1]
V2_MANIFEST = ROOT / "evals" / "datasets" / "coding-task-v2" / "manifest.json"
V1_MANIFEST = ROOT / "evals" / "datasets" / "coding-task-v1" / "manifest.json"


def _by_field(report):
    return {finding.field: finding for finding in report.findings}


def test_step_budget_is_enforced_by_the_runner():
    report = audit_budget_enforcement(V2_MANIFEST)
    finding = _by_field(report)["max_steps"]
    assert finding.enforcement is Enforcement.ENFORCED
    assert "stopped after" in finding.evidence


def test_wall_time_budget_bounds_oracle_execution():
    report = audit_budget_enforcement(V2_MANIFEST)
    finding = _by_field(report)["max_wall_time_seconds"]
    assert finding.enforcement is Enforcement.ENFORCED


def test_output_byte_budget_bounds_oracle_capture():
    report = audit_budget_enforcement(V2_MANIFEST)
    finding = _by_field(report)["max_output_bytes"]
    assert finding.enforcement is Enforcement.ENFORCED


def test_model_call_cap_is_measured_as_enforced():
    """A tightened cap must stop the real coding path before another send."""
    report = audit_budget_enforcement(V2_MANIFEST)
    finding = _by_field(report)["max_model_calls"]
    assert finding.enforcement is Enforcement.ENFORCED
    assert "max_model_calls" not in report.gap_fields


def test_budget_exhaustion_reporting_is_measured():
    """A step-starved trial must retain an explicit budget termination."""
    report = audit_budget_enforcement(V2_MANIFEST)
    finding = _by_field(report)["budget_exhausted_reporting"]
    assert finding.enforcement is Enforcement.ENFORCED


def test_audit_report_records_the_declared_budget_it_probed():
    report = audit_budget_enforcement(V2_MANIFEST)
    assert report.declared_budget["max_steps"] >= 1
    assert report.probe_case_id == "py-bugfix-101"
    record = report.as_record()
    assert record["contract_version"] == "minicode-coding-budget-audit-v1"
    assert record["has_gaps"] is False


def test_audit_is_read_only_and_repeatable():
    first = audit_budget_enforcement(V2_MANIFEST)
    second = audit_budget_enforcement(V2_MANIFEST)
    assert first.as_record()["findings"] == second.as_record()["findings"]


def test_audit_also_runs_against_the_frozen_v1_dataset():
    """The same enforcement applies to the frozen v1 dataset."""
    report = audit_budget_enforcement(V1_MANIFEST, probe_case_id="py-bugfix-001")
    assert report.probe_case_id == "py-bugfix-001"
    assert _by_field(report)["max_steps"].enforcement is Enforcement.ENFORCED
    assert _by_field(report)["max_model_calls"].enforcement is (
        Enforcement.ENFORCED
    )
