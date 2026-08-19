from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from minicode.agent.models import ToolCall
from minicode.persistence import SecurityAuditPersistence, security_audit_persistence
from minicode.security.models import RiskAssessment
from minicode.security.policy import SecurityPolicy
from minicode.tools.registry import ToolRegistry
from minicode.trace.logger import JSONLTraceLogger
from minicode.trace.schema import (
    PermissionDeniedPayload,
    PermissionGrantedPayload,
    TraceEventType,
)


@dataclass
class PermissionBroker:
    """Centralized permission review and audit event writer."""

    audit_persistence: SecurityAuditPersistence
    trace: JSONLTraceLogger

    def __post_init__(self) -> None:
        self.audit_persistence = security_audit_persistence(self.audit_persistence)

    def review_tool(
        self,
        *,
        step: int,
        tool_call: ToolCall,
        registry: ToolRegistry,
        workspace: Path,
        policy: SecurityPolicy,
        approved: bool,
        step_id: str | None = None,
        model_call_id: str | None = None,
        tool_call_id: str | None = None,
        parent_call_id: str | None = None,
        approval_metadata: dict[str, object] | None = None,
    ) -> tuple[RiskAssessment, dict[str, object]]:
        assessment = registry.review(
            tool_call,
            workspace=workspace,
            policy=policy,
            approved=approved,
        )
        event = self.audit_persistence.create_permission_event(
            trace_id=self.trace.run_id,
            tool_name=tool_call.name,
            permission_level=assessment.risk_level.value,
            allowed=assessment.allowed,
            approved=approved,
            reason=assessment.reason,
            suggested_action=assessment.suggested_action,
            metadata_json=json.dumps(
                {
                    "tool_call": tool_call.model_dump(),
                    "assessment": assessment.model_dump(mode="json"),
                    "approval": approval_metadata,
                },
                ensure_ascii=True,
            ),
        )
        event_payload = event.model_dump(mode="json")
        del step, parent_call_id
        if assessment.allowed:
            self.trace.record(
                TraceEventType.PERMISSION_GRANTED,
                PermissionGrantedPayload(
                    tool_name=tool_call.name,
                    decision_code="allowed",
                    risk_level=assessment.risk_level.value,
                    approved=approved,
                ),
                step_id=step_id,
                model_call_id=model_call_id,
                tool_call_id=tool_call_id,
            )
        else:
            self.trace.record(
                TraceEventType.PERMISSION_DENIED,
                PermissionDeniedPayload(
                    tool_name=tool_call.name,
                    decision_code="permission_denied",
                    risk_level=assessment.risk_level.value,
                    approved=approved,
                ),
                step_id=step_id,
                model_call_id=model_call_id,
                tool_call_id=tool_call_id,
            )
        return assessment, event_payload
