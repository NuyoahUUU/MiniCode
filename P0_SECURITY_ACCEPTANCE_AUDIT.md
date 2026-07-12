# MiniCode P0 Security Boundary Acceptance Audit

Audit date: 2026-07-12 (Asia/Shanghai)

Repository: `/Users/sunliang/Documents/Playground/MiniCode`

Mode: defensive, offline, read-only source review plus harmless temporary fixtures

Gate: **NO_GO**

## 1. Executive Summary

MiniCode is a local, offline-first AI coding Agent Runtime prototype intended for portfolio and interview demonstration. The P0 implementation adds a shared subprocess boundary, call-bound approval, and pre-persistence redaction. The implementation is substantial and most claimed controls are backed by behavioral tests.

The gate is nevertheless **NO_GO** for the P0 security contract because the approval invariant is not enforced at the executable Tool boundary. The normal Agent path normalizes the call, obtains and consumes a bound Grant, and then constructs an `ExecutionAuthorization`. However, `RunCommandTool` and `RunTestsTool` can be invoked directly with no authorization; `_execute` then creates a synthetic `direct_*` authorization with no Grant. `ToolRegistry.execute` also treats the mere presence of an `ExecutionAuthorization` as sufficient and does not verify its provenance through `ApprovalBroker`. A pure fake-sandbox fixture confirmed that an unapproved direct `run_tests` call reaches the sandbox interface with `approval_grant_id=None`. No real unapproved subprocess was executed.

The current CLI/Agent route behaved correctly in the existing tests: unapproved `run_tests` did not execute workspace code, and approved calls received distinct, expiring, single-use Grants. The gate therefore reflects a defense-in-depth boundary failure in the production Python API, not evidence that the current CLI model can directly forge a Grant.

Other results:

- Focused security suite: **26 passed in 2.90s**.
- Exact offline full suite: **343 passed in 14.42s**.
- Compile: pass.
- Literal `git diff --check`: pass.
- Offline build from a temporary source copy: pass; wheel and sdist produced.
- New synthetic persistence sentinel: absent from the temporary Trace, Artifact, and SQLite files.
- Actual macOS isolation: **HARDENED_PROCESS**, not STRICT.

Project stack: Python 3.11+, Typer, Pydantic v2, SQLite, pytest, setuptools/build. Portfolio strengths include a typed Agent runtime, deterministic offline provider, ToolUse loop, permission review, context/artifact compression, trace/memory persistence, and now a mostly well-evidenced subprocess/redaction boundary. The P0 boundary should not be presented as accepted until the executable Tool entrypoint enforces an unforgeable or broker-verified authorization invariant.

## 2. Bound Code Snapshot

- Branch: `main`
- HEAD: `5149bcd30b8c1120535eafb52918bb2c316e0f95`
- P0 scope manifest SHA-256: `54326116bf7a006480d0d2df578f38dfcb990efbd276cfebc00e7f5b00f72b5f`
- Platform: `macOS-26.5.1-arm64-arm-64bit` / Darwin arm64.
- Git state at start: one tracked modification plus a predominantly untracked implementation tree.

The manifest digest binds the 14 requested production modules and three focused test files listed in the task. It is separate from Git HEAD because nearly all current project source is untracked. The implementation report was treated only as a claim source and was not used as proof.

## 3. Existing Test Results

### Focused security tests

Command:

```bash
python3 -m pytest -q \
  tests/test_execution_sandbox.py \
  tests/test_redaction.py \
  tests/test_call_bound_approval.py \
  -o addopts='' -p no:cacheprovider
```

Result: `26 passed in 2.90s`, exit 0.

### Exact offline full suite

Command:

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

Result: `343 passed in 14.42s`, exit 0.

### Compile, build, and whitespace checks

- `PYTHONPYCACHEPREFIX=<temporary> python3 -m compileall -q minicode`: exit 0.
- `git diff --check`: exit 0.
- `python3 -m build --no-isolation --outdir <temporary> <temporary-source-copy>`: exit 0; produced `minicode-0.1.0-py3-none-any.whl` and `minicode-0.1.0.tar.gz`.

The temporary source copy contained only `pyproject.toml`, `README.md`, and `minicode/`. `--no-isolation` prevented dependency downloads. The output and copy were removed after verification.

## 4. Source Contract Review

### Execution path

`RuntimeSession` creates one shared `Redactor`, `HardenedSubprocessSandbox`, and `ApprovalBroker`, then injects them into the Registry and Agent (`minicode/runtime/session.py:65-113`). Both executable Tools call the same `_execute` helper and use `context.execution_sandbox` (`minicode/tools/shell_tools.py:41-61`, `98-112`, `136-189`).

`run_tests` declares `PermissionLevel.CODE_EXECUTION` and `approval_required=True` (`minicode/tools/shell_tools.py:87-96`). `ToolExecutor.execute` normalizes with strict Pydantic validation before hashing, collaboration review, permission review, or approval (`minicode/agent/tool_executor.py:78-100`; `minicode/tools/registry.py:121-157`).

On the intended Agent path, the Grant is consumed before Registry invocation (`minicode/agent/tool_executor.py:233-317`). This path is sound in the tested synchronous flow.

### Approval boundary defect

The defense fails closed only at the orchestrated path, not at the executable Tool boundary:

- Registry requires only a non-`None` `execution_authorization`; it does not verify that an `ApprovalBroker` issued or consumed it (`minicode/tools/registry.py:98-118`).
- `_execute` creates a new `ExecutionAuthorization` when none is supplied, using `direct_*` IDs and no approval Grant (`minicode/tools/shell_tools.py:146-162`).
- The Tool then checks only Tool name and arguments hash before invoking the sandbox (`minicode/tools/shell_tools.py:163-189`).

The harmless fake-sandbox fixture produced:

```text
DIRECT_RUN_TESTS_EXECUTE_CALLED=True
DIRECT_RUN_TESTS_RESULT_OK=True
DIRECT_AUTH_GRANT_ID=None
DIRECT_AUTH_ALLOW_DEGRADED=False
```

This fixture did not execute a subprocess. On the current macOS backend, a direct unapproved `run_tests` request would also encounter the STRICT degradation check because `allow_degraded=False`; that does not repair the authorization invariant and would change on a backend capable of STRICT execution. Actively forging authorization to run a real process was outside the allowed audit boundary and was not attempted.

### Process boundary

- Child environment is an explicit allowlist; there is no `os.environ.copy()` (`minicode/execution/environment.py:7-23`).
- `HOME`, `TMPDIR`, `TMP`, and `TEMP` are per-execution directories under `TemporaryDirectory` (`minicode/execution/sandbox.py:209-215`).
- Resolved `cwd` must be a directory below resolved workspace before spawn (`minicode/execution/sandbox.py:164-174`).
- `Popen` receives an argv tuple/list, `shell=False`, closed stdin, and a new POSIX session (`minicode/execution/sandbox.py:216-230`).
- stdout and stderr are drained concurrently into one shared byte budget while the process is running (`minicode/execution/sandbox.py:43-61`, `231-260`, `339-349`).
- POSIX timeout termination targets the process group with TERM then KILL (`minicode/execution/sandbox.py:245-260`, `352-373`).
- Darwin deliberately skips `RLIMIT_AS` (`minicode/execution/sandbox.py:376-398`).

## 5. Test Quality Review

| Test group | Classification | Evidence and limitations |
|---|---|---|
| `tests/test_execution_sandbox.py` | **BEHAVIORAL** | Starts real local child processes; verifies environment removal, temporary HOME cleanup, cwd refusal, literal metacharacters, bounded dual-stream output, and process-group timeout cleanup (`:56-201`). It does not and should not claim unavailable network/read-only isolation. |
| `tests/test_call_bound_approval.py` | **BEHAVIORAL** | Exercises Broker mismatch/replay/expiry logic and real Agent flows, including non-execution without approval and distinct Grants for two ToolCalls (`:120-346`). It does not test direct executable Tool invocation, forged authorization provenance, or plan/execution policy drift. |
| `tests/test_redaction.py` | **BEHAVIORAL** | Reads actual Trace and Artifact files and SQLite rows, and verifies exception/subprocess observation redaction (`:37-200`). |
| `test_subprocess_tool_result_is_redacted_before_model_trace_or_artifact` | **MISLEADING** | Despite its name, it checks only the immediate `ToolResult`; it never writes or reads a model Trace or Artifact (`tests/test_redaction.py:165-183`). Persistence is covered separately by `test_trace_artifact_sqlite_and_memory_persist_only_redacted_values`. |
| Capability/degradation test | **BEHAVIORAL** | Verifies reported flags, STRICT refusal without degradation, and a real degraded child execution (`tests/test_execution_sandbox.py:169-201`). Process-count effectiveness is not stress-tested. |

No focused test relies on a global Broker, shared Grant, or test order. The tests create isolated brokers, agents, and temporary workspaces. The direct `ExecutionRequest` helper in sandbox tests is appropriate for backend unit testing, but it is not evidence that executable Tools enforce approval.

## 6. Redaction Persistence Review

The shared runtime Redactor is applied at the required write/observation boundaries:

- Subprocess stdout/stderr before `ExecutionResult` and Tool observation (`minicode/execution/sandbox.py:262-315`).
- Trace event mapping before JSONL append (`minicode/trace/logger.py:64-82`).
- Artifact content, summary, and metadata before file and SQLite writes (`minicode/context/artifact_store.py:38-89`).
- SQLite run tasks, trace paths, skill descriptions, artifact metadata, permission metadata, approval metadata, and Memory candidate values (`minicode/memory/store.py:116-197`, `224-340`, `343-386`).
- Tool exception text before `ToolResult` (`minicode/tools/base.py:39-56`).

A new fixed sentinel, `P0_ACCEPTANCE_SENTINEL_20260712_FIXED`, was written through the public Trace, Artifact, Permission-event, and Memory write APIs in a temporary workspace. Three persistence classes existed (Trace JSONL, Artifact text, SQLite DB), and a fixed-string path-only scan found no sentinel occurrence: `SENTINEL_PERSISTED=NO`. The temporary workspace was removed.

Structured sensitive keys and common Bearer/Basic/URI/provider/PEM/env/JSON-like formats are covered (`minicode/security/redaction.py:10-27`, `40-115`, `132-168`). Redaction is pattern-based and cannot guarantee discovery of arbitrary novel secrets.

The existing false-positive test covers a commit hash, artifact ID, source path, and ordinary assertion (`tests/test_redaction.py:77-88`) but does not explicitly cover UUID, `tool_call_id`, or arguments hash. A harmless additional fixture confirmed all requested normal identifiers were preserved with zero redactions. This evidence is runtime-only and is not yet a regression test.

## 7. Capability Truthfulness

Current runtime capability output on Darwin arm64:

| Capability | Observed | Assessment |
|---|---:|---|
| Minimal child environment | true | Supported and behavior-tested. |
| Temporary HOME/TMP | true | Supported and behavior-tested. |
| cwd containment | true | Path-level check; not an OS jail. |
| Process-group termination | true | POSIX behavior-tested. |
| CPU limit | true | `resource` available; no exhaustion test. |
| Address-space memory limit | false | Truthful for Darwin; `RLIMIT_AS` is deliberately skipped. |
| Process-count limit | true | `RLIMIT_NPROC` exists; effective enforcement is not stress-tested. |
| Output limit | true | Behavior-tested during pipe drain. |
| Network isolation | false | Truthful. |
| Read-only filesystem | false | Truthful. |
| Writable overlay | false | Truthful. |
| OS-level symlink-safe jail | false | Truthful. |

`STRICT`, `HARDENED_PROCESS`, and `NONE` are explicit enum values (`minicode/execution/models.py:9-12`). `run_tests` requests STRICT, but the current backend degrades it to HARDENED_PROCESS when network, read-only filesystem, or symlink-safe isolation is unavailable (`minicode/execution/sandbox.py:95-162`).

Actual current isolation is therefore **HARDENED_PROCESS**: minimal environment, temporary HOME/TMP, cwd precheck, bounded output, resource limits, and process-group lifecycle; no network or host-filesystem isolation.

## 8. Limitations and Unverified Items

- **UNVERIFIED:** No active attempt was made to forge `ExecutionAuthorization` and run a real unapproved subprocess. The structural/fake-backend evidence is sufficient to reject the boundary, and a real bypass attempt would exceed the defensive task constraints.
- **UNVERIFIED:** Network denial, read-only workspace, writable overlay, and OS-level symlink-safe jail cannot be verified because the backend truthfully does not implement them.
- **UNVERIFIED:** Reliable Darwin address-space memory limiting is not implemented.
- **UNVERIFIED:** Deliberately escaping process trees (double-fork/session escape) were not tested.
- **UNVERIFIED:** Concurrent multi-thread consumption of one Grant was not stress-tested; the current runtime is synchronous and `ApprovalBroker` has no explicit lock.
- **PASS_WITH_LIMITATIONS:** `RLIMIT_NPROC` availability was observed, but effective macOS process-count enforcement was not stress-tested.
- No network, external service, sibling repository, real credential value, `.env.local` content, SSH key, or Codex Sandbox escape was accessed.

## 9. Acceptance Matrix

| # | Contract | Status | Evidence / reason |
|---:|---|---|---|
| 1 | `run_command` and `run_tests` share `ExecutionSandbox` | **PASS** | Both use `_execute` and the injected sandbox (`shell_tools.py:41-61`, `98-112`, `136-189`). |
| 2 | `run_tests` requires CODE_EXECUTION approval | **FAIL** | Agent path passes; direct Tool invocation creates authorization without a Grant (`shell_tools.py:146-162`). |
| 3 | Schema normalization precedes approval | **PASS** | First ToolExecutor action is strict Registry normalization (`tool_executor.py:78-83`). |
| 4 | Grant binds identities, Tool, canonical args, policies, expiry, scope | **PASS** | Immutable Grant fields and policy comparisons (`approval.py:36-53`, `99-147`). |
| 5 | Single-consumption protection | **PASS** | Broker `_consumed` check and insert (`approval.py:111-147`); replay test passes. |
| 6 | Tests cover changed args/IDs/expiry/replay/distinct calls | **PASS** | Parameterized mismatch, expiry, replay, and two-call Agent tests (`test_call_bound_approval.py:132-225`, `301-323`). |
| 7 | Explicit child-environment allowlist | **PASS** | `minimal_execution_environment` builds a new dict (`environment.py:7-23`). |
| 8 | Per-execution HOME/temp and cleanup | **PASS** | TemporaryDirectory plus behavior test (`sandbox.py:209-215`; test `:56-87`). |
| 9 | cwd constrained before execution | **PASS_WITH_LIMITATIONS** | Resolved pre-spawn containment (`sandbox.py:164-174`); no OS symlink-safe jail/race defense. |
| 10 | argv array and `shell=False` | **PASS** | `Popen(request.argv, shell=False)` (`sandbox.py:216-224`). |
| 11 | stdout/stderr bounded during execution | **PASS** | Concurrent drain into shared bounded collector (`sandbox.py:43-61`, `231-260`). |
| 12 | Timeout terminates process group | **PASS_WITH_LIMITATIONS** | POSIX TERM/KILL behavior-tested; deliberate session escape unverified (`sandbox.py:352-373`). |
| 13 | Capability declaration matches macOS | **PASS_WITH_LIMITATIONS** | Observed flags match code and tests; process-count effectiveness not stress-tested. |
| 14 | STRICT/HARDENED_PROCESS/NONE distinguished | **PASS** | Enum and planning logic are explicit (`models.py:9-12`; `sandbox.py:95-162`). |
| 15 | Unsupported isolation honestly declared | **PASS** | All five unsupported properties are false; Darwin memory limit false. |
| 16 | Subprocess output redacted before Observation | **PASS** | stdout/stderr redacted before result construction (`sandbox.py:262-315`). |
| 17 | Trace/Artifact/SQLite use Redactor | **PASS** | Unified runtime injection plus boundary-level sanitization. |
| 18 | Structured and common text formats covered | **PASS_WITH_LIMITATIONS** | Key/pattern coverage is broad but necessarily heuristic (`redaction.py:10-115`). |
| 19 | Normal identifiers/paths preserved | **PASS_WITH_LIMITATIONS** | Existing test is partial; supplemental fixture covered UUID, ToolCall ID, arguments hash, commit, artifact ID, and path. |
| 20 | Tests inspect actual Trace/Artifact/SQLite persistence | **PASS** | Actual files and DB rows are read (`test_redaction.py:91-147`). One separately named test is misleading. |

## 10. Findings by Severity

### High — P0-001: Executable Tool boundary can synthesize or accept unverified authorization

Impact: the CODE_EXECUTION approval invariant depends on all callers using `ToolExecutor`. Direct production-Python invocation can reach the sandbox interface without an issued/consumed Grant; Registry authorization is a freely constructible data object rather than broker-verified provenance.

Evidence: `minicode/tools/registry.py:98-118`; `minicode/tools/shell_tools.py:146-189`; fake-sandbox result above.

### Medium — P0-002: Tests do not lock down all executable entrypoints

Impact: the full suite can pass while the Tool boundary remains bypassable. Current tests prove the normal Agent flow, not the invariant at `BaseTool`/Registry/Sandbox boundaries.

Evidence: `tests/test_call_bound_approval.py:229-323`; absence of a direct invocation denial test.

### Low — P0-003: Redaction test name overstates persistence coverage

Impact: readers may infer model Trace and Artifact persistence were exercised by the subprocess-specific test when only immediate ToolResult content was checked. Separate persistence coverage prevents this from becoming a functional failure.

Evidence: `tests/test_redaction.py:165-183` versus `:91-147`.

### Repository hygiene — P0-004: Baseline simulation fails diff-check and contains sensitive runtime/browser artifacts

Impact: the project is not ready for a broad baseline commit. Details and a safe commit plan are in `GIT_BASELINE_PLAN.md`.

## 11. Gate Decision

**NO_GO**

The P0 boundary must not be accepted as an end-to-end call-bound approval boundary until every executable Tool invocation requires broker-verified, single-use authorization and no production fallback synthesizes authorization. Passing tests and truthful HARDENED_PROCESS reporting are necessary but do not override this failed invariant.

## 12. Required Remediations

1. Remove the production fallback that creates `direct_*` `ExecutionAuthorization` in `minicode/tools/shell_tools.py`.
2. Make executable Tools fail closed when authorization is missing, has no Grant for an approval-required call, or has not been verified/consumed by the active Broker.
3. Centralize authorization verification at the narrowest executable boundary (Registry or Sandbox), not only in Agent orchestration. Avoid relying on a freely constructible dataclass as proof of approval.
4. Add harmless unit tests with a recording fake sandbox:
   - direct `RunTestsTool.invoke` without authorization must not call `execute`;
   - Registry with `approved=True` but no verified Grant must not call `execute`;
   - a fabricated/mismatched authorization must not call `execute`;
   - a consumed Grant cannot authorize a second Tool invocation;
   - plan/effective-policy mismatch between approval and execution must fail closed.
5. Rename or extend the misleading subprocess redaction test so that its name matches its assertions, while retaining the existing real persistence test.
6. Add explicit regression cases for UUID, `tool_call_id`, and arguments hash preservation.
7. Apply the baseline hygiene plan before any broad initial commit.

## 13. Evidence Index

| Evidence | Location |
|---|---|
| Project purpose and entrypoint | `README.md:1-45`; `pyproject.toml:1-32`; `minicode/__main__.py:1-5` |
| Runtime service wiring | `minicode/runtime/session.py:65-113` |
| Strict normalization | `minicode/tools/registry.py:121-157`; `minicode/agent/tool_executor.py:78-83` |
| Grant model and consume checks | `minicode/security/approval.py:15-53`, `64-152` |
| Intended consume-before-invoke path | `minicode/agent/tool_executor.py:233-338` |
| Authorization gap | `minicode/tools/registry.py:98-118`; `minicode/tools/shell_tools.py:146-189` |
| Sandbox process controls | `minicode/execution/sandbox.py:43-61`, `164-315`, `339-398` |
| Environment allowlist | `minicode/execution/environment.py:7-23` |
| Redaction patterns | `minicode/security/redaction.py:10-27`, `40-168` |
| Trace persistence boundary | `minicode/trace/logger.py:64-82` |
| Artifact persistence boundary | `minicode/context/artifact_store.py:38-89` |
| SQLite/Memory persistence boundaries | `minicode/memory/store.py:116-197`, `224-386` |
| Sandbox behavioral tests | `tests/test_execution_sandbox.py:56-201` |
| Approval behavioral tests | `tests/test_call_bound_approval.py:120-346` |
| Redaction persistence tests | `tests/test_redaction.py:37-200` |

## Recommended Next Steps

Treat P0-001 as the next small, test-first change. Preserve the current Agent path and compatibility, but make the executable boundary fail closed. After the focused regression suite passes, rerun the exact 343-test offline suite, compile, temporary-copy build, sentinel persistence fixture, and temporary-index baseline check. Only then reconsider the gate.
