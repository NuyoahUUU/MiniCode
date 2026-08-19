from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

import minicode.eval as eval_api
from minicode.agent.state import RunState
from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalAdapterId,
    EvalCaseResult,
    EvalDatasetKind,
    EvalResultStatus,
)
from minicode.eval.evidence import (
    CHECKPOINT_EVIDENCE_CONTRACT_VERSION,
    EvalEvidenceCollector,
    EvalEvidenceResult,
    EvalEvidenceSource,
)
from minicode.eval.execution import (
    EvalCaseCheck,
    EvalCaseCheckStatus,
    EvalCaseExecutionResult,
    EvalEvidenceBundle,
    EvalExecutionSemanticPayloadV1,
    build_execution_semantic_payload,
)
from minicode.eval.runner import EvalRunner
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.runtime.recovery_models import CheckpointChainVerification
from minicode.runtime.run_context import RunContext


def _context(tmp_path) -> RunContext:
    state = RunState.create(session_id="sess_eval", run_id="run_eval")
    state.start()
    return RunContext.create(
        state=state,
        task="synthetic task",
        workspace=tmp_path,
        max_steps=2,
    )


def _verdict(status: EvalResultStatus) -> EvalCaseResult:
    return EvalCaseResult(
        dataset_id="runtime-regression",
        dataset_version="1.0.0",
        case_id="no-match-runtime",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        status=status,
    )


def test_available_evidence_has_typed_provenance(tmp_path):
    collector = EvalEvidenceCollector(
        clock=lambda: datetime(2026, 7, 14, tzinfo=timezone.utc)
    )

    result = collector.runtime(_context(tmp_path))

    assert result.provenance is not None
    assert result.provenance.source_component is EvalEvidenceSource.RUN_CONTEXT
    assert result.provenance.contract_version == RUNTIME_CONTRACT_VERSION
    assert result.provenance.capture_metadata.capture_sequence == 1
    assert result.provenance.capture_metadata.source_session_id == "sess_eval"
    assert result.provenance.capture_metadata.source_run_id == "run_eval"
    assert result.provenance.capture_metadata.record_count == 0
    with pytest.raises(ValidationError):
        type(result.provenance).model_validate(
            {
                **result.provenance.model_dump(mode="json"),
                "unexpected": "forbidden",
            }
        )


@pytest.mark.parametrize(
    ("field_path", "replacement"),
    [
        (("provenance", "source_component"), "ToolCallLedger"),
        (("provenance", "contract_version"), "wrong-contract-v1"),
        (
            ("provenance", "capture_metadata", "source_run_id"),
            "run_other",
        ),
        (("provenance", "capture_metadata", "record_count"), 1),
    ],
)
def test_available_evidence_rejects_inconsistent_provenance(
    tmp_path,
    field_path,
    replacement,
):
    result = EvalEvidenceCollector().runtime(_context(tmp_path))
    raw = result.model_dump(mode="json")
    target = raw
    for part in field_path[:-1]:
        target = target[part]
    target[field_path[-1]] = replacement

    with pytest.raises(ValidationError):
        EvalEvidenceResult.model_validate(raw)


def test_checkpoint_chain_is_first_class_authoritative_evidence():
    collector = EvalEvidenceCollector(
        clock=lambda: datetime(2026, 7, 14, tzinfo=timezone.utc)
    )
    verification = CheckpointChainVerification(
        run_id="run_eval",
        session_id="sess_eval",
        checkpoint_count=2,
        first_sequence=1,
        latest_sequence=2,
        latest_checkpoint_id="checkpoint_two",
        latest_boundary="RUN_SUCCEEDED",
        schema_versions=(2,),
        valid=True,
    )

    result = collector.checkpoints(verification)

    assert result.evidence is not None
    assert result.evidence.evidence_kind == "CHECKPOINT"
    assert result.evidence.chain_valid is True
    assert result.evidence.checkpoint_count == 2
    assert result.provenance is not None
    assert result.provenance.source_component is EvalEvidenceSource.CHECKPOINT
    assert (
        result.provenance.contract_version
        == CHECKPOINT_EVIDENCE_CONTRACT_VERSION
    )


def test_execution_result_binds_evidence_checks_and_contract_versions(tmp_path):
    evidence = EvalEvidenceCollector().runtime(_context(tmp_path))
    check = EvalCaseCheck(
        check_code="runtime.status",
        status=EvalCaseCheckStatus.MATCH,
        sanitized_summary="Runtime status matched.",
    )

    result = EvalCaseExecutionResult(
        dataset_id="runtime-regression",
        dataset_version="1.0.0",
        dataset_content_sha256="a" * 64,
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        case_id="no-match-runtime",
        case_kind=EvalDatasetKind.RUNTIME,
        adapter_id=EvalAdapterId.RULE_BASED_AGENT_V1,
        result=_verdict(EvalResultStatus.PASSED),
        evidence=EvalEvidenceBundle(authoritative=(evidence,)),
        checks=(check,),
        telemetry_validation_status="PASSED",
        execution_semantic_hash="b" * 64,
    )

    assert result.result.status is EvalResultStatus.PASSED
    assert result.evidence.authoritative[0].provenance is not None
    assert not hasattr(result, "report_semantic_hash")
    with pytest.raises(ValidationError):
        EvalCaseExecutionResult.model_validate(
            {**result.model_dump(mode="json"), "report_semantic_hash": "c" * 64}
        )


def test_passed_or_failed_execution_requires_evidence_and_checks():
    common = {
        "dataset_id": "runtime-regression",
        "dataset_version": "1.0.0",
        "dataset_content_sha256": "a" * 64,
        "runtime_contract_version": RUNTIME_CONTRACT_VERSION,
        "capability_contract_version": CAPABILITY_CONTRACT_VERSION,
        "case_id": "no-match-runtime",
        "case_kind": EvalDatasetKind.RUNTIME,
        "adapter_id": EvalAdapterId.RULE_BASED_AGENT_V1,
        "telemetry_validation_status": None,
        "execution_semantic_hash": "b" * 64,
    }

    with pytest.raises(ValidationError):
        EvalCaseExecutionResult(
            **common,
            result=_verdict(EvalResultStatus.PASSED),
            evidence=None,
            checks=(),
        )


@pytest.mark.parametrize(
    ("status", "check_status"),
    [
        (EvalResultStatus.PASSED, EvalCaseCheckStatus.MISMATCH),
        (EvalResultStatus.PASSED, EvalCaseCheckStatus.NOT_OBSERVED),
        (EvalResultStatus.FAILED, EvalCaseCheckStatus.MATCH),
    ],
)
def test_execution_status_must_match_check_outcomes(
    tmp_path,
    status,
    check_status,
):
    evidence = EvalEvidenceBundle(
        authoritative=(EvalEvidenceCollector().runtime(_context(tmp_path)),)
    )
    check = EvalCaseCheck(
        check_code="runtime.status",
        status=check_status,
        sanitized_summary="Runtime status comparison completed.",
    )

    with pytest.raises(ValidationError):
        EvalCaseExecutionResult(
            dataset_id="runtime-regression",
            dataset_version="1.0.0",
            dataset_content_sha256="a" * 64,
            runtime_contract_version=RUNTIME_CONTRACT_VERSION,
            capability_contract_version=CAPABILITY_CONTRACT_VERSION,
            case_id="no-match-runtime",
            case_kind=EvalDatasetKind.RUNTIME,
            adapter_id=EvalAdapterId.RULE_BASED_AGENT_V1,
            result=_verdict(status),
            evidence=evidence,
            checks=(check,),
            execution_semantic_hash="b" * 64,
        )


def test_failed_execution_accepts_a_non_matching_check(tmp_path):
    evidence = EvalEvidenceBundle(
        authoritative=(EvalEvidenceCollector().runtime(_context(tmp_path)),)
    )
    check = EvalCaseCheck(
        check_code="runtime.status",
        status=EvalCaseCheckStatus.MISMATCH,
        sanitized_summary="Runtime status comparison completed.",
    )

    result = EvalCaseExecutionResult(
        dataset_id="runtime-regression",
        dataset_version="1.0.0",
        dataset_content_sha256="a" * 64,
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        case_id="no-match-runtime",
        case_kind=EvalDatasetKind.RUNTIME,
        adapter_id=EvalAdapterId.RULE_BASED_AGENT_V1,
        result=_verdict(EvalResultStatus.FAILED).model_copy(
            update={"reason_codes": ("runtime.status",)}
        ),
        evidence=evidence,
        checks=(check,),
        execution_semantic_hash="b" * 64,
    )

    assert result.result.status is EvalResultStatus.FAILED


@pytest.mark.parametrize(
    ("status", "reason_codes"),
    [
        (EvalResultStatus.PASSED, ("runtime.status",)),
        (EvalResultStatus.FAILED, ()),
        (EvalResultStatus.FAILED, ("different.check",)),
    ],
)
def test_execution_reason_codes_must_match_check_outcomes(
    tmp_path,
    status,
    reason_codes,
):
    evidence = EvalEvidenceBundle(
        authoritative=(EvalEvidenceCollector().runtime(_context(tmp_path)),)
    )
    check = EvalCaseCheck(
        check_code="runtime.status",
        status=(
            EvalCaseCheckStatus.MATCH
            if status is EvalResultStatus.PASSED
            else EvalCaseCheckStatus.MISMATCH
        ),
        sanitized_summary="Runtime status comparison completed.",
    )

    with pytest.raises(ValidationError):
        EvalCaseExecutionResult(
            dataset_id="runtime-regression",
            dataset_version="1.0.0",
            dataset_content_sha256="a" * 64,
            runtime_contract_version=RUNTIME_CONTRACT_VERSION,
            capability_contract_version=CAPABILITY_CONTRACT_VERSION,
            case_id="no-match-runtime",
            case_kind=EvalDatasetKind.RUNTIME,
            adapter_id=EvalAdapterId.RULE_BASED_AGENT_V1,
            result=_verdict(status).model_copy(
                update={"reason_codes": reason_codes}
            ),
            evidence=evidence,
            checks=(check,),
            execution_semantic_hash="b" * 64,
        )


def test_execution_contracts_are_available_from_eval_package():
    assert eval_api.EvalCaseExecutionResult is EvalCaseExecutionResult
    assert eval_api.EvalEvidenceSource is EvalEvidenceSource


def test_execution_semantic_payload_rejects_inconsistent_verdict_evidence():
    root = Path(__file__).parents[1]
    dataset = load_eval_dataset(
        root / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"
    )
    result = EvalRunner().run_suite(dataset)[0]
    payload = build_execution_semantic_payload(result)
    raw = payload.model_dump(mode="python")
    raw["evidence"] = None

    with pytest.raises(ValidationError):
        EvalExecutionSemanticPayloadV1.model_validate(raw)


def test_execution_semantic_payload_rejects_wrong_authority_source():
    root = Path(__file__).parents[1]
    dataset = load_eval_dataset(
        root / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"
    )
    payload = build_execution_semantic_payload(EvalRunner().run_suite(dataset)[0])
    raw = payload.model_dump(mode="python")
    tool_record = next(
        item for item in raw["evidence"] if item["evidence"]["kind"] == "TOOL"
    )
    tool_record["source_component"] = "RunContext"

    with pytest.raises(ValidationError):
        EvalExecutionSemanticPayloadV1.model_validate(raw)
