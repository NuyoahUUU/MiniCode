# P1-C1 Observability Foundation

## Outcome

P1-C1 provides the minimum typed telemetry needed by the approved offline Eval
contract. It does not provide an Eval runner, datasets, metrics, a regression
gate, a Dashboard, or a real-Provider Eval path.

The implementation order is:

```text
typed Trace schema v2
        -> runtime authority projections
        -> read-only Eval evidence API
        -> telemetry contract validation
```

## Authority boundary

Trace is an observation of runtime state, not a source of business truth.

| Eval concern | Authoritative source | Trace role |
|---|---|---|
| Skill selection and reroute | `RunContext` active Skill, attempts, and transitions | Projection completeness |
| Tool selection and execution | `ToolCallLedger` | Lifecycle and correlation projection |
| Recovery safety | `RecoveryAssessment` | Optional projection validation only |
| Checkpoint sequence | Checkpoint snapshots and `RunContext.checkpoint_sequence` | Persistence-boundary projection |
| Runtime outcome | `RunState` and `RunContext.termination` | Run lifecycle projection |

A valid Trace cannot change a run status, authorize a Tool, restore a Grant or
Permit, or make a RecoveryAssessment safe. The validator is read-only and only
reports differences.

## Trace schema v2

Every v2 line has this strict envelope:

```text
schema_version = 2
event_id
event_sequence
session_id
run_id
event_type
timestamp
step_id? / model_call_id? / tool_call_id?
duration_ms?
typed payload
```

`TraceEventV2` is a Pydantic discriminated union on `event_type`. Every payload
is event-specific, frozen, and configured with `extra="forbid"`. The writer
rejects arbitrary dictionaries and payload/event mismatches. A deterministic
Clock and event-ID factory can be injected for tests.

The codec can decode historical unversioned Trace v1 lines for inspection. It
does not fabricate v2 IDs, durations, correlations, or typed recovery metadata.

### Event families

- Run: `run.started`, `run.completed`, `run.failed`, `run.cancelled`
- Model: `model.started`, `model.completed`
- Skill: `skill.discovered`, `skill.selected`, `skill.loaded`, `skill.rerouted`
- Tool: `tool.proposed`, `tool.started`, `tool.completed`, `tool.failed`,
  `tool.rejected`, `tool.cancelled`
- Permission: `permission.requested`, `permission.granted`, `permission.denied`
- Context: `context.built`, `context.compacted`
- Checkpoint and recovery: `checkpoint.created`, `checkpoint.failed`,
  `recovery.assessed`, `continuation.plan_created`
- Bounded diagnostics: `runtime.notice`

Tool event payloads are projected from `ToolCallLedger` records. They carry the
Tool name, ledger state, a normalized-argument hash, a sanitized argument
summary, side-effect classification, terminal result category, stable error
data, and Artifact IDs as applicable. Model completion carries monotonic
duration and separates estimated, provider, mixed, and unavailable token-usage
sources. The current Agent integration emits estimated token counts.

## Persistence policy

The Trace writer runs the shared `Redactor` and then validates the sanitized
event against the same typed schema before writing canonical JSONL.

P1-C1 does not persist these values in Trace:

- task text, prompt text, reasoning, final-answer text;
- full Tool arguments or Tool output;
- Artifact body, Memory body, or Skill resource body;
- Approval Grant IDs, Execution Permit IDs, or the objects themselves;
- raw collaboration plans, recovery authorization, or executable continuation
  instructions.

`context.compacted` records only revision, Tool and Artifact identity, and size
counts. `skill.loaded` records the effective registered Tool names, while the
declared Skill ceiling remains authoritative in `RunContext`.

## Eval evidence API

`minicode.eval.evidence` exposes typed, read-only evidence builders:

- Skill evidence from `RunContext`;
- Tool evidence from `ToolCallLedger`;
- Recovery evidence from `RecoveryAssessment`;
- Runtime evidence from `RunContext` and `RunState`.

The collector has no Trace input. This prevents offline Eval from silently
turning telemetry into business authority.

The stable first contract identifier is:

```text
runtime_contract_version = minicode-runtime-contract-v1
```

`EvalDatasetManifest` requires this field before future C2 cases can be
evaluated. The typed `EvalCaseResult` state contract includes `PASSED`,
`FAILED`, `ERROR`, and `SKIPPED`; a skipped case requires a structured reason.
Evidence collection also returns a typed `SKIPPED` result with a stable reason
when a required capability is unavailable.

## Telemetry Contract Validation

`TelemetryContractValidator` accepts decoded events plus authoritative runtime
objects and produces a typed `PASSED`, `FAILED`, or `SKIPPED` report. It checks:

1. Run lifecycle: one start and the expected terminal projection, ordering,
   counts, status, termination reason, and final-answer/Artifact summary. A
   lease/setup failure before any checkpoint, Tool, or Agent step is represented
   by an authoritative failed `RunContext` plus `run.failed`, without fabricating
   `run.started`.
2. Tool lifecycle: the exact projection of each final ledger record, including
   `PROPOSED -> REJECTED` or
   `PROPOSED -> STARTED -> SUCCEEDED|FAILED|CANCELLED` telemetry.
   `READY` remains a ledger state and has no separate Trace event.
3. Checkpoint sequence: every attempted sequence is represented by
   `checkpoint.created` or `checkpoint.failed`, and created projections match
   the complete caller-supplied authoritative snapshot set by ID, schema,
   boundary, status, and payload hash.
4. Event correlation: session, run, step, model-call, and ToolCall identities
   agree with `RunContext` and `ToolCallLedger`; the Trace event sequence is
   contiguous for the supplied run slice. Tool, permission, compacted-context,
   and Tool-executor diagnostic events fail validation when a required
   ToolCall correlation is missing or absent from the ledger.

Validation never repairs or rewrites Trace or runtime state. Trace v1 is still
inspectable but cannot pass the v2 telemetry contract.

## P1-C2 boundary

P1-C2 may add versioned fixture manifests, deterministic adapters, metrics,
reports, and the offline regression gate. Its first metric slice is limited to:

- Skill accuracy, precision, recall, and false-trigger rate;
- Tool sequence accuracy, argument validity, and permission violations;
- Recovery false-allow and false-block correctness;
- Runtime outcome, steps, Tool calls, and checkpoint count.

P1-C1 does not implement those metrics or execute Eval cases. It also does not
implement a Dashboard, Trace browser, online Eval, LLM judge, real Provider
Gate, resume, replay, continuation execution, MCP, RAG, Memory lifecycle, or
multi-agent behavior.
