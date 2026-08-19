from __future__ import annotations

from .base import ExternalLLMAdapter


class OpenAIAdapter(ExternalLLMAdapter):
    provider_name = "openai"


class ClaudeAdapter(ExternalLLMAdapter):
    provider_name = "claude"


class OllamaAdapter(ExternalLLMAdapter):
    provider_name = "ollama"
