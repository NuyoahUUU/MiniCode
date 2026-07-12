# Claude-Style Skill Packages Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement standard `SKILL.md` packages with optional scripts, references, and assets using real progressive loading.

**Architecture:** Keep the flat Registry and existing Agent Loop. Separate metadata discovery from full definition loading, migrate only hash-confirmed generated built-ins, and expose bundled resources as validated inventories without automatic execution or prompt loading.

**Tech Stack:** Python 3.11, Pydantic v2, pathlib, hashlib, pytest.

## Global Constraints

- No separate `skill.yaml`; frontmatter lives in `SKILL.md`.
- No resource grants Tool permission or bypasses ToolExecutor.
- No MCP, Embedding, asyncio, or vector database.
- Legacy JSON/YAML remains supported.
- Production changes follow failing tests.

### Task 1: Package model and Registry lazy loading

**Files:** modify `minicode/skills/models.py`, `registry.py`; test `tests/test_skills.py`, `tests/test_skill_discovery.py`.

- [x] Add failing tests for frontmatter metadata, selected-body loading, no-match zero-body loading, inventories, and validation limits.
- [x] Implement metadata/full-definition APIs and package validation.
- [x] Keep `list_skills()` and legacy flat files compatible.
- [x] Run focused Registry and discovery tests.

### Task 2: Built-in package materialization and migration

**Files:** modify `minicode/skills/builtin.py`; test `tests/test_skills.py`.

- [x] Add failing tests for fresh packages, locked flat migration, custom flat preservation, managed package refresh, and resource files.
- [x] Define deterministic SKILL.md bodies and selected supporting resources.
- [x] Upgrade the existing aggregate hash lock without overwriting custom content.
- [x] Run focused built-in synchronization tests.

### Task 3: Runtime Context integration

**Files:** modify `minicode/skills/discovery.py`, `minicode/context/resolver.py`; test `tests/test_context_builder.py`, `tests/test_agent.py`.

- [x] Add failing tests proving only selected instructions and resource inventory enter ModelRequest.
- [x] Load the selected definition after model/lexical choice and serialize its body/inventory.
- [x] Verify dynamic rerouting adds only the newly selected definition.
- [x] Run Agent, Context, reroute, permission, and repair tests.

### Task 4: Documentation and verification

**Files:** modify `README.md`, `docs/design.md`, audit/interview documentation.

- [x] Document four components, three disclosure levels, compatibility, and security semantics.
- [x] Migrate the real workspace's hash-confirmed built-ins and inspect the resulting packages.
- [x] Run compileall, diff check, CLI smoke checks, and full pytest.
