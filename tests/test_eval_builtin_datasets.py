from __future__ import annotations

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
    manifests = sorted(DATASET_ROOT.glob("*/manifest.json"))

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
