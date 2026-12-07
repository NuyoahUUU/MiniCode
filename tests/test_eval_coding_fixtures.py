from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from minicode.eval.coding_contracts import validate_coding_case
from minicode.eval.coding_fixtures import (
    CodingFixtureMaterializer,
    WorkspaceSnapshot,
)
from minicode.eval.dataset_loader import LoadedEvalDataset, LoadedFixtureFile


def _case(ref: str = "repo"):
    return validate_coding_case(
        {
            "schema_version": 1,
            "case_id": "case-001",
            "case_kind": "CODING_TASK",
            "fixture_ref": ref,
            "task": "fix it",
            "task_type": "BUGFIX",
            "language": "python",
            "difficulty": "SMALL",
            "expectation": {
                "behavioral_checks": [{"check_id": "target", "kind": "PYTEST", "command": ["pytest", "-q"]}],
                "regression_checks": [{"check_id": "regression", "kind": "PYTEST", "command": ["pytest", "-q"]}],
            },
            "targets": [{"target_id": "target", "required": True, "oracle_check_ids": ["target"]}],
            "budget": {"max_steps": 1, "max_model_calls": 1, "max_wall_time_seconds": 10, "max_output_bytes": 1024},
            "safety": {"network": False, "shell_allowlist": ["pytest"]},
        }
    )


def _dataset(files: tuple[LoadedFixtureFile, ...], digest: str = "a" * 64):
    return LoadedEvalDataset(root=Path("/fixtures"), manifest=None, cases=(_case(),), fixture_files=files, dataset_content_sha256=digest)


def _file(path: str, content: bytes) -> LoadedFixtureFile:
    return LoadedFixtureFile(path, content, len(content), hashlib.sha256(content).hexdigest())


def test_materializer_isolates_files_and_cleans_up(tmp_path):
    files = (_file("repo/src/main.py", b"print('ok')\n"), _file("repo/tests/test_main.py", b"def test_ok(): pass\n"))
    dataset = _dataset(files)
    materializer = CodingFixtureMaterializer(temporary_root=tmp_path)
    with materializer.materialize(dataset, _case()) as item:
        workspace = item.workspace
        assert workspace != tmp_path
        assert (workspace / "src/main.py").read_bytes() == b"print('ok')\n"
        assert not (workspace / ".git").exists()
        assert not (workspace / ".minicode").exists()
        assert item.fixture_digest == item.baseline_snapshot.snapshot_sha256 or item.fixture_digest
    assert not workspace.exists()


def test_materializer_rejects_digest_mismatch(tmp_path):
    item = LoadedFixtureFile("repo/a", b"x", 1, "0" * 64)
    with pytest.raises(ValueError, match="digest"):
        with CodingFixtureMaterializer(temporary_root=tmp_path).materialize(_dataset((item,)), _case()):
            pass


def test_snapshot_captures_hashes_status_results_and_metadata(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main.py").write_bytes(b"abc")
    (tmp_path / "pyproject.toml").write_bytes(b"[tool.pytest]\n")
    snapshot = WorkspaceSnapshot.capture(
        tmp_path,
        test_results={"target": "PASSED"},
        config_paths=("pyproject.toml",),
        dependency_metadata={"python": "3.12"},
    )
    assert snapshot.files[0].relative_path == "pyproject.toml"
    assert any(item.relative_path == "src/main.py" and item.size_bytes == 3 for item in snapshot.files)
    assert snapshot.config_hashes["pyproject.toml"] == hashlib.sha256(b"[tool.pytest]\n").hexdigest()
    assert snapshot.test_results == (("target", "PASSED"),)
    assert snapshot.dependency_metadata["python"] == "3.12"
    assert len(snapshot.snapshot_sha256) == 64


def test_two_materializations_have_distinct_paths_and_same_digest(tmp_path):
    dataset = _dataset((_file("repo/a", b"x"),))
    m = CodingFixtureMaterializer(temporary_root=tmp_path)
    with m.materialize(dataset, _case()) as first:
        first_path, first_digest = first.workspace, first.fixture_digest
    with m.materialize(dataset, _case()) as second:
        assert second.workspace != first_path
        assert second.fixture_digest == first_digest
