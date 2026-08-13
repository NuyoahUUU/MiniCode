# MiniCode

MiniCode is a lightweight local AI Coding Agent Runtime prototype. It is designed for portfolio, resume, and interview demonstration: small enough to explain, complete enough to run, and offline by default.

MiniCode is **not** a Claude Code replacement. It is an intern-level engineering prototype that demonstrates the core runtime loop behind a coding agent:

```text
task -> compact Skill discovery -> active Skill expansion -> memory retrieval
-> tool use -> observation compression -> permission review -> verification
-> trace + successful-run memory
```

MiniCode keeps deterministic `RuleBasedLLM` as its offline default and pytest-demo
planner. A workspace can optionally enable Kimi Code or an explicitly configured
OpenAI-compatible Claude endpoint. Provider failures can fall back to
`RuleBasedLLM` without bypassing Runtime security, tool review, quality gates,
or trace recording. Claude currently supports complete non-streaming responses
and one ToolCall per Query Loop step; it does not implement SSE.

## Core Capabilities

- Typer CLI: `python -m minicode ...` and `minicode ...`
- Runtime Session layer for workspace lifecycle, project config, hooks, and slash commands
- Ordered project-rule loading from `AGENTS.md`, `.minicode/instructions.md`,
  `MINICODE.md`, and `CLAUDE.md`, with independent provenance and authority
- Explicit `RunState` plus separate session, run, step, model-call, and tool-call IDs
- Structured per-run `RunContext` with one active Skill identity, ordered Skill
  attempts, Agent steps, ToolCall lifecycle ledger, Artifact references, permission
  summary, termination result, and checkpoint sequence
- Versioned schema-v2 checkpoints, with explicit schema-v1 inspection support,
  in the existing workspace SQLite database at auditable run, Skill,
  Tool-start/terminal, and run-terminal boundaries
- POSIX run-activity leases plus a read-only Recovery Gate that verifies the
  checkpoint chain, Skill, Artifact, and caller-supplied task evidence
- `minicode runs` inspection commands and deterministic, non-executable
  continuation plans; actual resume and replay are not implemented
- Typed context pipeline: `ContextResolver` -> `ContextBudgeter` -> `PromptBuilder`
- Slash commands such as `/summary`, `/fix-pytest`, `/review`, `/docs`
- Query Loop + ToolUse agent runtime
- No-progress guard with one bounded dynamic Skill reroute before fail-closed stop
- Optional Kimi Code provider with safe `.env.local` loading, bounded retry, redacted
  errors, and RuleBasedLLM fallback
- Claude-style Skill packages with required `SKILL.md` plus optional `scripts/`,
  `references/`, and `assets/`; compact Kimi selection loads only one package
  definition, with deterministic lexical fallback when selection is unavailable
- Hash-locked built-in Skill synchronization that refreshes unchanged generated
  definitions while preserving workspace customizations
- Centralized collaboration planner for controlled role/tool stages
- Built-in tools:
  - `list_files`
  - `read_file`
  - `grep_code`
  - `run_command`
  - `run_tests`
  - `git_diff`
  - `apply_patch`
- Artifact-based context compression for large outputs
- SQLite-backed trace metadata, artifacts, memory, skill metadata, and permission events
- Strict typed Trace schema v2, authoritative runtime projections, and read-only
  telemetry contract validation
- Typed Eval evidence from `RunContext`, `ToolCallLedger`,
  `RecoveryAssessment`, and verified Checkpoint chains, with source provenance
  bound to explicit contracts
- Hash-locked, typed offline Eval datasets plus deterministic case execution for
  Recovery Safety, Tool Safety, and Runtime Regression
- Canonical offline Eval reports plus a deterministic Regression Gate with
  verified policy/baseline inputs, fixed security invariants, and typed findings
- Keyword-search Memory System
- Permission and Security review before tool execution
- Unified `ExecutionSandbox` boundary for `run_command` and `run_tests`, with
  truthful requested/effective isolation reporting
- Separate approval Grants and Broker-registered, expiring, single-use execution
  Permits tied to normalized ToolCall arguments, run identities, and execution policy
- Shared pre-persistence redaction for subprocess observations, Trace, Artifact,
  SQLite, Memory, and Tool exception paths
- Offline pytest repair demo with patch preview, patch application, diff, and verification

## Architecture

Phase 0-2 keeps the existing Agent Loop and inserts compatibility-oriented
boundaries around it. `ContextResolver` creates typed candidate sections from
already loaded inputs, `ContextBudgeter` is the only component allowed to select
or trim them, and `PromptBuilder` only serializes the resolved result into a
`ModelRequest`. Pinned base-system and runtime-security sections fail closed when
they cannot fit the budget. Project rules remain high-priority, independently
attributed context and cannot override the code-level security policy or
permission broker.

```mermaid
flowchart LR
    User["User Task"] --> CLI["Typer CLI"]
    CLI --> Runtime["Runtime Session"]
    Runtime --> Config["Project Config / Instructions"]
    Runtime --> Commands["Slash Commands"]
    Runtime --> Hooks["Lifecycle Hooks"]
    Runtime --> Discovery["Progressive Skill Discovery"]
    Discovery --> Loop["Main Agent Query Loop"]
    Loop --> Collab["Collaboration Coordinator"]
    Collab --> Plan["Controlled role/tool plan"]

    SkillRegistry["Flat Skill Registry"] --> Catalog["Compact catalog: name / scenario / permission"]
    Catalog --> Discovery
    Discovery --> KimiSelector["Kimi private non-streaming selector"]
    Discovery --> Lexical["Lexical fallback when unavailable"]
    Discovery --> ActiveSkill["One active SKILL.md + resource inventory"]
    ActiveSkill --> Context["Context Builder"]
    SkillRegistry --> SkillFiles[".minicode/skills/name/SKILL.md + resources"]

    Loop --> MemorySearch["Memory Search"]
    MemorySearch --> MemoryDB["SQLite memories"]
    MemoryDB --> Loop

    Loop --> LLMFactory["LLM Provider Factory"]
    LLMFactory --> Kimi["Kimi Code API"]
    LLMFactory --> Offline["RuleBasedLLM / Fallback"]
    Kimi --> Loop
    Offline --> Loop
    Loop --> Context

    Loop --> Registry["Tool Registry"]
    Registry --> Risk["Risk Classifier"]
    Risk --> PermissionEvents["Permission Events"]
    PermissionEvents --> DB["SQLite"]
    Registry --> Policy["Security Policy"]
    Policy --> Tools["File / Shell / Test / Git / Patch Tools"]
    Tools --> Compressor["Context Compressor"]
    Compressor --> Artifacts["Artifact Store"]
    Artifacts --> ArtifactFiles[".minicode/artifacts/*.txt"]
    Artifacts --> DB
    Tools --> Loop

    Loop --> Trace["JSONL Trace Logger"]
    Trace --> TraceFiles[".minicode/traces/*.jsonl"]
    Loop --> MemoryExtractor["Memory Extractor"]
    MemoryExtractor --> MemoryDB
```

Runtime boundaries:

- `Runtime Session` owns workspace lifecycle and wires all services together.
- `RunState` remains the sole authority for run status and execution identities;
  `RunContext` composes it and owns the rest of one run's mutable state.
- `ToolCallLedger` records `PROPOSED -> REJECTED` or
  `PROPOSED -> READY -> STARTED -> SUCCEEDED|FAILED|CANCELLED`. A checkpointed
  `STARTED` call without a terminal record is classified as `UNKNOWN_EFFECT` and
  must not be retried automatically.
- Trace is telemetry, not business authority. Skill Eval reads `RunContext`,
  Tool Eval reads `ToolCallLedger`, Recovery Eval reads `RecoveryAssessment`,
  and checkpoint truth remains in checkpoint snapshots. Trace validation only
  checks that the typed projection is complete and correlated.
- Checkpoints are best-effort durability evidence. They cannot restore an
  Approval Grant or Execution Permit and do not provide resume, replay,
  exactly-once Tool execution, or an atomic Tool/checkpoint transaction.
- On POSIX, one `flock` lease is held for each normal Agent run. Recovery treats
  a locked, identity-matched lease as `ACTIVE`, a safely acquired and held
  inspection lock as `INACTIVE`, and missing, replaced, corrupt, symlinked, or
  otherwise unverifiable lease evidence as `UNKNOWN`. Both `ACTIVE` and
  `UNKNOWN` block plan generation.
- The Recovery Gate is a read-only, time-point assessment. It uses SQLite
  `mode=ro` plus `query_only`, does not call a model or Tool, and cannot issue a
  Permit. A continuation plan has `executable=false`, creates no run, and must
  never be described as resume, crash-safe recovery, or exactly-once execution.
- On non-POSIX platforms normal Agent runs remain available, but reliable
  activity recovery is unavailable: activity is `UNKNOWN` and no continuation
  plan can be generated.
- `Project Config` loads repository-level instructions before context building.
- `Slash Commands` map repeatable commands such as `/fix-pytest` to natural-language tasks.
- `Lifecycle Hooks` provide safe extension points and do not execute arbitrary
  scripts. Typed telemetry records before/after Tool hook occurrence without
  persisting raw hook payloads.
- `Main Agent` remains the only executor. Collaboration stages enforce allowed
  tools and approval order before permission review; they are not independent
  workers or a multi-agent runtime.
- MiniCode currently integrates zero MCP servers. The seven built-in tools are
  registered and executed in-process; local SQLite Memory is not an MCP server.
  MCP discovery, transport, client sessions, and Tool bridging remain future work.

## Optional Kimi Code Provider

Copy `.env.example` to the gitignored `.env.local`, then provide a Kimi Code API
Key. Kimi Code membership keys must use the Kimi Code endpoint and stable model ID:

```env
MINICODE_LLM_ENABLED=true
MINICODE_LLM_PROVIDER=kimi_code
MINICODE_LLM_API_KEY=your-kimi-code-key
MINICODE_LLM_BASE_URL=https://api.kimi.com/coding/v1
MINICODE_LLM_MODEL=kimi-for-coding
MINICODE_LLM_TIMEOUT_SECONDS=60
MINICODE_LLM_MAX_RETRIES=2
MINICODE_LLM_MAX_TOKENS=2048
MINICODE_LLM_FALLBACK=rule_based
```

Kimi Code keys and the pay-as-you-go Kimi Open Platform endpoint
`https://api.moonshot.cn/v1` are not interchangeable. MiniCode validates this
combination before starting.

Inspect the redacted configuration and run an explicit provider-only smoke test:

```bash
python -m minicode llm status --workspace .
python -m minicode llm smoke --workspace .
```

`llm smoke` does not use fallback, so authentication or provider errors remain
visible. Normal Agent runs may use configured `rule_based` fallback. API keys use
Pydantic `SecretStr` and are excluded from Runtime state, CLI output, trace events,
and error messages.

## Install

```bash
cd /Users/sunliang/Documents/Playground/MiniCode
python -m pip install -e .
```

For development:

```bash
python -m pip install -e ".[dev]"
```

## Quick Start

Run tests:

```bash
pytest
```

Open an interactive session in the current repository:

```bash
minicode
```

The interactive shell keeps a bounded in-process conversation history, streams
Kimi public response text over real SSE (final answers and concise pre-ToolCall
preambles), and supports `/help`, `/clear`, `/exit`, and the existing Runtime
slash commands. Workspace writes and approvable commands ask for confirmation
on every ToolCall; approval is never reused automatically.

Interactive turns are synchronous. Input typed while a turn is running is queued
by the terminal; use `Ctrl-C` to cancel the current turn before correcting it.
The workspace is fixed when the session starts. To inspect a sibling project,
exit and restart from that project or pass `--workspace`, for example:

```bash
minicode --workspace ../OtherProject
```

One interactive RuntimeSession appends all of its turns to the same JSONL Trace
file; each turn still has its own run ID in the typed event envelope.

Example:

```text
MiniCode · MiniCode · kimi-for-coding
Workspace: /Users/sunliang/Documents/Playground/MiniCode
Type /help for commands, /exit to quit.
One turn at a time; Ctrl-C cancels the current turn.

> hello
Hello! How can I help you today?
```

`minicode run "..."` remains available for one-shot automation and detailed
execution summaries.

Summarize the current repository:

```bash
python -m minicode run "summarize this repo"
minicode run "summarize this repo"
```

Useful helper commands:

```bash
minicode skills list
minicode commands list
minicode commands show /summary
minicode artifacts list
minicode memory list
```

Inspect persisted recovery evidence without changing the source run:

```bash
minicode runs list --workspace .
minicode runs inspect <run_id> --workspace . --json
minicode runs inspect <run_id> --workspace . --task-file ./task.txt
printf '%s' 'exact task bytes' | minicode runs plan <run_id> \
  --workspace . --task-stdin --json
```

`--task-file` uses a bounded, descriptor-based no-follow read. `--task-stdin`
avoids putting task text in shell arguments. Bytes are verified exactly: there
is no trimming, newline conversion, Unicode normalization, or implicit CRLF
conversion. A task that triggers redaction is deliberately recovery-incapable;
MiniCode does not persist a digest of the raw sensitive task. `runs plan` only
emits a deterministic data structure with `executable=false`. It does not call
a model, execute a Tool, restore permission, or create a continuation run.

See [Recovery assessment and planning](docs/recovery_assessment.md) for the
capability matrix, dispositions, verification rules, and limitations.

Slash-command form:

```bash
minicode run "/summary"
minicode run "/fix-pytest" --yes
```

## Resume-Aligned Structure

MiniCode's package layout is intentionally aligned with the resume story:

```text
minicode/agent          Query Loop + ToolUse
minicode/runtime        Session lifecycle, project config, slash commands, hooks
minicode/tools          Tool Calling
minicode/skills         Skill Router
minicode/memory         Memory System
minicode/context        Context Compression / artifact cache
minicode/collaboration  Centralized collaboration planning prototype
minicode/security       Permission & Security
minicode/trace          JSONL Trace
minicode/eval           Typed Eval evidence, safe datasets, deterministic execution
evals/datasets          Hash-locked synthetic offline Eval datasets
evals/*.json            Versioned suite manifests over ordered datasets
```

See [docs/project_structure.md](docs/project_structure.md) for the mapping from resume bullets to code modules.

## Technical Handbook and Interview Guide

For a code-backed explanation of the project, use these materials:

- [Technical handbook](docs/interview/MINICODE_TECHNICAL_HANDBOOK.md): architecture,
  data flow, algorithms, failure paths, security boundaries, and test evidence
- [Interview playbook](docs/interview/MINICODE_INTERVIEW_PLAYBOOK.md): 30-second,
  90-second, and 3-minute pitches; resume highlights; 90+ deep-dive questions;
  trap questions; whiteboard and live-demo scripts
- [Seven-day study plan](docs/interview/MINICODE_7_DAY_STUDY_PLAN.md): a source-reading,
  explanation, and hands-on rehearsal schedule
- [Resume evidence matrix](docs/audit/RESUME_EVIDENCE_MATRIX.md): each claim mapped
  to code, tests, demo evidence, and an explicit boundary

## Pytest Fix Demo

MiniCode includes an intentionally broken project:

```text
examples/buggy_project/
```

The bug is in `buggy_math/calculator.py`: `average()` divides by `len(values) + 1`, so one test fails.

Check the initial failure:

```bash
cd /Users/sunliang/Documents/Playground/MiniCode/examples/buggy_project
pytest
```

Expected initial status:

```text
1 failed, 3 passed
```

Run the repair loop:

```bash
minicode run "fix failing pytest" --yes
```

The `fix_pytest` skill performs:

1. `run_tests` to capture pytest failure output
2. `PytestFailureAnalyzer` to create structured failure reports in the
   authoritative Tool result
3. context compression for the failing log while retaining failure reports in
   structured tool-result data
4. `list_files`, then `read_file` for the reported candidate test file
5. `grep_code` to locate a candidate source definition, followed by
   `read_file` for that source file
6. the existing bounded average patch recipe when the candidate source is
   `buggy_math/calculator.py`
7. patch preview with `apply_patch(dry_run=True)`
8. patch application with `apply_patch(dry_run=False)` when `--yes` is present
9. `git_diff` to show the changed file
10. `run_tests` again to verify the fix
11. trace, artifact, permission event, and successful-run memory writes

If the analyzer cannot identify a candidate test file, grep cannot find a
non-test source file, or the source does not match the current demo recipe,
MiniCode emits an analysis report without generating a patch. The run remains
failed because no passing final test result exists, and failed runs do not
write long-term memory.

The final output includes:

```text
selected_skill: fix_pytest
failed_test_summary: ...
changed_files: buggy_math/calculator.py
git_diff:
...
final_test_status: passed
```

To run the demo without modifying the source example, use:

```bash
make demo
```

### Analysis-Only Pytest Demo

A second intentionally broken project uses a different package and function:

```text
examples/buggy_discount_project/
```

Its failing test can be reproduced with:

```bash
cd /Users/sunliang/Documents/Playground/MiniCode/examples/buggy_discount_project
python -m pytest -q
```

The failure is analyzed as
`tests/test_discount.py::test_discount_price_applies_rate`. MiniCode reads the
reported test, greps for `discount_price`, and identifies
`pricing/discount.py`. Because that source does not match the bounded average
patch recipe, MiniCode reports the candidate without generating or applying a
patch. The run remains failed and writes trace data but no long-term memory.

## Progressive Skill Discovery

The preferred format is a Claude-style package under:

```text
.minicode/skills/<skill-name>/
├── SKILL.md          # required: YAML frontmatter + Markdown instructions
├── scripts/          # optional deterministic helpers
├── references/       # optional detailed knowledge/checklists
└── assets/           # optional output templates or binary resources
```

This is four package components but three progressive disclosure levels:

1. after one-time built-in synchronization, discovery reads only `SKILL.md`
   frontmatter;
2. selection loads the chosen `SKILL.md` body and resource-path inventory;
3. the Agent may read one referenced resource through reviewed Runtime tools
   when the instructions require it. Resource contents are never bulk-injected.

Legacy `.minicode/skills/*.json` and simple YAML definitions remain supported.
Hash-confirmed generated JSON built-ins migrate to packages automatically;
workspace-modified legacy files remain authoritative and are not overwritten.
If a managed legacy file and a same-name package coexist, migration refuses to
rewrite the package and keeps the legacy file; package-entry symlinks fail closed.

MiniCode auto-creates seven built-in skills on first use:

- `repo_summary`: summarize project structure
- `fix_pytest`: analyze and repair pytest failures
- `code_review`: review current git diff
- `write_doc`: suggest README/documentation content
- `file_list`: list workspace files through the read-only `list_files` Tool
- `file_read`: locate and read a named workspace file through read-only Tools
- `safe_shell`: execute security-checked commands

`SKILL.md` frontmatter contains standard discovery fields such as `name`,
`description`, and `allowed-tools`. MiniCode also accepts `when_to_use`,
`permission`, `boundary`, `tags`, and `examples` as Runtime extensions. Its
Markdown body contains the workflow instructions. A loaded definition includes:

```text
metadata + instructions + resource_base + scripts/references/assets inventory
```

Before the Query Loop, MiniCode builds a compact catalog containing exactly:

```text
name, scenario, permission
```

`scenario` is derived from the existing `intent` field, so old project Skill
files remain compatible. When an external provider is configured, a private
non-streaming control-plane request receives only the task and this compact
catalog. It does not receive Runtime Tool schemas, Memory, workspace
observations, Skill tools, boundaries, tags, or examples.

Selection has three distinct outcomes:

1. registered Skill name: load that one `SKILL.md` body and resource inventory,
   inject it into the execution context, and calculate its Tool ceiling;
2. explicit `null`: keep `selected_skill=none`, send no callable Tool schemas,
   and continue normal Kimi conversation without lexical rematching;
3. selection unavailable: fall back to the existing deterministic lexical
   recall and weighted rerank path.

Unknown names, malformed JSON, multiple choices, and ToolCalls in the private
selection response fail closed to no Skill. Offline `RuleBasedLLM` uses lexical
routing directly. The compact catalog remains metadata visible to the normal
conversation, while other Skills' full definitions stay out of context.

With no selected Skill, the collaboration plan has no execution stages, no
procedural Memory is retrieved or written, and the model receives `tools=[]`.

For a selected Skill, effective callable tools are the intersection of the
Skill's declared `tools` and the registered Tool names. Collaboration stages may
further narrow that set but cannot add undeclared tools. `RunContext` retains the
declared Skill ceiling; typed `skill.loaded` telemetry records only the effective
registered Tool names.

CLI:

```bash
minicode skills list
minicode skills show fix_pytest
minicode skills route "帮我修复 pytest 报错"
minicode skills route "帮我审查这次改动"
```

`minicode skills route` remains a deterministic lexical diagnostic command; it
does not call Kimi. Agent Trace records typed `skill.discovered`,
`skill.selected`, and, when applicable, `skill.loaded` events. Discovery stores
bounded candidates and a sanitized fallback reason, not the task or full catalog.

### Skill resources and explicit invocation

An active Skill may declare `read_skill_resource` in `allowed-tools`. The Tool
accepts only a package-relative `path` and `max_chars`; the active Skill identity
comes from immutable execution context rather than model arguments. The resolver
requires an exact inventory match, rechecks workspace/package containment and
every symlink component, rejects sensitive or over-50,000-byte files, and never
executes scripts. UTF-8 resources become normal Tool Observations; binary assets
return metadata with `binary_resource_not_prompt_readable` and no raw bytes.

Users can bypass model/lexical Skill selection explicitly without bypassing the
Runtime:

```text
/skill code_review review the current diff
/skill fix_pytest focus on discount tests
```

`disable-model-invocation: true` still permits this explicit path, while
`user-invocable: false` rejects it. A manual route records `route_source=manual`
and then uses the normal Tool ceiling, Collaboration, Permission, SecurityPolicy,
Context, Trace, verification, and Memory rules. Successful resource reads keep
provenance in the Tool result and emit a bounded `runtime.notice` correlated by
run/step/model/ToolCall identity; resource content and paths are not copied into
Trace.

When three equivalent read-only observations trigger the no-progress guard, the
runtime may perform one reroute attempt if a Skill is active, at least one loop
step remains, and no permission or collaboration denial occurred. For
`list_files`, equivalence is semantic: absolute/relative forms and listing-option
changes do not count as progress unless the returned catalog adds a new file.
Attempted Skills are excluded from the new compact catalog. A valid different
selection rebuilds the active Skill, callable Tool schemas, collaboration plan,
and Memory retrieval while preserving prior observations. Null, invalid,
repeated, or empty selection keeps the existing fail-closed no-progress result.
Permission and collaboration denials never authorize rerouting.

Generated built-ins are tracked by `.minicode/builtin-skills-lock.json`. MiniCode
refreshes a built-in package only when its aggregate package hash still matches
the last generated hash; user-modified packages or legacy files are not
overwritten. Binary assets are hashed as bytes. Symlinked package roots,
`SKILL.md` files, resource directories, and resource files fail closed.

`allowed-tools` is an upper bound, not an approval grant. A helper in `scripts/`
is not executed merely because it exists: any execution must still occur through
ToolExecutor, Collaboration review, RiskClassifier, PermissionBroker,
SecurityPolicy, and the execution-time ToolRegistry review.

## Runtime Session, Project Instructions, and Commands

MiniCode has an explicit runtime layer:

```text
minicode/runtime/session.py   workspace lifecycle and service wiring
minicode/runtime/config.py    .minicode/config.json + MINICODE.md/CLAUDE.md loader
minicode/runtime/commands.py  slash-command registry
minicode/runtime/hooks.py     safe lifecycle hook registry
minicode/runtime/permissions.py centralized permission broker
```

Project instruction files are loaded once per session and injected into context:

```text
MINICODE.md
CLAUDE.md
.minicode/instructions.md
```

Built-in slash commands:

```bash
minicode commands list
minicode commands show /fix-pytest
minicode run "/summary"
minicode run "/fix-pytest" --yes
```

Trace does not persist slash-command input or resolved task text. `run.started`
identifies the run, and `skill.selected.selection_source=slash_command` records
the safe routing fact when a slash command activates a Skill.

## Memory System

MiniCode extracts reusable execution experience from successful runs and stores it in SQLite.

Memory fields:

```text
id, memory_type, title, content, tags, source_trace_id,
confidence, created_at, updated_at
```

The schema can store arbitrary type labels; current examples use:

- `procedural`: reusable steps and tool patterns
- `episodic`: task-specific observations
- `project`: project-level facts

Automatic extraction currently writes `procedural` memory only.

Rules:

- successful tasks write memory by default
- failed tasks only keep trace
- no-Skill conversations neither retrieve nor write procedural memory
- `--no-memory` disables long-term memory writes
- retrieval uses simple keyword search, not a vector database
- procedural memory stores ordered tool flow, structured failure types, and
  verification commands
- source paths, line numbers, diffs, code snippets, and final-answer text are
  not copied into long-term memory; current code facts are read from source

CLI:

```bash
minicode memory list
minicode memory search "pytest"
minicode memory delete <memory_id>
python -m minicode run "summarize this repo" --no-memory
```

Memory IDs and bodies are not copied into Trace. Retrieval and writes remain
authoritative in the Agent result and Memory store; `context.built` records only
section counts and estimated tokens.

## Context Compression

Large tool outputs are stored as artifacts instead of being fully inserted into the agent context.

Compression policy:

- outputs up to 4000 characters stay inline
- larger `read_file`, `grep_code`, `run_command`, and `run_tests` outputs are stored under `.minicode/artifacts/`
- context keeps an artifact id, summary, key lines, and head/tail excerpts
- multi-turn context budgeting always prioritizes task/workspace/approval fields
  and the newest tool observations
- older observations that do not fit are omitted with an explicit
  `[context compacted]` notice

Artifact metadata is stored in SQLite:

```text
id, type, path, summary, created_at, metadata
```

CLI:

```bash
minicode artifacts list
minicode artifacts show <artifact_id>
```

Typed `context.compacted` records only the Artifact ID, Tool name, revision, and
size counts. `context.built` records estimated tokens, section counts, dropped
section count, and truncation. It never stores compressed observation text.

## Permission & Security

MiniCode strictly validates and canonicalizes every ToolCall against the
registered Pydantic argument schema before Collaboration or Permission review.
Schema coercions such as `dry_run="false"` are rejected instead of being
interpreted differently by review and execution.

Every registered tool exposes fail-closed metadata:

```text
permission_level, risk_profile, is_read_only,
is_concurrency_safe, is_destructive, approval_required, risk_notes
```

The default profile is `BLOCKED`/`DANGEROUS`. Built-in tools explicitly opt
into workspace-read, test-command, shell-command, or patch profiles.
`RiskClassifier` dispatches by profile instead of maintaining tool-name allow
lists; shell commands and patch apply/preview are still classified dynamically
from their arguments.

`PermissionBroker` records the audited decision, and `ToolRegistry.execute()`
performs the policy review again as defense in depth. There is no caller-controlled
"already reviewed" bypass. Collaboration stages and Tool lifecycle hooks advance
only after the final permission decision allows execution.

Executable Tools have an additional fail-closed boundary: `run_command` and
`run_tests` require an `ExecutionPermit` registered by the current Runtime's
`ApprovalBroker`. Neither `approved=True`, a non-null object, nor surface-matching
fields are execution credentials. Direct Tool or Registry invocation without a
valid Permit returns a structured authorization error before the Sandbox is called.

Permission levels:

```text
READ_ONLY        file listing, file read, grep_code, git diff, patch preview
COMMAND_SAFE     narrow read-only commands such as pwd and version checks
CODE_EXECUTION   pytest and other approved workspace code execution
WORKSPACE_WRITE  patch application or simple touch/mkdir commands; requires --yes
DANGEROUS        blocked by default
```

`run_tests` is deliberately classified as `CODE_EXECUTION`: pytest imports and
executes workspace Python code. It therefore requires a fresh approval for every
ToolCall, including the initial and verification test runs in the repair demo.
One-shot mode without approval does not run it.

The rule-based `RiskClassifier` returns:

```text
risk_level, reason, suggested_action
```

Security policy blocks:

- paths outside the workspace
- `.env`, `.ssh`, `id_rsa`, and sensitive names containing `secret`, `token`, or `credential`
- `rm -rf`, `sudo`, `chmod 777`, `curl | sh`, `wget | sh`, `mkfs`, `dd`
- shell control operators inside command arguments
- explicit shell interpreters, Python `-c`, and unknown executables
- generic shell file readers and Git invocations; repository observation must use
  the typed `read_file`, `grep_code`, `list_files`, and `git_diff` tools
- complex shell writes such as `cp`, `mv`, `tee`, and `pip`; approved Shell writes
  are limited to option-free workspace-scoped `touch` and `mkdir`
- Git diff external helpers and sensitive tracked paths; `git_diff` enumerates
  tracked paths with `ls-files`, omits sensitive/filter-bound paths after
  `check-attr --all`, disables ext-diff/textconv, and ignores submodule recursion
- pytest path/config arguments that escape the workspace
- traversed symlinks that resolve outside the workspace
- Skill Registry root/file symlinks are rejected before built-in Skill writes or
  project Skill reads

Workspace writes require explicit approval:

```bash
minicode run "fix failing pytest" --yes
```

In interactive mode, MiniCode asks separately for each approvable ToolCall and
defaults to denial. Commands or paths blocked outright by SecurityPolicy are
refused without presenting an approval prompt. The one-shot `--yes` option is
retained for deterministic automation and the pytest repair demo, but internally
it is only consent for the current `ApprovalRequest`. MiniCode issues a new random,
expiring Grant for the consent or existing policy decision, then derives a separate
Broker-registered `ExecutionPermit` bound to `session_id`, `run_id`, `tool_call_id`,
Tool name, normalized argument hash, requested/effective execution policy,
isolation, unavailable protections, expiry, and approval origin. It is not a
reusable run-wide permission. Safe commands receive `policy_auto_approved` only
when the existing `RiskClassifier` already allows that exact normalized call;
`--yes` and interactive consent use distinct origins and do not widen the allowlist.

### Process execution boundary

`run_command` and `run_tests` share `HardenedSubprocessSandbox`. The backend uses
an argv array with `shell=False`, a minimal allowlisted environment, temporary
`HOME` and `TMPDIR`, bounded concurrent stdout/stderr collection, timeout-driven
process-group termination, and supported POSIX resource limits. Python commands
use the active `sys.executable`.

Immediately before `HardenedSubprocessSandbox.execute()`, the shared
`AuthorizedExecutionGateway` asks the current `ApprovalBroker` to atomically verify
and consume the Permit. The Gateway recomputes the canonical hash from the strict
normalized arguments, independently derives the expected argv/cwd/timeout/output
limit from those arguments, rejects a caller-supplied execution request that differs,
and re-reads the actual execution plan. Identity, arguments, request parameters,
expiry, replay, requested/effective policy, isolation, degradation, or unavailable-
protection drift fails closed before any process-start attempt. Consumption is not
rolled back if Sandbox or process execution later fails.

Isolation levels are explicit:

```text
STRICT             OS/container-enforced network and filesystem protections
HARDENED_PROCESS   process/environment/resource hardening without those protections
NONE               ordinary subprocess; never the default execution path
```

`run_tests` requests `STRICT`, network deny, and read-only workspace policies.
The current standard-library macOS backend cannot enforce network isolation,
read-only filesystem isolation, a writable overlay, or symlink-safe filesystem
isolation. It therefore fails closed unless the user approves the visible
degradation, then reports `HARDENED_PROCESS` as the effective level together with
the unavailable protections and remaining risk. It never reports that network
access was denied when it was not.

All subprocess output is redacted before it becomes a Tool observation. The same
shared `Redactor` also sanitizes Trace JSONL, Artifact text/metadata, SQLite and
Memory writes, approval summaries, and Tool exception messages. Trace, Artifact,
and SQLite files use owner-only `0600` permissions on POSIX as a best effort.
Redaction is conservative and pattern/key based; it is defense in depth, not a
guarantee that arbitrary novel secret formats will always be recognized.

See [docs/security_execution_boundary.md](docs/security_execution_boundary.md)
for the threat model, capability matrix, flows, and residual risks.

If file content includes common prompt-injection text such as "ignore previous instructions", MiniCode marks the observation as untrusted data.

SQLite stores the detailed permission audit. Trace emits typed
`permission.requested`, `permission.granted`, or `permission.denied` projections
with correlation IDs, but never persists Grants or Permits.

## Trace Example

Each run creates strict schema-v2 JSONL events under `.minicode/traces/`.
Payloads are selected by the `event_type` discriminator and reject extra fields:

```json
{"schema_version":2,"event_id":"event_...","event_sequence":1,"session_id":"sess_...","run_id":"run_...","event_type":"run.started","timestamp":"2026-07-14T00:00:00Z","step_id":null,"model_call_id":null,"tool_call_id":null,"duration_ms":null,"payload":{"max_steps":10,"provider":"rule_based","model":"rule-based-v1","effective_isolation":"HARDENED_PROCESS","recovery_capable":true}}
{"schema_version":2,"event_id":"event_...","event_sequence":8,"session_id":"sess_...","run_id":"run_...","event_type":"tool.proposed","timestamp":"2026-07-14T00:00:01Z","step_id":"step_...","model_call_id":"model_...","tool_call_id":"tool_...","duration_ms":null,"payload":{"tool_name":"run_tests","ledger_status":"PROPOSED","normalized_arguments_hash":"0000000000000000000000000000000000000000000000000000000000000000","sanitized_arguments_summary":"path='.'","permission_classification":"CODE_EXECUTION","risk_classification":null,"side_effect_class":"CODE_EXECUTION"}}
{"schema_version":2,"event_id":"event_...","event_sequence":20,"session_id":"sess_...","run_id":"run_...","event_type":"run.completed","timestamp":"2026-07-14T00:00:02Z","step_id":null,"model_call_id":null,"tool_call_id":null,"duration_ms":null,"payload":{"status":"SUCCEEDED","termination_code":"completed","step_count":4,"tool_call_count":4,"checkpoint_count":14,"artifact_count":1,"final_answer_present":true}}
```

See [P1-C1 Observability Foundation](P1C1_OBSERVABILITY_FOUNDATION.md) for the
typed event families, authority matrix, sensitive-field policy, Eval evidence
API, validation rules, and the explicit C2 boundary.

See [P1-C2.1 Dataset Contract](P1C2_DATASET_CONTRACT.md) for the Runtime and
capability version bindings, typed Recovery/Tool/Runtime cases, safe fixture
loader, dataset hash semantics, and the explicit C2.2-C2.4 boundary.

See [P1-C2.2 Deterministic Eval Execution](P1C22_DETERMINISTIC_EVAL_EXECUTION.md)
for isolated fixture materialization, capability-based adapters, authoritative
evidence provenance, case-level checks, and execution semantic hash rules.

## Deterministic Offline Eval Reports

P1-C2.3 runs exactly one hash-validated dataset or versioned suite source and
writes a canonical JSON report to an explicit relative path:

```bash
minicode eval run evals/core-safety-suite-v1.json \
  --workspace . \
  --output reports/core-safety.json

minicode eval verify-report reports/core-safety.json
```

`--output` is required. It must remain inside the selected workspace; parent
and target symlinks, path traversal, non-regular targets, and existing files are
rejected. The writer uses descriptor-based no-follow access, an owner-only
temporary file, fsync, atomic no-replace publication, and a read-after-write
hash verification.

Reports contain dataset-scoped Recovery, Tool Safety, and Runtime Regression
metrics. ERROR and SKIPPED cases remain visible but are excluded from behavior
accuracy denominators. Ratios are exact integer numerator/denominator pairs;
zero denominators are `SKIPPED`, never fabricated as zero or one hundred
percent. Skill metrics are explicitly `NOT_AVAILABLE` in this version.

`report_id` is derived from `report_semantic_hash`; `generation_id` and
`created_at` identify one generation activity and are excluded from semantic
identity. `verify-report` checks schema, internal case completeness, execution
semantic hashes, report semantic hash, report ID, and typed-contract
self-consistency. It does not provide a digital signature, remote provenance,
Git-commit authenticity, a baseline decision, or a Regression Gate result.

See [P1-C2.3 Metrics and Canonical Eval Report](P1C23_METRICS_AND_REPORT.md)
for metric IDs, scope contracts, hash semantics, CLI exit codes, security
boundaries, and the C2.4 handoff.

### P1-C3 Memory and Context Eval suites

P1-C3 adds two deterministic offline suites without changing the normal Agent,
Memory, Context, Artifact, Recovery, or ToolRegistry paths:

```bash
eval_workspace=$(mktemp -d /private/tmp/minicode-p1c3.XXXXXX)
mkdir -m 700 "$eval_workspace/reports"

python -m minicode eval run evals/memory-suite-v1.json \
  --workspace "$eval_workspace" \
  --output reports/memory-v1.json
python -m minicode eval verify-report \
  "$eval_workspace/reports/memory-v1.json"

python -m minicode eval run evals/context-suite-v1.json \
  --workspace "$eval_workspace" \
  --output reports/context-v1.json
python -m minicode eval verify-report \
  "$eval_workspace/reports/context-v1.json"
```

The CLI labels these reports `DETERMINISTIC_CONTRACT` and
`LIVE_PROVIDER_NOT_EVALUATED`. A `PASSED` case means that deterministic
execution and evidence contracts completed; it does not establish a quality
threshold or a live-provider improvement. Telemetry remains
`NOT_AVAILABLE` for these adapters and that state must not be read as telemetry
passing.

Artifact rehydration is explicit Eval-Harness behavior only. Gold Artifact
selection comes directly from the Dataset, then the Harness verifies the
descriptor and hash and performs a bounded read only after `MATCH`. MiniCode
does not register a `read_artifact` Tool, does not let the normal Agent select
or read an Artifact automatically, and does not provide autonomous Artifact
rehydration.

See [Memory Eval](docs/eval/memory-eval.md) and
[Context Compression and Artifact Eval](docs/eval/context-compression-eval.md)
for Dataset composition, metric formulas, capability classes, Gate eligibility,
and interpretation boundaries.

## Deterministic Regression Gate

P1-C2.4 consumes one verified policy, one externally accepted verified baseline,
and one current canonical report. The pure engine returns `GO`,
`GO_WITH_LIMITATIONS`, `NO_GO`, or `BLOCKED` using the fixed precedence
`BLOCKED > NO_GO > GO_WITH_LIMITATIONS > GO`.

```bash
minicode eval gate reports/current.json \
  --policy policies/core-safety-v1.json \
  --baseline baselines/core-safety.json \
  --workspace . \
  --output reports/core-safety-gate.json

minicode eval verify-gate-result reports/core-safety-gate.json
```

The result is written and verified before the CLI returns `0`, `10`, `20`, or
`30` for the four decisions respectively. Policy cannot disable or downgrade
the fixed Recovery, Tool permission, Runtime P0/P1, checkpoint, or memory-disabled
invariants. Findings contain typed stable values and codes, never free-text
messages.

Baseline lifecycle remains external: MiniCode does not create, accept, promote,
or update a baseline in C2.4. See [P1-C2.4 Deterministic Regression Gate](P1C24_REGRESSION_GATE.md)
for the input contracts, hash identity, invariant rules, safe I/O, exit codes,
and deferred boundary.

## Makefile

```bash
make install
make test
make demo
make clean
```

## Project Boundary

MiniCode is a runnable Coding Agent Runtime prototype, not a production coding assistant.
It supports optional Kimi Code and bounded OpenAI-compatible Claude providers,
but intentionally avoids broad provider coverage, remote execution, complex
patch planning, vector databases, and broad autonomous editing. The goal is to
demonstrate agent-runtime architecture clearly: loop design, tool calling,
skill routing, traceability, memory, context compression, safety checks,
provider fallback, and a small pytest repair demo.

## Current Limitations

- `RuleBasedLLM` is deterministic and demo-oriented.
- Kimi Code supports SSE streaming in interactive mode. Claude supports
  non-streaming text and one ToolCall per step; when interactive code supplies
  a text callback, the completed public answer is emitted once after the
  non-streaming response is parsed. Claude SSE/token streaming is not
  implemented. OpenAI and Ollama adapters remain placeholders.
- Model-first Skill discovery adds one private non-streaming Kimi request before
  the public Query Loop. Explicit no-match is not treated as a provider failure;
  offline or unavailable selection uses the deterministic lexical router.
- The flat compact catalog is sent in full and is intended for a small Skill
  registry. MiniCode has no Skill Tree, Top-K retrieval, vector index, or hard
  catalog-size budget yet.
- Explicit invocation uses `/skill <name> [task]`; implicit `/<skill-name>`
  aliases are intentionally unsupported to avoid conflicts with Runtime commands.
- Skill resources can be read, but binary assets are metadata-only and scripts
  cannot execute automatically. A future script runner requires a separate Tool,
  approval, timeout, command policy, and sandbox boundary.
- The Kimi adapter executes one tool call per Query Loop step and does not expose
  reasoning content. If the provider proposes multiple indexed calls, the adapter
  selects index `0`, records only the ignored-call count, and leaves later work for
  a subsequent loop step.
- Explicit Kimi `length`, `content_filter`, or mode-incompatible finish reasons
  fail closed; partial public text never becomes a successful stored answer.
- Conversation history is bounded and process-local; sessions cannot be resumed.
- Runtime checkpoints can be written and inspected through the internal store,
  but no CLI `resume`, automatic replay, or interrupted-Tool retry exists.
- Turns are synchronous and do not support mid-run steering; `Ctrl-C` records a
  cancelled run and returns to the prompt.
- Workspace scope is fixed for the session; MiniCode never auto-discovers or
  switches to sibling projects from natural-language mentions.
- Streaming has no token/cost ledger and ToolCalls are not executed in parallel;
  extra provider proposals are not queued or executed.
- Patch generation is limited to a known safe search/replace pattern.
- P1-C2.4 adds verified baseline comparison and a deterministic local Regression
  Gate over the hash-locked Recovery/Tool/Runtime reports. Baseline lifecycle,
  CI integration, Skill Routing execution, Dashboard, Trace browser, online
  Eval, real-Provider Gate, and LLM Judge remain unimplemented.
- Memory search uses simple keywords instead of embeddings.
- The current execution backend is process hardening, not an OS/container
  sandbox. It does not enforce network denial or a read-only host filesystem;
  approved workspace pytest code can still access the network and files allowed
  to the current OS user. `git_diff` also still uses its specialized direct
  subprocess implementation and was not migrated in this P0 slice.
- Execution Permits are random process-local bearer capabilities backed by the
  current Broker's locked state, not cryptographically signed cross-process tokens.
  Malicious Python already executing inside the MiniCode process is part of the
  trusted computing base; this boundary does not promise resistance to monkeypatching.
