# MiniCode Lightweight Conversation Design

## Goal

Keep ordinary interactive conversation out of the audited agent runtime while
preserving the full trace, checkpoint, permission, and recovery path for every
workspace or tool-capable task.

## Classification

Interactive input is classified before `Agent.run()` as one of two intents:

- `conversation`: ordinary chat that needs no workspace evidence or tools.
- `workspace_task`: any request that may need a Skill, workspace context, a
  tool, permissions, artifacts, memory, checkpoints, or recovery evidence.

When an external model is configured, classification uses a dedicated
structured model call. The response must be exactly one supported intent.
Malformed, unavailable, or ambiguous classification fails closed to
`workspace_task`.

The deterministic offline provider may use the existing conservative lexical
classifier. It must also default unknown input to `workspace_task`.

## Execution Paths

For `conversation`, the interactive shell sends a no-tool model request with
the bounded in-process conversation history. This path does not create an
`AgentRun`, runtime lease, checkpoint, SQLite run record, memory, artifact, or
JSONL trace. The shell prints only the answer and does not print `Trace:`.

For `workspace_task`, the shell calls the existing `Agent.run()` unchanged.
All current Skill routing, tool authorization, trace, checkpoint, recovery,
memory, and terminal-state contracts remain authoritative.

The non-interactive `minicode run` command remains an audited Agent entrypoint.
This change applies only to the interactive shell because explicit `run`
invocation represents a requested runtime execution.

## Interfaces

`BaseLLM` exposes a small intent-classification protocol. External adapters
implement it with a private structured request that has no tools and a bounded
output. `FallbackLLM` delegates classification to its primary provider and
fails closed when classification is unavailable.

The interactive shell receives a conversation responder from the existing
session/agent rather than constructing a second provider. The responder uses
the same configured model and redaction rules but bypasses runtime persistence.

## Error Handling

- Invalid or unavailable intent output routes to `Agent.run()`.
- A conversation response failure is reported as an interactive error and does
  not create a partial runtime record.
- A partial streamed conversation response follows the existing streaming
  error behavior and is never silently retried through tools.
- No provider secret or raw provider error is printed.

## Testing

Tests must prove that:

- `wtf`, `在干嘛`, and `你是什么模型` can be model-classified as conversation.
- Conversation turns do not call `Agent.run()`, create trace/checkpoint/run
  records, or print `Trace:`.
- Workspace requests still call `Agent.run()` and retain trace output.
- Invalid, unavailable, and ambiguous classification fail closed to the full
  audited runtime.
- Conversation history remains bounded and is passed to the no-tool response.
- Existing deterministic Eval and runtime safety tests remain unchanged.
