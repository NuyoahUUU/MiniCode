# MiniCode P0.1 Approval Boundary Closure Final Acceptance

Audit date: 2026-07-12 (Asia/Shanghai)

Repository: `/Users/sunliang/Documents/Playground/MiniCode`

Mode: independent, offline, read-only source/test review plus existing tests and temporary-directory verification

Gate: **GO_WITH_LIMITATIONS**

## 1. Executive Summary

The original HIGH finding **P0-001 is closed in the bound working-tree snapshot**. The only product-supported executable Tools are `run_command` and `run_tests`; both fail closed without an `ExecutionPermit`, both enter the same `AuthorizedExecutionGateway`, and the Gateway asks the current Runtime's `ApprovalBroker` to verify and atomically consume a registered, call-bound, single-use Permit before invoking `ExecutionSandbox.execute()`.

No production `direct_*` authorization fallback remains. No legacy `ExecutionAuthorization` type remains in Python source. `approved=True` is still a consent input to the orchestration path, but it is not accepted as an execution credential by Registry or Tool code. Unknown/fabricated, mismatched, expired, consumed, concurrently replayed, and policy-drifted Permits fail before the recording Sandbox is called.

The Gate is `GO_WITH_LIMITATIONS`, not an unqualified `GO`, because the accepted boundary remains intentionally process-local and does not provide a strong OS sandbox. On this macOS host the effective isolation is `HARDENED_PROCESS`; network denial and read-only filesystem isolation are unavailable. Permits are unsigned in-process bearer capabilities backed by locked Broker state, Redactor coverage is heuristic, and malicious Python already inside the MiniCode process is outside the claimed boundary. The existing regression tests also do not mutate every request/plan subfield as an independent test case, although the current source derives or checks those fields before process launch.

MiniCode remains a local, offline-first Python 3.11+ coding-Agent Runtime prototype for portfolio/interview demonstration. Its relevant stack is Python, Pydantic v2, Typer, SQLite, pytest, setuptools, and the standard-library subprocess/resource APIs (`README.md:1-16`; `pyproject.toml:1-32`). Portfolio-strength evidence includes strict ToolCall normalization, a typed Query Loop, Broker-backed call-bound execution, deterministic offline tests, truthful capability reporting, persistence redaction, and 367 passing offline tests. This acceptance does not claim production-grade containment.

## 2. Bound Code Snapshot

Baseline captured before verification:

```text
pwd: /Users/sunliang/Documents/Playground/MiniCode
branch: main
HEAD: 5149bcd30b8c1120535eafb52918bb2c316e0f95
platform: Darwin 25.5.0 arm64
python: Python 3.12.7
git diff --check: exit 0
```

Required-file SHA-256 binding:

| File | SHA-256 |
|---|---|
| `minicode/execution/gateway.py` | `b16f94863aa9d4cf6d0f9592b3f33af0d80414c2657c72679b6a14edaa000f7a` |
| `minicode/execution/models.py` | `d992859b12450b16cb5967dfabe355f62d8fd229f5d95e46bea2ec4c04351dce` |
| `minicode/security/approval.py` | `b1c5040140749ed1f3506b6614031db92174d4e4205fbd39ed60f09ee12d2659` |
| `minicode/tools/base.py` | `bd4cfcd17e19a4bc07113a3260d5103b26676fd3b304c58179bbe90276ff950f` |
| `minicode/tools/registry.py` | `397f802246bcaacba5548184461a401ae66d643cf9abcf9ad02a2dd8b6329198` |
| `minicode/tools/shell_tools.py` | `70b29d5043bd58674680291e5231ae7abcc0b845890d191798e89cf6f3c36aa1` |
| `minicode/runtime/session.py` | `24fa051c4ed95ca04a53ec5f21ea9664b5db22caa1bb45a2140f427a61b5ed96` |
| `minicode/agent/tool_executor.py` | `6c37d55307dcd97a454565c8297ccac6a33f67489d8dfdb26d7c884445ed6fcc` |
| `tests/test_execution_authorization_boundary.py` | `f113cba9d907e8ceb55fe69c097bf1503bbf1cfc1e126bfce62aaae7069aa618` |
| `tests/test_call_bound_approval.py` | `8e15394b0cb3babda363e76866b2281cd3015f1e612eee7d2187d503b8840697` |
| `tests/test_execution_sandbox.py` | `8b3a1d4b363bcdb7da4709b615336f01246cbc670463ef26190b48a1da9376a8` |
| `tests/test_redaction.py` | `1d8b0b841aa4abe937ee101dffa25ae8ee2445acc2b53ea84246d007180ee56e` |

The same hashes were recomputed after tests/build verification and were unchanged. The repository was already dirty before this audit: one tracked documentation modification plus a predominantly untracked project tree. Those pre-existing changes were preserved.

## 3. Original P0-001

`P0_SECURITY_ACCEPTANCE_AUDIT.md:209-247` rejected the earlier boundary because executable Tools could synthesize `direct_*` authorization and Registry accepted a freely constructible `ExecutionAuthorization` object without consulting the active Broker. A fake Sandbox demonstrated that direct unapproved `run_tests` reached the Sandbox interface.

The closure criterion used here is stricter than the normal Agent happy path: every product-supported executable Tool route must require a Permit registered by the current Runtime Broker, bound to the actual call and plan, and consumed once before Sandbox invocation. The remediation report was treated only as a list of claims to verify.

## 4. Source Contract Review

| Contract item | Status | Evidence |
|---|---|---|
| Legacy `ExecutionAuthorization` removed | **PASS** | Exact word search in `minicode/**/*.py` and `tests/**/*.py` returned zero matches. `ExecutionAuthorizationError` is a distinct structured error class (`gateway.py:19-22`), not the removed credential model. |
| Production `direct_*` fallback removed | **PASS** | `direct_` search over execution/security/tools/agent/runtime Python source returned zero matches; `_execute` now rejects missing Gateway or Permit (`shell_tools.py:131-165`). |
| Runtime owns one Broker/Gateway/Sandbox group | **PASS** | Creation and injection are explicit (`runtime/session.py:67-73`, `97-120`). A temporary Runtime identity check returned true for Registry/Gateway/Broker/Sandbox object identity relationships. |
| Executable Tool cannot synthesize authorization | **PASS** | Tools only read `ToolContext.execution_permit` and call Gateway; missing values raise `execution_authorization_required` (`tools/base.py:26-36`; `shell_tools.py:141-165`). |
| Strict normalization precedes approval/execution | **PASS** | Registry uses Pydantic `strict=True`, rejects unknown fields, and serializes normalized JSON (`registry.py:137-173`); ToolExecutor begins with normalization and hashes that call (`tool_executor.py:90-100`). Direct executable invocation repeats strict validation (`base.py:46-62`). |
| ToolExecutor requests consent and issues Permit | **PASS** | Consent/Grant flow is `tool_executor.py:118-181`; executable Permit issue is `:331-364`; Registry handoff is `:378-388`. No bool or ordinary data object is passed as the credential. |
| Registry distinguishes executable Tools | **PASS** | `BaseTool.is_executable=False` by default (`base.py:39-45`); only `RunCommandTool` and `RunTestsTool` opt in (`shell_tools.py:22-33`, `81-91`). Runtime inspection returned exactly those two executable Tools. |
| Missing Permit fails closed | **PASS** | Registry rejects before Tool invoke (`registry.py:110-121`); direct Tool path rejects before Gateway/Sandbox (`shell_tools.py:141-165`). |
| `approved=True` is not authorization | **PASS** | `approved` is used by risk/consent logic (`registry.py:94-109`; `tool_executor.py:147-157`), while Registry separately requires `execution_permit` (`registry.py:110-121`). |
| Gateway is the supported executable boundary | **PASS_WITH_LIMITATIONS** | Both executable Tools call only `_execute -> gateway.execute` (`shell_tools.py:47-55`, `99-107`, `131-165`); the only general `Popen` is in Sandbox. The specialized non-executable `git_diff` subprocess path remains an accurately documented exception. |
| Gateway checks actual call and request | **PASS** | It recomputes the canonical hash, derives expected argv/cwd/timeout/output, obtains the actual plan, invokes Broker verification, constructs fixed resource limits, then calls Sandbox (`gateway.py:54-119`, `122-159`). Resource limits are constructed inside the Gateway rather than accepted as caller input. |
| Current Broker is authoritative | **PASS** | Gateway holds the Broker (`gateway.py:28-35`) and calls `verify_and_consume_execution_permit()` (`:84-97`); Broker requires registered-object equality (`approval.py:195-201`). |
| Broker registry is authoritative | **PASS** | Locked `_permits`, `_permit_status`, and Grant-to-Permit state are initialized at `approval.py:102-107`; issuance registers state at `:140-182`. |
| Verify/consume is atomic | **PASS** | One `RLock` covers lookup, stored-object comparison, status/expiry, identity/argument/policy comparisons, and issued-to-consumed transition (`approval.py:184-252`). |
| Permit consumed before Sandbox | **PASS** | Consumption completes at `approval.py:246-252`; only afterward does Gateway build the request and call `sandbox.execute()` (`gateway.py:98-119`). |
| Sandbox failure cannot restore Permit | **PASS** | There is no rollback path after consumption; behavior test confirms a throwing Sandbox is called once and replay is rejected (`test_execution_authorization_boundary.py:677-707`). |
| Plan drift fails closed | **PASS** | Gateway re-reads plan (`gateway.py:84`) and Broker compares requested/effective policies, isolation levels, unavailable protections, and degraded state (`approval.py:231-245`). |
| Execution-time arguments are rehashed | **PASS** | Direct/Registry paths strictly normalize, Tool passes `args.model_dump(mode="json")`, and Gateway recomputes the hash (`shell_tools.py:47-55`, `99-107`; `gateway.py:58-64`). |
| Authorization failure is safe in ToolResult/Trace | **PASS_WITH_LIMITATIONS** | ToolResult receives only a stable error category (`base.py:63-70`) and policy-drift Trace omits normalized arguments (`test_execution_authorization_boundary.py:597-630`). Trace persistence always passes through Redactor (`trace/logger.py:64-82`). The structured ToolResult category is not itself passed through a literal Redactor call; it contains no raw argument, Permit, or exception text. |
| Capability claims are truthful | **PASS_WITH_LIMITATIONS** | Current capability computation reports no network/read-only/writable-overlay/symlink-safe isolation and no Darwin memory limit (`sandbox.py:70-93`). Runtime observation matched it exactly. |

## 5. Execution Path Review

Repository-wide process-launch search found the following production call points:

| Call point | Purpose | Executable Tool | Through Gateway | Acceptable |
|---|---|---:|---:|---:|
| `minicode/execution/sandbox.py:216` | General argv-based subprocess execution for `run_command` and `run_tests`; `shell=False` | Yes | Yes, `gateway.py:119` | **PASS** |
| `minicode/tools/git_tools.py:42` | Fixed `git ls-files --cached -z --` enumeration | No | No | **PASS_WITH_LIMITATIONS** |
| `minicode/tools/git_tools.py:77` | Fixed `git check-attr -z --all -- <policy-filtered paths>` | No | No | **PASS_WITH_LIMITATIONS** |
| `minicode/tools/git_tools.py:137` | Fixed `git diff --no-ext-diff --no-textconv ... -- <filtered paths>` | No | No | **PASS_WITH_LIMITATIONS** |

No `os.system`, `shell=True`, `create_subprocess_shell`, alternate `subprocess.Popen`, `subprocess.call/check_*`, `os.spawn/exec`, asyncio subprocess, multiprocessing Process, or `pty.spawn` call was found in Python source.

`git_diff` is the declared exception, not a second generic executable Tool: it does not set `is_executable=True`, accepts only a workspace path and output limit, builds fixed Git argv internally, filters tracked paths through `SecurityPolicy`, omits filter-bound paths, and disables external diff/text conversion (`git_tools.py:13-29`, `31-165`). It cannot execute a model-provided arbitrary command. This audit does not claim it was migrated to Gateway.

## 6. Broker and Permit Review

`ExecutionPermit` binds Permit/Grant IDs, session/run/ToolCall/Tool identity, canonical arguments hash, requested/effective policy, requested/effective isolation, unavailable protections, issue/expiry, single-call scope, origin, and degradation approval (`execution/models.py:75-97`).

`ApprovalBroker.issue_execution_permit()` accepts only an equal Grant already in the current Broker, rejects consumed/expired Grants and duplicate Permit issuance, then stores the Permit and status under the Broker lock (`security/approval.py:140-182`). `verify_and_consume_execution_permit()` looks up the random `permit_id` and requires the supplied immutable record to equal registered state before checking live status and actual call fields (`:184-245`). A caller reusing only a real Grant ID with a fabricated Permit ID is rejected as unknown.

This is authoritative in-process registry verification, not cryptographic signature verification. An exact copy of a live bearer capability is still a bearer capability; defending against arbitrary code that can read or mutate trusted process memory is outside the documented boundary.

## 7. Atomic Consumption Review

**PASS.** `threading.RLock` is created at `approval.py:107`. The entire Permit verification and state transition occurs inside `with self._lock` at `:195-252`. There is no gap between verification and marking consumed. The state transition occurs before Gateway reaches Sandbox.

The barrier-based two-thread test contains no sleep or ordering assumption and asserts one execution, one `execution_authorization_consumed` failure, and one total Sandbox call (`test_execution_authorization_boundary.py:632-675`). The separate Sandbox-exception test confirms consumption is final (`:677-707`).

## 8. Policy and Argument Binding

The approved call is normalized and hashed before approval (`tool_executor.py:90-100`). At execution, each executable Tool derives its actual argv/cwd/timeout/output from the strict Pydantic model (`shell_tools.py:35-55`, `93-107`). Gateway independently derives the same tuple from normalized arguments and rejects differences before Broker consumption (`gateway.py:60-83`, `122-159`). It then obtains a fresh plan and Broker-compares:

- `session_id`, `run_id`, `tool_call_id`, and Tool name;
- canonical normalized arguments SHA-256;
- requested and effective execution policy;
- requested and effective isolation;
- unavailable protections;
- degraded/`allow_degraded` state;
- expiry and consumption status.

`ExecutionRequest.resource_limits` is not caller supplied to Gateway. Gateway constructs it after successful Permit consumption, setting CPU seconds from the already-bound timeout and retaining fixed `ResourceLimits` defaults for memory/process/open-file/file-size limits (`gateway.py:98-118`; `models.py:30-36`). This removes a caller-controlled resource-limit drift surface, though existing boundary tests do not assert each constructed limit separately.

## 9. Existing Test Quality Review

| Test group / claimed invariant | Classification | Evidence and limitation |
|---|---|---|
| Direct `RunTestsTool` and `RunCommandTool` without Permit | **BEHAVIORAL** | Parameterized real Tool invocation with recording Sandbox; ToolResult fails and calls remain zero (`test_execution_authorization_boundary.py:233-251`). |
| Strict direct schema/no unknown fields | **BEHAVIORAL** | Invalid coercion/extra field keeps Permit issued and Sandbox calls zero (`:254-303`). |
| Registry `approved=True` without Permit | **BEHAVIORAL** | Registry returns required error; Sandbox calls zero (`:306-325`). |
| Fabricated Permit, including reuse of real Grant ID | **BEHAVIORAL** | Fabricated Permit ID retains real Grant ID and is rejected unknown; Sandbox calls zero (`:328-353`). |
| Correct Permit executes once; replay fails | **BEHAVIORAL** | One success, second consumed error, one Sandbox call (`:414-443`). |
| Concurrent consume has one winner | **BEHAVIORAL** | Barrier + two threads, no sleep/order dependency, one Sandbox call (`:632-675`). |
| Sandbox exception leaves consumed state | **BEHAVIORAL** | First call raises, replay fails consumed, Sandbox call count one (`:677-707`). |
| Session/run/ToolCall/Tool/arguments binding | **BEHAVIORAL** | Parameterized Gateway mismatches all fail before Sandbox (`:475-517`). |
| argv binding | **BEHAVIORAL** | Changed argv rejected while Permit stays issued (`:446-472`). |
| cwd/timeout/output/resource-limit field-by-field mutation | **INSUFFICIENT** | Current source derives/checks cwd, timeout, and output and constructs resource limits, but existing focused tests do not independently mutate each field. |
| Requested/effective policy, isolation, unavailable protection, degradation field-by-field mutation | **INSUFFICIENT** | Aggregate actual-plan drift and several mutated Permit fields are behavior-tested (`:519-595`), but every plan subfield is not a separate case. Source comparison is complete at `approval.py:231-245`. |
| Two `--yes` executable calls get distinct call/Permit IDs | **BEHAVIORAL** | Two real Agent calls execute and Trace records two distinct Permit and ToolCall IDs (`test_call_bound_approval.py:302-337`). Per-Permit replay is covered by the generic replay test, not repeated separately for both Agent-issued Permits. |
| `run_tests` remains CODE_EXECUTION | **BEHAVIORAL** | Metadata/source at `shell_tools.py:81-91`; unapproved Agent test proves workspace pytest side effect does not occur (`test_call_bound_approval.py:229-248`). |
| `run_command` policy and `shell=False` remain | **BEHAVIORAL** | Security policy tests in the full suite cover blocked/allowlisted forms; sandbox metacharacter test proves literal argv behavior (`test_execution_sandbox.py:100-118`); `Popen(..., shell=False)` is structural evidence (`sandbox.py:216-224`). |
| Redactor false-positive identifiers | **BEHAVIORAL** | UUID, ToolCall ID, run ID, Artifact ID, arguments SHA-256, commit hash, path, and normal error remain byte-for-byte unchanged with zero redactions (`test_redaction.py:84-100`). |
| Trace/Artifact/SQLite/Memory sentinel persistence | **BEHAVIORAL** | Real files and SQLite rows are read; original sentinel count is asserted zero (`test_redaction.py:103-159`). |
| Authorization Trace category excludes raw arguments | **BEHAVIORAL** | Real Trace read asserts stable rejection reason and absence of `normalized_arguments` (`test_execution_authorization_boundary.py:597-630`). |

No reviewed test was classified `MISLEADING` after the P0.1 rename: `test_approved_subprocess_tool_result_is_redacted_before_observation` now matches its immediate ToolResult assertions (`test_redaction.py:177-225`).

## 10. Focused Test Results

Command (with `PYTHONDONTWRITEBYTECODE=1` added to avoid repository cache writes):

```bash
python3 -m pytest -q \
  tests/test_execution_authorization_boundary.py \
  tests/test_call_bound_approval.py \
  tests/test_execution_sandbox.py \
  tests/test_redaction.py \
  -o addopts='' -p no:cacheprovider
```

Fresh result: **50 passed in 2.63s**, exit 0.

## 11. Full Test Results

The specified LLM variables were unset and `.pyc` creation disabled:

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

Fresh result: **367 passed in 16.30s**, exit 0.

The full run was offline by configuration. No network access or real credential read was attempted.

## 12. Build and Compile Results

| Check | Status | Result |
|---|---|---|
| `compileall` | **PASS** | `PYTHONPYCACHEPREFIX=<temporary> python3 -m compileall -q minicode`, exit 0; temporary root removed. |
| Temporary-copy build | **PASS** | `python3 -m build --no-isolation --outdir <temporary-output> <temporary-source-copy>`, exit 0. |
| Build artifacts | **PASS** | Temporary output contained `minicode-0.1.0.tar.gz` and `minicode-0.1.0-py3-none-any.whl`; temporary root removed. |
| `git diff --check` | **PASS** | Fresh exit 0 after build/test verification. |
| Repository hygiene | **PASS_WITH_LIMITATIONS** | No repository `dist/` or `build/` was created and status remained unchanged before report creation. An ignored root `minicode.egg-info/` is present; this audit's build did not target it because the build ran only from a temporary source copy. |

## 13. Capability Truthfulness

A temporary Runtime inspection produced:

```json
{
  "requested_isolation": "STRICT",
  "effective_isolation": "HARDENED_PROCESS",
  "unavailable_protections": [
    "network_isolation",
    "filesystem_read_only_isolation",
    "symlink_safe_workspace_isolation"
  ],
  "network_isolation": false,
  "filesystem_read_only_isolation": false,
  "writable_overlay": false,
  "symlink_safe_workspace_isolation": false,
  "memory_limit": false
}
```

The current isolation level is therefore **HARDENED_PROCESS**. The implementation truthfully distinguishes `STRICT`, `HARDENED_PROCESS`, and `NONE` (`execution/models.py:10-13`); planning degrades unsupported `run_tests` protections to `HARDENED_PROCESS` (`sandbox.py:95-162`); Sandbox refuses unapproved STRICT degradation (`:164-200`). The docs accurately state that network and host filesystem access are not OS-isolated (`docs/security_execution_boundary.md:130-180`, `196-219`; `README.md:702-741`, `816-824`).

## 14. Remaining Limitations

- Effective macOS isolation is `HARDENED_PROCESS`, not `STRICT`.
- No OS/container network denial, read-only workspace, writable overlay, or symlink-safe filesystem jail is implemented.
- Reliable Darwin address-space limiting is not advertised; process-count effectiveness and hostile process-group escape are not exhaustively tested.
- Execution Permits are random process-local, unsigned bearer capabilities backed by Broker state, not cross-process cryptographic tokens.
- Arbitrary malicious Python already executing in the MiniCode process, reading process memory, replacing trusted objects, or monkeypatching Broker/Gateway/Sandbox is outside this boundary.
- Redactor behavior is pattern/key based and cannot prove removal of unknown secret formats.
- `git_diff` retains three specialized fixed Git subprocess calls and is not migrated to Gateway.
- Existing focused tests do not independently mutate every cwd/timeout/output/resource-limit and policy subfield; source-level derivation/comparison was independently reviewed.
- Authorization ToolResults contain stable allowlisted error codes rather than raw data; Trace persistence is Redactor-protected, but the ToolResult authorization-exception branch does not literally call Redactor on the constant code.

## 15. Acceptance Matrix

| Invariant | Status | Source evidence | Test evidence | Limitation |
|---|---|---|---|---|
| direct authorization fallback removed | **PASS** | `shell_tools.py:131-165`; zero `direct_` matches | Direct Tool tests `:233-251` | None |
| old `ExecutionAuthorization` removed | **PASS** | Zero exact-word Python matches | Full suite passes | `ExecutionAuthorizationError` remains intentionally |
| executable Tool without Permit fails closed | **PASS** | `registry.py:110-121`; `shell_tools.py:141-165` | Boundary tests `:233-251` | None |
| `approved=True` cannot execute | **PASS** | Separate Permit requirement in Registry | Boundary test `:306-325` | None |
| fabricated Permit invalid | **PASS** | Broker registry equality `approval.py:195-201` | Boundary test `:328-353` | Process-local bearer model |
| Broker is source of truth | **PASS** | `approval.py:94-107`, `140-252` | Fabrication/replay tests | In-process only |
| Gateway is product execution entry | **PASS_WITH_LIMITATIONS** | `shell_tools.py:47-55`, `99-107`, `131-165`; `gateway.py:119` | Direct/Registry tests | Fixed non-executable `git_diff` exception |
| actual arguments rechecked before execution | **PASS** | `gateway.py:58-83`, `122-159` | Hash/argv tests `:446-517` | No independent cwd/timeout/output cases |
| execution plan rechecked before execution | **PASS** | `gateway.py:84-97`; `approval.py:231-245` | Drift tests `:561-630` | Not every plan field is isolated in a separate test |
| Permit consumed before Sandbox | **PASS** | `approval.py:246-252`; `gateway.py:98-119` | Sandbox-failure test `:677-707` | None |
| Permit single use | **PASS** | Broker status transition | Replay test `:414-443` | None |
| concurrent consumption atomic | **PASS** | One locked critical section | Barrier test `:632-675` | In-process thread scope |
| Sandbox failure cannot replay | **PASS** | No rollback after consume | Test `:677-707` | None |
| authorization failure does not call Sandbox | **PASS** | Fail-closed Tool/Gateway/Broker order | Direct/fabrication/drift tests | None |
| authorization error is sanitized | **PASS_WITH_LIMITATIONS** | Stable code only in ToolResult; Trace Redactor `trace/logger.py:64-82` | Trace rejection test `:597-630` | ToolResult code branch has no literal Redactor call |
| current capability claims are true | **PASS_WITH_LIMITATIONS** | `sandbox.py:70-93`, `95-162` | Capability test `test_execution_sandbox.py:169-201`; runtime observation | Weak isolation remains |
| focused tests pass | **PASS** | N/A | 50 passed, exit 0 | Existing coverage gaps stated |
| full tests pass | **PASS** | N/A | 367 passed, exit 0 | Offline environment only |
| build/compile/diff-check pass | **PASS** | N/A | All exit 0 | Build performed from temp copy |

## 16. Findings by Severity

### Critical

None.

### High

None. The original HIGH P0-001 is closed.

### Medium

None.

### Low

1. **P0.1-L01 — Field-by-field regression coverage is incomplete.** The source checks or derives all process-adjacent request values, but focused tests do not independently change cwd, timeout, output limit, each constructed resource limit, and every plan subfield. This is a regression-test precision gap, not an observed bypass.
2. **P0.1-L02 — Authorization ToolResult sanitization is constant-category based.** Authorization exceptions produce only stable codes and Trace is redacted, but the authorization-specific ToolResult branch does not call Redactor. No raw input reaches this branch in the current implementation.

## 17. Gate Decision

**GO_WITH_LIMITATIONS**

P0-001 is genuinely closed for the current product-supported executable Tool surface. `run_command` and `run_tests` require a current-Broker-registered Permit, bind it to the actual normalized call and execution plan, atomically consume it before Sandbox launch, reject replay/concurrent replay, and have no alternative generic process-launch path. No NO_GO condition in the acceptance specification was observed.

Recommended next steps, outside this acceptance task:

1. Add focused parameterized regression cases for each independently meaningful request/plan field when future test work is authorized.
2. If the contract requires every ToolResult branch to invoke Redactor literally, route the stable authorization code through the shared Redactor in a later small test-first change.
3. Treat stronger network/filesystem isolation as a separate P1 scope; do not relabel the current backend as STRICT.
4. Preserve the current Gateway/Broker invariant for any future executable Skill or MCP path.

No fix, P1 feature, MCP, Skill script runner, RAG, checkpoint, Runtime refactor, Git baseline commit, staging, or commit was started.

## 18. Evidence Index

| Evidence | Location |
|---|---|
| Original P0-001 and required remediation | `P0_SECURITY_ACCEPTANCE_AUDIT.md:209-250` |
| Permit record | `minicode/execution/models.py:75-97` |
| Gateway verification/consumption order | `minicode/execution/gateway.py:39-119` |
| Independent execution-parameter derivation | `minicode/execution/gateway.py:122-159` |
| Broker authoritative state and lock | `minicode/security/approval.py:94-107` |
| Permit issue and registration | `minicode/security/approval.py:140-182` |
| Atomic verify/consume | `minicode/security/approval.py:184-252` |
| Direct Tool fail-closed path | `minicode/tools/shell_tools.py:131-165` |
| Registry missing-Permit rejection | `minicode/tools/registry.py:66-135` |
| Strict normalization | `minicode/tools/registry.py:137-173`; `minicode/tools/base.py:46-62` |
| Runtime shared service wiring | `minicode/runtime/session.py:67-73`, `93-120` |
| ToolExecutor consent/Grant/Permit/handoff | `minicode/agent/tool_executor.py:90-181`, `331-388` |
| Sandbox capability/plan/process launch | `minicode/execution/sandbox.py:64-224` |
| Specialized Git subprocess exception | `minicode/tools/git_tools.py:31-165` |
| Direct/Registry/fabrication/replay tests | `tests/test_execution_authorization_boundary.py:233-443` |
| Identity/argument/plan binding tests | `tests/test_execution_authorization_boundary.py:446-630` |
| Concurrency and post-failure replay tests | `tests/test_execution_authorization_boundary.py:632-707` |
| Agent approval and distinct Permit tests | `tests/test_call_bound_approval.py:229-337` |
| Sandbox behavior/capability tests | `tests/test_execution_sandbox.py:56-201` |
| Redaction false-positive and persistence tests | `tests/test_redaction.py:84-159`, `177-225` |
| Trace Redactor boundary | `minicode/trace/logger.py:64-82` |
| Current boundary documentation | `docs/security_execution_boundary.md:16-107`, `130-219` |

Final repository status is the pre-existing status plus this one allowed report; no product/test file status changed during the audit. The complete `git status --short` was re-run after report creation and is reproduced below:

```text
 M docs/superpowers/specs/2026-07-11-interactive-streaming-chat-design.md
?? .DS_Store
?? .env.example
?? .gitignore
?? .playwright-cli/
?? AGENTS.md
?? GIT_BASELINE_PLAN.md
?? MINICODE.md
?? MINICODE_ARCHITECTURE_AUDIT.md
?? Makefile
?? P0_1_APPROVAL_BOUNDARY_REMEDIATION.md
?? P0_1_FINAL_ACCEPTANCE.md
?? P0_SECURITY_ACCEPTANCE_AUDIT.md
?? P0_SECURITY_BOUNDARY_IMPLEMENTATION.md
?? README.md
?? docs/.DS_Store
?? docs/audit/
?? docs/claude_code_architecture_notes.md
?? docs/design.md
?? docs/interview/
?? docs/project_structure.md
?? docs/resume.md
?? docs/security_execution_boundary.md
?? docs/superpowers/.DS_Store
?? docs/superpowers/plans/2026-07-10-collaboration-enforcement.md
?? docs/superpowers/plans/2026-07-10-context-budgeting.md
?? docs/superpowers/plans/2026-07-10-kimi-provider-integration.md
?? docs/superpowers/plans/2026-07-10-memory-hygiene.md
?? docs/superpowers/plans/2026-07-10-pytest-failure-analyzer-integration.md
?? docs/superpowers/plans/2026-07-10-second-pytest-analysis-demo.md
?? docs/superpowers/plans/2026-07-10-tool-metadata-fail-closed.md
?? docs/superpowers/plans/2026-07-11-progressive-skill-discovery.md
?? docs/superpowers/plans/2026-07-11-runtime-stabilization.md
?? docs/superpowers/plans/2026-07-12-claude-style-skill-packages.md
?? docs/superpowers/plans/2026-07-12-dynamic-skill-rerouting.md
?? docs/superpowers/plans/2026-07-12-list-files-no-progress.md
?? docs/superpowers/plans/2026-07-12-p0-security-boundary.md
?? docs/superpowers/plans/2026-07-12-runtime-phase-0-2.md
?? docs/superpowers/plans/2026-07-12-skill-resource-runtime.md
?? docs/superpowers/specs/2026-07-10-collaboration-enforcement-design.md
?? docs/superpowers/specs/2026-07-10-context-budgeting-design.md
?? docs/superpowers/specs/2026-07-10-kimi-provider-integration-design.md
?? docs/superpowers/specs/2026-07-10-memory-hygiene-design.md
?? docs/superpowers/specs/2026-07-10-pytest-failure-analyzer-integration-design.md
?? docs/superpowers/specs/2026-07-10-second-pytest-analysis-demo-design.md
?? docs/superpowers/specs/2026-07-10-tool-metadata-fail-closed-design.md
?? docs/superpowers/specs/2026-07-11-progressive-skill-discovery-design.md
?? docs/superpowers/specs/2026-07-11-runtime-stabilization-design.md
?? docs/superpowers/specs/2026-07-12-claude-style-skill-packages-design.md
?? docs/superpowers/specs/2026-07-12-dynamic-skill-rerouting-design.md
?? docs/superpowers/specs/2026-07-12-list-files-no-progress-design.md
?? docs/superpowers/specs/2026-07-12-runtime-phase-0-2-design.md
?? docs/superpowers/specs/2026-07-12-skill-resource-runtime-design.md
?? docs/superpowers/specs/2026-07-12-stdio-mcp-client-design.md
?? examples/
?? minicode/
?? output/
?? pyproject.toml
?? tests/
```

## 19. Machine-Readable JSON

```json
{
  "original_finding": "P0-001",
  "direct_fallback_removed": true,
  "legacy_authorization_removed": true,
  "authoritative_gateway": "minicode.execution.gateway.AuthorizedExecutionGateway.execute",
  "authoritative_broker_method": "minicode.security.approval.ApprovalBroker.verify_and_consume_execution_permit",
  "permit_consumption_atomic": true,
  "permit_consumed_before_sandbox": true,
  "direct_tool_invocation_fails_closed": true,
  "registry_without_permit_fails_closed": true,
  "fabricated_permit_rejected": true,
  "replay_rejected": true,
  "concurrent_consume_single_winner": true,
  "argument_binding_verified": true,
  "execution_plan_binding_verified": true,
  "focused_tests": "50 passed in 2.63s; exit 0",
  "full_tests": "367 passed in 16.30s; exit 0; offline LLM variables unset",
  "build": "PASS; temporary source copy; wheel and sdist; exit 0",
  "compileall": "PASS; temporary pycache prefix; exit 0",
  "diff_check": "PASS; exit 0",
  "isolation_level": "HARDENED_PROCESS",
  "findings": {
    "critical": [],
    "high": [],
    "medium": [],
    "low": [
      "P0.1-L01 field-by-field regression coverage is incomplete",
      "P0.1-L02 authorization ToolResult uses stable categories without a literal Redactor call"
    ]
  },
  "gate": "GO_WITH_LIMITATIONS"
}
```
