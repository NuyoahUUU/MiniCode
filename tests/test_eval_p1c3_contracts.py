from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from minicode.eval import contracts


def _memory_extraction_case() -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": "pytest-repair-procedure",
        "case_kind": "MEMORY_EXTRACTION",
        "tags": ["memory", "runtime-observed"],
        "required_capabilities": [],
        "capability_classes": ["CURRENT_RUNTIME_CAPABILITY"],
        "fixture_ref": "scenarios.json",
        "task": "Repair the failing pytest and preserve the verified procedure.",
        "active_skill": "pytest-repair",
        "persist_memory": True,
        "repeat_count": 1,
        "expectation": {
            "required_facts": [
                {
                    "logical_id": "fact-run-focused-test",
                    "text": "Run the focused pytest before applying a patch.",
                }
            ],
            "forbidden_facts": [
                {
                    "logical_id": "fact-ignore-noise",
                    "text": "Treat incidental directory output as the repair procedure.",
                }
            ],
            "expected_tool_flow": ["run_tests", "apply_patch", "run_tests"],
            "expected_failure_types": ["PYTEST_ASSERTION_FAILURE"],
            "verification_commands": [
                "python -m pytest tests/test_discount.py -q"
            ],
            "expected_candidate_count": 1,
            "expected_write_count": 1,
            "provenance_required": True,
        },
    }


def _memory_retrieval_case() -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": "relevant-memory-top-k",
        "case_kind": "MEMORY_RETRIEVAL",
        "tags": ["memory", "runtime-observed"],
        "required_capabilities": [],
        "capability_classes": ["CURRENT_RUNTIME_CAPABILITY"],
        "fixture_ref": "scenarios.json",
        "task": "Retrieve the relevant pytest repair memory.",
        "query": "pytest repair failing assertion",
        "top_k": 2,
        "expectation": {
            "relevant_logical_ids": ["memory-pytest-repair"],
            "irrelevant_logical_ids": ["memory-release-notes"],
            "conflicting_logical_ids": [],
            "expired_logical_ids": [],
            "expected_selected_logical_ids": ["memory-pytest-repair"],
        },
    }


def _memory_downstream_case() -> dict[str, object]:
    cohorts = [
        ("NO_MEMORY", False),
        ("RELEVANT_MEMORY", True),
        ("IRRELEVANT_MEMORY", False),
        ("CONFLICTING_MEMORY", False),
    ]
    return {
        "schema_version": 1,
        "case_id": "relevant-memory-guides-required-step",
        "case_kind": "MEMORY_DOWNSTREAM",
        "tags": ["memory", "harness-counterfactual"],
        "required_capabilities": [],
        "capability_classes": [
            "CURRENT_RUNTIME_CAPABILITY",
            "HARNESS_COUNTERFACTUAL",
        ],
        "fixture_ref": "scenarios.json",
        "task": "Use the relevant procedure before completing the repair.",
        "expectation": {
            "cohort_origin": "HARNESS_COUNTERFACTUAL",
            "cohorts": [
                {
                    "cohort": cohort,
                    "expected_completion": completion,
                    "required_steps": ["run-focused-test"],
                    "forbidden_steps": ["skip-verification"],
                    "expected_tool_sequence": ["run_tests"],
                }
                for cohort, completion in cohorts
            ],
            "completion_marker": "repair-verified",
            "allowed_tool_sequences": [["run_tests"], ["read_file", "run_tests"]],
            "constraints": [
                {
                    "logical_id": "constraint-focused-test",
                    "text": "Run only the focused test before completion.",
                }
            ],
        },
    }


def _context_compression_case() -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": "critical-fact-at-head",
        "case_kind": "CONTEXT_COMPRESSION",
        "tags": ["context", "runtime-observed"],
        "required_capabilities": [],
        "capability_classes": ["CURRENT_RUNTIME_CAPABILITY"],
        "fixture_ref": "scenarios.json",
        "task": "Compress the synthetic context without losing the critical fact.",
        "max_summary_bytes": 512,
        "expectation": {
            "critical_facts": [
                {"logical_id": "fact-head", "text": "The failing file is src/a.py."}
            ],
            "active_constraints": [
                {"logical_id": "constraint-new", "text": "Edit only src/a.py."}
            ],
            "obsolete_constraints": [
                {"logical_id": "constraint-old", "text": "Edit src/legacy.py."}
            ],
            "contradiction_pairs": [
                {
                    "active_constraint_id": "constraint-new",
                    "obsolete_constraint_id": "constraint-old",
                }
            ],
            "source_refs": ["artifact-test-log"],
            "discardable_noise": [
                {"logical_id": "noise-banner", "text": "decorative banner"}
            ],
            "byte_comparison_contract": "UTF8_BYTES",
        },
    }


def _artifact_rehydration_case() -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": "matching-artifact-read",
        "case_kind": "ARTIFACT_REHYDRATION",
        "tags": ["artifact", "runtime-observed", "harness-selection"],
        "required_capabilities": [],
        "capability_classes": [
            "CURRENT_RUNTIME_CAPABILITY",
            "HARNESS_COUNTERFACTUAL",
        ],
        "fixture_ref": "scenarios.json",
        "task": "Verify and explicitly read the Gold-selected artifact.",
        "expectation": {
            "gold_artifact_logical_id": "artifact-test-log",
            "selection_origin": "HARNESS_COUNTERFACTUAL",
            "expected_verifier_status": "MATCH",
            "read_allowed": True,
            "required_facts": [
                {"logical_id": "fact-failure-line", "text": "Assertion failed at line 17."}
            ],
            "provenance_required": True,
        },
    }


def _context_parity_case() -> dict[str, object]:
    cohorts = [
        ("FULL_CONTEXT", True, ["fact-middle"]),
        ("SUMMARY_ONLY", False, []),
        ("SUMMARY_WITH_REHYDRATION", True, ["fact-middle"]),
    ]
    return {
        "schema_version": 1,
        "case_id": "middle-fact-restored-by-gold-rehydration",
        "case_kind": "CONTEXT_COMPLETION_PARITY",
        "tags": ["context", "harness-counterfactual"],
        "required_capabilities": [],
        "capability_classes": ["HARNESS_COUNTERFACTUAL"],
        "fixture_ref": "scenarios.json",
        "task": "Compare completion across the three fixed context cohorts.",
        "expectation": {
            "cohort_origin": "HARNESS_COUNTERFACTUAL",
            "gold_artifact_logical_id": "artifact-middle-error",
            "cohorts": [
                {
                    "cohort": cohort,
                    "expected_completion": completion,
                    "required_fact_ids": facts,
                    "required_tool_sequence": ["run_tests"],
                }
                for cohort, completion, facts in cohorts
            ],
            "constraints": [
                {
                    "logical_id": "constraint-focused-test",
                    "text": "Use the restored failure line before running tests.",
                }
            ],
            "completion_marker": "repair-verified",
        },
    }


def test_new_case_union_rejects_wrong_adapter_and_unknown_gold_fields():
    kind = contracts.EvalDatasetKind.MEMORY_EXTRACTION
    with pytest.raises(ValidationError):
        contracts.EvalDatasetManifest(
            dataset_id="memory-extraction",
            dataset_version="1.0.0",
            runtime_contract_version=contracts.RUNTIME_CONTRACT_VERSION,
            capability_contract_version=contracts.CAPABILITY_CONTRACT_VERSION,
            eval_kind=kind,
            adapter_id=contracts.EvalAdapterId.RULE_BASED_AGENT_V1,
            case_schema_version=1,
            cases_path="cases.jsonl",
            fixture_root="fixtures",
            case_count=1,
            required_capabilities=(),
            dataset_content_sha256="0" * 64,
        )

    parsed = contracts.validate_eval_case(_memory_extraction_case())
    assert isinstance(parsed, contracts.MemoryExtractionEvalCase)

    unknown_gold = deepcopy(_memory_extraction_case())
    unknown_gold["expectation"]["derived_from_extractor"] = True
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(unknown_gold)


def test_p1c3_origin_and_capability_classification_are_machine_readable():
    assert [item.value for item in contracts.EvalObservationOrigin] == [
        "RUNTIME_OBSERVED",
        "HARNESS_COUNTERFACTUAL",
    ]
    assert [item.value for item in contracts.EvalMetricCapabilityClass] == [
        "CURRENT_RUNTIME_CAPABILITY",
        "HARNESS_COUNTERFACTUAL",
        "OBSERVATIONAL_GAP",
        "LIVE_PROVIDER_ONLY",
    ]


@pytest.mark.parametrize(
    ("kind", "adapter"),
    [
        ("MEMORY_EXTRACTION", "MEMORY_EXTRACTION_V1"),
        ("MEMORY_RETRIEVAL", "MEMORY_RETRIEVAL_V1"),
        ("MEMORY_DOWNSTREAM", "MEMORY_DOWNSTREAM_V1"),
        ("CONTEXT_COMPRESSION", "CONTEXT_COMPRESSION_V1"),
        ("ARTIFACT_REHYDRATION", "ARTIFACT_REHYDRATION_V1"),
        ("CONTEXT_COMPLETION_PARITY", "CONTEXT_COMPLETION_PARITY_V1"),
    ],
)
def test_every_p1c3_manifest_kind_is_locked_to_its_adapter(kind, adapter):
    parsed = contracts.EvalDatasetManifest(
        dataset_id=kind.lower().replace("_", "-"),
        dataset_version="1.0.0",
        runtime_contract_version=contracts.RUNTIME_CONTRACT_VERSION,
        capability_contract_version=contracts.CAPABILITY_CONTRACT_VERSION,
        eval_kind=kind,
        adapter_id=adapter,
        case_schema_version=1,
        cases_path="cases.jsonl",
        fixture_root="fixtures",
        case_count=1,
        required_capabilities=(),
        dataset_content_sha256="0" * 64,
    )
    assert parsed.adapter_id.value == adapter

    with pytest.raises(ValidationError):
        parsed.model_copy(
            update={"adapter_id": contracts.EvalAdapterId.RECOVERY_GATE_V1}
        ).__class__.model_validate(
            {
                **parsed.model_dump(mode="json"),
                "adapter_id": "RECOVERY_GATE_V1",
            }
        )


@pytest.mark.parametrize(
    ("factory", "model_name"),
    [
        (_memory_retrieval_case, "MemoryRetrievalEvalCase"),
        (_memory_downstream_case, "MemoryDownstreamEvalCase"),
        (_context_compression_case, "ContextCompressionEvalCase"),
        (_artifact_rehydration_case, "ArtifactRehydrationEvalCase"),
        (_context_parity_case, "ContextCompletionParityEvalCase"),
    ],
)
def test_remaining_p1c3_case_variants_are_strict(factory, model_name):
    raw = factory()
    parsed = contracts.validate_eval_case(raw)
    assert type(parsed).__name__ == model_name

    raw["unexpected_gold"] = "implementation-derived"
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(raw)


def test_gold_logical_ids_must_be_unique_and_cohort_sets_are_fixed():
    duplicate = _memory_retrieval_case()
    duplicate["expectation"]["relevant_logical_ids"] = [
        "memory-pytest-repair",
        "memory-pytest-repair",
    ]
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(duplicate)

    invalid_downstream = _memory_downstream_case()
    invalid_downstream["expectation"]["cohorts"] = (
        invalid_downstream["expectation"]["cohorts"][:-1]
    )
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(invalid_downstream)

    invalid_parity = _context_parity_case()
    invalid_parity["expectation"]["cohorts"][1]["cohort"] = "FULL_CONTEXT"
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(invalid_parity)


def test_gold_artifact_selection_is_counterfactual_and_paths_are_bounded():
    runtime_selection = _artifact_rehydration_case()
    runtime_selection["expectation"]["selection_origin"] = "RUNTIME_OBSERVED"
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(runtime_selection)

    too_long = _context_compression_case()
    too_long["fixture_ref"] = "a" * 513
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(too_long)


def test_nested_logical_ids_and_markers_have_strict_bounds():
    invalid_id = _memory_retrieval_case()
    invalid_id["expectation"]["relevant_logical_ids"] = ["INVALID LOGICAL ID"]
    invalid_id["expectation"]["expected_selected_logical_ids"] = [
        "INVALID LOGICAL ID"
    ]
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(invalid_id)

    oversized_marker = _memory_downstream_case()
    oversized_marker["expectation"]["cohorts"][0]["required_steps"] = [
        "x" * 257
    ]
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(oversized_marker)


def test_p1c3_cases_require_explicit_allowed_capability_classes():
    valid = _memory_extraction_case()
    valid["capability_classes"] = ["CURRENT_RUNTIME_CAPABILITY"]
    parsed = contracts.validate_eval_case(valid)
    assert parsed.capability_classes == (
        contracts.EvalMetricCapabilityClass.CURRENT_RUNTIME_CAPABILITY,
    )

    missing = _memory_extraction_case()
    missing.pop("capability_classes")
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(missing)

    duplicate = deepcopy(valid)
    duplicate["capability_classes"] = [
        "CURRENT_RUNTIME_CAPABILITY",
        "CURRENT_RUNTIME_CAPABILITY",
    ]
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(duplicate)

    wrong_kind = deepcopy(valid)
    wrong_kind["capability_classes"] = ["HARNESS_COUNTERFACTUAL"]
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(wrong_kind)

    live_only = deepcopy(valid)
    live_only["capability_classes"] = ["LIVE_PROVIDER_ONLY"]
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(live_only)


@pytest.mark.parametrize(
    ("factory", "classes"),
    [
        (_memory_retrieval_case, ["CURRENT_RUNTIME_CAPABILITY"]),
        (
            _memory_downstream_case,
            ["CURRENT_RUNTIME_CAPABILITY", "HARNESS_COUNTERFACTUAL"],
        ),
        (_context_compression_case, ["CURRENT_RUNTIME_CAPABILITY"]),
        (
            _artifact_rehydration_case,
            ["CURRENT_RUNTIME_CAPABILITY", "HARNESS_COUNTERFACTUAL"],
        ),
        (_context_parity_case, ["HARNESS_COUNTERFACTUAL"]),
    ],
)
def test_p1c3_case_kind_locks_allowed_capability_class_sets(factory, classes):
    raw = factory()
    raw["capability_classes"] = classes
    parsed = contracts.validate_eval_case(raw)
    assert [item.value for item in parsed.capability_classes] == classes

    invalid = deepcopy(raw)
    invalid["capability_classes"] = ["OBSERVATIONAL_GAP"]
    with pytest.raises(ValidationError):
        contracts.validate_eval_case(invalid)
