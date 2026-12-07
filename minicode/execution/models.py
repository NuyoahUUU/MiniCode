from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal


class IsolationLevel(StrEnum):
    STRICT = "STRICT"
    HARDENED_PROCESS = "HARDENED_PROCESS"
    NONE = "NONE"


class EnvironmentPolicy(StrEnum):
    MINIMAL = "MINIMAL"


class NetworkPolicy(StrEnum):
    DENY = "DENY"
    INHERIT = "INHERIT"


class FilesystemPolicy(StrEnum):
    WORKSPACE_CWD = "WORKSPACE_CWD"
    READ_ONLY_WORKSPACE = "READ_ONLY_WORKSPACE"


@dataclass(frozen=True)
class ResourceLimits:
    cpu_seconds: int = 60
    memory_bytes: int = 512 * 1024 * 1024
    process_count: int = 1024
    open_files: int = 256
    file_size_bytes: int = 16 * 1024 * 1024


@dataclass(frozen=True)
class ExecutionBackendCapabilities:
    environment_isolation: bool
    temporary_home: bool
    cwd_containment: bool
    process_group_termination: bool
    cpu_limit: bool
    memory_limit: bool
    process_count_limit: bool
    output_limit: bool
    network_isolation: bool
    filesystem_read_only_isolation: bool
    writable_overlay: bool
    symlink_safe_workspace_isolation: bool
    # Separate from write protection: can a tool read host files outside its fixture?
    host_filesystem_read_isolation: bool = False


@dataclass(frozen=True)
class ExecutionPolicy:
    isolation: IsolationLevel
    environment: EnvironmentPolicy
    network: NetworkPolicy
    filesystem: FilesystemPolicy


@dataclass(frozen=True)
class ExecutionPlan:
    requested_policy: ExecutionPolicy
    effective_policy: ExecutionPolicy
    unavailable_protections: tuple[str, ...]
    remaining_risk: str

    @property
    def degraded(self) -> bool:
        return self.requested_policy != self.effective_policy


@dataclass(frozen=True)
class ExecutionPermit:
    permit_id: str
    approval_grant_id: str
    session_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    canonical_arguments_hash: str
    requested_policy: ExecutionPolicy
    effective_policy: ExecutionPolicy
    requested_isolation_level: IsolationLevel
    effective_isolation_level: IsolationLevel
    unavailable_protections: tuple[str, ...]
    issued_at: datetime
    expires_at: datetime
    scope: Literal["single_call"] = "single_call"
    approval_origin: Literal[
        "explicit_user",
        "cli_auto_yes",
        "policy_auto_approved",
    ] = "explicit_user"
    allow_degraded: bool = False


@dataclass(frozen=True)
class ExecutionRequest:
    session_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    workspace: Path
    argv: tuple[str, ...]
    cwd: Path
    timeout_seconds: float
    max_output_bytes: int
    environment_policy: EnvironmentPolicy
    network_policy: NetworkPolicy
    filesystem_policy: FilesystemPolicy
    requested_isolation: IsolationLevel
    resource_limits: ResourceLimits
    arguments_hash: str
    approval_grant_id: str | None = None
    allow_degraded: bool = False

    def __post_init__(self) -> None:
        if not self.argv or any(not isinstance(item, str) or "\x00" in item for item in self.argv):
            raise ValueError("Execution argv must contain non-empty NUL-free strings.")
        if self.timeout_seconds <= 0:
            raise ValueError("Execution timeout must be positive.")
        if self.max_output_bytes < 256:
            raise ValueError("Execution output limit must be at least 256 bytes.")
        if len(self.arguments_hash) != 64:
            raise ValueError("Execution arguments_hash must be a SHA-256 hex digest.")

    @property
    def requested_policy(self) -> ExecutionPolicy:
        return ExecutionPolicy(
            isolation=self.requested_isolation,
            environment=self.environment_policy,
            network=self.network_policy,
            filesystem=self.filesystem_policy,
        )


@dataclass(frozen=True)
class ExecutionResult:
    argv_summary: str
    return_code: int | None
    stdout: str
    stderr: str
    combined_output: str
    timed_out: bool
    output_truncated: bool
    duration_seconds: float
    termination_reason: str
    requested_isolation: IsolationLevel
    isolation_level: IsolationLevel
    backend_name: str
    capabilities: ExecutionBackendCapabilities
    requested_policy: ExecutionPolicy
    effective_policy: ExecutionPolicy
    unavailable_protections: tuple[str, ...]
    remaining_risk: str
    redaction_count: int
    redaction_categories: tuple[str, ...]
    process_tree_reaped: bool
    temporary_root: str
    temporary_root_cleaned: bool


def policy_to_dict(policy: ExecutionPolicy) -> dict[str, Any]:
    return {
        "isolation": policy.isolation.value,
        "environment": policy.environment.value,
        "network": policy.network.value,
        "filesystem": policy.filesystem.value,
    }
