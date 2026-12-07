# Runtime State and Checkpoints

## 1. Purpose

`RunState` originally modeled the controlled run-status transition and allocated
session, run, step, model-call, and tool-call identities. It did not own the
active Skill, attempted Skills, Agent steps, ToolCall lifecycle, Artifact
references, permission history, termination result, or checkpoint sequence.
Those facts lived in `Agent.run` locals and could drift independently.

The state foundation supports later recovery work. It does not recover
or replay a run.

## 2. RunState and RunContext

`RunContext` composes the existing `RunState`; it does not copy `status`,
`session_id`, `run_id`, or ID allocation. `RunState` remains the only authority
for `created -> running -> succeeded|failed|cancelled`.

`RunContext` is the aggregate for:

- the task and normalized workspace identity used by the current in-memory run;
- the one active `ActiveSkillState` and ordered attempted-Skill history;
- immutable snapshots of accumulated `AgentStep` values;
- the per-run `ToolCallLedger`;
- `RunArtifactRef` values, independent of prompt-budget retention;
- a non-authorizing permission summary;
- the `RunTerminationState` decided by the existing `TerminationPolicy`;
- checkpoint sequence, revision, context summary, and degradation state.

State changes use methods such as `begin_step`, `append_step`, `activate_skill`,
`record_skill_attempt`, `add_artifact_ref`, `set_permission_summary`,
`terminate`, and `increment_checkpoint_sequence`. Public collection views are
tuples so callers cannot mutate the authoritative lists directly.

`RunContext` stores state only. It does not route Skills, call a model, execute a
Tool, approve an action, write a Trace, or access files.

## 3. ActiveSkillState

Only one Skill can be active. `ActiveSkillState` records:

- name and stable workspace-relative source identifier;
- stable definition/content hash;
- selection source and selected step;
- monotonic activation revision;
- allowed Tool names, permission, and boundary;
- resource inventory and its digest;
- estimated instruction tokens and activation time;
- an in-memory reference to the loaded `SkillDefinition`.

The definition hash is recomputed from the actual in-workspace Skill source bytes
when the source exists. Otherwise, it hashes canonical Skill-definition content.
It never trusts a caller-supplied hash field and never uses Python `repr`.

The in-memory state may retain full instructions. The checkpoint snapshot omits
the full body and persists only the stable source, hash, policy fields, allowed
Tools, resource digest, selection metadata, and token estimate. A later recovery
implementation can reload the source and compare its hash before mounting it.

Rerouting replaces the active state in the same `RunContext`, appends an explicit
transition, preserves ordered attempts, and increments activation revision. It
does not create a Skill stack.

## 4. ToolCallLedger

Every model-proposed ToolCall that enters Runtime handling receives a unique
record. Strict-schema failures and permission/collaboration denials remain in the
ledger instead of disappearing.

The only normal lifecycle is:

```text
PROPOSED -> REJECTED
PROPOSED -> READY -> STARTED -> SUCCEEDED
                              -> FAILED
                              -> CANCELLED
```

Duplicate IDs, illegal transitions, and terminal-state overwrite are rejected.
`READY` and `STARTED` are audit states, not execution authorization.

Records contain linked run/step/model identities, Tool name, canonical argument
hash, redacted argument summary, permission/risk and side-effect classification,
timestamps, terminal result category, Artifact IDs, result fingerprint, and a
stable idempotency key. The idempotency key binds `run_id`, `tool_call_id`, Tool
name, and normalized-arguments hash. It is evidence only; Tool backends do not
implement idempotent execution in this runtime.

Ledger records never contain raw arguments, full stdout/stderr, private exception
text, Approval Grant objects, Execution Permit objects, bearer values, or
replayable authorization.

### UNKNOWN_EFFECT

`UNKNOWN_EFFECT` is a recovery classification, not a normal persisted lifecycle
transition. A `STARTED` record without a terminal state means the process may
have stopped after invocation began but before Runtime recorded the outcome.
The runtime classifies that state as `UNKNOWN_EFFECT` with `retry_allowed=false`.

It must not be marked `FAILED` merely because the result is missing, and a future
recovery system must not retry it automatically. Retrying a workspace write or
code-execution Tool could repeat an effect that already happened.

## 5. Checkpoint Schema v1

`CheckpointSnapshot.schema_version` is `1`. A snapshot contains:

- checkpoint, session, run, sequence, boundary, and previous-checkpoint IDs;
- UTC creation time, authoritative run status, current step, and max steps;
- redacted task preview and task hash;
- workspace identifier `.` rather than an absolute user path;
- reduced active-Skill snapshot and attempted-Skill history;
- ToolCall ledger snapshot and structured Artifact references;
- non-authorizing permission and termination summaries;
- compact context-state metadata and checkpoint-degradation flag;
- canonical payload hash.

Serialization uses JSON, UTF-8, sorted keys, stable enum strings, explicit compact
separators, and timezone-aware UTC datetimes. Pickle is not used. The payload hash
is SHA-256 over the canonical redacted payload excluding the hash field itself.

Decode fails explicitly for corrupt JSON, an unknown schema version, invalid
schema data, non-UTC datetimes, or a payload/hash mismatch.

## 6. Checkpoint Boundaries

The current Agent path writes checkpoints at:

- `RUN_STARTED` after `RunState` enters `running`;
- `SKILL_ACTIVATED` after initial Skill activation;
- `SKILL_REROUTED` after a successful replacement;
- `TOOL_PROPOSED` after a ToolCall enters the ledger;
- `TOOL_STARTED` after review/consent and Permit issuance, immediately before
  the Registry/Gateway invoke path;
- `TOOL_TERMINAL` after success/failure or when a call is rejected;
- `RUN_SUCCEEDED`, `RUN_FAILED`, or `RUN_CANCELLED` after the authoritative
  `RunState` reaches the corresponding terminal status.

For executable Tools, the security order remains:

```text
strict normalization
-> collaboration and permission review / consent
-> ApprovalBroker issues a fresh Permit
-> ledger READY
-> ledger STARTED + TOOL_STARTED checkpoint
-> AuthorizedExecutionGateway verifies and atomically consumes the Permit
-> ExecutionSandbox
-> ToolResult
-> ledger terminal state + TOOL_TERMINAL checkpoint
```

The ledger and checkpoint do not replace the Permit. A checkpoint write failure
cannot count as approval and cannot bypass the Gateway.

## 7. SQLite Persistence

`SQLiteCheckpointStore` uses the existing `.minicode/minicode.db`. It adds
`run_checkpoints` with `checkpoint_id` as primary key, unique `(run_id,
sequence)`, and a run/sequence index. Initialization uses `CREATE TABLE IF NOT
EXISTS` and does not clear or rebuild existing Memory, Artifact, permission, or
Trace-run tables.

`save`, `load`, `load_latest`, and `list_for_run` expose checkpoint operations
without exposing the SQLite connection to Agent code. `load_latest` orders by
integer sequence. Save starts an immediate transaction and rejects a sequence
less than or equal to the current maximum for that run; gaps remain valid after
best-effort failures. Writes preserve the existing best-effort POSIX `0600`
database mode.

## 8. Redaction and Persisted Fields

The checkpoint builder applies the shared `Redactor`. The SQLite store applies it
again as defense in depth and reseals the canonical hash after redaction. Trace
events contain checkpoint identity, sequence, boundary, schema/hash, run status,
Skill name, Tool status counts, and Artifact count; they do not contain the full
payload.

Checkpoint payloads may contain hashes, sanitized summaries, stable status/reason
codes, Artifact IDs, isolation labels, and capability summaries. They do not
contain:

- raw task, Tool arguments, Tool output, or subprocess stdout/stderr;
- full Skill instructions or Artifact bodies;
- API keys, cookies, passwords, tokens, private keys, or environment values;
- Approval Grant or Execution Permit objects;
- Permit/Grant bearer values, Broker state, or recoverable authorization.

Permission history means only that a past decision occurred. It is not permission
for a future call. Loading a checkpoint cannot issue or reconstruct a Permit; a
new executable ToolCall must pass current review and obtain a fresh Permit.

## 9. Failure Semantics

Checkpoint persistence is best-effort durability. A save failure records
a redacted `checkpoint_failed` Trace event, sets `checkpoint_degraded=true`, and
preserves the original Agent/Tool result and in-memory ledger. Runtime does not
retry the Tool, turn a failure into success, or replace the primary exception.

The `TOOL_STARTED` boundary is the exception, because it is the durable evidence
that a Tool may have produced side effects. If that save fails, a crash would
leave no record that an effect-bearing action could have occurred, so the
runtime fails closed: the side-effecting call is not invoked, the ledger
receives the terminal `FAILED` record with error code
`started_checkpoint_not_durable`, and the run cannot report success. Read-only
calls carry no side effect to lose, so they may still execute while the
durability loss stays visible as `checkpoint_degraded=true`. This bound also
means the previously reachable crash window "STARTED not persisted, tool
already ran, process died" no longer exists: recovery can never observe a
side-effecting call whose STARTED boundary was silently dropped.

Once `ToolExecutor` has returned a real `ToolResult`, analyzer, compressor,
Agent-step, or Artifact-linking failures cannot leave that ToolCall in `STARTED`.
The lifecycle records the known success/failure terminal state before propagating
the post-processing exception and writing the run-failure checkpoint.

The runtime does not claim that Tool execution and checkpoint persistence are one
transaction. A crash between a durable `TOOL_STARTED` and `TOOL_TERMINAL` is
evidence for `UNKNOWN_EFFECT`, not proof of failure or safe retry.

## 10. Security Invariants

- Executable Tools still require `AuthorizedExecutionGateway`.
- `ApprovalBroker` remains the source of fresh, single-use Permits.
- Permit verification and consumption still happen before Sandbox execution.
- `approved=True`, ledger state, or checkpoint history cannot authorize a Tool.
- Checkpoints and Trace use the shared Redactor.
- Subprocess observations remain redacted before model context.
- The current truthful effective isolation remains `HARDENED_PROCESS`; the state layer adds
  no network deny, read-only filesystem, overlay, or stronger sandbox backend.

## 11. Supported and Deferred Work

Supported now:

- write versioned checkpoints;
- load one checkpoint, the latest checkpoint, or all checkpoints for a run;
- inspect lifecycle and recovery evidence programmatically.

Not supported now:

- CLI `resume`;
- automatic recovery or replay;
- automatic retry of interrupted Tools;
- exactly-once Tool execution;
- crash-safe Tool/checkpoint transactions;
- distributed durability;
- semantic context summaries generated by an LLM.

Future work may build recovery planning and replay-safe orchestration on this contract.
It must verify Skill hashes, treat `UNKNOWN_EFFECT` as non-retryable by default,
and require current authorization for every new executable ToolCall.
