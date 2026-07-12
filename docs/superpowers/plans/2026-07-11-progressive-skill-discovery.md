# Progressive Skill Discovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add model-first progressive Skill discovery with deterministic lexical fallback and no change to Tool security or pytest patch generation.

**Architecture:** A compact Registry catalog feeds a private non-streaming Kimi selector. A valid name expands one full Skill definition; explicit no-match continues as ordinary no-tool conversation; only provider unavailability invokes the existing lexical router.

**Tech Stack:** Python 3.11, Pydantic, Typer, pytest, Kimi OpenAI-compatible chat completions.

## Global Constraints

- Keep the Skill Registry flat and lightweight.
- Do not add Embedding, RAG, a vector database, or a dependency.
- Do not weaken Collaboration, PermissionBroker, SecurityPolicy, Tool Registry, Memory, Trace, or pytest verification gates.
- Write a failing test before each production behavior change.
- Preserve user-owned dirty-worktree changes and do not create a commit without explicit authorization.

---

### Task 1: Compact Skill catalog

**Files:**
- Modify: `minicode/skills/models.py`
- Modify: `minicode/skills/registry.py`
- Test: `tests/test_skills.py`

**Interfaces:**
- Produces: `SkillCatalogEntry(name: str, scenario: str, permission: str)` and `SkillRegistry.compact_catalog()`.

- [ ] Add a failing test asserting that catalog entries contain exactly `name`, `scenario`, and `permission`.
- [ ] Run `python -m pytest -q tests/test_skills.py` and confirm the missing catalog API failure.
- [ ] Derive `scenario` from the existing `SkillDefinition.intent` field without changing persisted Skill schemas.
- [ ] Run the focused test and `python -m pytest -q`.

### Task 2: Private Kimi selector protocol

**Files:**
- Modify: `minicode/llm/base.py`
- Modify: `minicode/llm/kimi.py`
- Modify: `minicode/llm/factory.py`
- Test: `tests/test_kimi_adapter.py`
- Test: `tests/test_llm_factory.py`

**Interfaces:**
- Produces: `BaseLLM.select_skill(task, catalog) -> str | None` with distinct unavailable and invalid exceptions.

- [ ] Add failing tests for known Skill, explicit `null`, malformed output, unknown name, non-streaming payload, and absence of Runtime Tool schemas/full Skill fields.
- [ ] Run the focused tests and confirm failures are caused by the missing selector.
- [ ] Implement the default unsupported selector, Kimi JSON selector, strict allowlist parser, and `FallbackLLM` delegation.
- [ ] Run focused and full pytest.

### Task 3: Progressive discovery and active Skill context

**Files:**
- Create: `minicode/skills/discovery.py`
- Modify: `minicode/context/builder.py`
- Modify: `minicode/agent/loop.py`
- Test: `tests/test_skill_discovery.py`
- Test: `tests/test_context_builder.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Produces: `ProgressiveSkillDiscovery.discover(task, llm)` with `model`, `model_no_match`, `model_invalid`, `lexical`, and `lexical_fallback` sources.

- [ ] Add failing tests for model selection, explicit no-match, unavailable fallback, unknown-name fail-closed behavior, and active-Skill-only expansion.
- [ ] Run focused tests and confirm expected failures.
- [ ] Connect discovery before Collaboration/Memory setup; inject the compact catalog plus only the selected full definition.
- [ ] Record discovery source and sanitized fallback reason in Trace while preserving existing `skill_selected` and `skill_tool_authorization` events.
- [ ] Run focused and full pytest, including the existing repair demo.

### Task 4: Documentation and final verification

**Files:**
- Modify: `README.md`
- Modify: `MINICODE.md`
- Modify: `docs/design.md`
- Modify: `docs/claude_code_architecture_notes.md`
- Modify: `docs/audit/RESUME_EVIDENCE_MATRIX.md`

**Interfaces:**
- Documents: compact discovery, active Skill expansion, lexical fallback, Agentic Search, security ceiling, and no-vector boundary.

- [ ] Replace lexical-first architecture claims with the implemented model-first three-state flow.
- [ ] Keep historical audit and pytest-repair boundaries accurate.
- [ ] Run `python -m pytest -q` and inspect the final diff for generated/cache files and unrelated edits.
