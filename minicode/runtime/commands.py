from __future__ import annotations

from pydantic import BaseModel, Field


class SlashCommand(BaseModel):
    name: str
    description: str
    task_template: str
    examples: list[str] = Field(default_factory=list)

    def render(self, tail: str = "") -> str:
        tail = tail.strip()
        if "{args}" in self.task_template:
            return self.task_template.format(args=tail).strip()
        if tail:
            return f"{self.task_template} {tail}".strip()
        return self.task_template


class SlashCommandRegistry:
    """Small slash-command layer for repeatable agent workflows."""

    def __init__(self, commands: list[SlashCommand] | None = None) -> None:
        self._commands = {
            command.name: command for command in (commands or self._builtin_commands())
        }

    def list_commands(self) -> list[SlashCommand]:
        return [self._commands[name] for name in sorted(self._commands)]

    def get(self, name: str) -> SlashCommand:
        normalized = name if name.startswith("/") else f"/{name}"
        try:
            return self._commands[normalized]
        except KeyError as exc:
            raise KeyError(f"Unknown slash command: {name}") from exc

    def resolve(self, text: str) -> tuple[SlashCommand, str] | None:
        stripped = text.strip()
        if not stripped.startswith("/"):
            return None
        command_name, _, tail = stripped.partition(" ")
        command = self.get(command_name)
        return command, command.render(tail)

    @staticmethod
    def _builtin_commands() -> list[SlashCommand]:
        return [
            SlashCommand(
                name="/summary",
                description="Inspect the current repository and summarize its structure.",
                task_template="summarize this repo {args}",
                examples=["/summary", "/summary focus on tests"],
            ),
            SlashCommand(
                name="/fix-pytest",
                description="Run the pytest repair loop with patch preview and verification.",
                task_template="fix failing pytest {args}",
                examples=["/fix-pytest", "/fix-pytest in calculator"],
            ),
            SlashCommand(
                name="/review",
                description="Review the current git diff for risks and missing tests.",
                task_template="review current changes {args}",
                examples=["/review", "/review focus on security"],
            ),
            SlashCommand(
                name="/docs",
                description="Inspect the repo and suggest documentation updates.",
                task_template="write documentation suggestions {args}",
                examples=["/docs", "/docs README"],
            ),
            SlashCommand(
                name="/safe-shell",
                description="Execute a shell task through MiniCode's security review.",
                task_template="run safe shell command {args}",
                examples=["/safe-shell pytest -q"],
            ),
        ]
