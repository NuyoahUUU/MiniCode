# P1-B1 Safe Recovery Gate Implementation Plan

> **For agentic workers:** Implement inline in this session with `test-driven-development`. Each production behavior must first be demonstrated by a focused failing test. P1-B1 stops at assessment and a non-executable plan.

**Goal:** Determine, explain, and audit whether a persisted MiniCode run has the evidence required for a future continuation without resuming it, invoking a model or Tool, restoring authorization, or creating a run.

**Architecture:** A POSIX process-held lease supplies local activity evidence. Checkpoint schema v2 adds the lease identity and conservative task-verifier fields that schema v1 cannot safely reconstruct. A read-only recovery repository verifies the raw checkpoint chain and source-run metadata from one SQLite snapshot, while descriptor-based Skill, Artifact, lease, and task readers validate filesystem evidence. `RunRecoveryService` combines those facts into an immutable `RecoveryAssessment` and may derive a redacted `ContinuationPlan` whose `executable` field is always false.

**Tech Stack:** Python 3.11+, standard-library `fcntl`, descriptor-relative `os.open`, SQLite URI read-only mode, Pydantic v2, Typer, pytest.

## Global Constraints

- Preserve `RunState` as the sole authority for session/run/status and identity allocation.
- Preserve `RunContext` as the P1-A authority for active Skill, attempts, steps, ToolCall ledger, Artifact refs, permission summary, termination, and checkpoint sequence.
- Preserve the P0 `ApprovalBroker -> AuthorizedExecutionGateway -> ExecutionSandbox` boundary; no lease, checkpoint, assessment, or plan can authorize a Tool.
- Do not persist Approval Grants, Execution Permits, Broker state, task plaintext, raw Tool arguments/output, full Skill bodies, secrets, or replayable authority.
- Do not implement resume, replay, continuation-run creation, permission restoration, automatic retry, exactly-once execution, Tool/checkpoint atomicity, MCP, RAG, Memory lifecycle, semantic compression, or multi-Agent behavior.
- Do not add a long-lived database table. Schema v2 is a checkpoint payload change; assessment and plan remain in memory or CLI output only.
- Keep `Agent.run` changes limited to lease acquisition, lease evidence injection, and `finally` release around the existing product path.
- Recovery is a time-point judgment. Any future P1-B2 continuation must rerun the entire gate.

## 1. Checkpoint Schema v2 Contract

Schema v2 is required because v1 does not persist the exact lease inode/directory identity, lease capability, task verifier kind, or whether redaction made the task unverifiable. These facts cannot be reconstructed safely after a process exits.

The codec will decode v1 and v2 explicitly:

- v1 remains inspectable but cannot be upgraded or used to fabricate recovery evidence.
- v2 carries all P1-A fields plus `context_revision`, `activity_lease`, `task_verifier_kind`, `task_verifier_digest`, `task_recovery_capable`, and `sanitized_task_hash`.
- unknown versions fail closed;
- a mixed v1/v2 chain is invalid for plan preparation;
- existing v1 rows are never rewritten.

Proposed immutable evidence models:

```python
class FileIdentity(BaseModel):
    device: int
    inode: int

class RunLeaseCheckpointEvidence(BaseModel):
    backend: Literal["POSIX_FLOCK", "UNAVAILABLE"]
    recovery_capable: bool
    process_death_releases_lease: bool
    lease_instance_id: str | None
    minicode_directory: FileIdentity | None
    lease_directory: FileIdentity | None
    lease_file: FileIdentity | None

class CheckpointSnapshotV2(BaseModel):
    schema_version: Literal[2]
    # all v1 lifecycle fields
    context_revision: int
    activity_lease: RunLeaseCheckpointEvidence
    task_verifier_kind: str
    task_verifier_digest: str | None
    task_recovery_capable: bool
    sanitized_task_hash: str
```

The writer emits v2 for new runs. The chain verifier operates on a discriminated v1/v2 union and never silently coerces one version into another.

## 2. Task Verifier Contract

Task input is binary data with a hard limit of `1_048_576` bytes. File and stdin readers consume at most `MAX_TASK_BYTES + 1`, reject oversize input, then decode with strict UTF-8. They do not strip text, normalize Unicode, remove a UTF-8 BOM, translate CRLF, or remove trailing newlines.

The raw decoded task is passed through the shared `Redactor` before verifier selection:

```python
TASK_VERIFIER_PREFIX = b"minicode:task-verifier:v2\0"
SANITIZED_TASK_PREFIX = b"minicode:sanitized-task:v2\0"
```

- `redaction_count == 0`: store `task_verifier_kind="sha256_utf8_domain_separated_v1"`, `SHA256(TASK_VERIFIER_PREFIX + exact_input_bytes)`, and `task_recovery_capable=true`.
- `redaction_count > 0`: store no digest of the raw task, persist only a domain-separated hash of the redacted UTF-8 value, set `task_recovery_capable=false`, and use blocker `BLOCKED_TASK_SENSITIVE_UNVERIFIABLE`.

`--task-file` uses one descriptor-based no-follow read: `O_RDONLY`, `O_NOFOLLOW` and `O_CLOEXEC` where available, `fstat` on the same FD, ordinary-file enforcement, and bounded reads. There is no check-path-then-open. `--task-stdin` reads `sys.stdin.buffer` under the same byte and decode contract. Task plaintext and task-file paths do not enter assessment, plan, Trace, SQLite, or normal CLI output.

## 3. Run Activity Lease Contract

Production interfaces:

```python
class RunLeaseStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    UNKNOWN = "UNKNOWN"

class RunLeaseCapabilities(BaseModel):
    backend: Literal["POSIX_FLOCK", "UNAVAILABLE"]
    reliable_activity_detection: bool
    process_death_releases_lease: bool

class RunActivityLease:
    evidence: RunLeaseCheckpointEvidence
    def release(self) -> None: ...

class RunInspectionGuard:
    status: RunLeaseStatus
    evidence: RunLeaseCheckpointEvidence | None
    def revalidate(self) -> RunLeaseStatus: ...
    def close(self) -> None: ...

class RunLeaseManager:
    def capabilities(self) -> RunLeaseCapabilities: ...
    def acquire(self, run_id: str) -> RunActivityLease: ...
    def inspect(self, run_id: str, expected: RunLeaseCheckpointEvidence) -> RunInspectionGuard: ...
```

POSIX paths are derived only from a validated `run_id`: `<workspace>/.minicode/leases/run_<id>.lock`. Descriptor-relative directory traversal validates containment and rejects symlinked directories/files. Supported flags include `O_NOFOLLOW`, `O_CLOEXEC`, and `O_DIRECTORY`; the same FD is checked with `fstat` and must identify a regular, single-linked file. The metadata contains only run identity, random `lease_instance_id`, backend, and safe audit timestamps; PID/host/metadata never independently establish activity.

For a schema-v2 POSIX lease-aware run:

- structurally valid expected file plus lock contention: `ACTIVE`;
- structurally valid expected file plus successfully held nonblocking lock: candidate `INACTIVE`;
- missing file, corrupt metadata, symlink, non-regular file, directory replacement, inode/instance mismatch, or unsafe open: `UNKNOWN`.

`RunInspectionGuard` retains the successful inspection flock while SQLite, checkpoint, Skill, Artifact, and task evidence is assessed. Immediately before returning an assessment or plan, it revalidates the `.minicode`, `leases`, and lease-file directory entries against the held FDs and checkpoint identities. Any change downgrades activity to `UNKNOWN`. The remaining post-release race is documented; P1-B2 must rerun the gate.

On non-POSIX platforms, normal Agent runs continue. They emit `backend=UNAVAILABLE`, `recovery_capable=false`, and no reliable lease claim. Recovery activity is always `UNKNOWN` and can never prepare a plan.

## 4. Checkpoint Chain Verification Contract

`ReadOnlyRecoveryRepository.snapshot()` opens `file:<encoded-db-path>?mode=ro`, sets `PRAGMA query_only=ON`, starts an explicit read transaction, and exposes narrow read methods. It never constructs `RuntimeSession`, creates/migrates tables, syncs metadata, provisions Skills, opens `immutable=1`, writes Trace, or modifies source-run state.

`CheckpointChainVerifier.verify(run_id, snapshot)` consumes raw row envelopes and payload text from one snapshot. It returns a redacted `CheckpointChainVerification` with stable error codes rather than raising on corrupt persisted input.

The verifier checks:

- at least one row, supported and homogeneous schema version;
- JSON parse, schema validation, canonical payload hash, UTC datetimes;
- row/payload identity, sequence, boundary, schema, timestamp, previous ID and hash agreement;
- sequence starts at one, is unique, strictly increasing, and gap-free;
- first previous ID is null and later IDs link exactly to the prior row;
- stable session/run identity and monotonic `context_revision`;
- terminal boundary/status consistency and no lifecycle boundary after terminal;
- Tool records never disappear, mutate identity, regress, or leave terminal state;
- active-Skill revisions never regress and a revision cannot change identity/hash/source;
- Artifact IDs never change type/fingerprint or disappear.

The latest valid ledger classifies every `STARTED` record without a terminal state as `UNKNOWN_EFFECT`, including `READ_ONLY`, with `retry_allowed=false`. An invalid ledger is corruption, not an effect guess.

## 5. Skill and Artifact Verification

Skill verification re-resolves the checkpoint `stable_source` through a read-only Skill registry rooted only in allowed workspace Skill roots. It rejects invalid or escaping sources, loads no builtin files, hashes the current `SKILL.md` bytes with the P1-A definition algorithm, and returns `MATCH`, `MISSING`, `DRIFTED`, `SOURCE_INVALID`, or `NOT_APPLICABLE`. Full instructions never enter recovery output.

Artifact verification derives the canonical filename from a validated `artifact_id`; the DB path is not used to open a file. It opens workspace, `.minicode`, and `artifacts` descriptor-relatively, rejects symlink directories, then opens the file with `O_RDONLY | O_NOFOLLOW | O_CLOEXEC`. It uses `fstat` and streams SHA-256 from that same FD. It compares actual bytes and type against both checkpoint and DB metadata. A DB path mismatch is `INVALID_PATH`; all non-`MATCH` states block a plan.

## 6. Recovery Assessment Contract

```python
class RecoveryDisposition(StrEnum):
    ACTIVE_RUN = "ACTIVE_RUN"
    INACTIVE_SAFE_BOUNDARY = "INACTIVE_SAFE_BOUNDARY"
    INACTIVE_ACTIVITY_UNKNOWN = "INACTIVE_ACTIVITY_UNKNOWN"
    BLOCKED_UNKNOWN_EFFECT = "BLOCKED_UNKNOWN_EFFECT"
    BLOCKED_CORRUPT_CHECKPOINT_CHAIN = "BLOCKED_CORRUPT_CHECKPOINT_CHAIN"
    BLOCKED_UNSUPPORTED_SCHEMA = "BLOCKED_UNSUPPORTED_SCHEMA"
    BLOCKED_SKILL_MISSING = "BLOCKED_SKILL_MISSING"
    BLOCKED_SKILL_DRIFT = "BLOCKED_SKILL_DRIFT"
    BLOCKED_SKILL_SOURCE_INVALID = "BLOCKED_SKILL_SOURCE_INVALID"
    BLOCKED_ARTIFACT_MISSING = "BLOCKED_ARTIFACT_MISSING"
    BLOCKED_ARTIFACT_DRIFT = "BLOCKED_ARTIFACT_DRIFT"
    BLOCKED_ARTIFACT_INVALID_PATH = "BLOCKED_ARTIFACT_INVALID_PATH"
    BLOCKED_TASK_UNVERIFIED = "BLOCKED_TASK_UNVERIFIED"
    BLOCKED_TASK_MISMATCH = "BLOCKED_TASK_MISMATCH"
    BLOCKED_TASK_SENSITIVE_UNVERIFIABLE = "BLOCKED_TASK_SENSITIVE_UNVERIFIABLE"
    NOT_RESUMABLE_SUCCEEDED = "NOT_RESUMABLE_SUCCEEDED"
    NOT_RESUMABLE_NO_CHECKPOINT = "NOT_RESUMABLE_NO_CHECKPOINT"
    RUN_NOT_FOUND = "RUN_NOT_FOUND"
```

`RecoveryAssessment` contains source identities/status, latest checkpoint/boundary, activity and capability evidence, chain summary, safe-boundary flag, UNKNOWN_EFFECT summaries, Skill/Artifact/task verification, ledger counts, attempted Skills, termination code, blockers, warnings, disposition, and derived `can_prepare_continuation_plan`.

Plan preparation requires all of the following:

- source run exists and is not succeeded;
- activity is `INACTIVE` under a reliable POSIX capability and remains stable through guard revalidation;
- homogeneous valid v2 checkpoint chain;
- latest boundary is one of `RUN_STARTED`, `SKILL_ACTIVATED`, `SKILL_REROUTED`, `TOOL_PROPOSED`, `TOOL_TERMINAL`, `RUN_FAILED`, or `RUN_CANCELLED`;
- no UNKNOWN_EFFECT ToolCall;
- active Skill and every Artifact match;
- task recovery is capable and the supplied exact bytes verify.

Warnings never override blockers. Assessment IDs are audit identifiers and are not accepted by Broker, Gateway, Tool Registry, or Sandbox.

## 7. Non-Executable Continuation Plan Contract

`ContinuationPlan` has random `plan_id`, fresh `created_at`, source checkpoint/run summaries, redacted dependency and Tool summaries, required new permissions/user actions, a deterministic recovery preview, `semantic_payload_hash`, and `executable=false`.

The semantic hash is SHA-256 over canonical redacted JSON excluding `plan_id`, `created_at`, `assessment_id`, and `semantic_payload_hash`. Two plans from the same assessment may have different IDs/timestamps but must have the same semantic hash. Decode recomputes the hash and rejects changes; resealing any semantic change produces a different hash.

The plan never contains task plaintext, Permit/Grant IDs, authorization state, full Tool arguments/output, Skill bodies, Artifact bodies, environment values, or secrets. It cannot be passed as execution authorization and never creates a run, mutates the source run, calls a model, or executes a Tool.

## 8. RunRecoveryService and CLI

```python
class RunRecoveryService:
    def list_runs(self) -> list[RunRecoverySummary]: ...
    def verify_checkpoint_chain(self, run_id: str) -> CheckpointChainVerification: ...
    def inspect_run(self, run_id: str, task: TaskVerificationInput | None = None) -> RecoveryAssessment: ...
    def prepare_plan(self, run_id: str, task: TaskVerificationInput) -> ContinuationPlan: ...
    def build_continuation_plan(self, assessment: RecoveryAssessment) -> ContinuationPlan: ...
```

CLI commands are `minicode runs list`, `runs inspect`, and `runs plan`. `inspect` accepts mutually exclusive `--task-file` or `--task-stdin`; `plan` requires one. JSON and human output are redacted and never echo task content.

Exit codes:

- `0`: list/inspect/plan produced its requested safe result;
- `2`: invalid input or missing run;
- `3`: dependency/task/UNKNOWN_EFFECT safety blocker;
- `4`: corrupt chain or unsupported schema;
- `5`: active run;
- `6`: activity unknown or unreliable.

The plan command states that the result is not resume, calls no model or Tool, creates no Permit or run, and has `executable=false`.

## 9. Agent Runtime Integration

`RuntimeSession` owns one non-singleton `RunLeaseManager`. `Agent.run` acquires the lease after run ID allocation and before `RunState.start()`, `RUN_STARTED`, Skill routing, model calls, or Tools. Lease evidence is attached to `RunContext`, not the lease handle.

The existing run body remains intact under a narrow `try/finally`. Success/failure/cancel terminal checkpointing and DB finalization retain their P1-A order; lease release occurs after those actions in `finally`. Acquire failure performs no model/Tool call and no normal `RUN_STARTED` checkpoint. Release failure is redacted Trace-only degradation and does not rewrite a known Tool or run outcome.

## 10. Test-First Implementation Tasks

### Task 1: Schema v2, task verifier, and lease primitives

**Files:** Modify `minicode/runtime/checkpoints.py`, `minicode/runtime/run_context.py`, and exports; create `minicode/runtime/run_lease.py`; test in `tests/test_checkpoints.py` and `tests/test_run_activity_lease.py`.

- [ ] Add failing v1/v2 codec, sensitive-task, exact-byte, symlink, flock, process-death, concurrent-acquire, and old-inode replacement tests.
- [ ] Implement only the minimal v2/task/lease interfaces required by those tests.
- [ ] Run focused tests and explicit-path commit.

### Task 2: Read-only chain and dependency verification

**Files:** Create `minicode/runtime/recovery_repository.py`, `minicode/runtime/checkpoint_verifier.py`, and `minicode/runtime/recovery_models.py`; test in `tests/test_checkpoint_chain_verifier.py`.

- [ ] Add failing real-SQLite tests for every sequence/link/hash/identity/status/ledger/Skill/Artifact invariant.
- [ ] Implement the read-only snapshot and redacted verifier without migrations or repair.
- [ ] Run focused and P1-A checkpoint regressions; explicit-path commit.

### Task 3: Assessment, plan, and dependencies

**Files:** Create `minicode/runtime/recovery.py` and `minicode/runtime/continuation.py`; add focused read-only Skill/Artifact readers where required; test in `tests/test_recovery_assessment.py` and `tests/test_continuation_plan.py`.

- [ ] Add failing behavior tests for all dispositions, fail-closed blockers, descriptor-based dependencies, semantic plan hashing, and authorization non-interoperability.
- [ ] Implement `RunRecoveryService`, immutable assessment models, and non-executable plan codec.
- [ ] Run focused tests and P0 authorization regression; explicit-path commit.

### Task 4: Read-only CLI and runtime lease wiring

**Files:** Modify `minicode/cli.py`, `minicode/runtime/session.py`, `minicode/agent/loop.py`; test in `tests/test_runs_cli.py` and `tests/test_recovery_runtime_integration.py`.

- [ ] Add failing CLI invariance and real-Agent lease lifecycle tests.
- [ ] Wire `runs` commands without constructing `RuntimeSession`; wrap the existing Agent run lifecycle with acquire/finally release.
- [ ] Verify no model/Tool/Permit/new-run activity in recovery commands; explicit-path commit.

### Task 5: Documentation, report, and release evidence

**Files:** Create `docs/recovery_assessment.md` and `P1B1_SAFE_RECOVERY_GATE.md`; modify `README.md`.

- [ ] Document the truthful POSIX/non-POSIX capability matrix, time-point/TOCTOU boundary, schema compatibility, dispositions, CLI, and deferred functionality.
- [ ] Run P1-B1 focused, P1-A focused, P0 focused, full offline, compileall, temporary-copy build, offline smoke, invariance/sentinel checks, diff-check, and Git integrity checks.
- [ ] Record commands, exit codes, counts, durations, limitations, and requirement-to-implementation evidence; commit explicit paths.

## 11. Acceptance Matrix

P1-B1 is accepted only when fresh behavior evidence shows:

1. Normal POSIX Agent runs hold one OS flock before model/Tool activity and release it after success, failure, cancellation, and exception.
2. Competing acquisition has exactly one winner; process death releases the lock; a replaced/missing/corrupt lease path produces `UNKNOWN`, never `INACTIVE`.
3. Non-POSIX normal execution remains available but recovery activity is `UNKNOWN` and no plan can be prepared.
4. Valid homogeneous v2 chains pass, while sequence/link/hash/row identity/status/ledger/Skill/Artifact regressions fail closed without DB writes.
5. `STARTED` without a terminal state is `UNKNOWN_EFFECT`, is not a failure, has `retry_allowed=false`, and blocks all plans including read-only Tools.
6. Skill and Artifact verification use trusted roots and same-FD hashes; missing, drifted, invalid, or unreadable evidence blocks.
7. Task verification preserves exact bytes and never persists a raw digest after redaction; unprovided, mismatched, sensitive, oversized, or invalid UTF-8 tasks block.
8. Only an inactive, valid, dependency-matched, task-verified safe boundary can produce a plan.
9. `ContinuationPlan.executable` is always false; semantic hash validation survives round-trip and detects mutation.
10. Recovery operations do not call a model or Tool, issue Permit/Grant, create a run, modify source status/checkpoints/business rows, or alter Skill/Artifact/Trace files.
11. P0 and P1-A focused suites remain green, full offline count exceeds 402, compile/build/diff/smoke checks pass, and effective isolation remains `HARDENED_PROCESS`.
12. Final branch history is reviewable, explicit-path staged, clean, local-only, and stops before P1-B2.
