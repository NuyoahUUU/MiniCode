from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from minicode.agent.models import AgentStep, LLMResponse
from minicode.context.models import ModelRequest
from minicode.llm.base import (
    BaseLLM,
    IntentClassificationInvalid,
    IntentClassificationUnavailable,
    MemoryAnalysisInvalid,
    MemoryAnalysisUnavailable,
    SkillSelectionUnavailable,
    TextDeltaCallback,
)
from minicode.memory.models import MemoryAnalysis
from minicode.llm.config import LLMConfigurationError, LLMSettings
from minicode.harness.spec import LLMPolicy
from minicode.llm.fake import RuleBasedLLM
from minicode.llm.kimi import (
    KimiAdapter,
    LLMAdapterError,
    LLMPartialStreamError,
)
from minicode.llm.anthropic_compatible import AnthropicCompatibleAdapter
from minicode.llm.claude import ClaudeAdapter
from minicode.llm.openai_compatible import OpenAICompatibleAdapter
from minicode.llm.presets import get_provider_preset


@dataclass
class FallbackLLM(BaseLLM):
    primary: BaseLLM
    fallback: BaseLLM
    secrets: list[str] = field(default_factory=list)

    @property
    def provider_name(self) -> str:
        return self.primary.provider_name

    @property
    def model_name(self) -> str | None:
        return self.primary.model_name

    def next_response(
        self,
        task: str,
        context: str,
        steps: list[AgentStep],
        tools: list[dict[str, Any]],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        try:
            response = self._call(
                self.primary,
                task,
                context,
                steps,
                tools,
                on_text_delta,
            )
            updates: dict[str, object] = {}
            if response.provider is None:
                updates["provider"] = self.primary.provider_name
            if response.model is None:
                updates["model"] = self.primary.model_name
            return response.model_copy(update=updates) if updates else response
        except LLMPartialStreamError:
            raise
        except LLMAdapterError as exc:
            response = self._call(
                self.fallback,
                task,
                context,
                steps,
                tools,
                on_text_delta,
            )
            reason = self._redact(str(exc))
            return response.model_copy(
                update={
                    "provider": self.fallback.provider_name,
                    "model": self.fallback.model_name,
                    "fallback_from": self.primary.provider_name,
                    "fallback_reason": reason,
                }
            )

    def next_model_response(
        self,
        request: ModelRequest,
        steps: list[AgentStep],
        on_text_delta: TextDeltaCallback | None = None,
    ) -> LLMResponse:
        try:
            response = self.primary.next_model_response(
                request,
                steps,
                on_text_delta=on_text_delta,
            )
            updates: dict[str, object] = {}
            if response.provider is None:
                updates["provider"] = self.primary.provider_name
            if response.model is None:
                updates["model"] = self.primary.model_name
            return response.model_copy(update=updates) if updates else response
        except LLMPartialStreamError:
            raise
        except LLMAdapterError as exc:
            response = self.fallback.next_model_response(
                request,
                steps,
                on_text_delta=on_text_delta,
            )
            return response.model_copy(
                update={
                    "provider": self.fallback.provider_name,
                    "model": self.fallback.model_name,
                    "fallback_from": self.primary.provider_name,
                    "fallback_reason": self._redact(str(exc)),
                }
            )

    def select_skill(
        self,
        task: str,
        catalog: list[dict[str, str]],
    ) -> str | None:
        try:
            return self.primary.select_skill(task, catalog)
        except SkillSelectionUnavailable as exc:
            raise SkillSelectionUnavailable(self._redact(str(exc))) from exc

    def classify_intent(self, task: str) -> str:
        try:
            return self.primary.classify_intent(task)
        except IntentClassificationInvalid as exc:
            raise IntentClassificationInvalid(self._redact(str(exc))) from exc
        except IntentClassificationUnavailable as exc:
            raise IntentClassificationUnavailable(self._redact(str(exc))) from exc

    def analyze_memory(
        self,
        task: str,
        answer: str | None = None,
    ) -> MemoryAnalysis:
        try:
            return self.primary.analyze_memory(task, answer)
        except MemoryAnalysisInvalid as exc:
            raise MemoryAnalysisInvalid(self._redact(str(exc))) from exc
        except MemoryAnalysisUnavailable as exc:
            raise MemoryAnalysisUnavailable(self._redact(str(exc))) from exc

    @staticmethod
    def _call(
        llm: BaseLLM,
        task: str,
        context: str,
        steps: list[AgentStep],
        tools: list[dict[str, Any]],
        on_text_delta: TextDeltaCallback | None,
    ) -> LLMResponse:
        if on_text_delta is None:
            return llm.next_response(task, context, steps, tools)
        return llm.next_response(
            task,
            context,
            steps,
            tools,
            on_text_delta=on_text_delta,
        )

    def _redact(self, text: str) -> str:
        redacted = text
        for secret in self.secrets:
            if secret:
                redacted = redacted.replace(secret, "<redacted>")
        return redacted


def create_primary_llm(
    settings: LLMSettings,
    *,
    llm_policy: LLMPolicy | None = None,
    session_id: str | None = None,
) -> BaseLLM:
    if not settings.enabled or settings.provider == "rule_based":
        return RuleBasedLLM()
    resolved_protocol = settings.resolved_protocol
    if resolved_protocol == "anthropic":
        return AnthropicCompatibleAdapter(settings, llm_policy=llm_policy)
    if settings.provider in {"kimi", "kimi_code", "moonshot"} and settings.protocol is None:
        return KimiAdapter(settings, llm_policy=llm_policy)
    if settings.provider in {"claude", "cc_vibe"} and settings.protocol is None:
        return ClaudeAdapter(settings, llm_policy=llm_policy)
    preset = get_provider_preset(settings.provider)
    if preset is not None:
        return OpenAICompatibleAdapter(
            settings,
            llm_policy=llm_policy,
            session_id=session_id,
        )
    raise LLMConfigurationError(
        f"Unsupported enabled LLM provider: {settings.provider}"
    )


def create_llm(
    settings: LLMSettings,
    *,
    llm_policy: LLMPolicy | None = None,
    session_id: str | None = None,
) -> BaseLLM:
    primary = create_primary_llm(
        settings,
        llm_policy=llm_policy,
        session_id=session_id,
    )
    if not settings.enabled or settings.fallback == "none":
        return primary
    if settings.fallback == "rule_based":
        return FallbackLLM(
            primary=primary,
            fallback=RuleBasedLLM(),
            secrets=[settings.api_key.get_secret_value()],
        )
    raise LLMConfigurationError(f"Unsupported LLM fallback: {settings.fallback}")
