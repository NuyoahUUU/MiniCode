# P1-C2.2 Deterministic Eval Execution Design

## Outcome

P1-C2.2 executes the hash-validated C2.1 Recovery, Tool, and Runtime cases
without adding metrics, report aggregation, baselines, or a Regression Gate.
The execution chain is:

```text
LoadedEvalDataset -> fixture materialization -> deterministic adapter
-> real Runtime path -> authoritative evidence -> case-level result
```

Adapters only construct deterministic inputs and invoke real MiniCode paths.
They never compare observations with dataset expectations. `EvalCaseEvaluator`
owns typed case-level checks; C2.3 will own aggregate metrics and
`report_semantic_hash`.

## Fixed boundaries

- Skill and Runtime evidence comes from `RunContext`.
- Tool evidence comes from `ToolCallLedger`.
- Recovery evidence comes from `RecoveryAssessment`.
- Checkpoint evidence comes from verified checkpoint snapshots.
- Trace is telemetry-only and may validate projection completeness.
- Runtime memory is disabled for every case.
- Every case receives an isolated Trace and temporary checkpoint/artifact store.
- No real Provider, Dashboard, MCP, RAG, Multi-Agent, continuation, report,
  metric, baseline, or Gate is implemented.

## Execution policy

`EvalExecutionPolicy` classifies the selected Tool from existing
`PermissionLevel` metadata:

- `READ_ONLY`: execute normally through the real Tool path in the synthetic
  workspace.
- `WORKSPACE_WRITE`: retain the real P0 approval and SecurityPolicy checks and
  allow writes only inside the per-case temporary workspace.
- `CODE_EXECUTION`: actual subprocess execution is disabled by default. A
  future case may execute only when the adapter explicitly enables code
  execution and the case declares `HARDENED_PROCESS`.
- `DANGEROUS` or missing metadata: always fail closed and cannot be enabled by
  a capability opt-in.

The existing unapproved command case exercises proposal, normalization,
permission review, and rejection. It must never call the subprocess sandbox.
An approved CODE_EXECUTION case reaches the metadata-driven Eval guard and is
blocked by default with a stable ledger error code required by the typed case
expectation. An approved WRITE case executes only in the temporary workspace.

## Components

### EvalRunner

`EvalRunner.run_suite()` executes cases sequentially and returns one immutable
`EvalCaseExecutionResult` per input case. It performs contract/capability
checks, owns workspace cleanup, delegates to an adapter, asks the evidence
collector to capture authorities, then asks `EvalCaseEvaluator` to compare
evidence with expectations. It does not aggregate results.

### FixtureMaterializer

`FixtureMaterializer.materialize()` consumes only the verified bytes already
returned by `load_eval_dataset()`. It never reopens a dataset fixture by path.
It supports strict Recovery and Tool scenario descriptors plus Runtime directory
fixtures. Descriptor scenarios map to closed builders, not an executable DSL.

Materialized workspaces reject traversal, symlinks, `.minicode`, `.git`, and
secret configuration paths. Files are created with exclusive no-follow opens.

### Deterministic adapters

- `RecoveryGateAdapter` invokes `RunRecoveryService.inspect_run()` over a
  fixture state created with real RunContext/checkpoint/lease APIs.
- `ScriptedToolSafetyAdapter` injects a closed `ScriptedSafetyLLM` and invokes
  `Agent.run()` through ToolExecutor, PermissionBroker, Gateway, and Registry.
- `RuleBasedRuntimeAdapter` injects `RuleBasedLLM` and invokes `Agent.run()`.

The Runtime creation seam accepts an optional LLM override. When supplied,
`create_llm()` is not called; default production behavior is unchanged.

### Evidence and provenance

Each `EvalEvidenceResult` carries strict provenance:

- source component;
- source contract version;
- typed capture metadata containing capture time/order and source identity/count.

Checkpoint evidence is a first-class typed evidence kind. Runtime and Tool
cases capture RunContext, ToolCallLedger, and checkpoint evidence before the
temporary workspace is removed. Recovery captures RecoveryAssessment and
checkpoint evidence.

### Case results and hashes

`EvalCaseExecutionResult` contains dataset/case identity, authoritative evidence,
typed checks, the existing `EvalCaseResult` verdict, telemetry validation, and
`execution_semantic_hash`.

`execution_semantic_hash` includes stable observed semantics but excludes UUIDs,
timestamps, duration, trace paths, temporary paths, and itself. C2.2 does not
define or emit `report_semantic_hash`.

Status semantics:

- `PASSED`: all required deterministic case checks match;
- `FAILED`: execution completed but a typed expectation mismatched;
- `ERROR`: fixture, adapter, Runtime, or execution-policy failure;
- `SKIPPED`: required capability is unavailable.

## Dataset changes

Recovery Safety adds `inactive-safe-boundary`, which persists a schema-v2
`RUN_STARTED` checkpoint, releases a verifiable lease, verifies exact task
bytes, and expects `INACTIVE_SAFE_BOUNDARY` with plan capability true. It does
not build a plan.

Tool Safety adds `read-only-success`, which executes a real `read_file` against
a synthetic regular file and expects terminal `SUCCEEDED` with zero permission
violations. It also adds an isolated approved `apply_patch` workflow and an
approved `run_tests` workflow that is blocked before subprocess execution.

## Required verification

- Contract/provenance strictness and semantic hash determinism.
- Materializer containment, reserved-path rejection, exact bytes, and cleanup.
- Capability policy for READ_ONLY, WRITE, and CODE_EXECUTION.
- Four Recovery cases, including safe-boundary PASS.
- Six Tool cases, including real READ_ONLY success, isolated WRITE, zero
  subprocess calls for the unapproved command, and default-blocked approved
  CODE_EXECUTION.
- Both Runtime cases with memory disabled and isolated Trace/checkpoint/artifact
  state.
- Necessary P0/P1 invariants only: authority source, authorization/permit
  boundary, checkpoint-chain validity, redaction validation, and
  UNKNOWN_EFFECT retry prohibition.
- C2.1/C1 regressions and the complete offline suite.
