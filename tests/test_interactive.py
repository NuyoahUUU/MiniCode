from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

from typer.testing import CliRunner

from minicode.agent.events import AgentEvent, ApprovalRequest
from minicode.agent.models import AgentRun, LLMResponse
from minicode.cli import app
from minicode.interactive import InteractiveShell
from minicode.llm.base import IntentClassificationUnavailable
from minicode.memory.models import (
    MemoryAnalysis,
    MemoryAnalysisCandidate,
    MemoryCategory,
    MemoryCandidate,
    MemoryOperation,
    MemorySourceKind,
    MemoryStatus,
    MemoryType,
)
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.runtime.conversation import ConversationSession
import minicode.interactive as interactive_module


def test_conversation_keeps_latest_twelve_complete_messages():
    session = ConversationSession(max_messages=12, max_chars=12_000)

    for index in range(14):
        session.append("user", f"message-{index}")

    snapshot = session.snapshot()
    assert len(snapshot) == 12
    assert snapshot[0]["content"] == "message-2"
    assert snapshot[-1]["content"] == "message-13"


def test_conversation_drops_old_messages_to_character_budget_and_clears():
    session = ConversationSession(max_messages=12, max_chars=10)
    session.append("user", "123456")
    session.append("assistant", "abcdef")

    assert session.snapshot() == [
        {"role": "assistant", "content": "abcdef"}
    ]

    session.clear()
    assert session.snapshot() == []


def test_interactive_loads_optional_readline_support():
    assert hasattr(interactive_module, "_readline")
    assert (
        interactive_module._readline is None
        or interactive_module._readline.__name__ == "readline"
    )


def test_interactive_strips_arrow_key_escape_sequences_before_routing():
    assert InteractiveShell._clean_input("\x1b[A\x1b[A\x1b[B\x1b[B不是") == "不是"
    assert InteractiveShell._clean_input("审查\tWidget") == "审查 Widget"


class FakeCommandRegistry:
    @staticmethod
    def list_commands():
        return [SimpleNamespace(name="/summary", description="Summarize repo")]


class FakeSession:
    command_registry = FakeCommandRegistry()

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    def state(self):
        return SimpleNamespace(
            project_name=self.workspace.name,
            workspace=str(self.workspace),
            llm_model="kimi-for-coding",
            llm_provider="kimi_code",
        )


class FakeInteractiveAgent:
    def __init__(self, workspace: Path) -> None:
        self.session = FakeSession(workspace)
        self.memory_store = MemoryStore(SQLiteStore(workspace))
        self.tasks: list[str] = []
        self.histories: list[list[dict[str, str]]] = []
        self.request_approval = False
        self.approval_decisions: list[bool] = []
        self.llm = None
        self.trace = None

    def run(
        self,
        task,
        persist_memory=True,
        approved=False,
        conversation_history=None,
        on_event=None,
        approval_callback=None,
    ):
        self.tasks.append(task)
        self.histories.append(list(conversation_history or []))
        if self.request_approval:
            assert approval_callback is not None
            self.approval_decisions.append(
                approval_callback(
                    ApprovalRequest(
                        session_id="sess_test",
                        run_id="run_test",
                        tool_call_id=f"tool_{len(self.approval_decisions)}",
                        tool_name="run_command",
                        risk_level="WORKSPACE_WRITE",
                        reason="Workspace write requires approval.",
                        arguments_summary="command='touch marker.txt', cwd='.'",
                        canonical_arguments_hash="a" * 64,
                        requested_execution_policy={"isolation": "HARDENED_PROCESS"},
                        effective_execution_policy={"isolation": "HARDENED_PROCESS"},
                        requested_isolation_level="HARDENED_PROCESS",
                        effective_isolation_level="HARDENED_PROCESS",
                        unavailable_protections=[],
                        degraded=False,
                        created_at=datetime.now(timezone.utc),
                        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
                    )
                )
            )
        answer = f"answer:{task}"
        if on_event is not None:
            on_event(AgentEvent(kind="text_delta", payload={"text": "answer:"}))
            on_event(AgentEvent(kind="text_delta", payload={"text": task}))
            on_event(
                AgentEvent(
                    kind="run_finished",
                    payload={"success": True, "trace_path": "trace.jsonl"},
                )
            )
        return AgentRun(
            task=task,
            workspace=str(self.session.workspace),
            final_answer=answer,
            steps=[],
            trace_path="trace.jsonl",
            success=True,
        )


class FakeToolPreambleAgent(FakeInteractiveAgent):
    def run(
        self,
        task,
        persist_memory=True,
        approved=False,
        conversation_history=None,
        on_event=None,
        approval_callback=None,
    ):
        self.tasks.append(task)
        self.histories.append(list(conversation_history or []))
        assert on_event is not None
        on_event(
            AgentEvent(
                kind="text_delta",
                payload={"text": "I need to inspect the workspace first."},
            )
        )
        on_event(
            AgentEvent(
                kind="tool_started",
                payload={"tool_name": "read_file"},
            )
        )
        on_event(
            AgentEvent(
                kind="tool_finished",
                payload={
                    "tool_name": "read_file",
                    "ok": True,
                    "summary": "README.md read",
                },
            )
        )
        return AgentRun(
            task=task,
            workspace=str(self.session.workspace),
            final_answer="MCP servers integrated: none.",
            steps=[],
            trace_path="trace.jsonl",
            success=True,
        )


class FakeDeniedToolPreambleAgent(FakeInteractiveAgent):
    def run(
        self,
        task,
        persist_memory=True,
        approved=False,
        conversation_history=None,
        on_event=None,
        approval_callback=None,
    ):
        assert on_event is not None
        on_event(
            AgentEvent(
                kind="text_delta",
                payload={"text": "I need to inspect the workspace first."},
            )
        )
        on_event(
            AgentEvent(
                kind="tool_finished",
                payload={
                    "tool_name": "read_file",
                    "ok": False,
                    "summary": "permission denied",
                },
            )
        )
        return AgentRun(
            task=task,
            workspace=str(self.session.workspace),
            final_answer="No file was read.",
            steps=[],
            trace_path="trace.jsonl",
            success=True,
        )


class FakePartialStreamAgent(FakeInteractiveAgent):
    def run(
        self,
        task,
        persist_memory=True,
        approved=False,
        conversation_history=None,
        on_event=None,
        approval_callback=None,
    ):
        assert on_event is not None
        on_event(AgentEvent(kind="text_delta", payload={"text": "Partial answer"}))
        raise RuntimeError("stream broke")


class FakeConversationLLM:
    def __init__(self, intent="conversation", analysis=None):
        self.intent = intent
        self.analysis = analysis or MemoryAnalysis(operation=MemoryOperation.NONE)
        self.contexts: list[str] = []
        self.analysis_calls = 0

    def classify_intent(self, task):
        if isinstance(self.intent, Exception):
            raise self.intent
        return self.intent

    def next_response(self, task, context, steps, tools, on_text_delta=None):
        assert tools == []
        assert steps == []
        self.contexts.append(context)
        return LLMResponse(
            thought="conversation",
            final_answer=f"conversation:{task}",
        )

    def analyze_memory(self, task, answer=None):
        self.analysis_calls += 1
        return self.analysis


class FailingConversationLLM(FakeConversationLLM):
    def next_response(self, task, context, steps, tools, on_text_delta=None):
        raise RuntimeError("conversation provider failed")


def _personal_preference(*, content="Prefer concise Chinese answers."):
    return MemoryCandidate(
        memory_type=MemoryType.USER_PREFERENCE,
        title="Explicit user memory",
        content=content,
        tags=["explicit-memory"],
        source_trace_id="conversation",
        confidence=1.0,
        importance=0.9,
        semantic_key="preference:response-style",
        scope="global",
        source_kind=MemorySourceKind.CONVERSATION_EXPLICIT,
    )


def _procedural_memory():
    return MemoryCandidate(
        memory_type=MemoryType.PROCEDURAL,
        title="repo_summary: successful workflow",
        content="Procedure: list_files -> read_file -> git_diff",
        tags=["repo_summary"],
        source_trace_id="trace-workflow",
        confidence=0.8,
        importance=0.7,
        semantic_key="workflow:repo_summary",
        scope="project",
    )


def _inspect_all():
    return MemoryAnalysis(
        operation=MemoryOperation.INSPECT,
        category=MemoryCategory.ALL,
    )


def _remember_preference():
    return MemoryAnalysis(
        operation=MemoryOperation.REMEMBER,
        category=MemoryCategory.PERSONAL,
        candidates=[MemoryAnalysisCandidate(
            memory_type=MemoryType.USER_PREFERENCE,
            content="Prefer concise answers.",
            semantic_key="preference:response-style",
            scope="global",
            confidence=1.0,
            importance=0.9,
            explicit=True,
        )],
    )


def _implicit_birthday_fact():
    return MemoryAnalysis(
        operation=MemoryOperation.NONE,
        category=MemoryCategory.PERSONAL,
        candidates=[MemoryAnalysisCandidate(
            memory_type=MemoryType.USER_FACT,
            content="The user's partner was born on July 15, 2003.",
            semantic_key="fact:partner-birthday",
            scope="global",
            confidence=0.85,
            importance=0.8,
            explicit=False,
        )],
    )


def test_interactive_conversation_skips_agent_run_and_trace(tmp_path, monkeypatch):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM()
    trace_path = tmp_path / ".minicode" / "traces" / "empty.jsonl"
    trace_path.parent.mkdir(parents=True)
    trace_path.touch()
    fake_agent.trace = SimpleNamespace(path=trace_path)
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="wtf\n/exit\n",
    )

    assert result.exit_code == 0
    assert "conversation:wtf" in result.output
    assert "Trace:" not in result.output
    assert fake_agent.tasks == []
    assert not trace_path.exists()


def test_interactive_conversation_forbids_unverified_memory_claims(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM()
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="我叫孙亮\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Do not claim that a newly stated fact was stored or remembered" in (
        fake_agent.llm.contexts[0]
    )


def test_interactive_conversation_failure_removes_empty_trace(tmp_path, monkeypatch):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FailingConversationLLM()
    trace_path = tmp_path / ".minicode" / "traces" / "empty.jsonl"
    trace_path.parent.mkdir(parents=True)
    trace_path.touch()
    fake_agent.trace = SimpleNamespace(path=trace_path)
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="你好\n/exit\n",
    )

    assert result.exit_code == 0
    assert "conversation provider failed" in result.output
    assert "Trace:" not in result.output
    assert not trace_path.exists()
    assert fake_agent.tasks == []


def test_interactive_conversation_injects_personal_memory_without_agent_run_or_trace(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(intent="conversation")
    preference = fake_agent.memory_store.add_memory(_personal_preference())
    trace_path = tmp_path / ".minicode" / "traces" / "empty.jsonl"
    trace_path.parent.mkdir(parents=True)
    trace_path.touch()
    fake_agent.trace = SimpleNamespace(path=trace_path)
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="你好\n/exit\n",
    )

    assert result.exit_code == 0
    assert fake_agent.tasks == []
    assert preference.content in fake_agent.llm.contexts[0]
    assert "Trace:" not in result.output
    assert not trace_path.exists()


def test_interactive_memory_inspection_reports_personal_and_workflow_records(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(intent="memory", analysis=_inspect_all())
    fake_agent.memory_store.add_memory(_personal_preference())
    fake_agent.memory_store.add_memory(_procedural_memory())
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="你对我的记忆是什么\n/exit\n",
    )

    assert result.exit_code == 0
    assert "个人记忆" in result.output
    assert "流程记忆" in result.output
    assert "Trace:" not in result.output
    assert fake_agent.tasks == []


def test_memory_intent_none_falls_back_to_conversation_learning(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(
        intent="memory",
        analysis=_implicit_birthday_fact(),
    )
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="My partner's birthday is 2003/07/15\n/exit\n",
    )

    records = fake_agent.memory_store.list_records(include_inactive=True)
    assert result.exit_code == 0
    assert "conversation:My partner's birthday is 2003/07/15" in result.output
    assert "No memory change." not in result.output
    assert len(records) == 1
    assert records[0].semantic_key == "fact:partner-birthday"
    assert records[0].status is MemoryStatus.CANDIDATE
    assert fake_agent.llm.analysis_calls == 1
    assert fake_agent.tasks == []


def test_interactive_no_memory_blocks_explicit_write(tmp_path, monkeypatch):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(
        intent="memory",
        analysis=_remember_preference(),
    )
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path), "--no-memory"],
        input="记住我偏好简洁回答\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Memory writes are disabled" in result.output
    assert fake_agent.memory_store.list_memory() == []
    assert "Trace:" not in result.output
    assert fake_agent.tasks == []


def test_interactive_memory_slash_commands_skip_agent_and_mutate_selected_rows(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(intent="conversation")
    first = fake_agent.memory_store.add_memory(_personal_preference())
    second = fake_agent.memory_store.add_memory(
        _personal_preference(content="Prefer detailed English answers.").model_copy(
            update={"semantic_key": "preference:response-detail"}
        )
    )
    trace_path = tmp_path / ".minicode" / "traces" / "empty.jsonl"
    trace_path.parent.mkdir(parents=True)
    trace_path.touch()
    fake_agent.trace = SimpleNamespace(path=trace_path)
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input=(
            "/memory\n"
            "/memory search concise\n"
            f"/memory forget {first.id}\n"
            f"/memory delete {second.id}\n"
            "/exit\n"
        ),
    )

    assert result.exit_code == 0
    assert first.id in result.output
    assert "Trace:" not in result.output
    assert fake_agent.tasks == []
    assert not trace_path.exists()
    records = {item.id: item for item in fake_agent.memory_store.list_records()}
    assert records[first.id].status is MemoryStatus.FORGOTTEN
    assert second.id not in records


def test_interactive_personal_list_includes_inactive_candidates(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(intent="conversation")
    candidate = fake_agent.memory_store.observe_candidate(
        _personal_preference().model_copy(
            update={
                "status": MemoryStatus.CANDIDATE,
                "source_kind": MemorySourceKind.CONVERSATION_INFERRED,
                "confidence": 0.8,
            }
        )
    )
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="/memory list personal\n/exit\n",
    )

    assert result.exit_code == 0
    assert candidate.id in result.output
    assert "status=CANDIDATE" in result.output


def test_interactive_ambiguous_forget_lists_choices_without_writing(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(intent="conversation")
    first = fake_agent.memory_store.add_memory(_personal_preference())
    second = fake_agent.memory_store.add_memory(
        _personal_preference(content="Prefer concise English answers.").model_copy(
            update={"semantic_key": "preference:response-length"}
        )
    )
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="/memory forget concise\n/exit\n",
    )

    assert result.exit_code == 0
    assert first.id in result.output
    assert second.id in result.output
    assert {
        item.status for item in fake_agent.memory_store.list_records()
    } == {MemoryStatus.ACTIVE}


def test_interactive_intent_failure_fails_closed_to_agent_run(tmp_path, monkeypatch):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.llm = FakeConversationLLM(IntentClassificationUnavailable("down"))
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="wtf\n/exit\n",
    )

    assert result.exit_code == 0
    assert fake_agent.tasks == ["wtf"]
    assert "Trace: trace.jsonl" in result.output


def test_bare_minicode_starts_and_exits_interactive_shell(tmp_path, monkeypatch):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="/exit\n",
    )

    assert result.exit_code == 0
    assert "MiniCode ·" in result.output
    assert f"Workspace: {tmp_path.resolve()}" in result.output
    assert "Ctrl-C" in result.output
    assert "Goodbye." in result.output
    assert fake_agent.tasks == []


def test_interactive_shell_keeps_history_and_clear_resets_it(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path), "--no-memory"],
        input="first\nsecond\n/clear\nthird\n/exit\n",
    )

    assert result.exit_code == 0
    assert fake_agent.histories[0] == []
    assert fake_agent.histories[1][-2:] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answer:first"},
    ]
    assert fake_agent.histories[2] == []
    assert result.output.count("answer:first") == 1
    assert "Conversation cleared." in result.output


def test_interactive_shell_prompts_for_each_approval(tmp_path, monkeypatch):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    fake_agent.request_approval = True
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="first\ny\nsecond\nn\n/exit\n",
    )

    assert result.exit_code == 0
    assert result.output.count("Approve this action?") == 2
    assert fake_agent.approval_decisions == [True, False]


def test_interactive_shell_ctrl_d_exits_without_agent_run(tmp_path, monkeypatch):
    fake_agent = FakeInteractiveAgent(tmp_path.resolve())
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="",
    )

    assert result.exit_code == 0
    assert "Goodbye." in result.output
    assert fake_agent.tasks == []


def test_interactive_tool_preamble_does_not_hide_final_answer_or_join_status(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeToolPreambleAgent(tmp_path.resolve())
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="inspect MCP integrations\n/exit\n",
    )

    assert result.exit_code == 0
    assert result.output.count("I need to inspect the workspace first.") == 1
    assert (
        "I need to inspect the workspace first.\n[tool] read_file started"
        in result.output
    )
    assert result.output.count("MCP servers integrated: none.") == 1


def test_interactive_denied_tool_finishes_stream_segment_before_status(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakeDeniedToolPreambleAgent(tmp_path.resolve())
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="inspect MCP integrations\n/exit\n",
    )

    assert result.exit_code == 0
    assert (
        "I need to inspect the workspace first.\n"
        "[tool] read_file error: permission denied"
        in result.output
    )
    assert result.output.count("No file was read.") == 1


def test_interactive_partial_stream_error_starts_on_a_new_line(
    tmp_path,
    monkeypatch,
):
    fake_agent = FakePartialStreamAgent(tmp_path.resolve())
    monkeypatch.setattr(
        "minicode.cli.Agent.create",
        lambda workspace, max_steps: fake_agent,
    )

    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="hello\n/exit\n",
    )

    assert result.exit_code == 0
    assert "Partial answer\nMiniCode error: RuntimeError: stream broke" in result.output
