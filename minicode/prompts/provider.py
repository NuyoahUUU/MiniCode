from __future__ import annotations

from importlib.resources import files


class BaseSystemPromptProvider:
    """Load the provider-neutral Agent identity and immutable safety boundary."""

    def load(self) -> str:
        return (
            files("minicode.prompts")
            .joinpath("base_system.md")
            .read_text(encoding="utf-8")
            .strip()
        )
