from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class HookSpec(BaseModel):
    name: str
    event: str
    enabled: bool = True
    description: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class HookManager:
    """Safe hook registry for lifecycle extension points.

    The MVP records hook points but does not execute arbitrary user scripts.
    That keeps the runtime extensible without weakening the security story.
    """

    EVENTS = ("session_start", "before_tool", "after_tool", "run_finish")

    def __init__(self, workspace: Path, hooks: list[HookSpec] | None = None) -> None:
        self.workspace = workspace.expanduser().resolve()
        self.hooks = hooks or []

    @classmethod
    def create(cls, workspace: Path) -> "HookManager":
        root = workspace.expanduser().resolve()
        hook_file = root / ".minicode" / "hooks.json"
        hooks: list[HookSpec] = []
        if hook_file.exists():
            data = json.loads(hook_file.read_text(encoding="utf-8"))
            raw_hooks = data.get("hooks", []) if isinstance(data, dict) else data
            hooks = [HookSpec(**item) for item in raw_hooks]
        return cls(root, hooks)

    def list_hooks(self) -> list[HookSpec]:
        return list(self.hooks)

    def emit(self, event: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        if event not in self.EVENTS:
            raise ValueError(f"Unknown hook event: {event}")
        emitted: list[dict[str, Any]] = []
        for hook in self.hooks:
            if hook.event != event or not hook.enabled:
                continue
            emitted.append(
                {
                    "hook": hook.model_dump(),
                    "event": event,
                    "status": "recorded",
                    "payload_keys": sorted(payload.keys()),
                }
            )
        return emitted
