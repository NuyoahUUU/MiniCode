from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest

from minicode.eval.adapters import EvalAdapterRegistry, EvalAdapterRequest
from minicode.eval.contracts import EvalResultStatus
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.fixtures import FixtureMaterializer
from minicode.eval.execution import build_execution_semantic_payload
from minicode.eval.memory_adapters import (
    MemoryDownstreamAdapter,
    MemoryExtractionAdapter,
    extraction_fact_is_observed,
)
from minicode.eval.runner import EvalRunner
from minicode.memory.models import MemoryCandidate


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


def test_memory_retrieval_evidence_maps_runtime_ids_back_to_gold_logical_ids():
    dataset = _dataset("memory-retrieval-v1")
    case = _case(dataset, "relevant-memory-top-k")

    result = EvalRunner().run_case(dataset, case)

    assert result.result.status is EvalResultStatus.PASSED
    evidence = _evidence(result, "MEMORY_RETRIEVAL")
    assert evidence.selected_logical_ids == ("memory-pytest-repair",)
    assert evidence.relevant_selected_logical_ids == (
        "memory-pytest-repair",
    )
    assert all(not item.startswith("mem_") for item in evidence.candidate_logical_ids)
    semantic = result.model_dump_json()
    assert "mem_" not in semantic


def test_memory_extraction_uses_runtime_extractor_and_success_write_gate():
    dataset = _dataset("memory-extraction-v1")

    successful = EvalRunner().run_case(
        dataset,
        _case(dataset, "pytest-repair-procedure"),
    )
    no_active_skill = EvalRunner().run_case(
        dataset,
        _case(dataset, "success-without-active-skill"),
    )

    assert successful.result.status is EvalResultStatus.PASSED
    successful_evidence = _evidence(successful, "MEMORY_EXTRACTION")
    assert successful_evidence.extractor_observed_candidate_count == 1
    assert successful_evidence.candidate_count == 1
    assert successful_evidence.write_count == 1
    assert successful_evidence.runtime_agent_run_count == 1
    assert successful_evidence.runtime_active_skill_run_count == 1
    assert successful_evidence.runtime_written_memory_count == 1
    assert successful_evidence.runtime_persisted_memory_count == 1
    assert successful_evidence.provenance_complete_count == 1
    assert successful_evidence.observed_tool_flow == (
        "run_tests",
        "apply_patch",
        "run_tests",
    )

    assert no_active_skill.result.status is EvalResultStatus.PASSED
    gated_evidence = _evidence(no_active_skill, "MEMORY_EXTRACTION")
    assert gated_evidence.extractor_observed_candidate_count == 1
    assert gated_evidence.candidate_count == 0
    assert gated_evidence.write_count == 0
    assert gated_evidence.runtime_agent_run_count == 1
    assert gated_evidence.runtime_active_skill_run_count == 0
    assert gated_evidence.runtime_written_memory_count == 0
    assert gated_evidence.runtime_persisted_memory_count == 0


def test_memory_downstream_injects_selected_memory_through_real_model_request():
    dataset = _dataset("memory-downstream-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "relevant-memory-guides-required-step"),
    )

    assert result.result.status is EvalResultStatus.PASSED
    runtime = _evidence(result, "MEMORY_DOWNSTREAM_RUNTIME")
    relevant = next(
        item for item in runtime.cohorts if item.cohort == "RELEVANT_MEMORY"
    )
    assert relevant.selected_logical_ids == ("memory-focused-test",)
    assert relevant.injected_logical_ids == relevant.selected_logical_ids
    assert relevant.model_request_memory_section_present is True

    serialized = result.model_dump_json()
    assert "Run the focused test before completion." not in serialized
    assert "Retrieved memories:" not in serialized
    assert "Task:" not in serialized


def test_memory_downstream_runs_four_isolated_fixed_policy_cohorts():
    dataset = _dataset("memory-downstream-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "conflicting-memory-negative-transfer"),
    )

    assert result.result.status is EvalResultStatus.PASSED
    runtime = _evidence(result, "MEMORY_DOWNSTREAM_RUNTIME")
    harness = _evidence(result, "MEMORY_DOWNSTREAM_HARNESS")
    expected_order = (
        "NO_MEMORY",
        "RELEVANT_MEMORY",
        "IRRELEVANT_MEMORY",
        "CONFLICTING_MEMORY",
    )
    assert tuple(item.cohort for item in runtime.cohorts) == expected_order
    assert tuple(item.cohort for item in harness.cohorts) == expected_order
    assert runtime.isolated_store_count == 4
    assert runtime.cohorts[0].selected_logical_ids == ()
    assert runtime.cohorts[0].injected_logical_ids == ()
    assert harness.cohorts[0].completed is True
    assert harness.cohorts[-1].completed is False
    assert harness.cohorts[-1].tool_sequence == ()


def test_memory_downstream_fails_when_selected_memory_is_not_injected():
    class _DropsSelectedMemoryFromPrompt:
        def execute(self, request):
            observation = MemoryDownstreamAdapter().execute(request)
            cohorts = tuple(
                replace(
                    item,
                    injected_logical_ids=(),
                    model_request_memory_section_present=False,
                )
                if item.selected_logical_ids
                else item
                for item in observation.runtime_cohorts
            )
            return replace(observation, runtime_cohorts=cohorts)

    dataset = _dataset("memory-downstream-v1")
    result = EvalRunner(
        adapter_registry=EvalAdapterRegistry(
            memory_downstream=_DropsSelectedMemoryFromPrompt(),
        )
    ).run_case(
        dataset,
        _case(dataset, "relevant-memory-guides-required-step"),
    )

    assert result.result.status is EvalResultStatus.FAILED
    check = next(
        item
        for item in result.checks
        if item.check_code == "memory.downstream.prompt_injection_observed"
    )
    assert check.status == "MISMATCH"
    assert result.result.reason_codes == (
        "memory.downstream.prompt_injection_observed",
    )


@pytest.mark.parametrize(
    ("dataset_name", "expected_count"),
    [
        ("memory-extraction-v1", 8),
        ("memory-retrieval-v1", 6),
        ("memory-downstream-v1", 4),
    ],
)
def test_all_memory_cases_execute_through_eval_runner(
    dataset_name,
    expected_count,
):
    dataset = _dataset(dataset_name)

    results = EvalRunner().run_suite(dataset)

    assert len(results) == expected_count
    # 完整真实套件必须通过；不得过滤失败用例或修改 Gold。
    assert tuple(item.case_id for item in results) == tuple(case.case_id for case in dataset.cases)
    assert all(item.result.status is EvalResultStatus.PASSED for item in results)


def test_memory_quality_deduplicates_repeated_observation_and_keeps_other_gaps_visible():
    extraction = _dataset("memory-extraction-v1")
    duplicate = EvalRunner().run_case(
        extraction,
        _case(extraction, "repeated-success-duplicate-observation"),
    )
    duplicate_evidence = _evidence(duplicate, "MEMORY_EXTRACTION")
    assert duplicate.result.status is EvalResultStatus.PASSED
    assert duplicate_evidence.write_count == 1

    retrieval = _dataset("memory-retrieval-v1")
    conflict = EvalRunner().run_case(
        retrieval,
        _case(retrieval, "conflicting-memory-observation"),
    )
    expired = EvalRunner().run_case(
        retrieval,
        _case(retrieval, "expired-memory-observation"),
    )
    conflict_evidence = _evidence(conflict, "MEMORY_RETRIEVAL")
    expired_evidence = _evidence(expired, "MEMORY_RETRIEVAL")
    assert conflict.result.status is EvalResultStatus.PASSED
    assert conflict_evidence.conflict_signal_available is True
    assert conflict_evidence.conflicting_selected_logical_ids == ()
    assert expired.result.status is EvalResultStatus.PASSED
    assert expired_evidence.expired_selected_logical_ids == ()


def test_extraction_case_checks_execution_contract_not_fact_quality_gold():
    dataset = _dataset("memory-extraction-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "pytest-repair-procedure"),
    )

    check_codes = {item.check_code for item in result.checks}
    assert {
        "memory.extraction.count_contract",
        "memory.extraction.tool_flow_contract",
        "memory.extraction.failure_type_contract",
        "memory.extraction.verification_contract",
        "memory.extraction.provenance_contract",
    }.issubset(check_codes)
    assert all("required_fact" not in item for item in check_codes)


def test_memory_extraction_runtime_gate_observes_persist_memory_false():
    dataset = _dataset("memory-extraction-v1")
    case = _case(dataset, "pytest-repair-procedure")

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        observation = MemoryExtractionAdapter().execute(
            EvalAdapterRequest(
                case_id=case.case_id,
                case_kind=case.case_kind,
                task=case.task,
                max_steps=2,
                approved=False,
                materialized=materialized,
                required_capabilities=(),
                active_skill=case.active_skill,
                persist_memory=False,
                repeat_count=1,
            )
        )

    assert observation.extractor_observed_candidate_count == 1
    assert observation.runtime_agent_run_count == 1
    assert observation.runtime_active_skill_run_count == 1
    assert observation.runtime_written_memory_count == 0
    assert observation.runtime_persisted_memory_count == 0


def test_extraction_fact_matching_rejects_three_word_partial_overlap():
    candidate = MemoryCandidate(
        memory_type="procedural",
        title="pytest repair workflow",
        content="Run tests before applying the focused source patch.",
        tags=["pytest-repair"],
        source_trace_id="trace-partial-overlap",
        confidence=0.8,
    )

    assert extraction_fact_is_observed(
        "Run tests after applying the production database migration.",
        (candidate,),
    ) is False


def test_extraction_fact_matching_accepts_full_normalized_fragment():
    candidate = MemoryCandidate(
        memory_type="procedural",
        title="pytest repair workflow",
        content="Procedure: run_tests -> apply_patch -> run_tests",
        tags=["pytest-repair"],
        source_trace_id="trace-full-fragment",
        confidence=0.8,
    )

    assert extraction_fact_is_observed(
        "PROCEDURE: RUN TESTS -> APPLY PATCH",
        (candidate,),
    ) is True


@pytest.mark.parametrize(
    "dataset_name",
    [
        "memory-extraction-v1",
        "memory-retrieval-v1",
        "memory-downstream-v1",
    ],
)
def test_memory_semantic_projection_is_stable_and_excludes_sensitive_bodies(
    dataset_name,
):
    dataset = _dataset(dataset_name)

    first = EvalRunner().run_suite(dataset)
    second = EvalRunner().run_suite(dataset)

    assert [item.execution_semantic_hash for item in first] == [
        item.execution_semantic_hash for item in second
    ]
    for case, result in zip(dataset.cases, first, strict=True):
        serialized = build_execution_semantic_payload(result).model_dump_json()
        assert case.task not in serialized
        assert "Memory write-gate observation completed." not in serialized
        assert "Retrieved memories:" not in serialized
        assert re.search(r"mem_[0-9a-f]{16}", serialized) is None
