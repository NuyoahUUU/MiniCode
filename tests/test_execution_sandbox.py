from __future__ import annotations

import json
import os
import sys
import time

import pytest

from minicode.execution.models import (
    EnvironmentPolicy,
    ExecutionPolicy,
    ExecutionRequest,
    FilesystemPolicy,
    IsolationLevel,
    NetworkPolicy,
    ResourceLimits,
)
from minicode.execution.sandbox import (
    ExecutionPolicyError,
    HardenedSubprocessSandbox,
)


def _request(
    tmp_path,
    argv: tuple[str, ...],
    *,
    timeout_seconds: float = 3.0,
    max_output_bytes: int = 16_384,
    isolation: IsolationLevel = IsolationLevel.HARDENED_PROCESS,
    network: NetworkPolicy = NetworkPolicy.INHERIT,
    filesystem: FilesystemPolicy = FilesystemPolicy.WORKSPACE_CWD,
    allow_degraded: bool = False,
) -> ExecutionRequest:
    return ExecutionRequest(
        session_id="sess_test",
        run_id="run_test",
        tool_call_id="tool_test",
        tool_name="test_tool",
        workspace=tmp_path,
        argv=argv,
        cwd=tmp_path,
        timeout_seconds=timeout_seconds,
        max_output_bytes=max_output_bytes,
        environment_policy=EnvironmentPolicy.MINIMAL,
        network_policy=network,
        filesystem_policy=filesystem,
        requested_isolation=isolation,
        resource_limits=ResourceLimits(),
        arguments_hash="a" * 64,
        allow_degraded=allow_degraded,
    )


def test_hardened_environment_drops_parent_secrets_and_uses_temporary_home(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("MINICODE_LLM_API_KEY", "sentinel_secret_value")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "sentinel_aws_secret")
    monkeypatch.setenv("TEST_PASSWORD", "sentinel_password")
    monkeypatch.setenv("SAFE_PARENT_VALUE", "must_not_be_inherited")
    script = (
        "import json, os; "
        "print(json.dumps({'home': os.environ.get('HOME'), "
        "'tmp': os.environ.get('TMPDIR'), "
        "'llm': os.environ.get('MINICODE_LLM_API_KEY'), "
        "'aws': os.environ.get('AWS_SECRET_ACCESS_KEY'), "
        "'pw': os.environ.get('TEST_PASSWORD'), "
        "'extra': os.environ.get('SAFE_PARENT_VALUE')}))"
    )

    result = HardenedSubprocessSandbox().execute(
        _request(tmp_path, (sys.executable, "-c", script))
    )
    observed = json.loads(result.stdout)

    assert result.return_code == 0
    assert observed["llm"] is None
    assert observed["aws"] is None
    assert observed["pw"] is None
    assert observed["extra"] is None
    assert observed["home"] != str(os.path.expanduser("~"))
    assert observed["tmp"].startswith(result.temporary_root)
    assert result.temporary_root_cleaned is True
    assert not os.path.exists(result.temporary_root)


def test_sandbox_rejects_cwd_outside_workspace(tmp_path):
    request = _request(tmp_path, (sys.executable, "--version"))
    escaped = request.__class__(
        **{**request.__dict__, "cwd": tmp_path.parent}
    )

    with pytest.raises(ExecutionPolicyError, match="escapes workspace"):
        HardenedSubprocessSandbox().execute(escaped)


def test_shell_metacharacters_remain_literal_arguments(tmp_path):
    marker = tmp_path / "injected.txt"
    argument = f"hello; touch {marker.name}"
    result = HardenedSubprocessSandbox().execute(
        _request(
            tmp_path,
            (
                sys.executable,
                "-c",
                "import sys; print(sys.argv[1])",
                argument,
            ),
        )
    )

    assert result.return_code == 0
    assert argument in result.stdout
    assert not marker.exists()


def test_output_is_bounded_while_pipes_are_drained(tmp_path):
    script = (
        "import sys; "
        "sys.stdout.write('A' * 200000); sys.stdout.flush(); "
        "sys.stderr.write('B' * 200000); sys.stderr.flush()"
    )

    result = HardenedSubprocessSandbox().execute(
        _request(
            tmp_path,
            (sys.executable, "-c", script),
            max_output_bytes=4096,
        )
    )

    assert result.return_code == 0
    assert result.output_truncated is True
    assert "[output truncated]" in result.combined_output
    assert len(result.combined_output.encode("utf-8")) <= 4096


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group invariant")
def test_timeout_terminates_child_process_group(tmp_path):
    marker = tmp_path / "orphan-marker.txt"
    child_script = (
        "import pathlib, time; time.sleep(1.0); "
        f"pathlib.Path({str(marker)!r}).write_text('orphan')"
    )
    parent_script = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child_script!r}]); "
        "time.sleep(10)"
    )

    result = HardenedSubprocessSandbox().execute(
        _request(
            tmp_path,
            (sys.executable, "-c", parent_script),
            timeout_seconds=0.2,
        )
    )
    time.sleep(1.2)

    assert result.timed_out is True
    assert result.process_tree_reaped is True
    assert result.termination_reason == "timeout"
    assert not marker.exists()


def test_capabilities_are_truthful_and_strict_requires_explicit_degradation(
    tmp_path,
):
    sandbox = HardenedSubprocessSandbox()
    capabilities = sandbox.capabilities()

    assert capabilities.environment_isolation is True
    assert capabilities.temporary_home is True
    assert capabilities.cwd_containment is True
    assert capabilities.output_limit is True
    assert capabilities.network_isolation is False
    assert capabilities.filesystem_read_only_isolation is False

    strict = _request(
        tmp_path,
        (sys.executable, "--version"),
        isolation=IsolationLevel.STRICT,
        network=NetworkPolicy.DENY,
        filesystem=FilesystemPolicy.READ_ONLY_WORKSPACE,
    )
    with pytest.raises(ExecutionPolicyError, match="STRICT"):
        sandbox.execute(strict)

    degraded = strict.__class__(
        **{**strict.__dict__, "allow_degraded": True}
    )
    result = sandbox.execute(degraded)

    assert result.return_code == 0
    assert result.requested_isolation is IsolationLevel.STRICT
    assert result.isolation_level is IsolationLevel.HARDENED_PROCESS
    assert "network_isolation" in result.unavailable_protections
    assert "filesystem_read_only_isolation" in result.unavailable_protections
