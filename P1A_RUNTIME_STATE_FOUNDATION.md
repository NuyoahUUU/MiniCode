# P1-A Runtime State Foundation

Date: 2026-07-13 (Asia/Shanghai)

Repository: `/Users/sunliang/Documents/Playground/MiniCode`

Gate: **GO_WITH_LIMITATIONS**

## 1. Executive Summary

P1-A is implemented on local branch `feature/p1a-runtime-state`. The existing
`RunState` remains the sole authority for session/run identity, run status, and
step/model/tool ID allocation. A new `RunContext` now owns the active Skill,
ordered attempted Skills, Agent steps, per-run ToolCall ledger, Artifact
references, permission summary, termination result, context summary, revision,
and checkpoint sequence used by the real Agent product path.

Schema-v1 checkpoints are written to the existing `.minicode/minicode.db` at
run, Skill, Tool, and terminal boundaries. They are canonical JSON with a
verified SHA-256 payload hash and shared-Redactor protection at both snapshot and
store boundaries. No Approval Grant, Execution Permit, raw Tool arguments/output,
full Skill body, or bearer authorization is persisted.

The Gate remains `GO_WITH_LIMITATIONS` because checkpointing is best-effort
durability, not resume, replay, exactly-once Tool execution, crash-safe Tool
transactions, or stronger sandboxing. The current effective isolation remains
`HARDENED_PROCESS`.

## 2. Starting Baseline

- Required branch: `baseline/p0-security-accepted`
- Required HEAD: `0696c7eba0cff04f9d4cc02254dac4bc2db817e8`
- Actual branch/HEAD before feature creation: exact match
- Initial `git status --short`: empty
- Initial index: empty
- Initial `git diff --check`: exit 0
- Baseline P0 focused: `50 passed in 4.23s`, exit 0
- Baseline full offline: `367 passed in 19.94s`, exit 0
- Local annotated tag created: `p0-security-accepted-20260712`
- No reset, clean, stash, rebase, force checkout, or push was used.

## 3. Branch and Commit History

Feature branch: `feature/p1a-runtime-state`

Evidence-bound reviewed implementation HEAD before the final report update:
`294e817`.

| Commit | Message |
|---|---|
| `1f60ea3` | `feat(runtime): add structured run context and active skill state` |
| `91ca180` | `feat(runtime): add tool call ledger and checkpoint contract` |
| `d47378c` | `feat(runtime): wire checkpointed tool lifecycle into agent runs` |
| `497743b` | `docs(runtime): document P1-A state and checkpoint boundaries` |
| `cf9c527` | `docs(runtime): record P1-A verification evidence` |
| `294e817` | `fix(runtime): harden checkpoint identity and sequencing` |

The commit containing the final report update is intentionally identified by the final Git
evidence and final chat response rather than self-referencing its own unknown hash.
No commit or tag was pushed.

## 4. Original Runtime State Problems

Before P1-A, `RunState` controlled status and identifiers, but `Agent.run` kept
independent locals for active Skill, attempted Skills, steps, Artifact linkage,
permission facts, and termination facts. ToolCalls had Trace events but no
strong lifecycle state machine. No versioned, hash-verified checkpoint contract
distinguished not-started, started-with-unknown-effect, and terminal calls.

## 5. RunContext Design

`minicode/runtime/run_context.py` defines the aggregate. It composes, rather than
duplicates, `RunState`. Controlled methods update important state, revisions are
monotonic, and public collection snapshots are tuples.

Actual authoritative scope:

- active Skill and activation transitions;
- ordered, deduplicated attempted Skills;
- completed Agent steps used by model context, planning, termination, memory, and
  returned `AgentRun`;
- one independent ToolCall ledger per run;
- Artifact references independent of prompt-budget retention;
- permission audit summary, termination result, context summary;
- checkpoint sequence, revision, and checkpoint degradation state.

`RunState` remains authoritative for `session_id`, `run_id`, `status`, failure
reason, and ID allocation. There is no second run-status field in `RunContext`.

## 6. ActiveSkillState Design

`ActiveSkillState` replaced the local active-Skill authority. It retains the
loaded `SkillDefinition` in memory for Context and Tool visibility while exposing
a reduced checkpoint snapshot.

Stable identity includes name, workspace-relative source, real Registry content
hash when available (or canonical definition hash), selection source, selected
step, monotonic activation revision, allowed Tools, permission/boundary, resource
inventory digest, token estimate, and UTC activation time.

The hash is recomputed from actual in-workspace source bytes or canonical
definition content; a caller-supplied/stale hash is not trusted. Full instructions
stay in memory and are omitted from checkpoints. A successful
reroute updates the same `RunContext`, records the old/new transition, preserves
ordered attempts, and writes `SKILL_REROUTED`.

## 7. ToolCall Ledger State Machine

The only normal transitions are:

```text
PROPOSED -> REJECTED
PROPOSED -> READY -> STARTED -> SUCCEEDED
                              -> FAILED
                              -> CANCELLED
```

Duplicate ToolCall IDs, illegal transitions, and terminal overwrite raise
explicit errors. Strict validation failures and collaboration/permission denials
are retained as `REJECTED`. A real Tool result becomes `SUCCEEDED` or `FAILED`.

Records store linked identities, canonical argument hash, redacted summary,
permission/risk and side-effect class, timestamps, terminal category, Artifact
IDs, result fingerprint, and stable idempotency key. They do not store raw
arguments, full output, private exceptions, Permit/Grant objects, or bearer values.

`STARTED` without a terminal record is classified by a pure method as
`UNKNOWN_EFFECT` with `retry_allowed=false`. P1-A never writes `UNKNOWN_EFFECT`
as a normal lifecycle status and never automatically retries it.

## 8. Checkpoint Schema

Schema version: **1**.

The snapshot includes checkpoint/run identity, integer sequence, boundary, UTC
time, authoritative run status, current step/max steps, redacted task preview and
hash, workspace identifier `.`, reduced Skill state, attempted Skills, ToolCall
ledger, Artifact refs, permission/termination/context summaries, previous
checkpoint ID, degradation flag, and payload hash.

Serialization is canonical UTF-8 JSON with sorted keys, compact separators,
stable enum strings, and timezone-aware UTC datetimes. Pickle is not used.
Unknown versions, corrupt JSON, invalid/non-UTC data, and hash mismatch fail with
structured error codes.

## 9. Checkpoint Persistence

`SQLiteCheckpointStore` reuses `.minicode/minicode.db` and adds
`run_checkpoints` through `CREATE TABLE IF NOT EXISTS`. It preserves existing
tables and adds primary key `checkpoint_id`, unique `(run_id, sequence)`, and a
run/sequence index.

`save`, `load`, `load_latest`, and `list_for_run` are implemented. `load_latest`
orders by integer sequence. Save uses `BEGIN IMMEDIATE` and rejects a sequence
less than or equal to the current maximum for that run while permitting gaps
after best-effort failures. The database connection remains private and the
existing best-effort POSIX `0600` mode is preserved.

## 10. Runtime Integration

`RuntimeSession` creates and injects the checkpoint store. `Agent.run` creates
one `RunContext`, exposes the completed context as `Agent.last_run_context` for
inspection, and reads active Skill/steps/attempt history from that aggregate.

The lifecycle sink is per run and is not a singleton. `ToolExecutor` remains
independent of CLI and performs the existing review/approval flow. The Agent
registers Artifact refs before the successful/failed Tool terminal checkpoint.
`AgentRun` remains compatible and only adds defaulted `checkpoint_degraded`.

## 11. Checkpoint Boundaries

Implemented boundaries:

- `RUN_STARTED`
- `SKILL_ACTIVATED`
- `SKILL_REROUTED`
- `TOOL_PROPOSED`
- `TOOL_STARTED`
- `TOOL_TERMINAL`
- `RUN_SUCCEEDED`
- `RUN_FAILED`
- `RUN_CANCELLED`

Behavior evidence verifies `TOOL_STARTED` is already durable when the real Tool
`run()` method begins. For executable Tools, Permit issuance still precedes that
boundary, while Gateway verification/atomic consumption still occurs immediately
before Sandbox execution. Ledger/checkpoint state never substitutes for a Permit.

## 12. Redaction and Security

The checkpoint builder recursively redacts the entire assembled snapshot; the
SQLite store applies the shared `Redactor` again and reseals the canonical hash.
`checkpoint_saved` Trace events carry only
identity/sequence/boundary/schema/hash/status and counts, not `payload_json`.
`checkpoint_failed` errors are redacted and do not override primary execution
results.

Persisted permission history is non-authorizing. A loaded checkpoint was used in
an integration test to attempt a direct `run_tests` call; without a new Permit it
failed closed with `execution_authorization_required`.

## 13. P0 Invariant Regression

Fresh P0 focused result:

```text
50 passed in 2.30s
exit 0
```

The executable Tool path still uses the current `ApprovalBroker`,
`AuthorizedExecutionGateway`, Permit verify-and-consume, and
`HardenedSubprocessSandbox`. No checkpoint can authorize execution.

## 14. Unit Test Results

P1-A unit coverage includes controlled RunContext mutation, stable Skill hashes,
body omission, activation revisions, ledger transitions/terminal protection,
`UNKNOWN_EFFECT`, idempotency binding, canonical JSON/hash checks, corrupt/unknown
schema handling, UTC enforcement, redaction, SQLite uniqueness, and latest load.

## 15. Integration Test Results

Fresh P1-A focused command result after review remediation:

```text
35 passed in 1.47s
exit 0
```

Integration tests use real Agent, Tool, Trace, Artifact, and SQLite paths. They
cover successful RuleBased runs, durable Tool-start ordering, Skill reroute and
slash-command provenance, permission and validation rejection, Tool failure,
Artifact refs, Agent exception, cancellation, checkpoint degradation without Tool
retry, non-restoration of execution authority, and analyzer/compressor/Artifact
post-result failure windows. The completion review found four Important issues;
all were reproduced with behavior tests and fixed before this result.

An independent read-only re-review of `cf9c527..294e817` found no remaining
Critical or Important issues and returned `Ready to merge: Yes`. It separately
verified P1-A 35 passed, P0 50 passed, full offline 402 passed, and range
`git diff --check`.

## 16. Full Test Result

Fresh complete offline result with all supported LLM environment variables unset:

```text
402 passed in 11.38s
exit 0
```

This is 35 tests above the accepted 367-test baseline.

## 17. Build and Compile Result

- `PYTHONPYCACHEPREFIX=<temporary> python3 -m compileall -q minicode`: exit 0.
- Temporary `git archive HEAD` source-copy build with
  `python3 -m build --no-isolation`: exit 0.
- Artifacts: `minicode-0.1.0.tar.gz` and
  `minicode-0.1.0-py3-none-any.whl`.
- Repository `build/` and `dist/` were not created.
- `git diff --check`: exit 0 before report creation.

Two initial wrapper invocations for compile/build were invalid because their shell
scripts contained literal `\\n`; both were rerun with real newlines and the
successful results above are the controlling evidence.

## 18. Smoke Result

Command:

```text
MINICODE_LLM_ENABLED=false python3 -m minicode run \
  "summarize this repo" --workspace <temporary-workspace> --no-memory
```

Result: exit 0, selected `repo_summary`, five successful read-only Tool steps,
and a successful final summary.

## 19. SQLite Evidence

The smoke run wrote 18 checkpoints with sequence `1..18` and 18 distinct
sequence values:

```text
RUN_STARTED       1
SKILL_ACTIVATED   1
TOOL_PROPOSED     5
TOOL_STARTED      5
TOOL_TERMINAL     5
RUN_SUCCEEDED     1
```

- SQLite mode: `600`.
- Payload marker counts for `ExecutionPermit`, `ApprovalGrant`, `permit_id`, and
  `synthetic-secret`: `0|0|0|0`.
- Trace scan for `payload_json`, `ExecutionPermit`, `ApprovalGrant`, `permit_id`,
  and `synthetic-secret`: no matches.

## 20. Changed Files

```text
M  README.md
A  docs/runtime_state_and_checkpoints.md
A  docs/superpowers/plans/2026-07-13-p1a-runtime-state.md
M  minicode/agent/loop.py
M  minicode/agent/models.py
M  minicode/agent/tool_executor.py
A  minicode/runtime/checkpoints.py
A  minicode/runtime/run_context.py
M  minicode/runtime/session.py
A  minicode/runtime/tool_ledger.py
A  minicode/runtime/tool_lifecycle.py
A  tests/test_active_skill_state.py
A  tests/test_checkpoints.py
A  tests/test_run_context.py
A  tests/test_runtime_checkpoint_integration.py
A  tests/test_tool_call_ledger.py
A  P1A_RUNTIME_STATE_FOUNDATION.md
```

## 21. Known Limitations

- Checkpoint persistence is best effort and not atomic with Tool effects.
- A crash after `TOOL_STARTED` and before `TOOL_TERMINAL` yields
  `UNKNOWN_EFFECT`, not a known failure.
- Checkpoint sequence can have gaps after failed save attempts; successful rows
  remain strictly monotonic and unique.
- `Agent.last_run_context` is in-process inspection state, not a recovery API.
- Redaction remains pattern/key based defense in depth.
- The current macOS backend remains `HARDENED_PROCESS`, without enforced network
  denial, read-only filesystem isolation, or writable overlay.

## 22. Explicitly Deferred Capabilities

Not implemented:

- CLI `resume`;
- automatic recovery, replay, or Tool retry;
- exactly-once Tool execution or distributed durability;
- semantic Context compression or LLM checkpoint summaries;
- Trace replay engine;
- MCP, RAG, BM25, embeddings, reranking, or LSP;
- multi-Agent runtime;
- Skill script execution;
- stronger Sandbox backend, network isolation, filesystem overlay;
- Artifact TTL/GC/quota;
- new model Provider or Prompt Cache.

## 23. P1-B Readiness

P1-B now has a versioned state contract, stable Skill identity/hash, explicit
Tool lifecycle evidence, recovery classification, Artifact linkage, and ordered
checkpoint persistence. A future recovery design must validate schema/hash and
Skill content, refuse automatic retry for `UNKNOWN_EFFECT`, and obtain new
authorization for every executable ToolCall.

P1-B has not started.

## 24. Evidence Index

- Aggregate and Skill state: `minicode/runtime/run_context.py:39`, `:155`, `:259`.
- Ledger and recovery classification: `minicode/runtime/tool_ledger.py:121`, `:275`.
- Checkpoint schema/store/service: `minicode/runtime/checkpoints.py:25`, `:73`,
  `:246`, `:367`.
- Product lifecycle sink: `minicode/runtime/tool_lifecycle.py:13`.
- Agent wiring and boundaries: `minicode/agent/loop.py:151-170`, `:572-750`,
  `:850`, `:982-998`.
- ToolExecutor ready/start ordering: `minicode/agent/tool_executor.py:392-418`.
- RuntimeSession store injection: `minicode/runtime/session.py:62-78`, `:127`.
- Unit tests: `tests/test_run_context.py`, `tests/test_active_skill_state.py`,
  `tests/test_tool_call_ledger.py`, `tests/test_checkpoints.py`.
- Product-path tests: `tests/test_runtime_checkpoint_integration.py:124-365`.
- Contract documentation: `docs/runtime_state_and_checkpoints.md`.

## 25. Machine-Readable JSON

```json
{
  "baseline": {
    "branch": "baseline/p0-security-accepted",
    "head": "0696c7eba0cff04f9d4cc02254dac4bc2db817e8"
  },
  "feature_branch": "feature/p1a-runtime-state",
  "commits": [
    "1f60ea3 feat(runtime): add structured run context and active skill state",
    "91ca180 feat(runtime): add tool call ledger and checkpoint contract",
    "d47378c feat(runtime): wire checkpointed tool lifecycle into agent runs",
    "497743b docs(runtime): document P1-A state and checkpoint boundaries",
    "cf9c527 docs(runtime): record P1-A verification evidence",
    "294e817 fix(runtime): harden checkpoint identity and sequencing"
  ],
  "capabilities": {
    "run_context": "IMPLEMENTED_AND_VERIFIED",
    "active_skill_state": "IMPLEMENTED_AND_VERIFIED",
    "tool_call_ledger": "IMPLEMENTED_AND_VERIFIED",
    "checkpoint_contract": "IMPLEMENTED_AND_VERIFIED_SCHEMA_V1",
    "checkpoint_persistence": "IMPLEMENTED_AND_VERIFIED",
    "checkpoint_loading": "IMPLEMENTED_AND_VERIFIED",
    "resume": "NOT_IMPLEMENTED",
    "replay": "NOT_IMPLEMENTED"
  },
  "security": {
    "permit_persisted": false,
    "grant_persisted": false,
    "checkpoint_can_authorize_execution": false,
    "redaction_applied": true,
    "p0_regression_passed": true,
    "isolation_level": "HARDENED_PROCESS"
  },
  "verification": {
    "p1a_focused": "35 passed in 1.47s",
    "p0_focused": "50 passed in 2.30s",
    "full_tests": "402 passed in 11.38s",
    "compileall": "PASS_EXIT_0",
    "build": "PASS_EXIT_0_SDIST_AND_WHEEL",
    "diff_check": "PASS_EXIT_0",
    "smoke": "PASS_EXIT_0_18_CHECKPOINTS_SEQUENCE_1_TO_18"
  },
  "known_limitations": [
    "best_effort_checkpoint_durability",
    "no_atomic_tool_checkpoint_transaction",
    "unknown_effect_is_not_auto_retryable",
    "no_resume_or_replay",
    "effective_isolation_is_hardened_process"
  ],
  "gate": "GO_WITH_LIMITATIONS"
}
```
