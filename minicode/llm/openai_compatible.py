from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import urlsplit

from minicode.agent.models import LLMResponse
from minicode.harness.spec import LLMPolicy
from minicode.llm.base import SkillSelectionInvalid
from minicode.llm.config import LLMSettings
from minicode.llm.kimi import JSONTransport, KimiAdapter, LLMAdapterError, SSETransport
from minicode.llm.presets import get_provider_preset, is_reasoning_model


class OpenAICompatibleAdapter(KimiAdapter):
    """Universal OpenAI /chat/completions adapter driven by ProviderPreset & LLMSettings."""

    def __init__(
        self,
        settings: LLMSettings,
        *,
        llm_policy: LLMPolicy | None = None,
        session_id: str | None = None,
        transport: JSONTransport | None = None,
        stream_transport: SSETransport | None = None,
    ) -> None:
        super().__init__(
            settings,
            llm_policy=llm_policy,
            transport=transport,
            stream_transport=stream_transport,
        )
        preset = get_provider_preset(settings.provider)
        self._preset = preset
        self.provider_name = preset.name if preset is not None else settings.provider
        configured_session = (settings.session_id or "").strip()
        runtime_session = (session_id or "").strip()
        self.session_id = (
            configured_session
            or runtime_session
            or f"sess_{uuid.uuid4().hex}"
        )
        self._explicit_session_requested = bool(configured_session or runtime_session)

    def _apply_sampling_params(self, payload: dict[str, Any]) -> None:
        if is_reasoning_model(self.model_name):
            return
        super()._apply_sampling_params(payload)

    def _chat_url(self) -> str:
        base = self.settings.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        path = urlsplit(base).path.rstrip("/")
        if not path:
            return base + "/v1/chat/completions"
        return base + "/chat/completions"

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "MiniCode/0.1 OpenAI-compatible",
        }
        api_key = self.settings.api_key.get_secret_value()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if self._preset is not None:
            for key, value in self._preset.default_headers:
                headers[key] = value
        if (
            (self._preset is not None and self._preset.inject_opencode_session)
            or self._explicit_session_requested
        ):
            headers["x-opencode-session"] = self.session_id
        for key, value in self.settings.extra_headers.items():
            headers[key] = value
        return headers

    def _parse_response(
        self,
        data: dict[str, Any],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        response = super()._parse_response(data, tools)
        if response.provider != self.provider_name:
            return response.model_copy(update={"provider": self.provider_name})
        return response

    def _parse_skill_selection(
        self,
        data: object,
        catalog: list[dict[str, str]],
    ) -> str | None:
        # Allow markdown JSON fences returned by some OpenAI-compatible models.
        if isinstance(data, dict):
            choices = data.get("choices")
            if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict):
                message = choices[0].get("message")
                if isinstance(message, dict) and isinstance(message.get("content"), str):
                    stripped = _strip_markdown_fences(message["content"])
                    if stripped != message["content"]:
                        patched = {
                            **data,
                            "choices": [
                                {
                                    **choices[0],
                                    "message": {**message, "content": stripped},
                                }
                            ],
                        }
                        return super()._parse_skill_selection(patched, catalog)
        return super()._parse_skill_selection(data, catalog)

    @staticmethod
    def _validate_finish_reason(
        finish_reason: str | None,
        *,
        expected: str,
        mode: str,
    ) -> None:
        if finish_reason is None:
            return
        if mode == "tool" and finish_reason in {"tool_calls", "stop", "function_call"}:
            return
        if finish_reason != expected:
            raise LLMAdapterError(
                f"OpenAI-compatible {mode} response used incompatible "
                f"finish_reason={finish_reason}; expected {expected}."
            )

    def _redact(self, text: str) -> str:
        redacted = super()._redact(text)
        for value in self.settings.extra_headers.values():
            if value:
                redacted = redacted.replace(value, "<redacted>")
        return redacted


def _strip_markdown_fences(content: str) -> str:
    stripped = content.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped
