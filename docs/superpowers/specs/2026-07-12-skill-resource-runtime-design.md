# Skill Resource Runtime Design

## Status

Proposed Phase 4.1 design. This phase completes the runtime side of the existing
Claude-style Skill packages without adding MCP, Embedding, a Skill Tree, async
execution, or a second Agent Loop.

## Goal

Allow the active Skill to load one declared bundled resource on demand and allow
a user to invoke a user-invocable Skill explicitly. Both paths must preserve the
existing Collaboration, Risk, Permission, SecurityPolicy, ToolRegistry, Context
Budget, Trace, and success semantics.

The package format remains:

```text
.minicode/skills/<name>/
├── SKILL.md
├── scripts/
├── references/
└── assets/
```

## Non-goals

- No automatic script execution.
- No arbitrary package filesystem browsing.
- No direct binary asset injection into the model prompt.
- No MCP Client or Server.
- No new provider or additional model call.
- No dynamic Skill Tree, Embedding, or vector database.
- No broad Agent Loop rewrite.

## Chosen approach

Add a typed `SkillResourceResolver`, one local `read_skill_resource` Tool, and
an explicit `/skill <name> [task]` invocation form. The Tool receives the active
Skill through execution-scoped `ToolContext`; the model does not provide or
choose the Skill name in Tool arguments.

This is preferred over reusing `read_file` directly because `read_file` cannot
prove that the requested path belongs to the current active Skill inventory. It
is preferred over a mutable per-run Tool instance because RuntimeSession may
execute multiple turns and Tool capabilities must not leak between runs.

## Resource model

Add a typed resource result with at least:

- `skill_name`
- `resource_type`: `script`, `reference`, or `asset`
- `relative_path`: package-relative inventory path
- `workspace_path`: workspace-relative resolved path
- `size_bytes`
- `content_hash`
- `text_content` when the resource is approved text
- `binary` flag

`SkillResourceResolver.resolve(active_skill, relative_path)` performs selection
and validation only. `read_text(...)` performs the bounded read. Neither method
calls the model, ToolRegistry, Trace, or Memory.

## Resolution rules

A request is valid only when all conditions hold:

1. an active `SkillDefinition` exists;
2. it is a package Skill with `resource_base`;
3. the requested path is relative and normalized;
4. it exactly matches one entry in the active Skill's scripts, references, or
   assets inventory;
5. the package root, every parent component, and the resource are regular,
   non-symlink workspace paths;
6. the final resolved path remains under both the workspace and active package;
7. the path is not sensitive under the existing `SecurityPolicy`;
8. the file is within the configured size limit.

Absolute paths, `..`, empty paths, alternate Skill paths, unlisted files,
directories, FIFO/device files, and symlinks fail closed.

## Text and binary handling

`references/` and `scripts/` are treated as bounded UTF-8 text. Invalid bytes are
reported as a typed Tool error rather than silently replaced. Text assets may be
returned when they decode as UTF-8. Binary assets return metadata and a clear
`binary_resource_not_prompt_readable` result; raw bytes are never placed in an
Observation or ModelRequest.

The initial limit is 50,000 bytes, matching the existing `read_file` ceiling.
The Tool accepts a smaller `max_chars` value and marks truncation explicitly.

Reading a script is not executing it. The implementation must not import,
evaluate, chmod, spawn, or pass script content to a shell.

## Tool integration

Register `read_skill_resource` as a read-only local Tool with strict Pydantic
arguments:

```text
path: str
max_chars: int = 8000, range 1..50000
```

The Tool is visible only when the active Skill declares it in `allowed-tools`.
Built-ins that reference bundled resources may add it to their Tool ceiling.
Effective visibility remains:

```text
Skill allowed-tools ∩ registered tools ∩ current collaboration stage
```

The invocation still passes:

```text
ToolExecutor
→ Collaboration review
→ RiskClassifier
→ PermissionBroker
→ ToolRegistry execution-time review
→ BaseTool.invoke
```

`ToolExecutionRequest` carries the active Skill definition. `ToolExecutor`
passes it to `ToolRegistry.execute`, which constructs an immutable `ToolContext`
containing workspace, SecurityPolicy, and active Skill. No Tool is invoked before
authorization, and the active Skill does not become a trusted-caller flag.

## Observation and context

A successful text read returns a normal `ToolResult`. The existing context
compressor may offload a large result to an artifact, and the resulting
`AgentStep` becomes an Observation for the next model call. Resource content is
not added to Base System, project rules, Skill instructions, or the compact
catalog.

The Tool result data records resource type, paths, size, hash, and truncation.
The Agent records a `skill_resource_loaded` event after a successful read, using
the existing run/step/model/tool call identities. Failed resolution remains a
normal failed Tool observation and cannot be written as successful long-term
Memory.

## Manual Skill invocation

Add explicit syntax:

```text
/skill <registered-name> [task text]
```

Examples:

```text
/skill code_review review the current diff
/skill fix_pytest focus on discount tests
```

The parser returns a typed manual-invocation request before normal discovery.
The Runtime then:

1. validates that the Skill exists;
2. loads its full definition;
3. requires `user_invocable=true`;
4. uses the remaining text as the task, or the Skill scenario when omitted;
5. records `route_source=manual`;
6. skips only the model/lexical Skill selection step;
7. continues through normal Tool ceiling, Memory retrieval, Collaboration,
   Context, Agent Loop, Permission, verification, Trace, and success handling.

`disable-model-invocation=true` does not block explicit manual invocation.
`user-invocable=false` does. Unknown names and malformed `/skill` input fail
closed with a user-facing validation error and do not start Tool execution.

Existing built-in slash commands remain compatible and continue to translate to
natural-language tasks. This phase does not add implicit `/<skill-name>` aliases,
which would create naming conflicts with the existing command registry.

## Component boundaries

### `SkillResourceResolver`

- Owns inventory membership and path validation.
- Depends on workspace and `SecurityPolicy`.
- Does not own Tool authorization, Trace, Context, or Memory.

### `ReadSkillResourceTool`

- Converts strict Tool arguments into one resolver call.
- Returns a typed `ToolResult`.
- Does not execute scripts or mutate files.

### `ToolContext`

- Gains optional execution-scoped `active_skill`.
- Remains immutable.
- Does not perform routing.

### Manual invocation parser

- Parses `/skill` syntax and validates invocation metadata.
- Does not construct collaboration plans or execute Tools.

### `Agent.run`

- Selects either manual activation or existing progressive discovery.
- Reuses the existing activation helper and Agent Loop.
- Supplies the active Skill to each `ToolExecutionRequest`.

## Compatibility

- Normal natural-language tasks preserve current model-first/no-match/lexical
  fallback behavior.
- Legacy JSON/YAML Skills still load, but have no package resource inventory.
- Existing slash commands and CLI output remain unchanged.
- Existing providers, dynamic rerouting, pytest repair, Context Budget,
  Permission, Trace, and Memory semantics remain unchanged.
- No selected Skill still means no callable Tools or Memory retrieval/write.

## Tests

Add tests before implementation for:

- exact declared reference read;
- active Skill isolation and cross-Skill denial;
- absolute path, traversal, unlisted file, directory, and symlink denial;
- invalid UTF-8 and binary asset behavior;
- size limit and truncation;
- `read_skill_resource` absent unless declared by the active Skill;
- denied Tool path never reaches resource file reading;
- successful result becomes an Observation and records resource provenance;
- `/skill` valid invocation, missing name, unknown name, and argument handling;
- `disable-model-invocation=true` remains manually invocable;
- `user-invocable=false` rejects manual invocation;
- manual invocation still passes Collaboration and Permission review;
- dynamic rerouting cannot retain a prior Skill's resource capability;
- existing pytest repair E2E and full suite remain green.

## Acceptance criteria

- A model can read one declared resource from only the active Skill.
- No resource read bypasses ToolExecutor or the execution-time review.
- No bundled script executes automatically.
- Binary content never enters model context.
- Manual invocation bypasses routing only, never authorization.
- Existing CLI behavior and all current tests remain compatible.
- `python -m pytest -q` passes with all new tests.
- README, design, audit, and interview documentation describe the implemented
  behavior without claiming MCP or arbitrary script execution.

## Deferred interfaces

The resource result/provenance types may later be reused by an MCP Resource
adapter, but Phase 4.1 exposes no MCP protocol surface. A future controlled
script runner must be a separate Tool with its own metadata, approval, command
validation, timeout, and sandbox policy; it must not be added to the resource
reader.
