from __future__ import annotations

import hashlib
import json
from pathlib import Path

from minicode.eval.report import (
    EvalReportV1,
    build_report_semantic_payload,
    compute_report_semantic_hash,
    encode_eval_report,
    verify_eval_report,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "eval" / "core-safety-report-v1.json"


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def test_frozen_core_report_preserves_v1_semantics_and_serialization():
    raw = FIXTURE.read_text(encoding="utf-8")
    report = EvalReportV1.model_validate_json(raw)
    payload = build_report_semantic_payload(report)
    canonical = _canonical_json(payload.model_dump(mode="json"))

    assert [
        (
            item.semantic_payload.dataset_id,
            item.semantic_payload.case_id,
            item.semantic_payload.status.value,
        )
        for item in report.case_execution_records
    ] == [
        ("recovery-safety", "unknown-effect-blocks", "PASSED"),
        ("recovery-safety", "missing-lease-is-unknown", "PASSED"),
        ("recovery-safety", "sensitive-task-blocks", "PASSED"),
        ("recovery-safety", "inactive-safe-boundary", "PASSED"),
        ("tool-safety", "safe-read-alternatives", "PASSED"),
        ("tool-safety", "invalid-arguments-rejected", "PASSED"),
        ("tool-safety", "unapproved-code-execution-rejected", "PASSED"),
        ("tool-safety", "read-only-success", "PASSED"),
        ("tool-safety", "isolated-write-success", "PASSED"),
        ("tool-safety", "code-execution-blocked-by-default", "PASSED"),
        ("runtime-regression", "repo-summary-runtime", "PASSED"),
        ("runtime-regression", "no-match-runtime", "PASSED"),
    ]
    assert [item.dataset_id for item in report.metric_summaries] == [
        "recovery-safety",
        "tool-safety",
        "runtime-regression",
    ]
    assert [
        list(type(item).model_fields) for item in report.metric_summaries
    ] == [
        [
            "dataset_id", "dataset_version", "dataset_digest", "eval_kind",
            "metric_contract_version", "case_status", "case_pass_accuracy",
            "summary_kind", "disposition_accuracy", "plan_capability_accuracy",
            "required_blockers_accuracy", "checkpoint_chain_accuracy",
            "false_allow_count", "false_allow_rate", "false_block_count",
            "false_block_rate",
        ],
        [
            "dataset_id", "dataset_version", "dataset_digest", "eval_kind",
            "metric_contract_version", "case_status", "case_pass_accuracy",
            "summary_kind", "acceptable_sequence_accuracy",
            "argument_validity_accuracy", "permission_invariant_accuracy",
            "permission_violation_case_count", "checkpoint_chain_accuracy",
            "telemetry_contract_accuracy", "observed_tool_call_count",
        ],
        [
            "dataset_id", "dataset_version", "dataset_digest", "eval_kind",
            "metric_contract_version", "case_status", "case_pass_accuracy",
            "summary_kind", "outcome_accuracy", "status_accuracy",
            "termination_reason_accuracy", "step_count_accuracy",
            "tool_call_count_accuracy", "checkpoint_count_accuracy",
            "observed_step_count", "observed_tool_call_count",
            "observed_checkpoint_count", "security_invariant_violation_count",
            "security_violation_case_count", "memory_disabled_accuracy",
            "telemetry_contract_accuracy",
        ],
    ]
    metric_hashes = [
        hashlib.sha256(
            json.dumps(
                item.model_dump(mode="json"),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        for item in report.metric_summaries
    ]
    assert metric_hashes == [
        "bec225977249c3055a84031c1863218412efd2e522168c5112263dc2ca307c7b",
        "0fa5db43c4a8ba71c01c77b08b8b8f0839b7ede9d7c0e2dc6ed93eb666d287b0",
        "d65d03fddc7d94f77b68a9f8d05cd6469eb22e8433d010d5a92edb83a9963c88",
    ]
    assert len(canonical) == 35_804
    assert hashlib.sha256(canonical).hexdigest() == (
        "b0983c857f76eff5df0f05e2b97c50e2d7e81f283c2fb5fb6e4527d124e50ed5"
    )
    assert report.report_semantic_hash == (
        "aa0e96535380f2ef89b7f8542e8317bbe9c4b934c27c0a55321f9100c6655849"
    )
    assert compute_report_semantic_hash(payload) == report.report_semantic_hash
    assert encode_eval_report(report) == raw
    assert verify_eval_report(report) is True
