from __future__ import annotations

from importlib.resources import files
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from minicode.harness.spec import PromptPolicy


class BaseSystemPromptProvider:
    """Load the provider-neutral Agent identity and immutable safety boundary."""

    def load(self, prompt_policy: PromptPolicy | None = None) -> str:
        if prompt_policy is not None and prompt_policy.base_system_prompt is not None:
            base = prompt_policy.base_system_prompt.strip()
        else:
            base = (
                files("minicode.prompts")
                .joinpath("base_system.md")
                .read_text(encoding="utf-8")
                .strip()
            )
        if prompt_policy is not None and prompt_policy.base_system_append.strip():
            return f"{base}\n\n{prompt_policy.base_system_append.strip()}"
        return base
