# MiniCode Workspace Stabilization Design

Date: 2026-08-13

## Status

Approved design for a narrow stabilization pass over the current uncommitted
Claude-provider and Skill-routing experiment.

## Goal

Restore a reproducible, secret-safe MiniCode workspace without discarding the
current experiment. The change must preserve the committed runtime contracts,
keep ordinary pytest runs offline, repair deterministic file-task completion,
and expose Claude only at the level currently supported by the implementation.

## Scope

This slice includes:

- removal of hard-coded Claude credentials from local scripts and tests;
- explicit opt-in gating for tests that call a live provider;
- pytest marker registration for live-provider and stress test categories;
- compatibility between built-in Skill data and `SkillDefinition`;
- deterministic completion for simple list/read file tasks through read-only
  workspace tools;
- truthful Safe Shell security descriptions;
- non-streaming Claude execution and a bounded interactive fallback that emits
  the completed text once rather than entering the unimplemented SSE parser;
- focused documentation and configuration examples for the supported boundary.

This slice excludes:

- a full Claude SSE implementation;
- real-provider calls during implementation or verification;
- Context, Artifact, or Memory P1-P3 quality remediation;
- new database schemas, recovery behavior, permission semantics, or execution
  sandbox guarantees;
- deletion or wholesale replacement of the user's existing experimental files;
- commits containing unrelated existing workspace changes.

## Design Decisions

### 1. Credentials and live-provider tests

Production and test code will obtain Claude configuration from the existing
`MINICODE_LLM_*` environment variables. No source, test, shell script, report,
or example may contain a real provider credential.

Tests that can make a network request require both valid environment
configuration and the explicit opt-in flag:

```text
MINICODE_RUN_LIVE_PROVIDER_TESTS=true
```

Without that flag, ordinary `pytest` collection skips the live-provider tests
before constructing a network client. Unit tests for Claude use injected
transports and placeholder secrets. Custom pytest markers are registered so
the default suite has no unknown-marker warnings.

This repository change cannot revoke an already exposed credential. The
credential owner must rotate or revoke it outside MiniCode; the implementation
will only remove repository copies and prevent recurrence.

### 2. Skill representation

`SkillDefinition.instructions` remains the canonical loaded Skill body.
Built-in package content remains in `BUILTIN_INSTRUCTIONS`; `BUILTIN_SKILLS`
continues to contain only fields accepted by `SkillDefinition` and the package
serializer.

The Claude selection request continues to consume the compact catalog contract:
`name`, `scenario`, and `permission`. It must not inject every Skill body into
the private selection request because that would contradict the existing
progressive-disclosure boundary.

Legacy JSON/YAML Skills, customized flat built-ins, package migration, and
symlink failure behavior must continue to pass their existing tests.

### 3. Simple file-task routing

Simple file inspection is not a shell-execution intent. Deterministic routing
must preserve least privilege:

- `list files`, recursive listing, and listing under a workspace path use a
  Skill that exposes `list_files`;
- `read`, `show`, or `cat` followed by a workspace-relative filename uses a
  Skill that exposes `list_files` and `read_file`;
- `safe_shell` is selected only when the user explicitly asks to execute a
  command or uses its explicit invocation form.

The end-to-end success contract is stronger than Skill selection: a successful
simple file task must contain the requested file evidence and at least one
relevant Tool result. A final answer such as `No safe shell command was
provided.` with zero Tool steps is a failed task, even if the runtime currently
marks it successful.

The implementation should remove duplicated, task-specific threshold logic
where the existing lexical scorer and precise intent metadata can express the
same routing result. No new general-purpose shell parser is introduced.

### 4. Claude provider boundary

Claude remains an OpenAI-compatible adapter using the same provider factory and
fallback wrapper as Kimi. This slice supports non-streaming responses and one
ToolCall per Agent step.

When the runtime supplies a text-delta callback, the adapter performs a
non-streaming request, parses the complete response, and invokes the callback
once only when the result contains public final text. ToolCall responses do not
emit text. This provides truthful interactive compatibility without claiming
token streaming or entering the unimplemented SSE parser.

Provider errors remain redacted and follow the existing fallback rules. Tests
must inject deterministic transports; no test will validate live Claude quality,
latency, authentication, or model effectiveness in the default suite.

### 5. Security wording

Skill instructions may describe policy checks, approval, and workspace-local
working directories, but cannot claim network denial or host-filesystem
isolation. The authoritative boundary remains the execution backend's reported
capabilities: process hardening with inherited network and host filesystem
access where OS isolation is unavailable.

README and example configuration will describe Claude as optional,
OpenAI-compatible, and non-streaming. They will preserve the existing statement
that MiniCode is a prototype rather than a production sandbox or broad provider
platform.

## Error Handling

- Missing live-provider opt-in or configuration produces a pytest skip, not a
  network failure.
- Unknown Claude response shapes, unknown Tool names, malformed JSON arguments,
  and multiple ToolCalls continue to fail closed through adapter errors.
- A streaming callback does not enable SSE; it receives at most one completed
  text value.
- Skill schema mismatches fail in focused unit tests before built-in packages
  are written into a workspace.
- File-task routing tests assert final evidence, preventing selection-only tests
  from masking task-completion regressions.

## Verification Strategy

Implementation follows test-driven development:

1. add or tighten one focused test for each missing contract and observe the
   expected failure;
2. make the smallest production change required for that test;
3. run the focused Skill, routing, Claude adapter, configuration, and Agent
   tests;
4. run all tracked tests with bytecode and pytest cache disabled;
5. run the intended new offline tests with live-provider tests skipped;
6. scan tracked and untracked source/config/document files for provider
   credential patterns while printing only file, line, and category;
7. run `git diff --check`, inspect the explicit changed-path list, and confirm
   unrelated pre-existing files remain unstaged and unchanged.

Passing deterministic and offline tests establishes contract behavior only. It
does not establish live-provider quality or improve the existing Context/Memory
`FAILED_BASELINE` status.

## Acceptance Criteria

- No hard-coded real provider credential remains in the audited workspace
  source, tests, scripts, examples, or reports.
- A default offline pytest run cannot call the live Claude endpoint.
- Pytest emits no unknown-marker warnings for the introduced test categories.
- Existing Skill registry and migration tests pass.
- `list files` and `read example.py` complete through read-only tools and return
  requested evidence.
- Safe Shell documentation makes no unsupported network-isolation claim.
- Claude non-streaming text and ToolCall parsing pass injected-transport tests.
- Interactive callback mode returns complete text once and does not call SSE.
- The tracked full suite and intended new offline suite pass.
- No real-provider request is made during verification.
- No unrelated workspace change is staged or committed.

## Rollback

The stabilization changes will be grouped by explicit paths and narrow commits.
Rollback can revert credential/test isolation, Skill/routing behavior, and
Claude/docs changes independently. No persistent data migration is involved.
