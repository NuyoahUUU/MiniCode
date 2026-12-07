from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from typer.testing import CliRunner

from minicode.cli import app
from minicode.evolve import (
    ArchiveEntry,
    EvolutionArchive,
    EvolutionConfig,
    EvolutionEngine,
    ParentSelector,
    build_evolution_report_data,
    export_evolution_report,
    render_html_report,
)
from minicode.harness import load_harness_spec
from minicode.memory.store import SQLiteStore


def test_meta_harness_offline_evolution_dedup_and_token_improvement(
    tmp_path: Path,
) -> None:
    engine = EvolutionEngine()
    summary = engine.run(
        EvolutionConfig(
            workspace=tmp_path,
            benchmark_id="coding-task-v1",
            mode="meta-harness",
            generations=4,
            budget_usd=Decimal("2.0"),
            seed=42,
            offline=True,
        )
    )
    assert summary.mode == "meta-harness"
    assert summary.generations_completed == 4
    assert summary.total_candidates == 5
    assert summary.budget_exhausted is False
    assert summary.baseline_pass_rate == 1.0
    assert summary.best_pass_rate == 1.0
    assert summary.best_train_score > summary.baseline_train_score
    assert summary.best_harness_path is not None
    best_harness_file = Path(summary.best_harness_path)
    assert best_harness_file.is_file()
    loaded_best = load_harness_spec(best_harness_file)
    assert loaded_best.spec_hash == summary.best_harness_spec_hash

    store = SQLiteStore(tmp_path)
    archive = EvolutionArchive(store.evolution_archive_persistence)
    entries = archive.list_entries(run_id=summary.run_id)
    assert len(entries) == 5
    assert all(entry.mode == "meta-harness" for entry in entries)
    # Every generation produces a unique HarnessSpec hash (deduplicated)
    assert len({entry.harness_spec_hash for entry in entries}) == 5
    # Verify snapshots exist on disk for every candidate
    for entry in entries:
        metrics = json.loads(entry.metrics_json)
        assert Path(metrics["harness_path"]).is_file()
        assert entry.verdict == "VALID"


def test_meta_harness_pareto_selector_and_budget_cutoff(tmp_path: Path) -> None:
    entries = [
        ArchiveEntry(
            candidate_id="m_high_tok",
            run_id="r1",
            generation=0,
            benchmark_id="coding-task-v1",
            mode="meta-harness",
            code_sha256="h1",
            harness_spec_hash="h1",
            train_score=1.0,
            latency_ms=10.0,
            total_tokens=20000,
            verdict="VALID",
            metrics_json=json.dumps({"pass_rate": 1.0}),
            created_at="2026-12-07T00:00:00+00:00",
        ),
        ArchiveEntry(
            candidate_id="m_low_tok",
            run_id="r1",
            generation=1,
            benchmark_id="coding-task-v1",
            mode="meta-harness",
            code_sha256="h2",
            harness_spec_hash="h2",
            train_score=1.1,
            latency_ms=12.0,
            total_tokens=12000,
            verdict="VALID",
            metrics_json=json.dumps({"pass_rate": 1.0}),
            created_at="2026-12-07T00:00:01+00:00",
        ),
        ArchiveEntry(
            candidate_id="m_lower_pass_very_lean",
            run_id="r1",
            generation=2,
            benchmark_id="coding-task-v1",
            mode="meta-harness",
            code_sha256="h3",
            harness_spec_hash="h3",
            train_score=0.6,
            latency_ms=8.0,
            total_tokens=5000,
            verdict="VALID",
            metrics_json=json.dumps({"pass_rate": 0.5}),
            created_at="2026-12-07T00:00:02+00:00",
        ),
    ]
    frontier = ParentSelector.pareto_frontier(entries, cost_metric="total_tokens")
    assert [e.candidate_id for e in frontier] == ["m_low_tok", "m_lower_pass_very_lean"]

    engine = EvolutionEngine()
    budget_summary = engine.run(
        EvolutionConfig(
            workspace=tmp_path / "budget",
            benchmark_id="coding-task-v1",
            mode="meta-harness",
            generations=6,
            budget_usd=Decimal("0.0005"),
            seed=7,
            offline=True,
        )
    )
    assert budget_summary.budget_exhausted is True
    assert "exhausted" in budget_summary.stopped_reason
    assert budget_summary.generations_completed < 6


def test_dual_mode_reports_and_html_svg_escaping(tmp_path: Path) -> None:
    engine = EvolutionEngine()

    # 1. Code mode report
    ws_code = tmp_path / "code_ws"
    code_summary = engine.run(
        EvolutionConfig(
            workspace=ws_code,
            benchmark_id="opt-scheduling-v1",
            mode="code",
            generations=3,
            budget_usd=Decimal("1.0"),
            seed=42,
            offline=True,
        )
    )
    code_md, code_html = export_evolution_report(ws_code, code_summary.run_id, tmp_path / "rep_code")
    assert code_md.is_file() and code_html.is_file()
    code_html_text = code_html.read_text(encoding="utf-8")
    code_without_xmlns = code_html_text.replace('xmlns="http://www.w3.org/2000/svg"', "")
    assert "http://" not in code_without_xmlns and "https://" not in code_without_xmlns
    assert "<script" not in code_html_text and "<link " not in code_html_text
    assert code_html_text.count("<svg") == 3
    assert "Baseline (Gen 0)" in code_html_text
    assert "Single-Round (Gen 1)" in code_html_text
    assert "Best Multi-Gen" in code_html_text
    assert "Latency (ms)" in code_html_text

    # 2. Meta-harness mode report
    ws_meta = tmp_path / "meta_ws"
    meta_summary = engine.run(
        EvolutionConfig(
            workspace=ws_meta,
            benchmark_id="coding-task-v1",
            mode="meta-harness",
            generations=3,
            budget_usd=Decimal("1.0"),
            seed=42,
            offline=True,
        )
    )
    meta_md, meta_html = export_evolution_report(ws_meta, meta_summary.run_id, tmp_path / "rep_meta")
    meta_md_text = meta_md.read_text(encoding="utf-8")
    meta_html_text = meta_html.read_text(encoding="utf-8")
    assert "minicode run" in meta_md_text and "--harness" in meta_md_text
    meta_without_xmlns = meta_html_text.replace('xmlns="http://www.w3.org/2000/svg"', "")
    assert "http://" not in meta_without_xmlns and "https://" not in meta_without_xmlns
    assert "<script" not in meta_html_text and "<link " not in meta_html_text
    assert meta_html_text.count("<svg") == 3
    assert "Total Tokens" in meta_html_text
    assert "Pass Rate" in meta_html_text
    assert meta_summary.best_harness_path in meta_html_text

    # 3. XSS / SVG injection escaping verification
    ws_xss = tmp_path / "xss_ws"
    store = SQLiteStore(ws_xss)
    store.initialize()
    archive = EvolutionArchive(store.evolution_archive_persistence)
    archive.record(
        ArchiveEntry(
            candidate_id="cand_<script>alert(1)</script>",
            run_id="run_xss",
            generation=0,
            benchmark_id="opt-scheduling-v1",
            code_sha256="abc",
            harness_spec_hash="def",
            train_score=1.0,
            latency_ms=1.0,
            verdict="VALID",
            metrics_json=json.dumps({"mutation_summary": '<img src=x onerror="alert(1)"> & > <'}),
            created_at="2026-12-07T00:00:00+00:00",
        )
    )
    data = build_evolution_report_data(archive, "run_xss")
    rendered = render_html_report(data)
    assert "<script>alert(1)</script>" not in rendered
    assert '<img src=x' not in rendered
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "&lt;img src=x" in rendered


def test_cli_meta_harness_run_with_report_dir_and_evolve_report(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    ws = tmp_path / "cli_ws"
    auto_rep = tmp_path / "auto_report"
    res = runner.invoke(
        app,
        [
            "evolve",
            "run",
            "--mode",
            "meta-harness",
            "--benchmark",
            "coding-task-v1",
            "--generations",
            "3",
            "--budget-usd",
            "1.0",
            "--workspace",
            str(ws),
            "--report-dir",
            str(auto_rep),
            "--offline",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Best Harness File:" in res.output
    assert "minicode run" in res.output
    assert (auto_rep / "evolution_report.md").is_file()
    assert (auto_rep / "evolution_report.html").is_file()

    run_id = next(
        line.split("Evolution Run:", 1)[1].strip()
        for line in res.output.splitlines()
        if line.startswith("Evolution Run:")
    )
    manual_rep = tmp_path / "manual_report"
    rep_res = runner.invoke(
        app,
        [
            "evolve",
            "report",
            "--run-id",
            run_id,
            "--workspace",
            str(ws),
            "--output-dir",
            str(manual_rep),
        ],
    )
    assert rep_res.exit_code == 0, rep_res.output
    assert (manual_rep / "evolution_report.md").is_file()
    assert (manual_rep / "evolution_report.html").is_file()
