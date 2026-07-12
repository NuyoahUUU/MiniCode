# Collaboration Enforcement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 CollaborationPlan 的阶段工具、审批和 fix_pytest 质量门禁真正约束 Main Agent 执行。

**Architecture:** Coordinator 负责纯函数式 stage/gate decision；Agent loop 在 PermissionBroker 前审查阶段，在运行结束前评估 gates 并写 trace。

**Tech Stack:** Python 3.11、Pydantic 2、pytest、JSONL trace。

## Tasks

### Task 1: 阶段 decision

**Files:** `tests/test_collaboration.py`, `minicode/collaboration/models.py`, `minicode/collaboration/coordinator.py`

- [ ] 写阶段顺序、plan 外工具和 approval 的失败测试。
- [ ] 实现结构化 decision 与匹配。

### Task 2: Agent enforcement 与 quality gates

**Files:** `tests/test_collaboration.py`, `tests/test_fix_pytest_demo.py`, `minicode/agent/loop.py`

- [ ] 写 trace gate 与 passing-suite fix failure 测试。
- [ ] 接入 stage review、gate evaluation 和失败 reason。
- [ ] 运行聚焦及完整测试。

### Task 3: 文档证据

**Files:** `README.md`, `docs/design.md`, `docs/resume.md`, `docs/claude_code_architecture_notes.md`

- [ ] 同步“中心化强制阶段、非多 Agent”边界与测试数。
- [ ] 最终 pytest、whitespace 和证据审计。
