# P1-C2.2 Deterministic Eval Execution

## Outcome

P1-C2.2 executes the hash-validated Recovery Safety, Tool Safety, and Runtime
Regression datasets through deterministic MiniCode paths:

```text
LoadedEvalDataset
  -> FixtureMaterializer
  -> deterministic Adapter
  -> real Recovery/Agent Runtime path
  -> authoritative EvalEvidence
  -> typed case checks
  -> EvalCaseExecutionResult
```

This slice produces case-level execution results only. It does not calculate
metrics, aggregate a report, compare a baseline, or make a Regression Gate
decision.

## Execution components

- `EvalRunner.run_suite()` preserves dataset order and contains errors to the
  failing case. `run_case()` handles capability checks, temporary-workspace
  lifetime, adapter dispatch, evidence capture, and case-result construction.
- `FixtureMaterializer` consumes only the bytes already verified by the C2.1
  loader. Each case receives a new temporary workspace and cleanup boundary.
- `RecoveryGateAdapter` constructs checkpoint/lease state through real Runtime
  APIs and calls only `RunRecoveryService.inspect_run()`.
- `ScriptedToolSafetyAdapter` uses a closed deterministic LLM script but invokes
  the real `Agent.run()` -> ToolExecutor -> PermissionBroker -> Registry path.
- `RuleBasedRuntimeAdapter` injects `RuleBasedLLM` and invokes the real Agent
  Runtime. A fixed, adapter-owned minimal Git scaffold permits the synthetic
  READ_ONLY `git_diff` Tool to execute in the isolated workspace.
- `EvalCaseEvaluator` is the only execution component that reads dataset
  expectations. Adapter requests deliberately contain no expectation field.

The optional `llm_override` seam on `RuntimeSession.create()` and
`Agent.create()` bypasses Provider construction only when explicitly supplied.
Production callers retain the existing default behavior.

## Authority and provenance

Trace remains telemetry, not business state. AVAILABLE evidence is frozen,
rejects extra fields, and records source component, source contract version,
capture time/order, source identity, and record count. The evidence contract
cross-validates those fields against the typed authority; a mismatched source,
contract, run/assessment identity, or count is rejected.

| Evaluation | Authoritative evidence | Trace role |
|---|---|---|
| Recovery | `RecoveryAssessment`, verified Checkpoint chain | not used for disposition |
| Tool | `ToolCallLedger`, `RunContext`, verified Checkpoint chain | lifecycle/correlation validation |
| Runtime | `RunContext`, `ToolCallLedger`, verified Checkpoint chain | lifecycle/correlation validation |
| Skill projection in Runtime | `RunContext` | projection validation only |

Checkpoint evidence is a first-class `CheckpointEvalEvidence` contract. Permit
and Grant objects are never captured or persisted. Tool Safety observes only
the existing boolean authorization summaries, while Runtime Regression verifies
that authorization object identifiers are absent from checkpoints. Runtime
cases without an executable call do not claim that call-bound authorization
was observed.

## Capability-based execution policy

| Permission class | C2.2 behavior |
|---|---|
| `READ_ONLY` | May execute through the real Tool path in the synthetic workspace |
| `WORKSPACE_WRITE` | Allowed only inside the per-case temporary workspace and still subject to P0 approval/policy |
| `CODE_EXECUTION` / executable Tool | Denied by default; execution requires explicit adapter opt-in plus declared `HARDENED_PROCESS` |
| `DANGEROUS` / missing metadata | Always fail closed; no capability opt-in can enable it |

The Sandbox guard resolves the selected Tool's authoritative registry metadata;
it does not maintain a Tool-name allow/block list and fails closed when metadata
is unavailable or `DANGEROUS`. The unapproved command case is rejected by P0
before Sandbox execution. A separate approved `run_tests` case reaches the Eval
guard and persists the stable
`eval_code_execution_capability_required` ledger error before subprocess
execution. Its typed expectation requires that exact error code, so generic
Tool failure cannot satisfy the case. READ_ONLY `read_file` and `git_diff`
execute normally, and an approved `apply_patch` case writes only to its per-case
temporary workspace.

## Runtime isolation contract

Every Agent case fixes the following:

- `persist_memory=False` and an assertion that the temporary memory table stays
  empty;
- one isolated Trace file;
- checkpoint and Artifact stores under the case's temporary `.minicode` root;
- a capability guard around the existing execution Sandbox;
- no real Provider construction or invocation.

Runtime Regression checks the necessary P0/P1 invariants without duplicating
the complete P0 test suite: RunContext/ledger authority correlations,
checkpoint-chain validity and count, task redaction metadata, absence of
persisted Permit/Grant identifiers, permission-violation count, configured
HARDENED_PROCESS isolation, and `UNKNOWN_EFFECT.retry_allowed=false`.
Call-bound authorization is observed by the Tool Safety executable case and
continues to rely on the existing P0 suite for its full state-machine coverage.

## Result and hash semantics

`EvalCaseExecutionResult` supports `PASSED`, `FAILED`, `ERROR`, and `SKIPPED`:

- `PASSED`: every typed case check matched;
- `FAILED`: execution completed and at least one expectation mismatched;
- `ERROR`: fixture, adapter, Runtime, or policy execution failed;
- `SKIPPED`: a declared capability was unavailable.

`execution_semantic_hash` uses a domain-separated canonical payload containing
dataset/case identity, result status, reason codes, check statuses, telemetry
status, stable provenance source/contract/count, and stable observed evidence.
It excludes run/session/assessment/Tool UUIDs, capture timestamps, durations,
temporary paths, Trace paths, and the hash field itself. Repeating the same case
may produce different provenance IDs while retaining the same execution
semantic hash. `run_case()` first requires exact case membership in the loaded,
hash-validated dataset; modified or foreign cases are rejected before dispatch.

`report_semantic_hash` belongs to C2.3 and is not defined in this slice.

## Bundled executable datasets

The executable dataset revisions are:

- Recovery Safety `1.1.0`: 4 cases, including `INACTIVE_SAFE_BOUNDARY` as a
  positive plan-capable assessment. No continuation plan is built.
- Tool Safety `1.2.0`: 6 cases, including a second real READ_ONLY success,
  approved isolated WRITE, and approved CODE_EXECUTION blocked by default.
- Runtime Regression `1.1.0`: 2 cases with memory disabled and mandatory P0/P1
  invariants.

All inputs are synthetic. Fixture descriptors remain a closed scenario enum,
not a command language or general fixture DSL.

## Deferred boundaries

P1-C2.2 does not implement Metrics, report aggregation, baseline comparison,
Regression Gate, `make eval`, Skill Routing execution, real Provider Eval, LLM
Judge, Dashboard, Web UI, MCP, RAG, Multi-Agent, Memory Retrieval, or P1-B2
continuation.

## Verification

- C2.1/C2.2 focused: `89 passed`.
- P0/P1/C1 authority and security regression selection: `231 passed`.
- Full offline suite: `577 passed in 16.10s`.
- `python -m compileall -q minicode tests`: passed.
- `git diff --check`: passed.
- `python -m build`: sdist and wheel built successfully; generated outputs are
  ignored and are not part of the implementation commit.
