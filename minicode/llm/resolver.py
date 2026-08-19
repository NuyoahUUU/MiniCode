from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from minicode.context.models import ModelRole
from minicode.llm.base import BaseLLM
from minicode.agent.models import AgentStep, LLMResponse
from minicode.llm.base import TextDeltaCallback


class ModelResolver:
    def resolve(self, role: ModelRole) -> BaseLLM:
        raise NotImplementedError


@dataclass(frozen=True)
class SingleModelResolver(ModelResolver):
    model: BaseLLM

    def resolve(self, role: ModelRole) -> BaseLLM:
        del role
        if callable(getattr(self.model, "next_model_response", None)):
            return self.model
        return LegacyModelAdapter(self.model)


@dataclass
class LegacyModelAdapter(BaseLLM):
    legacy: Any

    @property
    def provider_name(self) -> str:
        return str(getattr(self.legacy, "provider_name", "legacy"))

    @property
    def model_name(self) -> str | None:
        return getattr(self.legacy, "model_name", None)

    def next_response(
        self,
        task: str,
        context: str,
        steps: list[AgentStep],
        tools: list[dict[str, Any]],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        if on_text_delta is None:
            return self.legacy.next_response(task, context, steps, tools)
        try:
            return self.legacy.next_response(
                task,
                context,
                steps,
                tools,
                on_text_delta=on_text_delta,
            )
        except TypeError as exc:
            if "on_text_delta" not in str(exc):
                raise
            return self.legacy.next_response(task, context, steps, tools)
