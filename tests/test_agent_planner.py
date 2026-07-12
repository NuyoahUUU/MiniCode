from __future__ import annotations

from pathlib import Path

from minicode.agent.models import AgentStep, ToolCall, ToolResult
from minicode.agent.planner import PlannerState
from minicode.tools.registry import create_default_registry


def _listing_step(
    index: int,
    *,
    path: str,
    files: list[str],
    max_files: int = 120,
    include_hidden: bool = False,
    ok: bool = True,
    include_files_data: bool = True,
) -> AgentStep:
    data = {"files": files} if include_files_data else {}
    return AgentStep(
        index=index,
        thought="inspect",
        tool_call=ToolCall(
            name="list_files",
            arguments={
                "path": path,
                "max_files": max_files,
                "include_hidden": include_hidden,
            },
        ),
        tool_result=ToolResult(
            name="list_files",
            ok=ok,
            content="\n".join(files),
            data=data,
            error=None if ok else "failed",
        ),
    )


def _progress_signal(steps: list[AgentStep], workspace: Path):
    return PlannerState(steps).unchanged_read_only_observation(
        create_default_registry(),
        workspace,
    )


def test_list_files_detects_no_new_information_across_argument_variants(tmp_path):
    files = ["README.md", "minicode/main.py"]
    steps = [
        _listing_step(1, path=".", files=files, max_files=200),
        _listing_step(
            2,
            path=str(tmp_path),
            files=["README.md"],
            max_files=120,
        ),
        _listing_step(
            3,
            path=".",
            files=files,
            max_files=1000,
            include_hidden=True,
        ),
    ]

    signal = _progress_signal(steps, tmp_path)

    assert signal is not None
    assert signal.tool_name == "list_files"
    assert signal.prior_step == 1
    assert signal.current_step == 3


def test_list_files_new_file_resets_semantic_redundancy(tmp_path):
    steps = [
        _listing_step(1, path=".", files=["README.md"]),
        _listing_step(2, path=str(tmp_path), files=["README.md"], max_files=200),
        _listing_step(
            3,
            path=".",
            files=["README.md", "pyproject.toml"],
            include_hidden=True,
        ),
        _listing_step(
            4,
            path=str(tmp_path),
            files=["README.md", "pyproject.toml"],
            max_files=1000,
        ),
    ]

    assert _progress_signal(steps, tmp_path) is None


def test_list_files_malformed_or_failed_results_do_not_trigger_semantic_guard(
    tmp_path,
):
    malformed_steps = [
        _listing_step(1, path=".", files=["README.md"]),
        _listing_step(
            2,
            path=str(tmp_path),
            files=["README.md"],
            max_files=200,
            include_files_data=False,
        ),
        _listing_step(
            3,
            path=".",
            files=["README.md"],
            max_files=1000,
            include_hidden=True,
        ),
    ]
    failed_steps = [
        _listing_step(1, path=".", files=["README.md"]),
        _listing_step(
            2,
            path=str(tmp_path),
            files=["README.md"],
            max_files=200,
            ok=False,
        ),
    ]

    assert _progress_signal(malformed_steps, tmp_path) is None
    assert _progress_signal(failed_steps, tmp_path) is None
