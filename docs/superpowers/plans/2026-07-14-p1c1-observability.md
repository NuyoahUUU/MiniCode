# P1-C1 Observability Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a typed Trace schema v2, projections from MiniCode's existing runtime authorities, and a read-only Eval evidence/telemetry-validation API without implementing the C2 Eval runner.

**Architecture:** `TraceEventV2` is a discriminated union whose event-specific payload models all forbid extra fields. Projection helpers consume `RunContext`, `ToolCallLedger`, checkpoint snapshots, and `RecoveryAssessment`; these objects remain authoritative. Telemetry validation compares decoded Trace projections back to those authorities and never derives business state from Trace.

**Tech Stack:** Python 3.11, Pydantic v2, JSONL, pytest.

## Global Constraints

- Work only on `feature/p1c1-observability` from P1-B1 HEAD `13c7c027002ca3e1f4c1908f3f3baca2e8910674`.
- Keep `RunContext`, `ToolCallLedger`, checkpoint, and `RecoveryAssessment` authoritative.
- Typed payloads, `schema_version=2`, `event_type` discrimination, and `extra="forbid"` are mandatory.
- Add `runtime_contract_version` for future dataset binding and `SKIPPED` for unavailable capabilities.
- Do not add an Eval runner, metrics, datasets, dashboard, real Provider Eval, resume, or continuation execution.
- Follow red-green-refactor for every production behavior.

---

### Task 1: Typed Trace schema and codec

**Files:**
- Create: `minicode/trace/schema.py`
- Replace: `minicode/trace/logger.py`
- Create: `tests/test_trace_schema_v2.py`

**Interfaces:**
- Produces: `TraceEventV2`, typed payload models, `TraceEventType`, `TraceCodec`, and `JSONLTraceLogger.record(payload, ...)`.
- Guarantees: v2 payload/event mismatches and extra fields fail validation; legacy v1 decode never fabricates v2 fields.

- [x] Write schema/codec/logger tests, including deterministic Clock/ID factories and forbidden arbitrary dict payloads.
- [x] Run the focused tests and confirm failure because v2 types do not exist.
- [x] Implement the minimal schema, codec, reader, writer, and factories.
- [x] Run the focused tests to green and refactor without widening the payload contract.

### Task 2: Runtime-to-Trace projection

**Files:**
- Create: `minicode/trace/projection.py`
- Modify: `minicode/agent/loop.py`
- Modify: `minicode/agent/tool_executor.py`
- Modify: `minicode/runtime/tool_lifecycle.py`
- Modify: `minicode/runtime/checkpoints.py`
- Modify: `minicode/runtime/permissions.py`
- Modify: relevant existing Trace assertions under `tests/`

**Interfaces:**
- Consumes: current authoritative runtime objects and route/model/context results.
- Produces: v2 Run, Model, Skill, Tool, Permission, Context, and Checkpoint events with no task, prompt, reasoning, full arguments/output, Grant, or Permit persistence.

- [x] Add focused projection and integration tests and confirm the current v1 Trace fails them.
- [x] Project Run/Skill/Context/Model events using typed payloads.
- [x] Project Tool events from `ToolCallLedger` records and checkpoint events from saved snapshots.
- [x] Replace legacy unsafe Trace records while preserving execution behavior.
- [x] Run affected Agent, security, checkpoint, Skill, and Artifact regressions to green.

### Task 3: Eval evidence and telemetry contract validation

**Files:**
- Create: `minicode/eval/__init__.py`
- Create: `minicode/eval/contracts.py`
- Create: `minicode/eval/evidence.py`
- Create: `minicode/trace/validation.py`
- Create: `tests/test_eval_evidence.py`
- Create: `tests/test_trace_validation.py`

**Interfaces:**
- Produces: `RUNTIME_CONTRACT_VERSION`, `EvalResultStatus` with `SKIPPED`, typed Skill/Tool/Recovery/Runtime evidence, and `TelemetryContractValidator`.
- Validation covers Run lifecycle, Tool lifecycle, checkpoint sequence, global sequence, and event correlation by comparing Trace to authoritative inputs.

- [x] Add failing tests proving evidence is collected without reading Trace and capability absence can be `SKIPPED`.
- [x] Implement typed evidence projections from RunContext, ToolCallLedger, and RecoveryAssessment.
- [x] Add failing tests for missing/mismatched lifecycle, checkpoint, and correlation events.
- [x] Implement the validator and run focused tests to green.

### Task 4: Documentation and verification

**Files:**
- Create: `P1C1_OBSERVABILITY_FOUNDATION.md`
- Modify: `README.md`

**Interfaces:**
- Documents: v2 schema, runtime authority boundaries, `runtime_contract_version`, validation rules, sensitive-field policy, and explicit C2/deferred boundaries.

- [x] Document only behavior proven by tests.
- [x] Run focused C1 tests.
- [x] Run the complete offline suite.
- [x] Review the diff for C2 scope leakage and sensitive-field persistence.
- [x] Commit the verified C1 implementation and stop before C2.
