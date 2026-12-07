from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

from minicode.cli import app
from minicode.context.models import ModelRequest, ModelRole
from minicode.harness import LLMPolicy
from minicode.llm import (
    AnthropicCompatibleAdapter,
    LLMConfigurationError,
    LLMSettings,
    OpenAICompatibleAdapter,
    create_primary_llm,
    get_provider_preset,
    list_provider_presets,
)
from minicode.llm.kimi import LLMTransientError
from minicode.runtime.experiment_budget import ExperimentBudgetLedger, PriceSnapshot
from minicode.runtime.model_resources import ModelResourceBudget, model_resource_scope


def test_builtin_presets_backfill_defaults_and_aliases(tmp_path: Path) -> None:
    presets = list_provider_presets()
    names = {p.name for p in presets}
    assert {
        "opencode_go",
        "openai",
        "anthropic",
        "claude",
        "deepseek",
        "qwen",
        "zhipu",
        "kimi_code",
        "moonshot",
        "siliconflow",
        "openrouter",
        "volcengine",
        "gemini",
        "ollama",
        "openai_compatible",
        "anthropic_compatible",
    }.issubset(names)

    for provider_alias, expected_name in [
        ("deepseek", "deepseek"),
        ("dashscope", "qwen"),
        ("glm", "zhipu"),
        ("doubao", "volcengine"),
        ("google", "gemini"),
        ("opencode", "opencode_go"),
    ]:
        settings = LLMSettings.load(
            tmp_path,
            environ={
                "MINICODE_LLM_ENABLED": "true",
                "MINICODE_LLM_PROVIDER": provider_alias,
                "MINICODE_LLM_API_KEY": "sk-test-123",
            },
        )
        preset = get_provider_preset(provider_alias)
        assert preset is not None and preset.name == expected_name
        assert settings.base_url == preset.default_base_url
        assert settings.model == preset.default_model
        assert settings.resolved_protocol == preset.protocol

        llm = create_primary_llm(settings)
        assert isinstance(llm, OpenAICompatibleAdapter)
        assert llm.provider_name == expected_name


def test_ollama_local_http_no_key_and_remote_http_rejected(tmp_path: Path) -> None:
    ollama_settings = LLMSettings.load(
        tmp_path,
        environ={
            "MINICODE_LLM_ENABLED": "true",
            "MINICODE_LLM_PROVIDER": "vllm",
        },
    )
    assert ollama_settings.base_url == "http://localhost:11434/v1"
    assert ollama_settings.api_key.get_secret_value() == ""
    llm = create_primary_llm(ollama_settings)
    assert isinstance(llm, OpenAICompatibleAdapter)
    assert "Authorization" not in llm._headers()

    with pytest.raises(LLMConfigurationError, match="HTTPS"):
        LLMSettings.load(
            tmp_path,
            environ={
                "MINICODE_LLM_ENABLED": "true",
                "MINICODE_LLM_PROVIDER": "deepseek",
                "MINICODE_LLM_API_KEY": "sk-test",
                "MINICODE_LLM_BASE_URL": "http://api.deepseek.com/v1",
            },
        )


def test_extra_headers_validation_and_redaction(tmp_path: Path) -> None:
    secret_header = "gw-secret-token-999"
    settings = LLMSettings.load(
        tmp_path,
        environ={
            "MINICODE_LLM_ENABLED": "true",
            "MINICODE_LLM_PROVIDER": "openrouter",
            "MINICODE_LLM_API_KEY": "sk-or-test",
            "MINICODE_LLM_EXTRA_HEADERS": json.dumps(
                {"X-Proxy-Auth": secret_header, "X-Tenant": "team-a"}
            ),
        },
    )
    adapter = create_primary_llm(settings)
    assert isinstance(adapter, OpenAICompatibleAdapter)
    headers = adapter._headers()
    assert headers["X-Title"] == "MiniCode"
    assert headers["X-Proxy-Auth"] == secret_header
    assert headers["X-Tenant"] == "team-a"
    assert secret_header not in adapter._redact(f"error with {secret_header}")

    for bad_val in ["{not-json", '["a"]', '{"X-Bad": "line1\\nline2"}']:
        with pytest.raises(LLMConfigurationError):
            LLMSettings.load(
                tmp_path,
                environ={
                    "MINICODE_LLM_ENABLED": "true",
                    "MINICODE_LLM_PROVIDER": "openai",
                    "MINICODE_LLM_API_KEY": "sk-test",
                    "MINICODE_LLM_EXTRA_HEADERS": bad_val,
                },
            )


def test_openai_compatible_reasoning_model_skips_sampling_and_ignores_reasoning_content() -> None:
    settings = LLMSettings(
        enabled=True,
        provider="deepseek",
        api_key=SecretStr("sk-ds-test"),
        base_url="https://api.deepseek.com/v1",
        model="deepseek-reasoner",
        fallback="none",
    )
    captured: list[dict[str, object]] = []

    def mock_transport(url, payload, headers, timeout):
        del timeout
        captured.append({"url": url, "payload": payload, "headers": headers})
        return {
            "model": "deepseek-reasoner",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "reasoning_content": "internal chain of thought that must stay private",
                        "content": "clean final answer",
                    },
                }
            ],
        }

    adapter = OpenAICompatibleAdapter(
        settings,
        llm_policy=LLMPolicy(temperature=0.7, top_p=0.95),
        transport=mock_transport,
    )
    resp = adapter.next_model_response(
        ModelRequest(
            role=ModelRole.EXECUTOR,
            task="solve",
            system_prompt="sys",
            user_prompt="usr",
            runtime_context="",
            tools=[],
        ),
        [],
    )
    assert resp.final_answer == "clean final answer"
    assert "internal chain" not in resp.final_answer
    sent_payload = captured[0]["payload"]
    assert isinstance(sent_payload, dict)
    assert "temperature" not in sent_payload
    assert "top_p" not in sent_payload


def test_anthropic_compatible_messages_protocol_tools_and_budget_ledger(
    tmp_path: Path,
) -> None:
    settings = LLMSettings.load(
        tmp_path,
        environ={
            "MINICODE_LLM_ENABLED": "true",
            "MINICODE_LLM_PROVIDER": "anthropic",
            "MINICODE_LLM_API_KEY": "sk-ant-test-key",
            "MINICODE_LLM_EXTRA_HEADERS": '{"X-Org": "minicode-lab"}',
            "MINICODE_LLM_FALLBACK": "none",
        },
    )
    assert settings.resolved_protocol == "anthropic"
    primary = create_primary_llm(
        settings,
        llm_policy=LLMPolicy(temperature=0.2, max_retries=1),
    )
    assert isinstance(primary, AnthropicCompatibleAdapter)

    # Also verify explicit MINICODE_LLM_PROTOCOL=anthropic overrides relay 'claude'
    override_settings = LLMSettings.load(
        tmp_path,
        environ={
            "MINICODE_LLM_ENABLED": "true",
            "MINICODE_LLM_PROVIDER": "claude",
            "MINICODE_LLM_PROTOCOL": "anthropic",
            "MINICODE_LLM_API_KEY": "sk-ant-override",
            "MINICODE_LLM_BASE_URL": "https://api.anthropic.com",
            "MINICODE_LLM_MODEL": "claude-sonnet-4-20250514",
        },
    )
    assert isinstance(create_primary_llm(override_settings), AnthropicCompatibleAdapter)

    captured: list[dict[str, object]] = []

    def mock_transport(url, payload, headers, timeout):
        del timeout
        captured.append({"url": url, "payload": payload, "headers": headers})
        if len(captured) == 1:
            raise LLMTransientError("rate limited 429")
        if len(captured) == 2:
            return {
                "model": "claude-sonnet-4-20250514",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": '{"selected_skill": "repo_summary"}'}],
                "usage": {"input_tokens": 50, "output_tokens": 10},
            }
        return {
            "model": "claude-sonnet-4-20250514",
            "stop_reason": "tool_use",
            "content": [
                {"type": "thinking", "thinking": "private reasoning"},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "read_file",
                    "input": {"path": "README.md"},
                },
            ],
            "usage": {
                "input_tokens": 180,
                "output_tokens": 45,
                "cache_read_input_tokens": 20,
            },
        }

    primary._transport = mock_transport

    # 1. Verify bounded retry outside fail-closed resource_scope
    selected = primary.select_skill(
        "summarize repo",
        [{"name": "repo_summary", "scenario": "overview", "permission": "read_only"}],
    )
    assert selected == "repo_summary"
    assert len(captured) == 2

    # 2. Verify /v1/messages tool_use + ExperimentBudgetLedger settlement
    ledger = ExperimentBudgetLedger(
        tmp_path / "ant_budget.db",
        experiment_id="exp_ant",
        max_tokens=10_000,
        max_cost="1.00",
        max_model_calls=10,
        timeout_seconds=60.0,
        price=PriceSnapshot(
            provider="anthropic",
            model="claude-sonnet-4-20250514",
            version="2026-10-01",
            currency="USD",
            effective_date="2026-10-01",
            source="test",
            input_per_million="3.00",
            output_per_million="15.00",
        ),
    )
    ledger.start_trial("trial_ant", arm="ON", max_tokens=5000, max_model_calls=5)
    resource = ModelResourceBudget(
        ledger,
        "trial_ant",
        request_input_bound=1000,
        max_output_tokens=1024,
        bound_source="test",
        bound_verified=True,
    )

    tools = [
        {
            "name": "read_file",
            "description": "Read file",
            "args_schema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        }
    ]
    with model_resource_scope(resource):
        resp = primary.next_model_response(
            ModelRequest(
                role=ModelRole.EXECUTOR,
                task="read README",
                system_prompt="System boundary",
                user_prompt="Read README.md",
                runtime_context="",
                tools=tools,
            ),
            [],
        )
    ledger.finish_trial("trial_ant")
    assert resp.tool_call is not None
    assert resp.tool_call.name == "read_file"
    assert resp.tool_call.arguments == {"path": "README.md"}

    req = captured[2]
    assert req["url"] == "https://api.anthropic.com/v1/messages"
    headers = req["headers"]
    assert isinstance(headers, dict)
    assert headers["x-api-key"] == "sk-ant-test-key"
    assert headers["anthropic-version"] == "2023-06-01"
    assert headers["X-Org"] == "minicode-lab"
    payload = req["payload"]
    assert isinstance(payload, dict)
    assert payload["system"] == "System boundary"
    assert payload["tools"][0]["input_schema"] == tools[0]["args_schema"]

    snap = ledger.trial_snapshot("trial_ant")
    assert snap["reported_tokens"] == 225
    assert snap["complete"] is True


def test_cli_llm_presets_and_redacted_status(tmp_path: Path) -> None:
    runner = CliRunner()
    presets_res = runner.invoke(app, ["llm", "presets"])
    assert presets_res.exit_code == 0, presets_res.output
    for name in ("opencode_go", "deepseek", "qwen", "zhipu", "anthropic", "ollama"):
        assert name in presets_res.output

    (tmp_path / ".env.local").write_text(
        "\n".join(
            [
                "MINICODE_LLM_ENABLED=true",
                "MINICODE_LLM_PROVIDER=deepseek",
                "MINICODE_LLM_API_KEY=sk-ds-very-secret",
                'MINICODE_LLM_EXTRA_HEADERS={"X-Gateway-Token":"gw-secret-value"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    status_res = runner.invoke(app, ["llm", "status", "--workspace", str(tmp_path)])
    assert status_res.exit_code == 0, status_res.output
    assert "Provider: deepseek" in status_res.output
    assert "Protocol: openai_compatible" in status_res.output
    assert "Extra headers: X-Gateway-Token" in status_res.output
    assert "sk-ds-very-secret" not in status_res.output
    assert "gw-secret-value" not in status_res.output
