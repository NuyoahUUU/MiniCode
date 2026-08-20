from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError


class LLMConfigurationError(ValueError):
    """Raised when an enabled external provider is configured unsafely."""


class LLMSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    provider: str = "rule_based"
    api_key: SecretStr = SecretStr("")
    base_url: str = "https://api.kimi.com/coding/v1"
    model: str = "kimi-for-coding"
    timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    max_retries: int = Field(default=2, ge=0, le=5)
    max_tokens: int = Field(default=2048, ge=32, le=32768)
    fallback: str = "rule_based"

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

        raw = {
            "enabled": _parse_bool(values.get("MINICODE_LLM_ENABLED", "false")),
            "provider": values.get("MINICODE_LLM_PROVIDER", "rule_based")
            .strip()
            .lower()
            .replace("-", "_"),
            "api_key": SecretStr(values.get("MINICODE_LLM_API_KEY", "").strip()),
            "base_url": values.get(
                "MINICODE_LLM_BASE_URL",
                "https://api.kimi.com/coding/v1",
            ).strip(),
            "model": values.get(
                "MINICODE_LLM_MODEL", "kimi-for-coding"
            ).strip(),
            "timeout_seconds": values.get(
                "MINICODE_LLM_TIMEOUT_SECONDS", "60"
            ),
            "max_retries": values.get("MINICODE_LLM_MAX_RETRIES", "2"),
            "max_tokens": values.get("MINICODE_LLM_MAX_TOKENS", "2048"),
            "fallback": values.get(
                "MINICODE_LLM_FALLBACK", "rule_based"
            ).strip().lower(),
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
        if self.provider not in {
            "kimi",
            "kimi_code",
            "moonshot",
            "claude",
            "anthropic",
            "cc_vibe",
        }:
            raise LLMConfigurationError(
                f"Unsupported enabled LLM provider: {self.provider}"
            )
        if not self.api_key.get_secret_value():
            raise LLMConfigurationError(
                "An enabled external LLM provider requires an API key."
            )
        parsed = urlparse(self.base_url)
        if parsed.scheme != "https" or not parsed.netloc:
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
    "MINICODE_LLM_API_KEY",
    "MINICODE_LLM_BASE_URL",
    "MINICODE_LLM_MODEL",
    "MINICODE_LLM_TIMEOUT_SECONDS",
    "MINICODE_LLM_MAX_RETRIES",
    "MINICODE_LLM_MAX_TOKENS",
    "MINICODE_LLM_FALLBACK",
}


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
