# Interactive Streaming Chat Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make bare `minicode` open a bounded multi-turn terminal session with real Kimi SSE output, per-call permission confirmation, and a no-Skill/no-Tool direct-chat path.

**Architecture:** Keep `Agent.run()` as the only execution path. Add a small conversation object and interactive shell around it, extend the provider contract with an optional text-delta callback, and let Agent emit public runtime events plus approval requests. A zero-score route returns no Skill, produces an empty collaboration plan, skips Memory retrieval/write, and sends no callable tools to the LLM while still supplying read-only Skill/Tool catalogs as context.

**Tech Stack:** Python 3.11+, Typer, Pydantic 2, standard-library `urllib`/SSE parsing, SQLite, pytest.

## Global Constraints

- Keep changes small and preserve the existing Query Loop + ToolUse path.
- Do not add OpenAI, Claude, Ollama, vector-database, terminal-UI, or SDK dependencies.
- Kimi streaming must be real SSE; do not simulate streaming after a complete response.
- Every workspace write, approvable dangerous command, and sensitive read remains subject to SecurityPolicy and per-call review.
- Failed tasks and no-Skill conversations do not write long-term procedural Memory.
- Preserve `minicode run`, all management subcommands, the deterministic pytest repair recipe, and offline fallback.
- Do not claim MiniCode is a Claude Code replacement.
- Write each behavior test first, verify the expected failure, implement minimally, then run `python -m pytest -q` after each source change.

---

## File Structure

- Create `minicode/runtime/conversation.py`: bounded in-process user/assistant history.
- Create `minicode/agent/events.py`: public Agent event and approval callback contracts.
- Create `minicode/interactive.py`: terminal session loop and rendering only.
- Create `tests/test_interactive.py`: conversation and terminal behavior.
- Modify `minicode/skills/router.py`: return `None` for zero-score routes.
- Modify `minicode/collaboration/models.py`: expose whether a rejected stage needs approval.
- Modify `minicode/collaboration/coordinator.py`: empty no-Skill plan and stage-visible Tool names.
- Modify `minicode/context/builder.py`: bounded conversation and separate Skill/Tool catalogs.
- Modify `minicode/agent/loop.py`: filtered tools, no-Skill memory gate, events, and per-call approval.
- Modify `minicode/llm/base.py`, `fake.py`, `factory.py`, `kimi.py`: optional text deltas, no-tool fallback, and SSE.
- Modify `minicode/cli.py`: bare-command interactive entry while preserving subcommands.
- Modify focused tests plus `README.md` and `docs/interview/MINICODE_TECHNICAL_HANDBOOK.md`.

---

### Task 1: Zero-score routing, no-Skill plan, runtime catalogs, and Tool visibility

**Files:**
- Modify: `tests/test_skills.py`
- Modify: `tests/test_collaboration.py`
- Modify: `tests/test_context_builder.py`
- Modify: `tests/test_agent.py`
- Modify: `minicode/skills/router.py:21-46`
- Modify: `minicode/collaboration/models.py:43-49`
- Modify: `minicode/collaboration/coordinator.py:20-116`
- Modify: `minicode/context/builder.py:32-167`
- Modify: `minicode/agent/loop.py:74-206`
- Modify: `minicode/llm/fake.py:19-84`

**Interfaces:**
- Consumes: existing `SkillRouteResult`, `CollaborationPlan`, Tool Registry specs, and `BaseLLM.next_response()`.
- Produces: `selected_skill=None` at score zero; `CollaborationCoordinator.visible_tool_names(plan, index)`; context arguments `conversation_history`, `available_skills`, and `available_tools`; no-tool RuleBased answer.

- [ ] **Step 1: Add failing zero-score and empty-plan tests**

```python
def test_router_returns_none_when_no_skill_scores_above_zero(tmp_path):
    result = SkillRouter(SkillRegistry(tmp_path)).route("hello")
    assert result.selected_skill is None
    assert result.skill_score == 0.0
    assert result.candidate_skills


def test_no_skill_collaboration_plan_has_no_tasks_or_gates():
    plan = CollaborationCoordinator().plan("hello", None)
    assert plan.selected_skill is None
    assert plan.tasks == []
    assert plan.quality_gates == []
```

- [ ] **Step 2: Run the focused tests and verify RED**

Run: `python -m pytest -q tests/test_skills.py::test_router_returns_none_when_no_skill_scores_above_zero tests/test_collaboration.py::test_no_skill_collaboration_plan_has_no_tasks_or_gates`

Expected: both fail because `code_review` and `repo_summary` are currently forced fallbacks.

- [ ] **Step 3: Implement zero-score and no-Skill behavior**

```python
# minicode/skills/router.py
best = candidates[0] if candidates else None
selected_name = best.name if best is not None and best.score > 0.0 else None
selected = self.registry.get(selected_name) if selected_name else None
return SkillRouteResult(
    selected_skill=selected,
    skill_score=best.score if best is not None else 0.0,
    candidate_skills=candidates,
)

# minicode/collaboration/coordinator.py, at the start of plan()
if selected_skill is None:
    return CollaborationPlan(selected_skill=None, task=task)
```

- [ ] **Step 4: Add failing Tool visibility and catalog tests**

```python
def test_visible_tools_only_include_active_and_next_stage():
    coordinator = CollaborationCoordinator()
    plan = coordinator.plan("fix failing pytest", "fix_pytest")
    assert coordinator.visible_tool_names(plan, -1) == ["run_tests"]
    assert coordinator.visible_tool_names(plan, 0) == [
        "run_tests", "list_files", "read_file", "grep_code"
    ]
    assert "run_command" not in coordinator.visible_tool_names(plan, 1)


def test_context_labels_skill_and_tool_catalogs_separately():
    context = ContextBuilder(Path("/workspace")).build(
        task="list capabilities",
        steps=[],
        available_skills=[{"name": "repo_summary", "description": "Summarize repo"}],
        available_tools=[{"name": "list_files", "description": "List files"}],
    )
    assert "Available skills:" in context
    assert "skill repo_summary" in context
    assert "Available tools (catalog only):" in context
    assert "tool list_files" in context
```

- [ ] **Step 5: Run catalog/visibility tests and verify RED**

Run: `python -m pytest -q tests/test_collaboration.py::test_visible_tools_only_include_active_and_next_stage tests/test_context_builder.py::test_context_labels_skill_and_tool_catalogs_separately`

Expected: fail because neither API exists.

- [ ] **Step 6: Implement stable visible names and catalog formatting**

```python
# minicode/collaboration/coordinator.py
@staticmethod
def visible_tool_names(plan: CollaborationPlan, current_stage_index: int) -> list[str]:
    if not plan.tasks:
        return []
    indexes = [0] if current_stage_index < 0 else [
        current_stage_index,
        min(current_stage_index + 1, len(plan.tasks) - 1),
    ]
    names: list[str] = []
    for index in indexes:
        for name in plan.tasks[index].tools:
            if name not in names:
                names.append(name)
    return names

# minicode/context/builder.py
if conversation_history:
    support_chunks.append("Conversation history:\n" + "\n".join(
        f"{item['role']}: {item['content']}" for item in conversation_history
    ))
if available_skills:
    support_chunks.append("Available skills:\n" + "\n".join(
        f"- skill {item['name']}: {item.get('description', '')}; "
        f"permission={item.get('permission', '')}; boundary={item.get('boundary', '')}"
        for item in available_skills
    ))
if available_tools:
    support_chunks.append("Available tools (catalog only; not authorization):\n" + "\n".join(
        f"- tool {item['name']}: {item.get('description', '')}; "
        f"risk={item.get('metadata', {}).get('risk_profile', 'BLOCKED')}"
        for item in available_tools
    ))
```

- [ ] **Step 7: Add a failing Agent no-Skill integration test**

```python
class CaptureLLM(BaseLLM):
    provider_name = "capture"

    def __init__(self):
        self.tools = None
        self.context = ""

    def next_response(self, task, context, steps, tools):
        self.tools = tools
        self.context = context
        return LLMResponse(thought="direct", final_answer="hello")


def test_agent_no_skill_exposes_no_callable_tools_or_memory(tmp_path):
    agent = Agent.create(tmp_path)
    capture = CaptureLLM()
    agent.llm = capture
    result = agent.run("hello")
    assert result.selected_skill is None
    assert result.collaboration_plan["tasks"] == []
    assert capture.tools == []
    assert "Available skills:" in capture.context
    assert "Available tools (catalog only" in capture.context
    assert result.retrieved_memories == []
    assert result.written_memories == []
```

- [ ] **Step 8: Run the Agent test and verify RED**

Run: `python -m pytest -q tests/test_agent.py::test_agent_no_skill_exposes_no_callable_tools_or_memory`

Expected: fail because Agent still selects a fallback Skill, retrieves Memory, and sends every Tool.

- [ ] **Step 9: Filter Agent tools and make RuleBased fail safely with no tools**

```python
# minicode/agent/loop.py
all_tool_specs = self.registry.tool_specs()
available_skills = [skill.model_dump() for skill in self.skill_registry.list_skills()]
retrieved_results = (
    self.memory_store.search_memory(task, limit=5) if selected_skill else []
)

visible_names = self.collaboration_coordinator.visible_tool_names(
    collaboration_plan, collaboration_stage_index
)
callable_tools = [
    spec for spec in all_tool_specs if str(spec["name"]) in visible_names
]
context_result = self.context_builder.build_with_metadata(
    task=task,
    steps=steps,
    memories=retrieved_memories,
    collaboration_plan=collaboration_payload,
    approved=approved,
    project_instructions=self.session.config.project_instructions,
    available_skills=available_skills,
    available_tools=all_tool_specs,
)
response = self.llm.next_response(task, context, steps, callable_tools)

# memory write gate
if success and persist_memory and selected_skill is not None:
    candidates = self.memory_extractor.extract_success(
        task=task,
        source_trace_id=self.trace.run_id,
        selected_skill=selected_skill,
        steps=steps,
        final_answer=final_answer,
    )

# minicode/llm/fake.py, before task-specific planning
if not tools:
    return LLMResponse(
        thought="No MiniCode skill matched; return a no-tool fallback answer.",
        final_answer=(
            "No matching MiniCode skill is available for this request. "
            "Enable the configured Kimi provider for open conversation."
        ),
    )
```

- [ ] **Step 10: Run focused and full regression tests**

Run: `python -m pytest -q tests/test_skills.py tests/test_collaboration.py tests/test_context_builder.py tests/test_agent.py`

Run: `python -m pytest -q`

Expected: all pass.

- [ ] **Step 11: Commit Task 1**

```bash
git add minicode/skills/router.py minicode/collaboration/models.py minicode/collaboration/coordinator.py minicode/context/builder.py minicode/agent/loop.py minicode/llm/fake.py tests/test_skills.py tests/test_collaboration.py tests/test_context_builder.py tests/test_agent.py
git commit -m "fix: stop routing unmatched tasks to tools"
```

---

### Task 2: Bounded in-process conversation history

**Files:**
- Create: `minicode/runtime/conversation.py`
- Create: `tests/test_interactive.py`
- Modify: `minicode/agent/loop.py:74-185`
- Modify: `minicode/context/builder.py:32-97`

**Interfaces:**
- Consumes: the `conversation_history` keyword argument added to `Agent.run()` for the later interactive shell.
- Produces: `ConversationMessage`, `ConversationSession.append()`, `.snapshot()`, and `.clear()`.

- [ ] **Step 1: Write failing conversation-budget tests**

```python
from minicode.runtime.conversation import ConversationSession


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
    assert session.snapshot() == [{"role": "assistant", "content": "abcdef"}]
    session.clear()
    assert session.snapshot() == []
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest -q tests/test_interactive.py`

Expected: import failure because `conversation.py` does not exist.

- [ ] **Step 3: Implement the bounded session**

```python
# minicode/runtime/conversation.py
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel


class ConversationMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


@dataclass
class ConversationSession:
    max_messages: int = 12
    max_chars: int = 12_000
    messages: list[ConversationMessage] = field(default_factory=list)

    def append(self, role: Literal["user", "assistant"], content: str) -> None:
        if not content:
            return
        self.messages.append(ConversationMessage(role=role, content=content))
        while len(self.messages) > self.max_messages:
            self.messages.pop(0)
        while len(self.messages) > 1 and sum(len(item.content) for item in self.messages) > self.max_chars:
            self.messages.pop(0)

    def snapshot(self) -> list[dict[str, str]]:
        return [item.model_dump() for item in self.messages]

    def clear(self) -> None:
        self.messages.clear()
```

- [ ] **Step 4: Pass history through Agent and ContextBuilder**

```python
# minicode/agent/loop.py
def run(
    self,
    task: str,
    persist_memory: bool = True,
    approved: bool = False,
    conversation_history: list[dict[str, str]] | None = None,
) -> AgentRun:
    original_task = task
    slash_command = self.session.command_registry.resolve(task)
    if slash_command:
        command, resolved_task = slash_command
        task = resolved_task
    context_result = self.context_builder.build_with_metadata(
        task=task,
        steps=steps,
        memories=retrieved_memories,
        collaboration_plan=collaboration_payload,
        approved=approved,
        project_instructions=self.session.config.project_instructions,
        conversation_history=conversation_history,
        available_skills=available_skills,
        available_tools=all_tool_specs,
    )
```

- [ ] **Step 5: Add and pass a ContextBuilder history test**

```python
def test_context_includes_bounded_conversation_history():
    context = ContextBuilder(Path("/workspace")).build(
        task="what did I say",
        steps=[],
        conversation_history=[
            {"role": "user", "content": "call it MiniCode"},
            {"role": "assistant", "content": "understood"},
        ],
    )
    assert "Conversation history:" in context
    assert "user: call it MiniCode" in context
    assert "assistant: understood" in context
```

Run: `python -m pytest -q tests/test_interactive.py tests/test_context_builder.py`

Run: `python -m pytest -q`

Expected: all pass.

- [ ] **Step 6: Commit Task 2**

```bash
git add minicode/runtime/conversation.py minicode/agent/loop.py minicode/context/builder.py tests/test_interactive.py tests/test_context_builder.py
git commit -m "feat: add bounded interactive conversation history"
```

---

### Task 3: Real Kimi SSE text and ToolCall streaming

**Files:**
- Modify: `minicode/llm/base.py`
- Modify: `minicode/llm/kimi.py`
- Modify: `minicode/llm/factory.py`
- Modify: `minicode/llm/fake.py`
- Modify: `tests/test_kimi_adapter.py`
- Modify: `tests/test_llm_factory.py`

**Interfaces:**
- Consumes: optional `on_text_delta: Callable[[str], None]` from Agent.
- Produces: complete `LLMResponse` while sending real deltas; `LLMPartialStreamError` prevents mixed-provider output.

- [ ] **Step 1: Write failing SSE text and ToolCall tests**

```python
def test_kimi_streams_text_deltas_and_returns_complete_answer():
    chunks = [
        'data: {"model":"kimi-for-coding","choices":[{"delta":{"content":"Hel"}}]}',
        'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]
    seen = []
    adapter = KimiAdapter(settings, stream_transport=lambda *args: iter(chunks))
    response = adapter.next_response("hello", "context", [], [], on_text_delta=seen.append)
    assert seen == ["Hel", "lo"]
    assert response.final_answer == "Hello"


def test_kimi_aggregates_streamed_tool_call_without_emitting_text():
    chunks = [
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"read_","arguments":"{\\"path\\":"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"file","arguments":"\\"README.md\\"}"}}]},"finish_reason":"tool_calls"}]}',
        "data: [DONE]",
    ]
    seen = []
    response = KimiAdapter(settings, stream_transport=lambda *args: iter(chunks)).next_response(
        "read", "context", [], _tools(), on_text_delta=seen.append
    )
    assert seen == []
    assert response.tool_call.name == "read_file"
    assert response.tool_call.arguments == {"path": "README.md"}
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest -q tests/test_kimi_adapter.py -k stream`

Expected: constructor/signature failures because streaming is absent.

- [ ] **Step 3: Extend the BaseLLM contract and adapters**

```python
# minicode/llm/base.py
from collections.abc import Callable

TextDeltaCallback = Callable[[str], None]

def next_response(
    self,
    task: str,
    context: str,
    steps: list[AgentStep],
    tools: list[dict[str, Any]],
    on_text_delta: TextDeltaCallback | None = None,
) -> LLMResponse:
    raise NotImplementedError
```

Update `RuleBasedLLM`, `ExternalLLMAdapter`, `FallbackLLM`, and test LLMs with the optional argument. `FallbackLLM` forwards the callback to the primary and fallback.

- [ ] **Step 4: Implement SSE request and parser**

```python
# minicode/llm/kimi.py
class LLMPartialStreamError(LLMAdapterError):
    """A provider failed after public text was already emitted."""


def _parse_stream(self, lines, tools, on_text_delta):
    mode = None
    content_parts: list[str] = []
    tool_name_parts: list[str] = []
    argument_parts: list[str] = []
    returned_model = self.settings.model
    for raw_line in lines:
        line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line
        if not line.startswith("data:"):
            continue
        data_text = line.removeprefix("data:").strip()
        if data_text == "[DONE]":
            break
        event = json.loads(data_text)
        returned_model = str(event.get("model") or returned_model)
        choice = event.get("choices", [{}])[0]
        delta = choice.get("delta", {})
        content = str(delta.get("content") or "")
        tool_calls = delta.get("tool_calls") or []
        if content:
            if mode == "tool":
                raise LLMAdapterError("Kimi streamed mixed text and tool calls.")
            mode = "text"
            content_parts.append(content)
            on_text_delta(content)
        if tool_calls:
            if mode == "text":
                raise LLMPartialStreamError("Kimi streamed a tool call after text.")
            mode = "tool"
            call = tool_calls[0]
            if int(call.get("index", 0)) != 0:
                raise LLMAdapterError("Parallel tool calls are not supported.")
            function = call.get("function", {})
            tool_name_parts.append(str(function.get("name") or ""))
            argument_parts.append(str(function.get("arguments") or ""))
    if mode == "text":
        return LLMResponse(
            thought="Kimi returned a streamed final answer.",
            final_answer="".join(content_parts),
            provider=self.provider_name,
            model=returned_model,
        )
    if mode == "tool":
        return self._streamed_tool_response(
            "".join(tool_name_parts), "".join(argument_parts), tools, returned_model
        )
    raise LLMAdapterError("Kimi stream contained no text or tool call.")
```

`next_response()` sets `payload["stream"] = True` only when a callback is supplied. `_post_sse()` yields decoded response lines while the `urllib` response context is open. Transient retries are allowed only before any public delta.

- [ ] **Step 5: Add fail-closed mixed-stream and fallback tests**

```python
def test_kimi_rejects_tool_call_after_public_text():
    chunks = [text_delta("partial"), tool_delta("read_file", "{}"), "data: [DONE]"]
    with pytest.raises(LLMPartialStreamError):
        adapter.next_response("task", "context", [], _tools(), on_text_delta=lambda _: None)


def test_fallback_does_not_mix_answer_after_partial_stream():
    llm = FallbackLLM(primary=PartialStreamLLM(), fallback=_AnswerLLM())
    with pytest.raises(LLMPartialStreamError):
        llm.next_response("task", "context", [], [], on_text_delta=lambda _: None)
```

- [ ] **Step 6: Run focused and full tests**

Run: `python -m pytest -q tests/test_kimi_adapter.py tests/test_llm_factory.py tests/test_llm_cli.py`

Run: `python -m pytest -q`

Expected: all pass; all tests remain offline.

- [ ] **Step 7: Commit Task 3**

```bash
git add minicode/llm/base.py minicode/llm/kimi.py minicode/llm/factory.py minicode/llm/fake.py tests/test_kimi_adapter.py tests/test_llm_factory.py
git commit -m "feat: stream Kimi responses over SSE"
```

---

### Task 4: Agent public events and per-call approval

**Files:**
- Create: `minicode/agent/events.py`
- Modify: `minicode/agent/loop.py:74-441`
- Modify: `minicode/collaboration/models.py:43-49`
- Modify: `minicode/collaboration/coordinator.py:118-277`
- Modify: `tests/test_security.py`
- Modify: `tests/test_collaboration.py`

**Interfaces:**
- Consumes: LLM text deltas, ToolCall, `RiskAssessment`, and the existing one-shot `approved` flag.
- Produces: `AgentEvent`, `ApprovalRequest`, `RunEventCallback`, and `ApprovalCallback`; per-call approval stored in ToolResult data.

- [ ] **Step 1: Add failing event and approval tests**

```python
from minicode.agent.events import AgentEvent, ApprovalRequest


def test_interactive_approval_is_requested_per_write_and_executes_when_accepted(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM([
        LLMResponse(
            thought="write marker",
            tool_call=ToolCall(name="run_command", arguments={"command": "touch marker.txt"}),
        ),
        LLMResponse(thought="done", final_answer="created"),
    ])
    requests = []
    events = []
    result = agent.run(
        "run command touch marker.txt",
        persist_memory=False,
        approval_callback=lambda request: requests.append(request) or True,
        on_event=events.append,
    )
    assert len(requests) == 1
    assert requests[0].tool_name == "run_command"
    assert (tmp_path / "marker.txt").exists()
    assert result.steps[0].tool_result.data["approval_granted"] is True
    assert any(event.kind == "tool_started" for event in events)
    assert any(event.kind == "tool_finished" for event in events)


def test_interactive_rejection_has_no_side_effect_and_is_not_reused(tmp_path):
    agent = Agent.create(tmp_path)
    agent.llm = SequenceLLM([
        LLMResponse(
            thought="write marker",
            tool_call=ToolCall(
                name="run_command",
                arguments={"command": "touch marker.txt"},
            ),
        ),
        LLMResponse(thought="stopped", final_answer="write was rejected"),
    ])
    result = agent.run(
        "run command touch marker.txt",
        persist_memory=False,
        approval_callback=lambda request: False,
    )
    assert not (tmp_path / "marker.txt").exists()
    assert result.permission_events[-1]["approved"] is False
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest -q tests/test_security.py -k interactive_approval`

Expected: missing event module and unsupported Agent arguments.

- [ ] **Step 3: Create public event contracts**

```python
# minicode/agent/events.py
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentEvent(BaseModel):
    kind: Literal[
        "text_delta", "tool_started", "tool_finished", "approval_requested", "run_finished"
    ]
    payload: dict[str, Any] = Field(default_factory=dict)


class ApprovalRequest(BaseModel):
    tool_name: str
    risk_level: str
    reason: str
    arguments_summary: str


RunEventCallback = Callable[[AgentEvent], None]
ApprovalCallback = Callable[[ApprovalRequest], bool]
```

- [ ] **Step 4: Mark stage approval requirements explicitly**

```python
# minicode/collaboration/models.py
class CollaborationStageDecision(BaseModel):
    allowed: bool
    stage_index: int
    stage_id: str | None = None
    role: AgentRole | None = None
    advanced: bool = False
    approval_required: bool = False
    reason: str

# coordinator approval denial
return CollaborationStageDecision(
    allowed=False,
    stage_index=current_stage_index,
    stage_id=target.id,
    role=target.role,
    approval_required=True,
    reason=f"Stage {target.id} requires explicit approval.",
)
```

- [ ] **Step 5: Implement per-call preflight, prompt, final review, and events**

```python
# minicode/agent/loop.py signature
def run(
    self,
    task: str,
    persist_memory: bool = True,
    approved: bool = False,
    conversation_history: list[dict[str, str]] | None = None,
    on_event: RunEventCallback | None = None,
    approval_callback: ApprovalCallback | None = None,
) -> AgentRun:
    original_task = task
    slash_command = self.session.command_registry.resolve(task)
    if slash_command:
        command, resolved_task = slash_command
        task = resolved_task

def emit(kind: str, **payload: object) -> None:
    if on_event is not None:
        on_event(AgentEvent(kind=kind, payload=payload))

# each iteration uses a fresh call-local flag
call_approved = approved
collaboration_decision = self.collaboration_coordinator.review_tool_call(
    plan=collaboration_plan,
    current_stage_index=collaboration_stage_index,
    tool_call=response.tool_call,
    approved=call_approved,
)
preflight = self.registry.review(
    response.tool_call,
    workspace=self.workspace,
    policy=self.policy,
    approved=call_approved,
)
needs_approval = collaboration_decision.approval_required or preflight.approval_required
if not call_approved and needs_approval and approval_callback is not None:
    request = ApprovalRequest(
        tool_name=response.tool_call.name,
        risk_level=preflight.risk_level.value,
        reason=preflight.reason,
        arguments_summary=self._safe_arguments_summary(response.tool_call),
    )
    emit("approval_requested", **request.model_dump())
    call_approved = bool(approval_callback(request))
    collaboration_decision = self.collaboration_coordinator.review_tool_call(
        plan=collaboration_plan,
        current_stage_index=collaboration_stage_index,
        tool_call=response.tool_call,
        approved=call_approved,
    )

assessment, event_payload = self.permission_broker.review_tool(
    step=index,
    tool_call=response.tool_call,
    registry=self.registry,
    workspace=self.workspace,
    policy=self.policy,
    approved=call_approved,
)
```

Only prompt when `approval_required=True`; blocked sensitive paths and dangerous patterns remain denied. Add `result.data["approval_granted"] = call_approved` before recording a successful approved write. Emit sanitized Tool start/finish events, wrap Kimi deltas as `text_delta`, and emit `run_finished` after final Trace state.

- [ ] **Step 6: Make quality gates read per-call approval evidence**

```python
write_approved = not write_steps or all(
    bool(step.tool_result and step.tool_result.data.get("approval_granted"))
    for step in write_steps
)
```

Retain the existing `approved` argument for compatibility, but do not use it as the only evidence for interactive writes.

- [ ] **Step 7: Run security, collaboration, repair, and full tests**

Run: `python -m pytest -q tests/test_security.py tests/test_collaboration.py tests/test_fix_pytest_demo.py`

Run: `python -m pytest -q`

Expected: approvals are per call, denied commands have no side effects, and repair gates still pass.

- [ ] **Step 8: Commit Task 4**

```bash
git add minicode/agent/events.py minicode/agent/loop.py minicode/collaboration/models.py minicode/collaboration/coordinator.py tests/test_security.py tests/test_collaboration.py
git commit -m "feat: confirm risky tools per interactive call"
```

---

### Task 5: Bare `minicode` interactive shell

**Files:**
- Create: `minicode/interactive.py`
- Modify: `minicode/cli.py:18-64`
- Modify: `tests/test_interactive.py`
- Modify: `tests/test_runtime.py`

**Interfaces:**
- Consumes: `Agent`, `ConversationSession`, `AgentEvent`, and `ApprovalRequest`.
- Produces: `InteractiveShell.run()` and a Typer callback that starts it only when no subcommand was provided.

- [ ] **Step 1: Write failing CLI entry, command, and multi-turn tests**

```python
def test_bare_minicode_starts_and_exits_interactive_shell(tmp_path):
    result = CliRunner().invoke(
        app,
        ["--workspace", str(tmp_path)],
        input="/exit\n",
    )
    assert result.exit_code == 0
    assert "MiniCode ·" in result.output
    assert f"Workspace: {tmp_path.resolve()}" in result.output
    assert "Goodbye." in result.output


def test_interactive_shell_keeps_history_and_clear_resets_it(fake_agent):
    shell = InteractiveShell(agent=fake_agent, persist_memory=False)
    runner_input = "first\nsecond\n/clear\nthird\n/exit\n"
    run_shell_with_input(shell, runner_input)
    assert fake_agent.histories[0] == []
    assert fake_agent.histories[1][-2:] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "answer:first"},
    ]
    assert fake_agent.histories[2] == []
```

- [ ] **Step 2: Run and verify RED**

Run: `python -m pytest -q tests/test_interactive.py -k "bare_minicode or shell_keeps"`

Expected: missing `InteractiveShell` and bare CLI still exits with a command error/help.

- [ ] **Step 3: Implement the interactive shell**

```python
# minicode/interactive.py
class InteractiveShell:
    def __init__(self, agent: Agent, persist_memory: bool = True) -> None:
        self.agent = agent
        self.persist_memory = persist_memory
        self.conversation = ConversationSession()
        self._streamed_parts: list[str] = []

    def run(self) -> None:
        state = self.agent.session.state()
        typer.echo(f"MiniCode · {state.project_name} · {state.llm_model or state.llm_provider}")
        typer.echo(f"Workspace: {state.workspace}")
        typer.echo("Type /help for commands, /exit to quit.")
        while True:
            try:
                task = typer.prompt("", prompt_suffix="> ").strip()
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
            self._run_turn(task)

    def _run_turn(self, task: str) -> None:
        self._streamed_parts = []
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
            typer.echo()
        else:
            typer.echo(result.final_answer)
        self.conversation.append("user", task)
        self.conversation.append("assistant", result.final_answer)
        typer.echo(f"Trace: {result.trace_path}")
```

`_handle_event()` prints only public text deltas and one-line Tool summaries. `_confirm()` calls `typer.confirm("Approve this action?", default=False)` and displays only the sanitized ApprovalRequest.

- [ ] **Step 4: Wire the Typer callback without breaking subcommands**

```python
# minicode/cli.py
app = typer.Typer(
    help="MiniCode: a tiny offline AI coding-agent runtime.",
    invoke_without_command=True,
    no_args_is_help=False,
)

@app.callback(invoke_without_command=True)
def callback(
    ctx: typer.Context,
    workspace: Path = typer.Option(Path.cwd(), "--workspace", "-w"),
    max_steps: int = typer.Option(DEFAULT_MAX_STEPS, "--max-steps"),
    no_memory: bool = typer.Option(False, "--no-memory"),
) -> None:
    """Open interactive mode when no management or run subcommand is supplied."""
    if ctx.invoked_subcommand is not None:
        return
    InteractiveShell(
        Agent.create(workspace=workspace, max_steps=max_steps),
        persist_memory=not no_memory,
    ).run()
```

- [ ] **Step 5: Add stream rendering, approval prompt, Ctrl-D/Ctrl-C tests**

```python
def test_shell_prints_stream_once_and_prompts_for_each_approval(fake_agent):
    fake_agent.responses = ["streamed answer", "second answer"]
    fake_agent.approval_requests = 2
    shell = InteractiveShell(agent=fake_agent, persist_memory=False)
    output = run_shell_with_input(shell, "first\ny\nsecond\nn\n/exit\n")
    assert output.count("streamed answer") == 1
    assert output.count("Approve this action?") == 2


def test_shell_ctrl_d_exits_without_agent_run(fake_agent):
    shell = InteractiveShell(agent=fake_agent, persist_memory=False)
    output = run_shell_with_input(shell, "")
    assert "Goodbye." in output
    assert fake_agent.tasks == []
```

Use a real `InteractiveShell` with a deterministic in-memory fake Agent; do not call network or subprocesses in CLI rendering tests.

- [ ] **Step 6: Run CLI and full tests**

Run: `python -m pytest -q tests/test_interactive.py tests/test_runtime.py tests/test_skills.py tests/test_llm_cli.py`

Run: `python -m pytest -q`

Expected: bare CLI works; every existing subcommand remains green.

- [ ] **Step 7: Commit Task 5**

```bash
git add minicode/interactive.py minicode/cli.py tests/test_interactive.py tests/test_runtime.py
git commit -m "feat: open interactive chat from bare minicode"
```

---

### Task 6: Documentation, smoke checks, and final verification

**Files:**
- Modify: `README.md`
- Modify: `docs/interview/MINICODE_TECHNICAL_HANDBOOK.md`

**Interfaces:**
- Consumes: all implemented CLI/runtime behaviors.
- Produces: accurate usage, architecture, failure boundaries, and interview explanation.

- [ ] **Step 1: Update README with exact commands and boundaries**

Add examples equivalent to:

```markdown
## Interactive Mode

Run `minicode` inside a repository to open a bounded multi-turn session:

```bash
minicode
```

Kimi final answers use SSE streaming. `/clear` resets in-process chat history and
`/exit` quits. Runtime slash commands such as `/summary` and `/fix-pytest` still
use the Agent Query Loop. Writes and approvable commands require confirmation for
each ToolCall.

If no Skill scores above zero, MiniCode selects no Skill, exposes no callable Tool,
skips procedural Memory, and lets the configured provider answer directly. Skill
and Tool catalogs are separate read-only context and are not execution authority.
```

- [ ] **Step 2: Update the technical handbook**

Document this exact flow:

```text
terminal prompt
-> bounded ConversationSession
-> Skill Router
-> no match: Kimi with tools=[] and no procedural Memory
-> match: current-stage Tool specs
-> SSE text or aggregated ToolCall
-> Collaboration gate
-> Risk preflight
-> per-call approval when eligible
-> PermissionBroker final review
-> Tool execution
-> Trace and verified Memory gate
```

Include the distinction between session history, SQLite Memory, Skill definitions, and Tool schemas. State that MiniCode is an intern-level Runtime prototype, not a Claude Code replacement.

- [ ] **Step 3: Run offline automated verification**

Run: `python -m pytest -q`

Expected: all tests pass with no network access.

- [ ] **Step 4: Run CLI smoke checks**

Run: `printf '/exit\n' | python -m minicode --workspace .`

Expected: banner, prompt, and `Goodbye.` with exit code 0.

Run: `python -m minicode skills route "hello" --workspace .`

Expected: `Selected skill: none` and exit code 1.

Run: `python -m minicode skills route "帮我修复 pytest 报错" --workspace .`

Expected: `Selected skill: fix_pytest` with a positive score.

Run: `python -m minicode llm status --workspace .`

Expected: Kimi configuration remains redacted and Adapter is `FallbackLLM`.

- [ ] **Step 5: Run an explicit live Kimi streaming smoke in the interactive CLI**

Run `minicode` from the MiniCode workspace, enter `hello`, verify visible incremental text, then `/exit`. Inspect the emitted Trace and confirm `provider=kimi_code`, `fallback_from=null`, complete final text, no API Key, `selected_skill=null`, zero ToolCall, and zero written Memory.

- [ ] **Step 6: Commit documentation and final verified state**

```bash
git add README.md docs/interview/MINICODE_TECHNICAL_HANDBOOK.md
git commit -m "docs: explain interactive streaming runtime"
```
