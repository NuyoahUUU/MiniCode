from __future__ import annotations

from minicode.runtime.budget import current_budget, BudgetExhausted

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from minicode.agent.events import ApprovalCallback, ApprovalRequest
from minicode.agent.models import ToolCall, ToolResult
from minicode.collaboration.coordinator import CollaborationCoordinator
from minicode.collaboration.models import CollaborationPlan, CollaborationStageDecision
from minicode.runtime.hooks import HookManager
from minicode.runtime.permissions import PermissionBroker
from minicode.execution.gateway import AuthorizedExecutionGateway
from minicode.execution.models import ExecutionPermit, policy_to_dict
from minicode.security.approval import (
    ApprovalBroker,
    ApprovalGrant,
    ApprovalOrigin,
    canonical_arguments_hash,
)
from minicode.security.models import RiskAssessment
from minicode.security.policy import SecurityPolicy
from minicode.security.redaction import Redactor
from minicode.security.risk import assessment_to_result_content
from minicode.tools.registry import ToolRegistry
from minicode.trace.logger import JSONLTraceLogger
from minicode.skills.models import SkillDefinition
from minicode.runtime.tool_ledger import (
    SideEffectClass,
    ToolCallLifecycleSink,
    classify_side_effect,
)
from minicode.trace.schema import (
    PermissionRequestedPayload,
    RuntimeNoticePayload,
    TraceEventType,
)


EventEmitter = Callable[..., None]


@dataclass(frozen=True)
class ToolExecutionRequest:
    session_id: str
    run_id: str
    step_index: int
    step_id: str
    model_call_id: str
    tool_call_id: str
    parent_call_id: str
    tool_call: ToolCall
    collaboration_plan: CollaborationPlan
    collaboration_stage_index: int
    approved: bool
    approval_callback: ApprovalCallback | None = None
    active_skill: SkillDefinition | None = None


@dataclass
class ToolExecutionOutcome:
    result: ToolResult
    collaboration_decision: CollaborationStageDecision
    collaboration_stage_index: int
    permission_event: dict[str, object] | None = None
    assessment: RiskAssessment | None = None
    collaboration_denied: bool = False
    permission_denied: bool = False
    tool_executed: bool = False
    approved: bool = False
    approval_grant_id: str | None = None
    execution_permit_id: str | None = None


@dataclass
class ToolExecutor:
    registry: ToolRegistry
    collaboration: CollaborationCoordinator
    permission_broker: PermissionBroker
    hooks: HookManager
    trace: JSONLTraceLogger
    policy: SecurityPolicy
    workspace: Path
    emit: EventEmitter | None = None
    approval_broker: ApprovalBroker | None = None
    execution_gateway: AuthorizedExecutionGateway | None = None
    redactor: Redactor = field(default_factory=Redactor)
    lifecycle: ToolCallLifecycleSink | None = None

    def __post_init__(self) -> None:
        gateway = self.execution_gateway or self.registry.execution_gateway
        broker = self.approval_broker or gateway.approval_broker
        if gateway.approval_broker is not broker:
            raise ValueError(
                "ToolExecutor Broker must match the execution Gateway Broker."
            )
        self.execution_gateway = gateway
        self.approval_broker = broker

    def execute(self, request: ToolExecutionRequest) -> ToolExecutionOutcome:
        call = self.registry.normalize_call(request.tool_call)
        arguments_hash = canonical_arguments_hash(call.arguments)
        gateway = self.execution_gateway
        broker = self.approval_broker
        assert gateway is not None
        assert broker is not None
        plan = gateway.plan_for_tool(call.name)
        is_executable = self.registry.get(call.name).is_executable
        requested_policy = policy_to_dict(plan.requested_policy)
        effective_policy = policy_to_dict(plan.effective_policy)
        approved = False
        grant: ApprovalGrant | None = None
        approval_request: ApprovalRequest | None = None
        decision = self.collaboration.review_tool_call(
            plan=request.collaboration_plan,
            current_stage_index=request.collaboration_stage_index,
            tool_call=call,
            approved=request.approved,
        )
        hard_denial = not decision.allowed and not decision.approval_required
        if not hard_denial:
            preflight = self.registry.review(
                call,
                workspace=self.workspace,
                policy=self.policy,
                approved=False,
            )
            if preflight.approval_required or is_executable:
                now = datetime.now(timezone.utc)
                approval_request = ApprovalRequest(
                    session_id=request.session_id,
                    run_id=request.run_id,
                    tool_call_id=request.tool_call_id,
                    tool_name=call.name,
                    risk_level=preflight.risk_level.value,
                    reason=preflight.reason,
                    arguments_summary=self._arguments_summary(call),
                    canonical_arguments_hash=arguments_hash,
                    requested_execution_policy=requested_policy,
                    effective_execution_policy=effective_policy,
                    requested_isolation_level=plan.requested_policy.isolation.value,
                    effective_isolation_level=plan.effective_policy.isolation.value,
                    unavailable_protections=list(plan.unavailable_protections),
                    degraded=plan.degraded,
                    created_at=now,
                    expires_at=now + timedelta(minutes=5),
                )
            if preflight.approval_required:
                assert approval_request is not None
                approval_payload = approval_request.model_dump(mode="json")
                self.trace.record(
                    TraceEventType.PERMISSION_REQUESTED,
                    PermissionRequestedPayload(
                        tool_name=call.name,
                        risk_level=preflight.risk_level.value,
                        approval_required=True,
                        requested_isolation=plan.requested_policy.isolation.value,
                        effective_isolation=plan.effective_policy.isolation.value,
                        degraded=plan.degraded,
                    ),
                    step_id=request.step_id,
                    model_call_id=request.model_call_id,
                    tool_call_id=request.tool_call_id,
                )
                self._emit("approval_requested", **approval_payload)
                consent = request.approved
                if not consent and request.approval_callback is not None:
                    consent = bool(request.approval_callback(approval_request))
                if consent:
                    origin = (
                        ApprovalOrigin.CLI_AUTO_YES
                        if request.approved
                        else ApprovalOrigin.EXPLICIT_USER
                    )
                    grant = broker.issue(approval_request, origin=origin)
                    approved = True
                    self._record(
                        request,
                        "approval_granted",
                        grant_id=grant.grant_id,
                        scope=grant.scope,
                        canonical_arguments_hash=grant.canonical_arguments_hash,
                        expires_at=grant.expires_at.isoformat(),
                        requested_execution_policy=requested_policy,
                        effective_execution_policy=effective_policy,
                        isolation_level=grant.effective_isolation_level,
                        degraded=grant.degraded,
                        approval_origin=grant.approval_origin,
                    )
                    self._persist_approval(
                        request,
                        grant,
                        outcome="granted",
                    )
                decision = self.collaboration.review_tool_call(
                    plan=request.collaboration_plan,
                    current_stage_index=request.collaboration_stage_index,
                    tool_call=call,
                    approved=approved,
                )

        self._record(
            request,
            "collaboration_stage_reviewed",
            tool_call=call.model_dump(),
            decision=decision.model_dump(mode="json"),
        )
        hard_denial = not decision.allowed and not decision.approval_required
        if hard_denial:
            self._reject_lifecycle(
                request,
                error_code="collaboration_denied",
                summary=decision.reason,
            )
            return ToolExecutionOutcome(
                result=ToolResult(
                    name=call.name,
                    ok=False,
                    content="Collaboration stage denied: " + decision.reason,
                    error=decision.reason,
                    data={"collaboration": decision.model_dump(mode="json")},
                ),
                collaboration_decision=decision,
                collaboration_stage_index=request.collaboration_stage_index,
                collaboration_denied=True,
                approved=approved,
            )

        assessment, event = self.permission_broker.review_tool(
            step=request.step_index,
            tool_call=call,
            registry=self.registry,
            workspace=self.workspace,
            policy=self.policy,
            approved=approved,
            step_id=request.step_id,
            model_call_id=request.model_call_id,
            tool_call_id=request.tool_call_id,
            parent_call_id=request.parent_call_id,
            approval_metadata=(
                {
                    "grant_id": grant.grant_id,
                    "canonical_arguments_hash": arguments_hash,
                    "expires_at": grant.expires_at.isoformat(),
                    "scope": grant.scope,
                    "requested_execution_policy": requested_policy,
                    "effective_execution_policy": effective_policy,
                    "isolation_level": grant.effective_isolation_level,
                    "degraded": grant.degraded,
                }
                if grant is not None
                else None
            ),
        )
        if not assessment.allowed or not decision.allowed:
            if grant is not None:
                self._persist_approval(
                    request,
                    grant,
                    outcome="permission_denied",
                )
            self._reject_lifecycle(
                request,
                error_code="permission_denied",
                summary=assessment.reason,
                risk_classification=assessment.risk_level.value,
            )
            return ToolExecutionOutcome(
                result=ToolResult(
                    name=call.name,
                    ok=False,
                    content=assessment_to_result_content(assessment),
                    error=assessment.reason,
                    data={
                        "permission": assessment.model_dump(mode="json"),
                        "approval_granted": False,
                    },
                ),
                collaboration_decision=decision,
                collaboration_stage_index=request.collaboration_stage_index,
                permission_event=event,
                assessment=assessment,
                permission_denied=True,
                approved=approved,
                approval_grant_id=grant.grant_id if grant else None,
            )

        execution_permit: ExecutionPermit | None = None
        if assessment.approval_required and grant is None:
            self._reject_lifecycle(
                request,
                error_code="approval_grant_missing",
                summary="Call-bound approval grant was not issued.",
                risk_classification=assessment.risk_level.value,
            )
            return ToolExecutionOutcome(
                result=ToolResult(
                    name=call.name,
                    ok=False,
                    content="Call-bound approval grant was not issued.",
                    error="approval_grant_missing",
                    data={"approval_granted": False},
                ),
                collaboration_decision=decision,
                collaboration_stage_index=request.collaboration_stage_index,
                permission_event=event,
                assessment=assessment,
                permission_denied=True,
            )
        if assessment.approval_required and not is_executable:
            assert grant is not None
            verification = broker.consume(
                grant,
                session_id=request.session_id,
                run_id=request.run_id,
                tool_call_id=request.tool_call_id,
                tool_name=call.name,
                canonical_arguments_hash=canonical_arguments_hash(call.arguments),
                requested_execution_policy=requested_policy,
                effective_execution_policy=effective_policy,
            )
            if not verification.allowed:
                self._record(
                    request,
                    "approval_rejected",
                    grant_id=grant.grant_id,
                    reason=verification.reason,
                )
                self._persist_approval(
                    request,
                    grant,
                    outcome=verification.reason,
                )
                self._reject_lifecycle(
                    request,
                    error_code=verification.reason,
                    summary=verification.reason,
                    risk_classification=assessment.risk_level.value,
                )
                return ToolExecutionOutcome(
                    result=ToolResult(
                        name=call.name,
                        ok=False,
                        content=(
                            "Call-bound approval rejected: "
                            + verification.reason
                        ),
                        error=verification.reason,
                        data={
                            "approval_granted": False,
                            "grant_id": grant.grant_id,
                        },
                    ),
                    collaboration_decision=decision,
                    collaboration_stage_index=request.collaboration_stage_index,
                    permission_event=event,
                    assessment=assessment,
                    permission_denied=True,
                    approval_grant_id=grant.grant_id,
                )
            self._record(
                request,
                "approval_consumed",
                grant_id=grant.grant_id,
                canonical_arguments_hash=arguments_hash,
                outcome=verification.reason,
            )
            self._persist_approval(
                request,
                grant,
                outcome="consumed",
            )
        if is_executable:
            if grant is None:
                assert approval_request is not None
                grant = broker.issue(
                    approval_request,
                    origin=ApprovalOrigin.POLICY_AUTO_APPROVED,
                )
                self._record(
                    request,
                    "approval_granted",
                    grant_id=grant.grant_id,
                    scope=grant.scope,
                    canonical_arguments_hash=grant.canonical_arguments_hash,
                    expires_at=grant.expires_at.isoformat(),
                    requested_execution_policy=requested_policy,
                    effective_execution_policy=effective_policy,
                    isolation_level=grant.effective_isolation_level,
                    degraded=grant.degraded,
                    approval_origin=grant.approval_origin,
                )
                self._persist_approval(
                    request,
                    grant,
                    outcome="granted",
                )
            execution_permit = broker.issue_execution_permit(grant)
            self._record(
                request,
                "execution_permit_issued",
                grant_id=grant.grant_id,
                permit_id=execution_permit.permit_id,
                approval_origin=execution_permit.approval_origin,
                expires_at=execution_permit.expires_at.isoformat(),
            )

        if self.lifecycle is not None:
            self.lifecycle.ready(
                request.tool_call_id,
                risk_classification=assessment.risk_level.value,
                is_executable=is_executable,
                degraded=plan.degraded,
                effective_isolation=plan.effective_policy.isolation.value,
                approval_had_grant=grant is not None,
                execution_had_permit=execution_permit is not None,
                approval_source=(
                    grant.approval_origin if grant is not None else None
                ),
            )

        hook_payload = {
            "run_id": request.run_id,
            "step": request.step_index,
            "tool_call": call.model_dump(),
        }
        for hook_event in self.hooks.emit("before_tool", hook_payload):
            self.trace.record(
                TraceEventType.RUNTIME_NOTICE,
                RuntimeNoticePayload(code="hook.before_tool"),
                step_id=request.step_id,
                model_call_id=request.model_call_id,
                tool_call_id=request.tool_call_id,
            )
        # No STARTED record or side effect if the deadline passed during review.
        if current_budget() is not None:
            try:
                current_budget().check()
            except BudgetExhausted as exc:
                self._reject_lifecycle(request, error_code=exc.reason,
                                       summary=exc.reason,
                                       risk_classification=assessment.risk_level.value)
                raise
        self._emit(
            "tool_started",
            tool_name=call.name,
            arguments_summary=self._arguments_summary(call),
        )
        started_durable = True
        if self.lifecycle is not None:
            started_durable = self.lifecycle.started(request.tool_call_id)
        if not started_durable:
            # The STARTED boundary is the durable record that a tool may have
            # produced side effects. Without it, a crash would leave an
            # unrecoverable unknown-effect window, so fail closed rather than
            # executing an action that cannot be reconciled after recovery.
            tool = self.registry.get(call.name)
            side_effect = classify_side_effect(
                tool.metadata.permission_level,
                is_executable=tool.is_executable,
            )
            if side_effect is not SideEffectClass.READ_ONLY:
                summary = (
                    "Tool STARTED checkpoint was not durable; "
                    "side-effecting execution was refused to preserve "
                    "crash-consistency."
                )
                self._record(
                    request,
                    "execution_refused_non_durable_start",
                    tool_name=call.name,
                )
                refused = ToolResult(
                    name=call.name,
                    ok=False,
                    content=summary,
                    error="started_checkpoint_not_durable",
                    data={
                        "error_code": "started_checkpoint_not_durable",
                        "checkpoint_durable": False,
                    },
                )
                self.lifecycle.completed(request.tool_call_id, refused)
                return ToolExecutionOutcome(
                    result=refused,
                    collaboration_decision=decision,
                    collaboration_stage_index=request.collaboration_stage_index,
                    permission_event=event,
                    assessment=assessment,
                    approved=approved,
                    approval_grant_id=grant.grant_id if grant else None,
                    execution_permit_id=(
                        execution_permit.permit_id if execution_permit else None
                    ),
                )
        try:
            result = self.registry.execute(
                call,
                workspace=self.workspace,
                policy=self.policy,
                approved=approved,
                active_skill=request.active_skill,
                execution_permit=execution_permit,
                session_id=request.session_id,
                run_id=request.run_id,
                tool_call_id=request.tool_call_id,
            )
        except Exception as exc:
            from minicode.execution.container import SandboxEffectUnknown
            if isinstance(exc, SandboxEffectUnknown):
                raise
            safe_error = self.redactor.redact_text(
                f"{type(exc).__name__}: {exc}"
            ).sanitized
            result = ToolResult(
                name=call.name,
                ok=False,
                content=str(safe_error),
                error=str(safe_error),
                data={"error_code": "tool_exception"},
            )
        if execution_permit is not None:
            permit_status = broker.execution_permit_status(
                execution_permit.permit_id
            )
            if permit_status == "consumed":
                self._record(
                    request,
                    "approval_consumed",
                    grant_id=grant.grant_id,
                    permit_id=execution_permit.permit_id,
                    canonical_arguments_hash=arguments_hash,
                    outcome="execution_authorization_consumed",
                )
                self._persist_approval(
                    request,
                    grant,
                    outcome="consumed",
                )
            else:
                rejection_reason = str(
                    result.data.get("error_code")
                    or "execution_authorization_unknown"
                )
                self._record(
                    request,
                    "execution_authorization_rejected",
                    permit_id=execution_permit.permit_id,
                    reason=rejection_reason,
                )
                self._persist_approval(
                    request,
                    grant,
                    outcome=rejection_reason,
                )
            result.data["execution_permit_id"] = execution_permit.permit_id
            result.data["approval_origin"] = execution_permit.approval_origin
        if assessment.approval_required or is_executable:
            result.data["approval_granted"] = approved
            result.data["approval_grant_id"] = grant.grant_id if grant else None
        return ToolExecutionOutcome(
            result=result,
            collaboration_decision=decision,
            collaboration_stage_index=decision.stage_index,
            permission_event=event,
            assessment=assessment,
            tool_executed=True,
            approved=approved,
            approval_grant_id=grant.grant_id if grant else None,
            execution_permit_id=(
                execution_permit.permit_id if execution_permit else None
            ),
        )

    def after_tool(
        self,
        request: ToolExecutionRequest,
        result: ToolResult,
    ) -> None:
        if result.name == "read_skill_resource" and result.ok:
            self._record(
                request,
                "skill_resource_loaded",
                **{
                    key: result.data.get(key)
                    for key in (
                        "skill_name",
                        "resource_type",
                        "relative_path",
                        "workspace_path",
                        "size_bytes",
                        "content_hash",
                        "truncated",
                    )
                },
            )
        for hook_event in self.hooks.emit(
            "after_tool",
            {
                "run_id": request.run_id,
                "step": request.step_index,
                "tool_result": result.model_dump(),
            },
        ):
            self.trace.record(
                TraceEventType.RUNTIME_NOTICE,
                RuntimeNoticePayload(code="hook.after_tool"),
                step_id=request.step_id,
                model_call_id=request.model_call_id,
                tool_call_id=request.tool_call_id,
            )

    def _record(
        self,
        execution_request: ToolExecutionRequest,
        event: str,
        **payload,
    ) -> None:
        if event in {
            "approval_granted",
            "approval_consumed",
            "execution_permit_issued",
        }:
            return
        outcome_value = payload.get("outcome") or payload.get("reason")
        outcome = (
            str(self.redactor.redact_text(str(outcome_value)).sanitized)[:200]
            if outcome_value is not None
            else None
        )
        decision = payload.get("decision")
        if isinstance(decision, dict) and outcome is None:
            outcome = "allowed" if bool(decision.get("allowed")) else "denied"
        self.trace.record(
            TraceEventType.RUNTIME_NOTICE,
            RuntimeNoticePayload(
                code=f"tool_executor.{event}",
                outcome=outcome,
            ),
            step_id=execution_request.step_id,
            model_call_id=execution_request.model_call_id,
            tool_call_id=execution_request.tool_call_id,
        )

    def _persist_approval(
        self,
        request: ToolExecutionRequest,
        grant: ApprovalGrant,
        *,
        outcome: str,
    ) -> None:
        self.permission_broker.audit_persistence.create_approval_event(
            grant_id=grant.grant_id,
            session_id=request.session_id,
            run_id=request.run_id,
            tool_call_id=request.tool_call_id,
            tool_name=grant.tool_name,
            arguments_hash=grant.canonical_arguments_hash,
            outcome=outcome,
            expires_at=grant.expires_at.isoformat(),
            isolation_level=grant.effective_isolation_level,
            degraded=grant.degraded,
            metadata={
                "scope": grant.scope,
                "requested_execution_policy": (
                    grant.requested_execution_policy
                ),
                "effective_execution_policy": (
                    grant.effective_execution_policy
                ),
                "unavailable_protections": grant.unavailable_protections,
            },
        )

    def _emit(self, event: str, **payload) -> None:
        if self.emit is not None:
            self.emit(event, **payload)

    def _arguments_summary(self, call: ToolCall) -> str:
        if call.name == "run_command":
            summary = (
                f"command={str(call.arguments.get('command', ''))[:240]!r}, "
                f"cwd={str(call.arguments.get('cwd', '.'))[:120]!r}"
            )
        elif call.name == "apply_patch":
            summary = (
                f"path={str(call.arguments.get('path', ''))[:240]!r}, "
                f"dry_run={bool(call.arguments.get('dry_run', True))}"
            )
        else:
            summary = f"path={str(call.arguments.get('path', '.'))[:240]!r}"
        return str(self.redactor.redact_text(summary).sanitized)

    def _reject_lifecycle(
        self,
        request: ToolExecutionRequest,
        *,
        error_code: str,
        summary: str,
        risk_classification: str | None = None,
    ) -> None:
        if self.lifecycle is not None:
            self.lifecycle.rejected(
                request.tool_call_id,
                error_code=error_code,
                sanitized_error_summary=summary,
                risk_classification=risk_classification,
            )
