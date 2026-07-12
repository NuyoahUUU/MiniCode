# MiniCode Project Instructions

MiniCode is a local, offline-first AI Coding Agent Runtime prototype for resume
and interview demonstration. Keep changes small, deterministic, and easy to
explain.

Runtime rules:

- Prefer standard-library Python plus Typer, Pydantic, SQLite, and pytest.
- Preserve the Query Loop + ToolUse path as the main execution model.
- Discover Skills from compact `name + scenario + permission` metadata. Let
  configured Kimi select first, expand only the selected full Skill definition,
  and use the deterministic lexical router only when model selection is
  unavailable or MiniCode is offline.
- Treat an explicit model no-match as normal no-tool conversation; do not force a
  lexical Skill match.
- Keep large observations outside prompt context by using artifacts.
- Write long-term memory only for successful runs.
- Review permissions before file reads, workspace writes, and shell commands.
- MiniCode currently integrates no MCP servers. Its seven built-in tools are
  in-process Python tools, and SQLite Memory is a direct local store, not MCP.
- Treat this as an intern-level runtime prototype, not a Claude Code replacement.
