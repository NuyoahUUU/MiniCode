from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import SecretStr

from minicode.agent.models import LLMResponse
from minicode.llm.base import BaseLLM
from minicode.memory.models import MemoryAnalysis, MemoryOperation


def _factory_api():
    try:
        from minicode.llm.config import LLMSettings
        from minicode.llm.factory import FallbackLLM, create_llm
        from minicode.llm.kimi import KimiAdapter, LLMAdapterError
    except ModuleNotFoundError as exc:
        pytest.fail(f"LLM factory module is missing: {exc}")
    return FallbackLLM, KimiAdapter, LLMAdapterError, LLMSettings, create_llm


def _kimi_settings(settings_type, fallback="rule_based"):
    return settings_type(
        enabled=True,
        provider="kimi_code",
        api_key=SecretStr("sk-factory-test"),
        base_url="https://api.kimi.com/coding/v1",
        model="kimi-for-coding",
        timeout_seconds=30,
        max_retries=0,
        max_tokens=256,
        fallback=fallback,
    )


def test_factory_keeps_rule_based_default():
    _, _, _, settings_type, create_llm = _factory_api()
    from minicode.llm.fake import RuleBasedLLM

    llm = create_llm(settings_type())

    assert isinstance(llm, RuleBasedLLM)


def test_factory_wraps_enabled_kimi_with_rule_based_fallback():
    fallback_type, adapter_type, _, settings_type, create_llm = _factory_api()

    llm = create_llm(_kimi_settings(settings_type))

    assert isinstance(llm, fallback_type)
    assert isinstance(llm.primary, adapter_type)
    assert llm.provider_name == "kimi_code"
    assert llm.model_name == "kimi-for-coding"


def test_factory_creates_claude_adapter_without_fallback():
    from minicode.llm.claude import ClaudeAdapter

    _, _, _, settings_type, create_llm = _factory_api()
    settings = settings_type(
        enabled=True,
        provider="claude",
        api_key=SecretStr("test-key"),
        base_url="https://provider.invalid/v1",
        model="claude-test-model",
        fallback="none",
    )

    llm = create_llm(settings)

    assert isinstance(llm, ClaudeAdapter)
    assert llm.provider_name == "claude"
    assert llm.model_name == "claude-test-model"


class _RaisingLLM(BaseLLM):
    provider_name = "primary"
    model_name = "primary-model"

    def __init__(self, error_type):
        self.error_type = error_type

    def next_response(self, task, context, steps, tools):
        raise self.error_type("provider unavailable: sk-must-not-leak")


class _AnswerLLM(BaseLLM):
    provider_name = "rule_based"
    model_name = None

    def next_response(self, task, context, steps, tools):
        return LLMResponse(thought="fallback", final_answer="offline answer")


def test_fallback_llm_marks_response_and_redacts_provider_error():
    fallback_type, _, error_type, _, _ = _factory_api()
    llm = fallback_type(
        primary=_RaisingLLM(error_type),
        fallback=_AnswerLLM(),
        secrets=["sk-must-not-leak"],
    )

    response = llm.next_response("task", "context", [], [])

    assert response.final_answer == "offline answer"
    assert response.provider == "rule_based"
    assert response.fallback_from == "primary"
    assert response.fallback_reason is not None
    assert "sk-must-not-leak" not in response.fallback_reason
    assert "<redacted>" in response.fallback_reason


def test_fallback_llm_delegates_skill_selection_without_turning_none_into_error():
    from minicode.llm.factory import FallbackLLM

    class SelectingLLM(_AnswerLLM):
        provider_name = "kimi_code"

        def select_skill(self, task, catalog):
            assert task == "hello"
            assert catalog == [
                {
                    "name": "repo_summary",
                    "scenario": "repository overview",
                    "permission": "read_only",
                }
            ]
            return None

    llm = FallbackLLM(primary=SelectingLLM(), fallback=_AnswerLLM())

    selected = llm.select_skill(
        "hello",
        [
            {
                "name": "repo_summary",
                "scenario": "repository overview",
                "permission": "read_only",
            }
        ],
    )

    assert selected is None


def test_fallback_llm_redacts_unavailable_skill_selection_error():
    from minicode.llm.base import SkillSelectionUnavailable
    from minicode.llm.factory import FallbackLLM

    class UnavailableSelectingLLM(_AnswerLLM):
        provider_name = "kimi_code"

        def select_skill(self, task, catalog):
            raise SkillSelectionUnavailable(
                "provider unavailable: sk-must-not-leak"
            )

    llm = FallbackLLM(
        primary=UnavailableSelectingLLM(),
        fallback=_AnswerLLM(),
        secrets=["sk-must-not-leak"],
    )

    with pytest.raises(SkillSelectionUnavailable) as error:
        llm.select_skill("task", [])

    assert "sk-must-not-leak" not in str(error.value)
    assert "<redacted>" in str(error.value)


def test_fallback_llm_delegates_memory_analysis_to_primary():
    from minicode.llm.factory import FallbackLLM

    class MemoryLLM(_AnswerLLM):
        def analyze_memory(self, task, answer=None):
            assert task == "你对我的记忆是什么"
            assert answer is None
            return MemoryAnalysis(operation=MemoryOperation.INSPECT)

    llm = FallbackLLM(primary=MemoryLLM(), fallback=_AnswerLLM())

    analysis = llm.analyze_memory("你对我的记忆是什么")

    assert analysis.operation is MemoryOperation.INSPECT


@pytest.mark.parametrize("finish_reason", ["length", "tool_calls", None, "missing"])
def test_memory_analysis_rejects_incomplete_provider_responses(finish_reason):
    from minicode.llm.base import MemoryAnalysisInvalid, parse_memory_analysis

    choice = {
        "message": {
            "content": (
                '{"operation":"none","query":null,'
                '"category":"all","candidates":[]}'
            )
        },
    }
    if finish_reason != "missing":
        choice["finish_reason"] = finish_reason

    with pytest.raises(MemoryAnalysisInvalid, match="finish reason"):
        parse_memory_analysis({"choices": [choice]})


def test_memory_analysis_rejects_an_empty_tool_calls_envelope():
    from minicode.llm.base import MemoryAnalysisInvalid, parse_memory_analysis

    with pytest.raises(MemoryAnalysisInvalid, match="invalid tools"):
        parse_memory_analysis(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"operation":"none","query":null,'
                                '"category":"all","candidates":[]}'
                            ),
                            "tool_calls": [],
                        },
                    }
                ]
            }
        )


@pytest.mark.parametrize("error_type", ["invalid", "unavailable"])
def test_fallback_llm_preserves_memory_analysis_errors_without_fallback(error_type):
    from minicode.llm.base import (
        MemoryAnalysisInvalid,
        MemoryAnalysisUnavailable,
    )
    from minicode.llm.factory import FallbackLLM

    exception_type = (
        MemoryAnalysisInvalid if error_type == "invalid" else MemoryAnalysisUnavailable
    )

    class FailingMemoryLLM(_AnswerLLM):
        def analyze_memory(self, task, answer=None):
            del task, answer
            raise exception_type("primary memory analysis error")

    class FallbackMemoryLLM(_AnswerLLM):
        calls = 0

        def analyze_memory(self, task, answer=None):
            del task, answer
            self.calls += 1
            return MemoryAnalysis(operation=MemoryOperation.NONE)

    fallback = FallbackMemoryLLM()
    llm = FallbackLLM(primary=FailingMemoryLLM(), fallback=fallback)

    with pytest.raises(exception_type, match="primary memory analysis error"):
        llm.analyze_memory("remember a preference")

    assert fallback.calls == 0


def test_rule_based_llm_classifies_explicit_memory_directives():
    from minicode.llm.fake import RuleBasedLLM

    llm = RuleBasedLLM()

    assert llm.classify_intent("请记住我偏好简洁回答") == "memory"
    assert llm.classify_intent("忘记我的回答偏好") == "memory"


def test_rule_based_memory_forget_targets_stable_semantic_key():
    from minicode.llm.fake import RuleBasedLLM

    analysis = RuleBasedLLM().analyze_memory("忘记我的回答偏好")

    assert analysis.operation is MemoryOperation.FORGET
    assert analysis.query == "preference:user"


def test_rule_based_memory_analysis_ignores_explicit_temporary_directives():
    from minicode.llm.fake import RuleBasedLLM

    analysis = RuleBasedLLM().analyze_memory(
        "please remember this run uses port 8080"
    )

    assert analysis.operation is MemoryOperation.NONE


def test_rule_based_memory_analysis_ignores_oversized_explicit_directives():
    from minicode.llm.fake import RuleBasedLLM

    analysis = RuleBasedLLM().analyze_memory("please remember " + "x" * 1001)

    assert analysis.operation is MemoryOperation.NONE


def test_runtime_session_selects_kimi_without_serializing_key(tmp_path):
    _, _, _, _, _ = _factory_api()
    secret = "sk-runtime-secret"
    (tmp_path / ".env.local").write_text(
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
    from minicode.agent.loop import Agent

    agent = Agent.create(tmp_path)
    state_json = agent.session.state().model_dump_json()

    assert agent.session.state().llm_provider == "kimi_code"
    assert agent.session.state().llm_model == "kimi-for-coding"
    assert agent.session.state().llm_fallback == "rule_based"
    assert secret not in state_json


def test_agent_trace_records_provider_metadata_without_key(tmp_path):
    _, _, _, _, _ = _factory_api()
    from minicode.agent.loop import Agent

    agent = Agent.create(tmp_path)
    agent.llm = _AnswerLLM()
    result = agent.run("summarize this repo", persist_memory=False)
    events = [
        json.loads(line)
        for line in Path(result.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    llm_event = next(event for event in events if event["event_type"] == "model.completed")

    assert llm_event["payload"]["provider"] == "rule_based"
    assert "api_key" not in json.dumps(events).lower()


def test_fallback_does_not_mix_provider_answer_after_partial_stream():
    from minicode.llm.factory import FallbackLLM
    from minicode.llm.kimi import LLMPartialStreamError

    class PartialStreamLLM(BaseLLM):
        provider_name = "primary"

        def next_response(
            self,
            task,
            context,
            steps,
            tools,
            on_text_delta=None,
        ):
            assert on_text_delta is not None
            on_text_delta("partial")
            raise LLMPartialStreamError("stream interrupted")

    seen = []
    llm = FallbackLLM(
        primary=PartialStreamLLM(),
        fallback=_AnswerLLM(),
    )

    with pytest.raises(LLMPartialStreamError, match="interrupted"):
        llm.next_response(
            "task",
            "context",
            [],
            [],
            on_text_delta=seen.append,
        )

    assert seen == ["partial"]


def test_fallback_does_not_mix_after_unexpected_kimi_stream_failure():
    from minicode.llm.factory import FallbackLLM
    from minicode.llm.kimi import KimiAdapter, LLMPartialStreamError

    _, _, _, settings_type, _ = _factory_api()

    def failing_stream(url, payload, headers, timeout):
        del url, payload, headers, timeout
        yield "data: " + json.dumps(
            {"choices": [{"delta": {"content": "PUBLIC"}}]}
        )
        raise RuntimeError("unexpected stream failure")

    class StreamingFallbackLLM(BaseLLM):
        provider_name = "rule_based"
        model_name = None

        def next_response(
            self,
            task,
            context,
            steps,
            tools,
            on_text_delta=None,
        ):
            del task, context, steps, tools
            assert on_text_delta is not None
            on_text_delta("FALLBACK")
            return LLMResponse(
                thought="fallback",
                final_answer="FALLBACK",
            )

    seen = []
    llm = FallbackLLM(
        primary=KimiAdapter(
            _kimi_settings(settings_type),
            stream_transport=failing_stream,
        ),
        fallback=StreamingFallbackLLM(),
    )

    with pytest.raises(LLMPartialStreamError, match="unexpected stream failure"):
        llm.next_response(
            "task",
            "context",
            [],
            [],
            on_text_delta=seen.append,
        )

    assert seen == ["PUBLIC"]
