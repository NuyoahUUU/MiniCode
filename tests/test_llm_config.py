from __future__ import annotations

from pathlib import Path

import pytest


def _config_api():
    try:
        from minicode.llm.config import LLMConfigurationError, LLMSettings
    except ModuleNotFoundError as exc:
        pytest.fail(f"Kimi configuration module is missing: {exc}")
    return LLMConfigurationError, LLMSettings


def test_llm_settings_default_to_offline_rule_based(tmp_path):
    _, settings_type = _config_api()

    settings = settings_type.load(tmp_path, environ={})

    assert settings.enabled is False
    assert settings.provider == "rule_based"
    assert settings.fallback == "rule_based"
    assert settings.api_key.get_secret_value() == ""


def test_llm_settings_load_workspace_env_without_exposing_secret(tmp_path):
    _, settings_type = _config_api()
    secret = "sk-test-not-a-real-key"
    (tmp_path / ".env.local").write_text(
        "\n".join(
            [
                "MINICODE_LLM_ENABLED=true",
                "MINICODE_LLM_PROVIDER=kimi_code",
                f"MINICODE_LLM_API_KEY={secret}",
                "MINICODE_LLM_BASE_URL=https://api.kimi.com/coding/v1",
                "MINICODE_LLM_MODEL=kimi-for-coding",
                "MINICODE_LLM_TIMEOUT_SECONDS=45",
                "MINICODE_LLM_MAX_RETRIES=3",
                "MINICODE_LLM_MAX_TOKENS=2048",
                "MINICODE_LLM_FALLBACK=rule_based",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    settings = settings_type.load(tmp_path, environ={})

    assert settings.enabled is True
    assert settings.provider == "kimi_code"
    assert settings.base_url == "https://api.kimi.com/coding/v1"
    assert settings.model == "kimi-for-coding"
    assert settings.timeout_seconds == 45
    assert settings.max_retries == 3
    assert settings.max_tokens == 2048
    assert settings.api_key.get_secret_value() == secret
    assert secret not in repr(settings)
    assert secret not in settings.model_dump_json()


def test_process_environment_overrides_workspace_env(tmp_path):
    _, settings_type = _config_api()
    (tmp_path / ".env.local").write_text(
        "MINICODE_LLM_ENABLED=false\nMINICODE_LLM_PROVIDER=rule_based\n",
        encoding="utf-8",
    )

    settings = settings_type.load(
        tmp_path,
        environ={
            "MINICODE_LLM_ENABLED": "true",
            "MINICODE_LLM_PROVIDER": "kimi_code",
            "MINICODE_LLM_API_KEY": "sk-environment-key",
            "MINICODE_LLM_BASE_URL": "https://api.kimi.com/coding/v1",
            "MINICODE_LLM_MODEL": "kimi-for-coding",
        },
    )

    assert settings.enabled is True
    assert settings.provider == "kimi_code"
    assert settings.api_key.get_secret_value() == "sk-environment-key"


def test_llm_settings_load_claude_from_existing_environment_contract(tmp_path):
    _, settings_type = _config_api()

    settings = settings_type.load(
        tmp_path,
        environ={
            "MINICODE_LLM_ENABLED": "true",
            "MINICODE_LLM_PROVIDER": "claude",
            "MINICODE_LLM_API_KEY": "test-key",
            "MINICODE_LLM_BASE_URL": "https://provider.invalid/v1",
            "MINICODE_LLM_MODEL": "claude-test-model",
            "MINICODE_LLM_FALLBACK": "none",
        },
    )

    assert settings.provider == "claude"
    assert settings.base_url == "https://provider.invalid/v1"
    assert settings.model == "claude-test-model"
    assert settings.api_key.get_secret_value() == "test-key"


def test_llm_settings_accepts_cc_vibe_as_claude_compatible_relay(tmp_path):
    _, settings_type = _config_api()

    settings = settings_type.load(
        tmp_path,
        environ={
            "MINICODE_LLM_ENABLED": "true",
            "MINICODE_LLM_PROVIDER": "cc-vibe",
            "MINICODE_LLM_API_KEY": "test-key",
            "MINICODE_LLM_BASE_URL": "https://cc-vibe.com",
            "MINICODE_LLM_MODEL": "claude-opus-5",
        },
    )

    assert settings.provider == "cc_vibe"


def test_enabled_kimi_requires_api_key(tmp_path):
    error_type, settings_type = _config_api()

    with pytest.raises(error_type, match="API key"):
        settings_type.load(
            tmp_path,
            environ={
                "MINICODE_LLM_ENABLED": "true",
                "MINICODE_LLM_PROVIDER": "kimi_code",
                "MINICODE_LLM_BASE_URL": "https://api.kimi.com/coding/v1",
                "MINICODE_LLM_MODEL": "kimi-for-coding",
            },
        )


def test_kimi_code_rejects_open_platform_endpoint(tmp_path):
    error_type, settings_type = _config_api()

    with pytest.raises(error_type, match="not interchangeable"):
        settings_type.load(
            tmp_path,
            environ={
                "MINICODE_LLM_ENABLED": "true",
                "MINICODE_LLM_PROVIDER": "kimi_code",
                "MINICODE_LLM_API_KEY": "sk-kimi-code-key",
                "MINICODE_LLM_BASE_URL": "https://api.moonshot.cn/v1",
                "MINICODE_LLM_MODEL": "kimi-for-coding",
            },
        )


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:password@api.moonshot.cn/v1",
        "https://api.moonshot.cn/v1?token=supersecret",
        "https://api.moonshot.cn/v1#secret-fragment",
    ],
)
def test_enabled_provider_rejects_credentials_query_or_fragment_in_url(
    tmp_path,
    base_url,
):
    error_type, settings_type = _config_api()

    with pytest.raises(error_type, match="credentials, query, or fragment"):
        settings_type.load(
            tmp_path,
            environ={
                "MINICODE_LLM_ENABLED": "true",
                "MINICODE_LLM_PROVIDER": "moonshot",
                "MINICODE_LLM_API_KEY": "sk-moonshot-key",
                "MINICODE_LLM_BASE_URL": base_url,
                "MINICODE_LLM_MODEL": "moonshot-model",
            },
        )


def test_dotenv_parser_does_not_execute_shell_syntax(tmp_path):
    _, settings_type = _config_api()
    marker = tmp_path / "executed"
    (tmp_path / ".env.local").write_text(
        f"MINICODE_LLM_ENABLED=false\nUNUSED=$(touch {marker})\n",
        encoding="utf-8",
    )

    settings_type.load(tmp_path, environ={})

    assert not marker.exists()
