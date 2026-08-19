# MiniCode Security Execution Boundary

## 1. Threat model

MiniCode executes model-proposed operations against a local workspace. The P0
boundary assumes that Tool arguments, workspace code, pytest plugins, command
output, and exception text may be hostile or may accidentally contain secrets.
It also assumes the host Python process runs with the user's normal OS identity.

The protected assets are parent-process credentials, files outside the selected
workspace, approval intent, bounded Runtime memory, and persisted Trace, Artifact,
SQLite, and Memory records. This phase does not claim protection from malicious
code that can exploit the same-user host permissions once execution has been
explicitly approved.

## 2. Security invariants

- `run_command` and `run_tests` execute through one `ExecutionSandbox` interface.
- External processes use argv plus `shell=False`; no shell string is evaluated.
- The subprocess receives a minimal environment and temporary `HOME`/`TMPDIR`.
- `cwd` is resolved and rechecked inside the selected workspace before launch.
- stdout and stderr are drained concurrently into one bounded collector.
- timeout terminates the POSIX process group, not only the direct child.
- `run_tests` is `CODE_EXECUTION` and never executes through the Agent path
  or any supported Tool/Registry path without a current Broker-issued Permit.
- Approval Grants record consent or an existing policy decision; they are not
  executable credentials.
- Execution Permits bind normalized arguments, exact session/run/ToolCall identity,
  approval origin, and the requested/effective execution plan.
- Permits expire, have `scope=single_call`, and are atomically consumed once by the
  current Runtime's `ApprovalBroker` immediately before Sandbox execution.
- Missing, unknown, expired, replayed, fabricated, identity/argument-mismatched, or
  policy-drifted Permits fail closed before the Sandbox is called.
- Redaction happens before subprocess output becomes a model Observation and
  before Trace, Artifact, SQLite, Memory, or Tool exceptions are persisted.
- Unsupported isolation capabilities are reported as unavailable; they are never
  represented as enforced.

## 3. Execution flow

```text
model ToolCall
  -> ToolRegistry.normalize_call (strict Pydantic validation)
  -> CollaborationCoordinator pre-review
  -> ToolRegistry.review / RiskClassifier preflight
  -> ApprovalRequest when required
  -> ApprovalBroker.issue
  -> PermissionBroker review and audit
  -> ApprovalBroker.issue_execution_permit
  -> ToolRegistry.execute performs execution-time review
  -> run_command or run_tests derives argv/cwd/limits from normalized arguments
  -> AuthorizedExecutionGateway recomputes arguments hash, independently derives
     expected argv/cwd/limits, rejects request drift, and re-reads the actual plan
  -> ApprovalBroker.verify_and_consume_execution_permit (atomic)
  -> AuthorizedExecutionGateway creates ExecutionRequest
  -> HardenedSubprocessSandbox validates cwd and requested policy
  -> minimal environment + temporary HOME/TMP + resource limits
  -> bounded stdout/stderr + process-group timeout handling
  -> Redactor
  -> structured ExecutionResult / ToolResult Observation
```

`ToolExecutor` orchestrates the existing Collaboration, Risk, Permission, Hook,
and Registry components; it does not consume executable authorization. It asks the
Broker to issue the bound Permit and passes it forward. The Gateway is the single
authoritative consumption point, adjacent to `ExecutionSandbox.execute()`.

## 4. Approval flow

Tool arguments are first normalized by the registered Pydantic schema. MiniCode
serializes that normalized value as stable UTF-8 JSON with sorted keys and fixed
separators, then records its SHA-256 digest. The digest is an argument identity,
not a hash of a secret retained for debugging.

An `ApprovalRequest` contains the session, run, ToolCall, Tool name, sanitized
argument summary, normalized-argument hash, requested/effective policy, isolation
levels, degradation, creation time, and expiry. Interactive `True` or one-shot
`--yes` only expresses consent to this request. `ApprovalBroker.issue` then creates
a random Grant for that decision. `policy_auto_approved` is used only for calls the
existing policy already allows without user approval; it does not widen command or
path policy. Interactive consent uses `explicit_user`, while one-shot `--yes` uses
`cli_auto_yes`.

The Grant is not an execution credential. For `run_command` and `run_tests`, the
Broker creates a second random `ExecutionPermit` and stores its authoritative
binding and state under a lock. Immediately before Sandbox use, the Gateway
recomputes the hash from the actual strict-normalized arguments, independently
derives the expected argv/cwd/timeout/output limit, rejects any separately supplied
execution request that differs, and obtains the actual plan again. The Broker then
atomically compares the registered Permit against the actual session, run, ToolCall,
Tool, arguments, requested/effective policy, requested/effective isolation,
unavailable protections, degradation decision, and expiry before transitioning it
from issued to consumed. Two concurrent consumers can therefore produce at most one
Sandbox call. The consumed state remains final even if Sandbox, `Popen`, or the
child process later fails.

Direct `RunCommandTool.invoke`, `RunTestsTool.invoke`, or `ToolRegistry.execute`
without a valid Permit fails with a stable structured error. `approved=True`, a
Grant ID string, a caller-constructed dataclass, or Sandbox presence is not enough.
Authorization rejections record only a stable reason category and identifiers, not
raw sensitive arguments or Permit contents.

This is an in-process, auditable bearer capability backed by Broker state. It is
not cryptographically signed and does not defend against arbitrary malicious
Python code already executing inside the MiniCode process, mutating process memory,
or monkeypatching trusted components. Such code is outside this boundary's trusted
computing base claim.

## 5. Redaction flow

One injectable `Redactor` handles recursive structured values and conservative
text patterns. Sensitive keys such as tokens, passwords, credentials, cookies,
authorization values, and private keys are replaced as a whole. Text handling
covers Bearer/Basic credentials, common provider token prefixes, AWS access keys,
PEM private-key blocks, credential-bearing URIs, `.env` assignments, and common
JSON/log secret fields.

```text
subprocess bytes -> bounded decode -> Redactor -> ToolResult -> model/Trace/Artifact
Tool exception ---------------------> Redactor -> ToolResult
Trace/Artifact/SQLite/Memory input --> Redactor -> disk
approval argument summary ----------> Redactor -> UI/Trace
```

Results include count and category names but never the original match, its full
hash, or reconstructable prefixes/suffixes. Conservative matching intentionally
preserves ordinary commit hashes, Artifact IDs, paths, and error text. Unknown
secret formats remain a residual risk.

## 6. Backend capability matrix

The current backend is `hardened_subprocess`. The following values describe the
implemented standard-library backend on the current macOS/POSIX platform, not a
future container backend.

| Capability | Current value | Enforcement |
|---|---:|---|
| Minimal environment | true | Explicit allowlist; parent environment is not copied |
| Temporary HOME | true | Per-execution temporary directory |
| cwd containment | true | Resolved path must remain under workspace |
| Process-group termination | true | New POSIX session plus TERM/KILL group handling |
| CPU limit | true | POSIX `RLIMIT_CPU` where available |
| Memory limit | false on macOS | `RLIMIT_AS` is not advertised or applied on Darwin |
| Process-count limit | true | POSIX `RLIMIT_NPROC` where available |
| Open-file/file-size limits | applied | POSIX resource limits where available |
| Runtime output limit | true | Concurrent bounded collector with truncation marker |
| Network isolation | false | No OS/container network namespace or filter |
| Read-only filesystem isolation | false | No mount namespace/container filesystem |
| Writable overlay | false | Not implemented |
| Symlink-safe filesystem isolation | false | Policy checks exist, but no OS filesystem jail |

Capabilities are computed at Runtime. Non-POSIX platforms may truthfully report
fewer process lifecycle/resource capabilities.

## 7. STRICT versus HARDENED_PROCESS

`STRICT` means that critical network and filesystem policies are actually
enforced by an OS or container mechanism. `HARDENED_PROCESS` means that process
construction, environment, temporary directories, resource use, output, and
lifecycle are constrained, but code still has the current user's host network
and filesystem permissions. `NONE` is an ordinary subprocess level and is not
the default route for executable Tools.

`run_tests` requests `STRICT`, `network=DENY`, and a read-only workspace. Because
the current backend cannot enforce those protections, execution fails closed
unless that exact degradation is approved. An approved call then executes as
`HARDENED_PROCESS`, and the result exposes requested policy, effective policy,
unavailable protections, and remaining risk.

## 8. Current platform behavior

On the current macOS host, approved `run_tests` therefore has effective isolation
`HARDENED_PROCESS`. Network is inherited and filesystem access is limited by the
host user's permissions, not by a mount jail. `run_command` also uses the hardened
backend but retains the existing narrow command/path allowlist. Python and pytest
commands use the active `sys.executable`.

The environment intentionally does not set `PYTEST_DISABLE_PLUGIN_AUTOLOAD`.
Doing so would change legitimate project plugin behavior, and the flag would not
constitute isolation. User-site imports are disabled with `PYTHONNOUSERSITE=1`.

## 9. Risks mitigated

- Ambient API/cloud/password environment leakage into child processes.
- Reusing one boolean approval across calls, runs, Tools, or changed arguments.
- Bypassing the normal Agent path by directly invoking an executable Tool or Registry.
- Concurrent replay of one execution Permit.
- Silent execution-plan changes after approval.
- Silent pytest execution as a supposedly safe read command.
- Shell metacharacter evaluation through an implicit shell.
- Unbounded in-memory capture of subprocess output.
- Leaving direct pytest child processes behind after a timeout on POSIX.
- Common secret forms reaching model Observations or persistence unchanged.
- Silent claims that unavailable network/filesystem protections are active.

## 10. Risks not yet resolved

- Approved code can use the host network and same-user filesystem permissions.
- Workspace read-only isolation, writable overlays, and a symlink-safe OS jail are
  not implemented.
- Approval Grants and Execution Permits are process-local and unsigned; the Broker
  provides authoritative in-process state, not cross-process cryptographic proof.
- Pattern-based redaction cannot prove removal of every unknown secret format.
- POSIX process-group cleanup is best effort against processes that deliberately
  escape the group; Windows has weaker fallback behavior.
- macOS memory limiting is not advertised because reliable `RLIMIT_AS` behavior
  was not available for this Python subprocess path.
- `git_diff` retains its specialized direct subprocess implementation. Its strict
  argv and Git policy remain, but it has not yet adopted `ExecutionSandbox`.

## 11. Why common hardening is not a sandbox

`cwd` only selects a starting directory; it does not prevent absolute paths or
`..` access by executed code. An allowlist controls which command starts, not what
that program can do. `shell=False` blocks shell parsing but does not restrict the
spawned process. Environment cleanup, timeout, output limits, and pytest plugin
settings reduce specific risks without creating a network namespace, filesystem
jail, or different OS identity. MiniCode therefore names this backend
`HARDENED_PROCESS`, not `STRICT` or container isolation.

## 12. Future extension requirements

Any future Skill script runner or MCP Tool capable of local process execution must
reuse `ExecutionRequest`, `ExecutionSandbox`, `ExecutionPermit`,
`AuthorizedExecutionGateway`, the current Runtime's `ApprovalBroker`, ToolRegistry
execution-time review, and the shared `Redactor`. It must publish truthful backend
capabilities and must not add an unreviewed subprocess path. A future strong backend
may satisfy `STRICT`, but only after real socket/filesystem tests prove the
advertised OS-level protections.
