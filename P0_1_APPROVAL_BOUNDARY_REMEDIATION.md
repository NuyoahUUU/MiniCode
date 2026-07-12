# MiniCode P0.1 Approval Boundary Remediation

Date: 2026-07-12 (Asia/Shanghai)

Repository: `/Users/sunliang/Documents/Playground/MiniCode`

## 1. Executive Summary

P0-001 is remediated in the current working tree. `run_command` and `run_tests`
now require a random, Broker-registered `ExecutionPermit` at the external-process
boundary. `AuthorizedExecutionGateway` recomputes the normalized-argument hash,
re-reads the actual execution plan, and asks the current Runtime's
`ApprovalBroker` to atomically verify and consume the Permit immediately before
calling `ExecutionSandbox.execute()`. It also independently derives the expected
argv, cwd, timeout, and output limit from the approved normalized arguments and
rejects any separately supplied execution request that differs.

The production fallback that created `direct_*` identities and an authorization
without a Grant has been removed. Missing, unknown, expired, consumed, fabricated,
identity-mismatched, argument-mismatched, or policy-drifted Permits fail closed
before the Sandbox is called. The current macOS backend remains truthfully reported
as `HARDENED_PROCESS`; this remediation does not add network or filesystem isolation.

## 2. Original NO_GO Finding

`P0_SECURITY_ACCEPTANCE_AUDIT.md` recorded HIGH finding P0-001 because the normal
Agent path consumed an `ApprovalGrant` and converted it to a freely constructible
`ExecutionAuthorization`, while direct executable Tool invocation could synthesize
`direct_*` authorization with no Grant. Registry checked only that an authorization
object was present. Approval therefore was not authoritative at the boundary that
could start a process.

## 3. Pre-change Baseline

- Working directory: `/Users/sunliang/Documents/Playground/MiniCode`
- Branch: `main`
- HEAD: `5149bcd30b8c1120535eafb52918bb2c316e0f95`
- Worktree: dirty before this task, with one tracked documentation modification and
  a predominantly untracked project tree.
- `git diff --check`: exit 0.
- Focused baseline: `26 passed in 4.73s`.
- Exact offline baseline: `343 passed in 23.06s`.
- No Git index mutation, staging, commit, reset, checkout, stash, or clean operation
  was performed.

## 4. Root Cause

The approval decision and the execution capability were conflated. `ToolExecutor`
consumed the authoritative Grant too early, then forwarded a dataclass whose fields
could be constructed by any caller. `shell_tools._execute()` made the defect worse
by creating the missing dataclass itself. Consequently, the process-adjacent code
could not ask the current Broker whether the capability was registered, live,
single-use, and bound to the actual call.

## 5. Chosen Authorization Design

The remediation separates two concepts:

- `ApprovalGrant`: records explicit user consent, one-shot `--yes` consent, or an
  existing policy auto-approval decision for one normalized call.
- `ExecutionPermit`: the random, process-local, Broker-registered execution bearer
  capability. It is the only credential accepted by executable Tools.

`AuthorizedExecutionGateway` is the narrow execution boundary. Registry injects
the Runtime-owned Gateway into executable Tools; Tools supply the actual normalized
arguments, call identities, argv, cwd, and limits; the Gateway independently derives
and checks the execution request, obtains the actual execution plan, verifies and
consumes the Permit, constructs the `ExecutionRequest`, and calls the Sandbox.

## 6. Broker State Model

`ApprovalBroker` owns locked in-process state for Grants and Permits. Each Permit
binds:

- random `permit_id` and its `approval_grant_id`;
- `session_id`, `run_id`, `tool_call_id`, and Tool name;
- canonical normalized-argument SHA-256;
- requested and effective execution policy;
- requested and effective isolation level;
- unavailable protections and degradation approval;
- issue and expiry timestamps;
- `single_call` scope;
- `explicit_user`, `cli_auto_yes`, or `policy_auto_approved` origin.

The authoritative Permit state is `issued`, `consumed`, or `expired`. A caller's
dataclass fields do not replace the Broker lookup.

## 7. Execution Permit Lifecycle

1. Registry strictly normalizes the `ToolCall` with the registered Pydantic schema.
2. Collaboration and Risk review run against the normalized call.
3. Explicit consent or the existing safe-command policy produces an
   `ApprovalGrant` with a visible origin.
4. For `run_command` or `run_tests`, the Broker creates one registered Permit.
5. ToolExecutor passes the Permit and independent actual call identities to Registry.
6. The executable Tool derives argv/cwd/limits from normalized arguments.
7. Gateway recomputes the canonical hash, derives expected argv/cwd/limits from the
   approved normalized arguments, and rejects request drift.
8. Gateway re-reads the actual plan.
9. Broker atomically verifies and consumes the Permit.
10. Gateway constructs `ExecutionRequest` and calls the Sandbox.

Consumption occurs before the Sandbox call and is never rolled back after Sandbox,
`Popen`, child return-code, timeout, or ToolResult failure.

## 8. Runtime Wiring

`RuntimeSession.create()` now creates and reuses exactly one `ApprovalBroker`, one
`HardenedSubprocessSandbox`, and one `AuthorizedExecutionGateway`. The Gateway owns
references to that Broker and Sandbox. The same Gateway is injected into
`ToolRegistry` and `ToolExecutor`. ToolExecutor rejects construction if its explicit
Broker does not match the Gateway Broker.

## 9. Fail-Closed Entry Points

- Direct `RunTestsTool.invoke` without a Permit: structured
  `execution_authorization_required`; Sandbox calls = 0.
- Direct `RunCommandTool.invoke` without a Permit: the same failure; Sandbox calls = 0.
- Registry with `approved=True` but no Permit: the same failure; Sandbox calls = 0.
- Fabricated Permit with a real Grant ID but no registered Permit ID:
  `execution_authorization_unknown`; Sandbox calls = 0.
- Registry identity drift: `execution_authorization_identity_mismatch`; Sandbox
  calls = 0.

Authorization errors expose only stable categories. Agent Trace records rejected
categories without normalized arguments or Permit contents.

## 10. Atomic Consumption

`ApprovalBroker` uses one `threading.RLock` around Grant issue/consume, Permit
issue, Permit lookup, expiry transition, mismatch verification, replay detection,
and the issued-to-consumed transition. A barrier-based two-thread test uses no
sleep or order assumption: exactly one consumer executes, exactly one receives
`execution_authorization_consumed`, and total fake-Sandbox calls equal one.

A separate test forces the first Sandbox call to raise. The Permit is still
consumed and the second attempt is rejected; Sandbox call count remains one.

## 11. Policy Binding

Approval binds the requested policy, effective policy, requested isolation,
effective isolation, unavailable protections, and degradation flag. Gateway calls
`plan_for_tool()` again at execution time. Any drift fails with
`execution_authorization_policy_mismatch` before Sandbox invocation. STRICT
degradation is allowed only when the Permit binds that exact degraded plan.

`policy_auto_approved` is limited to normalized calls the existing RiskClassifier
already permits without user approval, such as the narrow safe-command allowlist.
It does not authorize workspace writes, pytest, unknown commands, or blocked paths.

## 12. Test Additions

`tests/test_execution_authorization_boundary.py` adds recording-fake coverage for:

- both direct executable Tool entrypoints without Permit;
- strict direct-entry schema validation with no coercive argument bypass;
- direct-entry rejection of unknown fields;
- Registry `approved=True` without Permit;
- fabricated/unknown Permit and real-Grant-ID-only forgery;
- registered Permit success and replay;
- expiry, identity, argument hash, Permit mutation, and execution-plan drift;
- mismatch between approved normalized arguments and actual argv/cwd/limits;
- Trace rejection category without raw arguments;
- atomic concurrent consume;
- Sandbox exception after consumption.

Existing approval tests now require distinct Permit IDs for two `--yes` ToolCalls.
The misleading subprocess redaction test was renamed and now uses a valid
Broker-issued Permit. Redactor false-positive coverage explicitly includes UUID,
ToolCall ID, run ID, Artifact ID, canonical arguments SHA-256, Git commit hash, and
ordinary file path.

## 13. Focused Test Result

Command:

```bash
python3 -m pytest -q \
  tests/test_execution_authorization_boundary.py \
  tests/test_call_bound_approval.py \
  tests/test_execution_sandbox.py \
  tests/test_redaction.py \
  -o addopts='' -p no:cacheprovider
```

Result: `50 passed in 2.44s`, exit 0.

## 14. Full Test Result

The exact offline command from the acceptance specification completed with
`367 passed in 9.68s`, exit 0. The count increased from 343 only because of the
new boundary regressions.

## 15. Build and Compile Result

- `PYTHONPYCACHEPREFIX=<temporary> python3 -m compileall -q minicode`: exit 0;
  the temporary cache root was cleaned.
- `python3 -m build --no-isolation --outdir <temporary-output>
  <temporary-source-copy>`: exit 0.
- Build artifacts in the temporary directory:
  `minicode-0.1.0-py3-none-any.whl` and `minicode-0.1.0.tar.gz`.
- `git diff --check`: exit 0.
- Production `direct_` fallback search: zero matches in `minicode/execution`,
  `minicode/security`, `minicode/tools`, and `minicode/agent`.

## 16. Sentinel Result

A unique synthetic Bearer-style sentinel was sent through an approved subprocess
ToolResult, Trace write, Artifact write, and SQLite permission-event write in a
temporary workspace. Results:

- ToolResult original sentinel hits: 0.
- Persisted original sentinel hits: 0.
- Files scanned under temporary `.minicode`: 15.
- Persistence classes present: Trace, Artifact, SQLite.
- Temporary workspace removed automatically.

## 17. Changed Files

Production and wiring:

- `minicode/execution/__init__.py`
- `minicode/execution/gateway.py` (new)
- `minicode/execution/models.py`
- `minicode/security/approval.py`
- `minicode/tools/base.py`
- `minicode/tools/registry.py`
- `minicode/tools/shell_tools.py`
- `minicode/runtime/session.py`
- `minicode/agent/tool_executor.py`
- `minicode/agent/loop.py`

Tests:

- `tests/test_execution_authorization_boundary.py` (new)
- `tests/test_call_bound_approval.py`
- `tests/test_agent.py`
- `tests/test_redaction.py`
- `tests/test_security.py`
- `tests/test_tools.py`
- `tests/test_runtime_architecture.py`
- `tests/test_skill_resource_tool.py`

Documentation:

- `README.md`
- `docs/security_execution_boundary.md`
- `P0_1_APPROVAL_BOUNDARY_REMEDIATION.md` (new)

The original audit, Git baseline plan, and architecture audit were not modified.

## 18. Remaining Limitations

- Current effective isolation on macOS is `HARDENED_PROCESS`, not `STRICT`.
- Network denial, read-only workspace, writable overlay, and OS-level symlink-safe
  isolation remain unavailable.
- Permits are random process-local bearer capabilities backed by Broker state, not
  cryptographically signed cross-process tokens.
- Malicious Python already executing inside the MiniCode process is part of the
  trusted computing base; this slice does not provide anti-monkeypatch guarantees.
- Pattern-based redaction cannot prove detection of arbitrary novel secret formats.
- `git_diff` retains its specialized direct subprocess path and was not changed.

## 19. Self-Assessment Against P0-001

The P0-001 implementation defect is fixed in this working tree:

- no production direct authorization fallback remains;
- executable Tools cannot treat `approved=True` or object presence as a Permit;
- the current Broker's registered state is checked at the process-adjacent Gateway;
- verification and consumption are atomic and single-use;
- actual normalized arguments, independent call identities, and the actual plan are
  rechecked before Sandbox invocation;
- expected argv/cwd/limits are independently derived from approved arguments and
  compared with the actual execution request before Permit consumption;
- replay, concurrent replay, execution failure, and policy drift are covered by
  deterministic regression tests.

This is a remediation self-assessment, not a claim of independent re-audit. P1,
strong Sandbox work, MCP, multi-Agent work, and Git baseline commits were not started.

## 20. Evidence Index

| Evidence | Location |
|---|---|
| Permit record | `minicode/execution/models.py:76` |
| Broker lock and authoritative state | `minicode/security/approval.py:100-107` |
| Permit issue | `minicode/security/approval.py:140` |
| Atomic verify-and-consume | `minicode/security/approval.py:184` |
| Gateway hash/request/plan recheck and Sandbox call | `minicode/execution/gateway.py:60-119` |
| Deterministic execution-request derivation | `minicode/execution/gateway.py:122-166` |
| Runtime shared Gateway wiring | `minicode/runtime/session.py:65-74` |
| ToolExecutor Permit issue and audit | `minicode/agent/tool_executor.py:356-424` |
| Registry missing-Permit rejection | `minicode/tools/registry.py:108-123` |
| Direct Tool fail-closed boundary | `minicode/tools/shell_tools.py:136-169` |
| Direct/Registry/fabrication tests | `tests/test_execution_authorization_boundary.py:240-404` |
| Approved-arguments versus actual-request test | `tests/test_execution_authorization_boundary.py:446-479` |
| Drift and Trace tests | `tests/test_execution_authorization_boundary.py:561-630` |
| Atomicity and execution-failure tests | `tests/test_execution_authorization_boundary.py:632-705` |
| Distinct `--yes` Permit test | `tests/test_call_bound_approval.py:301-329` |
| Redaction false-positive and ToolResult tests | `tests/test_redaction.py:85-229` |
