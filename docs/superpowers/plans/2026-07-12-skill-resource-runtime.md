# Skill Resource Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Add active-Skill-scoped resource reading and explicit `/skill <name> [task]` invocation without bypassing the existing Runtime safety chain.

**Architecture:** Add a pure `SkillResourceResolver`, expose it through one read-only `ReadSkillResourceTool`, and carry the immutable active Skill through `ToolExecutionRequest` into `ToolContext`. Parse manual invocation before normal discovery, reuse the existing activation and Agent Loop, and represent resource content as an ordinary Tool Observation.

**Tech Stack:** Python 3.11+, pathlib, hashlib, Pydantic v2, Typer, pytest.

## Global Constraints

- Test-first: every production behavior starts with a focused failing test.
- No MCP, Embedding, Skill Tree, asyncio, second Agent Loop, or new dependency.
- No automatic script execution or binary content injection.
- `allowed-tools` remains a ceiling and never bypasses ToolExecutor.
- Preserve natural-language routing, dynamic rerouting, CLI behavior, pytest repair, Trace, Memory, and Context budgeting.
- Do not commit unless the user explicitly requests it.

---

### Task 1: Typed Skill resource resolution

**Files:**
- Create: `minicode/skills/resources.py`
- Modify: `minicode/skills/__init__.py`
- Test: `tests/test_skill_resources.py`

**Interfaces:**
- Consumes: `SkillDefinition`, workspace `Path`, `SecurityPolicy`.
- Produces: `SkillResourceType`, `ResolvedSkillResource`, `SkillResourceResolver.resolve(skill, path)` and `.read_text(resource, max_chars)`.

- [x] Write tests for an exact declared reference, active-Skill isolation, absolute/traversal/unlisted/directory paths, symlink parents/files, invalid UTF-8, binary asset metadata, size limit, and truncation.
- [x] Run `python -m pytest -q tests/test_skill_resources.py -o addopts='' -p no:cacheprovider` and confirm failures are caused by the missing module/API.
- [x] Implement enums/models and exact-inventory resolution. Reject paths unless `PurePosixPath(path)` is normalized, relative, contains no `..`, and occurs in exactly one active inventory.
- [x] Re-resolve the package root and every path component at read time; reject symlinks, non-regular files, workspace/package escape, sensitive paths, and files over 50,000 bytes.
- [x] Decode approved text strictly as UTF-8. Return binary asset metadata without bytes; reject invalid UTF-8 for scripts/references. Apply `max_chars` only after byte and decode validation.
- [x] Re-run the focused tests and confirm green.

### Task 2: Reviewed `read_skill_resource` Tool

**Files:**
- Create: `minicode/tools/skill_tools.py`
- Modify: `minicode/tools/base.py`
- Modify: `minicode/tools/registry.py`
- Modify: `minicode/agent/tool_executor.py`
- Modify: `minicode/agent/loop.py`
- Modify: `minicode/skills/builtin.py`
- Test: `tests/test_skill_resource_tool.py`
- Test: `tests/test_runtime_architecture.py`
- Test: `tests/test_agent.py`

**Interfaces:**
- Consumes: Task 1 resolver, `ToolExecutionRequest.active_skill`.
- Produces: `ReadSkillResourceArgs(path, max_chars)`, `ReadSkillResourceTool`, and `ToolContext.active_skill`.

- [x] Write failing tests proving the Tool receives only the execution-scoped active Skill, rejects no-active/cross-Skill reads, returns typed provenance, never reads before Collaboration/Permission approval, and is absent from schemas unless declared by the active Skill.
- [x] Run the focused tests and confirm the expected missing-field/tool failures.
- [x] Add optional `active_skill: SkillDefinition | None` to immutable `ToolContext` and required active-Skill propagation through `ToolExecutionRequest`, `ToolExecutor`, and `ToolRegistry.execute`.
- [x] Register `ReadSkillResourceTool` in the default Registry with read-only workspace metadata. Its strict schema contains only `path` and `max_chars`; Skill name is never a model argument.
- [x] Add `read_skill_resource` to built-ins that reference bundled resources. Do not add it to `safe_shell`.
- [x] On a successful Tool result, record `skill_resource_loaded` with run/step/model/tool IDs plus resource type, path, size, hash, and truncation. Leave generic Tool result/Observation handling unchanged.
- [x] Run ToolExecutor, security, Agent, Context, and Skill tests and confirm green.

### Task 3: Explicit manual Skill invocation

**Files:**
- Create: `minicode/skills/invocation.py`
- Modify: `minicode/agent/loop.py`
- Modify: `minicode/agent/models.py` only if a typed route-source field requires it
- Test: `tests/test_skill_invocation.py`
- Test: `tests/test_agent.py`
- Test: `tests/test_interactive.py`

**Interfaces:**
- Produces: `ManualSkillInvocation`, `SkillInvocationResolver.parse(text)` and `resolve(text, registry)`.
- Invocation syntax: `/skill <registered-name> [task text]`.
- Route source: `manual`.

- [x] Write failing tests for valid invocation, omitted task fallback, missing/unknown name, `user-invocable=false`, and `disable-model-invocation=true` manual success.
- [x] Write Agent tests proving manual activation does not call model/lexical selection, but still builds Collaboration, Tool ceiling, Memory query, Context, Trace, and Permission paths normally.
- [x] Implement a pure parser that recognizes only `/skill`; existing slash commands remain handled by `SlashCommandRegistry`.
- [x] Resolve the full registered definition, require `user_invocable`, derive task from the tail or Skill intent, and construct the existing `SkillRouteResult` with `route_source='manual'`.
- [x] Integrate this branch before progressive discovery while reusing the existing activation helper and Agent Loop. Unknown/malformed/manual-denied input fails before Tool execution and records a failed run.
- [x] Add trace fields for the original input, selected name, normalized task, and manual route source without storing resource content in the routing event.
- [x] Run invocation, CLI/interactive, Agent, no-Skill, reroute, Permission, and Trace tests and confirm green.

### Task 4: Regression, documentation, and real workspace synchronization

**Files:**
- Modify: `README.md`
- Modify: `docs/design.md`
- Modify: `docs/audit/RESUME_EVIDENCE_MATRIX.md`
- Modify: `docs/interview/MINICODE_INTERVIEW_PLAYBOOK.md`
- Modify: `docs/interview/MINICODE_TECHNICAL_HANDBOOK.md`
- Modify: `.minicode/skills/*/SKILL.md` and `.minicode/builtin-skills-lock.json` only through normal built-in synchronization

- [x] Run the real workspace Skill initialization and inspect that resource-using built-ins declare `read_skill_resource` while `safe_shell` does not.
- [x] Run focused pytest-repair E2E and Tool denial tests.
- [x] Run `python -m pytest -q` and record the exact final count.
- [x] Run `python -m compileall -q minicode`, `git diff --check`, `python -m minicode skills list --workspace .`, and manual-invocation CLI/interactive smoke checks.
- [x] Update docs with only verified behavior: active-Skill isolation, manual routing, binary/script limits, Trace event, test count, and remaining MCP boundary.
- [x] Perform an independent read-only code review of path security, authorization ordering, and compatibility; fix Critical/Important findings with new failing tests and rerun the full suite.
