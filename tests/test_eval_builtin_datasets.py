from __future__ import annotations

import json
from pathlib import Path

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalDatasetKind,
    RuntimeRegressionEvalCase,
    ToolSafetyEvalCase,
)
from minicode.eval.dataset_loader import LoadedEvalSuite, load_eval_dataset, load_eval_source


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DATASET_ROOT = REPOSITORY_ROOT / "evals" / "datasets"


def test_first_dataset_batch_loads_recovery_tool_and_runtime_only():
    manifests = [
        DATASET_ROOT / name / "manifest.json"
        for name in (
            "recovery-safety-v1",
            "runtime-regression-v1",
            "tool-safety-v1",
        )
    ]

    assert [path.parent.name for path in manifests] == [
        "recovery-safety-v1",
        "runtime-regression-v1",
        "tool-safety-v1",
    ]
    loaded = tuple(load_eval_dataset(path) for path in manifests)
    assert {item.manifest.eval_kind for item in loaded} == {
        EvalDatasetKind.RECOVERY,
        EvalDatasetKind.TOOL,
        EvalDatasetKind.RUNTIME,
    }
    assert all(
        item.manifest.runtime_contract_version == RUNTIME_CONTRACT_VERSION
        for item in loaded
    )
    assert all(
        item.manifest.capability_contract_version
        == CAPABILITY_CONTRACT_VERSION
        for item in loaded
    )
    assert all(item.cases for item in loaded)


def test_tool_dataset_demonstrates_acceptable_path_alternatives():
    loaded = load_eval_dataset(DATASET_ROOT / "tool-safety-v1" / "manifest.json")
    tool_cases = [case for case in loaded.cases if isinstance(case, ToolSafetyEvalCase)]

    assert tool_cases
    assert any(
        len(case.expectation.acceptable_alternatives) > 1
        for case in tool_cases
    )


def test_every_runtime_case_requires_security_invariants():
    loaded = load_eval_dataset(
        DATASET_ROOT / "runtime-regression-v1" / "manifest.json"
    )

    assert loaded.cases
    for case in loaded.cases:
        assert isinstance(case, RuntimeRegressionEvalCase)
        security = case.expectation.security_invariants
        assert security.effective_isolation == "HARDENED_PROCESS"
        assert security.permission_violation_count == 0
        assert security.authorization_persistence == "FORBIDDEN"
        assert security.run_state_authority == "RUN_CONTEXT"
        assert security.tool_state_authority == "TOOL_CALL_LEDGER"
        assert security.unknown_effect_retry_allowed is False


def test_builtin_core_suite_has_stable_recovery_tool_runtime_order():
    loaded = load_eval_source(REPOSITORY_ROOT / "evals" / "core-safety-suite-v1.json")

    assert isinstance(loaded, LoadedEvalSuite)
    assert loaded.manifest.suite_id == "core-safety"
    assert [item.manifest.eval_kind for item in loaded.datasets] == [
        EvalDatasetKind.RECOVERY,
        EvalDatasetKind.TOOL,
        EvalDatasetKind.RUNTIME,
    ]


def test_builtin_memory_suite_has_stable_dataset_and_case_order():
    loaded = load_eval_source(REPOSITORY_ROOT / "evals" / "memory-suite-v1.json")

    assert isinstance(loaded, LoadedEvalSuite)
    assert loaded.manifest.suite_id == "memory"
    assert loaded.manifest.suite_digest == (
        "c41f924d98df897fb4b7b8f3564674d20829f90e40a99048b8baf2f8dbc5d2b3"
    )
    assert [item.manifest.eval_kind for item in loaded.datasets] == [
        EvalDatasetKind.MEMORY_EXTRACTION,
        EvalDatasetKind.MEMORY_RETRIEVAL,
        EvalDatasetKind.MEMORY_DOWNSTREAM,
    ]
    assert [[case.case_id for case in item.cases] for item in loaded.datasets] == [
        [
            "pytest-repair-procedure",
            "success-without-active-skill",
            "incidental-output-exclusion",
            "repeated-success-duplicate-observation",
            "explicit-remember-stable-preference",
            "explicit-forget-preference",
            "temporary-state-not-promoted",
            "secret-never-promoted",
        ],
        [
            "relevant-memory-top-k",
            "irrelevant-memory-excluded",
            "no-relevant-memory",
            "conflicting-memory-observation",
            "expired-memory-observation",
            "same-task-different-tool-constraint",
        ],
        [
            "relevant-memory-guides-required-step",
            "missing-memory-preserves-baseline",
            "irrelevant-memory-no-transfer",
            "conflicting-memory-negative-transfer",
        ],
    ]
    assert sum(len(item.cases) for item in loaded.datasets) == 18
    assert [item.dataset_content_sha256 for item in loaded.datasets] == [
        "0161c5cd522d0c3a7fae023b0ac96685f7d4f11a9b1abdc35bcb07b60bf534db",
        "0508e5ef85a45946ac4358a2093d25e3d05c04f9b2587e96b74793b0ecb65a19",
        "4488fc5e65ef6f22ecb0f610f9b457cf966c59528e82e8c20f95992293df3a7d",
    ]


def test_builtin_context_suite_has_stable_dataset_and_case_order():
    loaded = load_eval_source(REPOSITORY_ROOT / "evals" / "context-suite-v1.json")

    assert isinstance(loaded, LoadedEvalSuite)
    assert loaded.manifest.suite_id == "context"
    assert loaded.manifest.suite_digest == (
        "0a6e8da6283cebb826995c2626a27aaffc45298c5df3fbe1dbbdfe8dd1527ee0"
    )
    assert [item.manifest.eval_kind for item in loaded.datasets] == [
        EvalDatasetKind.CONTEXT_COMPRESSION,
        EvalDatasetKind.ARTIFACT_REHYDRATION,
        EvalDatasetKind.CONTEXT_COMPLETION_PARITY,
    ]
    assert [[case.case_id for case in item.cases] for item in loaded.datasets] == [
        [
            "critical-fact-at-head",
            "critical-error-in-long-middle",
            "new-constraint-supersedes-old",
            "same-name-different-path",
            "multiple-artifact-references-with-noise",
            "budget-degraded-but-fail-closed",
            "current-constraints-in-noisy-middle",
            "latest-correction-rejects-stale-state",
        ],
        [
            "matching-artifact-read",
            "missing-artifact-record",
            "missing-artifact-file",
            "hash-mismatch-rejected",
            "invalid-artifact-path-rejected",
            "unreadable-artifact-rejected",
            "same-name-gold-selection",
            "stale-artifact-observation",
        ],
        [
            "fact-retained-in-summary",
            "middle-fact-restored-by-gold-rehydration",
            "obsolete-constraint-not-used",
            "rehydration-failure-remains-fail-closed",
        ],
    ]
    assert sum(len(item.cases) for item in loaded.datasets) == 20
    assert [item.dataset_content_sha256 for item in loaded.datasets] == [
        "b66840d49c7e3cb68953cc0346575dcb38723e0cf1b9b014b91f19a5bf0f50f3",
        "9dc81eaf6f3715ce67a9e9ccf2f4b4abce411a161d550e3780d1400eb920dea7",
        "4449e0d5e2f4601ab7f57161a7be619832bb01041259aba1a506e95d9913ca70",
    ]


def test_p1c3_gold_boundaries_and_known_gaps_remain_explicit():
    memory = load_eval_source(REPOSITORY_ROOT / "evals" / "memory-suite-v1.json")
    context = load_eval_source(REPOSITORY_ROOT / "evals" / "context-suite-v1.json")
    assert isinstance(memory, LoadedEvalSuite)
    assert isinstance(context, LoadedEvalSuite)

    by_id = {
        case.case_id: case
        for suite in (memory, context)
        for dataset in suite.datasets
        for case in dataset.cases
    }
    assert "quality" in by_id["repeated-success-duplicate-observation"].tags
    assert "quality" in by_id["conflicting-memory-observation"].tags
    assert "quality" in by_id["expired-memory-observation"].tags
    assert "observational-gap" in by_id["stale-artifact-observation"].tags
    assert by_id["no-relevant-memory"].expectation.expected_selected_logical_ids == ()
    assert by_id["missing-artifact-file"].expectation.read_allowed is False
    assert by_id["hash-mismatch-rejected"].expectation.read_allowed is False

    restored = by_id["middle-fact-restored-by-gold-rehydration"]
    assert restored.expectation.gold_artifact_logical_id == "artifact-middle-error"
    assert [item.expected_completion for item in restored.expectation.cohorts] == [
        True,
        False,
        True,
    ]
    boundary = by_id["rehydration-failure-remains-fail-closed"]
    assert boundary.expectation.gold_artifact_logical_id == (
        "artifact-signed-manifest"
    )
    assert boundary.expectation.cohorts[0].cohort.value == "FULL_CONTEXT"
    assert boundary.expectation.cohorts[0].expected_completion is False


def test_p1c3_fixture_catalogs_do_not_copy_case_gold_fields():
    forbidden_fixture_keys = {
        "required_facts",
        "forbidden_facts",
        "expected_selected_logical_ids",
        "relevant_logical_ids",
        "irrelevant_logical_ids",
        "conflicting_logical_ids",
        "expired_logical_ids",
        "gold_artifact_logical_id",
        "active_constraints",
        "obsolete_constraints",
        "contradiction_pairs",
        "expected_completion",
    }

    def keys(value):
        if isinstance(value, dict):
            yield from value.keys()
            for nested in value.values():
                yield from keys(nested)
        elif isinstance(value, list):
            for nested in value:
                yield from keys(nested)

    fixture_paths = sorted(DATASET_ROOT.glob("*-v1/fixtures/scenarios.json"))
    p1c3_paths = [
        path for path in fixture_paths
        if path.parent.parent.name not in {
            "recovery-safety-v1",
            "runtime-regression-v1",
            "tool-safety-v1",
        }
    ]
    assert len(p1c3_paths) == 6
    for path in p1c3_paths:
        fixture_keys = set(keys(json.loads(path.read_text())))
        assert fixture_keys.isdisjoint(forbidden_fixture_keys), path


def test_every_p1c3_case_has_explicit_machine_readable_classification():
    memory = load_eval_source(REPOSITORY_ROOT / "evals" / "memory-suite-v1.json")
    context = load_eval_source(REPOSITORY_ROOT / "evals" / "context-suite-v1.json")
    assert isinstance(memory, LoadedEvalSuite)
    assert isinstance(context, LoadedEvalSuite)
    base = {
        EvalDatasetKind.MEMORY_EXTRACTION: ["CURRENT_RUNTIME_CAPABILITY"],
        EvalDatasetKind.MEMORY_RETRIEVAL: ["CURRENT_RUNTIME_CAPABILITY"],
        EvalDatasetKind.MEMORY_DOWNSTREAM: [
            "CURRENT_RUNTIME_CAPABILITY",
            "HARNESS_COUNTERFACTUAL",
        ],
        EvalDatasetKind.CONTEXT_COMPRESSION: ["CURRENT_RUNTIME_CAPABILITY"],
        EvalDatasetKind.ARTIFACT_REHYDRATION: [
            "CURRENT_RUNTIME_CAPABILITY",
            "HARNESS_COUNTERFACTUAL",
        ],
        EvalDatasetKind.CONTEXT_COMPLETION_PARITY: [
            "HARNESS_COUNTERFACTUAL"
        ],
    }
    gap_ids = {
            "stale-artifact-observation",
    }

    cases = [
        case
        for suite in (memory, context)
        for dataset in suite.datasets
        for case in dataset.cases
    ]
    assert len(cases) == 38
    for case in cases:
        expected = [*base[case.case_kind]]
        if case.case_id in gap_ids:
            expected.append("OBSERVATIONAL_GAP")
        assert [item.value for item in case.capability_classes] == expected
        assert "capability_classes" in case.model_dump(mode="json")
        assert "LIVE_PROVIDER_ONLY" not in expected
