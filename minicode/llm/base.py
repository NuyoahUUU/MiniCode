from __future__ import annotations

from abc import ABC
from collections.abc import Callable
from typing import Any

from minicode.agent.models import AgentStep, LLMResponse
from minicode.context.models import ModelRequest


TextDeltaCallback = Callable[[str], None]


class SkillSelectionError(RuntimeError):
    """Base error for the private Skill discovery control-plane call."""


class SkillSelectionUnavailable(SkillSelectionError):
    """The configured model could not perform Skill selection."""


class SkillSelectionInvalid(SkillSelectionError):
    """The model returned an unsafe or malformed Skill selection."""


class BaseLLM(ABC):
    """Minimal LLM adapter contract used by the query loop."""

    provider_name = "unknown"
    model_name: str | None = None

    def select_skill(
        self,
        task: str,
        catalog: list[dict[str, str]],
    ) -> str | None:
        del task, catalog
        raise SkillSelectionUnavailable(
            f"{self.provider_name} does not support model Skill selection"
        )

    def next_model_response(
        self,
        request: ModelRequest,
        steps: list[AgentStep],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        """Canonical request API with a one-way bridge to legacy adapters."""
        if on_text_delta is None:
            return self.next_response(
                task=request.task,
                context=request.runtime_context,
                steps=steps,
                tools=request.tools,
            )
        return self.next_response(
            task=request.task,
            context=request.runtime_context,
            steps=steps,
            tools=request.tools,
            on_text_delta=on_text_delta,
        )

    def next_response(
        self,
        task: str,
        context: str,
        steps: list[AgentStep],
        tools: list[dict[str, Any]],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        raise NotImplementedError(
            f"{self.provider_name} does not implement the legacy next_response API"
        )


class ExternalLLMAdapter(BaseLLM):
    """Base class reserved for OpenAI, Claude, Ollama, or other providers."""

    provider_name = "external"

    def next_response(
        self,
        task: str,
        context: str,
        steps: list[AgentStep],
        tools: list[dict[str, Any]],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        raise NotImplementedError(
            f"{self.provider_name} adapter is intentionally not wired in the MVP"
        )
