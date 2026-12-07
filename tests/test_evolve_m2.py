from __future__ import annotations

import json
import random
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from minicode.cli import app
from minicode.eval.coding_fixtures import WorkspaceSnapshot
from minicode.eval.optimization_oracle import (
    OptimizationOracle,
    OptimizationVerdict,
    load_optimization_benchmark,
    verify_jssp_schedule,
)
from minicode.evolve import (
    ArchiveEntry,
    EvolutionArchive,
    EvolutionConfig,
    EvolutionEngine,
    ParentSelector,
)
from minicode.harness import LLMPolicy, default_harness
from minicode.memory.store import SQLiteStore


def test_opt_scheduling_benchmark_manifest_and_baseline() -> None:
    benchmark = load_optimization_benchmark("opt-scheduling-v1")
    assert benchmark.dataset_id == "opt-scheduling-v1"
    assert len(benchmark.train_instances) == 7
    assert len(benchmark.holdout_instances) == 3

    oracle = OptimizationOracle()
    train_base, holdout_base, train_eval, holdout_eval = oracle.evaluate_baseline(
        benchmark
    )
    assert len(train_base) == 7
    assert len(holdout_base) == 3
    assert train_eval.verdict is OptimizationVerdict.VALID
    assert holdout_eval.verdict is OptimizationVerdict.VALID
    assert train_eval.score == pytest.approx(1.0, abs=1e-3)
    assert holdout_eval.score == pytest.approx(1.0, abs=1e-3)


def test_optimization_oracle_rejects_infeasible_tampered_and_timeout(
    tmp_path: Path,
) -> None:
    sample_instance = {
        "instance_id": "unit-2x2",
        "num_jobs": 2,
        "num_machines": 2,
        "jobs": [
            [[0, 4], [1, 5]],
            [[0, 3], [1, 2]],
        ],
    }

    # 1. Direct JSSP verifier: machine overlap, precedence violation, missing operation
    ok_overlap, _, reason_overlap = verify_jssp_schedule(
        sample_instance,
        {
            "schedule": [
                {"job": 0, "op": 0, "machine": 0, "start": 0, "end": 4},
                {"job": 1, "op": 0, "machine": 0, "start": 2, "end": 5},
                {"job": 0, "op": 1, "machine": 1, "start": 4, "end": 9},
                {"job": 1, "op": 1, "machine": 1, "start": 9, "end": 11},
            ]
        },
    )
    assert not ok_overlap and "machine overlap" in (reason_overlap or "")

    ok_prec, _, reason_prec = verify_jssp_schedule(
        sample_instance,
        {
            "schedule": [
                {"job": 0, "op": 0, "machine": 0, "start": 3, "end": 7},
                {"job": 0, "op": 1, "machine": 1, "start": 2, "end": 7},
                {"job": 1, "op": 0, "machine": 0, "start": 0, "end": 3},
                {"job": 1, "op": 1, "machine": 1, "start": 7, "end": 9},
            ]
        },
    )
    assert not ok_prec and "job precedence violated" in (reason_prec or "")

    ok_missing, _, reason_missing = verify_jssp_schedule(
        sample_instance,
        {"schedule": [{"job": 0, "op": 0, "machine": 0, "start": 0, "end": 4}]},
    )
    assert not ok_missing and "expected 4 scheduled operations" in (reason_missing or "")

    # 2. Oracle workspace checks: invalid schedule, tampering, and timeout
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "train_instances.json").write_text(json.dumps([sample_instance]), encoding="utf-8")
    (ws / "solver.py").write_text(
        "def solve(inst):\n    return {'schedule': []}\n",
        encoding="utf-8",
    )
    baseline_snap = WorkspaceSnapshot.capture(ws)

    oracle = OptimizationOracle(timeout_seconds=1.5)
    invalid_eval = oracle.evaluate_workspace(
        ws,
        [sample_instance],
        baseline_makespans={"unit-2x2": 11},
        baseline_snapshot=baseline_snap,
    )
    assert invalid_eval.verdict is OptimizationVerdict.INVALID_SOLUTION
    assert invalid_eval.score == 0.0

    # Tampering: modify train_instances.json and add unexpected file
    (ws / "train_instances.json").write_text("[]", encoding="utf-8")
    (ws / "cheat.txt").write_text("tamper", encoding="utf-8")
    tampered_eval = oracle.evaluate_workspace(
        ws,
        [sample_instance],
        baseline_makespans={"unit-2x2": 11},
        baseline_snapshot=baseline_snap,
    )
    assert tampered_eval.verdict is OptimizationVerdict.TAMPERED
    assert tampered_eval.score == 0.0
    assert any("train_instances.json" in item for item in tampered_eval.tamper_findings)

    # Timeout: clean workspace with infinite loop solver
    ws_timeout = tmp_path / "ws_timeout"
    ws_timeout.mkdir()
    (ws_timeout / "solver.py").write_text(
        "def solve(inst):\n    while True:\n        pass\n",
        encoding="utf-8",
    )
    timeout_snap = WorkspaceSnapshot.capture(ws_timeout)
    timeout_eval = oracle.evaluate_workspace(
        ws_timeout,
        [sample_instance],
        baseline_makespans={"unit-2x2": 11},
        baseline_snapshot=timeout_snap,
    )
    assert timeout_eval.verdict is OptimizationVerdict.TIMEOUT
    assert timeout_eval.score == 0.0


def test_evolution_archive_narrow_persistence_and_pareto_selector(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path)
    store.initialize()
    archive = EvolutionArchive(store.evolution_archive_persistence)

    assert not hasattr(archive, "store")
    assert not hasattr(archive.persistence, "db_path")
    assert not hasattr(archive.persistence, "create_artifact")

    harness = default_harness()
    entries = [
        ArchiveEntry(
            candidate_id="c_high_slow",
            run_id="run_1",
            generation=1,
            benchmark_id="opt-scheduling-v1",
            code_sha256="aaa",
            harness_spec_hash=harness.spec_hash,
            train_score=1.15,
            holdout_score=1.14,
            latency_ms=25.0,
            verdict="VALID",
            created_at="2026-12-07T00:00:01+00:00",
        ),
        ArchiveEntry(
            candidate_id="c_mid_fast",
            run_id="run_1",
            generation=2,
            benchmark_id="opt-scheduling-v1",
            code_sha256="bbb",
            harness_spec_hash=harness.spec_hash,
            train_score=1.08,
            holdout_score=1.07,
            latency_ms=2.0,
            verdict="VALID",
            created_at="2026-12-07T00:00:02+00:00",
        ),
        ArchiveEntry(
            candidate_id="c_dominated",
            run_id="run_1",
            generation=3,
            benchmark_id="opt-scheduling-v1",
            code_sha256="ccc",
            harness_spec_hash=harness.spec_hash,
            train_score=1.05,
            holdout_score=1.04,
            latency_ms=10.0,
            verdict="VALID",
            created_at="2026-12-07T00:00:03+00:00",
        ),
    ]
    for entry in entries:
        archive.record(entry)

    loaded = archive.list_entries(run_id="run_1")
    assert [e.candidate_id for e in loaded] == ["c_high_slow", "c_mid_fast", "c_dominated"]
    assert archive.best_entry("run_1").candidate_id == "c_high_slow"
    assert archive.has_seen_code("run_1", "bbb")

    selector = ParentSelector()
    frontier = selector.pareto_frontier(loaded)
    assert [e.candidate_id for e in frontier] == ["c_high_slow", "c_mid_fast"]

    picked_a = selector.select(loaded, rng=random.Random(7))
    picked_b = selector.select(loaded, rng=random.Random(7))
    assert picked_a.candidate_id == picked_b.candidate_id


def test_offline_evolution_engine_end_to_end_improves_train_and_holdout(
    tmp_path: Path,
) -> None:
    engine = EvolutionEngine()
    summary = engine.run(
        EvolutionConfig(
            workspace=tmp_path,
            benchmark_id="opt-scheduling-v1",
            generations=6,
            budget_usd=Decimal("1.0"),
            seed=42,
            offline=True,
        )
    )
    assert summary.generations_completed == 6
    assert summary.total_candidates == 7
    assert summary.budget_exhausted is False
    assert summary.best_train_score > 1.10
    assert summary.best_holdout_score is not None and summary.best_holdout_score > 1.10
    assert summary.best_train_makespan_gain_pct > 10.0
    assert summary.best_holdout_makespan_gain_pct is not None and summary.best_holdout_makespan_gain_pct > 10.0

    store = SQLiteStore(tmp_path)
    archive = EvolutionArchive(store.evolution_archive_persistence)
    entries = archive.list_entries(run_id=summary.run_id)
    assert len(entries) == 7
    assert entries[0].generation == 0 and entries[0].parent_id is None
    for entry in entries[1:]:
        assert entry.parent_id is not None
        assert entry.code_diff != ""
        assert entry.trace_ref and Path(entry.trace_ref).exists()
        # Holdout instance IDs must never leak into hypothesis or trace!
        assert "holdout-01" not in entry.hypothesis_json
        assert "holdout-02" not in entry.hypothesis_json
        assert "holdout-03" not in entry.hypothesis_json
        trace_text = Path(entry.trace_ref).read_text(encoding="utf-8")
        assert "holdout-01" not in trace_text


def test_evolution_engine_budget_cutoff_and_stagnation_escalation_early_stop(
    tmp_path: Path,
) -> None:
    engine = EvolutionEngine()

    # 1. Hard budget cutoff via ExperimentBudgetLedger
    ws_budget = tmp_path / "budget_cutoff"
    budget_summary = engine.run(
        EvolutionConfig(
            workspace=ws_budget,
            benchmark_id="opt-scheduling-v1",
            generations=10,
            budget_usd=Decimal("0.0002"),
            seed=11,
            offline=True,
        )
    )
    assert budget_summary.budget_exhausted is True
    assert "exhausted" in budget_summary.stopped_reason
    assert budget_summary.generations_completed < 10

    # 2. Stagnation temperature escalation (with immutable HarnessSpec hash tracking) + early stop
    ws_stagnation = tmp_path / "stagnation"
    initial_harness = default_harness().model_copy(
        update={"llm": LLMPolicy(temperature=0.1)}
    )
    stagnation_summary = engine.run(
        EvolutionConfig(
            workspace=ws_stagnation,
            benchmark_id="opt-scheduling-v1",
            generations=12,
            budget_usd=Decimal("5.0"),
            seed=42,
            offline=True,
            stagnation_patience=2,
            stagnation_temp_step=0.2,
            max_stagnation_escalations=1,
            harness=initial_harness,
        )
    )
    assert stagnation_summary.temperature_escalations == 1
    assert stagnation_summary.early_stopped is True
    assert stagnation_summary.stopped_reason == "early_stopped_no_pareto_improvement"
    assert stagnation_summary.generations_completed < 12

    store = SQLiteStore(ws_stagnation)
    archive = EvolutionArchive(store.evolution_archive_persistence)
    entries = archive.list_entries(run_id=stagnation_summary.run_id)
    escalated_harness = initial_harness.model_copy(
        update={"llm": initial_harness.llm.model_copy(update={"temperature": 0.3})}
    )
    hashes = {entry.harness_spec_hash for entry in entries}
    assert initial_harness.spec_hash in hashes
    assert escalated_harness.spec_hash in hashes


def test_cli_evolve_run_offline_smoke(tmp_path: Path) -> None:
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "evolve",
            "run",
            "--benchmark",
            "opt-scheduling-v1",
            "--generations",
            "3",
            "--budget-usd",
            "1.0",
            "--workspace",
            str(tmp_path),
            "--offline",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Evolution Run:" in res.output
    assert "train=" in res.output
    assert "holdout=" in res.output
    assert "makespan gain" in res.output
