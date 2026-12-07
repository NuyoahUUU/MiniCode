from __future__ import annotations

import io
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import typer

from .agent.loop import DEFAULT_MAX_STEPS, Agent
from .context.artifact_store import ArtifactStore
from .harness.spec import HarnessSpecError, load_harness_spec
from .llm.config import LLMConfigurationError, LLMSettings
from .llm.factory import create_llm, create_primary_llm
from .llm.kimi import LLMAdapterError
from .eval import (
    CodingBaselineV1,
    CodingEvalRunner,
    CodingGateEngine,
    CodingGateError,
    CodingReport,
    CodingReportError,
    EvalDatasetError,
    EvalDatasetExecutionBatch,
    EvalDatasetKind,
    EvalGateContractError,
    EvalGateIOError,
    EvalReportError,
    EvalReportIOError,
    EvalRunner,
    GateDecision,
    LoadedEvalDataset,
    LoadedEvalSuite,
    RegressionGateEngine,
    build_eval_report,
    coding_report_id,
    coding_report_output_parts,
    load_eval_dataset,
    load_eval_source,
    read_coding_gate_baseline,
    read_coding_gate_policy,
    read_coding_gate_result,
    read_coding_report,
    read_eval_baseline,
    read_eval_gate_policy,
    read_eval_gate_result,
    read_eval_report,
    build_live_experiment_config,
    run_offline_memory_utility_comparison,
    write_coding_gate_artifact,
    write_coding_report,
    write_eval_gate_result,
    write_eval_report,
    TASK_PAIRINGS,
    admit_candidates,
    assess_bank_conflicts,
    audit_budget_enforcement,
    audit_pairings,
    build_protocol,
    validate_benchmark,
    verify_isolation,
)
from .memory.store import MemoryStore, SQLiteStore
from .interactive import InteractiveShell
from .runtime.commands import SlashCommandRegistry
from .runtime.continuation import ContinuationPlanError
from .runtime.recovery import RunRecoveryService
from .runtime.recovery_inputs import (
    TaskInputError,
    TaskVerificationInput,
    read_task_file,
    read_task_stream,
)
from .runtime.recovery_models import RecoveryAssessment, RecoveryDisposition
from .skills.registry import SkillRegistry
from .skills.router import SkillRouter

app = typer.Typer(
    help="MiniCode: a tiny offline AI coding-agent runtime.",
    invoke_without_command=True,
    no_args_is_help=False,
)
skills_app = typer.Typer(help="Inspect and route MiniCode skills.")
artifacts_app = typer.Typer(help="Inspect compressed MiniCode artifacts.")
memory_app = typer.Typer(help="Inspect and manage MiniCode memories.")
commands_app = typer.Typer(help="Inspect MiniCode slash commands.")
llm_app = typer.Typer(help="Inspect and smoke-test the configured LLM provider.")
runs_app = typer.Typer(help="Read-only recovery safety inspection for persisted runs.")
eval_app = typer.Typer(help="Run deterministic offline Eval and verify reports.")
evolve_app = typer.Typer(help="Run self-evolution optimization loops.")
app.add_typer(skills_app, name="skills")
app.add_typer(artifacts_app, name="artifacts")
app.add_typer(memory_app, name="memory")
app.add_typer(commands_app, name="commands")
app.add_typer(llm_app, name="llm")
app.add_typer(runs_app, name="runs")
app.add_typer(eval_app, name="eval")
app.add_typer(evolve_app, name="evolve")


@eval_app.command("run")
def run_eval(
    source_manifest: Path = typer.Argument(
        ...,
        help="One dataset or suite manifest.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that contains the explicit report output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative report path inside the workspace.",
    ),
) -> None:
    """Execute deterministic cases and write a canonical non-decision report."""
    try:
        source = load_eval_source(source_manifest)
    except (EvalDatasetError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "eval_source_invalid")
        typer.echo(f"Eval source rejected: {code}", err=True)
        raise typer.Exit(code=2) from exc

    try:
        datasets = (
            source.datasets
            if isinstance(source, LoadedEvalSuite)
            else (source,)
        )
        runner = EvalRunner()
        batches = tuple(
            EvalDatasetExecutionBatch(
                dataset=dataset,
                results=runner.run_suite(dataset),
            )
            for dataset in datasets
        )
        report = build_eval_report(source, batches)
    except Exception as exc:
        code = getattr(exc, "code", "eval_runner_infrastructure_failure")
        typer.echo(f"Eval execution/report assembly failed: {code}", err=True)
        raise typer.Exit(code=3) from exc

    try:
        report_path = write_eval_report(workspace, output, report)
    except EvalReportIOError as exc:
        typer.echo(f"Eval report write failed: {exc.code}", err=True)
        exit_code = 2 if exc.code == "report_output_path_invalid" else 4
        raise typer.Exit(code=exit_code) from exc

    counts = report.case_status
    typer.echo(
        "Cases: "
        f"PASSED={counts.passed_count} "
        f"FAILED={counts.failed_count} "
        f"ERROR={counts.error_count} "
        f"SKIPPED={counts.skipped_count}"
    )
    telemetry = report.telemetry_status
    typer.echo(
        "Telemetry: "
        f"PASSED={telemetry.passed_count} "
        f"FAILED={telemetry.failed_count} "
        f"SKIPPED={telemetry.skipped_count} "
        f"NOT_AVAILABLE={telemetry.not_available_count} "
        f"NOT_APPLICABLE={telemetry.not_applicable_count}"
    )
    for summary in report.metric_summaries:
        typer.echo(
            f"Metrics: {summary.dataset_id}@{summary.dataset_version} "
            f"kind={summary.summary_kind}"
        )
    _echo_eval_boundaries(report)
    typer.echo(f"Skill metrics: {report.skill_metrics_status}")
    typer.echo(f"Report ID: {report.report_id}")
    typer.echo(f"Generation ID: {report.generation_id}")
    typer.echo(f"Report semantic hash: {report.report_semantic_hash}")
    typer.echo(f"Report: {report_path}")


@eval_app.command("coding-regression")
def run_coding_regression(
    source_manifest: Path = typer.Argument(
        ...,
        help="One CODING_TASK dataset manifest.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that contains the explicit report output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative report path inside the workspace.",
    ),
) -> None:
    """Execute deterministic coding trials and write a verified coding report."""
    try:
        coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Eval report write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc

    try:
        source = load_eval_source(source_manifest)
    except (EvalDatasetError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "eval_source_invalid")
        typer.echo(f"Eval source rejected: {code}", err=True)
        raise typer.Exit(code=2) from exc
    if (
        not isinstance(source, LoadedEvalDataset)
        or source.manifest.eval_kind is not EvalDatasetKind.CODING_TASK
    ):
        typer.echo("Eval source rejected: coding_dataset_expected", err=True)
        raise typer.Exit(code=2)

    try:
        trials = CodingEvalRunner().run_suite(source)
        report = CodingReport(
            dataset_id=source.manifest.dataset_id,
            dataset_version=source.manifest.dataset_version,
            trials=trials,
        ).with_hash()
    except Exception as exc:
        code = getattr(exc, "code", "coding_runner_infrastructure_failure")
        typer.echo(f"Coding eval execution failed: {code}", err=True)
        raise typer.Exit(code=3) from exc

    try:
        report_path = write_coding_report(workspace, output, report)
    except EvalReportIOError as exc:
        typer.echo(f"Eval report write failed: {exc.code}", err=True)
        exit_code = 2 if exc.code == "report_output_path_invalid" else 4
        raise typer.Exit(code=exit_code) from exc

    counts = Counter(trial.verdict.value for trial in trials)
    summary = report.summary
    typer.echo(
        "Cases: "
        + " ".join(
            f"{name}={counts[name]}"
            for name in ("SUCCESS", "PARTIAL", "FAILED", "TIMEOUT")
        )
    )
    typer.echo(
        "Exclusions: "
        + " ".join(
            f"{name}={count}"
            for name, count in (
                ("INVALID", summary.invalid_count),
                ("ERROR", summary.error_count),
                ("SKIPPED", summary.skipped_count),
                ("INTEGRITY", summary.integrity_trial_count),
            )
        )
    )
    typer.echo(
        "Metrics: "
        + " ".join(
            f"{metric}={numerator}/{denominator}"
            for metric, (numerator, denominator) in summary.metrics.items()
        )
    )
    typer.echo(f"Report ID: {coding_report_id(report)}")
    typer.echo(f"Report semantic hash: {report.semantic_hash}")
    typer.echo(f"Report: {report_path}")


@eval_app.command("coding-baseline")
def build_coding_baseline(
    report_path: Path = typer.Argument(
        ...,
        help="Verified coding report path.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that contains the explicit baseline output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative baseline path inside the workspace.",
    ),
    baseline_id: str = typer.Option(
        ...,
        "--baseline-id",
        help="Identifier recorded inside the frozen baseline artifact.",
    ),
) -> None:
    """Freeze a verified coding report into a hash-locked gate baseline."""
    try:
        coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Eval report write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc
    try:
        report = read_coding_report(report_path)
    except (CodingReportError, EvalReportIOError, OSError) as exc:
        code = getattr(exc, "code", "report_read_failed")
        typer.echo(f"Coding report rejected: {code}", err=True)
        raise typer.Exit(code=4) from exc
    try:
        baseline = CodingBaselineV1.from_report(baseline_id, report)
        baseline_path = write_coding_gate_artifact(workspace, output, baseline)
    except CodingGateError as exc:
        typer.echo(f"Coding baseline rejected: {exc.code}", err=True)
        raise typer.Exit(code=4) from exc
    except EvalReportIOError as exc:
        typer.echo(f"Gate artifact write failed: {exc.code}", err=True)
        exit_code = 2 if exc.code == "report_output_path_invalid" else 4
        raise typer.Exit(code=exit_code) from exc
    typer.echo(f"Baseline ID: {baseline.baseline_id}")
    typer.echo(f"Baseline semantic hash: {baseline.baseline_sha256}")
    typer.echo(f"Baseline: {baseline_path}")


@eval_app.command("coding-gate")
def run_coding_gate(
    report_path: Path = typer.Argument(
        ...,
        help="Verified coding report path.",
    ),
    policy_path: Path = typer.Option(
        ...,
        "--policy",
        help="Verified coding gate policy path.",
    ),
    baseline_path: Path = typer.Option(
        ...,
        "--baseline",
        help="Verified coding gate baseline path.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that contains the explicit gate result output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative gate result path inside the workspace.",
    ),
) -> None:
    """Evaluate a verified coding report against policy and frozen baseline."""
    try:
        coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Eval report write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc
    try:
        policy = read_coding_gate_policy(policy_path)
        baseline = read_coding_gate_baseline(baseline_path)
        report = read_coding_report(report_path)
    except (CodingGateError, CodingReportError, EvalReportIOError, OSError) as exc:
        code = getattr(exc, "code", "gate_input_invalid")
        typer.echo(f"Coding gate input rejected: {code}", err=True)
        raise typer.Exit(code=4) from exc

    result = CodingGateEngine().evaluate(policy, baseline, report)
    try:
        result_path = write_coding_gate_artifact(workspace, output, result)
    except EvalReportIOError as exc:
        typer.echo(f"Gate result write failed: {exc.code}", err=True)
        exit_code = 2 if exc.code == "report_output_path_invalid" else 4
        raise typer.Exit(code=exit_code) from exc

    typer.echo(f"Decision: {result.decision.value}")
    typer.echo(f"Findings: {len(result.findings)}")
    for finding in result.findings:
        typer.echo(
            f"- {finding.severity.value} {finding.code}: {finding.detail}"
        )
    typer.echo(f"Gate result semantic hash: {result.result_sha256}")
    typer.echo(f"Gate result: {result_path}")
    exit_code = {
        "GO": 0,
        "NO_GO": 20,
        "BLOCKED": 30,
    }[result.decision.value]
    if exit_code:
        raise typer.Exit(code=exit_code)


@eval_app.command("memory-utility")
def memory_utility_command(
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that owns the isolated experiment result directory.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative JSON result path inside the workspace.",
    ),
) -> None:
    """Run the offline Memory ON/OFF mechanism comparison.

    This command never calls a live provider. Task success rate stays NOT_RUN
    until a separately authorized live experiment exists, so the output must
    not be read as evidence that Memory improves coding outcomes.
    """
    try:
        relative = coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Memory utility report write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc
    resolved_workspace = workspace.expanduser().resolve()
    if not resolved_workspace.is_dir():
        typer.echo(
            "Memory utility report write failed: workspace_not_found", err=True
        )
        raise typer.Exit(code=2)
    try:
        report = run_offline_memory_utility_comparison(resolved_workspace)
    except Exception as exc:
        code = getattr(exc, "code", "memory_utility_execution_failed")
        typer.echo(f"Memory utility execution failed: {code}", err=True)
        raise typer.Exit(code=4) from exc
    target = resolved_workspace.joinpath(*relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    for arm, data in report["arms"].items():
        typer.echo(
            f"{arm.upper()}: memory_enabled={data['memory_enabled']} "
            f"retrieved={data['retrieved_count']} "
            f"injected={data['injected_count']} "
            f"truncated={data['truncated_count']} "
            f"memory_tokens={data['memory_tokens']}"
        )
    typer.echo(f"Evidence scope: {report['evidence_scope']}")
    typer.echo(
        "Live provider task success rate: "
        f"{report['live_provider_task_success_rate']}"
    )
    typer.echo(f"Report: {target}")


@eval_app.command("memory-utility-config")
def memory_utility_config_command(
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that owns the isolated experiment result directory.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative JSON result path inside the workspace.",
    ),
) -> None:
    """Write the real-model Memory experiment template.

    This command prepares execution capability only. It never calls a provider;
    ``authorized`` stays false, so ``live_execution_allowed`` stays false until a
    separate budget authorization exists. No credential material is written.
    """
    try:
        relative = coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Memory experiment config write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc
    resolved_workspace = workspace.expanduser().resolve()
    if not resolved_workspace.is_dir():
        typer.echo(
            "Memory experiment config write failed: workspace_not_found",
            err=True,
        )
        raise typer.Exit(code=2)
    record = build_live_experiment_config().as_record()
    target = resolved_workspace.joinpath(*relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        typer.echo(
            "Memory experiment config write failed: report_output_exists",
            err=True,
        )
        raise typer.Exit(code=2)
    target.write_text(
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    splits = record["splits"]
    typer.echo(
        f"Split: LEARNING={len(splits['LEARNING'])} "
        f"VALIDATION={len(splits['VALIDATION'])} "
        f"HELD_OUT_TEST={len(splits['HELD_OUT_TEST'])}"
    )
    limits = record["limits"]
    typer.echo(
        f"Limits: trials={limits['max_trials']} "
        f"calls={limits['max_total_model_calls']} "
        f"tokens={limits['max_total_tokens']} "
        f"wall_time_seconds={limits['max_wall_time_seconds']}"
    )
    typer.echo(f"Authorized: {record['authorized']}")
    typer.echo(f"Live execution allowed: {record['live_execution_allowed']}")
    typer.echo(f"Stop conditions: {', '.join(record['stop_conditions'])}")
    typer.echo(f"Config: {target}")


@eval_app.command("verify-coding-gate-result")
def verify_coding_gate_result_command(
    result_path: Path = typer.Argument(
        ...,
        help="Canonical coding gate result path.",
    ),
) -> None:
    """Verify a persisted coding gate result contract and semantic integrity."""
    try:
        result = read_coding_gate_result(result_path)
    except (CodingGateError, OSError) as exc:
        code = getattr(exc, "code", "gate_result_read_failed")
        typer.echo(f"Coding gate result rejected: {code}", err=True)
        raise typer.Exit(code=4) from exc
    typer.echo(f"Decision: {result.decision.value}")
    typer.echo(f"Gate result semantic hash: {result.result_sha256}")


@eval_app.command("coding-benchmark-validate")
def coding_benchmark_validate_command(
    source_manifest: Path = typer.Argument(
        ...,
        help="One CODING_TASK dataset manifest.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that owns the explicit validation report output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative report path inside the workspace.",
    ),
) -> None:
    """Validate every task's oracle and the declared split, offline.

    Each task is probed four ways: the defect must be observable on the
    pristine fixture, the declared reference repair must be accepted, a no-op
    patch must be rejected, and editing a test must be rejected as tampering.
    """
    try:
        relative = coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Benchmark validation write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc
    try:
        report = validate_benchmark(source_manifest)
    except (EvalDatasetError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "benchmark_validation_failed")
        typer.echo(f"Benchmark validation failed: {code}", err=True)
        raise typer.Exit(code=2) from exc

    resolved_workspace = workspace.expanduser().resolve()
    if not resolved_workspace.is_dir():
        typer.echo(
            "Benchmark validation write failed: workspace_not_found", err=True
        )
        raise typer.Exit(code=2)
    target = resolved_workspace.joinpath(*relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(report.as_record(), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    typer.echo(
        f"Tasks: {report.valid_task_count}/{len(report.task_validations)} valid"
    )
    typer.echo(
        "Split: "
        + " ".join(
            f"{name}={count}" for name, count in report.split.counts.items()
        )
        + f" clean={report.split.is_clean}"
    )
    typer.echo(
        "Categories: "
        + " ".join(
            f"{name}={count}"
            for name, count in report.split.category_counts.items()
        )
    )
    for validation in report.task_validations:
        if validation.is_valid:
            continue
        failed = ", ".join(
            f"{probe.kind.value}={probe.verdict}"
            for probe in validation.failed_probes
        )
        typer.echo(f"INVALID {validation.case_id}: {failed}")
    typer.echo(f"Ready: {report.is_ready}")
    typer.echo(f"Report: {target}")


@eval_app.command("coding-budget-audit")
def coding_budget_audit_command(
    source_manifest: Path = typer.Argument(
        ...,
        help="One CODING_TASK dataset manifest.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that owns the explicit audit report output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative report path inside the workspace.",
    ),
) -> None:
    """Measure which declared budget fields a real trial actually obeys."""
    try:
        relative = coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Budget audit write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc
    try:
        report = audit_budget_enforcement(source_manifest)
    except (EvalDatasetError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "budget_audit_failed")
        typer.echo(f"Budget audit failed: {code}", err=True)
        raise typer.Exit(code=2) from exc

    resolved_workspace = workspace.expanduser().resolve()
    if not resolved_workspace.is_dir():
        typer.echo("Budget audit write failed: workspace_not_found", err=True)
        raise typer.Exit(code=2)
    target = resolved_workspace.joinpath(*relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(report.as_record(), ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    for finding in report.findings:
        typer.echo(f"{finding.enforcement.value:13s} {finding.field}")
    typer.echo(f"Gaps: {', '.join(report.gap_fields) or 'none'}")
    typer.echo(f"Report: {target}")


@eval_app.command("memory-experiment-protocol")
def memory_experiment_protocol_command(
    source_manifest: Path = typer.Argument(
        ...,
        help="One CODING_TASK dataset manifest.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that owns the explicit protocol output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative protocol path inside the workspace.",
    ),
) -> None:
    """Freeze the Memory ON/OFF protocol, its splits and its candidate bank.

    Never calls a provider. Task success rate stays NOT_RUN: this command
    establishes that the experiment is wired correctly, not that Memory helps.
    """
    try:
        relative = coding_report_output_parts(output)
    except (EvalReportIOError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "report_output_path_invalid")
        typer.echo(f"Protocol write failed: {code}", err=True)
        raise typer.Exit(code=2) from exc
    try:
        dataset = load_eval_dataset(source_manifest)
    except (EvalDatasetError, OSError, ValueError) as exc:
        code = getattr(exc, "code", "protocol_source_invalid")
        typer.echo(f"Protocol source rejected: {code}", err=True)
        raise typer.Exit(code=2) from exc
    if dataset.manifest is None:
        typer.echo("Protocol source rejected: manifest_required", err=True)
        raise typer.Exit(code=2)

    resolved_workspace = workspace.expanduser().resolve()
    if not resolved_workspace.is_dir():
        typer.echo("Protocol write failed: workspace_not_found", err=True)
        raise typer.Exit(code=2)

    admission = admit_candidates()
    protocol = build_protocol(
        dataset_id=dataset.manifest.dataset_id,
        dataset_version=dataset.manifest.dataset_version,
        dataset_content_sha256=dataset.dataset_content_sha256,
        admission=admission,
    )
    isolation = verify_isolation(resolved_workspace)
    pairings = audit_pairings(TASK_PAIRINGS, admission)
    bank = assess_bank_conflicts()
    record = protocol.as_record()
    record["isolation"] = isolation.as_record()
    record["pairing_problems"] = [
        {"code": code, "detail": detail} for code, detail in pairings
    ]
    record["bank_conflict"] = bank.as_record()
    target = resolved_workspace.joinpath(*relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    splits = record["splits"]
    typer.echo(
        f"Split: LEARNING={len(splits['LEARNING'])} "
        f"VALIDATION={len(splits['VALIDATION'])} "
        f"HELD_OUT_TEST={len(splits['HELD_OUT_TEST'])}"
    )
    typer.echo(
        f"Candidates: admitted={len(admission.admitted_ids)} "
        f"verified={len(admission.admitted_verified_ids)} "
        f"known_stale={len(admission.admitted_known_stale_ids)} "
        f"excluded={len(admission.excluded_ids)}"
    )
    typer.echo(f"Pairing problems: {len(pairings)}")
    typer.echo(f"Fully isolated: {isolation.fully_isolated}")
    typer.echo(f"Live task success rate: {protocol.live_task_success_rate}")
    typer.echo(f"Protocol: {target}")


@eval_app.command("verify-report")
def verify_eval_report_command(
    report_path: Path = typer.Argument(..., help="Canonical Eval report path."),
) -> None:
    """Verify internal report contracts and semantic integrity."""
    try:
        coding = read_coding_report(report_path)
    except CodingReportError as exc:
        if exc.code != "report_kind_mismatch":
            typer.echo(f"Eval report rejected: {exc.code}", err=True)
            exit_code = 2 if exc.code == "report_schema_invalid" else 4
            raise typer.Exit(code=exit_code) from exc
    except EvalReportIOError:
        # The report kind cannot be inspected; fall through to the legacy
        # reader so read failures keep their established error contract.
        pass
    else:
        typer.echo(f"Report verified: {coding_report_id(coding)}")
        typer.echo(f"Report semantic hash: {coding.semantic_hash}")
        return
    try:
        report = read_eval_report(report_path)
    except EvalReportError as exc:
        typer.echo(f"Eval report rejected: {exc.code}", err=True)
        exit_code = 2 if exc.code == "report_schema_invalid" else 4
        raise typer.Exit(code=exit_code) from exc
    except EvalReportIOError as exc:
        typer.echo(f"Eval report read failed: {exc.code}", err=True)
        raise typer.Exit(code=4) from exc
    typer.echo(f"Report verified: {report.report_id}")
    typer.echo(f"Report semantic hash: {report.report_semantic_hash}")
    _echo_eval_boundaries(report)


def _echo_eval_boundaries(report) -> None:
    typer.echo("Evaluation boundary: DETERMINISTIC_CONTRACT")
    typer.echo("Live provider boundary: LIVE_PROVIDER_NOT_EVALUATED")
    descriptors = tuple(
        descriptor
        for summary in report.metric_summaries
        for descriptor in (getattr(summary, "metric_descriptors", None) or ())
    )
    if not descriptors:
        return
    capability_counts = Counter(
        descriptor.capability_class.value for descriptor in descriptors
    )
    typer.echo(
        "Metric capability classes: "
        + " ".join(
            f"{name}={capability_counts[name]}"
            for name in (
                "CURRENT_RUNTIME_CAPABILITY",
                "HARNESS_COUNTERFACTUAL",
                "OBSERVATIONAL_GAP",
                "LIVE_PROVIDER_ONLY",
            )
        )
    )
    origin_counts = Counter(
        getattr(
            descriptor.observation_origin,
            "value",
            descriptor.observation_origin,
        )
        for descriptor in descriptors
    )
    typer.echo(
        "Metric observation origins: "
        + " ".join(
            f"{name}={origin_counts[name]}"
            for name in (
                "RUNTIME_OBSERVED",
                "HARNESS_COUNTERFACTUAL",
                "NOT_OBSERVED",
            )
        )
    )


@eval_app.command("gate")
def evaluate_regression_gate(
    current_report: Path = typer.Argument(
        ...,
        help="Canonical current Eval report path.",
    ),
    policy_path: Path = typer.Option(
        ...,
        "--policy",
        help="Verified Eval Gate policy path.",
    ),
    baseline_path: Path = typer.Option(
        ...,
        "--baseline",
        help="Verified accepted Eval baseline path.",
    ),
    workspace: Path = typer.Option(
        ...,
        "--workspace",
        "-w",
        help="Workspace that contains the explicit Gate result output.",
    ),
    output: Path = typer.Option(
        ...,
        "--output",
        help="Required relative Gate result path inside the workspace.",
    ),
) -> None:
    """Evaluate verified artifacts and persist a deterministic Gate result."""
    try:
        policy = read_eval_gate_policy(policy_path)
        baseline = read_eval_baseline(baseline_path)
        report = read_eval_report(current_report)
        result = RegressionGateEngine().evaluate(policy, baseline, report)
    except (EvalGateContractError, EvalReportError) as exc:
        typer.echo(f"Eval Gate input rejected: {exc.code}", err=True)
        raise typer.Exit(code=4) from exc
    except (EvalGateIOError, EvalReportIOError) as exc:
        typer.echo(f"Eval Gate input read failed: {exc.code}", err=True)
        raise typer.Exit(code=4) from exc

    try:
        result_path = write_eval_gate_result(workspace, output, result)
    except EvalGateIOError as exc:
        typer.echo(f"Eval Gate result write failed: {exc.code}", err=True)
        exit_code = 2 if exc.code == "gate_output_path_invalid" else 4
        raise typer.Exit(code=exit_code) from exc

    typer.echo(f"Decision: {result.decision.value}")
    typer.echo(f"Gate result ID: {result.gate_result_id}")
    typer.echo(f"Gate result semantic hash: {result.gate_result_semantic_hash}")
    typer.echo(f"Gate result: {result_path}")
    exit_code = {
        GateDecision.GO: 0,
        GateDecision.GO_WITH_LIMITATIONS: 10,
        GateDecision.NO_GO: 20,
        GateDecision.BLOCKED: 30,
    }[result.decision]
    if exit_code:
        raise typer.Exit(code=exit_code)


@eval_app.command("verify-gate-result")
def verify_eval_gate_result_command(
    result_path: Path = typer.Argument(
        ...,
        help="Canonical Eval Gate result path.",
    ),
) -> None:
    """Verify a persisted Gate result contract and semantic integrity."""
    try:
        result = read_eval_gate_result(result_path)
    except EvalGateContractError as exc:
        typer.echo(f"Eval Gate result rejected: {exc.code}", err=True)
        raise typer.Exit(code=4) from exc
    except EvalGateIOError as exc:
        typer.echo(f"Eval Gate result read failed: {exc.code}", err=True)
        raise typer.Exit(code=4) from exc
    typer.echo(f"Gate result verified: {result.gate_result_id}")
    typer.echo(f"Decision: {result.decision.value}")
    typer.echo(f"Gate result semantic hash: {result.gate_result_semantic_hash}")


@app.callback(invoke_without_command=True)
def callback(
    ctx: typer.Context,
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Interactive workspace root. Defaults to the current directory.",
    ),
    max_steps: int = typer.Option(
        DEFAULT_MAX_STEPS,
        "--max-steps",
        help="Maximum query-loop steps per interactive turn.",
    ),
    no_memory: bool = typer.Option(
        False,
        "--no-memory",
        help="Disable long-term memory writes in interactive mode.",
    ),
) -> None:
    """Open interactive mode when no subcommand is supplied."""
    if ctx.invoked_subcommand is not None:
        return
    InteractiveShell(
        Agent.create(workspace=workspace, max_steps=max_steps),
        persist_memory=not no_memory,
    ).run()


@app.command()
def run(
    task: str = typer.Argument(..., help="Natural language task for the agent."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
    max_steps: int | None = typer.Option(
        None,
        "--max-steps",
        help="Maximum query-loop steps.",
    ),
    harness: Path | None = typer.Option(
        None,
        "--harness",
        help="Path to a HarnessSpec JSON configuration file.",
    ),
    no_memory: bool = typer.Option(
        False,
        "--no-memory",
        help="Disable writing long-term memory for this successful run.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Approve workspace-write actions that require explicit confirmation.",
    ),
) -> None:
    """Run MiniCode against a local repository."""
    loaded_harness = None
    if harness is not None:
        try:
            loaded_harness = load_harness_spec(harness)
        except HarnessSpecError as exc:
            typer.echo(f"Harness configuration error: {exc}", err=True)
            raise typer.Exit(code=2) from exc

    agent = Agent.create(
        workspace=workspace,
        max_steps=max_steps,
        harness=loaded_harness,
    )
    result = agent.run(task, persist_memory=not no_memory, approved=yes)

    typer.echo(f"MiniCode task: {result.task}")
    typer.echo(f"Workspace: {result.workspace}")
    if loaded_harness is not None:
        typer.echo(
            f"Harness: {loaded_harness.name} ({loaded_harness.spec_hash[:12]})"
        )
    if result.selected_skill:
        if result.skill_route_source == "model":
            route_label = "model"
        elif result.skill_route_source == "manual":
            route_label = "manual"
        elif result.skill_route_source == "lexical_fallback":
            route_label = f"lexical fallback, score={result.skill_score:.1f}"
        else:
            route_label = f"lexical, score={result.skill_score:.1f}"
        typer.echo(f"Selected skill: {result.selected_skill} ({route_label})")
        typer.echo(f"selected_skill: {result.selected_skill}")
    if result.collaboration_plan:
        task_count = len(result.collaboration_plan.get("tasks", []))
        typer.echo(f"Collaboration plan: {task_count} controlled task(s)")
    if result.retrieved_memories:
        typer.echo(f"Retrieved memories: {len(result.retrieved_memories)}")
    if result.written_memories:
        typer.echo(f"Written memories: {len(result.written_memories)}")
    typer.echo("")
    typer.echo("Execution steps:")
    for step in result.steps:
        typer.echo(f"{step.index}. {step.thought}")
        if step.tool_call:
            typer.echo(
                f"   tool: {step.tool_call.name} "
                f"{step.tool_call.arguments}"
            )
        if step.tool_result:
            status = "ok" if step.tool_result.ok else "error"
            preview = step.tool_result.content.replace("\n", " ")[:180]
            typer.echo(f"   result: {status} - {preview}")
            isolation = step.tool_result.data.get("isolation_level")
            requested = step.tool_result.data.get("requested_isolation")
            if isolation:
                typer.echo(
                    f"   isolation: requested={requested}, effective={isolation}"
                )
                unavailable = step.tool_result.data.get(
                    "unavailable_protections", []
                )
                if unavailable:
                    typer.echo(
                        "   unavailable protections: "
                        + ", ".join(str(item) for item in unavailable)
                    )

    typer.echo("")
    typer.echo("Final summary:")
    typer.echo(result.final_answer)
    typer.echo("")
    typer.echo(f"Trace: {result.trace_path}")


@skills_app.command("list")
def list_skills(
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """List available skills."""
    registry = SkillRegistry(workspace)
    for skill in registry.list_skills():
        typer.echo(f"{skill.name}\t{skill.permission}\t{skill.description}")


@skills_app.command("show")
def show_skill(
    name: str = typer.Argument(..., help="Skill name."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """Show one skill definition."""
    registry = SkillRegistry(workspace)
    skill = registry.get(name)
    typer.echo(json.dumps(skill.model_dump(), ensure_ascii=False, indent=2))


@skills_app.command("route")
def route_skill(
    task: str = typer.Argument(..., help="Task text to route."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """Route a task to the best matching skill."""
    registry = SkillRegistry(workspace)
    result = SkillRouter(registry).route(task)
    if result.selected_skill is None:
        typer.echo("Selected skill: none")
        raise typer.Exit(code=1)

    typer.echo(
        f"Selected skill: {result.selected_skill.name} "
        f"(score: {result.skill_score:.1f})"
    )
    typer.echo("Candidates:")
    for candidate in result.candidate_skills:
        reasons = ", ".join(candidate.reasons)
        typer.echo(f"- {candidate.name}: {candidate.score:.1f} [{reasons}]")


@artifacts_app.command("list")
def list_artifacts(
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """List stored artifacts."""
    store = SQLiteStore(workspace)
    store.initialize()
    artifact_store = ArtifactStore(workspace, store)
    records = artifact_store.list()
    if not records:
        typer.echo("(no artifacts)")
        return
    for record in records:
        typer.echo(
            f"{record.id}\t{record.type}\t{record.created_at}\t{record.summary}"
        )


@artifacts_app.command("show")
def show_artifact(
    artifact_id: str = typer.Argument(..., help="Artifact id."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """Show stored artifact metadata and content."""
    store = SQLiteStore(workspace)
    store.initialize()
    artifact_store = ArtifactStore(workspace, store)
    record = artifact_store.get(artifact_id)
    typer.echo(json.dumps(record.model_dump(), ensure_ascii=False, indent=2))
    typer.echo("")
    typer.echo("Content:")
    typer.echo(artifact_store.read_text(artifact_id))


@memory_app.command("list")
def list_memory(
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
    limit: int = typer.Option(20, "--limit", help="Maximum memories to list."),
) -> None:
    """List long-term memories."""
    store = SQLiteStore(workspace)
    store.initialize()
    memories = MemoryStore(store).list_memory(limit=limit)
    if not memories:
        typer.echo("(no memories)")
        return
    for memory in memories:
        tags = ",".join(memory.tags[:6])
        typer.echo(
            f"{memory.id}\t{memory.memory_type}\t"
            f"confidence={memory.confidence:.2f}\t"
            f"importance={memory.importance:.2f}\t"
            f"uses={memory.use_count}\t"
            f"{tags}\t{memory.title}"
        )


@memory_app.command("search")
def search_memory(
    query: str = typer.Argument(..., help="Keyword query."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
    limit: int = typer.Option(5, "--limit", help="Maximum memories to return."),
) -> None:
    """Search long-term memories by keyword."""
    store = SQLiteStore(workspace)
    store.initialize()
    results = MemoryStore(store).search_memory(query, limit=limit)
    if not results:
        typer.echo("(no matching memories)")
        return
    for result in results:
        memory = result.memory
        matches = ",".join(result.matched_terms)
        typer.echo(
            f"{memory.id}\tscore={result.score:.2f}\t"
            f"confidence={memory.confidence:.2f}\t"
            f"importance={memory.importance:.2f}\t{matches}\t"
            f"{memory.memory_type}\t{memory.title}"
        )


@memory_app.command("forget")
def forget_memory(
    memory_id: str = typer.Argument(..., help="Exact memory id."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """Forget a long-term memory while retaining its tombstone."""
    store = MemoryStore(SQLiteStore(workspace))
    record = store.get(memory_id)
    if record is None:
        typer.echo(f"Memory not found: {memory_id}", err=True)
        raise typer.Exit(code=1)
    forgotten = store.forget(
        semantic_key=record.semantic_key,
        scope=record.scope,
    )
    typer.echo(f"Forgot memory: {forgotten.id}")


@memory_app.command("delete")
def delete_memory(
    memory_id: str = typer.Argument(..., help="Memory id."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """Delete a long-term memory."""
    store = SQLiteStore(workspace)
    store.initialize()
    deleted = MemoryStore(store).delete_memory(memory_id)
    if not deleted:
        typer.echo(f"Memory not found: {memory_id}")
        raise typer.Exit(code=1)
    typer.echo(f"Deleted memory: {memory_id}")


@commands_app.command("list")
def list_commands() -> None:
    """List built-in slash commands."""
    registry = SlashCommandRegistry()
    for command in registry.list_commands():
        typer.echo(f"{command.name}\t{command.description}")


@commands_app.command("show")
def show_command(
    name: str = typer.Argument(..., help="Slash command name, for example /summary."),
) -> None:
    """Show one slash command definition."""
    registry = SlashCommandRegistry()
    command = registry.get(name)
    typer.echo(json.dumps(command.model_dump(), ensure_ascii=False, indent=2))


@llm_app.command("status")
def llm_status(
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """Show redacted LLM configuration and selected adapter."""
    try:
        settings = LLMSettings.load(workspace)
        llm = create_llm(settings)
    except LLMConfigurationError as exc:
        typer.echo(f"LLM configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"Enabled: {str(settings.enabled).lower()}")
    typer.echo(f"Provider: {llm.provider_name}")
    typer.echo(f"Protocol: {settings.resolved_protocol}")
    typer.echo(f"Model: {llm.model_name or '(none)'}")
    typer.echo(f"Fallback: {settings.fallback}")
    typer.echo(
        "API key configured: "
        + str(bool(settings.api_key.get_secret_value())).lower()
    )
    typer.echo(f"Base URL: {_redacted_base_url(settings.base_url)}")
    header_keys = ", ".join(sorted(settings.extra_headers)) if settings.extra_headers else "(none)"
    typer.echo(f"Extra headers: {header_keys}")
    typer.echo(f"Adapter: {type(llm).__name__}")


@llm_app.command("presets")
def llm_presets() -> None:
    """List built-in LLM provider presets and environment variables."""
    from .llm.presets import list_provider_presets

    typer.echo("provider\taliases\tprotocol\tdefault_base_url\tdefault_model\tapi_key_required")
    for preset in list_provider_presets():
        aliases = ",".join(preset.aliases) if preset.aliases else "-"
        base_url = preset.default_base_url or "<custom>"
        model = preset.default_model or "<custom>"
        req_key = "yes" if preset.requires_api_key else "optional"
        typer.echo(
            f"{preset.name}\t{aliases}\t{preset.protocol}\t{base_url}\t{model}\t{req_key}"
        )
    typer.echo("")
    typer.echo(
        "Env vars: MINICODE_LLM_ENABLED, MINICODE_LLM_PROVIDER, MINICODE_LLM_API_KEY, "
        "MINICODE_LLM_BASE_URL, MINICODE_LLM_MODEL, MINICODE_LLM_PROTOCOL, "
        "MINICODE_LLM_EXTRA_HEADERS (JSON), MINICODE_LLM_SESSION_ID"
    )


@llm_app.command("smoke")
def llm_smoke(
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root. Defaults to the current directory.",
    ),
) -> None:
    """Call the configured primary provider without fallback masking failures."""
    try:
        settings = LLMSettings.load(workspace)
        if not settings.enabled:
            raise LLMConfigurationError(
                "External LLM is disabled for this workspace."
            )
        llm = create_primary_llm(settings)
        response = llm.next_response(
            task="Reply with exactly MINICODE_LLM_OK and nothing else.",
            context=(
                "This is an explicit provider connectivity smoke test. "
                "Do not request a tool."
            ),
            steps=[],
            tools=[],
        )
    except (LLMConfigurationError, LLMAdapterError) as exc:
        typer.echo(f"LLM smoke failed: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    if not response.final_answer:
        typer.echo("LLM smoke failed: provider returned no final answer.", err=True)
        raise typer.Exit(code=2)
    typer.echo(f"Provider: {response.provider or llm.provider_name}")
    typer.echo(f"Model: {response.model or llm.model_name or '(none)'}")
    typer.echo(f"Reply: {response.final_answer}")


@runs_app.command("list")
def list_runs(
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root containing persisted runs.",
    ),
) -> None:
    """List persisted runs and their current recovery disposition."""
    service = RunRecoveryService(workspace)
    try:
        summaries = service.list_runs()
    except (OSError, sqlite3.Error) as exc:
        typer.echo(f"Run inspection unavailable: {type(exc).__name__}")
        raise typer.Exit(code=2) from exc
    if not summaries:
        _emit_redacted(service, "(no runs)")
        return
    _emit_redacted(
        service,
        "run_id\tstatus\tsequence\tboundary\tactivity\tdisposition",
    )
    for item in summaries:
        _emit_redacted(
            service,
            f"{item.run_id}\t{item.status}\t{item.latest_sequence or '-'}\t"
            f"{item.latest_boundary or '-'}\t{item.activity.value}\t"
            f"{item.disposition.value}",
        )


@runs_app.command("inspect")
def inspect_run(
    run_id: str = typer.Argument(..., help="Persisted source run id."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root containing the source run.",
    ),
    task_file: Path | None = typer.Option(
        None,
        "--task-file",
        help="Read exact task bytes from a no-follow regular file.",
    ),
    task_stdin: bool = typer.Option(
        False,
        "--task-stdin",
        help="Read exact task bytes from stdin.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the redacted assessment as JSON.",
    ),
) -> None:
    """Assess whether a run satisfies the safe continuation prerequisites."""
    task = _load_recovery_task(task_file, task_stdin)
    try:
        service = RunRecoveryService(workspace)
        assessment = service.inspect_run(run_id, task)
    except (OSError, sqlite3.Error) as exc:
        typer.echo(f"Run inspection unavailable: {type(exc).__name__}")
        raise typer.Exit(code=2) from exc
    _emit_assessment(assessment, json_output=json_output, service=service)
    code = _assessment_exit_code(assessment)
    if code:
        raise typer.Exit(code=code)


@runs_app.command("plan")
def plan_run(
    run_id: str = typer.Argument(..., help="Persisted source run id."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Repository/workspace root containing the source run.",
    ),
    task_file: Path | None = typer.Option(
        None,
        "--task-file",
        help="Read exact task bytes from a no-follow regular file.",
    ),
    task_stdin: bool = typer.Option(
        False,
        "--task-stdin",
        help="Read exact task bytes from stdin.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the non-executable plan as JSON.",
    ),
) -> None:
    """Generate a non-executable plan after rerunning the complete gate."""
    if task_file is None and not task_stdin:
        typer.echo("runs plan requires --task-file or --task-stdin.")
        raise typer.Exit(code=2)
    task = _load_recovery_task(task_file, task_stdin)
    assert task is not None
    try:
        service = RunRecoveryService(workspace)
        assessment = service.inspect_run(run_id, task)
    except (OSError, sqlite3.Error) as exc:
        typer.echo(f"Run inspection unavailable: {type(exc).__name__}")
        raise typer.Exit(code=2) from exc
    code = _assessment_exit_code(assessment)
    if code:
        _emit_assessment(
            assessment,
            json_output=json_output,
            service=service,
        )
        raise typer.Exit(code=code)
    try:
        plan = service.prepare_plan(run_id, task)
    except ContinuationPlanError as exc:
        typer.echo(f"Continuation plan blocked: {exc.code}")
        raise typer.Exit(code=3) from exc
    payload = service.plan_codec.encode(plan)
    safe_payload = service.redactor.redact_text(payload).sanitized
    if json_output:
        typer.echo(safe_payload)
        return
    _emit_redacted(service, "Non-executable continuation plan prepared.")
    _emit_redacted(service, "This is not resume; no model or Tool was called.")
    _emit_redacted(
        service,
        "No Permit, Grant, or continuation run was created.",
    )
    _emit_redacted(service, "executable=false")
    _emit_redacted(service, safe_payload)


def _load_recovery_task(
    task_file: Path | None,
    task_stdin: bool,
) -> TaskVerificationInput | None:
    if task_file is not None and task_stdin:
        typer.echo("Use exactly one of --task-file or --task-stdin.")
        raise typer.Exit(code=2)
    try:
        if task_file is not None:
            return read_task_file(task_file)
        if task_stdin:
            binary = getattr(sys.stdin, "buffer", None)
            if binary is None:
                binary = io.BytesIO(sys.stdin.read().encode("utf-8"))
            return read_task_stream(binary)
        return None
    except TaskInputError as exc:
        typer.echo(f"Task input rejected: {exc.code}")
        raise typer.Exit(code=2) from exc


def _emit_assessment(
    assessment: RecoveryAssessment,
    *,
    json_output: bool,
    service: RunRecoveryService,
) -> None:
    if json_output:
        payload = assessment.model_dump(mode="json")
        safe = service.redactor.redact_value(payload).sanitized
        typer.echo(
            json.dumps(
                safe,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return
    _emit_redacted(service, f"Run: {assessment.source_run_id}")
    _emit_redacted(service, f"Status: {assessment.run_status or '(unknown)'}")
    _emit_redacted(
        service,
        f"Activity: {assessment.activity_lease_status.value}",
    )
    _emit_redacted(
        service,
        f"Chain valid: {str(assessment.chain_verification.valid).lower()}",
    )
    _emit_redacted(
        service,
        f"Latest boundary: {assessment.latest_boundary or '(none)'}",
    )
    _emit_redacted(service, f"Disposition: {assessment.disposition.value}")
    _emit_redacted(
        service,
        "Can prepare continuation plan: "
        + str(assessment.can_prepare_continuation_plan).lower(),
    )
    if assessment.blockers:
        _emit_redacted(
            service,
            "Blockers: " + ", ".join(assessment.blockers),
        )


def _emit_redacted(service: RunRecoveryService, value: str) -> None:
    typer.echo(str(service.redactor.redact_text(value).sanitized))


def _assessment_exit_code(assessment: RecoveryAssessment) -> int:
    disposition = assessment.disposition
    if disposition is RecoveryDisposition.INACTIVE_SAFE_BOUNDARY:
        return 0
    if disposition is RecoveryDisposition.RUN_NOT_FOUND:
        return 2
    if disposition in {
        RecoveryDisposition.BLOCKED_CORRUPT_CHECKPOINT_CHAIN,
        RecoveryDisposition.BLOCKED_UNSUPPORTED_SCHEMA,
    }:
        return 4
    if disposition is RecoveryDisposition.ACTIVE_RUN:
        return 5
    if disposition is RecoveryDisposition.INACTIVE_ACTIVITY_UNKNOWN:
        return 6
    return 3


def _redacted_base_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        return "<redacted invalid URL>"
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    netloc = hostname + (f":{port}" if port is not None else "")
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def main() -> None:
    app()


@eval_app.command("coding-pilot-prepare")
def coding_pilot_prepare_command(
    source_manifest: Path = typer.Argument(...),
    config: Path = typer.Option(Path("evals/pilots/validation-v1.json"), "--config"),
    workspace: Path = typer.Option(..., "--workspace", "-w"),
    output: Path = typer.Option(..., "--output"),
) -> None:
    """仅准备 VALIDATION Pilot，不创建 Provider、不发送模型请求。"""
    from minicode.eval.coding_pilot import PilotConfig, prepare_pilot
    try:
        parts = coding_report_output_parts(output)
        root = workspace.expanduser().resolve(strict=True)
        settings = PilotConfig.model_validate_json(config.read_text())
        report = prepare_pilot(settings, source_manifest)
        target = root.joinpath(*parts)
        # Refuse symlinks and overwrite, including symlinked parent directories.
        parent = root
        for part in parts[:-1]:
            parent = parent / part
            if parent.is_symlink():
                raise ValueError("output_parent_symlink")
            parent.mkdir(exist_ok=True)
        with target.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
    except (OSError, ValueError) as exc:
        typer.echo(f"Pilot 准备失败：{getattr(exc, 'code', type(exc).__name__)}", err=True)
        raise typer.Exit(2) from exc
    typer.echo(f"Pilot 准入：{report['readiness']}")
    typer.echo("真实模型成功率：NOT_RUN；模型请求：0")
    typer.echo("阻塞项：" + ", ".join(report["blockers"]))
    typer.echo(f"报告：{target}")


@eval_app.command("coding-pilot-readiness")
def coding_pilot_readiness_command(
    config: Path = typer.Option(Path("evals/pilots/validation-v1.json"), "--config"),
    output_directory: Path = typer.Option(..., "--output-directory"),
    include_ci: bool = typer.Option(False, "--include-ci", help="兼容旧参数；仍只运行 Pilot 专项，完整 CI 请单独执行 make ci。"),
) -> None:
    """运行固定离线准入检查；不会创建 Provider 或发送付费请求。"""
    from minicode.eval.coding_pilot import PilotConfig
    from minicode.eval.live_readiness import collect_readiness_evidence
    try:
        settings = PilotConfig.model_validate_json(config.read_text())
        root = output_directory.expanduser().resolve()
        if root.exists() and any(root.iterdir()):
            raise ValueError("readiness_output_directory_not_empty")
        report = collect_readiness_evidence(settings,include_ci=include_ci,output_directory=root)
        target = root / "readiness.json"
        with target.open('x') as handle:
            json.dump(report,handle,ensure_ascii=False,indent=2,sort_keys=True)
            handle.write('\n')
    except (ValueError,OSError) as exc:
        typer.echo(f"准入检查失败：{getattr(exc,'code',type(exc).__name__)}",err=True)
        raise typer.Exit(2) from exc
    typer.echo(f"CODE_PREFLIGHT = {report['CODE_PREFLIGHT']}")
    typer.echo(f"LIVE_PILOT_READY = {report['LIVE_PILOT_READY']}")
    for name,check in report['checks'].items():
        typer.echo(f"{name}: {check['status']}")
    typer.echo(f"报告：{target}；付费请求：0")
    if report['LIVE_PILOT_READY']!='READY':
        raise typer.Exit(30)


@evolve_app.command("run")
def evolve_run(
    benchmark: str = typer.Option(
        "opt-scheduling-v1",
        "--benchmark",
        help="Optimization benchmark ID (code mode) or coding dataset ID (meta-harness mode).",
    ),
    mode: str = typer.Option(
        "code",
        "--mode",
        help="Evolution mode: 'code' or 'meta-harness'.",
    ),
    generations: int = typer.Option(
        15,
        "--generations",
        min=1,
        max=200,
        help="Maximum evolution generations.",
    ),
    budget_usd: float = typer.Option(
        2.0,
        "--budget-usd",
        help="Cross-generation USD budget cap enforced by ExperimentBudgetLedger.",
    ),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Workspace root where .minicode/minicode.db archive is stored.",
    ),
    harness: Path | None = typer.Option(
        None,
        "--harness",
        help="Optional HarnessSpec JSON file.",
    ),
    report_dir: Path | None = typer.Option(
        None,
        "--report-dir",
        help="Optional directory to auto-export Markdown and HTML evolution reports.",
    ),
    offline: bool = typer.Option(
        False,
        "--offline",
        help="Force deterministic offline evolution mode (no external LLM calls).",
    ),
    seed: int = typer.Option(
        42,
        "--seed",
        help="Deterministic random seed for parent sampling.",
    ),
) -> None:
    """Run multi-generation self-evolution against an optimization or coding benchmark."""
    from decimal import Decimal, InvalidOperation
    from minicode.evolve import EvolutionConfig, EvolutionEngine, export_evolution_report

    if mode not in {"code", "meta-harness"}:
        typer.echo(
            f"Invalid --mode {mode!r}; expected 'code' or 'meta-harness'.",
            err=True,
        )
        raise typer.Exit(code=2)

    loaded_harness = None
    if harness is not None:
        try:
            loaded_harness = load_harness_spec(harness)
        except HarnessSpecError as exc:
            typer.echo(f"Harness configuration error: {exc}", err=True)
            raise typer.Exit(code=2) from exc

    try:
        budget_decimal = Decimal(str(budget_usd))
        if not budget_decimal.is_finite() or budget_decimal <= 0:
            raise ValueError("budget_usd must be positive")
    except (InvalidOperation, ValueError) as exc:
        typer.echo(f"Invalid --budget-usd value: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    config = EvolutionConfig(
        workspace=workspace,
        benchmark_id=benchmark,
        mode=mode,
        generations=generations,
        budget_usd=budget_decimal,
        seed=seed,
        offline=offline,
        harness=loaded_harness,
    )
    summary = EvolutionEngine().run(config)
    typer.echo(f"Evolution Run: {summary.run_id}")
    typer.echo(f"Benchmark: {summary.benchmark_id} (mode={summary.mode})")
    typer.echo(
        f"Generations: {summary.generations_completed} | "
        f"Candidates: {summary.total_candidates} | "
        f"Pareto Frontier: {len(summary.pareto_candidate_ids)}"
    )
    if summary.mode == "meta-harness":
        base_pr = (
            f"{summary.baseline_pass_rate * 100.0:.1f}%"
            if summary.baseline_pass_rate is not None
            else "N/A"
        )
        best_pr = (
            f"{summary.best_pass_rate * 100.0:.1f}%"
            if summary.best_pass_rate is not None
            else "N/A"
        )
        holdout_str = (
            f"{summary.best_holdout_score:.4f}"
            if summary.best_holdout_score is not None
            else "N/A"
        )
        typer.echo(
            f"Baseline Score: train={summary.baseline_train_score:.4f} (pass_rate={base_pr}), "
            f"holdout={summary.baseline_holdout_score:.4f}"
        )
        typer.echo(
            f"Best Candidate ({summary.best_candidate_id}): "
            f"train={summary.best_train_score:.4f} (pass_rate={best_pr}), "
            f"holdout={holdout_str}"
        )
    else:
        typer.echo(
            f"Baseline Score: train={summary.baseline_train_score:.4f}, "
            f"holdout={summary.baseline_holdout_score:.4f}"
        )
        holdout_score_str = (
            f"{summary.best_holdout_score:.4f}"
            if summary.best_holdout_score is not None
            else "N/A"
        )
        holdout_gain_str = (
            f"{summary.best_holdout_makespan_gain_pct:+.2f}%"
            if summary.best_holdout_makespan_gain_pct is not None
            else "N/A"
        )
        typer.echo(
            f"Best Candidate ({summary.best_candidate_id}): "
            f"train={summary.best_train_score:.4f} (makespan gain {summary.best_train_makespan_gain_pct:+.2f}%), "
            f"holdout={holdout_score_str} (makespan gain {holdout_gain_str})"
        )
    typer.echo(f"Best Harness Hash: {summary.best_harness_spec_hash}")
    if summary.best_harness_path:
        typer.echo(f"Best Harness File: {summary.best_harness_path}")
        typer.echo(f"Reuse: minicode run \"<task>\" --harness \"{summary.best_harness_path}\"")
    typer.echo(
        f"Budget: tokens={summary.total_tokens}, cost_usd=${summary.total_token_cost}, "
        f"exhausted={summary.budget_exhausted}"
    )
    typer.echo(
        f"Status: stopped_reason={summary.stopped_reason}, "
        f"early_stopped={summary.early_stopped}, "
        f"temperature_escalations={summary.temperature_escalations}"
    )
    if report_dir is not None:
        md_path, html_path = export_evolution_report(workspace, summary.run_id, report_dir)
        typer.echo(f"Report Markdown: {md_path}")
        typer.echo(f"Report HTML: {html_path}")


@evolve_app.command("report")
def evolve_report(
    run_id: str = typer.Option(..., "--run-id", help="Evolution run ID stored in archive."),
    output_dir: Path = typer.Option(..., "--output-dir", help="Target report directory."),
    workspace: Path = typer.Option(
        Path.cwd(),
        "--workspace",
        "-w",
        help="Workspace root containing .minicode/minicode.db.",
    ),
) -> None:
    """Export Markdown and standalone HTML/SVG reports for a recorded evolution run."""
    from minicode.evolve import export_evolution_report

    try:
        md_path, html_path = export_evolution_report(workspace, run_id, output_dir)
    except ValueError as exc:
        typer.echo(f"Report generation failed: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"Report Markdown: {md_path}")
    typer.echo(f"Report HTML: {html_path}")
