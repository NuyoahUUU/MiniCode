from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class IntentKind(StrEnum):
    CONVERSATION = "conversation"
    WORKSPACE_TASK = "workspace_task"


@dataclass(frozen=True)
class IntentAnalysis:
    kind: IntentKind
    normalized_task: str


_CONVERSATION_PHRASES = frozenset(
    {
        "你好",
        "你好啊",
        "您好",
        "嗨",
        "哈喽",
        "hello",
        "hi",
        "hey",
        "how are you",
        "你好吗",
        "你是谁",
    }
)


def analyze_intent(task: str) -> IntentAnalysis:
    normalized = re.sub(r"\s+", " ", task.strip().lower())
    normalized = normalized.strip("!?.,;:，。！？；：")
    kind = (
        IntentKind.CONVERSATION
        if normalized in _CONVERSATION_PHRASES
        else IntentKind.WORKSPACE_TASK
    )
    return IntentAnalysis(kind=kind, normalized_task=normalized)


def is_basic_greeting(task: str) -> bool:
    return analyze_intent(task).kind is IntentKind.CONVERSATION
