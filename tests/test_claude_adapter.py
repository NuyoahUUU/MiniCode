from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import SecretStr

from minicode.agent.models import ToolCall
from minicode.llm.claude import ClaudeAdapter
from minicode.llm.config import LLMSettings
from minicode.llm.kimi import LLMInvalidResponseError
from minicode.memory.models import MemoryOperation


def _settings(*, live: bool = False) -> LLMSettings:
    return LLMSettings(
        enabled=True,
        provider="claude",
        api_key=SecretStr(
            os.environ["MINICODE_LLM_API_KEY"] if live else "test-key"
        ),
        base_url=(
            os.environ["MINICODE_LLM_BASE_URL"]
            if live
            else "https://provider.invalid"
        ),
        model=(
            os.environ["MINICODE_LLM_MODEL"]
            if live
            else "claude-test-model"
        ),
        max_tokens=256,
        timeout_seconds=30,
        max_retries=0,
        fallback="none",
    )


def _text_response(text: str) -> dict[str, Any]:
    return {
        "model": "claude-test-model",
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": text},
            }
        ],
    }


def _tool_response() -> dict[str, Any]:
    return {
        "model": "claude-test-model",
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": "private preamble",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path": "example.py"}',
                            }
                        }
                    ],
                },
            }
        ],
    }


def _recording_transport(
    response: dict[str, Any],
) -> tuple[
    list[dict[str, Any]],
    Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]],
]:
    payloads: list[dict[str, Any]] = []

    def transport(url, payload, headers, timeout):
        del url, headers, timeout
        payloads.append(payload)
        return response

    return payloads, transport


def _fail_if_streamed(url, payload, headers, timeout):
    del url, payload, headers, timeout
    raise AssertionError("Claude callback compatibility must not use SSE")


def test_claude_callback_uses_one_non_streaming_request_and_emits_complete_text_once():
    payloads, transport = _recording_transport(_text_response("complete answer"))
    adapter = ClaudeAdapter(
        _settings(),
        transport=transport,
        stream_transport=_fail_if_streamed,
    )
    seen: list[str] = []

    response = adapter.next_response(
        "answer directly",
        "",
        [],
        [],
        on_text_delta=seen.append,
    )

    assert response.final_answer == "complete answer"
    assert seen == ["complete answer"]
    assert len(payloads) == 1
    assert payloads[0]["stream"] is False


def test_claude_relay_base_url_appends_chat_completions_once():
    settings = _settings()
    settings = settings.model_copy(update={"base_url": "https://relay.invalid/v1"})
    adapter = ClaudeAdapter(settings, transport=_recording_transport(_text_response("ok"))[1])

    assert adapter._chat_url() == "https://relay.invalid/v1/chat/completions"


def test_claude_relay_root_base_url_includes_v1_prefix():
    settings = _settings()
    settings = settings.model_copy(update={"base_url": "https://relay.invalid"})
    adapter = ClaudeAdapter(settings, transport=_recording_transport(_text_response("ok"))[1])

    assert adapter._chat_url() == "https://relay.invalid/v1/chat/completions"


def test_claude_intent_classification_returns_workspace_task_without_tools():
    payloads, transport = _recording_transport(
        {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": '{"intent":"workspace_task"}'},
                }
            ]
        }
    )
    adapter = ClaudeAdapter(_settings(), transport=transport)

    assert adapter.classify_intent("read README.md") == "workspace_task"
    assert payloads[0]["stream"] is False
    assert "tools" not in payloads[0]


def test_claude_classifies_memory_introspection_without_tools():
    payloads, transport = _recording_transport(
        _text_response('{"intent":"memory"}')
    )
    adapter = ClaudeAdapter(_settings(), transport=transport)

    assert adapter.classify_intent("你对我的记忆是什么") == "memory"
    assert payloads[0]["stream"] is False
    assert "tools" not in payloads[0]


def test_claude_analyzes_explicit_preference_as_strict_json():
    payloads, transport = _recording_transport(
        _text_response(
            '{"operation":"remember","query":null,"category":"personal",'
            '"candidates":[{"memory_type":"USER_PREFERENCE",'
            '"content":"Prefer concise Chinese answers.",'
            '"semantic_key":"preference:response-style","scope":"global",'
            '"confidence":1.0,"importance":0.9,"explicit":true}]}'
        )
    )
    adapter = ClaudeAdapter(_settings(), transport=transport)

    analysis = adapter.analyze_memory("记住我偏好简洁的中文回答")

    assert analysis.operation is MemoryOperation.REMEMBER
    assert analysis.candidates[0].explicit is True
    assert payloads[0]["stream"] is False
    assert "tools" not in payloads[0]
    system_prompt = payloads[0]["messages"][0]["content"]
    normalized_prompt = " ".join(system_prompt.split())
    assert "same language as the user's task" in normalized_prompt
    assert "Never translate names, dates, code, or proper nouns" in normalized_prompt


def test_claude_full_chat_completions_url_is_preserved():
    settings = _settings()
    settings = settings.model_copy(
        update={"base_url": "https://relay.invalid/v1/chat/completions"}
    )
    adapter = ClaudeAdapter(settings, transport=_recording_transport(_text_response("ok"))[1])

    assert adapter._chat_url() == "https://relay.invalid/v1/chat/completions"


def test_claude_tool_call_callback_emits_no_text_and_never_uses_sse():
    payloads, transport = _recording_transport(_tool_response())
    adapter = ClaudeAdapter(
        _settings(),
        transport=transport,
        stream_transport=_fail_if_streamed,
    )
    seen: list[str] = []

    response = adapter.next_response(
        "read example.py",
        "",
        [],
        [
            {
                "name": "read_file",
                "description": "Read a workspace file.",
                "args_schema": {"type": "object"},
            }
        ],
        on_text_delta=seen.append,
    )

    assert response.tool_call == ToolCall(
        name="read_file",
        arguments={"path": "example.py"},
    )
    assert response.final_answer is None
    assert seen == []
    assert len(payloads) == 1
    assert payloads[0]["stream"] is False


def test_claude_skill_selection_preserves_compact_catalog():
    captured: list[dict[str, Any]] = []

    def transport(url, payload, headers, timeout):
        del url, headers, timeout
        captured.append(payload)
        return _text_response('{"selected_skill": "file_list"}')

    adapter = ClaudeAdapter(_settings(), transport=transport)
    catalog = [
        {
            "name": "file_list",
            "scenario": "List workspace files with a read-only tool.",
            "permission": "read_only",
        }
    ]

    assert adapter.select_skill("list files", catalog) == "file_list"
    serialized = captured[0]["messages"][1]["content"]
    assert '"scenario"' in serialized
    assert '"permission"' in serialized
    assert '"body"' not in serialized


def test_claude_malformed_response_fails_closed_with_injected_transport():
    adapter = ClaudeAdapter(
        _settings(),
        transport=lambda url, payload, headers, timeout: {"choices": []},
    )

    with pytest.raises(LLMInvalidResponseError, match="exactly one choice"):
        adapter.next_response("answer directly", "", [], [])


def _live_provider_enabled() -> bool:
    return os.environ.get("MINICODE_RUN_LIVE_PROVIDER_TESTS", "").lower() == "true"


def _live_provider_configured() -> bool:
    return all(
        os.environ.get(name)
        for name in (
            "MINICODE_LLM_API_KEY",
            "MINICODE_LLM_BASE_URL",
            "MINICODE_LLM_MODEL",
        )
    )


@pytest.mark.live_provider
@pytest.mark.real_claude_api
def test_live_claude_adapter_initialization_requires_explicit_opt_in():
    if not _live_provider_enabled():
        pytest.skip("live provider tests require MINICODE_RUN_LIVE_PROVIDER_TESTS=true")
    if not _live_provider_configured():
        pytest.skip("live provider configuration is incomplete")

    adapter = ClaudeAdapter(_settings(live=True))

    assert adapter.provider_name == "claude"
