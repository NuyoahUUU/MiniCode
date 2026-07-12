# MiniCode Runtime Phase 0-2 Design

## Scope

This change freezes current behavior and incrementally extracts explicit runtime
state, termination, tool execution, project rules, prompts, and context assembly.
It does not add MCP, dynamic Skill rerouting, asyncio, a second model call, or a
new Memory design. Existing CLI, Provider, Skill, Tool, Permission,
Collaboration, Trace, and pytest-repair behavior remains compatible.

## Runtime identity

- `session_id`: one `RuntimeSession` / interactive session.
- `run_id`: one `Agent.run()` / user turn.
- `step_id`: one Agent Loop iteration.
- `model_call_id`: one model invocation.
- `tool_call_id`: one Tool invocation attempt.
- `parent_call_id`: the originating `model_call_id` for a ToolCall.

Trace events carry these identifiers separately. A ToolCall and its Observation
share `tool_call_id`; they do not reuse `model_call_id`.

## RunState

`RunState` follows exactly:

```text
created -> running -> succeeded | failed | cancelled
```

Only controlled transition methods can change status. Terminal states cannot
transition again. Agent orchestration owns the state; extracted components only
return decisions/outcomes.

## Termination

`TerminationPolicy` is pure. It receives facts and returns a typed
`TerminationDecision`. It does not run quality gates, write Trace or Memory,
generate summaries, or mutate RunState.

## Tool execution

`ToolExecutor` only orchestrates existing `ToolRegistry`,
`CollaborationCoordinator`, approval callback, `PermissionBroker`, and
`HookManager`. It preserves strict ToolCall normalization, collaboration review,
pre-review, optional approval, PermissionBroker review, execution-time Registry
review, and lifecycle hooks. It contains no duplicate path, command, or risk
policy. No denied call reaches `BaseTool.invoke()`.

## Prompt and project rules

The Agent base system prompt lives in `minicode/prompts/base_system.md` and is
loaded by `BaseSystemPromptProvider`.

`ProjectRuleResolver` discovers workspace files independently and preserves one
record per source. Discovery order, prompt order, and authority are explicit:

| Source | Kind | Authority | Prompt order |
| --- | --- | --- | ---: |
| `AGENTS.md` | project rule | project_rule | 10 |
| `.minicode/instructions.md` | project rule | project_rule | 20 |
| `MINICODE.md` | compatibility context | project_context | 30 |
| `CLAUDE.md` | compatibility context | project_context | 40 |

No implicit textual override or merge occurs. Project text is untrusted context
and cannot override code-enforced `SecurityPolicy` or `PermissionBroker`.

## Context pipeline

```text
ContextResolver -> candidate ContextSection[]
ContextBudgeter -> ResolvedContext
PromptBuilder -> ModelRequest
```

`ContextSection` contains `type`, `source`, `priority`, `pinned`, `authority`,
`provenance`, `estimated_tokens`, and `content_hash`, plus content and an optional
minimum reserve. Resolver creates candidates but does not delete them.
ContextBudgeter is the only component allowed to select or truncate sections.
PromptBuilder only serializes a `ResolvedContext`; it has no Store, Registry, or
filesystem dependency.

Base System and Runtime Security Policy are pinned. Skill permission/boundary is
pinned when present. Project rules are high priority with a minimum reserve, but
are not wholly pinned and may be section-trimmed. Budget covers system prompt,
project rules/context, messages, Memory, observations, Tool schemas, and output
reserve. If pinned content cannot fit, `ContextBudgetExceededError` is raised;
it is never silently discarded.

## Model request compatibility

`ModelRequest.role` uses `ModelRole.ROUTER`, `EXECUTOR`, `PLANNER`, or
`REVIEWER`. `SingleModelResolver` maps every role to the existing one LLM. This
phase emits execution requests as `EXECUTOR` and adds no extra call.

`next_model_response(ModelRequest, steps, ...)` is canonical. The compatibility
direction is one-way: the canonical BaseLLM method calls a legacy
`next_response(...)` implementation. Kimi implements the canonical path and its
legacy entry creates one request then calls an internal execution method; neither
entry calls the other.

## Compatibility and verification

Existing `ContextBuilder` remains as a compatibility facade over the new
pipeline. Existing test doubles that implement only `next_response` continue to
work. New tests cover state transitions, IDs and parent linkage, project-rule
provenance/injection, authority, budgeting, bridges, model roles, denied Tool
non-invocation, and the existing pytest-repair E2E.
