# Kimi Provider Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a tested, optional Kimi Code provider to MiniCode while retaining deterministic RuleBasedLLM fallback and existing security gates.

**Architecture:** Load redacted workspace settings into a provider factory. A Kimi OpenAI-compatible adapter converts MiniCode tool specs and responses, while a fallback wrapper preserves offline behavior. RuntimeSession remains the composition root and CLI exposes explicit status/smoke diagnostics.

**Tech Stack:** Python 3.11 standard library urllib/json, Pydantic 2, Typer, pytest.

## Global Constraints

- Do not add OpenAI, Anthropic, dotenv, or vector-database dependencies.
- Never print, trace, serialize, or commit the API key.
- All model-proposed tools continue through CollaborationCoordinator, PermissionBroker, SecurityPolicy, and ToolRegistry.
- Pytest must not call the network.
- Existing `make demo` remains deterministic and offline.

---

### Task 1: Configuration contract

**Files:**
- Create: `tests/test_llm_config.py`
- Create: `minicode/llm/config.py`
- Create: `.env.example`

**Interfaces:**
- Produces: `LLMSettings.load(workspace: Path, environ: Mapping[str, str] | None = None) -> LLMSettings`
- Produces: `LLMConfigurationError`

- [ ] Write tests for disabled defaults, `.env.local`, environment precedence, SecretStr redaction, Kimi Code endpoint validation, and missing key.
- [ ] Run `python -m pytest -q tests/test_llm_config.py` and verify import/behavior failures.
- [ ] Implement safe dotenv parsing and Pydantic settings validation.
- [ ] Run the focused tests and verify they pass.

### Task 2: Kimi response and retry adapter

**Files:**
- Create: `tests/test_kimi_adapter.py`
- Create: `minicode/llm/kimi.py`
- Modify: `minicode/agent/models.py`
- Modify: `minicode/llm/base.py`

**Interfaces:**
- Produces: `KimiAdapter.next_response(task, context, steps, tools) -> LLMResponse`
- Produces: `LLMAdapterError`, `LLMTransientError`
- Extends: `LLMResponse.provider`, `model`, `fallback_from`, `fallback_reason`

- [ ] Write tests that capture the outgoing OpenAI function schema and parse a tool call.
- [ ] Write tests for final content, malformed arguments, unknown returned tool, and transient retry.
- [ ] Run focused tests and verify RED failures.
- [ ] Implement injected JSON transport, retry policy, safe error handling, and response parsing.
- [ ] Run focused tests and verify GREEN.

### Task 3: Factory, fallback, and Runtime wiring

**Files:**
- Create: `tests/test_llm_factory.py`
- Create: `minicode/llm/factory.py`
- Modify: `minicode/llm/__init__.py`
- Modify: `minicode/runtime/session.py`
- Modify: `minicode/runtime/models.py`
- Modify: `minicode/agent/loop.py`

**Interfaces:**
- Produces: `create_llm(settings: LLMSettings) -> BaseLLM`
- Produces: `create_primary_llm(settings: LLMSettings) -> BaseLLM`
- Produces: `FallbackLLM`

- [ ] Write tests for disabled RuleBased, enabled Kimi, fallback metadata, Runtime adapter selection, and redacted session state.
- [ ] Run focused tests and verify RED.
- [ ] Implement factory/wrapper and switch Agent/Session annotations to BaseLLM.
- [ ] Add provider/model/fallback to RuntimeSessionState without secrets.
- [ ] Run focused and existing runtime/agent tests.

### Task 4: Direct-import regression and CLI diagnostics

**Files:**
- Create: `tests/test_llm_cli.py`
- Modify: `tests/test_runtime.py`
- Modify: `minicode/agent/__init__.py`
- Modify: `minicode/runtime/__init__.py`
- Modify: `minicode/cli.py`

**Interfaces:**
- Produces: `minicode llm status`
- Produces: `minicode llm smoke`

- [ ] Add a subprocess regression test importing RuntimeSession directly.
- [ ] Add CLI tests proving status redacts the key and smoke uses a fake transport/adapter.
- [ ] Run tests and observe the circular import/unknown command failures.
- [ ] Implement lazy package exports and the llm Typer group.
- [ ] Run focused tests and verify GREEN.

### Task 5: Local config, documentation, and full verification

**Files:**
- Modify: `.env.local` provider/base/model lines only; preserve secret line
- Modify: `README.md`
- Modify: `docs/design.md`
- Modify: `docs/resume.md`
- Modify: `docs/audit/RESUME_EVIDENCE_MATRIX.md`
- Modify: `docs/interview/MINICODE_TECHNICAL_HANDBOOK.md`
- Modify: `docs/interview/MINICODE_INTERVIEW_PLAYBOOK.md`

**Interfaces:**
- Consumes: all previous tasks
- Produces: documented live Kimi path with offline fallback

- [ ] Correct `.env.local` to provider `kimi_code`, base `https://api.kimi.com/coding/v1`, model `kimi-for-coding` without exposing the key.
- [ ] Update docs and current pytest count from collected output.
- [ ] Run `python -m pytest -q`.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 make demo` and confirm RuleBased offline repair still reaches `4 passed`.
- [ ] Run `python -m minicode llm status --workspace .` and verify no key appears.
- [ ] Run `python -m minicode llm smoke --workspace .` and verify HTTP-backed Kimi output.
- [ ] Inspect a real Agent run trace for provider metadata and confirm no API key is present.
