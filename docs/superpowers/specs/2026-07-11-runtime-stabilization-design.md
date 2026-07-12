# MiniCode Runtime Stabilization Design

## Status

Approved on 2026-07-11 by the user's request to perform one stabilization pass
after reviewing the proposed conformance-first direction.

## Problem

MiniCode's core topology is sound, but deterministic `RuleBasedLLM` behavior hid
several boundary assumptions. A real provider can return schema-coercible Tool
arguments, truncated output, repeated failures, or calls that disagree with Skill
metadata. The current Runtime can then classify different arguments from the ones
eventually executed, expose tools not declared by a custom Skill, or mark an
ordinary task successful after its final Tool failed.

This pass freezes feature growth and turns the provider, authorization, workspace,
and run-lifecycle boundaries into executable contracts.

## Considered Approaches

### 1. Continue reactive fixes

Patch each live Kimi failure independently. This is the smallest immediate change,
but it preserves hidden cross-layer assumptions and makes the next provider likely
to rediscover the same failures. Rejected.

### 2. Conformance-first hardening

Keep the existing Session, Query Loop, Tool Registry, Skill Router, Collaboration,
Permission, Trace, and Memory components. Add strict normalization at boundaries,
negative tests for adversarial inputs, and small fixes where a test demonstrates a
real violation. Selected because it improves reliability without a large refactor.

### 3. Replace the loop and stream parser with new state-machine subsystems

This could produce cleaner abstractions, but it would be a large refactor with high
regression risk and is unnecessary for the intern-level prototype. Deferred.

## Binding Invariants

### Provider outcome

- Explicit `finish_reason=length`, `content_filter`, or another incompatible value
  is never accepted as a successful final answer or ToolCall.
- If public stream text has already been emitted, an incompatible finish reason is
  a partial-stream failure and cannot trigger fallback text.
- Kimi remains the only real provider in this pass; there is no SDK or new API.

### Tool-call normalization and execution

The execution path becomes:

```text
LLM ToolCall
-> strict registered Tool schema validation
-> canonical ToolCall
-> Collaboration stage review
-> PermissionBroker review and audit
-> Registry defense-in-depth review
-> BaseTool execution
```

- Collaboration, RiskClassifier, and BaseTool must observe the same canonical
  arguments.
- Schema coercions such as `dry_run="false"` are rejected before Collaboration.
- Invalid or unknown calls fail the run safely and never write long-term Memory.
- `ToolRegistry.execute()` has no caller-controlled `reviewed=True` bypass.
- A stage advances and `before_tool` fires only after both Collaboration and
  Permission reviews allow the call.

### Skill authorization

- Effective Skill tools are `SkillDefinition.tools ∩ registered tool names`.
- A custom or unknown Skill never receives the hard-coded `repo_summary` tool set.
- Specialized built-in plans may further restrict effective tools by stage, never
  add tools not declared by the selected Skill.
- Trace records declared, authorized, and unavailable tool names without arguments.

### Workspace boundary

- Files discovered through traversal are revalidated after symlink resolution.
- `run_tests` rejects pytest argument paths or path-valued options that escape the
  workspace.
- `run_command` rejects explicit shell interpreters, interpreter `-c` execution,
  unknown executables, generic file/Git commands, and complex writes by default.
  Existing safe version/pytest commands plus option-free `touch`/`mkdir` remain
  supported; review and execution resolve every relative target from the same cwd.
- `git_diff` preflights tracked paths with `ls-files` plus `check-attr`, omits
  sensitive and explicit-filter paths, and disables ext-diff, textconv, fsmonitor,
  submodule recursion, and pathspec magic before reading diff bodies.

This is defense in depth, not a claim of OS-level sandboxing.

### Query-loop completion

- A final unrecovered `ToolResult(ok=False)` makes a normal Skill run fail with
  `tool_execution_failed`.
- A later successful Tool observation may recover an earlier Tool failure.
- Identical repeated read-only failures trigger the no-progress guard instead of
  consuming the full step budget.
- Any ordinary exception after Memory insertion removes the newly written Memory
  before the run is recorded as failed.
- Failed, denied, cancelled, truncated, invalid, and no-progress runs write Trace
  only and never retain long-term Memory.

## Testing Strategy

All behavior changes use RED-GREEN TDD and run the complete suite after each test
batch and implementation batch. The stabilization matrix covers:

1. string boolean patch arguments cannot bypass approval;
2. Registry execution cannot skip final review;
3. custom Skill callable tools are a subset of declared and registered tools;
4. denied permission does not advance a collaboration stage;
5. grep/list traversal cannot read an external symlink target;
6. pytest external paths and shell `-c` commands are rejected;
7. final Tool failure produces a failed run and no Memory;
8. repeated identical read failure stops early;
9. post-Memory ordinary exceptions roll Memory back;
10. Kimi `length`/`content_filter` finishes fail closed in JSON and SSE modes.

The final gate is `python -m pytest -q`, followed by offline CLI smoke tests. A
single real Kimi smoke is allowed only after the deterministic suite passes.

## Out of Scope

- OpenAI, Claude, Ollama, MCP, vector databases, parallel Tool execution;
- a generic SSE framework or large Query Loop rewrite;
- retry backoff/account billing policy changes;
- semantic fact-checking of arbitrary natural-language final answers;
- claims of production sandboxing or Claude Code replacement.

## Repository Constraint

Most source files in the current checkout are untracked relative to the two-commit
Git history. Creating a worktree or staging a broad commit would omit or absorb
user-owned state. This pass therefore works in place, does not stage or commit, and
does not touch generated files, `.minicode/`, caches, build output, or environments.
