from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from minicode.security.approval import ApprovalRequest


AgentEventKind = Literal[
    "text_delta",
    "tool_started",
    "tool_finished",
    "approval_requested",
    "run_finished",
]


class AgentEvent(BaseModel):
    kind: AgentEventKind
    payload: dict[str, Any] = Field(default_factory=dict)


RunEventCallback = Callable[[AgentEvent], None]
ApprovalCallback = Callable[[ApprovalRequest], bool]
