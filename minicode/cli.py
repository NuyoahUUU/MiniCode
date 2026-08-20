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
from .llm.config import LLMConfigurationError, LLMSettings
from .llm.factory import create_llm, create_primary_llm
from .llm.kimi import LLMAdapterError
from .eval import (
    EvalDatasetError,
    EvalDatasetExecutionBatch,
    EvalGateContractError,
    EvalGateIOError,
    EvalReportError,
    EvalReportIOError,
    EvalRunner,
    GateDecision,
    LoadedEvalSuite,
    RegressionGateEngine,
    build_eval_report,
    load_eval_source,
    read_eval_baseline,
    read_eval_gate_policy,
    read_eval_gate_result,
    read_eval_report,
    write_eval_gate_result,
    write_eval_report,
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
app.add_typer(skills_app, name="skills")
app.add_typer(artifacts_app, name="artifacts")
app.add_typer(memory_app, name="memory")
app.add_typer(commands_app, name="commands")
app.add_typer(llm_app, name="llm")
app.add_typer(runs_app, name="runs")
app.add_typer(eval_app, name="eval")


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


@eval_app.command("verify-report")
def verify_eval_report_command(
    report_path: Path = typer.Argument(..., help="Canonical Eval report path."),
) -> None:
    """Verify internal report contracts and semantic integrity."""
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
    max_steps: int = typer.Option(
        DEFAULT_MAX_STEPS,
        "--max-steps",
        help="Maximum query-loop steps.",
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
    agent = Agent.create(workspace=workspace, max_steps=max_steps)
    result = agent.run(task, persist_memory=not no_memory, approved=yes)

    typer.echo(f"MiniCode task: {result.task}")
    typer.echo(f"Workspace: {result.workspace}")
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
    typer.echo(f"Model: {llm.model_name or '(none)'}")
    typer.echo(f"Fallback: {settings.fallback}")
    typer.echo(
        "API key configured: "
        + str(bool(settings.api_key.get_secret_value())).lower()
    )
    typer.echo(f"Base URL: {_redacted_base_url(settings.base_url)}")
    typer.echo(f"Adapter: {type(llm).__name__}")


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
            task="Reply with exactly MINICODE_KIMI_OK and nothing else.",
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
