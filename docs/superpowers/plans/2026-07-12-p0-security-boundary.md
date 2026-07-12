# MiniCode P0 Security Boundary Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add one truthful hardened process boundary, call-bound single-use approvals, and one reusable pre-persistence redaction boundary without rewriting `Agent.run`.

**Architecture:** `HardenedSubprocessSandbox` owns subprocess lifecycle and reports real capabilities. `ApprovalBroker` binds normalized Tool arguments and run identities before execution. `Redactor` is injected at subprocess, Trace, Artifact, SQLite, and exception boundaries so the model and disk receive sanitized values.

**Tech Stack:** Python 3.11+ standard library, Pydantic 2, pytest.

## Global Constraints

- Do not commit, reset, checkout, clean, stash, or overwrite unrelated dirty-worktree changes.
- Do not implement MCP, Skill script execution, multi-Agent, RAG, embeddings, or new providers.
- Keep existing Tool names and public parameter schemas.
- Never label process hardening as strict OS/container isolation.
- Every production change follows a failing security regression test.

---

### Task 1: Unified redaction boundary

**Files:**
- Create: `minicode/security/redaction.py`
- Create: `tests/test_redaction.py`
- Modify: `minicode/trace/logger.py`
- Modify: `minicode/context/artifact_store.py`
- Modify: `minicode/memory/store.py`
- Modify: `minicode/tools/base.py`

**Deliverable:** Recursive sensitive-key and conservative text-pattern redaction, with count/categories, applied before Trace/Artifact/SQLite persistence and Tool exception return.

- [ ] Write tests for nested keys, Bearer/Basic, API prefixes, PEM, credential URIs, env assignments, JSON log fields, false-positive preservation, Trace, Artifact, SQLite, and exception paths.
- [ ] Run `tests/test_redaction.py` and verify RED because the module does not exist.
- [ ] Implement `Redactor` and `RedactionResult` without storing secret hashes or fragments.
- [ ] Inject one shared Redactor into persistence and exception boundaries; create files with POSIX `0600` best effort.
- [ ] Run redaction and existing Artifact/Memory/Trace tests to GREEN.

### Task 2: Hardened subprocess execution boundary

**Files:**
- Create: `minicode/execution/__init__.py`
- Create: `minicode/execution/models.py`
- Create: `minicode/execution/environment.py`
- Create: `minicode/execution/sandbox.py`
- Create: `tests/test_execution_sandbox.py`

**Deliverable:** Frozen request/result/policy/capability models and a synchronous backend using argv + `shell=False`, minimal environment, temporary HOME/TMP, bounded concurrent pipe draining, timeout process-group termination, cleanup, and truthful degraded-policy reporting.

- [ ] Write tests for secret-free environment, temporary HOME, cwd escape, metacharacter non-execution, bounded stdout/stderr, cleanup, capabilities, and STRICT fail-closed/degraded behavior.
- [ ] Run `tests/test_execution_sandbox.py` and verify RED.
- [ ] Implement capability and policy models.
- [ ] Implement `HardenedSubprocessSandbox.execute()` with process groups, bounded collectors, resource-limit best effort, Redactor integration, and deterministic termination reasons.
- [ ] Run execution tests to GREEN.

### Task 3: Call-bound approval

**Files:**
- Create: `minicode/security/approval.py`
- Create: `tests/test_call_bound_approval.py`
- Modify: `minicode/agent/events.py`
- Modify: `minicode/agent/tool_executor.py`
- Modify: `minicode/runtime/permissions.py`

**Deliverable:** Canonical normalized-argument hash, expiring single-use `ApprovalGrant`, mutable `ApprovalBroker` consumption state, and auditable request/grant/consume events.

- [ ] Write tests for canonical order, correct one-time use, replay, argument/tool/run/call mismatch, expiry, and distinct grants for two auto-approved calls.
- [ ] Run `tests/test_call_bound_approval.py` and verify RED.
- [ ] Implement request/grant models and broker verification.
- [ ] Add `session_id` to `ToolExecutionRequest`; convert callback/`--yes` bool consent into a new Grant per request.
- [ ] Verify Grant immediately before Registry execution and persist only sanitized approval metadata.
- [ ] Run approval, Agent event, and ToolExecutor tests to GREEN.

### Task 4: Route run_command and run_tests through the boundary

**Files:**
- Modify: `minicode/tools/base.py`
- Modify: `minicode/tools/registry.py`
- Modify: `minicode/tools/shell_tools.py`
- Modify: `minicode/security/models.py`
- Modify: `minicode/security/risk.py`
- Modify: `minicode/runtime/session.py`
- Modify: `minicode/agent/loop.py`
- Modify: `minicode/cli.py`
- Modify: `minicode/interactive.py`
- Modify: `tests/test_tools.py`
- Modify: `tests/test_security.py`
- Modify: `tests/test_fix_pytest_demo.py`

**Deliverable:** Both process Tools use the same Sandbox; `run_tests` is `CODE_EXECUTION`, requires a call-bound approval, requests STRICT policy, and runs only as explicitly approved `HARDENED_PROCESS` degradation on the current backend.

- [ ] Add failing tests proving unapproved pytest never executes and both Tools use the Sandbox.
- [ ] Replace both direct `subprocess.run` calls with `ExecutionRequest` construction using `sys.executable` for pytest/Python commands.
- [ ] Wire shared Sandbox/Redactor/ApprovalBroker through RuntimeSession and ToolExecutor.
- [ ] Expose requested/effective isolation and unavailable protections in ToolResult, Trace, CLI, and interactive output.
- [ ] Update pytest repair tests to approve each request through bound grants, never by restoring `COMMAND_SAFE`.
- [ ] Run focused security, Tool, Agent, and pytest-repair tests to GREEN.

### Task 5: Documentation, report, and verification

**Files:**
- Create: `docs/security_execution_boundary.md`
- Create: `P0_SECURITY_BOUNDARY_IMPLEMENTATION.md`
- Modify: `README.md`

**Deliverable:** Accurate threat model, flows, capability matrix, remaining risks, full evidence, and no false STRICT claim.

- [ ] Update README and add the security boundary document.
- [ ] Run the three new security test files.
- [ ] Run the complete offline suite with the exact environment-unset command.
- [ ] Build into a temporary output directory.
- [ ] Run offline read-only and temporary pytest approval smokes.
- [ ] Run `git diff --check`, record `git diff --stat` plus final `git status --short`, and write the implementation report.
