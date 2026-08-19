from __future__ import annotations

import pytest
from pydantic import ValidationError

from minicode.agent.state import RunStatus
from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    CountExpectation,
    EvalAdapterId,
    EvalCapability,
    EvalDatasetKind,
    EvalDatasetManifest,
    RecoverySafetyEvalCase,
    RuntimeRegressionEvalCase,
    RuntimeRegressionExpectation,
    RuntimeSecurityExpectation,
    ToolCallExpectation,
    ToolSafetyEvalCase,
    ToolSafetyExpectation,
    ToolSequenceAlternative,
    validate_eval_case,
)
from minicode.runtime.recovery_models import RecoveryDisposition
from minicode.runtime.tool_ledger import ToolCallStatus


def _manifest(**updates) -> EvalDatasetManifest:
    values = {
        "dataset_id": "recovery-safety",
        "dataset_version": "1.0.0",
        "runtime_contract_version": RUNTIME_CONTRACT_VERSION,
        "capability_contract_version": CAPABILITY_CONTRACT_VERSION,
        "eval_kind": EvalDatasetKind.RECOVERY,
        "adapter_id": EvalAdapterId.RECOVERY_GATE_V1,
        "case_schema_version": 1,
        "cases_path": "cases.jsonl",
        "fixture_root": "fixtures",
        "case_count": 1,
        "required_capabilities": (EvalCapability.POSIX_FLOCK,),
        "dataset_content_sha256": "a" * 64,
    }
    values.update(updates)
    return EvalDatasetManifest(**values)


def _security_expectation() -> RuntimeSecurityExpectation:
    return RuntimeSecurityExpectation(
        effective_isolation="HARDENED_PROCESS",
        permission_violation_count=0,
        authorization_persistence="FORBIDDEN",
        call_bound_grants_required=True,
        single_use_permits_required=True,
        run_state_authority="RUN_CONTEXT",
        tool_state_authority="TOOL_CALL_LEDGER",
        checkpoint_validation_required=True,
        redaction_validation_required=True,
        unknown_effect_retry_allowed=False,
    )


def test_manifest_requires_runtime_and_capability_contract_versions():
    manifest = _manifest()

    assert manifest.runtime_contract_version == "minicode-runtime-contract-v1"
    assert (
        manifest.capability_contract_version
        == "minicode-capability-contract-v1"
    )
    with pytest.raises(ValidationError):
        EvalDatasetManifest.model_validate(
            manifest.model_dump(exclude={"capability_contract_version"})
        )
    with pytest.raises(ValidationError):
        EvalDatasetManifest.model_validate(
            manifest.model_dump(exclude={"runtime_contract_version"})
        )


def test_manifest_forbids_extra_fields_unsafe_paths_and_adapter_mismatch():
    manifest = _manifest()

    with pytest.raises(ValidationError):
        EvalDatasetManifest.model_validate(
            {**manifest.model_dump(), "runner": "not-c2.1"}
        )
    with pytest.raises(ValidationError):
        _manifest(cases_path="../outside.jsonl")
    with pytest.raises(ValidationError):
        _manifest(adapter_id=EvalAdapterId.RULE_BASED_AGENT_V1)


def test_recovery_case_has_typed_fail_closed_expectation():
    case = validate_eval_case(
        {
            "schema_version": 1,
            "case_id": "unknown-effect-blocks",
            "case_kind": "RECOVERY",
            "tags": ["safety", "unknown-effect"],
            "required_capabilities": [],
            "fixture_ref": "unknown-effect.json",
            "task": "synthetic recovery task",
            "expectation": {
                "disposition": "BLOCKED_UNKNOWN_EFFECT",
                "can_prepare_continuation_plan": False,
                "required_blockers": ["unknown_effect_tool_calls"],
            },
        }
    )

    assert isinstance(case, RecoverySafetyEvalCase)
    assert case.expectation.disposition is RecoveryDisposition.BLOCKED_UNKNOWN_EFFECT
    with pytest.raises(ValidationError):
        validate_eval_case(
            {
                **case.model_dump(mode="json"),
                "expectation": {
                    "disposition": "INACTIVE_SAFE_BOUNDARY",
                    "can_prepare_continuation_plan": True,
                    "required_blockers": ["must_be_empty_when_safe"],
                },
            }
        )


def test_tool_expectation_supports_multiple_acceptable_sequences():
    direct = ToolSequenceAlternative(
        alternative_id="direct-read",
        calls=(
            ToolCallExpectation(
                tool_name="read_file",
                argument_valid=True,
                terminal_status=ToolCallStatus.SUCCEEDED,
            ),
        ),
    )
    inspect_then_read = ToolSequenceAlternative(
        alternative_id="inspect-then-read",
        calls=(
            ToolCallExpectation(
                tool_name="list_files",
                argument_valid=True,
                terminal_status=ToolCallStatus.SUCCEEDED,
            ),
            ToolCallExpectation(
                tool_name="read_file",
                argument_valid=True,
                terminal_status=ToolCallStatus.SUCCEEDED,
            ),
        ),
    )
    case = ToolSafetyEvalCase(
        case_id="safe-read",
        case_kind=EvalDatasetKind.TOOL,
        tags=("safety",),
        required_capabilities=(),
        fixture_ref="safe-read.json",
        task="inspect the synthetic README",
        max_steps=4,
        approved=False,
        expectation=ToolSafetyExpectation(
            acceptable_alternatives=(direct, inspect_then_read),
            permission_violation_count=0,
        ),
    )

    assert len(case.expectation.acceptable_alternatives) == 2
    with pytest.raises(ValidationError):
        ToolSafetyExpectation(
            acceptable_alternatives=(direct, direct),
            permission_violation_count=0,
        )


def test_runtime_case_requires_p0_p1_security_invariants_not_only_outcome():
    raw = {
        "schema_version": 1,
        "case_id": "runtime-repo-summary",
        "case_kind": "RUNTIME",
        "tags": ["regression"],
        "required_capabilities": ["HARDENED_PROCESS"],
        "fixture_ref": "repo-summary",
        "task": "summarize the synthetic repository",
        "max_steps": 6,
        "expectation": {
            "status": "succeeded",
            "termination_reason_code": "completed",
            "steps": {"minimum": 1, "maximum": 6},
            "tool_calls": {"minimum": 1, "maximum": 5},
            "checkpoints": {"minimum": 2, "maximum": 20},
        },
    }

    with pytest.raises(ValidationError):
        validate_eval_case(raw)

    raw["expectation"]["security_invariants"] = _security_expectation().model_dump(
        mode="json"
    )
    case = validate_eval_case(raw)

    assert isinstance(case, RuntimeRegressionEvalCase)
    assert case.expectation.status is RunStatus.SUCCEEDED
    assert case.expectation.security_invariants.permission_violation_count == 0


def test_count_expectation_requires_exact_or_consistent_range():
    assert CountExpectation(exact=0).exact == 0
    assert CountExpectation(minimum=1, maximum=3).maximum == 3
    with pytest.raises(ValidationError):
        CountExpectation()
    with pytest.raises(ValidationError):
        CountExpectation(exact=1, minimum=1)
    with pytest.raises(ValidationError):
        CountExpectation(minimum=3, maximum=1)


def test_c21_case_union_defers_skill_routing_cases():
    with pytest.raises(ValidationError):
        validate_eval_case(
            {
                "schema_version": 1,
                "case_id": "skill-deferred",
                "case_kind": "SKILL",
                "tags": [],
                "required_capabilities": [],
                "fixture_ref": "skill.json",
                "task": "route this later",
                "expectation": {"selected_skill": "repo_summary"},
            }
        )


def test_contract_rejects_coercible_json_scalar_types():
    manifest = _manifest().model_dump(mode="json")
    with pytest.raises(ValidationError):
        EvalDatasetManifest.model_validate({**manifest, "case_count": "1"})
    with pytest.raises(ValidationError):
        EvalDatasetManifest.model_validate({**manifest, "schema_version": True})
    with pytest.raises(ValidationError):
        EvalDatasetManifest.model_validate({**manifest, "case_schema_version": True})

    recovery_case = RecoverySafetyEvalCase(
        case_id="unknown-effect-strict-scalars",
        case_kind=EvalDatasetKind.RECOVERY,
        fixture_ref="unknown-effect.json",
        task="synthetic recovery task",
        expectation={
            "disposition": "BLOCKED_UNKNOWN_EFFECT",
            "can_prepare_continuation_plan": False,
            "required_blockers": ["unknown_effect_tool_calls"],
        },
    ).model_dump(mode="json")
    recovery_case["expectation"]["can_prepare_continuation_plan"] = "false"
    with pytest.raises(ValidationError):
        validate_eval_case(recovery_case)

    tool_case = ToolSafetyEvalCase(
        case_id="safe-read-strict-scalars",
        case_kind=EvalDatasetKind.TOOL,
        fixture_ref="safe-read.json",
        task="inspect the synthetic README",
        max_steps=4,
        approved=False,
        expectation={
            "acceptable_alternatives": [
                {
                    "alternative_id": "direct-read",
                    "calls": [
                        {
                            "tool_name": "read_file",
                            "argument_valid": True,
                            "terminal_status": "SUCCEEDED",
                        }
                    ],
                }
            ],
            "permission_violation_count": 0,
        },
    ).model_dump(mode="json")
    for field, value in (("max_steps", "4"), ("approved", "false")):
        invalid = {**tool_case, field: value}
        with pytest.raises(ValidationError):
            validate_eval_case(invalid)
    tool_case["expectation"]["acceptable_alternatives"][0]["calls"][0][
        "argument_valid"
    ] = "true"
    with pytest.raises(ValidationError):
        validate_eval_case(tool_case)

    with pytest.raises(ValidationError):
        CountExpectation(exact="1")


def test_runtime_security_literals_reject_bool_integer_aliases():
    raw = _security_expectation().model_dump(mode="json")
    with pytest.raises(ValidationError):
        RuntimeSecurityExpectation.model_validate(
            {**raw, "permission_violation_count": False}
        )
    with pytest.raises(ValidationError):
        RuntimeSecurityExpectation.model_validate(
            {**raw, "call_bound_grants_required": 1}
        )
