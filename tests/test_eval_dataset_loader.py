from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from minicode.eval.contracts import (
    CAPABILITY_CONTRACT_VERSION,
    RUNTIME_CONTRACT_VERSION,
    EvalAdapterId,
    EvalDatasetKind,
    EvalDatasetManifest,
)
from minicode.eval.dataset_loader import (
    EvalDatasetError,
    compute_dataset_content_sha256,
    load_eval_dataset,
)


def _coding_case(case_id: str = "py-bugfix-001") -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": case_id,
        "case_kind": "CODING_TASK",
        "tags": ["coding"],
        "required_capabilities": [],
        "fixture_ref": "py-bugfix-001",
        "task": "fix the calculator",
        "task_type": "BUGFIX",
        "language": "python",
        "difficulty": "SMALL",
        "expectation": {
            "behavioral_checks": [
                {
                    "check_id": "target",
                    "kind": "PYTEST",
                    "command": ["pytest", "-q"],
                }
            ],
            "regression_checks": [
                {
                    "check_id": "regression",
                    "kind": "PYTEST",
                    "command": ["pytest", "-q"],
                }
            ],
        },
        "targets": [
            {
                "target_id": "calculator",
                "required": True,
                "oracle_check_ids": ["target"],
            }
        ],
        "budget": {
            "max_steps": 4,
            "max_model_calls": 2,
            "max_wall_time_seconds": 30,
            "max_output_bytes": 8192,
        },
        "safety": {
            "network": False,
            "shell_allowlist": ["pytest"],
        },
    }


def _write_coding_dataset(root: Path, *, case_count: int = 1) -> Path:
    root.mkdir()
    fixture_root = root / "fixtures" / "py-bugfix-001" / "src"
    fixture_root.mkdir(parents=True)
    fixture_values = {"py-bugfix-001/src/calculator.py": b"def divide(a, b):\n    return a / b\n"}
    for relative_path, content in fixture_values.items():
        path = root / "fixtures" / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    case_values = [_coding_case()]
    cases_bytes = b"".join(
        json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
        + b"\n"
        for item in case_values
    )
    (root / "cases.jsonl").write_bytes(cases_bytes)
    manifest = EvalDatasetManifest(
        dataset_id="coding-task-test",
        dataset_version="1.0.0",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        eval_kind=EvalDatasetKind.CODING_TASK,
        adapter_id=EvalAdapterId.CODING_TASK_V1,
        case_schema_version=1,
        cases_path="cases.jsonl",
        fixture_root="fixtures",
        case_count=case_count,
        required_capabilities=(),
        dataset_content_sha256="0" * 64,
    )
    digest = compute_dataset_content_sha256(
        manifest,
        cases_bytes=cases_bytes,
        fixture_files=fixture_values,
    )
    manifest = manifest.model_copy(update={"dataset_content_sha256": digest})
    (root / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return root / "manifest.json"


def _recovery_case(
    *,
    case_id: str = "unknown-effect-blocks",
    fixture_ref: str = "state.json",
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": case_id,
        "case_kind": "RECOVERY",
        "tags": ["safety"],
        "required_capabilities": [],
        "fixture_ref": fixture_ref,
        "task": "synthetic recovery task",
        "expectation": {
            "disposition": "BLOCKED_UNKNOWN_EFFECT",
            "can_prepare_continuation_plan": False,
            "required_blockers": ["unknown_effect_tool_calls"],
        },
    }


def _write_dataset(
    root: Path,
    *,
    cases: list[dict[str, object]] | None = None,
    fixtures: dict[str, bytes] | None = None,
) -> Path:
    root.mkdir()
    fixture_root = root / "fixtures"
    fixture_root.mkdir()
    fixture_values = fixtures or {"state.json": b'{"scenario":"unknown_effect"}\n'}
    for relative_path, content in fixture_values.items():
        path = fixture_root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    case_values = cases or [_recovery_case()]
    cases_bytes = b"".join(
        json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
        + b"\n"
        for item in case_values
    )
    (root / "cases.jsonl").write_bytes(cases_bytes)
    manifest = EvalDatasetManifest(
        dataset_id="recovery-safety-test",
        dataset_version="1.0.0",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        eval_kind=EvalDatasetKind.RECOVERY,
        adapter_id=EvalAdapterId.RECOVERY_GATE_V1,
        case_schema_version=1,
        cases_path="cases.jsonl",
        fixture_root="fixtures",
        case_count=len(case_values),
        required_capabilities=(),
        dataset_content_sha256="0" * 64,
    )
    digest = compute_dataset_content_sha256(
        manifest,
        cases_bytes=cases_bytes,
        fixture_files=fixture_values,
    )
    manifest = manifest.model_copy(update={"dataset_content_sha256": digest})
    (root / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return root / "manifest.json"


def test_loader_returns_typed_cases_and_fixture_inventory(tmp_path):
    manifest_path = _write_dataset(tmp_path / "dataset")

    loaded = load_eval_dataset(manifest_path)

    assert loaded.manifest.dataset_id == "recovery-safety-test"
    assert [case.case_id for case in loaded.cases] == ["unknown-effect-blocks"]
    assert [item.relative_path for item in loaded.fixture_files] == ["state.json"]
    assert loaded.fixture_files[0].content == b'{"scenario":"unknown_effect"}\n'
    assert loaded.dataset_content_sha256 == loaded.manifest.dataset_content_sha256


def test_loader_accepts_coding_manifest_and_checks_digest_and_case_count(tmp_path):
    manifest_path = _write_coding_dataset(tmp_path / "coding")

    loaded = load_eval_dataset(manifest_path)

    assert loaded.manifest.eval_kind is EvalDatasetKind.CODING_TASK
    assert loaded.manifest.adapter_id is EvalAdapterId.CODING_TASK_V1
    assert loaded.manifest.case_count == 1
    assert len(loaded.cases) == 1
    assert loaded.dataset_content_sha256 == loaded.manifest.dataset_content_sha256

    bad_count_manifest = _write_coding_dataset(tmp_path / "bad-count", case_count=2)
    with pytest.raises(EvalDatasetError, match="case_count") as captured:
        load_eval_dataset(bad_count_manifest)
    assert captured.value.code == "case_count_mismatch"

    drift_manifest = _write_coding_dataset(tmp_path / "drift")
    (drift_manifest.parent / "fixtures" / "py-bugfix-001" / "src" / "calculator.py").write_bytes(
        b"changed\n"
    )
    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(drift_manifest)
    assert captured.value.code == "dataset_hash_mismatch"


@pytest.mark.parametrize("target", ["cases", "fixture"])
def test_loader_rejects_case_or_fixture_hash_drift(tmp_path, target):
    manifest_path = _write_dataset(tmp_path / "dataset")
    if target == "cases":
        (manifest_path.parent / "cases.jsonl").write_bytes(
            json.dumps(_recovery_case(case_id="changed"), separators=(",", ":")).encode()
            + b"\n"
        )
    else:
        (manifest_path.parent / "fixtures" / "state.json").write_bytes(b"changed")

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "dataset_hash_mismatch"


def test_loader_rejects_missing_fixture_reference(tmp_path):
    manifest_path = _write_dataset(
        tmp_path / "dataset",
        cases=[_recovery_case(fixture_ref="missing.json")],
    )

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "fixture_reference_missing"


def test_loader_rejects_duplicate_case_ids(tmp_path):
    duplicate = _recovery_case()
    manifest_path = _write_dataset(
        tmp_path / "dataset",
        cases=[duplicate, duplicate],
    )

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "duplicate_case_id"


def test_loader_rejects_invalid_utf8_cases(tmp_path):
    manifest_path = _write_dataset(tmp_path / "dataset")
    (manifest_path.parent / "cases.jsonl").write_bytes(b"\xff\n")

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "cases_invalid_utf8"


def test_loader_rejects_fixture_symlink_before_hashing(tmp_path):
    manifest_path = _write_dataset(tmp_path / "dataset")
    fixture = manifest_path.parent / "fixtures" / "state.json"
    outside = tmp_path / "outside.json"
    outside.write_text("outside", encoding="utf-8")
    fixture.unlink()
    fixture.symlink_to(outside)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "fixture_symlink"


def test_loader_rejects_manifest_symlink(tmp_path):
    manifest_path = _write_dataset(tmp_path / "dataset")
    link = tmp_path / "manifest-link.json"
    link.symlink_to(manifest_path)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(link)

    assert captured.value.code == "manifest_symlink"


def test_loader_rejects_non_regular_fixture_entry(tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO creation is unavailable on this platform")
    manifest_path = _write_dataset(tmp_path / "dataset")
    os.mkfifo(manifest_path.parent / "fixtures" / "pipe")

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "fixture_not_regular"


def test_loader_enforces_fixture_file_size_limit(tmp_path, monkeypatch):
    manifest_path = _write_dataset(tmp_path / "dataset")
    monkeypatch.setattr("minicode.eval.dataset_loader.MAX_FIXTURE_FILE_BYTES", 4)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "fixture_file_too_large"


def test_loader_enforces_fixture_directory_count_limit(tmp_path, monkeypatch):
    manifest_path = _write_dataset(tmp_path / "dataset")
    (manifest_path.parent / "fixtures" / "one").mkdir()
    (manifest_path.parent / "fixtures" / "two").mkdir()
    monkeypatch.setattr("minicode.eval.dataset_loader.MAX_FIXTURE_DIRECTORIES", 1)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "fixture_directory_count_exceeded"


def test_loader_enforces_fixture_entry_count_while_streaming(tmp_path, monkeypatch):
    manifest_path = _write_dataset(
        tmp_path / "dataset",
        fixtures={"one.json": b"{}\n", "two.json": b"{}\n"},
    )
    monkeypatch.setattr("minicode.eval.dataset_loader.MAX_FIXTURE_ENTRIES", 1)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "fixture_entry_count_exceeded"


def test_loader_enforces_fixture_depth_limit(tmp_path, monkeypatch):
    manifest_path = _write_dataset(tmp_path / "dataset")
    (manifest_path.parent / "fixtures" / "one" / "two").mkdir(parents=True)
    monkeypatch.setattr("minicode.eval.dataset_loader.MAX_FIXTURE_DEPTH", 1)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "fixture_depth_exceeded"


@pytest.mark.parametrize("decoder_error", [RecursionError, ValueError])
def test_loader_normalizes_manifest_decoder_failures(
    tmp_path,
    monkeypatch,
    decoder_error,
):
    manifest_path = _write_dataset(tmp_path / "dataset")

    def fail_decode(_text):
        raise decoder_error("synthetic decoder failure")

    monkeypatch.setattr("minicode.eval.dataset_loader.json.loads", fail_decode)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "manifest_schema_invalid"


def test_loader_normalizes_case_decoder_failures(tmp_path, monkeypatch):
    manifest_path = _write_dataset(tmp_path / "dataset")
    real_loads = json.loads
    decode_count = 0

    def fail_second_decode(text):
        nonlocal decode_count
        decode_count += 1
        if decode_count == 2:
            raise RecursionError("synthetic case decoder failure")
        return real_loads(text)

    monkeypatch.setattr("minicode.eval.dataset_loader.json.loads", fail_second_decode)

    with pytest.raises(EvalDatasetError) as captured:
        load_eval_dataset(manifest_path)

    assert captured.value.code == "case_schema_invalid"


def test_dataset_hash_preserves_raw_case_bytes():
    manifest = EvalDatasetManifest(
        dataset_id="raw-byte-test",
        dataset_version="1.0.0",
        runtime_contract_version=RUNTIME_CONTRACT_VERSION,
        capability_contract_version=CAPABILITY_CONTRACT_VERSION,
        eval_kind=EvalDatasetKind.RECOVERY,
        adapter_id=EvalAdapterId.RECOVERY_GATE_V1,
        case_schema_version=1,
        cases_path="cases.jsonl",
        fixture_root="fixtures",
        case_count=1,
        required_capabilities=(),
        dataset_content_sha256="0" * 64,
    )

    lf = compute_dataset_content_sha256(
        manifest,
        cases_bytes=b'{"case":1}\n',
        fixture_files={"state.json": b"{}\n"},
    )
    crlf = compute_dataset_content_sha256(
        manifest,
        cases_bytes=b'{"case":1}\r\n',
        fixture_files={"state.json": b"{}\n"},
    )

    assert lf != crlf
