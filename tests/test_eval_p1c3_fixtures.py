from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalAdapterId,
    EvalDatasetKind,
    EvalDatasetManifest,
    validate_eval_case,
)
from minicode.eval.dataset_loader import (
    LoadedEvalDataset,
    LoadedEvalSuite,
    LoadedFixtureFile,
    load_eval_source,
)
from minicode.eval.fixtures import EvalFixtureError, FixtureMaterializer
from minicode.eval.p1c3_fixtures import ArtifactCandidateFixture


def _case():
    return validate_eval_case(
        {
            "schema_version": 1,
            "case_id": "relevant-memory-top-k",
            "case_kind": "MEMORY_RETRIEVAL",
            "tags": ["memory"],
            "required_capabilities": [],
            "capability_classes": ["CURRENT_RUNTIME_CAPABILITY"],
            "fixture_ref": "scenarios.json",
            "task": "Retrieve the relevant repair procedure.",
            "query": "pytest repair",
            "top_k": 2,
            "expectation": {
                "relevant_logical_ids": ["memory-pytest-repair"],
                "irrelevant_logical_ids": ["memory-release-notes"],
                "conflicting_logical_ids": [],
                "expired_logical_ids": [],
                "expected_selected_logical_ids": ["memory-pytest-repair"],
            },
        }
    )


def test_artifact_fixture_rejects_multibyte_content_over_utf8_byte_limit():
    with pytest.raises(ValidationError):
        ArtifactCandidateFixture(
            logical_id="artifact-oversize",
            record_path="artifacts/oversize.txt",
            stored_sha256="a" * 64,
            record_present=True,
            file_state="PRESENT",
            content="界" * 21_846,
            dataset_stale=False,
        )


def _catalog(*, case_id="relevant-memory-top-k", path="inputs/query.txt"):
    return {
        "fixture_schema_version": 1,
        "scenario_kind": "MEMORY_RETRIEVAL",
        "scenarios": [
            {
                "case_id": case_id,
                "workspace_files": [
                    {"relative_path": path, "content": "pytest repair\n"}
                ],
                "records": [
                    {
                        "logical_id": "memory-pytest-repair",
                        "text": "Run the focused pytest before patching.",
                        "source_skill": "pytest-repair",
                        "dataset_expired": False,
                    },
                    {
                        "logical_id": "memory-release-notes",
                        "text": "Prepare release notes.",
                        "source_skill": "release-notes",
                        "dataset_expired": False,
                    },
                ],
            }
        ],
    }


def _dataset(catalog) -> LoadedEvalDataset:
    raw = (json.dumps(catalog, sort_keys=True) + "\n").encode("utf-8")
    fixture = LoadedFixtureFile(
        relative_path="scenarios.json",
        content=raw,
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )
    manifest = EvalDatasetManifest(
        dataset_id="memory-retrieval-test",
        dataset_version="1.0.0",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        eval_kind=EvalDatasetKind.MEMORY_RETRIEVAL,
        adapter_id=EvalAdapterId.MEMORY_RETRIEVAL_V1,
        case_schema_version=1,
        cases_path="cases.jsonl",
        fixture_root="fixtures",
        case_count=1,
        required_capabilities=(),
        dataset_content_sha256="0" * 64,
    )
    return LoadedEvalDataset(
        root=Path("/synthetic"),
        manifest=manifest,
        cases=(_case(),),
        fixture_files=(fixture,),
        dataset_content_sha256="0" * 64,
    )


def _dataset_for(case, catalog) -> LoadedEvalDataset:
    raw = (json.dumps(catalog, sort_keys=True) + "\n").encode("utf-8")
    fixture = LoadedFixtureFile(
        relative_path="scenarios.json",
        content=raw,
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
    )
    kind = case.case_kind
    manifest = EvalDatasetManifest(
        dataset_id=kind.value.lower().replace("_", "-"),
        dataset_version="1.0.0",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        eval_kind=kind,
        adapter_id=EvalAdapterId[f"{kind.value}_V1"],
        case_schema_version=1,
        cases_path="cases.jsonl",
        fixture_root="fixtures",
        case_count=1,
        required_capabilities=(),
        dataset_content_sha256="0" * 64,
    )
    return LoadedEvalDataset(
        root=Path("/synthetic"),
        manifest=manifest,
        cases=(case,),
        fixture_files=(fixture,),
        dataset_content_sha256="0" * 64,
    )


def _remaining_case_catalogs():
    common = {
        "schema_version": 1,
        "tags": [],
        "required_capabilities": [],
        "fixture_ref": "scenarios.json",
        "task": "Synthetic P1-C3 contract case.",
    }
    extraction = validate_eval_case(
        {
            **common,
            "case_id": "extraction-case",
            "case_kind": "MEMORY_EXTRACTION",
            "capability_classes": ["CURRENT_RUNTIME_CAPABILITY"],
            "active_skill": "pytest-repair",
            "persist_memory": True,
            "repeat_count": 1,
            "expectation": {
                "required_facts": [{"logical_id": "fact-one", "text": "fact one"}],
                "forbidden_facts": [],
                "expected_tool_flow": ["run_tests"],
                "expected_failure_types": [],
                "verification_commands": ["python -m pytest -q"],
                "expected_candidate_count": 1,
                "expected_write_count": 1,
                "provenance_required": True,
            },
        }
    )
    extraction_catalog = {
        "fixture_schema_version": 1,
        "scenario_kind": "MEMORY_EXTRACTION",
        "scenarios": [
            {
                "case_id": "extraction-case",
                "workspace_files": [],
                "source_trace_id": "trace-source-one",
                "agent_steps": [
                    {
                        "step_id": "step-run-test",
                        "tool_name": "run_tests",
                        "outcome": "SUCCEEDED",
                        "summary": "focused test passed",
                    }
                ],
            }
        ],
    }
    downstream_cohorts = [
        {
            "cohort": cohort,
            "expected_completion": False,
            "required_steps": [],
            "forbidden_steps": [],
            "expected_tool_sequence": [],
        }
        for cohort in (
            "NO_MEMORY",
            "RELEVANT_MEMORY",
            "IRRELEVANT_MEMORY",
            "CONFLICTING_MEMORY",
        )
    ]
    downstream = validate_eval_case(
        {
            **common,
            "case_id": "downstream-case",
            "case_kind": "MEMORY_DOWNSTREAM",
            "capability_classes": [
                "CURRENT_RUNTIME_CAPABILITY",
                "HARNESS_COUNTERFACTUAL",
            ],
            "expectation": {
                "cohort_origin": "HARNESS_COUNTERFACTUAL",
                "cohorts": downstream_cohorts,
                "completion_marker": "done",
                "allowed_tool_sequences": [["run_tests"]],
                "constraints": [],
            },
        }
    )
    downstream_catalog = {
        "fixture_schema_version": 1,
        "scenario_kind": "MEMORY_DOWNSTREAM",
        "scenarios": [
            {
                "case_id": "downstream-case",
                "workspace_files": [],
                "memory_records": [],
                "fixed_tool_returns": [
                    {"tool_name": "run_tests", "result_marker": "tests-passed"}
                ],
                "policy_markers": ["no-model-call"],
            }
        ],
    }
    compression = validate_eval_case(
        {
            **common,
            "case_id": "compression-case",
            "case_kind": "CONTEXT_COMPRESSION",
            "capability_classes": ["CURRENT_RUNTIME_CAPABILITY"],
            "max_summary_bytes": 512,
            "expectation": {
                "critical_facts": [{"logical_id": "fact-one", "text": "fact one"}],
                "active_constraints": [],
                "obsolete_constraints": [],
                "contradiction_pairs": [],
                "source_refs": [],
                "discardable_noise": [],
                "byte_comparison_contract": "UTF8_BYTES",
            },
        }
    )
    compression_catalog = {
        "fixture_schema_version": 1,
        "scenario_kind": "CONTEXT_COMPRESSION",
        "scenarios": [
            {
                "case_id": "compression-case",
                "workspace_files": [],
                "context_sections": [
                    {"logical_id": "section-one", "content": "fact one", "source_ref": None}
                ],
                "artifact_records": [],
            }
        ],
    }
    artifact = validate_eval_case(
        {
            **common,
            "case_id": "artifact-case",
            "case_kind": "ARTIFACT_REHYDRATION",
            "capability_classes": [
                "CURRENT_RUNTIME_CAPABILITY",
                "HARNESS_COUNTERFACTUAL",
            ],
            "expectation": {
                "gold_artifact_logical_id": "artifact-one",
                "selection_origin": "HARNESS_COUNTERFACTUAL",
                "expected_verifier_status": "HASH_MISMATCH",
                "read_allowed": False,
                "required_facts": [],
                "provenance_required": True,
            },
        }
    )
    artifact_catalog = {
        "fixture_schema_version": 1,
        "scenario_kind": "ARTIFACT_REHYDRATION",
        "scenarios": [
            {
                "case_id": "artifact-case",
                "workspace_files": [
                    {"relative_path": "artifacts/one.txt", "content": "actual body"}
                ],
                "artifacts": [
                    {
                        "logical_id": "artifact-one",
                        "record_path": "artifacts/one.txt",
                        "stored_sha256": "0" * 64,
                        "record_present": True,
                        "file_state": "PRESENT",
                        "content": "actual body",
                        "dataset_stale": False,
                    }
                ],
            }
        ],
    }
    parity_cohorts = [
        {
            "cohort": cohort,
            "expected_completion": True,
            "required_fact_ids": [],
            "required_tool_sequence": [],
        }
        for cohort in (
            "FULL_CONTEXT",
            "SUMMARY_ONLY",
            "SUMMARY_WITH_REHYDRATION",
        )
    ]
    parity = validate_eval_case(
        {
            **common,
            "case_id": "parity-case",
            "case_kind": "CONTEXT_COMPLETION_PARITY",
            "capability_classes": ["HARNESS_COUNTERFACTUAL"],
            "expectation": {
                "cohort_origin": "HARNESS_COUNTERFACTUAL",
                "cohorts": parity_cohorts,
                "constraints": [],
                "completion_marker": "done",
            },
        }
    )
    parity_catalog = {
        "fixture_schema_version": 1,
        "scenario_kind": "CONTEXT_COMPLETION_PARITY",
        "scenarios": [
            {
                "case_id": "parity-case",
                "workspace_files": [],
                "full_context_sections": [
                    {"logical_id": "section-full", "content": "full", "source_ref": None}
                ],
                "compression_input_sections": [
                    {"logical_id": "section-input", "content": "input", "source_ref": None}
                ],
                "artifacts": [],
                "fixed_tool_returns": [],
            }
        ],
    }
    return [
        (extraction, extraction_catalog, "MemoryExtractionScenario"),
        (downstream, downstream_catalog, "MemoryDownstreamScenario"),
        (compression, compression_catalog, "ContextCompressionScenario"),
        (artifact, artifact_catalog, "ArtifactRehydrationScenario"),
        (parity, parity_catalog, "ContextCompletionParityScenario"),
    ]


def test_p1c3_fixture_dispatcher_materializes_selected_case_in_isolation(tmp_path):
    workspace = None
    with FixtureMaterializer(temporary_root=tmp_path).materialize(
        _dataset(_catalog()),
        _case(),
    ) as materialized:
        workspace = materialized.workspace
        assert type(materialized.fixture).__name__ == "MemoryRetrievalScenario"
        assert materialized.fixture.case_id == _case().case_id
        assert (workspace / "inputs" / "query.txt").read_text() == "pytest repair\n"

    assert workspace is not None
    assert not workspace.exists()


def test_p1c3_fixture_catalog_rejects_missing_case():
    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(
            _dataset(_catalog(case_id="different-case")),
            _case(),
        ):
            pass

    assert captured.value.code == "fixture_case_missing"


def test_p1c3_fixture_catalog_rejects_workspace_path_escape():
    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(
            _dataset(_catalog(path="../escape.txt")),
            _case(),
        ):
            pass

    assert captured.value.code == "fixture_schema_invalid"


def test_p1c3_fixture_catalog_rejects_duplicate_scenario_ids():
    catalog = _catalog()
    catalog["scenarios"].append(catalog["scenarios"][0])

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(_dataset(catalog), _case()):
            pass

    assert captured.value.code == "fixture_schema_invalid"


def test_p1c3_fixture_catalog_rejects_unknown_candidate_fields():
    catalog = _catalog()
    catalog["scenarios"][0]["records"][0]["gold_relevance"] = True

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(_dataset(catalog), _case()):
            pass

    assert captured.value.code == "fixture_schema_invalid"


@pytest.mark.parametrize(
    ("case", "catalog", "expected_type"),
    _remaining_case_catalogs(),
)
def test_remaining_p1c3_fixture_catalogs_select_by_case_identity(
    case,
    catalog,
    expected_type,
):
    with FixtureMaterializer().materialize(
        _dataset_for(case, catalog),
        case,
    ) as materialized:
        assert type(materialized.fixture).__name__ == expected_type
        assert materialized.fixture.case_id == case.case_id


@pytest.mark.parametrize(
    "suite_name",
    ["memory-suite-v1.json", "context-suite-v1.json"],
)
def test_builtin_p1c3_cases_materialize_in_isolated_workspaces(
    tmp_path,
    suite_name,
):
    root = Path(__file__).resolve().parents[1]
    suite = load_eval_source(root / "evals" / suite_name)
    assert isinstance(suite, LoadedEvalSuite)
    seen_workspaces = set()

    for dataset in suite.datasets:
        for case in dataset.cases:
            workspace = None
            with FixtureMaterializer(temporary_root=tmp_path).materialize(
                dataset,
                case,
            ) as materialized:
                workspace = materialized.workspace
                assert materialized.fixture.case_id == case.case_id
                assert workspace not in seen_workspaces
                seen_workspaces.add(workspace)
            assert workspace is not None
            assert not workspace.exists()


@pytest.mark.parametrize("mismatch", ["gold-missing", "orphan-candidate"])
def test_retrieval_fixture_alignment_rejects_unclassified_or_missing_ids(
    mismatch,
):
    raw = _case().model_dump(mode="json")
    if mismatch == "gold-missing":
        raw["expectation"]["relevant_logical_ids"] = ["memory-missing"]
        raw["expectation"]["expected_selected_logical_ids"] = [
            "memory-missing"
        ]
    else:
        raw["expectation"]["irrelevant_logical_ids"] = []
    case = validate_eval_case(raw)

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(_dataset(_catalog()), case):
            pass

    assert captured.value.code == "fixture_case_alignment_invalid"


def test_artifact_fixture_alignment_requires_gold_candidate():
    case, catalog, _ = next(
        item
        for item in _remaining_case_catalogs()
        if item[0].case_kind is EvalDatasetKind.ARTIFACT_REHYDRATION
    )
    missing = deepcopy(catalog)
    missing["scenarios"][0]["artifacts"] = []

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(
            _dataset_for(case, missing),
            case,
        ):
            pass

    assert captured.value.code == "fixture_case_alignment_invalid"


def test_parity_fixture_alignment_requires_gold_candidate():
    original, catalog, _ = next(
        item
        for item in _remaining_case_catalogs()
        if item[0].case_kind is EvalDatasetKind.CONTEXT_COMPLETION_PARITY
    )
    raw = original.model_dump(mode="json")
    raw["expectation"]["gold_artifact_logical_id"] = "artifact-missing"
    case = validate_eval_case(raw)

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(
            _dataset_for(case, catalog),
            case,
        ):
            pass

    assert captured.value.code == "fixture_case_alignment_invalid"


@pytest.mark.parametrize("mismatch", ["gold-missing", "fixture-orphan"])
def test_context_fixture_alignment_rejects_source_ref_mismatch(mismatch):
    original, catalog, _ = next(
        item
        for item in _remaining_case_catalogs()
        if item[0].case_kind is EvalDatasetKind.CONTEXT_COMPRESSION
    )
    raw = original.model_dump(mode="json")
    changed = deepcopy(catalog)
    if mismatch == "gold-missing":
        raw["expectation"]["source_refs"] = ["artifact-declared"]
    else:
        changed["scenarios"][0]["context_sections"][0]["source_ref"] = (
            "artifact-orphan"
        )
    case = validate_eval_case(raw)

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(
            _dataset_for(case, changed),
            case,
        ):
            pass

    assert captured.value.code == "fixture_case_alignment_invalid"
