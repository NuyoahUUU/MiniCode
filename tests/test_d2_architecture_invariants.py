from __future__ import annotations

import ast
from pathlib import Path


def test_d2_coordinators_are_orchestration_surfaces() -> None:
    from minicode.agent.coordinators import (
        ContextSkillCoordinator,
        RunLifecycleCoordinator,
        ToolStepCoordinator,
    )

    for coordinator in (
        RunLifecycleCoordinator,
        ContextSkillCoordinator,
        ToolStepCoordinator,
    ):
        assert coordinator.__module__ == "minicode.agent.coordinators"
        assert not {
            "status",
            "run_state",
            "run_context",
            "tool_ledger",
            "approval_broker",
            "checkpoint_store",
        }.intersection(vars(coordinator))
    assert hasattr(ContextSkillCoordinator, "activate_route")


def test_runtime_source_does_not_import_eval() -> None:
    root = Path(__file__).parents[1] / "minicode"
    for path in (root / "runtime").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(
                    not alias.name.startswith("minicode.eval")
                    for alias in node.names
                ), path
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("minicode.eval"), path
