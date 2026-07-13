# P1-B1 Safe Recovery Gate

## 1. Executive Summary

P1-B1 is implemented on local branch `feature/p1b1-recovery-gate`. The gate is
**GO_WITH_LIMITATIONS**.

MiniCode can now answer whether a persisted run has the verified evidence needed
to prepare a future continuation. It reports the run's activity, checkpoint-chain
integrity, `UNKNOWN_EFFECT` calls, Skill/Artifact/task drift, missing evidence,
blockers, and stable disposition. A safe assessment may produce a deterministic
`ContinuationPlan` whose `executable` field is always false.

P1-B1 does not resume a run, call a recovery model, execute a recovery Tool,
restore authority, or create a continuation run. P1-B2 has not started.

## 2. Starting Baseline

The implementation started from the verified, clean P1-A state:

| Fact | Value |
|---|---|
| Repository | `/Users/sunliang/Documents/Playground/MiniCode` |
| Branch | `feature/p1a-runtime-state` |
| HEAD | `fdcb617a032b41b7d54a3ade162066ae42eb6494` |
| Working tree/index | clean/empty |
| P1-A gate | `GO_WITH_LIMITATIONS` |
| Isolation | `HARDENED_PROCESS` |
| P1-A focused | 35 passed, 0 failed, 0 skipped, 1.64s |
| P0 focused | 50 passed, 0 failed, 0 skipped, 2.77s |
| Full offline | 402 passed, 0 failed, 0 skipped, 15.00s |

The annotated local tag `p1a-runtime-state-accepted-20260713` points to the
accepted P1-A HEAD. No branch or tag was pushed.

## 3. Branch and Commit History

The branch was created only after the baseline check. The first branch commit is
the required design-only checkpoint.

| Commit | Message | Scope |
|---|---|---|
| `4736ce4` | `docs(runtime): checkpoint P1-B1 recovery gate design` | Design, interfaces, acceptance criteria only |
| `6a6e4b7` | `feat(runtime): add checkpoint v2 and activity leases` | Schema v2, task verifier, POSIX lease |
| `9a2c527` | `feat(runtime): verify checkpoint chains read-only` | Read-only snapshot and chain verifier |
| `b81a09e` | `feat(runtime): assess recovery and build safe plans` | Dependency checks, assessment, plan |
| `55223e7` | `feat(cli): wire read-only recovery inspection` | Agent lease lifecycle and `runs` CLI |
| `c4de783` | `docs(runtime): document P1-B1 recovery boundaries` | README and recovery contract |
| `82a737a` | `fix(cli): redact recovery outputs consistently` | Review remediation and regressions |

`82a737a1d7ea9b5558149b0fbbc60c54e39722a4` is the verified implementation and
documentation HEAD before adding this evidence report. The final report-containing
commit is recorded in the final handoff; a Git commit cannot embed its own object
ID in its content.

## 4. Recovery Threat Model

The gate fails closed against:

- stale database status that does not prove whether a process still owns a run;
- deleted/replaced lease paths while another process holds an old inode;
- symlink, non-regular-file, metadata, containment, and identity attacks;
- corrupt, incomplete, reordered, relinked, mixed-schema, or regressed checkpoints;
- `STARTED` Tool calls whose effect is unknown;
- changed, missing, escaping, or unreadable Skill and Artifact dependencies;
- missing, byte-different, sensitive, oversized, or invalid-UTF-8 task input;
- treating a checkpoint, assessment, plan, ledger, historical permission, PID, or
  metadata as current Tool authorization.

The result is a local time-point judgment. It is not a distributed lock or a
durable reservation after assessment returns.

## 5. Run Activity Lease

`RunLeaseManager` uses `fcntl.flock` on POSIX. A validated run ID determines the
filename under `.minicode/leases`. Acquire and inspect descriptor-walk the
workspace directories, request `O_NOFOLLOW`/`O_CLOEXEC`, reject directory/file
symlinks, use `fstat`, require a single-link regular lease file, and record
device/inode identities in schema v2.

Recovery semantics are deliberately conservative:

- expected lease identity valid and lock contended: `ACTIVE`;
- expected lease identity valid and an inspection lock acquired: `INACTIVE`;
- path missing/replaced, metadata corrupt, symlink/non-regular object, unsafe
  directory, identity mismatch, or safe-open failure: `UNKNOWN`.

`INACTIVE` is held as a short inspection lock through chain, Skill, Artifact, and
task verification, then directory entries and the held descriptor are
revalidated. The old-inode replacement behavior test returns `UNKNOWN`, not
`INACTIVE`, and blocks plan generation.

Lease metadata contains no task, Tool argument/output, Skill body, Permit, Grant,
secret, descriptor, or OS handle. Mode is best-effort `0600`.

## 6. Lease Capability Matrix

| Platform/backend | Normal Agent run | Activity proof | Process death | Plan |
|---|---|---|---|---|
| POSIX `POSIX_FLOCK` | Enabled | Reliable for the verified local inode at inspection time | OS releases lock; behavior tested for exit and terminate | Allowed only if `INACTIVE` and every other gate passes |
| Non-POSIX `UNAVAILABLE` | Enabled | `UNKNOWN`; no reliable lease claim | Not claimed | Always blocked |

Lease existence, PID, timestamps, hostname, and metadata never prove activity by
themselves.

## 7. Checkpoint Chain Verification

The verifier reads raw SQLite envelopes and payload text in one read-only
transaction and validates:

1. checkpoint presence, start sequence, uniqueness, strict monotonicity,
   continuity, and immediate previous-ID links;
2. homogeneous supported schema, valid JSON/model, canonical SHA-256, UTC-aware
   timestamps, and row/payload identity equality;
3. session/run identity, boundary/status consistency, terminal-boundary closure,
   and no terminal-to-running regression;
4. Tool records cannot disappear, change identity, regress state, or overwrite a
   terminal state;
5. active-Skill revisions cannot regress or change identity/hash at one revision;
6. Artifact refs cannot disappear or change type/fingerprint;
7. checkpoint sequence and `context_revision` cannot regress.

Issues contain stable codes and narrow checkpoint identities, not payloads or
sensitive bodies. Verification never repairs or modifies the database.

## 8. Checkpoint Schema Compatibility

The writer is upgraded to schema v2 because v1 lacks three non-derivable safety
facts: lease capability/identity, the conservative exact-task verifier contract,
and explicit context revision.

The codec still decodes v1 explicitly. V1 is inspect-only: no recovery metadata
is fabricated and no checkpoint is migrated in place. Homogeneous v2 is required
for a plan. Mixed v1/v2 chains and unknown versions fail closed with an
unsupported-schema disposition.

## 9. RecoveryDisposition

The stable dispositions are:

- activity: `ACTIVE_RUN`, `INACTIVE_SAFE_BOUNDARY`,
  `INACTIVE_ACTIVITY_UNKNOWN`;
- integrity/boundary: `BLOCKED_UNKNOWN_EFFECT`,
  `BLOCKED_CORRUPT_CHECKPOINT_CHAIN`, `BLOCKED_UNSUPPORTED_SCHEMA`,
  `BLOCKED_UNSAFE_BOUNDARY`;
- Skill: `BLOCKED_SKILL_MISSING`, `BLOCKED_SKILL_DRIFT`,
  `BLOCKED_SKILL_SOURCE_INVALID`;
- Artifact: `BLOCKED_ARTIFACT_MISSING`, `BLOCKED_ARTIFACT_DRIFT`,
  `BLOCKED_ARTIFACT_INVALID_PATH`, `BLOCKED_ARTIFACT_UNREADABLE`;
- task: `BLOCKED_TASK_UNVERIFIED`, `BLOCKED_TASK_MISMATCH`,
  `BLOCKED_TASK_SENSITIVE_UNVERIFIABLE`;
- terminal/absence: `NOT_RESUMABLE_SUCCEEDED`,
  `NOT_RESUMABLE_NO_CHECKPOINT`, `RUN_NOT_FOUND`.

Corrupt/unsupported chain outcomes take precedence over dependency guesses;
active/unknown activity takes precedence over planning; warnings never erase a
blocker.

## 10. RecoveryAssessment

The immutable assessment records the source run/checkpoint, activity, chain
summary, schema, safe-boundary flag, `UNKNOWN_EFFECT` calls, Skill/Artifact/task
verification, ledger counts, terminal Tool summaries, attempted Skills,
termination/permission summaries, evidence sources, blockers, warnings, and
disposition.

`can_prepare_continuation_plan` is computed, not accepted from a caller. It is
true only for `INACTIVE_SAFE_BOUNDARY` with no blockers. Assessment JSON is
redacted, contains no task body, and is not persisted to a new table.

Evidence sources are the existing `trace_runs` row, checkpoint envelopes and
canonical hashes, v2 lease identity/flock, current Skill/Artifact files, Artifact
metadata, and caller-provided in-memory task bytes.

## 11. Safe Boundary Rules

Candidate safe boundaries are `RUN_STARTED`, `SKILL_ACTIVATED`,
`SKILL_REROUTED`, `TOOL_PROPOSED`, `TOOL_TERMINAL`, `RUN_FAILED`, and
`RUN_CANCELLED`.

`TOOL_STARTED` is unsafe. `RUN_SUCCEEDED` is intentionally not resumable. A
candidate boundary becomes plan-capable only with an inactive verified lease,
valid homogeneous-v2 chain, no unknown effect, matching Skill/Artifacts, and a
verified task.

## 12. Skill Drift Verification

Recovery accepts only a trusted workspace-relative Skill source under
`.minicode/skills`. It never opens an arbitrary checkpoint path.
`SkillRegistry(read_only=True)` does not provision built-ins. The current
`SKILL.md` bytes are opened within trusted roots and compared with the P1-A
definition hash.

`MATCH` and `NOT_APPLICABLE` may pass. `MISSING`, `DRIFTED`, `SOURCE_INVALID`,
and unreadable/not-checked evidence block. Full Skill instructions never enter
assessment or plan output.

## 13. Artifact Verification

The canonical path is derived from validated `artifact_id`; the database path is
only compared and is never trusted as the open target. Recovery descriptor-walks
`.minicode/artifacts`, rejects directory/file symlinks, opens with no-follow and
close-on-exec flags, requires a regular file from `fstat`, and streams SHA-256
from that same descriptor.

The actual stored-byte digest must equal both checkpoint fingerprint and database
`stored_content_sha256`; type and canonical database path must also match.
Missing record/file, type/hash drift, invalid path, and unreadable evidence block.
Artifact bodies are not returned.

## 14. Task Verification

Task-file/stdin input is capped at 1,048,576 bytes and decoded as strict UTF-8.
`--task-file` uses one descriptor-based no-follow open, `fstat` regular-file
check, and bounded reads. No check-path-then-open sequence is used.

Exact bytes are authoritative: no `strip`, newline conversion, CRLF conversion,
or Unicode normalization occurs. Trailing newline, CRLF/LF, and composed versus
decomposed code points are distinct.

The common Redactor runs first. If it makes no change, v2 stores
`SHA256(b"minicode:task-verifier:v2\\0" + raw_utf8_bytes)` and marks recovery
capable. If it redacts anything, no raw-task digest is stored,
`task_recovery_capable=false`, and
`BLOCKED_TASK_SENSITIVE_UNVERIFIABLE` prevents a plan. Raw task, task-file path,
and stdin content are absent from assessment, plan, Trace, and recovery writes.

## 15. UNKNOWN_EFFECT Handling

The latest valid Tool ledger is the source of truth. Any `STARTED` record without
a terminal state becomes `UNKNOWN_EFFECT`, including a `READ_ONLY` Tool.
It is not changed to `FAILED`; `retry_allowed=false`; P1-B1 provides no
assume-success, assume-failure, or retry bypass. Any unknown effect blocks a plan.

The assessment exposes only bounded identity, Tool name, side-effect class,
started time, redacted argument summary, normalized-argument hash, and idempotency
key. It exposes no full arguments or output.

## 16. ContinuationPlan Contract

The plan is immutable data with a random `plan_id`, UTC `created_at`, source
evidence, bounded Skill/Tool/Artifact/permission/termination summaries, explicit
new-permission requirements, and `executable=false`.

`semantic_payload_hash` excludes `plan_id`, `created_at`, `assessment_id`, and
itself. Two plans from one safe assessment can have different IDs/timestamps and
the same semantic hash. Encode/decode verify the hash; semantic mutation is
detected or produces a different resealed hash.

The plan contains no task text, Skill body, full Tool arguments/output, Permit,
Grant, bearer, environment, cookie, token, password, or private key. It cannot be
used by Broker/Gateway/Registry/Sandbox as authority.

## 17. RunRecoveryService

`RunRecoveryService` provides `list_runs`, `verify_checkpoint_chain`,
`inspect_run`, `prepare_plan`, and `build_continuation_plan`. It depends only on
read-only recovery repository/verification components, lease inspection,
read-only Skill/Artifact access, Redactor, and the plan codec.

It does not depend on CLI, create `RuntimeSession`, call a model, execute a Tool,
issue a Permit/Grant, ask for approval, create a run, restore `RunContext`, mutate
the source run/ledger, or repair a checkpoint.

## 18. CLI Commands and Exit Codes

Supported commands:

```text
minicode runs list --workspace <path>
minicode runs inspect <run_id> --workspace <path> [--json]
minicode runs inspect <run_id> --workspace <path> --task-file <path>
minicode runs inspect <run_id> --workspace <path> --task-stdin
minicode runs plan <run_id> --workspace <path> --task-file <path> [--json]
minicode runs plan <run_id> --workspace <path> --task-stdin [--json]
```

| Exit | Meaning |
|---|---|
| 0 | list/inspect/plan succeeded |
| 2 | input error or missing run |
| 3 | safety blocker |
| 4 | corrupt chain or unsupported schema |
| 5 | active run |
| 6 | activity cannot be established reliably |

The data layer uses SQLite `mode=ro`, `PRAGMA query_only=ON`, and explicit read
transactions without `immutable=1`. It performs no schema creation/migration,
metadata sync, builtin-Skill provisioning, Artifact access mutation, or audit
Trace write. Dynamic list/human/JSON/plan output is redacted. Behavior tests
compare all database business rows and Skill/Artifact/Trace file sets and bytes
before and after list/inspect/plan.

## 19. Runtime Lease Integration

`RuntimeSession` owns a non-singleton `RunLeaseManager`. `Agent.run` acquires
after run ID and DB row creation but before `RunState.start`, `RUN_STARTED`, Skill
routing, model calls, or Tool execution. Acquire failure writes a redacted stable
Trace event, marks the DB row failed, and performs no model/Tool/start checkpoint.

The lease covers routing, context building, approval waits, Tool execution,
terminal checkpointing, hooks, and DB finalization. Existing terminal-checkpoint
then DB-finalization order is preserved; the lease releases afterward in
`finally`. Setup, success, failure, exception, and cancellation paths are tested.
A release failure is Trace-only degradation and does not rewrite known run/Tool
outcomes.

## 20. P0 Security Invariants

P0 remains unchanged:

- `ApprovalBroker` is the Permit source of truth;
- `AuthorizedExecutionGateway` is the executable Tool product entry;
- Permit verification/atomic consumption precedes `ExecutionSandbox`;
- fabricated, missing, replayed, mismatched, or concurrently consumed Permits
  still fail closed;
- lease, checkpoint, ledger, assessment, and plan cannot authorize a Tool;
- Permit and Grant are absent from persisted recovery state;
- effective isolation remains `HARDENED_PROCESS`.

Final P0 focused result: 50 passed, 0 failed, 0 skipped, 2.65s.

## 21. P1-A Regression

`RunState` remains the only session/run/status/ID authority. `RunContext` remains
the authority for active/attempted Skills, Agent steps, ledger, Artifact refs,
permission summary, termination, and checkpoint sequence. The approved ledger
state machine and `UNKNOWN_EFFECT.retry_allowed=false` remain intact.

The P1-A focused set now contains the original tests plus schema-v2 compatibility
regressions: 38 passed, 0 failed, 0 skipped, 1.96s. No accepted P1-A commit was
amended or rewritten.

## 22. Focused Test Results

Final P1-B1 focused command covered the six required test files:

```text
56 passed in 1.81s
exit 0
```

Coverage includes real POSIX cross-process flock/process death, old-inode path
replacement, exact task bytes, real temporary SQLite corruption/regression,
same-FD Artifact hashing, dependency drift, plan hashing/round-trip, read-only CLI
invariance, Agent lifecycle, and output redaction.

Test-first evidence included an initial 12-failure missing-interface CLI/runtime
slice, a one-failure post-acquire setup-lock leak regression, and two failing CLI
redaction/JSON-contract regressions; each passed after its narrow implementation.

## 23. Full Test Result

With all supported external-LLM variables unset, bytecode disabled, repository
pytest options overridden, and cache provider disabled:

```text
461 passed in 17.23s
0 failed
0 skipped
exit 0
```

This is 59 tests above the accepted 402-test offline baseline. No real Provider,
network, or real secret was used.

## 24. Build and Compile Result

| Check | Result |
|---|---|
| `PYTHONPYCACHEPREFIX=<temp> python3 -m compileall -q minicode` | PASS, exit 0 |
| `python3 -m build --no-isolation --outdir <temp-output> <git-archive-copy>` | PASS, exit 0 |
| Build artifacts | `minicode-0.1.0.tar.gz`, `minicode-0.1.0-py3-none-any.whl` |
| `git diff --check` | PASS, exit 0 |
| Repository build residue | none |

Platform: macOS 26.5.1 arm64; Python 3.12.7.

## 25. Smoke Results

Two offline smokes passed. The first used a synchronized child process holding
the checkpointed flock: inspect returned active/exit 5, the child exited, and
inspect returned inactive. The final current-HEAD smoke used real Agent, SQLite,
filesystem, and subprocess CLI paths and reported:

- completed RuleBased run listed and correctly returned
  `NOT_RESUMABLE_SUCCEEDED`;
- inactive safe run without task blocked; exact task-file verified; plan emitted
  `executable=false`;
- source database rows were byte-for-byte value-equivalent before/after recovery
  commands; no recovery run/model/Tool was created;
- active inspect exit 5 and inactive inspect success;
- `UNKNOWN_EFFECT`, Skill drift, and Artifact drift blocked;
- synthetic sensitive sentinel plaintext hits: 0 across CLI output and workspace
  persisted files.

Current-head smoke: PASS, exit 0.

## 26. Changed Files

Design/docs/report:

- `docs/superpowers/plans/2026-07-13-p1b1-safe-recovery-gate.md`
- `docs/recovery_assessment.md`
- `README.md`
- `P1B1_SAFE_RECOVERY_GATE.md`

Runtime/product:

- `minicode/runtime/run_lease.py`
- `minicode/runtime/checkpoint_verifier.py`
- `minicode/runtime/recovery_repository.py`
- `minicode/runtime/recovery_models.py`
- `minicode/runtime/recovery_inputs.py`
- `minicode/runtime/recovery_dependencies.py`
- `minicode/runtime/recovery.py`
- `minicode/runtime/continuation.py`
- `minicode/runtime/checkpoints.py`
- `minicode/runtime/run_context.py`
- `minicode/runtime/session.py`
- `minicode/context/artifact_store.py`
- `minicode/skills/registry.py`
- `minicode/agent/loop.py`
- `minicode/cli.py`

Tests:

- `tests/test_run_activity_lease.py`
- `tests/test_checkpoint_chain_verifier.py`
- `tests/test_recovery_assessment.py`
- `tests/test_continuation_plan.py`
- `tests/test_runs_cli.py`
- `tests/test_recovery_runtime_integration.py`
- focused updates to `tests/test_checkpoints.py` and `tests/test_artifacts.py`

## 27. Known Limitations

- The POSIX lease is local advisory state, not a distributed lease.
- Assessment/plan are time-point results; after the inspection lock is released,
  activity or dependencies can change.
- Non-POSIX recovery activity is always `UNKNOWN`, so plans are unavailable even
  though normal Agent runs remain enabled.
- V1 checkpoints remain inspectable but cannot satisfy the v2 plan gate.
- Sensitive tasks are deliberately recovery-incapable because no raw digest is
  persisted.
- P1-A checkpoint persistence remains best effort; Tool execution and checkpoint
  writes are not atomic.
- `HARDENED_PROCESS` still does not claim network isolation, read-only filesystem,
  overlay, or OS filesystem jail.

## 28. Explicitly Deferred Features

Not implemented: actual resume, continuation-run creation, context restoration,
model-loop continuation, Tool replay/retry, `UNKNOWN_EFFECT` resolution,
exactly-once execution, atomic Tool/checkpoint transaction, permission/Grant/
Permit restoration, semantic or LLM recovery summary, Trace replay, MCP, RAG,
BM25, embeddings, reranker, multi-agent runtime, Skill scripts, Prompt Cache, new
Provider, stronger Sandbox backend, network deny, or read-only overlay.

No bypass flags such as force-resume, assume-success/failure, retry-anyway, or
ignore-drift were added.

## 29. P1-B2 Readiness

P1-B1 provides a narrow gate and evidence model suitable for review before any
P1-B2 design. P1-B2 would still need a new continuation run ID, fresh ToolCall
IDs, immediate gate re-evaluation, explicit context-restoration rules, and fresh
permission review/approval/Permit issuance for every executable Tool.

No old Permit may be restored. `UNKNOWN_EFFECT` remains blocked pending explicit
human policy. This report is not approval to start P1-B2.

## 30. Evidence Index

| Requirement | Implementation | Behavior evidence |
|---|---|---|
| Lease acquire/probe/inspection lock | `minicode/runtime/run_lease.py:105`, `:197`, `:213`, `:324` | `tests/test_run_activity_lease.py`, `tests/test_recovery_runtime_integration.py` |
| Schema v1/v2 and task verifier | `minicode/runtime/checkpoints.py:25`, `:110`, `:129`, `:246` | `tests/test_checkpoints.py`, `tests/test_recovery_assessment.py` |
| Chain invariants | `minicode/runtime/checkpoint_verifier.py:53` | `tests/test_checkpoint_chain_verifier.py` |
| Read-only SQLite snapshot | `minicode/runtime/recovery_repository.py:92-104` | chain and CLI invariance tests |
| Skill/Artifact/task verification | `minicode/runtime/recovery_dependencies.py:35`, `:117`, `:198`, `:246` | `tests/test_recovery_assessment.py` |
| Assessment/dispositions/safe boundaries | `minicode/runtime/recovery.py:55`, `:66`, `:111`, `:459` | `tests/test_recovery_assessment.py` |
| Non-executable semantic plan hash | `minicode/runtime/continuation.py:24`, `:53`, `:152-180` | `tests/test_continuation_plan.py` |
| Read-only CLI/exit codes/redaction | `minicode/cli.py:422`, `:454`, `:493`, `:579`, `:624`, `:628` | `tests/test_runs_cli.py` |
| Agent lifecycle wiring | `minicode/agent/loop.py:164-211`, `:473`, `:500`, `:1160`; `minicode/runtime/session.py:64`, `:130` | `tests/test_recovery_runtime_integration.py` |
| P0 authorization unchanged | existing Broker/Gateway/Sandbox modules | 50 focused tests |

Read-only self-review of the full P1-A-to-P1-B1 range found two CLI output issues;
both received failing behavior tests and were fixed in `82a737a`. The subsequent
focused, regression, full, build, diff, and smoke checks all passed.

## 31. Machine-Readable JSON

`final_head` below identifies the fully verified implementation/docs tree before
the report-only commit; the actual report-containing final HEAD is supplied by
the final Git handoff.

```json
{
  "baseline": {
    "branch": "feature/p1a-runtime-state",
    "head": "fdcb617a032b41b7d54a3ade162066ae42eb6494"
  },
  "feature_branch": "feature/p1b1-recovery-gate",
  "final_head": "82a737a1d7ea9b5558149b0fbbc60c54e39722a4",
  "final_head_scope": "verified implementation and documentation before report-only commit",
  "commits": [
    "4736ce4 docs(runtime): checkpoint P1-B1 recovery gate design",
    "6a6e4b7 feat(runtime): add checkpoint v2 and activity leases",
    "9a2c527 feat(runtime): verify checkpoint chains read-only",
    "b81a09e feat(runtime): assess recovery and build safe plans",
    "55223e7 feat(cli): wire read-only recovery inspection",
    "c4de783 docs(runtime): document P1-B1 recovery boundaries",
    "82a737a fix(cli): redact recovery outputs consistently"
  ],
  "capabilities": {
    "run_activity_lease": "IMPLEMENTED_AND_VERIFIED_POSIX_FLOCK",
    "checkpoint_chain_verification": "IMPLEMENTED_AND_VERIFIED_READ_ONLY",
    "recovery_assessment": "IMPLEMENTED_AND_VERIFIED",
    "skill_drift_verification": "IMPLEMENTED_AND_VERIFIED",
    "artifact_verification": "IMPLEMENTED_AND_VERIFIED_SAME_FD",
    "task_verification": "IMPLEMENTED_AND_VERIFIED_CONSERVATIVE_V2",
    "continuation_plan": "IMPLEMENTED_NON_EXECUTABLE",
    "runs_cli": "IMPLEMENTED_READ_ONLY",
    "actual_resume": "NOT_IMPLEMENTED",
    "replay": "NOT_IMPLEMENTED"
  },
  "recovery_invariants": {
    "active_run_blocked": true,
    "unknown_activity_blocked": true,
    "unknown_effect_blocked": true,
    "corrupt_chain_blocked": true,
    "skill_drift_blocked": true,
    "artifact_drift_blocked": true,
    "task_verification_required": true,
    "plan_is_executable": false,
    "source_run_modified": false,
    "model_called_by_recovery": false,
    "tool_called_by_recovery": false,
    "new_run_created": false
  },
  "security": {
    "permit_persisted": false,
    "grant_persisted": false,
    "plan_can_authorize_execution": false,
    "p0_regression_passed": true,
    "isolation_level": "HARDENED_PROCESS"
  },
  "verification": {
    "p1b1_focused": "56 passed in 1.81s; exit 0",
    "p1a_focused": "38 passed in 1.96s; exit 0",
    "p0_focused": "50 passed in 2.65s; exit 0",
    "full_tests": "461 passed in 17.23s; exit 0",
    "compileall": "PASS_EXIT_0",
    "build": "PASS_EXIT_0_SDIST_AND_WHEEL",
    "diff_check": "PASS_EXIT_0",
    "smoke": "PASS_EXIT_0_ACTIVE_INACTIVE_DRIFT_UNKNOWN_EFFECT_INVARIANCE_SENTINEL"
  },
  "known_limitations": [
    "local_posix_advisory_lease_only",
    "time_point_assessment_requires_future_recheck",
    "non_posix_recovery_plan_unavailable",
    "v1_inspect_only",
    "sensitive_tasks_recovery_incapable",
    "no_atomic_tool_checkpoint_transaction",
    "effective_isolation_is_hardened_process"
  ],
  "gate": "GO_WITH_LIMITATIONS"
}
```
