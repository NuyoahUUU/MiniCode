# P1-A Runtime State Foundation Implementation Plan

> **For agentic workers:** Implement inline in this session. Keep the P0 authorization order unchanged and use test-first, explicit-path commits.

**Goal:** Make structured run state, ToolCall lifecycle evidence, and versioned checkpoints participate in the existing Agent product path without implementing recovery.

**Architecture:** `RunContext` composes the existing `RunState` and becomes the aggregate for active Skill, ordered Skill attempts, steps, ToolCall ledger, Artifact references, permission summary, termination, and checkpoint sequence. A lifecycle sink connects `ToolExecutor` to the per-run ledger and a best-effort `CheckpointService`; a SQLite store reuses `.minicode/minicode.db` and applies the shared `Redactor` again at persistence.

**Tech Stack:** Python 3.11+, dataclasses, Pydantic v2, SQLite, pytest.

## Global Constraints

- Preserve `Agent.run`, CLI, RuleBased/Kimi behavior, Skill routing, context budgeting, Tool visibility, and P0 Broker/Gateway/Sandbox ordering.
- Never persist Approval Grants, Execution Permits, bearer values, raw Tool arguments/output, full Skill instructions, or unredacted task/error text.
- Checkpoint schema starts at integer version `1`; JSON is canonical UTF-8 with sorted keys and hash verification.
- Checkpoint failure is best-effort durability degradation, never authorization and never a reason to retry a Tool.
- Do not implement resume, replay, exactly-once execution, automatic Tool retry, MCP, RAG, semantic compression, or multi-Agent behavior.

### Task 1: State aggregate and Skill identity

**Files:** Create `minicode/runtime/run_context.py`; test in `tests/test_run_context.py` and `tests/test_active_skill_state.py`.

- [ ] Write failing behavior tests for controlled mutation, stable Skill hashes, ordered attempts, artifact deduplication, monotonic revisions, and read-only snapshots.
- [ ] Implement `ActiveSkillState`, `RunArtifactRef`, permission/termination summaries, and `RunContext` while keeping `RunState` authoritative for status and IDs.
- [ ] Run the focused state tests and commit explicit paths.

### Task 2: ToolCall ledger and checkpoint contract

**Files:** Create `minicode/runtime/tool_ledger.py` and `minicode/runtime/checkpoints.py`; modify `minicode/memory/store.py` only if shared SQLite initialization requires it; test in `tests/test_tool_call_ledger.py` and `tests/test_checkpoints.py`.

- [ ] Write failing behavior tests for the lifecycle state machine, recovery classification, idempotency keys, canonical JSON/hash verification, schema rejection, redaction, SQLite sequence uniqueness, and latest-by-sequence loading.
- [ ] Implement the minimal immutable records, codec, protocol, SQLite store, and best-effort checkpoint service.
- [ ] Run focused ledger/checkpoint tests and commit explicit paths.

### Task 3: Runtime product-path wiring

**Files:** Modify `minicode/runtime/session.py`, `minicode/agent/tool_executor.py`, `minicode/agent/loop.py`, and compatible model exports; test in `tests/test_runtime_checkpoint_integration.py` plus focused existing Agent/security tests.

- [ ] Write failing integration tests for run/Skill/Tool/terminal boundaries, denial/failure/cancellation, Artifact refs, safe Trace payloads, and checkpoint degradation.
- [ ] Allocate `RunContext` per run; route context/visibility/steps through it; connect Tool lifecycle transitions before/after real invoke; checkpoint terminal outcomes without changing authorization semantics.
- [ ] Run focused P1-A and P0 regression tests, then commit explicit paths.

### Task 4: Documentation, report, and release verification

**Files:** Create `docs/runtime_state_and_checkpoints.md` and `P1A_RUNTIME_STATE_FOUNDATION.md`; update `README.md`.

- [ ] Document schema v1, boundaries, `UNKNOWN_EFFECT`, redaction, non-restoration of Permit/Grant, best-effort durability, and explicitly deferred recovery.
- [ ] Run full offline tests, compileall, temporary-copy build, offline CLI smoke with SQLite inspection, diff checks, Git integrity checks, and secret assertions.
- [ ] Record exact evidence in the final report, commit explicit paths, and confirm a clean local branch without pushing.
