from __future__ import annotations

import os
from pathlib import Path

import pytest

import minicode.eval as eval_api
import minicode.eval.report_io as report_io


ROOT = Path(__file__).parents[1]


def _report():
    dataset = eval_api.load_eval_dataset(
        ROOT / "evals" / "datasets" / "runtime-regression-v1" / "manifest.json"
    )
    batch = eval_api.EvalDatasetExecutionBatch(
        dataset=dataset,
        results=eval_api.EvalRunner().run_suite(dataset),
    )
    return eval_api.build_eval_report(dataset, (batch,))


def test_report_writer_uses_explicit_contained_path_and_roundtrip_verifies(tmp_path):
    assert hasattr(eval_api, "write_eval_report")
    workspace = tmp_path / "workspace"
    output_parent = workspace / "reports"
    output_parent.mkdir(parents=True)
    report = _report()

    written = eval_api.write_eval_report(
        workspace,
        Path("reports/eval.json"),
        report,
    )

    assert written == output_parent / "eval.json"
    assert eval_api.read_eval_report(written) == report
    assert written.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("relative", [Path("../escape.json"), Path("/tmp/out.json")])
def test_report_writer_rejects_escape_or_absolute_output(tmp_path, relative):
    assert hasattr(eval_api, "write_eval_report")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with pytest.raises(eval_api.EvalReportIOError):
        eval_api.write_eval_report(workspace, relative, _report())


def test_report_writer_rejects_symlink_parent_and_existing_target(tmp_path):
    assert hasattr(eval_api, "write_eval_report")
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (workspace / "linked").symlink_to(outside, target_is_directory=True)

    with pytest.raises(eval_api.EvalReportIOError) as captured:
        eval_api.write_eval_report(
            workspace,
            Path("linked/report.json"),
            _report(),
        )
    assert captured.value.code == "report_output_parent_unsafe"

    existing = workspace / "existing.json"
    existing.write_text("owned", encoding="utf-8")
    with pytest.raises(eval_api.EvalReportIOError) as captured:
        eval_api.write_eval_report(workspace, Path("existing.json"), _report())
    assert captured.value.code == "report_output_exists"
    assert existing.read_text(encoding="utf-8") == "owned"


def test_report_reader_rejects_symlink_or_non_regular_file(tmp_path):
    assert hasattr(eval_api, "read_eval_report")
    target = tmp_path / "target.json"
    target.write_text(eval_api.encode_eval_report(_report()), encoding="utf-8")
    link = tmp_path / "link.json"
    link.symlink_to(target)

    with pytest.raises(eval_api.EvalReportIOError):
        eval_api.read_eval_report(link)

    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "report.pipe"
        os.mkfifo(fifo)
        with pytest.raises(eval_api.EvalReportIOError):
            eval_api.read_eval_report(fifo)


def test_report_writer_removes_published_target_when_directory_fsync_fails(
    tmp_path,
    monkeypatch,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "report.json"
    report = _report()
    real_fsync = report_io.os.fsync
    calls = 0

    def fail_second_fsync(descriptor):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("synthetic directory fsync failure")
        return real_fsync(descriptor)

    monkeypatch.setattr(report_io.os, "fsync", fail_second_fsync)

    with pytest.raises(eval_api.EvalReportIOError):
        eval_api.write_eval_report(workspace, Path("report.json"), report)

    assert not target.exists()


def test_report_writer_canonicalizes_workspace_ancestor_alias(tmp_path):
    real_parent = tmp_path / "real"
    workspace = real_parent / "workspace"
    workspace.mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(real_parent, target_is_directory=True)

    written = eval_api.write_eval_report(
        alias / "workspace",
        Path("report.json"),
        _report(),
    )

    assert written == workspace / "report.json"
    assert eval_api.read_eval_report(written).report_id.startswith("evalrpt_")
