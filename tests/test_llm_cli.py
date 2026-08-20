from __future__ import annotations

from typer.testing import CliRunner

from minicode.agent.models import LLMResponse
from minicode.cli import app
from minicode.llm.base import BaseLLM


def _write_kimi_env(workspace, secret="sk-cli-secret"):
    (workspace / ".env.local").write_text(
        "\n".join(
            [
                "MINICODE_LLM_ENABLED=true",
                "MINICODE_LLM_PROVIDER=kimi_code",
                f"MINICODE_LLM_API_KEY={secret}",
                "MINICODE_LLM_BASE_URL=https://api.kimi.com/coding/v1",
                "MINICODE_LLM_MODEL=kimi-for-coding",
                "MINICODE_LLM_FALLBACK=rule_based",
            ]
        ),
        encoding="utf-8",
    )


def test_llm_status_is_redacted(tmp_path):
    _write_kimi_env(tmp_path)

    result = CliRunner().invoke(
        app,
        ["llm", "status", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "kimi_code" in result.output
    assert "kimi-for-coding" in result.output
    assert "API key configured: true" in result.output
    assert "sk-cli-secret" not in result.output


def test_llm_status_redacts_url_credentials_and_query_when_disabled(tmp_path):
    (tmp_path / ".env.local").write_text(
        "\n".join(
            [
                "MINICODE_LLM_ENABLED=false",
                "MINICODE_LLM_PROVIDER=rule_based",
                (
                    "MINICODE_LLM_BASE_URL="
                    "https://url-user:url-password@example.com/v1?token=url-secret"
                ),
            ]
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(
        app,
        ["llm", "status", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "Base URL: https://example.com/v1" in result.output
    assert "url-user" not in result.output
    assert "url-password" not in result.output
    assert "url-secret" not in result.output


class _SmokeLLM(BaseLLM):
    provider_name = "kimi_code"
    model_name = "kimi-for-coding"

    def next_response(self, task, context, steps, tools):
        return LLMResponse(
            thought="smoke",
            final_answer="MINICODE_KIMI_OK",
            provider=self.provider_name,
            model=self.model_name,
        )


def test_llm_smoke_uses_primary_provider_without_printing_key(tmp_path, monkeypatch):
    _write_kimi_env(tmp_path)
    monkeypatch.setattr(
        "minicode.cli.create_primary_llm",
        lambda settings: _SmokeLLM(),
        raising=False,
    )

    result = CliRunner().invoke(
        app,
        ["llm", "smoke", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "Provider: kimi_code" in result.output
    assert "Model: kimi-for-coding" in result.output
    assert "MINICODE_KIMI_OK" in result.output
    assert "sk-cli-secret" not in result.output


def test_offline_cli_answers_basic_chinese_greeting_without_kimi(tmp_path):
    result = CliRunner().invoke(
        app,
        ["run", "你好啊", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    assert "你好" in result.output
    assert "Enable the configured Kimi provider" not in result.output


def test_offline_cli_does_not_run_tools_for_greeting(tmp_path):
    result = CliRunner().invoke(
        app,
        ["run", "hi", "--workspace", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    assert "你好！我是 MiniCode 的离线运行时。" in result.output
    assert "[tool]" not in result.output
