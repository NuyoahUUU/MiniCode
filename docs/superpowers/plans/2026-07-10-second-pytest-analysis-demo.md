# Second Pytest Analysis Demo Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增一个不同包名与函数名的持久化 failing pytest demo，验证 FailureAnalyzer 与候选源码定位已泛化，同时保持无匹配 recipe 时只分析、不 patch。

**Architecture:** 示例项目只提供一个确定性折扣计算失败。集成测试复制示例到临时 workspace，通过现有 Agent loop 验证结构化分析、工具顺序、安全读取、分析型 final answer、失败 trace 与空 memory；不修改生产 patch 逻辑。

**Tech Stack:** Python 3.11、pytest、MiniCode Agent Runtime、JSONL trace、SQLite。

## Global Constraints

- 不新增 patch recipe 或生产依赖。
- 不修改权限、安全、memory、FailureReport schema 或成功门禁。
- 示例必须离线、确定性、可独立运行。
- 测试只修改示例的临时副本。
- 完成后运行 `python -m pytest -q`。

---

### Task 1: 用失败测试定义第二 demo 行为

**Files:**
- Modify: `tests/test_fix_pytest_demo.py`

**Interfaces:**
- Consumes: `Agent.create(workspace).run("fix failing pytest", approved=True)`
- Produces: 第二 demo 初始失败、候选定位、无 patch、失败 memory 和 trace 的回归约束

- [ ] **Step 1: 写引用新 demo 的失败测试**

增加 `BUGGY_DISCOUNT_PROJECT` 常量，并新增测试：复制目录、运行初始 pytest、运行 Agent，断言 FailureReport 为 `tests/test_discount.py`、工具依次读取测试与 `pricing/discount.py`、final answer 为 analysis-only、无 `apply_patch`、源码未变化、memory 为空、trace 有 `pytest_failure_analyzed`。

- [ ] **Step 2: 运行聚焦测试确认 RED**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_discount_demo_locates_source_without_generating_patch`

Expected: FAIL，原因是 `examples/buggy_discount_project` 尚不存在。

### Task 2: 新增最小持久化 demo

**Files:**
- Create: `examples/buggy_discount_project/README.md`
- Create: `examples/buggy_discount_project/pyproject.toml`
- Create: `examples/buggy_discount_project/pricing/__init__.py`
- Create: `examples/buggy_discount_project/pricing/discount.py`
- Create: `examples/buggy_discount_project/tests/test_discount.py`

**Interfaces:**
- Produces: `discount_price(price: float, discount_rate: float) -> float`

- [ ] **Step 1: 创建确定性失败实现与测试**

实现使用错误的加法计算折扣价；测试期望 `discount_price(100.0, 0.2) == 80.0`，使实际结果稳定为 `120.0`，pytest 输出 `AssertionError`。

- [ ] **Step 2: 运行示例 pytest**

Run: `python -m pytest -q`

Workdir: `examples/buggy_discount_project`

Expected: FAIL，包含 `test_discount_price_applies_rate` 和 `assert 120.0 == 80.0`。

- [ ] **Step 3: 运行聚焦集成测试确认 GREEN**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_discount_demo_locates_source_without_generating_patch`

Expected: PASS。

### Task 3: 同步文档并完整验证

**Files:**
- Modify: `README.md`
- Modify: `docs/audit/PYTEST_REPAIR_STRATEGY.md`

**Interfaces:**
- Produces: 第二 demo 的运行说明与准确能力边界

- [ ] **Step 1: 更新 README**

增加 analysis-only demo 路径、初始失败命令、MiniCode 运行方式和“不生成 patch”说明。

- [ ] **Step 2: 更新 repair strategy**

将第二 buggy demo 标记完成；明确第二 patch recipe 仍未实现。

- [ ] **Step 3: 运行最终验证**

Run: `python -m pytest -q && python -m compileall -q minicode tests examples/buggy_discount_project && git diff --check`

Expected: 全部测试通过，compileall 与 whitespace check exit code 0。
