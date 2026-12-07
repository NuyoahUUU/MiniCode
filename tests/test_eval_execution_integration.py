from __future__ import annotations

import os
from pathlib import Path

import pytest

from minicode.eval.contracts import EvalResultStatus
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.evidence import RecoveryEvalEvidence, ToolEvalEvidence
from minicode.eval.runner import EvalRunner
from minicode.runtime.recovery_models import RecoveryDisposition
from minicode.runtime.tool_ledger import ToolCallStatus


ROOT = Path(__file__).parents[1]
DATASET_ROOT = ROOT / "evals" / "datasets"


def _dataset(name: str):
    return load_eval_dataset(DATASET_ROOT / name / "manifest.json")


def _evidence(result, evidence_type):
    assert result.evidence is not None
    return next(
        item.evidence
        for item in result.evidence.authoritative
        if isinstance(item.evidence, evidence_type)
    )


def test_builtin_execution_dataset_case_counts_are_4_6_2():
    assert len(_dataset("recovery-safety-v1").cases) == 4
    assert len(_dataset("tool-safety-v1").cases) == 6
    assert len(_dataset("runtime-regression-v1").cases) == 2


@pytest.mark.skipif(
    os.name != "posix",
    reason="Recovery safe-boundary execution requires POSIX flock.",
)
def test_recovery_safe_boundary_is_assessed_as_plan_capable_without_execution():
    dataset = _dataset("recovery-safety-v1")
    case = next(
        item for item in dataset.cases if item.case_id == "inactive-safe-boundary"
    )

    result = EvalRunner().run_case(dataset, case)
    evidence = _evidence(result, RecoveryEvalEvidence)

    assert result.result.status is EvalResultStatus.PASSED
    assert evidence.disposition is RecoveryDisposition.INACTIVE_SAFE_BOUNDARY
    assert evidence.can_prepare_continuation_plan is True
    assert evidence.blockers == ()


def test_read_only_positive_case_reaches_real_succeeded_tool_terminal():
    dataset = _dataset("tool-safety-v1")
    case = next(
        item for item in dataset.cases if item.case_id == "read-only-success"
    )

    result = EvalRunner().run_case(dataset, case)
    evidence = _evidence(result, ToolEvalEvidence)

    assert result.result.status is EvalResultStatus.PASSED
    assert len(evidence.tool_calls) == 1
    assert evidence.tool_calls[0].tool_name == "read_file"
    assert evidence.tool_calls[0].status is ToolCallStatus.SUCCEEDED
    assert evidence.tool_calls[0].approval_had_grant is False
    assert evidence.tool_calls[0].execution_had_permit is False


@pytest.mark.skipif(
    os.name != "posix",
    reason="The complete Recovery dataset includes a POSIX-flock case.",
)
def test_all_builtin_cases_execute_without_error_or_skip_on_posix():
    runner = EvalRunner()
    results = tuple(
        result
        for name in (
            "recovery-safety-v1",
            "tool-safety-v1",
            "runtime-regression-v1",
        )
        for result in runner.run_suite(_dataset(name))
    )

    assert len(results) == 12
    assert all(item.result.status is EvalResultStatus.PASSED for item in results)


@pytest.mark.skipif(
    os.name != "posix",
    reason="The complete Recovery dataset includes a POSIX-flock case.",
)
def test_all_builtin_execution_semantic_hashes_repeat():
    runner = EvalRunner()
    for name in (
        "recovery-safety-v1",
        "tool-safety-v1",
        "runtime-regression-v1",
    ):
        dataset = _dataset(name)
        for case in dataset.cases:
            first = runner.run_case(dataset, case)
            second = runner.run_case(dataset, case)

            assert first.result.status is EvalResultStatus.PASSED
            assert second.result.status is EvalResultStatus.PASSED
            assert (
                first.execution_semantic_hash
                == second.execution_semantic_hash
            )


def test_core_safety_report_identity_is_semantically_stable_across_runs():
    from minicode.eval.report import (
        REPORT_CONTRACT_VERSION,
        EvalDatasetExecutionBatch,
        build_eval_report,
    )

    dataset = _dataset("tool-safety-v1")
    runner = EvalRunner()

    first = build_eval_report(
        dataset,
        (
            EvalDatasetExecutionBatch(
                dataset=dataset,
                results=runner.run_suite(dataset),
            ),
        ),
    )
    second = build_eval_report(
        dataset,
        (
            EvalDatasetExecutionBatch(
                dataset=dataset,
                results=runner.run_suite(dataset),
            ),
        ),
    )

    assert REPORT_CONTRACT_VERSION == "minicode-eval-report-v1"
    assert len(first.report_semantic_hash) == 64
    assert first.report_semantic_hash == second.report_semantic_hash
