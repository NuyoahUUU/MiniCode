from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr

from minicode.context.models import ModelRequest, ModelRole
from minicode.harness import LLMPolicy
from minicode.llm.config import LLMSettings
from minicode.llm.factory import FallbackLLM, create_llm, create_primary_llm
from minicode.llm.kimi import LLMTransientError
from minicode.llm.openai_compatible import OpenAICompatibleAdapter
from minicode.runtime.experiment_budget import ExperimentBudgetLedger, PriceSnapshot
from minicode.runtime.model_resources import ModelResourceBudget, model_resource_scope
from minicode.runtime.session import RuntimeSession


def test_opencode_go_settings_loading_and_factory(tmp_path: Path) -> None:
    secret = "ocg-secret-test-key"
    (tmp_path / ".env.local").write_text(
        "\n".join(
            [
                "MINICODE_LLM_ENABLED=true",
                "MINICODE_LLM_PROVIDER=opencode_go",
                f"MINICODE_LLM_API_KEY={secret}",
                "MINICODE_LLM_BASE_URL=https://opencode.ai/zen/go/v1",
                "MINICODE_LLM_MODEL=glm-5",
                "MINICODE_LLM_SESSION_ID=ocg-fixed-session",
                "MINICODE_LLM_FALLBACK=rule_based",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    settings = LLMSettings.load(tmp_path, environ={})
    assert settings.enabled is True
    assert settings.provider == "opencode_go"
    assert settings.session_id == "ocg-fixed-session"
    assert secret not in repr(settings)

    llm = create_llm(settings)
    assert isinstance(llm, FallbackLLM)
    assert isinstance(llm.primary, OpenAICompatibleAdapter)
    assert llm.provider_name == "opencode_go"
    assert llm.model_name == "glm-5"
    assert llm.primary.session_id == "ocg-fixed-session"

    generic = LLMSettings(
        enabled=True,
        provider="openai_compatible",
        api_key=SecretStr("sk-generic"),
        base_url="https://api.example.invalid/v1",
        model="gpt-compatible",
        fallback="none",
    )
    primary = create_primary_llm(generic, session_id="sess_runtime_123")
    assert isinstance(primary, OpenAICompatibleAdapter)
    assert primary.provider_name == "openai_compatible"
    assert primary.session_id == "sess_runtime_123"


def test_opencode_go_adapter_headers_url_llm_policy_and_retries() -> None:
    settings = LLMSettings(
        enabled=True,
        provider="opencode_go",
        api_key=SecretStr("ocg-key-123"),
        base_url="https://opencode.ai/zen/go/v1",
        model="glm-5",
        max_retries=0,
        max_tokens=512,
        fallback="none",
    )
    policy = LLMPolicy(
        temperature=0.25,
        top_p=0.9,
        executor_max_tokens=1024,
        max_retries=1,
    )
    captured: list[dict[str, object]] = []

    def mock_transport(url, payload, headers, timeout):
        del timeout
        captured.append({"url": url, "payload": payload, "headers": headers})
        if len(captured) == 1:
            raise LLMTransientError("transient 429")
        return {
            "model": "glm-5",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": "MINICODE_OPENCODE_GO_OK"},
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
        }

    adapter = OpenAICompatibleAdapter(
        settings,
        llm_policy=policy,
        session_id="sess_bound_xyz",
        transport=mock_transport,
    )
    request = ModelRequest(
        role=ModelRole.EXECUTOR,
        task="ping",
        system_prompt="sys",
        user_prompt="user",
        runtime_context="",
        tools=[],
    )
    resp = adapter.next_model_response(request, [])
    assert resp.final_answer == "MINICODE_OPENCODE_GO_OK"
    assert resp.provider == "opencode_go"
    assert len(captured) == 2

    call = captured[1]
    assert call["url"] == "https://opencode.ai/zen/go/v1/chat/completions"
    headers = call["headers"]
    assert isinstance(headers, dict)
    assert headers["Authorization"] == "Bearer ocg-key-123"
    assert headers["x-opencode-session"] == "sess_bound_xyz"

    payload = call["payload"]
    assert isinstance(payload, dict)
    assert payload["temperature"] == 0.25
    assert payload["top_p"] == 0.9
    assert payload["max_tokens"] == 1024

    # Base URL already ending in /chat/completions must not duplicate suffix
    full_url_settings = settings.model_copy(
        update={"base_url": "https://opencode.ai/zen/go/v1/chat/completions"}
    )
    adapter_full = OpenAICompatibleAdapter(full_url_settings, session_id="s1")
    assert adapter_full._chat_url() == "https://opencode.ai/zen/go/v1/chat/completions"


def test_runtime_session_binds_session_id_and_budget_ledger_settles_usage(
    tmp_path: Path,
) -> None:
    (tmp_path / ".env.local").write_text(
        "\n".join(
            [
                "MINICODE_LLM_ENABLED=true",
                "MINICODE_LLM_PROVIDER=opencode_go",
                "MINICODE_LLM_API_KEY=ocg-runtime-key",
                "MINICODE_LLM_BASE_URL=https://opencode.ai/zen/go/v1",
                "MINICODE_LLM_MODEL=glm-5",
                "MINICODE_LLM_FALLBACK=none",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    session = RuntimeSession.create(tmp_path)
    assert isinstance(session.llm, OpenAICompatibleAdapter)
    assert session.llm.session_id == session.session_id
    assert session.llm._headers()["x-opencode-session"] == session.session_id

    ledger = ExperimentBudgetLedger(
        tmp_path / "budget.db",
        experiment_id="exp_ocg",
        max_tokens=10_000,
        max_cost="1.00",
        max_model_calls=10,
        timeout_seconds=60.0,
        price=PriceSnapshot(
            provider="opencode_go",
            model="glm-5",
            version="2026-10-01",
            currency="USD",
            effective_date="2026-10-01",
            source="test",
            input_per_million="1.00",
            output_per_million="2.00",
        ),
    )
    ledger.start_trial("trial_1", arm="ON", max_tokens=5000, max_model_calls=5)
    resource = ModelResourceBudget(
        ledger,
        "trial_1",
        request_input_bound=1000,
        max_output_tokens=512,
        bound_source="test",
        bound_verified=True,
    )

    def transport(url, payload, headers, timeout):
        del url, payload, headers, timeout
        return {
            "model": "glm-5",
            "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
        }

    session.llm._transport = transport
    with model_resource_scope(resource):
        reply = session.llm.next_model_response(
            ModelRequest(
                role=ModelRole.EXECUTOR,
                task="t",
                system_prompt="s",
                user_prompt="u",
                runtime_context="",
                tools=[],
            ),
            [],
        )
    assert reply.final_answer == "ok"
    ledger.finish_trial("trial_1")
    snap = ledger.trial_snapshot("trial_1")
    assert snap["reported_tokens"] == 250
    assert snap["complete"] is True
