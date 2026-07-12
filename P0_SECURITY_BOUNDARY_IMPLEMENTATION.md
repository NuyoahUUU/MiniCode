# MiniCode P0 Security Boundary Implementation

## 1. Executive Summary

This P0 slice adds three compatibility-preserving boundaries to the existing
single-Agent Runtime without rewriting `Agent.run`: a common external-process
execution abstraction, pre-persistence redaction, and call-bound approval.
`run_command` and `run_tests` now share `HardenedSubprocessSandbox`; pytest is
classified as `CODE_EXECUTION`; and every approving interaction is converted to
an expiring, single-use Grant bound to one normalized ToolCall.

The implementation deliberately does not claim container or OS-level sandboxing.
On the current macOS backend an approved pytest run requests `STRICT` but executes
at `HARDENED_PROCESS` because network deny and read-only filesystem isolation are
not available. That degradation is explicit in approval, Trace, ToolResult, CLI,
and interactive output.

## 2. Pre-change Git baseline

- Working directory: `/Users/sunliang/Documents/Playground/MiniCode`
- Branch: `main`
- HEAD: `5149bcd30b8c1120535eafb52918bb2c316e0f95`
- Worktree: already dirty before P0 work. It contained one tracked modification
  (`docs/superpowers/specs/2026-07-11-interactive-streaming-chat-design.md`) and
  many untracked project files.
- No reset, checkout, clean, stash, commit, or broad add operation was performed.
- Pre-change exact offline suite: `317 passed in 11.33s`.

Because most of the current project tree was already untracked at baseline,
ordinary `git diff --stat` cannot represent this implementation accurately. The
explicit file list in section 17 is the authoritative P0 scope.

## 3. Actual design

The existing Runtime remains the sole execution path. `RuntimeSession` owns one
shared `Redactor`, `HardenedSubprocessSandbox`, and `ApprovalBroker`; these are
injected into the Registry and `ToolExecutor`. The latter continues to orchestrate
the existing Collaboration, Risk, Permission, Hook, and Registry stages.

No second Runtime, async loop, MCP implementation, Skill script execution, new
provider, RAG, vector store, or broader command allowlist was added.

## 4. Added and modified modules

- `minicode/execution/models.py`: immutable execution identity, policy,
  capability, request, authorization, and result records.
- `minicode/execution/environment.py`: minimal allowlisted child environment.
- `minicode/execution/sandbox.py`: protocol and hardened synchronous backend.
- `minicode/security/approval.py`: normalized argument identity and single-use
  Grant broker.
- `minicode/security/redaction.py`: structured and text redaction boundary.
- `minicode/agent/tool_executor.py`: approval lifecycle and execution
  authorization orchestration.
- `minicode/tools/shell_tools.py`: common Sandbox wiring for command and pytest.
- Trace, Artifact, SQLite, Memory, Tool exception, CLI, and interactive modules:
  shared redaction, approval audit, and truthful isolation reporting.

## 5. ExecutionSandbox data flow

```text
normalized ToolCall
  -> ExecutionPlan (requested/effective policy and capabilities)
  -> reviewed ExecutionAuthorization
  -> ExecutionRequest (argv, identities, cwd, limits, argument hash)
  -> cwd containment recheck
  -> minimal environment + temporary HOME/TMP
  -> subprocess.Popen(argv, shell=False, new POSIX session)
  -> bounded concurrent stdout/stderr drain
  -> timeout process-group TERM/KILL and reader join
  -> Redactor
  -> ExecutionResult
  -> ToolResult Observation
```

Python and pytest invocations use `sys.executable`. The bounded collector stores
at most the configured byte budget while continuing to drain both pipes, then
adds a stable truncation marker. Temporary directories are removed by
`TemporaryDirectory` before the result is returned.

## 6. ApprovalGrant data flow

```text
strict Pydantic normalize
  -> canonical sorted JSON
  -> SHA-256 argument identity
  -> ApprovalRequest
  -> interactive bool or --yes consent for this request only
  -> random expiring ApprovalGrant(scope=single_call)
  -> PermissionBroker audit
  -> immediate identity/policy/hash/expiry/replay verification
  -> consume once
  -> ToolRegistry execution-time review
  -> invoke
```

Session, run, ToolCall, Tool name, normalized arguments, requested/effective
policy, expiry, and consumed state must all match. A mismatch denies execution.
The Grant is process-local and unsigned; it is not presented as a cryptographic
capability.

## 7. Redaction data flow

Subprocess stdout/stderr is sanitized before it becomes a Tool observation. Tool
exceptions are sanitized in `BaseTool`. Trace events are recursively sanitized
at `JSONLTraceLogger.record`. Artifact body, summary, and metadata are sanitized
before file/SQLite writes. SQLite run, Skill description, Artifact, Permission,
Approval, and Memory write entry points sanitize their applicable text or
structured payloads. Approval UI summaries also pass through the same Redactor.

Redaction results expose only count and category labels. They do not retain raw
matches, full secret hashes, or reconstructable fragments. Trace, Artifact, and
SQLite files receive best-effort POSIX mode `0600`.

## 8. Current platform capability matrix

| Capability | Current macOS value | Notes |
|---|---:|---|
| Minimal environment | true | Explicit allowlist, no `os.environ.copy()` |
| Temporary HOME/TMP | true | Per execution, removed after use |
| cwd containment | true | Resolved path checked under workspace |
| Process-group termination | true | POSIX session plus TERM/KILL |
| CPU limit | true | POSIX resource limit |
| Memory limit | false | Not reliable via `RLIMIT_AS` on Darwin |
| Process-count limit | true | POSIX resource limit where available |
| Output limit | true | Bounded during pipe drain |
| Network isolation | false | No OS/container enforcement |
| Read-only filesystem isolation | false | No mount/container enforcement |
| Writable overlay | false | Not implemented |
| Symlink-safe filesystem isolation | false | No OS filesystem jail |

The capability object is computed at Runtime; non-POSIX systems may expose fewer
process lifecycle and resource protections.

## 9. `run_tests` behavior change

`run_tests` is now `PermissionLevel.CODE_EXECUTION` with approval required. It
requests a minimal environment, temporary directories, bounded output, timeout,
process-tree termination, network deny, and read-only workspace under `STRICT`.
On this backend the last two protections plus symlink-safe OS isolation are
unavailable, so an unapproved call does not execute. A user-approved degraded
call runs as `HARDENED_PROCESS` and reports the remaining host-access risk.

The existing pytest repair flow remains behaviorally compatible when explicit
per-call approval is provided. Its initial test, patch application, and final
verification each receive their own approval where required.

## 10. `--yes` behavior change

The public CLI option remains for automation compatibility. Internally it no
longer acts as a reusable run-wide boolean permission. Each ApprovalRequest
causes a new random Grant to be issued and consumed for exactly that call. Two
ToolCalls therefore have different `grant_id` values and neither can replay the
other's approval.

## 11. Enforced security invariants

1. Both executable Tools use one Sandbox interface.
2. `run_tests` cannot execute through the Agent path without approval.
3. Registry normalization precedes canonical hashing and all reviews.
4. Bool consent is converted immediately to a call-bound Grant.
5. Grant identity, argument hash, policy, expiry, and single-use state are
   checked immediately before invoke.
6. Registry performs execution-time policy review after Permission review.
7. Parent secrets are not inherited by child processes.
8. Child `HOME` and temp directories are execution-local.
9. Output is bounded while running, not sliced only after completion.
10. POSIX timeout targets the process group.
11. Unsupported isolation is observable and requires approved degradation.
12. Common secret patterns are sanitized before model Observation and disk.

## 12. Added and updated tests

- `tests/test_execution_sandbox.py`: environment isolation, temporary
  directories, cwd escape, shell metacharacters, bounded output, timeout tree
  cleanup, truthful capabilities, and STRICT degradation behavior.
- `tests/test_redaction.py`: nested sensitive values, authentication patterns,
  provider tokens, PEM, URIs, env/JSON text, false positives, Trace, Artifact,
  SQLite, ToolResult, and exception paths.
- `tests/test_call_bound_approval.py`: stable canonical identity, valid consume,
  replay, changed arguments, wrong identities/Tool/policy, expiry, distinct
  auto-approved Grants, denial-before-invoke, sanitized summaries, and SQLite
  approval lifecycle records.
- Existing security, interactive, and pytest-repair assertions were updated to
  require call-bound approval rather than restoring pytest as a safe command.

The test implementation was developed with red/green checkpoints: each new
module began with a failing import/behavior test, and the unapproved pytest marker
test failed before the ToolExecutor/Registry authorization wiring was added.

## 13. Complete test results

Focused security command:

```bash
python3 -m pytest -q \
  tests/test_execution_sandbox.py \
  tests/test_redaction.py \
  tests/test_call_bound_approval.py \
  -o addopts='' -p no:cacheprovider
```

Verification result: `26 passed`.

Required complete offline command:

```bash
env -u MINICODE_LLM_ENABLED \
    -u MINICODE_LLM_PROVIDER \
    -u MINICODE_LLM_API_KEY \
    -u MINICODE_LLM_BASE_URL \
    -u MINICODE_LLM_MODEL \
    -u MINICODE_LLM_FALLBACK \
    PYTHONDONTWRITEBYTECODE=1 \
    python3 -m pytest -q -o addopts='' -p no:cacheprovider
```

Verification result: `343 passed`.

## 14. Build result

Command:

```bash
python3 -m build --outdir /tmp/minicode-build.<random>
```

Result: success; `minicode-0.1.0.tar.gz` and
`minicode-0.1.0-py3-none-any.whl` were produced in the temporary output directory,
then that output directory was removed. Setuptools refreshed the already ignored
`minicode.egg-info/` intermediary; it was not staged.

## 15. Offline smoke results

### Read-only task

A temporary local Git workspace containing only copied `README.md` and
`AGENTS.md` was used:

```bash
MINICODE_LLM_ENABLED=false python3 -m minicode run \
  "summarize this repo" --workspace /tmp/minicode-readonly-smoke.<random> \
  --no-memory
```

Result: success. MiniCode used `repo_summary`, listed/read the two files, performed
read-only grep/git-diff observations, and produced a final summary. The temporary
workspace was removed.

An initial fixture without `.git` correctly produced a `git_diff` Tool error; the
fixture was corrected by initializing a temporary local Git repository and the
smoke was rerun successfully. No project source was changed by either attempt.

### Approval and pytest task

The broken pytest example was copied to a separate `/tmp` workspace and run with
a fake `MINICODE_LLM_API_KEY=sentinel_smoke_secret`:

- without approval, the first `run_tests` stopped at `CODE_EXECUTION` permission
  denial and the buggy expression remained unchanged;
- with `--yes`, call-bound approval events were recorded, requested isolation was
  `STRICT`, effective isolation was `HARDENED_PROCESS`, the bounded repair ran,
  and final pytest reported `4 passed in 0.00s`;
- the fake secret had zero matches under the temporary `.minicode` persistence
  tree;
- the temporary workspace was removed.

The CLI currently returns process status 0 while rendering an Agent-level failed
summary for the unapproved one-shot run. This pre-existing CLI exit-code semantic
was not changed in the P0 scope; denial and non-execution were verified from the
Tool result and unchanged source.

## 16. `git diff --stat`

At the evidence checkpoint, the literal command reported:

```text
.../2026-07-11-interactive-streaming-chat-design.md | 20 ++++++++++++++------
1 file changed, 14 insertions(+), 6 deletions(-)
```

That tracked modification existed before this task. Most repository content,
including the P0 files, was already represented under untracked top-level paths,
so Git cannot produce a useful P0 stat without staging, which this task forbids.
`git diff --check` completed with exit status 0.

## 17. All P0 files

Created:

- `minicode/execution/__init__.py`
- `minicode/execution/models.py`
- `minicode/execution/environment.py`
- `minicode/execution/sandbox.py`
- `minicode/security/approval.py`
- `minicode/security/redaction.py`
- `tests/test_execution_sandbox.py`
- `tests/test_redaction.py`
- `tests/test_call_bound_approval.py`
- `docs/security_execution_boundary.md`
- `docs/superpowers/plans/2026-07-12-p0-security-boundary.md`
- `P0_SECURITY_BOUNDARY_IMPLEMENTATION.md`

Modified for P0 wiring or behavior assertions:

- `README.md`
- `minicode/agent/events.py`
- `minicode/agent/loop.py`
- `minicode/agent/tool_executor.py`
- `minicode/cli.py`
- `minicode/context/artifact_store.py`
- `minicode/interactive.py`
- `minicode/memory/store.py`
- `minicode/runtime/permissions.py`
- `minicode/runtime/session.py`
- `minicode/security/models.py`
- `minicode/security/risk.py`
- `minicode/tools/base.py`
- `minicode/tools/registry.py`
- `minicode/tools/shell_tools.py`
- `minicode/trace/logger.py`
- `tests/test_fix_pytest_demo.py`
- `tests/test_interactive.py`
- `tests/test_security.py`

No generated source, audit report, sibling project, MCP code, provider code, or
Skill execution behavior was intentionally modified.

## 18. Mitigated risks

- Ambient parent credential leakage into executable Tools.
- Pytest misclassification as a safe command.
- Silent test execution without current consent.
- Approval reuse across calls, runs, Tools, arguments, expiry, or policy changes.
- Unbounded stdout/stderr accumulation and common pipe deadlocks.
- Direct-child-only timeout cleanup on POSIX.
- Common secrets flowing from subprocesses/exceptions into model context or disk.
- Misrepresenting unavailable network/filesystem protections as active.

## 19. Remaining risks

- Approved processes retain the current user's network and host filesystem
  permissions; this is the most important remaining boundary gap.
- There is no OS read-only workspace, writable overlay, alternate user, network
  namespace/filter, or symlink-safe filesystem jail.
- Grants are unsigned, in-process state and are not durable cross-process
  capabilities.
- Redaction is pattern/key based and cannot guarantee recognition of arbitrary
  novel secrets.
- A deliberately escaping process may exceed best-effort process-group cleanup;
  non-POSIX lifecycle enforcement is weaker.
- `git_diff` still uses its specialized direct `subprocess.run` implementation.
- One-shot Agent failures still have a CLI exit status of 0; changing CLI status
  semantics was outside this P0 task.

## 20. Recommended next phase (not implemented)

1. Add a separately tested strong backend that can truthfully advertise network
   deny, read-only filesystem, writable overlay, and symlink-safe containment.
2. Route any future executable Skill/MCP capability through the same
   `ExecutionSandbox`, `ExecutionAuthorization`, Approval, Registry review, and
   Redactor interfaces before enabling it.
3. Consider migrating `git_diff` to the execution abstraction only after its
   specialized Git safety contract has equivalent regression coverage.
4. Define non-zero CLI exit semantics for failed/cancelled one-shot runs as a
   separate compatibility change.
5. Extend redaction fixtures from newly supported providers without switching to
   destructive high-entropy matching.
