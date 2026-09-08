from __future__ import annotations

import re
import shlex

import typer

try:
    import readline as _readline
except ImportError:  # pragma: no cover - optional on some Python platforms
    _readline = None

from minicode.agent.events import AgentEvent, ApprovalRequest
from minicode.agent.loop import Agent
from minicode.llm.base import IntentClassificationError
from minicode.memory.conversation import ConversationMemoryService, MemoryRequestResult
from minicode.memory.models import MemoryAnalysisCandidate, MemoryCategory
from minicode.runtime.conversation import ConversationSession


ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
CONTROL_CHARACTER_RE = re.compile(r"[\x00-\x1f\x7f]")


class InteractiveShell:
    def __init__(self, agent: Agent, persist_memory: bool = True) -> None:
        self.agent = agent
        self.persist_memory = persist_memory
        self.conversation = ConversationSession()
        state = agent.session.state()
        self.memory = ConversationMemoryService(
            agent.memory_store,
            project_scope=f"project:{state.project_name.casefold()}",
            writes_enabled=persist_memory,
        )
        self._streamed_parts: list[str] = []
        self._streaming_line_open = False

    def run(self) -> None:
        state = self.agent.session.state()
        provider_label = state.llm_model or state.llm_provider
        typer.echo(
            f"MiniCode · {state.project_name} · {provider_label or 'rule_based'}"
        )
        typer.echo(f"Workspace: {state.workspace}")
        typer.echo("Type /help for commands, /exit to quit.")
        typer.echo("One turn at a time; Ctrl-C cancels the current turn.")
        typer.echo("")

        while True:
            try:
                task = self._clean_input(input("> "))
            except EOFError:
                typer.echo("\nGoodbye.")
                return
            except KeyboardInterrupt:
                typer.echo("\nCancelled.")
                continue

            if not task:
                continue
            if task in {"/exit", "/quit"}:
                typer.echo("Goodbye.")
                return
            if task == "/clear":
                self.conversation.clear()
                typer.echo("Conversation cleared.")
                continue
            if task == "/help":
                self._print_help()
                continue
            try:
                if task == "/memory" or task.startswith("/memory "):
                    self._run_memory_command(task)
                    self._remove_empty_trace()
                else:
                    self._run_turn(task)
            except KeyboardInterrupt:
                self._finish_stream_segment()
                typer.echo("Cancelled.")
            except Exception as exc:
                self._finish_stream_segment()
                typer.echo(
                    f"MiniCode error: {type(exc).__name__}: {exc}",
                    err=True,
                )

    def _run_turn(self, task: str) -> None:
        self._streamed_parts = []
        self._streaming_line_open = False
        intent = self._classify_intent(task)
        if intent == "memory":
            self._run_memory_turn(task)
            return
        if intent == "conversation":
            self._run_conversation_turn(task)
            return
        self._run_workspace_turn(task)

    def _classify_intent(self, task: str) -> str:
        llm = getattr(self.agent, "llm", None)
        classify = getattr(llm, "classify_intent", None)
        if not callable(classify):
            return "workspace_task"
        try:
            intent = classify(task)
        except (IntentClassificationError, RuntimeError, ValueError):
            return "workspace_task"
        return intent if intent in {"conversation", "memory"} else "workspace_task"

    def _run_workspace_turn(self, task: str) -> None:
        result = self.agent.run(
            task,
            persist_memory=self.persist_memory,
            approved=False,
            conversation_history=self.conversation.snapshot(),
            on_event=self._handle_event,
            approval_callback=self._confirm,
        )
        streamed = "".join(self._streamed_parts)
        if streamed:
            typer.echo("")
            self._streaming_line_open = False
            if not result.success:
                typer.echo(result.final_answer.split("\n", 1)[0])
        else:
            typer.echo(result.final_answer)
        self.conversation.append("user", task)
        self.conversation.append("assistant", result.final_answer)
        typer.echo(f"Trace: {result.trace_path}")
        typer.echo("")

    def _run_conversation_turn(
        self,
        task: str,
        *,
        inferred_candidates: tuple[MemoryAnalysisCandidate, ...] | None = None,
    ) -> None:
        """Answer ordinary chat without entering the persisted Agent runtime."""
        llm = getattr(self.agent, "llm", None)
        memory_context = self.memory.context_for(task)
        history = self.conversation.snapshot()
        context = "\n\n".join(
            (
                memory_context.text,
                (
                    "Memory policy: Only the stored personal memory above is "
                    "durable. Do not claim that a newly stated fact was stored "
                    "or remembered; memory learning happens after this reply."
                ),
                "Conversation history:\n" + "\n".join(
                    f"{item['role']}: {item['content']}" for item in history
                ),
            )
        )
        try:
            response = llm.next_response(
                task=task,
                context=context,
                steps=[],
                tools=[],
                on_text_delta=self._emit_text_delta,
            )
        except Exception:
            self._finish_stream_segment()
            self._remove_empty_trace()
            raise
        streamed = "".join(self._streamed_parts)
        answer = response.final_answer or streamed
        if streamed:
            typer.echo("")
            self._streaming_line_open = False
        else:
            typer.echo(answer)
        self.conversation.append("user", task)
        self.conversation.append("assistant", answer)
        if self.persist_memory:
            if inferred_candidates is None:
                self.memory.learn_from_turn(task, answer, llm)
            else:
                self.memory.observe_inferred_candidates(inferred_candidates)
        self._remove_empty_trace()
        typer.echo("")

    def _run_memory_turn(self, task: str) -> None:
        llm = getattr(self.agent, "llm", None)
        result = self.memory.handle_memory_request(task, llm)
        if not result.handled and not result.message:
            self._run_conversation_turn(
                task,
                inferred_candidates=result.inferred_candidates,
            )
            return
        message = self._render_memory_result(result)
        typer.echo(message)
        self.conversation.append("user", task)
        self.conversation.append("assistant", message)
        self._remove_empty_trace()
        typer.echo("")

    def _run_memory_command(self, task: str) -> None:
        try:
            parts = shlex.split(task)
        except ValueError as exc:
            typer.echo(f"Invalid /memory command: {exc}")
            return
        args = tuple(parts[1:])
        categories = {
            (): MemoryCategory.ALL,
            ("list",): MemoryCategory.ALL,
            ("list", "personal"): MemoryCategory.PERSONAL,
            ("list", "project"): MemoryCategory.PROJECT,
            ("list", "workflow"): MemoryCategory.WORKFLOW,
        }
        category = categories.get(args)
        if category is not None:
            typer.echo(
                self.memory.render_category(
                    category,
                    include_inactive=bool(args and args[0] == "list"),
                )
            )
            return
        if args and args[0] == "search":
            query = " ".join(args[1:]).strip()
            if not query:
                typer.echo("Usage: /memory search QUERY")
                return
            results = self.memory.store.search_memory(
                query,
                limit=20,
                scope=self.memory.project_scope,
            )
            if not results:
                typer.echo("No matching memory.")
                return
            for item in results:
                typer.echo(f"[{item.memory.id}] {item.memory.content}")
            return
        if args and args[0] in {"forget", "delete"}:
            if not self.persist_memory:
                typer.echo("Memory writes are disabled by --no-memory.")
                return
            value = " ".join(args[1:]).strip()
            if not value:
                typer.echo(f"Usage: /memory {args[0]} VALUE")
                return
            result = (
                self.memory.forget_query(value)
                if args[0] == "forget"
                else self.memory.delete_id(value)
            )
            typer.echo(self._render_memory_result(result))
            return
        typer.echo("Unknown /memory command. Use /help for supported forms.")

    @staticmethod
    def _render_memory_result(result: MemoryRequestResult) -> str:
        lines = [result.message] if result.message else []
        lines.extend(f"[{item.id}] {item.content}" for item in result.choices)
        return "\n".join(lines) or "No memory change."

    def _emit_text_delta(self, text: str) -> None:
        if text:
            self._streamed_parts.append(text)
            typer.echo(text, nl=False)
            self._streaming_line_open = True

    def _remove_empty_trace(self) -> None:
        trace = getattr(self.agent, "trace", None)
        path = getattr(trace, "path", None)
        if path is None:
            return
        try:
            if path.exists() and path.stat().st_size == 0:
                path.unlink()
        except OSError:
            pass

    def _handle_event(self, event: AgentEvent) -> None:
        if event.kind == "text_delta":
            text = str(event.payload.get("text", ""))
            if text:
                self._streamed_parts.append(text)
                typer.echo(text, nl=False)
                self._streaming_line_open = True
            return
        if event.kind == "tool_started":
            self._finish_stream_segment()
            typer.echo(
                f"[tool] {event.payload.get('tool_name', 'unknown')} started"
            )
            return
        if event.kind == "tool_finished":
            self._finish_stream_segment()
            status = "ok" if event.payload.get("ok") else "error"
            typer.echo(
                f"[tool] {event.payload.get('tool_name', 'unknown')} "
                f"{status}: {event.payload.get('summary', '')}"
            )

    def _confirm(self, request: ApprovalRequest) -> bool:
        had_open_line = self._streaming_line_open
        self._finish_stream_segment()
        if not had_open_line:
            typer.echo("")
        typer.echo(f"Tool: {request.tool_name}")
        typer.echo(f"Risk: {request.risk_level}")
        typer.echo(f"Reason: {request.reason}")
        typer.echo(f"Arguments: {request.arguments_summary}")
        typer.echo(
            "Isolation: "
            f"requested={request.requested_isolation_level}, "
            f"effective={request.effective_isolation_level}"
        )
        if request.unavailable_protections:
            typer.echo(
                "Unavailable protections: "
                + ", ".join(request.unavailable_protections)
            )
        return typer.confirm("Approve this action?", default=False)

    def _finish_stream_segment(self) -> None:
        if self._streaming_line_open:
            typer.echo("")
            self._streaming_line_open = False
        self._streamed_parts = []

    @staticmethod
    def _clean_input(value: str) -> str:
        without_ansi = ANSI_ESCAPE_RE.sub("", value)
        return CONTROL_CHARACTER_RE.sub(" ", without_ansi).strip()

    def _print_help(self) -> None:
        typer.echo("Interactive commands:")
        typer.echo("  /help   Show this help")
        typer.echo("  /clear  Clear in-process conversation history")
        typer.echo("  /memory  List personal, project, and workflow memory")
        typer.echo("  /memory list [personal|project|workflow]")
        typer.echo("  /memory search QUERY")
        typer.echo("  /memory forget ID_OR_QUERY")
        typer.echo("  /memory delete ID")
        typer.echo("  /exit   Exit MiniCode")
        typer.echo("  Ctrl-C  Cancel the current synchronous turn")
        typer.echo("Runtime commands:")
        typer.echo("  /skill NAME  Invoke a user-invocable Skill explicitly")
        for command in self.agent.session.command_registry.list_commands():
            typer.echo(f"  {command.name:<12} {command.description}")
