# MiniCode Runtime Phase 0-2 Implementation Plan

> **For agentic workers:** Execute inline with strict red-green-refactor cycles.

**Goal:** Incrementally extract explicit runtime state, prompt/context boundaries,
and Tool/termination orchestration without changing existing behavior.

**Architecture:** Preserve `Agent.run()` as the orchestrator. Add focused typed
components and compatibility facades, migrate one call boundary at a time, and
keep all existing tests green after every extraction.

**Tech Stack:** Python 3.11, Pydantic v2, Typer, SQLite, pytest.

## Global Constraints

- No MCP, dynamic Skill rerouting, asyncio, Memory rewrite, or CLI behavior change.
- No Tool may be invoked before collaboration and permission authorization.
- PromptBuilder cannot access filesystem, Store, Memory, Skill, or Tool registries.
- Canonical LLM interface is `next_model_response(ModelRequest, steps, ...)`.

### Task 1: Runtime state and identity

**Files:** create `minicode/agent/state.py`; modify Agent/Trace/Permission models;
test `tests/test_runtime_architecture.py`.

- [ ] Write failing transition and identifier tests.
- [ ] Implement `RunState`, typed status, and ID factories.
- [ ] Bind session/run/step/model/tool IDs to Trace and Tool outcomes.
- [ ] Run focused tests and existing Agent tests.

### Task 2: Project rules and base prompt

**Files:** create `minicode/prompts/base_system.md`, prompt provider, and
`minicode/runtime/project_rules.py`; modify Runtime config/session; test resolver
provenance and AGENTS injection.

- [ ] Write failing provider/resolver tests.
- [ ] Implement ordered independent rule sources and compatibility config fields.
- [ ] Verify project text cannot change runtime security authority.

### Task 3: Typed context pipeline

**Files:** create `context/models.py`, `resolver.py`, `budget.py`, and
`prompt_builder.py`; retain `ContextBuilder` as facade.

- [ ] Write failing section, pinned budget, Tool schema, and output reserve tests.
- [ ] Implement pure Resolver, single deletion point in Budgeter, and pure Builder.
- [ ] Adapt existing ContextBuilder while preserving output text and metadata.

### Task 4: Canonical model interface

**Files:** modify `llm/base.py`, `factory.py`, `kimi.py`; add model resolver.

- [ ] Write failing legacy, Kimi non-recursion, and model-role tests.
- [ ] Implement one-way bridge and SingleModelResolver.
- [ ] Move Kimi Agent system text to the prompt resource.

### Task 5: Termination and Tool execution extraction

**Files:** create `agent/termination.py`, `agent/tool_executor.py`; modify
`agent/loop.py` incrementally.

- [ ] Write failing pure termination and denied-non-invocation tests.
- [ ] Move only decision logic into TerminationPolicy.
- [ ] Move existing review/approval/execute ordering into ToolExecutor.
- [ ] Keep Analyzer/compression/summary/Memory in Agent.

### Task 6: Full compatibility verification

- [ ] Run focused architecture, Agent, Security, Kimi, Context, and repair tests.
- [ ] Run `python -m pytest -q`.
- [ ] Run CLI help and offline route smoke tests.
- [ ] Report exact results and remaining Phase 3+ interfaces.
