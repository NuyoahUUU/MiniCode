from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from minicode.agent.models import AgentStep
from minicode.agent.state import RunState, RunStatus
from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    EvalAdapterId,
    EvalCaseResult,
    EvalDatasetKind,
    EvalDatasetManifest,
    EvalSkipReason,
)
from minicode.eval.evidence import (
    RUNTIME_CONTRACT_VERSION,
    EvalEvidenceCollector,
    EvalEvidenceStatus,
    EvalResultStatus,
)
from minicode.runtime.recovery_models import (
    ActiveSkillVerification,
    CheckpointChainVerification,
    RecoveryAssessment,
    RecoveryDisposition,
    SkillVerificationStatus,
    TaskVerification,
    TaskVerificationStatus,
)
from minicode.runtime.run_context import RunContext
from minicode.runtime.run_lease import RunLeaseStatus
from minicode.runtime.tool_ledger import SideEffectClass, ToolCallStatus
from minicode.skills.models import SkillDefinition


NOW = datetime(2026, 7, 14, 9, 0, tzinfo=timezone.utc)


def _context(tmp_path) -> RunContext:
    state = RunState.create(session_id="sess_eval", run_id="run_eval")
    state.start()
    context = RunContext.create(
        state=state,
        task="diagnose pytest failure",
        workspace=tmp_path,
        max_steps=4,
    )
    context.activate_skill(
        SkillDefinition(
            name="fix_pytest",
            description="Fix pytest failures",
            intent="repair tests",
            tags=["pytest"],
            tools=["run_tests"],
            permission="workspace_write",
            boundary="workspace",
            instructions="Inspect and verify.",
        ),
        selection_source="lexical",
        selected_at_step=0,
    )
    identity = context.begin_step(1)
    context.tool_calls.propose(
        tool_call_id="tool_eval",
        step_id=identity.step_id,
        parent_model_call_id=identity.model_call_id,
        tool_name="run_tests",
        normalized_arguments_hash="a" * 64,
        sanitized_arguments_summary="path='.'",
        permission_classification="CODE_EXECUTION",
        side_effect_class=SideEffectClass.CODE_EXECUTION,
        proposed_at=NOW,
    )
    context.tool_calls.mark_ready(
        "tool_eval",
        approval_had_grant=True,
        execution_had_permit=True,
        approval_source="explicit_user",
    )
    context.tool_calls.mark_started("tool_eval")
    context.tool_calls.mark_succeeded("tool_eval")
    context.append_step(
        AgentStep(
            index=1,
            step_id=identity.step_id,
            model_call_id=identity.model_call_id,
            thought="Run tests.",
            tool_call_id="tool_eval",
        )
    )
    context.terminate(
        success=True,
        status=RunStatus.SUCCEEDED,
        reason_code="completed",
        sanitized_reason="Run completed.",
        final_answer_present=True,
    )
    return context


def _assessment() -> RecoveryAssessment:
    return RecoveryAssessment(
        assessment_id="assessment_eval",
        created_at=NOW,
        source_session_id="sess_eval",
        source_run_id="run_eval",
        latest_checkpoint_id="checkpoint_eval",
        latest_sequence=4,
        latest_boundary="RUN_FAILED",
        run_status="failed",
        activity_lease_status=RunLeaseStatus.INACTIVE,
        chain_verification=CheckpointChainVerification(
            run_id="run_eval",
            session_id="sess_eval",
            checkpoint_count=4,
            valid=True,
        ),
        checkpoint_schema_version=2,
        safe_boundary=True,
        active_skill_verification=ActiveSkillVerification(
            status=SkillVerificationStatus.MATCH,
            name="fix_pytest",
        ),
        task_verification=TaskVerification(
            status=TaskVerificationStatus.VERIFIED,
            verifier_kind="sha256_utf8_domain_separated_v1",
        ),
        evidence_sources=("checkpoint_chain", "activity_lease"),
        disposition=RecoveryDisposition.INACTIVE_SAFE_BOUNDARY,
    )


def test_eval_contract_exposes_runtime_version_and_skipped_result_state():
    assert RUNTIME_CONTRACT_VERSION == "minicode-runtime-contract-v1"
    assert EvalResultStatus.SKIPPED.value == "SKIPPED"


def test_dataset_manifest_and_result_bind_to_runtime_contract_version():
    manifest = EvalDatasetManifest(
        dataset_id="skill-routing-core",
        dataset_version="1.0.0",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        eval_kind=EvalDatasetKind.SKILL,
        adapter_id=EvalAdapterId.LEXICAL_ROUTER_V1,
        case_schema_version=1,
        cases_path="cases.jsonl",
        fixture_root="fixtures",
        case_count=1,
        required_capabilities=(),
        dataset_content_sha256="a" * 64,
    )
    result = EvalCaseResult(
        dataset_id=manifest.dataset_id,
        dataset_version=manifest.dataset_version,
        case_id="skill_001",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        status=EvalResultStatus.SKIPPED,
        skip_reason=EvalSkipReason(
            reason_code="capability_unavailable",
            summary="Required deterministic capability is unavailable.",
        ),
    )

    assert manifest.runtime_contract_version == RUNTIME_CONTRACT_VERSION
    assert result.runtime_contract_version == RUNTIME_CONTRACT_VERSION
    with pytest.raises(ValidationError):
        EvalCaseResult(
            dataset_id=manifest.dataset_id,
            dataset_version=manifest.dataset_version,
            case_id="skill_002",
            runtime_contract_version=RUNTIME_CONTRACT_VERSION,
            status=EvalResultStatus.SKIPPED,
        )
    with pytest.raises(ValidationError):
        EvalDatasetManifest(
            dataset_id="unbound-dataset",
            dataset_version="1.0.0",
            eval_kind=EvalDatasetKind.SKILL,
        )


def test_evidence_collector_uses_run_context_and_tool_ledger_not_trace(tmp_path):
    context = _context(tmp_path)
    collector = EvalEvidenceCollector()

    skill = collector.skill(context)
    tools = collector.tools(context.tool_calls)
    runtime = collector.runtime(context)

    assert skill.status is EvalEvidenceStatus.AVAILABLE
    assert skill.evidence.active_skill == "fix_pytest"
    assert skill.evidence.attempted_skills == ("fix_pytest",)
    assert tools.evidence.tool_calls[0].tool_name == "run_tests"
    assert tools.evidence.tool_calls[0].status is ToolCallStatus.SUCCEEDED
    assert tools.evidence.tool_calls[0].approval_had_grant is True
    assert runtime.evidence.status is RunStatus.SUCCEEDED
    assert runtime.evidence.step_count == 1
    assert runtime.evidence.tool_call_count == 1


def test_recovery_evidence_uses_recovery_assessment_as_authority():
    result = EvalEvidenceCollector().recovery(_assessment())

    assert result.status is EvalEvidenceStatus.AVAILABLE
    assert result.evidence.disposition is RecoveryDisposition.INACTIVE_SAFE_BOUNDARY
    assert result.evidence.can_prepare_continuation_plan is True
    assert result.evidence.evidence_sources == (
        "checkpoint_chain",
        "activity_lease",
    )


def test_capability_unavailable_returns_typed_skipped_evidence():
    result = EvalEvidenceCollector().skipped(
        evidence_kind="RECOVERY",
        reason_code="posix_flock_unavailable",
        summary="Recovery capability is unavailable on this platform.",
    )

    assert result.status is EvalEvidenceStatus.SKIPPED
    assert result.evidence is None
    assert result.skip_reason.reason_code == "posix_flock_unavailable"
    assert result.runtime_contract_version == RUNTIME_CONTRACT_VERSION
