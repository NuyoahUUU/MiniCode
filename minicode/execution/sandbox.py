from __future__ import annotations

import os
import platform
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Protocol

from minicode.execution.environment import minimal_execution_environment
from minicode.execution.models import (
    EnvironmentPolicy,
    ExecutionBackendCapabilities,
    ExecutionPlan,
    ExecutionPolicy,
    ExecutionRequest,
    ExecutionResult,
    FilesystemPolicy,
    IsolationLevel,
    NetworkPolicy,
)
from minicode.security.redaction import Redactor


TRUNCATION_MARKER = "\n[output truncated]"


class ExecutionPolicyError(ValueError):
    pass


class ExecutionSandbox(Protocol):
    def capabilities(self) -> ExecutionBackendCapabilities: ...

    def plan_for_tool(self, tool_name: str) -> ExecutionPlan: ...

    def execute(self, request: ExecutionRequest) -> ExecutionResult: ...


class _BoundedCollector:
    def __init__(self, max_bytes: int) -> None:
        self.storage_limit = max(max_bytes - len(TRUNCATION_MARKER.encode()), 1)
        self.remaining = self.storage_limit
        self.buffers: dict[str, list[bytes]] = {"stdout": [], "stderr": []}
        self.truncated = False
        self.lock = threading.Lock()

    def append(self, stream: str, chunk: bytes) -> None:
        with self.lock:
            take = min(len(chunk), self.remaining)
            if take:
                self.buffers[stream].append(chunk[:take])
                self.remaining -= take
            if take < len(chunk):
                self.truncated = True

    def value(self, stream: str) -> bytes:
        return b"".join(self.buffers[stream])


class HardenedSubprocessSandbox:
    backend_name = "hardened_subprocess"

    def __init__(self, redactor: Redactor | None = None) -> None:
        self.redactor = redactor or Redactor()

    def capabilities(self) -> ExecutionBackendCapabilities:
        posix = os.name == "posix"
        has_resource = False
        if posix:
            try:
                import resource  # noqa: F401

                has_resource = True
            except ImportError:  # pragma: no cover
                pass
        return ExecutionBackendCapabilities(
            environment_isolation=True,
            temporary_home=True,
            cwd_containment=True,
            process_group_termination=posix,
            cpu_limit=has_resource,
            memory_limit=has_resource and platform.system() != "Darwin",
            process_count_limit=has_resource,
            output_limit=True,
            network_isolation=False,
            filesystem_read_only_isolation=False,
            writable_overlay=False,
            symlink_safe_workspace_isolation=False,
        )

    def plan_for_tool(self, tool_name: str) -> ExecutionPlan:
        if tool_name == "run_tests":
            requested = ExecutionPolicy(
                isolation=IsolationLevel.STRICT,
                environment=EnvironmentPolicy.MINIMAL,
                network=NetworkPolicy.DENY,
                filesystem=FilesystemPolicy.READ_ONLY_WORKSPACE,
            )
        elif tool_name == "run_command":
            requested = ExecutionPolicy(
                isolation=IsolationLevel.HARDENED_PROCESS,
                environment=EnvironmentPolicy.MINIMAL,
                network=NetworkPolicy.INHERIT,
                filesystem=FilesystemPolicy.WORKSPACE_CWD,
            )
        else:
            requested = ExecutionPolicy(
                isolation=IsolationLevel.NONE,
                environment=EnvironmentPolicy.MINIMAL,
                network=NetworkPolicy.INHERIT,
                filesystem=FilesystemPolicy.WORKSPACE_CWD,
            )
        capabilities = self.capabilities()
        unavailable: list[str] = []
        if requested.network is NetworkPolicy.DENY and not capabilities.network_isolation:
            unavailable.append("network_isolation")
        if (
            requested.filesystem is FilesystemPolicy.READ_ONLY_WORKSPACE
            and not capabilities.filesystem_read_only_isolation
        ):
            unavailable.append("filesystem_read_only_isolation")
        if (
            requested.isolation is IsolationLevel.STRICT
            and not capabilities.symlink_safe_workspace_isolation
        ):
            unavailable.append("symlink_safe_workspace_isolation")
        effective_isolation = (
            IsolationLevel.HARDENED_PROCESS
            if requested.isolation is IsolationLevel.STRICT and unavailable
            else requested.isolation
        )
        effective = ExecutionPolicy(
            isolation=effective_isolation,
            environment=requested.environment,
            network=(
                requested.network
                if capabilities.network_isolation
                else NetworkPolicy.INHERIT
            ),
            filesystem=(
                requested.filesystem
                if capabilities.filesystem_read_only_isolation
                else FilesystemPolicy.WORKSPACE_CWD
            ),
        )
        return ExecutionPlan(
            requested_policy=requested,
            effective_policy=effective,
            unavailable_protections=tuple(unavailable),
            remaining_risk=(
                "No subprocess isolation applies; workspace access remains "
                "constrained by Tool policy and SecurityPolicy."
                if requested.isolation is IsolationLevel.NONE
                else "Process environment, HOME, output, resources, and "
                "process-tree lifecycle are hardened; network and host "
                "filesystem access are not OS-isolated."
            ),
        )

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        workspace = request.workspace.expanduser().resolve()
        cwd = request.cwd.expanduser().resolve()
        try:
            cwd.relative_to(workspace)
        except ValueError as exc:
            raise ExecutionPolicyError(
                f"Execution cwd escapes workspace: {request.cwd}"
            ) from exc
        if not cwd.is_dir():
            raise ExecutionPolicyError(f"Execution cwd is not a directory: {cwd}")

        capabilities = self.capabilities()
        unavailable = self._unavailable_protections(request, capabilities)
        if request.requested_isolation is IsolationLevel.STRICT and unavailable:
            if not request.allow_degraded:
                raise ExecutionPolicyError(
                    "STRICT execution is unavailable without explicit approved "
                    "degradation: " + ", ".join(unavailable)
                )
            effective_isolation = IsolationLevel.HARDENED_PROCESS
        else:
            effective_isolation = request.requested_isolation
        effective_policy = ExecutionPolicy(
            isolation=effective_isolation,
            environment=request.environment_policy,
            network=(
                request.network_policy
                if capabilities.network_isolation
                else NetworkPolicy.INHERIT
            ),
            filesystem=(
                request.filesystem_policy
                if capabilities.filesystem_read_only_isolation
                else FilesystemPolicy.WORKSPACE_CWD
            ),
        )

        started = time.monotonic()
        collector = _BoundedCollector(request.max_output_bytes)
        timed_out = False
        process_tree_reaped = False
        return_code: int | None = None
        termination_reason = "completed"
        temporary_root = ""
        with tempfile.TemporaryDirectory(prefix="minicode-exec-") as root_text:
            temporary_root = root_text
            root = Path(root_text)
            home = root / "home"
            temp = root / "tmp"
            home.mkdir(mode=0o700)
            temp.mkdir(mode=0o700)
            process = subprocess.Popen(
                request.argv,
                cwd=cwd,
                env=minimal_execution_environment(home, temp),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                start_new_session=os.name == "posix",
                preexec_fn=(
                    _resource_limiter(request)
                    if os.name == "posix"
                    else None
                ),
            )
            readers = [
                threading.Thread(
                    target=_drain,
                    args=(process.stdout, collector, "stdout"),
                    daemon=True,
                ),
                threading.Thread(
                    target=_drain,
                    args=(process.stderr, collector, "stderr"),
                    daemon=True,
                ),
            ]
            for reader in readers:
                reader.start()
            try:
                return_code = process.wait(timeout=request.timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                termination_reason = "timeout"
                _terminate_process_tree(process)
                return_code = process.wait()
            finally:
                for reader in readers:
                    reader.join(timeout=2)
                if process.poll() is None:
                    _terminate_process_tree(process)
                    return_code = process.wait()
                process_tree_reaped = process.poll() is not None and all(
                    not reader.is_alive() for reader in readers
                )

            stdout_result = self.redactor.redact_text(
                collector.value("stdout").decode("utf-8", errors="replace")
            )
            stderr_result = self.redactor.redact_text(
                collector.value("stderr").decode("utf-8", errors="replace")
            )
            stdout = str(stdout_result.sanitized)
            stderr = str(stderr_result.sanitized)
            combined = stdout
            if stderr:
                combined += ("\n" if combined else "") + stderr
            output_truncated = collector.truncated
            if output_truncated:
                combined = _bounded_text(
                    combined,
                    request.max_output_bytes,
                    TRUNCATION_MARKER,
                )

        duration = time.monotonic() - started
        categories = tuple(
            sorted(set(stdout_result.categories).union(stderr_result.categories))
        )
        remaining_risk = (
            "Process environment, HOME, output, resources, and process-tree "
            "lifecycle are hardened; network and host filesystem access are not "
            "OS-isolated."
        )
        return ExecutionResult(
            argv_summary=f"{Path(request.argv[0]).name} ({len(request.argv) - 1} args)",
            return_code=return_code,
            stdout=stdout,
            stderr=stderr,
            combined_output=combined or "(no output)",
            timed_out=timed_out,
            output_truncated=output_truncated,
            duration_seconds=duration,
            termination_reason=termination_reason,
            requested_isolation=request.requested_isolation,
            isolation_level=effective_isolation,
            backend_name=self.backend_name,
            capabilities=capabilities,
            requested_policy=request.requested_policy,
            effective_policy=effective_policy,
            unavailable_protections=tuple(unavailable),
            remaining_risk=remaining_risk,
            redaction_count=(
                stdout_result.redaction_count + stderr_result.redaction_count
            ),
            redaction_categories=categories,
            process_tree_reaped=process_tree_reaped,
            temporary_root=temporary_root,
            temporary_root_cleaned=not Path(temporary_root).exists(),
        )

    @staticmethod
    def _unavailable_protections(
        request: ExecutionRequest,
        capabilities: ExecutionBackendCapabilities,
    ) -> list[str]:
        unavailable: list[str] = []
        if (
            request.network_policy is NetworkPolicy.DENY
            and not capabilities.network_isolation
        ):
            unavailable.append("network_isolation")
        if (
            request.filesystem_policy is FilesystemPolicy.READ_ONLY_WORKSPACE
            and not capabilities.filesystem_read_only_isolation
        ):
            unavailable.append("filesystem_read_only_isolation")
        if request.requested_isolation is IsolationLevel.STRICT:
            if not capabilities.symlink_safe_workspace_isolation:
                unavailable.append("symlink_safe_workspace_isolation")
        return unavailable


def _drain(pipe, collector: _BoundedCollector, stream: str) -> None:
    if pipe is None:
        return
    try:
        while True:
            chunk = pipe.read(8192)
            if not chunk:
                break
            collector.append(stream, chunk)
    finally:
        pipe.close()


def _terminate_process_tree(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=0.5)
            return
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    else:  # pragma: no cover - Windows fallback
        process.terminate()
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            process.kill()


def _resource_limiter(request: ExecutionRequest):
    def apply_limits() -> None:
        import resource

        limits = request.resource_limits
        _set_limit(resource, "RLIMIT_CPU", limits.cpu_seconds)
        if platform.system() != "Darwin":
            _set_limit(resource, "RLIMIT_AS", limits.memory_bytes)
        _set_limit(resource, "RLIMIT_NPROC", limits.process_count)
        _set_limit(resource, "RLIMIT_NOFILE", limits.open_files)
        _set_limit(resource, "RLIMIT_FSIZE", limits.file_size_bytes)

    return apply_limits


def _set_limit(resource_module, name: str, value: int) -> None:
    resource_id = getattr(resource_module, name, None)
    if resource_id is None:
        return
    current_soft, current_hard = resource_module.getrlimit(resource_id)
    hard = value if current_hard < 0 else min(value, current_hard)
    soft = min(value, hard)
    resource_module.setrlimit(resource_id, (soft, hard))


def _bounded_text(text: str, max_bytes: int, marker: str) -> str:
    marker_bytes = marker.encode("utf-8")
    budget = max(max_bytes - len(marker_bytes), 0)
    prefix = text.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    return prefix + marker
