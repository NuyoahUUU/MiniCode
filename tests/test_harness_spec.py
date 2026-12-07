from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError
from typer.testing import CliRunner

from minicode.agent.loop import Agent
from minicode.agent.models import AgentStep, LLMResponse, ToolCall, ToolResult
from minicode.cli import app
from minicode.collaboration.coordinator import CollaborationCoordinator
from minicode.context.artifact_store import ArtifactStore
from minicode.context.compressor import ContextCompressor
from minicode.context.models import ModelRequest, ModelRole
from minicode.harness import (
    ContextPolicy,
    ControlPolicy,
    HarnessSpec,
    HarnessSpecError,
    LLMPolicy,
    PromptPolicy,
    default_harness,
    load_harness_spec,
    save_harness_spec,
)
from minicode.llm.base import BaseLLM
from minicode.llm.claude import ClaudeAdapter
from minicode.llm.config import LLMSettings
from minicode.llm.factory import create_llm
from minicode.llm.kimi import KimiAdapter, LLMTransientError
from minicode.memory.models import MemoryCandidate
from minicode.memory.store import MemoryStore, SQLiteStore
from minicode.prompts.provider import BaseSystemPromptProvider
from minicode.runtime.session import RuntimeSession


def test_default_harness_roundtrip_and_spec_hash_ignores_metadata(tmp_path: Path) -> None:
    base = default_harness()
    renamed = base.model_copy(
        update={"name": "renamed-variant", "description": "only metadata changed"}
    )
    assert renamed.spec_hash == base.spec_hash

    changed_policy = base.model_copy(
        update={"llm": LLMPolicy(temperature=0.2)}
    )
    assert changed_policy.spec_hash != base.spec_hash

    saved_path = save_harness_spec(changed_policy, tmp_path / "harness.json")
    loaded = load_harness_spec(saved_path)
    assert loaded == changed_policy
    assert loaded.spec_hash == changed_policy.spec_hash


def test_harness_spec_validation_and_loader_errors(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        HarnessSpec.model_validate({"unknown_field": True})
    with pytest.raises(ValidationError):
        LLMPolicy(temperature=3.0)
    with pytest.raises(ValidationError):
        ContextPolicy(observation_retention_ratio=0.0)
    with pytest.raises(ValidationError):
        ControlPolicy(max_steps=0)
    with pytest.raises(ValidationError):
        ControlPolicy(stage_tool_overrides={"fix_pytest": {"": ["read_file"]}})

    with pytest.raises(HarnessSpecError):
        load_harness_spec(tmp_path / "missing.json")

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(HarnessSpecError):
        load_harness_spec(bad_json)

    list_json = tmp_path / "list.json"
    list_json.write_text("[]", encoding="utf-8")
    with pytest.raises(HarnessSpecError):
        load_harness_spec(list_json)

    extra_json = tmp_path / "extra.json"
    extra_json.write_text(json.dumps({"extra_key": 1}), encoding="utf-8")
    with pytest.raises(HarnessSpecError):
        load_harness_spec(extra_json)


def _kimi_settings(*, max_retries: int = 1, max_tokens: int = 512) -> LLMSettings:
    return LLMSettings(
        enabled=True,
        provider="kimi_code",
        api_key=SecretStr("sk-test-kimi"),
        base_url="https://api.kimi.com/coding/v1",
        model="kimi-for-coding",
        timeout_seconds=30,
        max_retries=max_retries,
        max_tokens=max_tokens,
        fallback="rule_based",
    )


def _claude_settings(*, max_retries: int = 1, max_tokens: int = 512) -> LLMSettings:
    return LLMSettings(
        enabled=True,
        provider="claude",
        api_key=SecretStr("sk-test-claude"),
        base_url="https://api.anthropic.com/v1",
        model="claude-opus-5",
        timeout_seconds=30,
        max_retries=max_retries,
        max_tokens=max_tokens,
        fallback="rule_based",
    )


def test_llm_adapters_default_equivalence_and_policy_overrides() -> None:
    kimi_payloads: list[dict[str, object]] = []

    def kimi_transport(url, payload, headers, timeout):
        del url, headers, timeout
        kimi_payloads.append(payload)
        if len(kimi_payloads) == 1:
            return {"choices": [{"finish_reason": "stop", "message": {"content": '{"intent": "workspace_task"}'}}]}
        if len(kimi_payloads) == 2:
            return {"choices": [{"finish_reason": "stop", "message": {"content": '{"selected_skill": "repo_summary"}'}}]}
        return {"choices": [{"finish_reason": "stop", "message": {"content": "done"}}]}

    kimi_default = KimiAdapter(_kimi_settings(), transport=kimi_transport)
    assert kimi_default.classify_intent("summarize repo") == "workspace_task"
    assert kimi_default.select_skill("summarize repo", [{"name": "repo_summary", "scenario": "summary", "permission": "read_only"}]) == "repo_summary"
    kimi_default.next_model_response(
        ModelRequest(role=ModelRole.EXECUTOR, task="t", system_prompt="s", user_prompt="u", runtime_context="", tools=[]),
        [],
    )
    assert "temperature" not in kimi_payloads[0]
    assert "top_p" not in kimi_payloads[0]
    assert kimi_payloads[0]["max_tokens"] == 64
    assert kimi_payloads[1]["max_tokens"] == 128
    assert kimi_payloads[2]["max_tokens"] == 512

    custom_policy = LLMPolicy(
        temperature=0.3,
        top_p=0.9,
        executor_max_tokens=1024,
        intent_max_tokens=32,
        memory_analysis_max_tokens=256,
        skill_selection_max_tokens=96,
        max_retries=2,
    )
    claude_payloads: list[dict[str, object]] = []
    attempts = {"count": 0}

    def claude_transport(url, payload, headers, timeout):
        del url, headers, timeout
        attempts["count"] += 1
        claude_payloads.append(payload)
        if attempts["count"] <= 2:
            raise LLMTransientError("temporary failure")
        return {"choices": [{"finish_reason": "stop", "message": {"content": '{"selected_skill": "repo_summary"}'}}]}

    claude_custom = ClaudeAdapter(
        _claude_settings(max_retries=0, max_tokens=256),
        llm_policy=custom_policy,
        transport=claude_transport,
    )
    assert (
        claude_custom.select_skill(
            "summarize repo",
            [{"name": "repo_summary", "scenario": "summary", "permission": "read_only"}],
        )
        == "repo_summary"
    )
    assert attempts["count"] == 3
    assert claude_payloads[0]["temperature"] == 0.3
    assert claude_payloads[0]["top_p"] == 0.9
    assert claude_payloads[0]["max_tokens"] == 96

    wrapped = create_llm(_kimi_settings(), llm_policy=custom_policy)
    assert getattr(wrapped.primary, "llm_policy") == custom_policy


def test_context_compressor_retention_ratio_and_prompt_policy(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path)
    store.initialize()
    artifacts = ArtifactStore(tmp_path, store.artifact_persistence)
    compressor = ContextCompressor(
        artifact_store=artifacts,
        threshold_bytes=200,
        max_observation_bytes=1000,
        observation_retention_ratio=0.25,
    )
    assert compressor.effective_max_observation_bytes == 250
    long_content = "\n".join(f"line {i}: value={i * 10}" for i in range(60))
    compressed = compressor.compress(
        ToolCall(name="read_file", arguments={"path": "a.py"}),
        ToolResult(name="read_file", ok=True, content=long_content),
    )
    assert compressed.raw_output_artifact_id is not None
    assert len(compressed.content.encode("utf-8")) <= 250

    default_prompt = BaseSystemPromptProvider().load()
    appended_prompt = BaseSystemPromptProvider().load(
        PromptPolicy(base_system_append="Extra guideline: stay concise.")
    )
    assert appended_prompt.startswith(default_prompt)
    assert "Extra guideline: stay concise." in appended_prompt

    replaced_prompt = BaseSystemPromptProvider().load(
        PromptPolicy(base_system_prompt="Custom system prompt.", base_system_append="Tail.")
    )
    assert replaced_prompt == "Custom system prompt.\n\nTail."


def test_collaboration_stage_tool_overrides_cannot_escalate_privileges() -> None:
    coordinator = CollaborationCoordinator(
        stage_tool_overrides={
            "fix_pytest": {
                "source-localize": ["read_file", "run_command"],
            }
        }
    )
    plan = coordinator.plan(
        "fix failing pytest",
        selected_skill="fix_pytest",
        skill_tools=["run_tests", "list_files", "read_file", "grep_code", "apply_patch", "git_diff"],
    )
    localize = next(task for task in plan.tasks if task.id == "source-localize")
    # grep_code removed by override, run_command blocked because not in skill_tools
    assert localize.tools == ["read_file"]


class _RepeatingReadLLM(BaseLLM):
    provider_name = "custom_loop_test"
    model_name = "stub"

    def __init__(self) -> None:
        self.seen_requests: list[ModelRequest] = []

    def select_skill(self, task: str, catalog: list[dict[str, str]]) -> str | None:
        del task, catalog
        return "repo_summary"

    def next_model_response(
        self,
        request: ModelRequest,
        steps: list[AgentStep],
        on_text_delta=None,
    ) -> LLMResponse:
        del steps, on_text_delta
        self.seen_requests.append(request)
        return LLMResponse(
            thought="Read README again.",
            tool_call=ToolCall(name="read_file", arguments={"path": "README.md"}),
        )


def test_agent_respects_control_context_and_prompt_policies(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# Demo\nhello\n", encoding="utf-8")
    sql_store = SQLiteStore(tmp_path)
    sql_store.initialize()
    memory_store = MemoryStore(sql_store)
    for idx in range(4):
        memory_store.observe_candidate(
            MemoryCandidate(
                memory_type="pattern",
                title=f"Memo {idx}",
                content=f"README summary hint {idx}",
                semantic_key=f"memo_{idx}",
                tags=["readme"],
                source_trace_id="seed_trace",
            )
        )

    llm = _RepeatingReadLLM()
    harness = HarnessSpec(
        name="strict-control",
        context=ContextPolicy(
            max_context_tokens=2000,
            output_reserve_tokens=256,
            memory_retrieval_limit=1,
        ),
        control=ControlPolicy(
            max_steps=6,
            no_progress_equivalent_observations=2,
            skill_reroute_enabled=False,
        ),
        prompt=PromptPolicy(base_system_append="Custom harness marker."),
    )
    agent = Agent.create(tmp_path, llm_override=llm, harness=harness)
    assert agent.max_steps == 6
    assert agent.context_builder.max_chars == 8000

    run = agent.run("summarize README", persist_memory=False)
    evidence = agent.evidence_snapshot(run)
    assert run.success is False
    assert evidence.run.terminal_reason == "no_progress_unchanged_observation"
    assert len(run.steps) == 2
    assert len(run.retrieved_memories) <= 1
    assert "Custom harness marker." in llm.seen_requests[0].system_prompt


def test_cli_run_with_harness_and_max_steps_override(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# CLI Harness Test\n", encoding="utf-8")
    harness_path = save_harness_spec(
        HarnessSpec(
            name="cli-smoke",
            control=ControlPolicy(max_steps=4),
        ),
        tmp_path / "custom_harness.json",
    )
    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "run",
            "summarize this repository",
            "--workspace",
            str(tmp_path),
            "--harness",
            str(harness_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Harness: cli-smoke" in res.output

    bad_res = runner.invoke(
        app,
        [
            "run",
            "summarize",
            "--workspace",
            str(tmp_path),
            "--harness",
            str(tmp_path / "nonexistent.json"),
        ],
    )
    assert bad_res.exit_code == 2

    session = RuntimeSession.create(tmp_path, harness=default_harness())
    assert session.harness.spec_hash == default_harness().spec_hash
