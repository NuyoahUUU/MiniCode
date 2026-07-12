# MiniCode Runtime Stabilization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: use test-driven development for
> every behavior change. Execute tasks continuously in this checkout because the
> untracked project baseline cannot be reproduced safely in a Git worktree.

**Goal:** Enforce provider, authorization, workspace, and run-completion contracts
so adversarial model output fails closed without bypassing review or writing Memory.

**Architecture:** Preserve the current Runtime components. Normalize ToolCalls once
at the Registry boundary, derive callable tools from Skill declarations, revalidate
at execution, and strengthen completion/error gates with focused tests.

**Tech Stack:** Python 3.11+, Pydantic 2, Typer, SQLite, pytest, standard library.

## Global Constraints

- No large refactor and no new dependency.
- No real OpenAI/Claude/Ollama integration, MCP, or vector database.
- Every production change begins with a failing test.
- Run `python -m pytest -q` after every test and implementation batch.
- Every actual read, write, command, and patch remains workspace-scoped and reviewed.
- Failed runs write Trace only and retain no long-term Memory.
- Do not stage or commit because most of the working project is untracked.
- Do not modify generated files, caches, `.minicode/`, build output, or environments.

---

### Task 1: Canonical ToolCall and non-bypassable execution review

**Files:**
- Modify: `tests/test_security.py`
- Modify: `tests/test_agent_events.py`
- Modify: `minicode/tools/registry.py`
- Modify: `minicode/agent/loop.py`

**Interfaces:**
- Produce: `ToolRegistry.normalize_call(tool_call: ToolCall) -> ToolCall`
- Produce: safe `invalid_tool_call` run failure with no execution or Memory
- Change: `ToolRegistry.execute()` always performs its own final review

- [x] Add a failing end-to-end patch test using `dry_run="false"`; assert the
      target file is unchanged and no approval bypass occurs.
- [x] Add a failing Registry test proving `reviewed=True` cannot skip review.
- [x] Run `python -m pytest -q`; confirm only the new contract tests fail.
- [x] Implement strict Pydantic validation with safe field-only errors:

```python
validated = tool.args_schema.model_validate(tool_call.arguments, strict=True)
return ToolCall(
    name=tool_call.name,
    arguments=validated.model_dump(mode="json"),
)
```

- [x] Normalize before Collaboration and record only a safe rejection event when
      validation fails.
- [x] Remove the caller-controlled execution bypass and run the full suite.

### Task 2: Skill-declared authorization and stage advancement

**Files:**
- Modify: `tests/test_collaboration.py`
- Modify: `minicode/collaboration/coordinator.py`
- Modify: `minicode/agent/loop.py`

**Interfaces:**
- Change: `CollaborationCoordinator.plan(..., skill_tools: list[str] | None = None)`
- Trace: `skill_tool_authorization` with declared/authorized/unavailable names

- [x] Add a custom Skill test declaring `read_file` plus an unregistered tool;
      assert callable and planned tools equal only `read_file`.
- [x] Add a test that a SecurityPolicy denial does not advance the current stage or
      emit `before_tool`.
- [x] Run the full suite and observe RED.
- [x] Intersect declared tools with Registry names in `Agent.run()` and filter every
      planned stage by that authorized list.
- [x] Move stage advancement and `before_tool` emission after the final permission
      assessment allows execution.
- [x] Run the full suite and observe GREEN.

### Task 3: Transitive workspace and command safety

**Files:**
- Modify: `tests/test_security.py`
- Modify: `tests/test_tools.py`
- Modify: `minicode/security/policy.py`
- Modify: `minicode/security/risk.py`
- Modify: `minicode/tools/file_tools.py`
- Modify: `minicode/tools/shell_tools.py`

**Interfaces:**
- Produce: `SecurityPolicy.validate_pytest_args(args, cwd)`
- Change: unknown commands and explicit shell/interpreter code execution fail closed

- [x] Add failing tests for an external file symlink, external pytest path,
      `sh -c`, `python -c`, and an unknown executable.
- [x] Run the full suite and observe RED without creating external marker files.
- [x] Revalidate every traversed candidate with `assert_read_allowed()`.
- [x] Validate pytest path tokens and path-valued `--option=value` arguments against
      the workspace before subprocess execution.
- [x] Block shell interpreters and interpreter `-c`; return `DANGEROUS/allowed=False`
      for unknown executables rather than defaulting to `COMMAND_SAFE`.
- [x] Run the full suite and observe GREEN.

### Task 4: Query Loop failure and Memory hygiene

**Files:**
- Modify: `tests/test_agent.py`
- Modify: `minicode/agent/planner.py`
- Modify: `minicode/agent/loop.py`

**Interfaces:**
- Produce: failure reason `tool_execution_failed`
- Produce: shared rollback helper for Memory written during the current run

- [x] Add failing tests for final Tool failure, repeated identical read failure,
      and RuntimeError immediately after `memories_written`.
- [x] Run the full suite and observe RED.
- [x] Treat only the last unrecovered failed Tool result as completion failure.
- [x] Let identical read-only failed results participate in stable observation
      fingerprint comparison while preserving dedicated permission/collaboration
      failure reasons.
- [x] Roll back current-run Memory on both cancellation and ordinary exceptions.
- [x] Run the full suite and observe GREEN.

### Task 5: Kimi finish-reason conformance

**Files:**
- Modify: `tests/test_kimi_adapter.py`
- Modify: `tests/test_llm_factory.py`
- Modify: `minicode/llm/kimi.py`

**Interfaces:**
- Explicit accepted final reasons: text=`stop`, tool=`tool_calls`
- Explicit rejected reasons: `length`, `content_filter`, and unknown values

- [x] Add failing JSON and SSE tests for `length` and `content_filter`; assert SSE
      public text becomes `LLMPartialStreamError` and fallback is not called.
- [x] Run the full suite and observe RED.
- [x] Track explicit finish reason and reject reasons incompatible with the parsed
      response mode; preserve compatibility when a provider omits the field.
- [x] Run the full suite and observe GREEN.

### Task 6: Documentation and final gates

**Files:**
- Modify: `README.md`
- Modify: `docs/design.md`
- Modify: `docs/interview/MINICODE_TECHNICAL_HANDBOOK.md`
- Modify: `docs/audit/RESUME_EVIDENCE_MATRIX.md`

- [x] Document the canonical ToolCall pipeline, Skill tool intersection, failure
      completion rule, finish-reason rule, and explicit non-sandbox limitation.
- [x] Correct stale interview text that says zero-score routing selects
      `code_review`.
- [x] Run focused provider, security, collaboration, and Agent tests.
- [x] Run `python -m pytest -q` and record the exact count.
- [x] Run offline CLI smoke scenarios for no-Skill chat, repo summary, denied shell,
      and pytest demo. Run one real Kimi smoke only after deterministic gates pass.
- [x] Perform a final read-only code review; resolve every Critical/Important item.
