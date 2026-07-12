"""Lazy exports for the MiniCode runtime session layer."""

from importlib import import_module
from typing import Any

__all__ = [
    "HookManager",
    "HookSpec",
    "ProjectConfig",
    "ProjectConfigLoader",
    "PermissionBroker",
    "RuntimeSession",
    "SlashCommand",
    "SlashCommandRegistry",
]

_EXPORT_MODULES = {
    "HookManager": "minicode.runtime.hooks",
    "HookSpec": "minicode.runtime.hooks",
    "ProjectConfig": "minicode.runtime.config",
    "ProjectConfigLoader": "minicode.runtime.config",
    "PermissionBroker": "minicode.runtime.permissions",
    "RuntimeSession": "minicode.runtime.session",
    "SlashCommand": "minicode.runtime.commands",
    "SlashCommandRegistry": "minicode.runtime.commands",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module_name), name)
