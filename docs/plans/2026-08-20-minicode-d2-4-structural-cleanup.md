# MiniCode D2.4 Structural Cleanup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task with boundary checkpoints.

**Goal:** Clarify the remaining D2 structural boundaries without changing runtime, evidence, persistence, context, Eval, or public V1 behavior, then close D2.

**Architecture:** Preserve `Agent`, `RunState`, `RunContext`, `ToolCallLedger`, Checkpoint, Recovery, and `RuntimeEvidenceReader` as the existing authorities. Mark `ContextBuilder` as compatibility-only where it is already legacy, audit the trace/checkpoint dependency cluster without changing its authority, and keep public V1 imports stable while documenting internal symbols.

**Tech Stack:** Python 3.12, pytest, Pydantic, Typer, SQLite, setuptools build.

## Global Constraints

- Do not expand architecture or add new Runtime/Eval/Context/Memory capabilities.
- Do not modify checkpoint schema/hash, trace event semantics, Recovery Gate, UNKNOWN_EFFECT, continuation semantics, Dataset/report/metric/gate semantics, or Context semantic hash.
- Do not split `SQLiteStore` physically, split `compressor.py`, re-decompose `Agent`, or extend `RuntimeEvidenceReader`.
- Public V1 compatibility must remain intact: `PUBLIC_API_BREAKING_CHANGE = NO`.
- Stop immediately if any authority, behavior, semantic hash, or collection coverage gate drifts.

## Frozen Evidence

- D2.2 baseline: `6e4d0b2c0156a480e0a1ef2bf4529a32329b167a`.
- D2.3 baseline: `9c8101e51422993030bb9aae2d4ac6edd2684b25`.
- D2.2 collection: 937 nodes across 83 files (`923 passed, 14 skipped`).
- D2.3 collection: 946 nodes across 84 files (`932 passed, 14 skipped`); the only delta is 9 new D2.3 invariant nodes.
- Context semantic hash: `506513d52922284f9b6ee9aee0d22dcce49336850427ec67ece967f4128ba175`.

### Task 1: Freeze the D2.3 Collection Delta Evidence

**Files:**
- Create: `docs/architecture/d2-collection-delta.md`
- Test: `tests/test_d2_architecture_invariants.py`

**Interfaces:**
- Consumes the checked-in D2.2 and D2.3 commits and their collected node manifests.
- Produces a durable audit note and an invariant asserting the D2.3 characterization test file is the only collection addition.

- [ ] Add the collection matrix with 937/946 totals, 83/84 files, the 9-node characterization-only addition, and `Coverage Lost? = NO`.
- [ ] Add a deterministic test that compares current test-file groups against the frozen list and fails if an existing group disappears.
- [ ] Run `python -m pytest --collect-only -q` and the architecture test.

### Task 2: Clarify ContextBuilder Compatibility Role

**Files:**
- Modify: `minicode/context/builder.py`
- Modify: `docs/architecture/system-overview.md`
- Modify: `docs/architecture/d2-boundary-invariants.md`
- Test: `tests/test_d2_architecture_invariants.py`

**Interfaces:**
- Keep `ContextBuilder`, `ContextBuildResult`, and all existing methods unchanged.
- Add only role documentation and a compatibility invariant; the primary path remains `ContextResolver -> ContextBudgeter -> PromptBuilder`.

- [ ] Update the `ContextBuilder` class docstring to state it is a legacy compatibility/serialization helper and not the primary context authority.
- [ ] Update architecture docs where they currently describe `ContextBuilder` as an owner, preserving its documented legacy uses.
- [ ] Add an AST/source invariant that the Agent coordinator uses Resolver/Budgeter/PromptBuilder and that ContextBuilder remains importable for compatibility.
- [ ] Run context builder, runtime architecture, and context Eval focused tests; require unchanged semantic hash.

### Task 3: Audit Trace/Checkpoint and Public API Boundaries

**Files:**
- Modify: `minicode/runtime/__init__.py` only if an accidental export is found.
- Modify: `minicode/context/__init__.py` only if a public compatibility import can remain stable.
- Create or modify: `tests/test_d2_public_api_invariants.py`.
- Create or modify: `docs/architecture/d2-public-api-surface.md`.

**Interfaces:**
- Preserve documented imports for `Agent`, `RuntimeSession`, `ContextBuilder`, and Runtime evidence DTO/reader where exposed.
- Do not remove existing imports used by README, examples, or tests.

- [ ] Inventory every `__init__.py` export and classify Agent/RuntimeSession/evidence, ContextBuilder, coordinators, persistence protocols/views, and trace/checkpoint helpers.
- [ ] Add import tests for stable public V1 symbols and source checks that Runtime does not import Eval and top-level import cycles remain zero.
- [ ] Document internal coordinators and concrete SQLite views as internal/compatibility implementation without breaking imports.
- [ ] Run the public API, architecture, trace, checkpoint, and recovery focused suites.

### Task 4: Evaluate Narrow Typing Debt and Close D2

**Files:**
- Modify: `tests/test_d2_architecture_invariants.py` only if a narrow typing invariant is safe.
- Create: `docs/architecture/d2-closure-audit.md`.

**Interfaces:**
- Do not change `RunContext.tool_calls` unless a local annotation can reuse the existing ledger type without call-chain or serialization changes; otherwise record `TYPING_DEBT_DEFERRED`.
- Produce the D2 boundary closure matrix and `D2_ARCHITECTURE_STOP_DECISION`.

- [ ] Re-run dependency graph/import audit and record module count, cycles, structural residual debt, and import failures.
- [ ] Run focused regression across D2 architecture, Runtime, Context, Trace, Checkpoint, Recovery, Eval evidence, Persistence, and public imports.
- [ ] Run full offline pytest with collected/passed/skipped/failed counts, Context Eval/hash, import smoke, wheel, sdist, and `git diff --check`.
- [ ] Record all behavior freeze flags as `NO`, remaining deferred debt, `PUBLIC_API_BREAKING_CHANGE = NO`, and `D2_ARCHITECTURE_STOP_DECISION = FREEZE` only if all gates pass.
- [ ] Create one D2.4 commit after closure audit passes.
