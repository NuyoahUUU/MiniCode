from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import typer

from .agent.loop import DEFAULT_MAX_STEPS, Agent
from .context.artifact_store import ArtifactStore
from .llm.config import LLMConfigurationError, LLMSettings
from .llm.factory import create_llm, create_primary_llm
from .llm.kimi import LLMAdapterError
from .memory.store import MemoryStore, SQLiteStore
from .interactive import InteractiveShell
from .runtime.commands import SlashCommandRegistry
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
app.add_typer(skills_app, name="skills")
app.add_typer(artifacts_app, name="artifacts")
app.add_typer(memory_app, name="memory")
app.add_typer(commands_app, name="commands")
app.add_typer(llm_app, name="llm")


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
            f"{memory.id}\t{memory.memory_type}\t{memory.confidence:.2f}\t"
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
            f"{memory.id}\t{result.score:.2f}\t{matches}\t"
            f"{memory.memory_type}\t{memory.title}"
        )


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
