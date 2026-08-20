# MiniCode D2.3 Runtime Evidence Facade Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Runtime the owner of post-run evidence projection so Eval consumes one immutable snapshot instead of reconstructing Runtime truth from Agent internals, SQLite, Trace JSONL, and Checkpoint storage.

**Architecture:** `RuntimeSession.create()` assembles a `RuntimeEvidenceReader` with narrow Runtime/persistence dependencies. `Agent` exposes the Runtime-owned `evidence_snapshot(agent_run)` entry point, passing its authoritative completed-run observation internally. The reader emits frozen facts-only DTOs and validates run identity across RunContext, ToolCallLedger, checkpoints, artifacts, and trace. Eval adapters call that entry point and downstream evaluators consume the snapshot projections; Eval never constructs the reader or receives internal sources.

**Tech Stack:** Python 3.12, Pydantic frozen models, dataclasses, existing `RunContext`, `ToolCallLedger`, `CheckpointService`/`CheckpointChainVerification`, D2.2 persistence capability views, JSONL trace validation, pytest.

## Global Constraints

- Runtime authority remains `RunState` / `RunContext`; Tool lifecycle authority remains `ToolCallLedger`.
- `ExecutionEvidenceSnapshot` contains facts only and is immutable; it contains no Eval verdicts, expected values, scores, or metric decisions.
- `RuntimeEvidenceReader` owns no mutable Runtime state and does not import `minicode.eval`.
- Runtime composition root assembles the reader; Eval does not call `RuntimeEvidenceReader(...)` or pass internal sources.
- Snapshot capture is read-only after a completed run; it cannot fabricate terminal state or missing evidence.
- All evidence for one snapshot must match the requested `run_id`; ledger and checkpoint ordering are preserved.
- Trace remains projection/evidence, never Runtime authority.
- No `RunContext.tool_calls: Any` cleanup, D2.2 physical SQLite split, schema change, evaluator redesign, Dataset/report/metric/gate change, Artifact rehydration change, or live-provider change.
- Every task must preserve existing Eval semantics and the Context semantic hash `506513d52922284f9b6ee9aee0d22dcce49336850427ec67ece967f4128ba175`.

---

### Task 1: Characterize Existing Evidence Reconstruction

**Files:**
- Create: `tests/test_d2_3_runtime_evidence_invariants.py`
- Modify: `tests/test_eval_adapters.py`
- Inspect: `minicode/eval/adapters.py`, `minicode/eval/runner.py`, `minicode/eval/evidence.py`

**Interfaces:**
- No production interface is added in this task.
- Tests record the current output contract for tool, runtime, checkpoint, telemetry, artifact, and memory-count evidence before the reader migration.

- [ ] **Step 1: Add characterization assertions for current adapter output.**

Add tests that execute the deterministic Rule Based and Scripted Safety adapters and assert the existing facts used by Eval:

```python
observation = RuleBasedRuntimeAdapter().execute(request)
assert observation.agent_run.run_id == observation.run_context.state.run_id
assert observation.checkpoint_verification.run_id == observation.agent_run.run_id
assert tuple(item.tool_call_id for item in observation.run_context.tool_calls.records)
assert observation.telemetry.status is TelemetryValidationStatus.PASSED
assert observation.persisted_memory_count == 0
```

Add a cross-run negative case that constructs a checkpoint verification for a different run and records the expected typed failure shape for the future reader.

- [ ] **Step 2: Run the characterization tests.**

Run:

```bash
python -m pytest -q tests/test_eval_adapters.py tests/test_eval_execution_integration.py
```

Expected: all existing tests pass; the new tests describe the current contract and do not alter Eval behavior.

- [ ] **Step 3: Commit the characterization checkpoint.**

```bash
git add tests/test_d2_3_runtime_evidence_invariants.py tests/test_eval_adapters.py
git commit -m "test(eval): characterize runtime evidence reconstruction"
```

---

### Task 2: Add Immutable Runtime Evidence DTOs and Reader

**Files:**
- Create: `minicode/runtime/evidence.py`
- Modify: `tests/test_d2_3_runtime_evidence_invariants.py`

**Interfaces:**
- Produces `RuntimeEvidenceError(code: str, message: str)` with typed `code`.
- Produces frozen DTOs: `RuntimeRunEvidence`, `RuntimeToolCallEvidence`, `RuntimeArtifactEvidence`, `RuntimeCheckpointEvidence`, and `ExecutionEvidenceSnapshot`.
- Produces `RuntimeEvidenceReader.snapshot(run_id: str, *, run_context: RunContext, agent_run: AgentRun) -> ExecutionEvidenceSnapshot` for the Runtime-owned Agent delegation path.

- [ ] **Step 1: Write failing DTO and reader tests.**

Add tests for:

```python
snapshot = reader.snapshot(
    run_id=run_id,
    run_context=context,
    agent_run=agent_run,
)
assert snapshot.run_id == run_id
assert snapshot.tool_calls == tuple(snapshot.tool_calls)
with pytest.raises(ValidationError):
    snapshot.run_id = "other"
```

Also test that the reader raises `RuntimeEvidenceError("run_id_mismatch", ...)` when `agent_run`, `RunContext`, or ledger identities differ, and `RuntimeEvidenceError("evidence_unavailable", ...)` when required context evidence is absent. Test that invalid checkpoint verification is preserved as a typed fact rather than converted to success.

- [ ] **Step 2: Define the minimal frozen DTOs.**

Use Pydantic `ConfigDict(frozen=True, extra="forbid")`. Keep only facts consumed by the current Eval path:

```python
class RuntimeToolCallEvidence(BaseModel):
    tool_call_id: str
    step_id: str
    parent_model_call_id: str
    tool_name: str
    normalized_arguments_hash: str
    permission_classification: str
    risk_classification: str | None
    side_effect_class: SideEffectClass
    status: ToolCallStatus
    result_ok: bool | None
    error_code: str | None
    artifact_ids: tuple[str, ...]
    approval_had_grant: bool
    execution_had_permit: bool

class RuntimeRunEvidence(BaseModel):
    session_id: str
    run_id: str
    status: RunStatus
    termination_reason_code: str | None
    success: bool | None
    final_answer_present: bool
    steps: tuple[RuntimeStepEvidence, ...]
    active_skill: RuntimeSkillEvidence | None
    attempted_skills: tuple[str, ...]

class ExecutionEvidenceSnapshot(BaseModel):
    session_id: str
    run_id: str
    run: RuntimeRunEvidence
    tool_calls: tuple[RuntimeToolCallEvidence, ...]
    artifacts: tuple[RuntimeArtifactEvidence, ...]
    checkpoint: RuntimeCheckpointEvidence
    telemetry: TelemetryValidationReport
    persisted_memory_count: int
```

`RuntimeStepEvidence`, `RuntimeSkillEvidence`, `RuntimeArtifactEvidence`, and `RuntimeCheckpointEvidence` contain only stable scalar/tuple projections. Do not embed raw `RunContext`, `ToolCallLedger`, `AgentRun`, raw SQLite rows, raw checkpoint models, or raw JSON trace payloads.

- [ ] **Step 3: Implement the reader projection and consistency validation.**

The reader must:

1. Require `run_context.state.run_id == run_id`, `agent_run.run_id == run_id`, and `run_context.tool_calls.run_id == run_id`.
2. Preserve ledger record order in `tool_calls`.
3. Require every checkpoint verification `run_id` to equal `run_id`; preserve `valid`, issue codes, sequences, boundary, and schema versions.
4. Project artifact references from `RunContext.artifact_refs` without reading unrelated tables.
5. Derive terminal status/reason only from `RunContext.state` / `RunContext.termination`; never infer it from Trace.
6. Validate trace event run identity before producing telemetry evidence; use existing `TelemetryContractValidator` and existing trace path supplied by the Runtime composition object.
7. Never mutate any source or keep a cache/state field.

- [ ] **Step 4: Run the reader tests.**

Run:

```bash
python -m pytest -q tests/test_d2_3_runtime_evidence_invariants.py
```

Expected: DTO immutability, identity validation, ordering, and typed missing-evidence behavior pass.

---

### Task 3: Assemble the Reader Through Runtime Composition

**Files:**
- Modify: `minicode/runtime/session.py`
- Modify: `minicode/agent/loop.py`
- Modify: `tests/test_d2_3_runtime_evidence_invariants.py`

**Interfaces:**
- `RuntimeSession.evidence: RuntimeEvidenceReader` is assembled in `RuntimeSession.create()` using existing trace, checkpoint, artifact, and persistence capability views.
- `Agent.evidence_snapshot(agent_run: AgentRun) -> ExecutionEvidenceSnapshot` delegates to `self.session.evidence` and its authoritative `last_run_context`.
- Eval callers do not construct a reader or pass `RunContext`, Ledger, CheckpointStore, TraceCodec, or SQLite objects.

- [ ] **Step 1: Add composition-root tests.**

Assert:

```python
agent = Agent.create(workspace, llm_override=RuleBasedLLM())
assert isinstance(agent.session.evidence, RuntimeEvidenceReader)
agent_run = agent.run("list files", persist_memory=False)
snapshot = agent.evidence_snapshot(agent_run)
assert snapshot.run_id == agent_run.run_id
```

Add an invariant that `minicode.runtime.evidence` imports no module under `minicode.eval` and that the reader has no mutable cache or source-store escape hatch.

- [ ] **Step 2: Implement RuntimeSession wiring.**

Construct the reader once in `RuntimeSession.create()` from narrow D2.2 capability views and existing Runtime services. Do not pass `SQLiteStore`; do not create a second ledger, checkpoint store, or run state.

- [ ] **Step 3: Implement the Agent Runtime facade.**

Add `Agent.evidence_snapshot(agent_run)` that checks `self.last_run_context` and delegates internally. If no completed context exists, raise `EvalAdapterError` only at the Eval adapter boundary; Runtime itself raises `RuntimeEvidenceError`.

- [ ] **Step 4: Run Runtime and architecture tests.**

Run:

```bash
python -m pytest -q tests/test_d2_3_runtime_evidence_invariants.py tests/test_agent.py tests/test_agent_trace_v2.py tests/test_runtime_checkpoint_integration.py
```

Expected: existing Runtime authority and trace/checkpoint tests pass unchanged.

---

### Task 4: Migrate Eval Adapters and Collector to the Snapshot

**Files:**
- Modify: `minicode/eval/adapters.py`
- Modify: `minicode/eval/evidence.py`
- Modify: `minicode/eval/runner.py`
- Modify: `tests/test_eval_adapters.py`
- Modify: `tests/test_eval_evidence.py`
- Modify: `tests/test_eval_execution_integration.py`

**Interfaces:**
- `AgentAdapterObservation` gains `runtime_evidence: ExecutionEvidenceSnapshot` and no longer exposes direct post-run reconstruction sources as Eval truth.
- `EvalEvidenceCollector` gains snapshot projection entry points that consume Runtime DTOs, while existing non-runtime/harness methods remain unchanged.

- [ ] **Step 1: Add failing migration assertions.**

Update adapter tests to assert:

```python
observation = adapter.execute(request)
assert observation.runtime_evidence.run_id == observation.agent_run.run_id
assert observation.runtime_evidence.tool_calls[0].tool_name == "read_file"
assert observation.runtime_evidence.checkpoint.run_id == observation.runtime_evidence.run_id
```

Add a source audit assertion that `minicode.eval.adapters` no longer imports `sqlite3` or `TraceCodec` for post-run collection and never accesses `agent.store.db_path`.

- [ ] **Step 2: Replace `_execute_agent` post-run reads.**

After `agent.run(...)`, call only:

```python
runtime_evidence = agent.evidence_snapshot(agent_run)
```

Delete the direct `RunRecoveryService.verify_checkpoint_chain`, checkpoint-store listing, Trace JSONL decoding, and `sqlite3` memory-count query from `_execute_agent`. Keep sandbox policy counters and adapter metadata that are not Runtime evidence unchanged.

- [ ] **Step 3: Project existing Eval evidence from Runtime DTOs.**

Change the runtime/tool/skill/checkpoint branches in `EvalEvidenceCollector` and `EvalRunner` to consume `observation.runtime_evidence.run`, `.tool_calls`, and `.checkpoint`. Preserve all existing `EvalEvidenceSource`, contract versions, check codes, metric IDs, and report payload shapes. No expected values or verdicts enter the Runtime snapshot.

- [ ] **Step 4: Preserve compatibility only where it is not a reconstruction path.**

Keep `AgentRun` on `AgentAdapterObservation` because existing evaluator checks use its task/result metadata. Do not retain `run_context`, raw checkpoint snapshots, raw trace events, or database paths as alternate evidence sources. Update tests to assert the snapshot instead.

- [ ] **Step 5: Run focused Eval tests.**

Run:

```bash
python -m pytest -q tests/test_eval_adapters.py tests/test_eval_evidence.py tests/test_eval_execution_integration.py tests/test_eval_runner.py tests/test_eval_execution_contracts.py
```

Expected: all existing Eval semantics and execution semantic hashes remain unchanged.

---

### Task 5: Remove Obsolete Direct Reads and Close the Slice

**Files:**
- Inspect: `minicode/eval/context_adapters.py` and `minicode/eval/memory_adapters.py`; current audit classifies their SQLite/MemoryStore use as explicit Artifact/Memory harness setup, not the scoped post-run Agent evidence path, so no production edits are planned there.
- Modify: `tests/test_d2_3_runtime_evidence_invariants.py`
- Create: `docs/architecture/d2-runtime-evidence.md`

**Interfaces:**
- The final Eval post-run Runtime evidence path is `Agent.run(...) -> Agent.evidence_snapshot(...) -> existing Eval projection`.
- `DIRECT_EVAL_RUNTIME_RECONSTRUCTION` is zero for the scoped post-run path: no Eval adapter reads Agent internals, SQLite tables, Trace JSONL, or CheckpointStore directly.

- [ ] **Step 1: Run a source-level direct-read audit.**

Run:

```bash
rg -n "sqlite3|agent\.store|TraceCodec|checkpoint_store|run_context\.tool_calls|last_run_context" minicode/eval --glob '*.py'
```

Classify each match. Runtime-driving construction, explicit Artifact/Memory harness logic, and non-post-run domain setup remain permitted. The scoped `_execute_agent` post-run path must have zero matches for direct SQLite, TraceCodec, checkpoint-store, or Agent-internal reconstruction.

- [ ] **Step 2: Add final architecture invariant tests.**

Assert:

```python
assert snapshot.session_id == snapshot.run.session_id
assert snapshot.run_id == snapshot.run.run_id
assert all(item.run_id == snapshot.run_id for item in snapshot.tool_calls)
assert snapshot.checkpoint.run_id == snapshot.run_id
assert snapshot.model_config["frozen"] is True
```

Also assert Runtime evidence module imports no Eval module and that snapshot serialization contains no Eval verdict fields.

- [ ] **Step 3: Write the closure architecture note.**

Document the source/consumer boundary, consistency rules, typed error contract, and direct-read audit result in `docs/architecture/d2-runtime-evidence.md`. Record that D2.2 `SQLiteStore` compatibility debt remains intentionally out of scope.

- [ ] **Step 4: Run the complete verification gate.**

Run:

```bash
git diff --check
python -m pytest -q
python -m minicode eval run evals/context-suite-v1.json --workspace "$(mktemp -d)" --output context-report.json
python -m compileall -q minicode
python -m pip wheel . --no-deps --no-build-isolation -w /private/tmp/minicode-wheel-check-d23
python -m build --sdist --no-isolation -o /private/tmp/minicode-sdist-check-d23
```

Expected: existing tests pass with only new D2.3 invariant tests increasing the pass count; Context Eval `PASSED=20` and semantic hash `506513d52922284f9b6ee9aee0d22dcce49336850427ec67ece967f4128ba175`; zero import failures; wheel/sdist pass.

- [ ] **Step 5: Review and commit only the D2.3 slice.**

Confirm staged files exclude D2.4 cleanup, D2.2 physical split, generated artifacts, Dataset/report changes, and unrelated docs. Then commit:

```bash
git add minicode/runtime/evidence.py minicode/runtime/session.py minicode/agent/loop.py minicode/eval/adapters.py minicode/eval/evidence.py minicode/eval/runner.py tests/test_d2_3_runtime_evidence_invariants.py tests/test_eval_adapters.py tests/test_eval_evidence.py tests/test_eval_execution_integration.py tests/test_eval_runner.py tests/test_eval_execution_contracts.py docs/architecture/d2-runtime-evidence.md
git diff --cached --check
git commit -m "refactor(eval): add runtime evidence facade"
```

Record the commit as `D2_3_BASELINE` only after the final verification gate and confirm the working tree is clean.

## Completion Checklist

- [ ] `RuntimeEvidenceReader` is assembled by Runtime composition root.
- [ ] Eval invokes one Runtime evidence entry point and never constructs the reader.
- [ ] Snapshot is immutable, facts-only, and minimally projected.
- [ ] Snapshot run identity and source consistency checks are enforced.
- [ ] Missing evidence has a typed Runtime error; invalid verification remains explicit.
- [ ] Tool lifecycle, RunState, Checkpoint, and Trace authorities are unchanged.
- [ ] Scoped direct Eval Runtime reconstruction is removed.
- [ ] Eval semantics, datasets, report/hash contracts, and Context hash are unchanged.
- [ ] Focused and full verification gates pass.
- [ ] D2.3 is committed independently from D2.4.
