# Recovery Assessment and Planning

## Purpose and boundary

The runtime makes `RunContext`, `ToolCallLedger`, active Skill state, Artifact refs,
permission summary, termination state, and checkpoint sequence authoritative.
The recovery layer can answer whether a persisted run has the evidence required to
prepare a future continuation. It still cannot continue that run.

`RecoveryAssessment` and `ContinuationPlan` are evidence objects, not authority.
They cannot be consumed as an `ApprovalGrant` or `ExecutionPermit`, cannot call
the `AuthorizedExecutionGateway`, and cannot authorize a Tool. Permit and Grant
objects are never persisted in checkpoints, lease metadata, assessments, or
plans.

## Run activity lease

On POSIX systems, `RuntimeSession` owns a per-session `RunLeaseManager` using
`fcntl.flock`. `Agent.run` acquires one lease after creating the run identity
and before `RUN_STARTED`, Skill routing, model calls, or Tool execution. The lock
remains held through routing, context construction, approvals, Tool execution,
terminal checkpointing, and database finalization. Success, failure,
`KeyboardInterrupt`, and exceptions release it from a `finally` boundary.

The lease filename is derived only from a validated run ID. Acquire and inspect
open `.minicode`, `leases`, and the lease file descriptor-relatively, reject
symlinks, request `O_NOFOLLOW` and `O_CLOEXEC` where supported, and use `fstat`
to require the intended directory or a single-link regular file. The lease file
is best-effort mode `0600` and stores only a schema marker, run ID, random lease
instance ID, backend, and acquisition time.

For schema-v2 checkpoints, recovery compares the persisted device/inode
identities for `.minicode`, `leases`, and the lease file, validates bounded
metadata, and probes the actual OS lock:

| Condition | Activity |
|---|---|
| Expected lease identity is valid and another process holds the lock | `ACTIVE` |
| Expected lease identity is valid and recovery safely acquires the lock | `INACTIVE` |
| File missing, metadata corrupt, identity replaced, symlink/non-regular file, unsafe directory, or open failure | `UNKNOWN` |
| POSIX `flock` unavailable | `UNKNOWN` |

For `INACTIVE`, recovery keeps a short-lived inspection lock while it verifies
the checkpoint chain, Skill, Artifacts, and task. It then revalidates the
directory entries and held descriptor before producing the assessment or plan.
This closes replacement of the known lease inode during inspection. It does not
turn the assessment into a durable reservation: once the inspection lock is
released, activity and dependencies can change. Any future executable
continuation must rerun the complete gate immediately before it starts.

The lock is local advisory evidence. It is not a distributed lease, a heartbeat,
or permission. PID and metadata alone never prove activity. On POSIX, behavior
tests establish that process exit and termination release the OS lock. On
non-POSIX platforms normal Agent runs remain enabled, but checkpoint recovery
capability is false, activity is always `UNKNOWN`, and plan generation is
blocked.

## Checkpoint schema compatibility

Schema v1 remains explicitly decodable for inspection. It is never rewritten or
silently upgraded, and missing recovery fields are not fabricated. A v1 chain
cannot prove lease identity or the conservative task-verifier contract, so it
cannot produce a plan. A chain containing both v1 and v2 is blocked. Unknown
versions fail closed.

Schema v2 adds:

- a monotonic `context_revision`;
- run-activity backend, capability, lease-instance, and file identities;
- `task_verifier_kind`, optional verifier digest, recovery-capable flag, and a
  hash of the sanitized task.

For a task that requires no redaction, the verifier is
`sha256_utf8_domain_separated_v1` and computes
`SHA256(b"minicode:task-verifier:v2\\0" + raw_utf8_bytes)`. If the common
`Redactor` changes the task, no raw-task digest is stored,
`task_recovery_capable=false`, and the stable disposition is
`BLOCKED_TASK_SENSITIVE_UNVERIFIABLE`.

## Checkpoint chain verification

The read-only verifier opens SQLite with `mode=ro`, enables
`PRAGMA query_only=ON`, and uses an explicit transaction snapshot. It does not
use `immutable=1`, create tables, migrate data, synchronize metadata, or expose
the connection to Agent or CLI code.

It compares raw database envelopes with decoded payloads and validates:

- at least one checkpoint; sequence starts at one, is unique, strictly
  increasing, contiguous, and linked to the immediately previous ID;
- supported homogeneous schema, valid JSON/model, canonical payload SHA-256,
  UTC-aware datetimes, and row/payload identity equality;
- stable session/run identities, boundary/run-status consistency, no checkpoint
  after a terminal boundary, and no terminal-to-running status regression;
- Tool records do not disappear, change identity, regress state, or overwrite a
  terminal record;
- active-Skill revision never regresses and one revision never changes identity
  or hash;
- Artifact IDs do not disappear or change type/fingerprint;
- checkpoint sequence and context revision never regress.

Errors contain stable codes and narrow identities only. They do not contain raw
payloads, task text, Tool arguments/output, Skill bodies, or secrets. Verification
never repairs or modifies the database.

## Dependencies and exact task input

The active Skill is re-resolved from its trusted workspace-relative source using
`SkillRegistry(read_only=True)`, which does not provision built-ins. Recovery
rejects absolute/escaping/invalid sources, opens only allowed Skill-root files,
and compares the current source-byte SHA-256 with the checkpoint definition hash.
The outcomes are `MATCH`, `MISSING`, `DRIFTED`, `SOURCE_INVALID`, and
`NOT_APPLICABLE`; every failure blocks a plan.

Artifacts are located canonically as
`.minicode/artifacts/<validated-artifact-id>.txt`; the database path is compared
but never used as the authority for opening. Recovery descriptor-walks the
workspace, `.minicode`, and `artifacts`, rejects symlinks, opens the file with
no-follow/close-on-exec flags, verifies a regular file with `fstat`, and streams
stored bytes from the same descriptor into SHA-256. The actual digest must match
both checkpoint and database metadata. Missing records/files, type/hash drift,
invalid paths, and unreadable files block.

Task input is accepted only from `--task-file` or `--task-stdin` and is limited
to 1,048,576 bytes. Files are opened once with `O_NOFOLLOW`, checked with
`fstat`, and read boundedly from that descriptor. UTF-8 decoding is strict.
There is no `strip`, Unicode normalization, newline conversion, or CRLF
conversion: trailing newlines, CRLF, and distinct Unicode code points remain
distinct verifier inputs. The raw task, input path, and raw-sensitive digest are
not stored in the assessment or plan and are not echoed.

## Assessment and dispositions

`RecoveryAssessment` records the source run/checkpoint identities, activity,
chain summary, safe-boundary result, ledger counts, `UNKNOWN_EFFECT` summaries,
Skill/Artifact/task verification, attempted Skills, termination code, evidence
sources, blockers, warnings, and one disposition. Its
`can_prepare_continuation_plan` value is computed: only
`INACTIVE_SAFE_BOUNDARY` with no blockers returns true.

Stable dispositions are:

- `ACTIVE_RUN`, `INACTIVE_SAFE_BOUNDARY`, `INACTIVE_ACTIVITY_UNKNOWN`;
- `BLOCKED_UNKNOWN_EFFECT`, `BLOCKED_CORRUPT_CHECKPOINT_CHAIN`,
  `BLOCKED_UNSUPPORTED_SCHEMA`, `BLOCKED_UNSAFE_BOUNDARY`;
- `BLOCKED_SKILL_MISSING`, `BLOCKED_SKILL_DRIFT`,
  `BLOCKED_SKILL_SOURCE_INVALID`;
- `BLOCKED_ARTIFACT_MISSING`, `BLOCKED_ARTIFACT_DRIFT`,
  `BLOCKED_ARTIFACT_INVALID_PATH`, `BLOCKED_ARTIFACT_UNREADABLE`;
- `BLOCKED_TASK_UNVERIFIED`, `BLOCKED_TASK_MISMATCH`,
  `BLOCKED_TASK_SENSITIVE_UNVERIFIABLE`;
- `NOT_RESUMABLE_SUCCEEDED`, `NOT_RESUMABLE_NO_CHECKPOINT`, `RUN_NOT_FOUND`.

Safe checkpoint boundaries are `RUN_STARTED`, `SKILL_ACTIVATED`,
`SKILL_REROUTED`, `TOOL_PROPOSED`, `TOOL_TERMINAL`, `RUN_FAILED`, and
`RUN_CANCELLED`. A safe boundary is necessary but insufficient: activity must be
`INACTIVE`, the v2 chain must be valid, dependency and exact-task evidence must
match, the run must not have succeeded, and the ledger must have no
`UNKNOWN_EFFECT`.

A latest ledger record in `STARTED` without a terminal state is
`UNKNOWN_EFFECT`. This is not `FAILED`; `retry_allowed=false`, and it blocks a
plan even for a `READ_ONLY` Tool. Recovery never assumes success, assumes failure,
replays, or automatically retries it.

## Non-executable continuation plan

Only a safe assessment can produce `ContinuationPlan`. The plan has a random
`plan_id`, UTC `created_at`, and `executable=false`. It contains deterministic,
bounded summaries of the source checkpoint, verified task digest, active Skill,
attempted Skills, terminal Tool calls, Artifact refs, permission history, and
termination state. It contains no task text, Skill body, Tool arguments/output,
Permit, Grant, bearer value, or restorable authorization.

`semantic_payload_hash` covers canonical JSON for the semantic fields and
excludes `plan_id`, `created_at`, `assessment_id`, and the hash itself. Two plans
from the same safe assessment may have different IDs/timestamps but the same
semantic hash. Decode and encode both revalidate the hash; changing any semantic
field is detected or yields a different sealed hash.

Every plan states that a future executable Tool requires fresh permission
review, user approval when required, and a newly issued, single-use Permit. Plan
generation does not write Agent context, call a model, execute a Tool, create a
run, or modify the source run.

## Read-only CLI

```text
minicode runs list --workspace <path>
minicode runs inspect <run_id> --workspace <path> [--json]
minicode runs inspect <run_id> --workspace <path> --task-file <path>
minicode runs inspect <run_id> --workspace <path> --task-stdin
minicode runs plan <run_id> --workspace <path> --task-file <path> [--json]
minicode runs plan <run_id> --workspace <path> --task-stdin [--json]
```

The commands do not create `RuntimeSession`, runs, Skills, Artifacts, traces,
checkpoints, Permits, or Grants. They do not provision builtin Skills or mutate
objects when queried. Read-only commands intentionally write no audit Trace.
All human and JSON output is passed through the common Redactor.

Exit codes are `0` for success, `2` for invalid input or missing run, `3` for a
safety blocker, `4` for corrupt/unsupported checkpoints, `5` for an active run,
and `6` when activity cannot be established reliably.

## Supported and deferred

The current implementation supports run listing, read-only chain verification, recovery assessment,
dependency/task drift checks, and a non-executable plan. The effective execution
isolation remains `HARDENED_PROCESS`; the recovery layer adds no network isolation,
read-only-filesystem overlay, or OS filesystem jail.

Not implemented: resume, continuation-run creation, context restoration, replay,
automatic retry, exactly-once Tool execution, Tool/checkpoint transactions,
permission restoration, semantic/LLM recovery summaries, Trace replay, MCP, RAG,
BM25, embeddings, reranking, multi-agent execution, Skill scripts, Prompt Cache,
new providers, or stronger sandbox backends.

Future work may define a new continuation run ID and fresh ToolCall IDs, but it must
rerun this gate, request all permissions again, never restore an old Permit, and
leave `UNKNOWN_EFFECT` for explicit human resolution. The current implementation does none of that.
