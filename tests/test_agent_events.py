from __future__ import annotations

from minicode.agent.events import AgentEvent, ApprovalRequest
from minicode.agent.loop import Agent
from minicode.agent.models import LLMResponse, ToolCall
from minicode.llm.base import BaseLLM


class SequenceLLM(BaseLLM):
    provider_name = "sequence"

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)

    def next_response(
        self,
        task,
        context,
        steps,
        tools,
        on_text_delta=None,
    ):
        return self.responses.pop(0)


def _write_call(filename: str) -> LLMResponse:
    return LLMResponse(
        thought=f"write {filename}",
        tool_call=ToolCall(
            name="run_command",
            arguments={"command": f"touch {filename}"},
        ),
    )


def test_agent_requests_approval_and_emits_events_for_workspace_write(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            _write_call("marker.txt"),
            LLMResponse(thought="done", final_answer="created"),
        ]
    )
    requests: list[ApprovalRequest] = []
    events: list[AgentEvent] = []

    result = agent.run(
        "run command touch marker.txt",
        persist_memory=False,
        approval_callback=lambda request: requests.append(request) or True,
        on_event=events.append,
    )

    assert result.success
    assert len(requests) == 1
    assert requests[0].tool_name == "run_command"
    assert requests[0].risk_level == "WORKSPACE_WRITE"
    assert (tmp_path / "marker.txt").exists()
    assert result.steps[0].tool_result is not None
    assert result.steps[0].tool_result.data["approval_granted"] is True
    assert any(event.kind == "approval_requested" for event in events)
    assert any(event.kind == "tool_started" for event in events)
    assert any(event.kind == "tool_finished" for event in events)
    assert events[-1].kind == "run_finished"


def test_agent_requests_approval_for_each_write_without_reusing_it(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            _write_call("first.txt"),
            _write_call("second.txt"),
            LLMResponse(thought="done", final_answer="finished"),
        ]
    )
    decisions = iter([True, False])
    requests: list[ApprovalRequest] = []

    def approve(request: ApprovalRequest) -> bool:
        requests.append(request)
        return next(decisions)

    result = agent.run(
        "run command touch files",
        persist_memory=False,
        approval_callback=approve,
    )

    assert len(requests) == 2
    assert (tmp_path / "first.txt").exists()
    assert not (tmp_path / "second.txt").exists()
    assert not result.success
    assert "permission" in result.final_answer.lower()


def test_agent_does_not_prompt_for_unconditionally_blocked_command(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="unsafe",
                tool_call=ToolCall(
                    name="run_command",
                    arguments={"command": "sudo ls"},
                ),
            ),
            LLMResponse(thought="done", final_answer="not executed"),
        ]
    )
    requests: list[ApprovalRequest] = []

    result = agent.run(
        "run command sudo ls",
        persist_memory=False,
        approval_callback=lambda request: requests.append(request) or True,
    )

    assert requests == []
    assert not result.success
    assert result.permission_events[-1]["allowed"] is False


def test_permission_denial_does_not_emit_tool_lifecycle_hooks(
    tmp_path,
    monkeypatch,
):
    (tmp_path / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM(
        [
            LLMResponse(
                thought="read sensitive file",
                tool_call=ToolCall(
                    name="read_file",
                    arguments={"path": ".env"},
                ),
            ),
            LLMResponse(thought="done", final_answer="not read"),
        ]
    )
    emitted_hooks: list[str] = []

    def capture_hook(name, payload):
        del payload
        emitted_hooks.append(name)
        return []

    monkeypatch.setattr(agent.session.hooks, "emit", capture_hook)

    result = agent.run("review current code changes", persist_memory=False)

    assert not result.success
    assert "before_tool" not in emitted_hooks
    assert "after_tool" not in emitted_hooks
