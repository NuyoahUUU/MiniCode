from __future__ import annotations

import hashlib
import json
import secrets
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from minicode.execution.models import (
    EnvironmentPolicy,
    ExecutionPermit,
    ExecutionPlan,
    ExecutionPolicy,
    FilesystemPolicy,
    IsolationLevel,
    NetworkPolicy,
)


class ApprovalOrigin(StrEnum):
    EXPLICIT_USER = "explicit_user"
    CLI_AUTO_YES = "cli_auto_yes"
    POLICY_AUTO_APPROVED = "policy_auto_approved"


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    risk_level: str
    reason: str
    arguments_summary: str
    canonical_arguments_hash: str
    requested_execution_policy: dict[str, Any] = Field(default_factory=dict)
    effective_execution_policy: dict[str, Any] = Field(default_factory=dict)
    requested_isolation_level: str
    effective_isolation_level: str
    unavailable_protections: list[str] = Field(default_factory=list)
    degraded: bool = False
    created_at: datetime
    expires_at: datetime


class ApprovalGrant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    grant_id: str
    session_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    canonical_arguments_hash: str
    issued_at: datetime
    expires_at: datetime
    scope: Literal["single_call"] = "single_call"
    requested_execution_policy: dict[str, Any] = Field(default_factory=dict)
    effective_execution_policy: dict[str, Any] = Field(default_factory=dict)
    requested_isolation_level: str
    effective_isolation_level: str
    unavailable_protections: list[str] = Field(default_factory=list)
    degraded: bool = False
    approval_origin: Literal[
        "explicit_user",
        "cli_auto_yes",
        "policy_auto_approved",
    ] = "explicit_user"


class ApprovalVerification(BaseModel):
    model_config = ConfigDict(frozen=True)

    allowed: bool
    reason: str
    grant_id: str


class ExecutionPermitVerification(BaseModel):
    model_config = ConfigDict(frozen=True)

    allowed: bool
    error_code: str
    permit_id: str


class ApprovalBroker:
    """Owns in-process approval decisions and single-use execution Permits."""

    def __init__(
        self,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._grants: dict[str, ApprovalGrant] = {}
        self._consumed: set[str] = set()
        self._permits: dict[str, ExecutionPermit] = {}
        self._permit_status: dict[str, str] = {}
        self._grant_permits: dict[str, str] = {}
        self._lock = threading.RLock()

    def issue(
        self,
        request: ApprovalRequest,
        *,
        origin: ApprovalOrigin = ApprovalOrigin.EXPLICIT_USER,
    ) -> ApprovalGrant:
        with self._lock:
            now = self._aware(self._clock())
            expires_at = self._aware(request.expires_at)
            if expires_at <= now:
                raise ValueError("Cannot issue an already expired approval grant.")
            grant = ApprovalGrant(
                grant_id=f"grant_{secrets.token_urlsafe(24)}",
                session_id=request.session_id,
                run_id=request.run_id,
                tool_call_id=request.tool_call_id,
                tool_name=request.tool_name,
                canonical_arguments_hash=request.canonical_arguments_hash,
                issued_at=now,
                expires_at=expires_at,
                requested_execution_policy=request.requested_execution_policy,
                effective_execution_policy=request.effective_execution_policy,
                requested_isolation_level=request.requested_isolation_level,
                effective_isolation_level=request.effective_isolation_level,
                unavailable_protections=request.unavailable_protections,
                degraded=request.degraded,
                approval_origin=origin.value,
            )
            self._grants[grant.grant_id] = grant
            return grant

    def issue_execution_permit(self, grant: ApprovalGrant) -> ExecutionPermit:
        with self._lock:
            stored = self._grants.get(grant.grant_id)
            if stored is None or stored != grant:
                raise ValueError("Cannot issue a Permit for an unknown approval Grant.")
            if grant.grant_id in self._consumed:
                raise ValueError("Cannot issue a Permit for a consumed approval Grant.")
            if self._aware(self._clock()) >= self._aware(grant.expires_at):
                raise ValueError("Cannot issue a Permit for an expired approval Grant.")
            if grant.grant_id in self._grant_permits:
                raise ValueError("Approval Grant already has an execution Permit.")
            requested_policy = _policy_from_dict(
                grant.requested_execution_policy
            )
            effective_policy = _policy_from_dict(
                grant.effective_execution_policy
            )
            permit = ExecutionPermit(
                permit_id=f"permit_{secrets.token_urlsafe(24)}",
                approval_grant_id=grant.grant_id,
                session_id=grant.session_id,
                run_id=grant.run_id,
                tool_call_id=grant.tool_call_id,
                tool_name=grant.tool_name,
                canonical_arguments_hash=grant.canonical_arguments_hash,
                requested_policy=requested_policy,
                effective_policy=effective_policy,
                requested_isolation_level=IsolationLevel(
                    grant.requested_isolation_level
                ),
                effective_isolation_level=IsolationLevel(
                    grant.effective_isolation_level
                ),
                unavailable_protections=tuple(grant.unavailable_protections),
                issued_at=grant.issued_at,
                expires_at=grant.expires_at,
                approval_origin=grant.approval_origin,
                allow_degraded=grant.degraded,
            )
            self._permits[permit.permit_id] = permit
            self._permit_status[permit.permit_id] = "issued"
            self._grant_permits[grant.grant_id] = permit.permit_id
            return permit

    def verify_and_consume_execution_permit(
        self,
        permit: ExecutionPermit,
        *,
        session_id: str,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        canonical_arguments_hash: str,
        execution_plan: ExecutionPlan,
    ) -> ExecutionPermitVerification:
        with self._lock:
            stored = self._permits.get(permit.permit_id)
            if stored is None or stored != permit:
                return self._permit_denied(
                    permit,
                    "execution_authorization_unknown",
                )
            status = self._permit_status[permit.permit_id]
            if status == "consumed":
                return self._permit_denied(
                    permit,
                    "execution_authorization_consumed",
                )
            if status == "expired" or (
                self._aware(self._clock()) >= self._aware(permit.expires_at)
            ):
                self._permit_status[permit.permit_id] = "expired"
                return self._permit_denied(
                    permit,
                    "execution_authorization_expired",
                )
            if (
                permit.session_id != session_id
                or permit.run_id != run_id
                or permit.tool_call_id != tool_call_id
                or permit.tool_name != tool_name
            ):
                return self._permit_denied(
                    permit,
                    "execution_authorization_identity_mismatch",
                )
            if permit.canonical_arguments_hash != canonical_arguments_hash:
                return self._permit_denied(
                    permit,
                    "execution_authorization_arguments_mismatch",
                )
            if (
                permit.requested_policy != execution_plan.requested_policy
                or permit.effective_policy != execution_plan.effective_policy
                or permit.requested_isolation_level
                != execution_plan.requested_policy.isolation
                or permit.effective_isolation_level
                != execution_plan.effective_policy.isolation
                or permit.unavailable_protections
                != execution_plan.unavailable_protections
                or permit.allow_degraded != execution_plan.degraded
            ):
                return self._permit_denied(
                    permit,
                    "execution_authorization_policy_mismatch",
                )
            self._permit_status[permit.permit_id] = "consumed"
            self._consumed.add(permit.approval_grant_id)
            return ExecutionPermitVerification(
                allowed=True,
                error_code="execution_authorization_consumed",
                permit_id=permit.permit_id,
            )

    def execution_permit_status(self, permit_id: str) -> str | None:
        with self._lock:
            return self._permit_status.get(permit_id)

    def consume(
        self,
        grant: ApprovalGrant,
        *,
        session_id: str,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        canonical_arguments_hash: str,
        requested_execution_policy: Mapping[str, Any],
        effective_execution_policy: Mapping[str, Any],
    ) -> ApprovalVerification:
        with self._lock:
            stored = self._grants.get(grant.grant_id)
            if stored is None or stored != grant:
                return self._denied(grant, "approval_grant_unknown")
            if grant.grant_id in self._consumed:
                return self._denied(grant, "approval_grant_already_consumed")
            if self._aware(self._clock()) >= self._aware(grant.expires_at):
                return self._denied(grant, "approval_grant_expired")
            checks = (
                (grant.session_id == session_id, "approval_session_mismatch"),
                (grant.run_id == run_id, "approval_run_mismatch"),
                (grant.tool_call_id == tool_call_id, "approval_tool_call_mismatch"),
                (grant.tool_name == tool_name, "approval_tool_name_mismatch"),
                (
                    grant.canonical_arguments_hash == canonical_arguments_hash,
                    "approval_arguments_mismatch",
                ),
                (
                    _canonical_json(grant.requested_execution_policy)
                    == _canonical_json(requested_execution_policy),
                    "approval_requested_policy_mismatch",
                ),
                (
                    _canonical_json(grant.effective_execution_policy)
                    == _canonical_json(effective_execution_policy),
                    "approval_effective_policy_mismatch",
                ),
            )
            for matches, reason in checks:
                if not matches:
                    return self._denied(grant, reason)
            if (
                _canonical_json(requested_execution_policy)
                != _canonical_json(effective_execution_policy)
                and not grant.degraded
            ):
                return self._denied(grant, "approval_degradation_not_granted")
            self._consumed.add(grant.grant_id)
            return ApprovalVerification(
                allowed=True,
                reason="approval_grant_consumed",
                grant_id=grant.grant_id,
            )

    @staticmethod
    def _permit_denied(
        permit: ExecutionPermit,
        error_code: str,
    ) -> ExecutionPermitVerification:
        return ExecutionPermitVerification(
            allowed=False,
            error_code=error_code,
            permit_id=permit.permit_id,
        )

    @staticmethod
    def _denied(grant: ApprovalGrant, reason: str) -> ApprovalVerification:
        return ApprovalVerification(
            allowed=False,
            reason=reason,
            grant_id=grant.grant_id,
        )

    @staticmethod
    def _aware(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


def canonical_arguments_hash(arguments: Mapping[str, Any]) -> str:
    canonical = _canonical_json(arguments)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _policy_from_dict(value: Mapping[str, Any]) -> ExecutionPolicy:
    return ExecutionPolicy(
        isolation=IsolationLevel(str(value["isolation"])),
        environment=EnvironmentPolicy(str(value["environment"])),
        network=NetworkPolicy(str(value["network"])),
        filesystem=FilesystemPolicy(str(value["filesystem"])),
    )


def _canonical_json(value: Any) -> str:
    return json.dumps(
        _json_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _json_value(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _json_value(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    return value
