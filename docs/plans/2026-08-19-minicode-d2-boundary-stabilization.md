# MiniCode D2 Boundary Stabilization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task with verification checkpoints.

**Goal:** Reduce orchestration coupling around the public `Agent` facade while preserving all Runtime authority, behavior, evidence, and public CLI contracts.

**Architecture:** Keep `Agent` as the public facade. Introduce narrow coordinators that receive existing authorities and return immutable execution data; coordinators must not own duplicate run state, ledger state, authorization, checkpoint schema, or termination policy. Persistence and Eval evidence work remain separate slices after the Agent slice is green.

**Tech Stack:** Python 3.11+, Pydantic, Typer, SQLite, pytest, standard library.

## Global Constraints

- Architecture changes; authority does not.
- Runtime behavior, Eval behavior, datasets, Context semantics, Safety, Recovery, Memory, Artifact semantics, and CLI contracts remain unchanged.
- `RunState` remains the status and identity authority.
- `RunContext` remains the run aggregate and state container.
- `ToolCallLedger` remains the Tool lifecycle authority.
- `TerminationPolicy` remains the termination decision authority.
- `ApprovalGrant`, `ExecutionPermit`, and `AuthorizedExecutionGateway` remain the authorization authorities.
- Checkpoint schema and Recovery decisions remain unchanged.
- No full package rewrite or DDD/Clean Architecture directory move.
- No new persistence repository forest; D2.2 will use responsibility facades over the shared SQLite backend.

### Task 0: Freeze D2 architecture invariants

**Files:**
- Create: `docs/architecture/d2-boundary-invariants.md`
- Create: `tests/test_d2_architecture_invariants.py`

**Interfaces:**
- Documents the owner of each authoritative fact and the allowed dependency direction.
- Tests import the new coordinator module and verify coordinators expose no status, ledger, permit, or checkpoint state.

- [x] Step 1: Write a failing test for the coordinator import and state surface.
- [x] Step 2: Run the focused test and confirm it fails because the coordinator module does not exist.
- [x] Step 3: Add the invariant document and minimal coordinator module declarations.
- [x] Step 4: Run the focused test and confirm it passes.

### Task 1: Add `RunLifecycleCoordinator`

**Files:**
- Create: `minicode/agent/coordinators.py`
- Modify: `minicode/agent/loop.py`
- Modify: `tests/test_d2_architecture_invariants.py`

**Interfaces:**
- `RunLifecycleCoordinator.start_run(task: str) -> RunLifecycleHandle`
- `RunLifecycleCoordinator.finish_success(...) -> None`
- Failure/cancellation finalization remains in `Agent` for this slice because its existing recovery and cleanup paths are distinct and behavior-sensitive.
- `RunLifecycleHandle` contains references to the existing `RunState`, `RunContext`, `CheckpointService`, and lease; it does not duplicate their fields.

- [x] Step 1: Add tests proving the handle delegates to existing authorities and cannot expose a second status field.
- [x] Step 2: Run the focused test and confirm failure.
- [x] Step 3: Implement the coordinator as a thin adapter over `RuntimeSession`, `RunState`, `RunContext`, and `CheckpointService`.
- [x] Step 4: Replace Agent run initialization and successful finalization call sites with the coordinator; keep cancellation and failure cleanup paths unchanged.
- [x] Step 5: Run runtime/checkpoint/agent focused tests.

### Task 2: Add `ContextSkillCoordinator`

**Files:**
- Modify: `minicode/agent/coordinators.py`
- Modify: `minicode/agent/loop.py`
- Modify: `tests/test_d2_architecture_invariants.py`

**Interfaces:**
- `ContextSkillCoordinator.activate_route(...) -> SkillActivationSnapshot`
- `ContextSkillCoordinator.build_request(...) -> ContextRequestSnapshot`
- The coordinator calls existing `SkillRegistry`, `SkillRouter`, `ContextResolver`, `ContextBudgeter`, and `PromptBuilder`; it does not store active Skill state.

- [x] Step 1: Add tests for route activation and context request equivalence.
- [x] Step 2: Run them red against the absent coordinator methods.
- [x] Step 3: Move the existing route activation closure and context assembly block behind the coordinator.
- [x] Step 4: Keep `RunContext.activate_skill`, trace projections, and checkpoint calls in their existing authorities/call sites.
- [x] Step 5: Run Context, Skill, and Agent focused tests plus the semantic hash check.

### Task 3: Add `ToolStepCoordinator`

**Files:**
- Modify: `minicode/agent/coordinators.py`
- Modify: `minicode/agent/loop.py`
- Modify: `tests/test_d2_architecture_invariants.py`

**Interfaces:**
- `ToolStepCoordinator.execute(request: ToolExecutionRequest, *, lifecycle: ToolCallLifecycleSink) -> ToolExecutionOutcome`
- It constructs no new ledger, approval broker, permit store, or checkpoint store.
- It delegates authorization to `ToolExecutor` and execution to the existing `AuthorizedExecutionGateway` path.

- [x] Step 1: Add a test asserting the coordinator uses the injected `ToolExecutor` dependencies.
- [x] Step 2: Run red.
- [x] Step 3: Move the ToolExecutor construction/dispatch block behind the coordinator.
- [x] Step 4: Run safety, execution, ledger, and Agent tests.

### Task 4: D2.1 behavior gate

**Files:**
- No production changes.

- [x] Step 1: Run the full offline suite with live-provider tests disabled.
- [x] Step 2: Run Context Eval and compare the semantic hash to the frozen baseline.
- [x] Step 3: Run package build, Markdown link check, `git diff --check`, and import smoke.
- [x] Step 4: Record the exact results before starting D2.2.

### Deferred slices

- D2.2: Split `SQLiteStore` responsibilities behind `MemoryPersistence`, `ArtifactPersistence`, `TracePersistence`, and `SecurityAuditPersistence` facades over a shared SQLite backend.
- D2.3: Add an immutable `ExecutionEvidence` projection and make Eval consume it instead of direct Agent/SQLite/Checkpoint internals.
- D2.4: Remove structural type-import cycles, document `ContextBuilder` as compatibility-only, narrow package exports, and replace `RunContext.tool_calls: Any` with a typed protocol.
