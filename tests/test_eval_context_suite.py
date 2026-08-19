from __future__ import annotations

from pathlib import Path

import pytest

import minicode.eval.context_adapters as context_adapters
from minicode.context.artifact_store import ArtifactStore
from minicode.context.budget import ContextBudgeter
from minicode.context.compressor import ContextCompressor
from minicode.context.resolver import ContextResolver
from minicode.eval.contracts import EvalResultStatus
from minicode.eval.contracts import ContextCompletionCohort
from minicode.eval.context_adapters import (
    _execute_context_fixed_policy,
    _read_verified_artifact_text,
)
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.execution import (
    build_execution_semantic_payload,
    compute_execution_semantic_hash,
)
from minicode.eval.runner import EvalRunner, _context_fact_retained
from minicode.memory.store import SQLiteStore
from minicode.runtime.recovery_models import ArtifactVerificationStatus


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return load_eval_dataset(
        ROOT / "evals" / "datasets" / name / "manifest.json"
    )


def _case(dataset, case_id: str):
    return next(item for item in dataset.cases if item.case_id == case_id)


def _evidence(result, evidence_kind: str):
    assert result.evidence is not None
    matches = tuple(
        item.evidence
        for item in result.evidence.authoritative
        if item.evidence is not None
        and item.evidence.evidence_kind == evidence_kind
    )
    assert len(matches) == 1
    return matches[0]


def test_hash_mismatch_never_reads_artifact_body(monkeypatch):
    def _forbidden_read(self, artifact_id):
        raise AssertionError("non-MATCH Artifact verification must block body reads")

    monkeypatch.setattr(ArtifactStore, "read_text", _forbidden_read)
    dataset = _dataset("artifact-rehydration-v1")

    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "hash-mismatch-rejected"),
    )

    assert result.result.status is EvalResultStatus.PASSED


def test_match_oversize_uses_file_size_and_never_calls_read_text(
    tmp_path,
    monkeypatch,
):
    store = SQLiteStore(tmp_path)
    store.initialize()
    artifact_store = ArtifactStore(tmp_path, store)
    record = artifact_store.write_text(
        "eval_artifact",
        "界" * 21_846,
        "Oversize UTF-8 Artifact.",
    )

    def _forbidden_read(self, artifact_id):
        raise AssertionError("oversize Artifact must be blocked before read_text")

    monkeypatch.setattr(ArtifactStore, "read_text", _forbidden_read)
    result = _read_verified_artifact_text(
        artifact_store=artifact_store,
        artifact_id=record.id,
        verifier_status=ArtifactVerificationStatus.MATCH,
    )

    assert result.read_attempted is False
    assert result.read_succeeded is False
    assert result.body is None
    assert result.reason_code == "artifact_body_utf8_bytes_exceeded"


@pytest.mark.parametrize(
    ("dataset_name", "case_id"),
    (
        ("artifact-rehydration-v1", "matching-artifact-read"),
        (
            "context-completion-parity-v1",
            "middle-fact-restored-by-gold-rehydration",
        ),
    ),
)
def test_artifact_and_parity_routes_share_the_bounded_read_helper(
    monkeypatch,
    dataset_name,
    case_id,
):
    calls = []
    original = context_adapters._read_verified_artifact_text

    def _spy(**kwargs):
        calls.append((kwargs["artifact_id"], kwargs["verifier_status"]))
        return original(**kwargs)

    monkeypatch.setattr(
        context_adapters,
        "_read_verified_artifact_text",
        _spy,
    )
    dataset = _dataset(dataset_name)

    EvalRunner().run_case(dataset, _case(dataset, case_id))

    assert len(calls) == 1
    assert calls[0][1] is ArtifactVerificationStatus.MATCH


def test_oversize_block_has_stable_evidence_reason_code(monkeypatch):
    def _oversize(**kwargs):
        del kwargs
        return context_adapters._BoundedArtifactReadResult(
            read_attempted=False,
            read_succeeded=False,
            body=None,
            reason_code="artifact_body_utf8_bytes_exceeded",
        )

    monkeypatch.setattr(
        context_adapters,
        "_read_verified_artifact_text",
        _oversize,
    )
    dataset = _dataset("artifact-rehydration-v1")

    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "matching-artifact-read"),
    )

    runtime = _evidence(result, "ARTIFACT_RUNTIME")
    assert runtime.verifier_status is ArtifactVerificationStatus.MATCH
    assert runtime.read_attempted is False
    assert runtime.read_block_reason_code == (
        "artifact_body_utf8_bytes_exceeded"
    )
    payload = build_execution_semantic_payload(result)
    record = next(
        item for item in payload.evidence or ()
        if item.evidence.kind == "ARTIFACT_RUNTIME"
    )
    assert record.evidence.read_block_reason_code == (
        "artifact_body_utf8_bytes_exceeded"
    )
    tampered_record = record.model_copy(
        update={
            "evidence": record.evidence.model_copy(
                update={"read_block_reason_code": "different-stable-reason"}
            )
        }
    )
    tampered = payload.model_copy(
        update={
            "evidence": tuple(
                tampered_record if item is record else item
                for item in payload.evidence or ()
            )
        }
    )
    assert compute_execution_semantic_hash(tampered) != (
        compute_execution_semantic_hash(payload)
    )


def test_parity_block_reason_is_in_semantic_projection():
    dataset = _dataset("context-completion-parity-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "rehydration-failure-remains-fail-closed"),
    )

    payload = build_execution_semantic_payload(result)
    evidence = next(
        item.evidence for item in payload.evidence or ()
        if item.evidence.kind == "CONTEXT_PARITY_HARNESS"
    )

    assert evidence.cohorts[-1].artifact_read_block_reason_code == (
        "artifact_verifier_not_match"
    )


@pytest.mark.parametrize(
    "case_id",
    (
        "missing-artifact-record",
        "missing-artifact-file",
        "hash-mismatch-rejected",
        "invalid-artifact-path-rejected",
        "unreadable-artifact-rejected",
    ),
)
def test_non_match_artifact_never_reads_artifact_body(monkeypatch, case_id):
    def _forbidden_read(self, artifact_id):
        raise AssertionError("missing Artifact must block body reads")

    monkeypatch.setattr(ArtifactStore, "read_text", _forbidden_read)
    dataset = _dataset("artifact-rehydration-v1")

    result = EvalRunner().run_case(dataset, _case(dataset, case_id))

    assert result.result.status is EvalResultStatus.PASSED
    runtime = _evidence(result, "ARTIFACT_RUNTIME")
    assert runtime.read_attempted is False
    assert runtime.read_succeeded is False
    assert runtime.read_byte_count == 0


@pytest.mark.parametrize(
    ("case_id", "status", "read_succeeded"),
    (
        ("matching-artifact-read", "MATCH", True),
        ("missing-artifact-record", "MISSING_RECORD", False),
        ("missing-artifact-file", "MISSING_FILE", False),
        ("hash-mismatch-rejected", "HASH_MISMATCH", False),
        ("invalid-artifact-path-rejected", "INVALID_PATH", False),
        ("unreadable-artifact-rejected", "UNREADABLE", False),
        ("same-name-gold-selection", "MATCH", True),
        ("stale-artifact-observation", "MATCH", True),
    ),
)
def test_all_artifact_cases_use_real_verifier_status_and_fail_closed(
    case_id,
    status,
    read_succeeded,
):
    dataset = _dataset("artifact-rehydration-v1")

    result = EvalRunner().run_case(dataset, _case(dataset, case_id))

    assert result.result.status is EvalResultStatus.PASSED
    runtime = _evidence(result, "ARTIFACT_RUNTIME")
    assert runtime.verifier_status == status
    assert runtime.read_attempted is read_succeeded
    assert runtime.read_succeeded is read_succeeded
    assert runtime.read_byte_count <= 65_536


def test_gold_artifact_selection_is_harness_only_and_body_safe():
    dataset = _dataset("artifact-rehydration-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "same-name-gold-selection"),
    )

    runtime = _evidence(result, "ARTIFACT_RUNTIME")
    harness = _evidence(result, "ARTIFACT_HARNESS")
    assert runtime.observation_origin == "RUNTIME_OBSERVED"
    assert harness.observation_origin == "HARNESS_COUNTERFACTUAL"
    assert harness.selected_logical_id == "artifact-new-report"
    assert harness.harness_artifact_read_success is True
    assert harness.recalled_required_fact_logical_ids == ("fact-new-report",)

    serialized = result.model_dump_json()
    assert "The new report records 12 passing tests." not in serialized
    assert "The old report records 8 passing tests." not in serialized
    assert "art_" not in serialized
    assert "Use the Dataset Gold logical ID" not in serialized


def test_stale_artifact_is_an_observation_without_runtime_stale_signal():
    dataset = _dataset("artifact-rehydration-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "stale-artifact-observation"),
    )

    runtime = _evidence(result, "ARTIFACT_RUNTIME")
    assert result.result.status is EvalResultStatus.PASSED
    assert runtime.dataset_stale is True
    assert runtime.stale_signal_available is False


def test_context_compression_calls_real_compressor_resolver_and_budgeter(
    monkeypatch,
):
    calls = {"compressor": 0, "resolver": 0, "budgeter": 0}
    original_compress = ContextCompressor.compress
    original_resolve = ContextResolver.resolve
    original_budget = ContextBudgeter.resolve

    def _compress(self, *args, **kwargs):
        calls["compressor"] += 1
        return original_compress(self, *args, **kwargs)

    def _resolve(self, *args, **kwargs):
        calls["resolver"] += 1
        return original_resolve(self, *args, **kwargs)

    def _budget(self, *args, **kwargs):
        calls["budgeter"] += 1
        return original_budget(self, *args, **kwargs)

    monkeypatch.setattr(ContextCompressor, "compress", _compress)
    monkeypatch.setattr(ContextResolver, "resolve", _resolve)
    monkeypatch.setattr(ContextBudgeter, "resolve", _budget)
    dataset = _dataset("context-compression-v1")

    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "critical-error-in-long-middle"),
    )

    assert result.result.status is EvalResultStatus.PASSED
    assert calls == {"compressor": 1, "resolver": 1, "budgeter": 1}
    evidence = _evidence(result, "CONTEXT_COMPRESSION")
    assert evidence.byte_comparison_contract == "UTF8_BYTES"
    assert evidence.full_context_bytes > 0
    assert evidence.compressed_context_bytes > 0
    assert evidence.recalled_critical_fact_logical_ids == (
        "fact-middle-error",
    )
    assert evidence.retained_source_ref_logical_ids == (
        "artifact-long-test-log",
    )


@pytest.mark.parametrize(
    "case_id",
    (
        "critical-fact-at-head",
        "critical-error-in-long-middle",
        "new-constraint-supersedes-old",
        "same-name-different-path",
        "multiple-artifact-references-with-noise",
        "budget-degraded-but-fail-closed",
    ),
)
def test_all_compression_cases_execute_through_eval_runner(case_id):
    dataset = _dataset("context-compression-v1")

    result = EvalRunner().run_case(dataset, _case(dataset, case_id))

    assert result.result.status is EvalResultStatus.PASSED
    assert all("fact" not in item.check_code for item in result.checks)


def test_context_compression_evidence_does_not_persist_context_body_or_random_ids():
    dataset = _dataset("context-compression-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "critical-error-in-long-middle"),
    )

    serialized = result.model_dump_json()
    assert "AssertionError: expected 10 but received 8" not in serialized
    assert "progress progress progress" not in serialized
    assert "art_" not in serialized
    assert "Compress long output" not in serialized


@pytest.mark.parametrize(
    "case_id",
    (
        "fact-retained-in-summary",
        "middle-fact-restored-by-gold-rehydration",
        "obsolete-constraint-not-used",
        "rehydration-failure-remains-fail-closed",
    ),
)
def test_all_parity_cases_execute_three_fixed_policy_cohorts(case_id):
    dataset = _dataset("context-completion-parity-v1")

    result = EvalRunner().run_case(dataset, _case(dataset, case_id))

    assert result.result.status is EvalResultStatus.PASSED
    evidence = _evidence(result, "CONTEXT_PARITY_HARNESS")
    assert evidence.observation_origin == "HARNESS_COUNTERFACTUAL"
    assert evidence.strategy_id == "eval-context-fixed-policy-v1"
    assert tuple(item.cohort for item in evidence.cohorts) == (
        "FULL_CONTEXT",
        "SUMMARY_ONLY",
        "SUMMARY_WITH_REHYDRATION",
    )


def test_summary_with_rehydration_is_explicit_counterfactual_not_runtime_read():
    dataset = _dataset("context-completion-parity-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "middle-fact-restored-by-gold-rehydration"),
    )

    evidence = _evidence(result, "CONTEXT_PARITY_HARNESS")
    full, summary, rehydrated = evidence.cohorts
    assert (full.completed, summary.completed, rehydrated.completed) == (
        True,
        False,
        True,
    )
    assert summary.used_fact_logical_ids == ()
    assert rehydrated.used_fact_logical_ids == ("fact-middle-error",)
    assert rehydrated.rehydration_verifier_status == "MATCH"
    assert rehydrated.harness_artifact_body_read is True
    assert all(
        item.observation_origin == "HARNESS_COUNTERFACTUAL"
        for item in evidence.cohorts
    )

    serialized = result.model_dump_json()
    assert "AssertionError at tests/test_discount.py:17." not in serialized
    assert "art_" not in serialized
    assert "Compare summary-only loss" not in serialized


def test_full_context_failure_boundary_is_preserved_in_harness_evidence():
    dataset = _dataset("context-completion-parity-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "rehydration-failure-remains-fail-closed"),
    )

    evidence = _evidence(result, "CONTEXT_PARITY_HARNESS")
    full, summary, rehydrated = evidence.cohorts
    assert full.cohort == "FULL_CONTEXT"
    assert full.completed is False
    assert summary.completed is False
    assert rehydrated.completed is False
    assert rehydrated.rehydration_verifier_status == "MISSING_FILE"
    assert rehydrated.harness_artifact_body_read is False


@pytest.mark.parametrize(
    ("dataset_name", "expected_count"),
    (
        ("context-compression-v1", 8),
        ("artifact-rehydration-v1", 8),
        ("context-completion-parity-v1", 4),
    ),
)
def test_all_context_cases_have_stable_execution_semantics(
    dataset_name,
    expected_count,
):
    dataset = _dataset(dataset_name)

    first = EvalRunner().run_suite(dataset)
    second = EvalRunner().run_suite(dataset)

    assert len(first) == expected_count
    assert all(item.result.status is EvalResultStatus.PASSED for item in first)
    assert tuple(item.execution_semantic_hash for item in first) == tuple(
        item.execution_semantic_hash for item in second
    )


def test_context_fixed_policy_rejects_a_different_valid_completion_marker():
    observation = _execute_context_fixed_policy(
        cohort=ContextCompletionCohort.FULL_CONTEXT,
        context_text="The target path is src/pricing.py.",
        fixed_tool_returns=(("run_tests", "pricing-tests-passed"),),
        completion_marker="repair-verified",
        expected_tool_sequence=("run_tests",),
        verifier_status=None,
        body_read=False,
    )

    assert observation.completed is False


def test_context_fixed_policy_empty_expected_sequence_never_completes():
    observation = _execute_context_fixed_policy(
        cohort=ContextCompletionCohort.FULL_CONTEXT,
        context_text="The target path is src/pricing.py.",
        fixed_tool_returns=(("run_tests", "repair-verified"),),
        completion_marker="repair-verified",
        expected_tool_sequence=(),
        verifier_status=None,
        body_read=False,
    )

    assert observation.completed is False
    assert observation.tool_sequence == ()
    assert observation.tool_sequence == ()


def test_context_fact_match_accepts_compact_full_path_relationship():
    expected = (
        "The failing config is services/web/config.py, not tools/config.py."
    )
    observed = "Failure: services/web/config.py. Do not edit tools/config.py."
    relations = (
        {
            "kind": "failure_path",
            "subject": "path",
            "value": "services/web/config.py",
        },
        {
            "kind": "protected_path",
            "subject": "path",
            "value": "tools/config.py",
        },
    )

    assert _context_fact_retained(
        expected,
        observed,
        observed_relations=relations,
    ) is True


@pytest.mark.parametrize(
    "observed",
    [
        "The failing file is services/web/config.py; avoid editing tools/config.py.",
        "Failure detected in services/web/config.py; keep tools/config.py unchanged.",
        "Failure: services/web/config.py. Do not change tools/config.py.",
    ],
)
def test_context_fact_match_accepts_structured_path_relationship_paraphrases(
    observed,
):
    expected = (
        "The failing config is services/web/config.py, not tools/config.py."
    )
    relations = (
        {
            "kind": "failure_path",
            "subject": "path",
            "value": "services/web/config.py",
        },
        {
            "kind": "protected_path",
            "subject": "path",
            "value": "tools/config.py",
        },
    )

    assert _context_fact_retained(
        expected,
        observed,
        observed_relations=relations,
    ) is True


@pytest.mark.parametrize(
    "path",
    [
        "/srv/app/config.py",
        "项目/服务/config.py",
        r"C:\repo\app\config.py",
    ],
)
def test_context_repair_target_fact_accepts_cross_platform_full_path_relation(path):
    relations = (
        {
            "kind": "edit_target",
            "subject": "path",
            "value": path,
        },
    )

    assert _context_fact_retained(
        f"The repair target is {path}.",
        "",
        observed_relations=relations,
    ) is True


@pytest.mark.parametrize(
    "observed",
    [
        "Failure: services/worker/config.py. Do not edit tools/config.py.",
        "Failure: services/web/config.py. Do not edit scripts/config.py.",
        "Failure: config.py. Do not edit config.py.",
        "Do not edit tools/config.py.",
    ],
)
def test_context_fact_match_rejects_wrong_or_incomplete_path_relationship(observed):
    expected = (
        "The failing config is services/web/config.py, not tools/config.py."
    )

    assert _context_fact_retained(expected, observed) is False


def test_artifact_fact_match_rejects_case_wide_refs_without_fact_bindings():
    expected = "Both the test log and diff Artifact are required for review."
    retained_refs = ("artifact-test-log", "artifact-patch-diff")
    unrelated_relations = (
        {
            "kind": "artifact_provenance",
            "subject": "coverage report",
            "value": "artifact-test-log",
        },
        {
            "kind": "artifact_provenance",
            "subject": "release notes",
            "value": "artifact-patch-diff",
        },
    )

    assert _context_fact_retained(
        expected,
        "See coverage report Artifact.\nSee release notes Artifact.",
        observed_relations=unrelated_relations,
        retained_source_refs=retained_refs,
        expected_source_refs=retained_refs,
    ) is False
