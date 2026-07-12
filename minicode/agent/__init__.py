from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .loop import Agent

__all__ = ["Agent"]


def __getattr__(name: str) -> Any:
    if name == "Agent":
        from .loop import Agent

        return Agent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
