# MiniCode Design Notes

MiniCode is a local AI Coding Agent Runtime prototype. It focuses on the runtime mechanics that are useful to explain in an internship interview: runtime session management, query loop, tool use, skill routing, memory, context compression, security review, and traceability.

## Runtime Session

The runtime layer lives in `minicode/runtime/`. It is the workspace lifecycle boundary that sits between the CLI and the Main Agent.

Responsibilities:

1. resolve and create the workspace runtime directory
2. initialize SQLite, trace logger, tool registry, skill registry, memory store, artifact store, security policy, and collaboration coordinator
3. load project-level instructions from `MINICODE.md`, `CLAUDE.md`, and `.minicode/instructions.md`
4. expose slash commands such as `/summary`, `/fix-pytest`, `/review`, and `/docs`
5. expose safe lifecycle hooks: `session_start`, `before_tool`, `after_tool`, and `run_finish`
6. centralize permission audit writes through `PermissionBroker`
7. provide a compact `runtime_session` state for trace records

This separation keeps `Agent` focused on Query Loop + ToolUse instead of becoming a global service container.

## Runtime Boundaries

The current compatibility extraction does not introduce a second Runtime or
rewrite the Query Loop. A `RuntimeSession` owns one `session_id`; every user turn
creates a `run_id`, every loop iteration creates a `step_id` and
`model_call_id`, and every proposed tool invocation receives its own
`tool_call_id` linked to the proposing model call through `parent_call_id`.

`RunState` enforces `created -> running -> succeeded | failed | cancelled` and
rejects transitions out of terminal states. The context path is deliberately
one-way:

1. `ProjectRuleResolver` discovers project rule/context files and preserves each source.
2. `ContextResolver` creates typed candidate `ContextSection` objects.
3. `ContextBudgeter` performs the only selection and trimming pass.
4. `PromptBuilder` serializes `ResolvedContext` into an executor-role `ModelRequest`.
5. `SingleModelResolver` maps all model roles to the configured LLM in this phase.
6. `ToolExecutor` orchestrates the existing collaboration, risk, approval,
   permission, hook, and registry boundaries without duplicating their policies.
7. `TerminationPolicy` returns a pure decision; `Agent.run` owns state transitions,
   trace writes, quality gates, summaries, and memory writes.

Base-system and runtime-security sections are pinned. Project rules are
high-priority, independently attributed, and receive a minimum reserve rather
than being pinned wholesale. If pinned content exceeds the input budget, context
assembly raises a typed error instead of silently removing security content.

## Query Loop + ToolUse

The core loop lives in `minicode/agent/loop.py`.

Flow:

1. receive a user task from the Typer CLI
2. create a `RuntimeSession`
3. resolve slash commands when the task starts with `/`
4. build a compact Skill catalog containing `name`, scenario, and permission
5. let configured Kimi select a Skill through a private non-streaming request;
   use lexical routing directly offline or only as fallback when selection is unavailable
6. load one complete active Skill definition after a valid selection
7. retrieve relevant memories by keyword only when a Skill is selected
8. create a centralized collaboration plan from the active Skill's Tool ceiling
9. build context from the compact catalog, active Skill, project instructions,
   memory, collaboration plan, and prior observations
10. ask the configured `BaseLLM` implementation for either a tool call or final answer
11. review whether the tool is allowed in the current collaboration stage
12. review the concrete tool arguments through PermissionBroker and the security layer
13. emit hook events around allowed tool execution
14. execute approved tools through the registry
15. analyze failed pytest output when applicable
16. compress large observations and store raw output as artifacts
17. evaluate quality gates and record trace events
18. on success, extract long-term memory

The default and repair demo deliberately use `RuleBasedLLM`, preserving deterministic
offline execution. Workspaces can opt into `KimiAdapter`; `LLMSettings` safely reads
the gitignored `.env.local`, the provider factory selects the adapter, and
`FallbackLLM` can return to RuleBasedLLM on a sanitized provider failure.

## LLM Provider Boundary

The provider layer lives in `minicode/llm/`:

- `config.py`: safe environment and `.env.local` parsing with `SecretStr`
- `kimi.py`: OpenAI function-schema conversion, HTTP transport, bounded retry,
  response parsing, and secret redaction
- `factory.py`: provider selection and optional RuleBasedLLM fallback
- `fake.py`: deterministic offline planner and bounded pytest recipe

Before normal ToolUse, `KimiAdapter.select_skill()` performs a separate
non-streaming control-plane request. Its input contains only the task and compact
Skill catalog, and its output must be strict JSON with one registered name or
`null`. It receives no Runtime Tool schema and emits no public text. Transport
unavailability permits lexical fallback; valid `null` does not. Unknown names,
malformed structures, multiple choices, or ToolCalls fail closed to no Skill.

During the Query Loop Kimi only proposes Runtime `ToolCall` objects from the
currently supplied schemas. Explicit truncated or filtered finish reasons fail
closed. The Registry then performs strict Pydantic normalization before the
canonical ToolCall reaches Collaboration, PermissionBroker, RiskClassifier,
SecurityPolicy, and execution. The adapter ignores `reasoning_content`; only a
complete final answer or canonical selected Tool and provider metadata enter trace.

## Tool Registry

Tools are registered in `minicode/tools/registry.py`. Each tool defines a Pydantic argument schema and returns a structured `ToolResult`.

Current tools:

- `list_files`
- `read_file`
- `grep_code`
- `run_command`
- `run_tests`
- `git_diff`
- `apply_patch`

Before execution, `PermissionBroker` asks `ToolRegistry.review()` to invoke the
risk classifier, then writes the permission event to SQLite and JSONL trace.
`ToolRegistry.execute()` repeats the review as defense in depth and exposes no
trusted-caller bypass. This keeps audit decisions centralized without making final
execution depend on a forgeable boolean.

## Progressive Skill Discovery

Skills use a flat Registry of Claude-style packages. On first use, MiniCode
materializes each built-in under `.minicode/skills/<name>/`:

- `repo_summary`
- `fix_pytest`
- `code_review`
- `write_doc`
- `safe_shell`

Each package contains required `SKILL.md` (YAML frontmatter plus Markdown body)
and may contain `scripts/`, `references/`, and `assets/`. JSON and simplified
YAML files remain legacy-compatible. This is a flat Registry rather than a Skill
Tree: package directories are peers and do not introduce hierarchical routing.

Built-in synchronization runs once when a Registry instance initializes.
Thereafter, `SkillRegistry.list_metadata()` reads only frontmatter and reroutes
do not re-hash every bundled resource.
`SkillRegistry.load_definition(name)` loads only the selected body and records
package-relative resource paths. It does not read reference/asset contents or
execute scripts. `SkillRegistry.compact_catalog()` projects metadata into exactly
three discovery fields:

```text
name + scenario(intent) + permission
```

`ProgressiveSkillDiscovery` distinguishes five auditable route sources:

- `model`: Kimi selected a registered name;
- `model_no_match`: Kimi explicitly returned `null`;
- `model_invalid`: Kimi returned an unknown or malformed selection;
- `lexical`: offline `RuleBasedLLM` used deterministic recall/rerank directly;
- `lexical_fallback`: model selection was unavailable or a legacy adapter did
  not implement the selection protocol.

After `model` or lexical selection, the typed context pipeline keeps the compact
catalog but expands only the active Skill's metadata, Markdown instructions,
resource base, and `scripts/references/assets` inventory. The body has
`SKILL_POLICY` authority but is non-pinned and budgeted; permission/boundary are
pinned separately. With no selected Skill, the Query Loop has no callable
Tools, Collaboration tasks, retrieved procedural Memory, or Memory writes; Kimi
can still produce an ordinary final answer.

The lexical router still performs coarse recall from name, tags, intent, and
examples followed by weighted rerank. It remains the offline fallback and powers
the deterministic `minicode skills route` diagnostic command; it is no longer the
primary route when Kimi selection succeeds.

Model selection is not authorization. The active Skill's declared Tool names are
an authorization ceiling: effective tools are `declared ∩ registered`, staged
collaboration can only narrow that set, and concrete arguments still pass the
permission and security chain. `skill_discovery`, `skill_selected`, and
`skill_tool_authorization` make these decisions separately auditable.

### Bounded dynamic rerouting

The Query Loop permits at most one reroute attempt after the deterministic
no-progress guard observes three equivalent successful read-only results. For
`list_files`, the guard additionally compares normalized workspace paths and the
accumulated returned file set, so option changes without newly discovered files
remain no-progress. A pure `SkillReroutePolicy` rejects rerouting after
permission/collaboration denial, without an active Skill, without a remaining
step, or after the one-attempt budget is consumed. The new discovery excludes all
attempted Skills. A valid different Skill rebuilds its Tool ceiling,
collaboration plan, and Memory query; prior Steps remain as observations.
Rejection preserves the original `no_progress_unchanged_observation` failure.

Model-backed initial routing and rerouting receive independent router
`model_call_id` values. Offline lexical routing allocates no model-call identity.
Trace distinguishes `skill_reroute_requested`, `skill_reroute_selected`, and
`skill_reroute_rejected`.

### Generated built-in synchronization

`.minicode/builtin-skills-lock.json` stores the last aggregate package hash for
each built-in Skill. An unchanged generated package can be refreshed when the
bundled definition changes; a workspace-modified package/file is preserved.
Hash-confirmed generated JSON built-ins migrate to packages. Package hashing is
binary-safe, and resource/root symlinks fail closed. A narrow legacy migration
also repairs the historical `fix_pytest` definition that omitted `grep_code`.
If a same-name package already exists, flat migration preserves both inputs and
does not write into or through that package.

`allowed-tools` remains a ceiling only. Bundled scripts cannot auto-run.
`read_skill_resource` resolves only an exact inventory entry from the immutable
active Skill carried by `ToolExecutionRequest` into `ToolContext`; the model
cannot supply a Skill name. Resolution rechecks containment, symlinks, sensitive
paths, size, UTF-8/binary behavior, then returns a normal Tool Observation after
Collaboration, Permission, Risk, and execution-time review.
`disable-model-invocation: true` removes a package from automatic model/lexical
discovery. `/skill <name> [task]` selects an explicit user-invocable Skill with
`route_source=manual`; it skips discovery only. `user-invocable: false` rejects
the request, while all normal Tool, Context, Trace, verification, and Memory
semantics remain active.

## Slash Commands and Project Instructions

`minicode/runtime/commands.py` implements a small command registry:

- `/summary` -> `summarize this repo`
- `/fix-pytest` -> `fix failing pytest`
- `/review` -> `review current changes`
- `/docs` -> `write documentation suggestions`
- `/safe-shell` -> `run safe shell command ...`

Commands do not bypass the agent. They are translated into normal tasks and then go through the same skill router, permission review, trace logger, memory retrieval, and context compression path.

`minicode/runtime/config.py` loads project instructions from:

- `MINICODE.md`
- `CLAUDE.md`
- `.minicode/instructions.md`

The loaded text is discovered by the project-rule resolver and represented as
typed sections by `ContextResolver`. `ContextBuilder` remains a legacy
serialization and compatibility helper for older text-oriented paths; it is
not the primary Context authority and does not make budget decisions.

## Lifecycle Hooks

`minicode/runtime/hooks.py` defines safe hook points:

- `session_start`
- `before_tool`
- `after_tool`
- `run_finish`

The MVP can load hook metadata from `.minicode/hooks.json` and record matching hook events in trace. It does not execute arbitrary shell scripts, which keeps the extension point compatible with the security model.

## Centralized Collaboration Coordinator

The collaboration layer lives in `minicode/collaboration/`.

It is not a fully autonomous multi-agent framework. Instead, it is a controlled coordination prototype:

- the main agent remains the only executor
- the coordinator maps selected skills to role-like stages
- each stage lists allowed tools and approval requirements
- workspace writes are marked as approval-required
- the plan is inserted into context and recorded in trace
- every tool call receives a `collaboration_stage_reviewed` decision before it
  can reach PermissionBroker
- fix_pytest evaluates four machine-readable completion gates and records them
  in `collaboration_quality_gates`

For `fix_pytest`, the enforced gates require an initial failing pytest result,
a successful preview before workspace write, explicit approval for write, and
a passing final pytest result. The main agent is still the only executor; this
is centralized stage enforcement, not distributed or concurrent agents.

## Memory System

The Memory System is intentionally SQLite + keyword search.

Memory schema:

```text
id, memory_type, title, content, tags, source_trace_id,
confidence, created_at, updated_at
```

Write rule:

- only successful runs write long-term memory
- failed runs keep trace only
- `--no-memory` disables memory writes

`MemoryExtractor` summarizes successful runs into reusable procedural knowledge:

- task type
- ordered unique tool procedure
- structured pytest error types from FailureReport
- verification commands

It deliberately does not copy the task body, final answer, raw error lines,
source paths, line numbers, diffs, or code snippets. Code facts can change and
must be read from the current workspace. This is memory hygiene for the SQLite
prototype, not a claim that MiniCode implements a three-temperature or
self-healing memory architecture.

After Skill discovery, the agent searches memories by task keywords only when a
Skill was selected, then injects matching memories into context. No-Skill
conversation skips retrieval and writes no procedural Memory. This gives
cross-task reuse without adding vector search complexity.

## Artifact-Based Context Compression

Large outputs should not be pasted fully into the agent prompt. MiniCode compresses large observations from:

- `read_file`
- `grep_code`
- `run_command`
- `run_tests`

Policy:

- up to 4000 characters: keep inline
- over 4000 characters: write raw output to `.minicode/artifacts/`
- context receives a compressed observation with artifact id, summary, key lines, and head/tail excerpts

SQLite stores artifact metadata:

```text
id, type, path, summary, created_at, metadata
```

Trace records both:

- `raw_output_artifact_id`
- `compressed_observation`

The primary runtime path resolves typed sections, applies the single
`ContextBudgeter` selection pass, and serializes through `PromptBuilder`.
`ContextBuilder` may still apply its legacy text-oriented multi-turn budget
for compatibility callers and final-answer summaries. It is not consulted by
the primary prompt assembly path. Selected observations are restored to
chronological order; dropped step indexes and the final context size are
recorded in `context_built` trace events. This prevents a simple head slice
from discarding the most recent tool result.

This is a bounded two-layer design, not a claim that MiniCode implements a
production five-level compaction or API prompt cache.

## Security Policy

Security is split into two layers:

1. `SecurityPolicy`: concrete path and command validation
2. `RiskClassifier`: permission classification and suggested action

Skill discovery sits before these layers but cannot bypass them. A selected name
only loads a registered definition; it never creates a ToolCall or grants Tool
authority.

Each `BaseTool` also declares immutable `ToolMetadata`. Defaults are
fail-closed (`DANGEROUS`, `BLOCKED`, not read-only, not concurrency-safe, and
approval required). The seven built-in tools explicitly opt into one of four
active profiles: workspace read, test command, shell command, or patch.
`ToolRegistry` passes the registered instance metadata to the centralized
classifier, so unknown tool names can be reviewed when they have a valid
declaration while undeclared tools stay blocked.

`is_concurrency_safe` is metadata only in this version. MiniCode still executes
one tool per query-loop step and does not claim concurrent orchestration. When an
OpenAI-compatible stream contains multiple indexed ToolCall proposals, the
provider adapter selects index `0`, records only how many additional calls were
ignored, and never sends those additional calls to collaboration or permission
review. They are not queued; the model may propose later work in a subsequent
query-loop step after observing the selected call's result.

Permission levels:

```text
READ_ONLY
WORKSPACE_WRITE
COMMAND_SAFE
DANGEROUS
```

Blocked examples:

- reading `.env`, `.ssh`, `id_rsa`, secrets, tokens, credentials
- path traversal outside workspace
- `rm -rf`
- `sudo`
- `chmod 777`
- `curl | sh`
- `wget | sh`
- `mkfs`
- `dd`
- external symlink targets and external pytest argument paths
- explicit shell interpreters, interpreter `-c`, and unknown executables
- generic shell file readers (`cat`, `grep`, `rg`, `head`, `tail`, `wc`, `ls`);
  file observation goes through workspace-scoped typed Tools
- Git through `run_command`; diff inspection uses the fixed `git_diff` Tool so Git
  option/revision/pathspec syntax cannot bypass command policy
- complex Shell writes (`cp`, `mv`, `tee`, `pip`); only option-free, workspace-scoped
  `touch` and `mkdir` may reach `WORKSPACE_WRITE` approval
- Git diff external helpers and sensitive tracked paths; `git_diff` uses
  NUL-delimited `ls-files`, filters with `SecurityPolicy`, rejects paths bound to
  any explicit filter attribute via `check-attr --all`, ignores submodule
  recursion, and disables ext-diff, textconv, fsmonitor, and pathspec magic before
  reading diff bodies

Workspace writes require `--yes`. Dangerous actions are refused by default and never reach subprocess execution.

Normal Skill runs also fail when their final Tool observation is unsuccessful.
Repeated identical read failures stop through the no-progress guard, and both
cancelled runs and ordinary post-write exceptions remove Memory created by the
current run. These are Runtime completion contracts, not model judgments.

Each review creates a `permission_events` row in SQLite and a trace event. This makes safety decisions auditable.

## Pytest Repair Demo

The `fix_pytest` demo is deterministic:

1. run pytest
2. compress failing output
3. inspect `buggy_math/calculator.py`
4. preview patch
5. apply patch if `--yes`
6. show diff
7. rerun pytest
8. write trace, artifact, memory, and permission events

This is not general autonomous repair. It is a clear, bounded demo of a coding-agent runtime loop.
