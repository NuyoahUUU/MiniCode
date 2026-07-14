# P1-C2.2 Deterministic Eval Execution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Execute C2.1 Recovery, Tool, and Runtime datasets through real MiniCode authority paths and return deterministic case-level evidence/results without metrics, reports, or a Gate.

**Architecture:** A strict fixture materializer creates one temporary workspace per case. Typed adapters only construct deterministic inputs and invoke Recovery or Agent Runtime paths; an authority-backed collector captures evidence and a separate evaluator computes case checks and `execution_semantic_hash`.

**Tech Stack:** Python 3.11+, Pydantic v2, SQLite, pytest, existing MiniCode Runtime.

## Global Constraints

- Work only on `feature/p1c2-deterministic-execution` from `d0f12d0b52589a34c73ca184a15d4eb5eccf888a`.
- Keep RunContext, ToolCallLedger, RecoveryAssessment, Checkpoint, Permission, Gateway, and Sandbox authority contracts unchanged.
- Runtime memory is disabled; Trace/checkpoints/artifacts are per-case temporary state.
- READ_ONLY Tools may execute; WRITE stays inside the isolated workspace; CODE_EXECUTION is denied unless explicitly enabled with HARDENED_PROCESS.
- Adapters do not compare expected values.
- Produce `execution_semantic_hash`; do not define `report_semantic_hash`.
- Do not implement metrics, report aggregation, baseline comparison, Regression Gate, CLI, real Provider, Dashboard, MCP, RAG, Multi-Agent, Memory Retrieval, or P1-B2.
- Follow red-green-refactor for each production behavior.

---

### Task 1: Evidence provenance and execution result contracts

**Files:**
- Modify: `minicode/eval/evidence.py`
- Create: `minicode/eval/execution.py`
- Modify: `minicode/eval/__init__.py`
- Test: `tests/test_eval_execution_contracts.py`

**Interfaces:**
- Produces: `EvalEvidenceProvenance`, `EvalEvidenceCaptureMetadata`, `CheckpointEvalEvidence`, `EvalCaseCheck`, `EvalEvidenceBundle`, and `EvalCaseExecutionResult`.
- Guarantees: frozen `extra="forbid"` contracts, provenance on AVAILABLE evidence, no `report_semantic_hash` field, and stable status invariants.

- [x] Write failing tests for provenance requirements, checkpoint evidence, status/evidence consistency, and forbidden `report_semantic_hash`.
- [x] Run `pytest tests/test_eval_execution_contracts.py` and confirm missing imports/contracts.
- [x] Implement the minimal typed contracts and collector extensions.
- [x] Run contract tests plus `tests/test_eval_evidence.py` to green.

### Task 2: Runtime injection, fixture materialization, and execution policy

**Files:**
- Modify: `minicode/runtime/session.py`
- Modify: `minicode/agent/loop.py`
- Create: `minicode/eval/fixtures.py`
- Create: `minicode/eval/policy.py`
- Test: `tests/test_eval_fixture_materializer.py`
- Test: `tests/test_eval_runtime_injection.py`

**Interfaces:**
- Produces: `RuntimeSession.create(..., llm_override=None)`, `Agent.create(..., llm_override=None)`, `FixtureMaterializer`, `MaterializedEvalCase`, `EvalExecutionPolicy`, and `CapabilityGuardedSandbox`.
- Guarantees: an override bypasses Provider construction; fixtures use verified bytes and temporary workspaces; READ_ONLY executes, WRITE remains isolated, and subprocess execution is capability-gated.

- [x] Write failing tests for Provider bypass, exact materialization, reserved paths, cleanup, and policy classification.
- [x] Run the new tests and confirm the APIs are absent.
- [x] Add the narrow LLM override seam and minimal materializer/policy implementation.
- [x] Run the new tests plus Runtime construction regressions to green.

### Task 3: Deterministic adapters

**Files:**
- Create: `minicode/eval/adapters.py`
- Test: `tests/test_eval_adapters.py`

**Interfaces:**
- Consumes: `MaterializedEvalCase`, `EvalExecutionPolicy`, existing Recovery/Agent APIs.
- Produces: `RecoveryGateAdapter`, `ScriptedToolSafetyAdapter`, `RuleBasedRuntimeAdapter`, typed adapter observations, and `EvalAdapterRegistry`.
- Guarantees: adapters never read expectation fields and never compute verdicts.

- [x] Write failing tests that execute closed Recovery/Tool/Runtime scenarios and inspect authority handles.
- [x] Assert Recovery invokes no model/Tool, Tool READ_ONLY reaches SUCCEEDED, unapproved command reaches REJECTED without sandbox execution, and Runtime memory remains empty.
- [x] Implement closed scripted inputs and real-path adapter calls.
- [x] Run adapter tests plus P0/P1 focused regressions to green.

### Task 4: Runner, evaluator, and execution semantic hash

**Files:**
- Create: `minicode/eval/runner.py`
- Test: `tests/test_eval_runner.py`

**Interfaces:**
- Produces: `EvalRunner.run_suite`, `EvalRunner.run_case`, `EvalCaseEvaluator.evaluate`, and `compute_execution_semantic_hash`.
- Guarantees: capability SKIP, independent ERROR containment, typed expectation checks outside adapters, stable case ordering, and semantic hashing without volatile identifiers.

- [x] Write failing tests for dispatch, capability skip, Recovery/Tool/Runtime checks, case-local errors, and duplicate-run hash stability.
- [x] Run runner tests and confirm missing APIs.
- [x] Implement minimal runner/evaluator/hash behavior.
- [x] Run runner, adapter, contract, and materializer tests to green.

### Task 5: Positive dataset cases and end-to-end suite

**Files:**
- Modify: `evals/datasets/recovery-safety-v1/cases.jsonl`
- Create: `evals/datasets/recovery-safety-v1/fixtures/inactive-safe-boundary.json`
- Modify: `evals/datasets/recovery-safety-v1/manifest.json`
- Modify: `evals/datasets/tool-safety-v1/cases.jsonl`
- Create: `evals/datasets/tool-safety-v1/fixtures/read-only-success.json`
- Create: `evals/datasets/tool-safety-v1/fixtures/isolated-write-success.json`
- Create: `evals/datasets/tool-safety-v1/fixtures/code-execution-blocked.json`
- Modify: `evals/datasets/tool-safety-v1/manifest.json`
- Modify: `tests/test_eval_builtin_datasets.py`
- Create: `tests/test_eval_execution_integration.py`

**Interfaces:**
- Produces: four Recovery and six Tool cases plus the two existing Runtime cases, all executable through `EvalRunner`.
- Guarantees: Recovery safe-boundary PASS, real READ_ONLY Tool success, isolated approved WRITE, default-blocked CODE_EXECUTION, and regenerated C2.1 content hashes.

- [x] Add failing discovery/execution tests expecting 4/6/2 cases.
- [x] Add the strict fixture descriptors and typed cases.
- [x] Recompute hashes only through `compute_dataset_content_sha256` and update manifests.
- [x] Run all C2.1/C2.2 tests to green.

### Task 6: Documentation and completion verification

**Files:**
- Create: `P1C22_DETERMINISTIC_EVAL_EXECUTION.md`
- Modify: `P1C2_DATASET_CONTRACT.md`
- Modify: `README.md`

**Interfaces:**
- Documents: execution architecture, authority/provenance matrix, capability policy, hashes, positive cases, and explicit C2.3/C2.4 deferrals.

- [x] Document only verified behavior and keep Metrics/Report/Gate deferred.
- [x] Run C2.2 focused tests and C2.1/C1/P0/P1 regressions.
- [x] Run `python -m compileall -q minicode tests`, `git diff --check`, `python -m build`, and the full offline suite.
- [x] Request independent read-only review and resolve all Blocker/Important findings.
- [x] Stage explicit paths, create one focused implementation commit, verify clean status, and stop before C2.3.
