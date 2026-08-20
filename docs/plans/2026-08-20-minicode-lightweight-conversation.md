# MiniCode Lightweight Conversation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep ordinary interactive conversation out of persisted Agent runtime evidence while retaining the full audited path for workspace tasks.

**Architecture:** Add a structured `classify_intent` method to the existing LLM contract and adapters. The interactive shell classifies each turn before calling `Agent.run()`; conversation turns use a no-tool model response directly through the same configured LLM, while workspace tasks retain the existing Agent lifecycle. Classification failures fail closed to `Agent.run()`.

**Tech Stack:** Python 3.11+, Pydantic, existing Claude/Kimi OpenAI-compatible adapters, Typer, pytest, JSONL trace and SQLite persistence.

## Global Constraints

- Conversation turns must not create Agent runs, leases, checkpoints, trace files/events, artifacts, memories, or SQLite run records.
- Workspace tasks must preserve the existing Agent.run() trace, checkpoint, permission, recovery, and memory behavior.
- Invalid, unavailable, or ambiguous intent classification must route to the full audited Agent path.
- Non-interactive `minicode run` remains an audited Agent entrypoint.

### Task 1: Extend LLM Intent Contract

**Files:**
- Modify: `minicode/llm/base.py`
- Modify: `minicode/llm/kimi.py`
- Modify: `minicode/llm/claude.py`
- Modify: `minicode/llm/factory.py`
- Test: `tests/test_kimi_adapter.py`, `tests/test_claude_adapter.py`, `tests/test_llm_factory.py`

**Interfaces:**
- Add `BaseLLM.classify_intent(task: str) -> str` returning exactly `conversation` or `workspace_task`.
- Adapters send a no-tool structured request and parse only the two allowed values.
- `FallbackLLM.classify_intent` delegates to the primary and propagates selection-unavailable/invalid errors.

- [ ] Write failing adapter tests for valid `conversation`, valid `workspace_task`, malformed output, and unavailable provider.
- [ ] Run focused adapter tests and verify they fail because the method is absent.
- [ ] Implement the base contract, Claude/Kimi structured request, parser, and fallback delegation.
- [ ] Run focused adapter/factory tests and verify they pass.

### Task 2: Add Interactive Conversation Path

**Files:**
- Modify: `minicode/interactive.py`
- Modify: `minicode/agent/loop.py` or add a small session-level responder using the existing LLM contract
- Test: `tests/test_interactive.py`, `tests/test_agent.py`

**Interfaces:**
- Interactive shell calls a helper that classifies the task before `Agent.run()`.
- Conversation responses use the configured LLM with `tools=[]`, bounded history, and no runtime persistence.
- Classification errors return `workspace_task` and continue to `Agent.run()`.

- [ ] Add tests proving a conversation turn skips `Agent.run()`, prints no `Trace:`, and leaves trace/run persistence unchanged.
- [ ] Add tests proving a workspace task still invokes `Agent.run()` and prints its trace.
- [ ] Add tests proving classifier failure fails closed to `Agent.run()`.
- [ ] Run focused interactive tests and verify failures.
- [ ] Implement the shell branch and no-tool response helper.
- [ ] Run focused interactive tests and verify passes.

### Task 3: Regression and Documentation Verification

**Files:**
- Modify: `docs/specs/2026-08-20-minicode-lightweight-conversation-design.md` only if implementation details require clarification.
- Test: `tests/test_interactive.py`, `tests/test_llm_config.py`, full test suite.

- [ ] Run conversation, adapter, CLI, and Agent tests together.
- [ ] Run full `pytest -q` and `git diff --check`.
- [ ] Manually exercise `minicode` with one chat turn and one workspace task, confirming only the latter prints `Trace:`.
