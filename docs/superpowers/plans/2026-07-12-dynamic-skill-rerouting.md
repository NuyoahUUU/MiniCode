# MiniCode Dynamic Skill Rerouting Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Safely refresh unchanged generated built-in Skills and permit one no-progress-triggered Skill reroute inside the existing Agent Loop.

**Architecture:** Preserve the current Runtime and Query Loop. Add a hash lock for generated built-ins, a pure reroute policy, filtered progressive discovery, and a narrow Agent-loop continuation branch that rebuilds only Skill-dependent runtime state.

**Tech Stack:** Python 3.11, Pydantic v2, Typer, SQLite, pytest.

## Global Constraints

- No MCP, Embeddings, vector database, asyncio, or parallel Runtime.
- At most one reroute attempt per Run.
- Permission or collaboration denial must never trigger or authorize rerouting.
- Existing ToolExecutor and code-level security reviews remain unchanged.
- Tests precede production changes and the full suite must pass.

---

### Task 1: Generated built-in Skill synchronization

**Files:**
- Modify: `minicode/skills/builtin.py`
- Modify: `minicode/skills/registry.py`
- Test: `tests/test_skills.py`

**Interfaces:**
- Consumes: `write_builtin_skills(root: Path)` and the current built-in dictionaries.
- Produces: `.minicode/builtin-skills-lock.json` containing generated content hashes.

- [ ] Write tests proving unchanged generated files refresh, customized files remain untouched, and the legacy `fix_pytest` file gains `grep_code`.
- [ ] Run the three focused tests and verify failures caused by missing synchronization.
- [ ] Add deterministic JSON hashing, lock loading/writing, and the exact legacy migration predicate.
- [ ] Run `python -m pytest -q tests/test_skills.py` and verify all Skill tests pass.

### Task 2: Pure reroute policy and filtered discovery

**Files:**
- Create: `minicode/skills/reroute.py`
- Modify: `minicode/skills/discovery.py`
- Modify: `minicode/skills/models.py`
- Modify: `minicode/agent/state.py`
- Test: `tests/test_skill_rerouting.py`
- Test: `tests/test_skill_discovery.py`

**Interfaces:**
- Produces: `SkillRerouteFacts`, `SkillRerouteDecision`, and `SkillReroutePolicy.decide()`.
- Extends: `ProgressiveSkillDiscovery.discover(..., excluded_skills, model_call_id_factory)`.
- Extends: `SkillRouteResult.router_model_call_id` and `RunState.new_model_call_id()`.

- [ ] Write policy tests for allowed no-progress, one-attempt limit, no remaining steps, and permission/collaboration denials.
- [ ] Write discovery tests proving attempted Skills are absent from both model and lexical catalogs and only model-backed routing allocates an ID.
- [ ] Run focused tests and verify the new interfaces are absent.
- [ ] Implement the pure policy, filtered snapshot, and router model-call identity.
- [ ] Run focused discovery and policy tests until green.

### Task 3: Agent-loop reroute continuation

**Files:**
- Modify: `minicode/agent/loop.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Consumes: `SkillReroutePolicy`, filtered discovery, current no-progress signal, and existing Skill/Collaboration/Memory components.
- Produces: bounded `skill_reroute_*` Trace events and continuation with refreshed Skill-dependent state.

- [ ] Add an integration LLM that initially selects `repo_summary`, repeats an unchanged read-only observation, then selects `code_review` and returns a final answer.
- [ ] Assert exactly one reroute, exclusion of the old Skill, refreshed callable Tool schemas, preserved Steps, router model-call ID, and final active Skill.
- [ ] Add denial/no-candidate tests proving the Tool is not invoked through an upgraded Skill and existing failure semantics remain.
- [ ] Run focused Agent tests and verify failure before implementation.
- [ ] Add the narrow reroute branch after `PlannerState` no-progress detection and rebuild Skill-dependent state without changing ToolExecutor.
- [ ] Run focused Agent, Security, Collaboration, Kimi, and pytest-repair tests.

### Task 4: Documentation and full verification

**Files:**
- Modify: `README.md`
- Modify: `docs/design.md`
- Modify: `docs/audit/PROJECT_AUDIT.md`

- [ ] Document the one-shot no-progress trigger, non-escalation rule, Trace events, and generated Skill lock behavior.
- [ ] Run `python -m compileall -q minicode tests`.
- [ ] Run `python -m pytest -q -o addopts='' -p no:cacheprovider`.
- [ ] Run CLI help and offline Skill routing smoke checks.
- [ ] Inspect the real workspace `fix_pytest` definition and confirm `grep_code` is present after initialization.
