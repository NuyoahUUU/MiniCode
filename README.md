# MiniCode

MiniCode is a small, local, offline-first AI coding-agent runtime prototype.
It demonstrates a controlled agent loop for portfolio and interview use: task
input, project instructions, Skill routing, memory retrieval, ToolUse,
permission review, observation compression, verification, trace, and memory.

MiniCode is not a Claude Code replacement and is not a production sandbox. The
default `RuleBasedLLM` path is deterministic and works without network access or
provider credentials. Kimi Code and an explicitly configured Claude-compatible
endpoint are optional adapters; provider evaluation is outside the deterministic
offline Eval contract.

## Quick Start

Requirements: Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m minicode --help
```

Run the repair demo:

```bash
make demo
```

The demo copies `examples/buggy_project/` into a temporary workspace, runs the
offline repair flow, verifies pytest, and prints generated artifact and memory
records. Runtime state is stored in the workspace's ignored `.minicode/`
directory.

## Capabilities

- Typer CLI: `python -m minicode` and the `minicode` console entry point.
- Runtime Session with project configuration, lifecycle hooks, and slash commands.
- Explicit `RunState` and typed `RunContext` with correlated run, step, model,
  and ToolCall identities.
- Progressive Claude-style Skill packages with deterministic lexical fallback.
- Built-in file, search, shell, pytest, Git, and patch Tools behind typed
  argument validation, collaboration stages, permission review, and execution
  permits.
- SQLite-backed procedural Memory, JSONL Trace, and Artifact-based observation
  compression.
- Versioned checkpoints and read-only recovery assessment. Continuation and
  replay are not implemented.
- Deterministic, hash-locked offline Eval datasets for Runtime, Tool Safety,
  Recovery, Context, Artifact, and Memory behavior.

## Architecture

```text
CLI
  -> RuntimeSession
  -> Skill discovery and project rules
  -> Agent Query Loop
  -> ContextResolver / ContextBudgeter / PromptBuilder
  -> Tool review and execution gateway
  -> Artifact, Trace, Memory, checkpoint, and verification records
```

Production code remains in `minicode/`; this V1 does not perform a package
architecture rewrite.

## Usage

```bash
python -m minicode run "summarize this repo" --workspace .
python -m minicode skills list
python -m minicode skills route "fix failing pytest"
python -m minicode commands list
python -m minicode artifacts list --workspace .
python -m minicode memory list --workspace .
python -m minicode runs list --workspace .
```

Provider configuration is opt-in. Copy `.env.example` to a local environment
file only when an external provider is intentionally configured. Never commit
`.env.local` or provider credentials.

## Tests and Eval

Run the full deterministic suite:

```bash
python -m pytest -q
```

Live-provider tests are marked and remain disabled unless explicitly enabled.
They are not part of the offline release gate.

Run a canonical deterministic suite into a temporary workspace:

```bash
eval_workspace="$(mktemp -d)"
python -m minicode eval run evals/core-safety-suite-v1.json \
  --workspace "$eval_workspace" --output reports/core-safety.json
python -m minicode eval verify-report \
  "$eval_workspace/reports/core-safety.json"
```

Eval reports are run output. They are intentionally ignored unless a specific
canonical artifact is promoted and reviewed.

## Documentation

- [Architecture and runtime boundaries](docs/architecture/system-overview.md)
- [Run state and checkpoints](docs/architecture/runtime-state-and-checkpoints.md)
- [Recovery assessment](docs/architecture/recovery.md)
- [Security execution boundary](docs/architecture/security-execution-boundary.md)
- [Context and Artifact Eval](docs/guides/context-evaluation.md)
- [Memory Eval](docs/guides/memory-evaluation.md)
- [Documentation index](docs/README.md)

Historical Phase, audit, remediation, career, and experimental materials are
kept locally under the ignored `.local-archive/` directory and are not part of
the public V1 contract.

## Limitations

MiniCode is a local prototype. It does not claim production-grade OS/container
containment, universal natural-language context quality, live-provider quality,
autonomous multi-agent execution, executable resume/replay, exactly-once Tool
execution, or a general-purpose automatic pytest repair system.

## License

No license has been selected for this repository yet.
