from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)

from minicode.llm.presets import (
    ProtocolKind,
    get_provider_preset,
    normalize_protocol,
)


class LLMConfigurationError(ValueError):
    """Raised when an enabled external provider is configured unsafely."""


class LLMSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    provider: str = "rule_based"
    protocol: ProtocolKind | None = None
    api_key: SecretStr = SecretStr("")
    base_url: str = "https://api.kimi.com/coding/v1"
    model: str = "kimi-for-coding"
    timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    max_retries: int = Field(default=2, ge=0, le=5)
    max_tokens: int = Field(default=2048, ge=32, le=32768)
    fallback: str = "rule_based"
    session_id: str | None = None
    extra_headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _apply_preset_defaults(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        updated = dict(data)
        raw_provider = str(updated.get("provider", "rule_based")).strip().lower().replace("-", "_")
        updated["provider"] = raw_provider
        if "protocol" in updated and updated["protocol"] is not None:
            updated["protocol"] = normalize_protocol(str(updated["protocol"]))
        enabled = bool(updated.get("enabled", False))
        preset = get_provider_preset(raw_provider)
        if enabled and preset is not None:
            if not str(updated.get("base_url") or "").strip() and preset.default_base_url:
                updated["base_url"] = preset.default_base_url
            if not str(updated.get("model") or "").strip() and preset.default_model:
                updated["model"] = preset.default_model
        return updated

    @field_validator("extra_headers")
    @classmethod
    def _validate_extra_headers(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError("extra_headers keys must be non-empty strings.")
            if not isinstance(v, str):
                raise ValueError("extra_headers values must be strings.")
            if any(ch in k or ch in v for ch in ("\r", "\n", "\x00")):
                raise ValueError("extra_headers must not contain control characters.")
            cleaned[k.strip()] = v
        return cleaned

    @property
    def resolved_protocol(self) -> ProtocolKind:
        if self.protocol is not None:
            return self.protocol
        preset = get_provider_preset(self.provider)
        if preset is not None:
            return preset.protocol
        return "openai_compatible"

    @classmethod
    def load(
        cls,
        workspace: Path,
        environ: Mapping[str, str] | None = None,
    ) -> "LLMSettings":
        values = _read_dotenv(workspace.expanduser().resolve() / ".env.local")
        source = os.environ if environ is None else environ
        for name in _ENV_FIELDS:
            if name in source:
                values[name] = str(source[name])

        enabled = _parse_bool(values.get("MINICODE_LLM_ENABLED", "false"))
        provider = (
            values.get("MINICODE_LLM_PROVIDER", "rule_based")
            .strip()
            .lower()
            .replace("-", "_")
        )
        preset = get_provider_preset(provider)

        raw_protocol = values.get("MINICODE_LLM_PROTOCOL", "").strip()
        try:
            protocol = normalize_protocol(raw_protocol) if raw_protocol else None
        except ValueError as exc:
            raise LLMConfigurationError(str(exc)) from exc

        base_url = values.get("MINICODE_LLM_BASE_URL", "").strip()
        if not base_url:
            base_url = (
                preset.default_base_url
                if enabled and preset is not None and preset.default_base_url
                else "https://api.kimi.com/coding/v1"
            )
            if not enabled and "MINICODE_LLM_BASE_URL" in values:
                base_url = values["MINICODE_LLM_BASE_URL"].strip()

        model = values.get("MINICODE_LLM_MODEL", "").strip()
        if not model:
            model = (
                preset.default_model
                if enabled and preset is not None and preset.default_model
                else "kimi-for-coding"
            )

        extra_headers = _parse_extra_headers(
            values.get("MINICODE_LLM_EXTRA_HEADERS", "")
        )

        raw = {
            "enabled": enabled,
            "provider": provider,
            "protocol": protocol,
            "api_key": SecretStr(values.get("MINICODE_LLM_API_KEY", "").strip()),
            "base_url": base_url,
            "model": model,
            "timeout_seconds": values.get(
                "MINICODE_LLM_TIMEOUT_SECONDS", "60"
            ),
            "max_retries": values.get("MINICODE_LLM_MAX_RETRIES", "2"),
            "max_tokens": values.get("MINICODE_LLM_MAX_TOKENS", "2048"),
            "fallback": values.get(
                "MINICODE_LLM_FALLBACK", "rule_based"
            ).strip().lower(),
            "session_id": (
                values.get("MINICODE_LLM_SESSION_ID", "").strip() or None
            ),
            "extra_headers": extra_headers,
        }
        try:
            settings = cls(**raw)
        except ValidationError as exc:
            raise LLMConfigurationError(f"Invalid LLM configuration: {exc}") from exc
        settings._validate_provider()
        return settings

    def _validate_provider(self) -> None:
        if self.fallback not in {"rule_based", "none"}:
            raise LLMConfigurationError(
                "MINICODE_LLM_FALLBACK must be rule_based or none."
            )
        if not self.enabled:
            return
        preset = get_provider_preset(self.provider)
        if preset is None:
            raise LLMConfigurationError(
                f"Unsupported enabled LLM provider: {self.provider}"
            )
        if preset.requires_api_key and not self.api_key.get_secret_value():
            raise LLMConfigurationError(
                "An enabled external LLM provider requires an API key."
            )
        parsed = urlparse(self.base_url)
        is_local_http = (
            parsed.scheme == "http"
            and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
        if not parsed.netloc or (
            parsed.scheme != "https" and not (preset.allow_local_http and is_local_http)
        ):
            raise LLMConfigurationError("LLM base URL must be an HTTPS URL.")
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise LLMConfigurationError(
                "LLM base URL must not contain credentials, query, or fragment."
            )
        if not self.model:
            raise LLMConfigurationError("An enabled LLM provider requires a model.")
        if self.provider in {"kimi", "kimi_code"} and (
            parsed.netloc != "api.kimi.com"
            or not parsed.path.rstrip("/").startswith("/coding/v1")
        ):
            raise LLMConfigurationError(
                "Kimi Code keys and Kimi Open Platform endpoints are not "
                "interchangeable; use https://api.kimi.com/coding/v1."
            )


_ENV_FIELDS = {
    "MINICODE_LLM_ENABLED",
    "MINICODE_LLM_PROVIDER",
    "MINICODE_LLM_PROTOCOL",
    "MINICODE_LLM_API_KEY",
    "MINICODE_LLM_BASE_URL",
    "MINICODE_LLM_MODEL",
    "MINICODE_LLM_TIMEOUT_SECONDS",
    "MINICODE_LLM_MAX_RETRIES",
    "MINICODE_LLM_MAX_TOKENS",
    "MINICODE_LLM_FALLBACK",
    "MINICODE_LLM_SESSION_ID",
    "MINICODE_LLM_EXTRA_HEADERS",
}


def _parse_extra_headers(raw_value: str) -> dict[str, str]:
    text = raw_value.strip()
    if not text:
        return {}
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMConfigurationError(
            f"Invalid JSON for MINICODE_LLM_EXTRA_HEADERS: {exc}"
        ) from exc
    if not isinstance(loaded, dict):
        raise LLMConfigurationError(
            "MINICODE_LLM_EXTRA_HEADERS must be a JSON object."
        )
    result: dict[str, str] = {}
    for k, v in loaded.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, str):
            raise LLMConfigurationError(
                "MINICODE_LLM_EXTRA_HEADERS keys must be non-empty strings and values must be strings."
            )
        if any(ch in k or ch in v for ch in ("\r", "\n", "\x00")):
            raise LLMConfigurationError(
                "MINICODE_LLM_EXTRA_HEADERS must not contain control characters."
            )
        result[k.strip()] = v
    return result


def _read_dotenv(path: Path) -> dict[str, str]:
    if not path.exists() or not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        if name not in _ENV_FIELDS:
            continue
        value = value.strip()
        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in {"'", '"'}
        ):
            value = value[1:-1]
        values[name] = value
    return values


def _parse_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise LLMConfigurationError(
        f"Invalid boolean value for MINICODE_LLM_ENABLED: {value!r}"
    )
