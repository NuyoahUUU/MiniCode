from __future__ import annotations

import re

import typer

try:
    import readline as _readline
except ImportError:  # pragma: no cover - optional on some Python platforms
    _readline = None

from minicode.agent.events import AgentEvent, ApprovalRequest
from minicode.agent.loop import Agent
from minicode.llm.base import IntentClassificationError
from minicode.runtime.conversation import ConversationSession


ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
CONTROL_CHARACTER_RE = re.compile(r"[\x00-\x1f\x7f]")


class InteractiveShell:
    def __init__(self, agent: Agent, persist_memory: bool = True) -> None:
        self.agent = agent
        self.persist_memory = persist_memory
        self.conversation = ConversationSession()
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
        if self._run_conversation_turn(task):
            return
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

    def _run_conversation_turn(self, task: str) -> bool:
        """Answer ordinary chat without entering the persisted Agent runtime."""
        llm = getattr(self.agent, "llm", None)
        classify = getattr(llm, "classify_intent", None)
        if not callable(classify):
            return False
        try:
            intent = classify(task)
        except (IntentClassificationError, RuntimeError, ValueError):
            return False
        if intent != "conversation":
            return False

        history = self.conversation.snapshot()
        context = "Conversation history:\n" + "\n".join(
            f"{item['role']}: {item['content']}" for item in history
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
        self._remove_empty_trace()
        typer.echo("")
        return True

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
        typer.echo("  /exit   Exit MiniCode")
        typer.echo("  Ctrl-C  Cancel the current synchronous turn")
        typer.echo("Runtime commands:")
        typer.echo("  /skill NAME  Invoke a user-invocable Skill explicitly")
        for command in self.agent.session.command_registry.list_commands():
            typer.echo(f"  {command.name:<12} {command.description}")
