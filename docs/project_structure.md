# Resume-Aligned Project Structure

This file maps the resume wording to concrete MiniCode modules. It is meant to keep the project honest: every resume bullet should point to real code.

```text
minicode/
  runtime/           Runtime Session, project config, slash commands, hooks, permission broker
  agent/              Query Loop + ToolUse runtime
  tools/              Tool Calling layer and built-in tools
  skills/             Progressive Skill Discovery, lexical fallback, and definitions
  memory/             SQLite-backed execution memory
  context/            Artifact offload and multi-turn context budgeting
  collaboration/      Centralized stage enforcement and quality gates
  repair/             Pytest failure analysis helpers
  security/           Permission, risk, and security review
  trace/              JSONL trace logging
  llm/                Kimi provider, safe settings/factory/fallback, and RuleBasedLLM
```

## Resume Bullet Mapping

| Resume wording | Concrete implementation |
| --- | --- |
| Claude Code 类 Runtime 结构 | `minicode/runtime/session.py`, `minicode/runtime/config.py`, `minicode/runtime/commands.py`, `MINICODE.md` |
| Query Loop + Tool Use | `minicode/agent/loop.py`, `minicode/tools/registry.py` |
| Kimi Code Provider / RuleBased fallback | `minicode/llm/config.py`, `minicode/llm/kimi.py`, `minicode/llm/factory.py` |
| Progressive Skill Discovery / 离线路由 | `minicode/skills/discovery.py`, `minicode/skills/router.py`, `minicode/skills/registry.py`, `minicode/llm/kimi.py` |
| 结构化 procedural memory / memory hygiene | `minicode/memory/extractor.py`, `minicode/memory/store.py` |
| 两层上下文压缩（artifact offload + context budgeting） | `minicode/context/compressor.py`, `minicode/context/artifact_store.py`, `minicode/context/builder.py` |
| 中心化协作 / 阶段与质量门禁强制 | `minicode/collaboration/coordinator.py`, `minicode/agent/loop.py` |
| fail-closed ToolMetadata / 权限与安全审查 | `minicode/tools/base.py`, `minicode/runtime/permissions.py`, `minicode/security/policy.py`, `minicode/security/risk.py` |
| Slash Commands / 项目指令 / Hooks | `minicode/runtime/commands.py`, `minicode/runtime/config.py`, `minicode/runtime/hooks.py` |
| pytest修复闭环 | `examples/buggy_project`, `run_tests`, `apply_patch`, `fix_pytest` skill |
| pytest失败分析与候选源码定位 | `minicode/repair/pytest_analyzer.py`, `minicode/llm/fake.py`, `tests/test_pytest_analyzer.py` |

## Wording Boundary

Safe wording:

- "参考 Claude Code 类 Coding Agent 的运行机制"
- "本地 Coding Agent Runtime 原型"
- "中心化协作调度原型"
- "两层 Context Compression：artifact offload + multi-turn budgeting"

Avoid overclaiming:

- Do not say it is a Claude Code replacement.
- Do not list Hermes as an implemented dependency.
- Do not claim fully autonomous multi-agent execution.
- Do not claim vector database memory or production sandboxing.
- Do not claim Prompt Cache, five-level compaction, or self-healing memory.
