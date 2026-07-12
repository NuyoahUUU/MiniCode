from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel


class ConversationMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


@dataclass
class ConversationSession:
    max_messages: int = 12
    max_chars: int = 12_000
    messages: list[ConversationMessage] = field(default_factory=list)

    def append(
        self,
        role: Literal["user", "assistant"],
        content: str,
    ) -> None:
        if not content:
            return
        self.messages.append(ConversationMessage(role=role, content=content))
        while len(self.messages) > self.max_messages:
            self.messages.pop(0)
        while (
            len(self.messages) > 1
            and sum(len(item.content) for item in self.messages) > self.max_chars
        ):
            self.messages.pop(0)

    def snapshot(self) -> list[dict[str, str]]:
        return [item.model_dump() for item in self.messages]

    def clear(self) -> None:
        self.messages.clear()
