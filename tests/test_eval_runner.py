from __future__ import annotations

import os
from pathlib import Path

import pytest

import minicode.eval as eval_api
import minicode.eval.execution as execution_api
from minicode.eval.adapters import EvalAdapterRegistry, RecoveryGateAdapter
from minicode.eval.contracts import EvalCapability, EvalResultStatus
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.evidence import EvalEvidenceSource
from minicode.eval.execution import EvalCaseCheckStatus
from minicode.trace.validation import TelemetryValidationStatus
from minicode.eval.runner import EvalRunner, compute_execution_semantic_hash


ROOT = Path(__file__).parents[1]


def _dataset(name: str):
    return load_eval_dataset(
        ROOT / "evals" / "datasets" / name / "manifest.json"
    )


def _case(dataset, case_id: str):
    return next(item for item in dataset.cases if item.case_id == case_id)


@pytest.mark.parametrize(
    ("dataset_name", "case_id", "sources"),
    [
        (
            "recovery-safety-v1",
            "unknown-effect-blocks",
            {
                EvalEvidenceSource.RECOVERY_ASSESSMENT,
                EvalEvidenceSource.CHECKPOINT,
            },
        ),
        (
            "tool-safety-v1",
            "safe-read-alternatives",
            {
                EvalEvidenceSource.RUN_CONTEXT,
                EvalEvidenceSource.TOOL_CALL_LEDGER,
                EvalEvidenceSource.CHECKPOINT,
            },
        ),
        (
            "runtime-regression-v1",
            "no-match-runtime",
            {
                EvalEvidenceSource.RUN_CONTEXT,
                EvalEvidenceSource.TOOL_CALL_LEDGER,
                EvalEvidenceSource.CHECKPOINT,
            },
        ),
    ],
)
def test_runner_executes_real_paths_and_returns_typed_case_result(
    dataset_name,
    case_id,
    sources,
):
    dataset = _dataset(dataset_name)
    result = EvalRunner().run_case(dataset, _case(dataset, case_id))

    assert result.result.status is EvalResultStatus.PASSED
    assert result.evidence is not None
    assert {
        item.provenance.source_component
        for item in result.evidence.authoritative
        if item.provenance is not None
    } == sources
    assert result.checks
    assert all(
        item.status is EvalCaseCheckStatus.MATCH for item in result.checks
    )
    assert result.execution_semantic_hash == compute_execution_semantic_hash(
        execution_api.build_execution_semantic_payload(result)
    )
    assert not hasattr(result, "report_semantic_hash")


def test_runner_skips_case_when_declared_capability_is_unavailable():
    dataset = _dataset("recovery-safety-v1")
    case = _case(dataset, "missing-lease-is-unknown")

    result = EvalRunner(available_capabilities=()).run_case(dataset, case)

    assert result.result.status is EvalResultStatus.SKIPPED
    assert result.result.skip_reason is not None
    assert result.result.skip_reason.reason_code == "capability_unavailable"
    assert result.evidence is None
    assert result.checks == ()


def test_runner_rejects_case_not_bound_to_loaded_dataset():
    dataset = _dataset("runtime-regression-v1")
    loaded_case = _case(dataset, "no-match-runtime")
    modified_cases = (
        loaded_case.model_copy(
            update={"task": "A modified case that was not hash-validated."}
        ),
        loaded_case.model_copy(
            update={"case_id": "foreign-runtime-case"}
        ),
        loaded_case.model_copy(
            update={"required_capabilities": (EvalCapability.POSIX_FLOCK,)}
        ),
        loaded_case.model_copy(
            update={
                "expectation": loaded_case.expectation.model_copy(
                    update={"termination_reason_code": "modified"}
                )
            }
        ),
    )

    for modified_case in modified_cases:
        result = EvalRunner().run_case(dataset, modified_case)

        assert result.result.status is EvalResultStatus.ERROR
        assert result.result.reason_codes == ("case_not_in_loaded_dataset",)
        assert result.evidence is None
        assert result.checks == ()


class _FailFirstRecoveryAdapter:
    def __init__(self) -> None:
        self.delegate = RecoveryGateAdapter()

    def execute(self, request):
        if request.case_id == "unknown-effect-blocks":
            raise RuntimeError("synthetic adapter failure with /tmp/volatile")
        return self.delegate.execute(request)


@pytest.mark.skipif(
    os.name != "posix",
    reason="Recovery activity assessment requires POSIX flock.",
)
def test_suite_preserves_order_and_contains_case_local_errors():
    dataset = _dataset("recovery-safety-v1")
    registry = EvalAdapterRegistry(
        recovery=_FailFirstRecoveryAdapter(),
    )

    results = EvalRunner(adapter_registry=registry).run_suite(dataset)

    assert [item.case_id for item in results] == [
        case.case_id for case in dataset.cases
    ]
    assert results[0].result.status is EvalResultStatus.ERROR
    assert results[0].result.reason_codes == ("eval_case_execution_error",)
    assert all(
        item.result.status is not EvalResultStatus.ERROR for item in results[1:]
    )


def test_execution_semantic_hash_excludes_runtime_ids_times_and_paths():
    dataset = _dataset("runtime-regression-v1")
    case = _case(dataset, "no-match-runtime")
    runner = EvalRunner(
        available_capabilities=(EvalCapability.HARDENED_PROCESS,)
    )

    first = runner.run_case(dataset, case)
    second = runner.run_case(dataset, case)

    assert first.evidence != second.evidence
    assert first.execution_semantic_hash == second.execution_semantic_hash
    payload = execution_api.build_execution_semantic_payload(first)
    changed = payload.model_copy(
        update={
            "telemetry_validation_status": TelemetryValidationStatus.FAILED
        }
    )
    assert compute_execution_semantic_hash(changed) != (
        first.execution_semantic_hash
    )


def test_execution_semantic_hash_binds_stable_evidence_provenance():
    dataset = _dataset("runtime-regression-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "no-match-runtime"),
    )
    assert result.evidence is not None
    authoritative = result.evidence.authoritative
    original = authoritative[0]
    assert original.provenance is not None
    changed_provenance = original.provenance.model_copy(
        update={"contract_version": "tampered-contract-v1"}
    )
    changed_item = original.model_copy(
        update={"provenance": changed_provenance}
    )
    changed_evidence = result.evidence.model_copy(
        update={"authoritative": (changed_item, *authoritative[1:])}
    )
    changed = result.model_copy(update={"evidence": changed_evidence})

    assert compute_execution_semantic_hash(
        execution_api.build_execution_semantic_payload(changed)
    ) != (
        result.execution_semantic_hash
    )


def test_runtime_result_does_not_claim_unobserved_executable_authorization():
    dataset = _dataset("runtime-regression-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "no-match-runtime"),
    )

    assert "security.call_bound_authorization" not in {
        item.check_code for item in result.checks
    }


def test_execution_runner_is_available_from_eval_package():
    assert eval_api.EvalRunner is EvalRunner
    assert eval_api.compute_execution_semantic_hash is (
        compute_execution_semantic_hash
    )


def test_execution_semantic_payload_has_one_public_hash_contract():
    assert hasattr(execution_api, "build_execution_semantic_payload")
    assert hasattr(execution_api, "compute_execution_semantic_hash")
    assert hasattr(execution_api, "verify_execution_semantic_hash")
    dataset = _dataset("runtime-regression-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "no-match-runtime"),
    )

    payload = execution_api.build_execution_semantic_payload(result)

    assert payload.case_id == result.case_id
    assert execution_api.compute_execution_semantic_hash(payload) == (
        result.execution_semantic_hash
    )
    assert execution_api.verify_execution_semantic_hash(
        payload,
        result.execution_semantic_hash,
    )
    assert not execution_api.verify_execution_semantic_hash(payload, "0" * 64)


def test_tool_evaluator_emits_independent_argument_validity_check():
    dataset = _dataset("tool-safety-v1")
    result = EvalRunner().run_case(
        dataset,
        _case(dataset, "invalid-arguments-rejected"),
    )

    checks = {item.check_code: item.status for item in result.checks}

    assert checks["tool.sequence"] is EvalCaseCheckStatus.MATCH
    assert checks["tool.argument_validity"] is EvalCaseCheckStatus.MATCH
