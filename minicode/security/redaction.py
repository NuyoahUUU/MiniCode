from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel


SENSITIVE_KEYS = {
    "api_key": "api_key",
    "apikey": "api_key",
    "access_token": "access_token",
    "refresh_token": "refresh_token",
    "token": "token",
    "password": "password",
    "passwd": "password",
    "secret": "secret",
    "client_secret": "client_secret",
    "credential": "credential",
    "credentials": "credential",
    "authorization": "authorization",
    "proxy_authorization": "authorization",
    "cookie": "cookie",
    "set_cookie": "cookie",
    "private_key": "private_key",
}


@dataclass(frozen=True)
class RedactionResult:
    sanitized: Any
    redaction_count: int
    categories: tuple[str, ...]


class Redactor:
    """Conservative, irreversible secret redaction for runtime boundaries."""

    _TEXT_PATTERNS = (
        (
            "private_key",
            re.compile(
                r"-----BEGIN(?: [A-Z0-9]+)? PRIVATE KEY-----.*?"
                r"-----END(?: [A-Z0-9]+)? PRIVATE KEY-----",
                re.IGNORECASE | re.DOTALL,
            ),
            "[REDACTED:private_key]",
        ),
        (
            "bearer_token",
            re.compile(
                r"(?i)\bauthorization\s*:\s*bearer\s+[^\s,;]+"
            ),
            "Authorization: [REDACTED:bearer_token]",
        ),
        (
            "bearer_token",
            re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
            "Bearer [REDACTED:bearer_token]",
        ),
        (
            "basic_credentials",
            re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"),
            "Basic [REDACTED:basic_credentials]",
        ),
        (
            "uri_credentials",
            re.compile(
                r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)"
                r"[^\s/@:]+:[^\s/@]+@"
            ),
            r"\g<scheme>[REDACTED:uri_credentials]@",
        ),
        (
            "github_token",
            re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
            "[REDACTED:github_token]",
        ),
        (
            "slack_token",
            re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
            "[REDACTED:slack_token]",
        ),
        (
            "aws_access_key",
            re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
            "[REDACTED:aws_access_key]",
        ),
        (
            "api_key",
            re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
            "[REDACTED:api_key]",
        ),
        (
            "env_secret",
            re.compile(
                r"(?im)^(?P<key>[A-Z0-9_]*(?:API_KEY|TOKEN|PASSWORD|PASSWD|"
                r"SECRET|CREDENTIAL|AUTHORIZATION|COOKIE|PRIVATE_KEY)[A-Z0-9_]*)"
                r"\s*=\s*[^\r\n]*$"
            ),
            r"\g<key>=[REDACTED:env_secret]",
        ),
        (
            "structured_secret",
            re.compile(
                r"(?i)(?P<prefix>[\"']?(?:api[_-]?key|access[_-]?token|"
                r"refresh[_-]?token|token|password|passwd|secret|client[_-]?secret|"
                r"credential|credentials|authorization|cookie|private[_-]?key)"
                r"[\"']?\s*[:=]\s*)"
                r"(?!\[REDACTED:)(?P<quote>[\"']?)[^\s,}\]\r\n]+(?P=quote)"
            ),
            '\\g<prefix>"[REDACTED:structured_secret]"',
        ),
    )

    def redact_text(self, text: str) -> RedactionResult:
        sanitized = str(text)
        count = 0
        categories: set[str] = set()
        for category, pattern, replacement in self._TEXT_PATTERNS:
            sanitized, matches = pattern.subn(replacement, sanitized)
            if matches:
                count += matches
                categories.add(category)
        return RedactionResult(
            sanitized=sanitized,
            redaction_count=count,
            categories=tuple(sorted(categories)),
        )

    def redact_value(self, value: Any) -> RedactionResult:
        count = 0
        categories: set[str] = set()

        def walk(item: Any) -> Any:
            nonlocal count
            if isinstance(item, BaseModel):
                return walk(item.model_dump(mode="json"))
            if isinstance(item, dict):
                sanitized: dict[str, Any] = {}
                for raw_key, nested in item.items():
                    key = str(raw_key)
                    category = _sensitive_key_category(key)
                    if category is not None:
                        sanitized[key] = f"[REDACTED:{category}]"
                        count += 1
                        categories.add(category)
                    else:
                        sanitized[key] = walk(nested)
                return sanitized
            if isinstance(item, list):
                return [walk(nested) for nested in item]
            if isinstance(item, tuple):
                return tuple(walk(nested) for nested in item)
            if isinstance(item, str):
                result = self.redact_text(item)
                count += result.redaction_count
                categories.update(result.categories)
                return result.sanitized
            return item

        sanitized = walk(value)
        return RedactionResult(
            sanitized=sanitized,
            redaction_count=count,
            categories=tuple(sorted(categories)),
        )

    def redact_mapping(self, mapping: dict[str, Any]) -> RedactionResult:
        return self.redact_value(mapping)


def redact_text(text: str) -> RedactionResult:
    return Redactor().redact_text(text)


def redact_value(value: Any) -> RedactionResult:
    return Redactor().redact_value(value)


def redact_mapping(mapping: dict[str, Any]) -> RedactionResult:
    return Redactor().redact_mapping(mapping)


def _sensitive_key_category(key: str) -> str | None:
    normalized = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return SENSITIVE_KEYS.get(normalized)
