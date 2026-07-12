# ToolMetadata Fail-Closed Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用显式 ToolMetadata 和 risk profile 替换 RiskClassifier 的工具名集合，并默认阻止未声明安全属性的工具。

**Architecture:** 安全模型定义 metadata/profile；每个内置 Tool 显式声明；Registry 把注册实例 metadata 交给集中式 classifier；动态 shell/patch 规则保持不变。

**Tech Stack:** Python 3.11、Pydantic 2、pytest、SQLite/JSONL permission audit。

## Global Constraints

- 未声明 metadata 的注册工具必须 fail-closed。
- 现有 read/test/shell/patch 权限行为必须兼容。
- 不实现并发、模型分类器或 bypass 模式。
- 严格测试先行，完成后运行完整 pytest。

---

### Task 1: Metadata schema 与内置声明

**Files:**
- Modify: `tests/test_security.py`
- Modify: `minicode/security/models.py`
- Modify: `minicode/tools/base.py`
- Modify: `minicode/tools/file_tools.py`
- Modify: `minicode/tools/shell_tools.py`
- Modify: `minicode/tools/git_tools.py`
- Modify: `minicode/tools/patch_tools.py`

- [ ] 添加失败测试：默认 DummyTool 为 BLOCKED，7 个内置工具 metadata 完整，tool spec 暴露 metadata。
- [ ] 运行聚焦测试确认 RED。
- [ ] 实现 ToolRiskProfile、ToolMetadata、BaseTool 默认值和内置声明。
- [ ] 运行聚焦测试确认 GREEN。

### Task 2: Metadata 驱动 RiskClassifier

**Files:**
- Modify: `tests/test_security.py`
- Modify: `tests/test_agent.py`
- Modify: `minicode/security/risk.py`
- Modify: `minicode/tools/registry.py`

- [ ] 添加失败测试：自定义 WORKSPACE_READ 工具即使名称未知也允许；默认工具拒绝；trace available_tools 包含 metadata。
- [ ] 运行聚焦测试确认 RED。
- [ ] Registry 传 metadata，classifier 按 profile 分派并删除工具名集合。
- [ ] 迁移直接调用 classifier 的测试并运行安全/Agent 聚焦测试。

### Task 3: 文档与验证

**Files:**
- Modify: `README.md`
- Modify: `docs/design.md`
- Modify: `docs/resume.md`
- Modify: `docs/claude_code_architecture_notes.md`

- [ ] 记录 fail-closed metadata、动态 profile 与并发未实现边界。
- [ ] 运行 `PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider && git diff --check`。
