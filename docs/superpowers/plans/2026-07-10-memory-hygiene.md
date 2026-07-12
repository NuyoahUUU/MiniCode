# Memory Hygiene Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让成功 procedural memory 只沉淀可复用流程、结构化失败信号和验证命令。

**Architecture:** MemoryExtractor 从 AgentStep 结构化 data 提取，不再复制 final answer 或原始错误行；Agent 成功门禁与 SQLite schema 保持不变。

**Tech Stack:** Python 3.11、Pydantic 2、SQLite、pytest。

## Tasks

### Task 1: 测试并实现结构化 memory

**Files:** `tests/test_memory.py`, `minicode/memory/extractor.py`

- [ ] 写失败单测，锁定 procedure/failure signals/verification 和代码事实排除。
- [ ] 运行 RED。
- [ ] 最小改造 MemoryExtractor。
- [ ] 运行 memory 聚焦测试。

### Task 2: 文档与回归

**Files:** `README.md`, `docs/design.md`, `docs/resume.md`, `docs/claude_code_architecture_notes.md`

- [ ] 同步 memory hygiene 与边界。
- [ ] 运行完整 pytest 与 whitespace check。
