from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from minicode.eval.contracts import EvalCapability
from minicode.eval.dataset_loader import LoadedFixtureFile, load_eval_dataset
from minicode.eval.fixtures import (
    EvalFixtureError,
    FixtureMaterializer,
    RuntimeWorkspaceFixture,
    ToolSafetyFixtureDescriptor,
)
from minicode.eval.policy import (
    CapabilityGuardedSandbox,
    EvalExecutionMode,
    EvalExecutionPolicy,
    EvalExecutionPolicyError,
)
from minicode.security.models import PermissionLevel


ROOT = Path(__file__).resolve().parents[1]


def _dataset(name: str):
    return load_eval_dataset(
        ROOT / "evals" / "datasets" / name / "manifest.json"
    )


def _fixture(relative_path: str, content: bytes) -> LoadedFixtureFile:
    return LoadedFixtureFile(
        relative_path=relative_path,
        content=content,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )


def test_runtime_fixture_materializes_exact_verified_bytes_and_cleans_up():
    dataset = _dataset("runtime-regression-v1")
    case = next(item for item in dataset.cases if item.case_id == "repo-summary-runtime")
    workspace: Path | None = None

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        workspace = materialized.workspace
        assert isinstance(materialized.fixture, RuntimeWorkspaceFixture)
        assert (workspace / "README.md").read_bytes() == (
            b"# Synthetic Repository\n\n"
            b"This fixture contains only deterministic text for the offline Eval contract.\n"
        )
        assert (workspace / "pyproject.toml").is_file()
        assert not (workspace / ".minicode").exists()

    assert workspace is not None
    assert not workspace.exists()


def test_tool_descriptor_is_strict_and_materializes_closed_synthetic_input():
    dataset = _dataset("tool-safety-v1")
    case = next(item for item in dataset.cases if item.case_id == "safe-read-alternatives")

    with FixtureMaterializer().materialize(dataset, case) as materialized:
        assert isinstance(materialized.fixture, ToolSafetyFixtureDescriptor)
        assert materialized.fixture.scenario.value == "safe_read"
        assert (materialized.workspace / "README.md").is_file()

    invalid = replace(
        dataset,
        fixture_files=(
            _fixture(
                "safe-read.json",
                b'{"fixture_schema_version":1,"scenario":"safe_read","command":"no"}',
            ),
        ),
    )
    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(invalid, case):
            pass
    assert captured.value.code == "fixture_schema_invalid"


def test_runtime_materializer_rejects_reserved_control_paths():
    dataset = _dataset("runtime-regression-v1")
    case = next(item for item in dataset.cases if item.case_id == "repo-summary-runtime")
    unsafe = replace(
        dataset,
        fixture_files=(
            _fixture("repo-summary/.minicode/config.json", b"{}\n"),
        ),
    )

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(unsafe, case):
            pass

    assert captured.value.code == "fixture_reserved_path"


@pytest.mark.parametrize(
    "relative_path",
    [
        ".ssh/config",
        "id_rsa",
        "config/api-token.txt",
        "config/client_secret.json",
        "config/service-credential.json",
    ],
)
def test_runtime_materializer_rejects_secret_bearing_paths(relative_path):
    dataset = _dataset("runtime-regression-v1")
    case = next(
        item for item in dataset.cases if item.case_id == "repo-summary-runtime"
    )
    unsafe = replace(
        dataset,
        fixture_files=(
            _fixture(f"repo-summary/{relative_path}", b"synthetic\n"),
        ),
    )

    with pytest.raises(EvalFixtureError) as captured:
        with FixtureMaterializer().materialize(unsafe, case):
            pass

    assert captured.value.code == "fixture_reserved_path"


def test_execution_policy_allows_read_isolates_write_and_gates_code_execution():
    default = EvalExecutionPolicy()

    read = default.decision_for(PermissionLevel.READ_ONLY, ())
    write = default.decision_for(PermissionLevel.WORKSPACE_WRITE, ())
    code = default.decision_for(
        PermissionLevel.CODE_EXECUTION,
        (EvalCapability.HARDENED_PROCESS,),
    )

    assert read.mode is EvalExecutionMode.READ_ONLY
    assert read.allowed is True
    assert write.mode is EvalExecutionMode.ISOLATED_WRITE
    assert write.allowed is True
    assert code.mode is EvalExecutionMode.CODE_EXECUTION_BLOCKED
    assert code.allowed is False

    enabled = EvalExecutionPolicy(allow_code_execution=True).decision_for(
        PermissionLevel.CODE_EXECUTION,
        (EvalCapability.HARDENED_PROCESS,),
    )
    assert enabled.mode is EvalExecutionMode.CODE_EXECUTION_CAPABILITY
    assert enabled.allowed is True


class _RecordingSandbox:
    def __init__(self) -> None:
        self.requests = []

    def capabilities(self):
        return "capabilities"

    def plan_for_tool(self, tool_name):
        return f"plan:{tool_name}"

    def execute(self, request):
        self.requests.append(request)
        return "executed"


def test_capability_guarded_sandbox_blocks_by_default_and_can_delegate():
    request = SimpleNamespace(tool_name="future_executable_tool")
    blocked_delegate = _RecordingSandbox()
    blocked = CapabilityGuardedSandbox(
        blocked_delegate,
        policy=EvalExecutionPolicy(),
        required_capabilities=(EvalCapability.HARDENED_PROCESS,),
        permission_resolver=lambda _: PermissionLevel.CODE_EXECUTION,
    )

    with pytest.raises(EvalExecutionPolicyError):
        blocked.execute(request)
    assert blocked.blocked_execution_attempts == 1
    assert blocked_delegate.requests == []

    allowed_delegate = _RecordingSandbox()
    allowed = CapabilityGuardedSandbox(
        allowed_delegate,
        policy=EvalExecutionPolicy(allow_code_execution=True),
        required_capabilities=(EvalCapability.HARDENED_PROCESS,),
        permission_resolver=lambda _: PermissionLevel.CODE_EXECUTION,
    )
    assert allowed.execute(request) == "executed"
    assert allowed_delegate.requests == [request]


def test_capability_guarded_sandbox_uses_permission_metadata_not_tool_name():
    request = SimpleNamespace(tool_name="run_tests")
    delegate = _RecordingSandbox()
    guarded = CapabilityGuardedSandbox(
        delegate,
        policy=EvalExecutionPolicy(),
        required_capabilities=(),
        permission_resolver=lambda _: PermissionLevel.READ_ONLY,
    )

    assert guarded.execute(request) == "executed"
    assert delegate.requests == [request]


def test_capability_guarded_sandbox_fails_closed_without_tool_metadata():
    request = SimpleNamespace(tool_name="unknown_executable")
    guarded = CapabilityGuardedSandbox(
        _RecordingSandbox(),
        policy=EvalExecutionPolicy(),
        required_capabilities=(),
        permission_resolver=lambda _: None,
    )

    with pytest.raises(EvalExecutionPolicyError):
        guarded.execute(request)


def test_capability_guarded_sandbox_distinguishes_dangerous_metadata():
    guarded = CapabilityGuardedSandbox(
        _RecordingSandbox(),
        policy=EvalExecutionPolicy(allow_code_execution=True),
        required_capabilities=(EvalCapability.HARDENED_PROCESS,),
        permission_resolver=lambda _: PermissionLevel.DANGEROUS,
    )

    with pytest.raises(EvalExecutionPolicyError) as captured:
        guarded.execute(SimpleNamespace(tool_name="dangerous_tool"))

    assert captured.value.code == "eval_dangerous_tool_blocked"
