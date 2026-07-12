# PytestFailureAnalyzer Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `PytestFailureAnalyzer` 接入 `fix_pytest` 前半段，用结构化失败报告驱动测试文件读取和源码 grep，同时保留现有 demo patch recipe 与严格复测门禁。

**Architecture:** Agent loop 在失败的 `run_tests` 结果后生成 FailureReport、附加到 ToolResult data 并写独立 trace；`RuleBasedLLM` 只消费步骤中的结构化结果，依次选择测试文件和源码候选。候选定位失败时输出分析报告并停止 patch，现有关键验证与 memory 规则负责将任务标记为失败且不沉淀长期记忆。

**Tech Stack:** Python 3.11、Pydantic 2、Typer、pytest、JSONL trace、SQLite。

## Global Constraints

- 不大重构，只做小而完整的改动。
- 不接入真实 OpenAI、Claude 或 Ollama API。
- 不引入向量数据库或新依赖。
- 所有文件读取、grep、workspace write 和测试命令继续经过现有安全审查。
- 不改变现有 patch recipe 的 search/replace 内容。
- 失败任务只写 trace，不写长期 memory。
- 每轮实现完成后运行 `python -m pytest -q`。

---

### Task 1: 记录结构化 FailureReport 和分析 trace

**Files:**
- Modify: `tests/test_fix_pytest_demo.py`
- Modify: `minicode/agent/loop.py`

**Interfaces:**
- Consumes: `PytestFailureAnalyzer.analyze(output: str) -> list[FailureReport]`
- Produces: `ToolResult.data["failure_reports"]: list[dict[str, object]]` 与 `pytest_failure_analyzed` trace event

- [ ] **Step 1: 写失败测试**

在 demo 集成测试中找到首个 `run_tests` step，断言其 data 包含 test name、文件、行号和错误类型；同时断言 trace 中存在相同 reports 的 `pytest_failure_analyzed` 事件。

- [ ] **Step 2: 运行聚焦测试确认 RED**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_minicode_fix_pytest_demo_closes_loop`

Expected: FAIL，因为 `failure_reports` 和 `pytest_failure_analyzed` 尚不存在。

- [ ] **Step 3: 写最小实现**

在 `Agent.run()` 的工具执行与压缩之间，对失败的 `run_tests` 调用 Analyzer；将 `model_dump()` 列表合并到 result data，并记录：

```python
{
    "step": index,
    "tool_name": "run_tests",
    "reports": failure_reports,
}
```

只分析失败结果，Analyzer 不访问文件系统。

- [ ] **Step 4: 运行聚焦测试确认 GREEN**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_minicode_fix_pytest_demo_closes_loop`

Expected: PASS。

### Task 2: 用 FailureReport 驱动候选测试文件和源码定位

**Files:**
- Modify: `tests/test_fix_pytest_demo.py`
- Modify: `minicode/llm/fake.py`
- Modify: `minicode/skills/builtin.py`

**Interfaces:**
- Consumes: `AgentStep.tool_result.data["failure_reports"]`、`list_files.data["files"]`、`read_file.data["path"]`、`grep_code.data["matches"]`
- Produces: 工具序列 `run_tests -> list_files -> read_file(test) -> grep_code -> read_file(source)`

- [ ] **Step 1: 写失败测试**

在 demo 测试中提取 tool call，并断言首轮定位序列为：

```python
[
    ("run_tests", None),
    ("list_files", None),
    ("read_file", "tests/test_calculator.py"),
    ("grep_code", None),
    ("read_file", "buggy_math/calculator.py"),
]
```

同时断言第一个 `apply_patch` 出现在源码读取之后。

- [ ] **Step 2: 运行聚焦测试确认 RED**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_minicode_fix_pytest_demo_closes_loop`

Expected: FAIL，因为当前流程直接读取 `buggy_math/calculator.py`。

- [ ] **Step 3: 写最小决策辅助函数**

在 `RuleBasedLLM` 内添加私有静态辅助函数，分别完成：读取首个 failure report、验证测试路径存在于 list files、从测试内容与 assertion summary 提取函数标识符、从 grep matches 选首个非 tests Python 文件、生成分析报告。保持这些函数无文件系统访问。

- [ ] **Step 4: 改造 fix_pytest 决策顺序**

按结构化 data 决定下一调用：

1. 没有 `run_tests` 时运行测试；
2. 没有有效 reports 时输出分析报告；
3. 未 list 时 list；
4. 测试路径不存在时输出分析报告；
5. 未读取测试文件时读取该文件；
6. 未 grep 时搜索 `^(def|class)\\s+<identifier>\\b`；
7. grep 无源码候选时输出分析报告；
8. 未读取源码时读取候选源码；
9. 只有候选为当前 demo 源码时进入原 patch recipe。

- [ ] **Step 5: 补 skill 工具声明**

将 `grep_code` 加入 `fix_pytest` 的 `tools` 列表，不修改 permission 或 boundary。

- [ ] **Step 6: 运行聚焦测试确认 GREEN**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_minicode_fix_pytest_demo_closes_loop`

Expected: PASS，demo 最终仍显示 `4 passed`。

### Task 3: 无源码候选时停止 patch 并保持失败语义

**Files:**
- Modify: `tests/test_fix_pytest_demo.py`
- Modify: `minicode/llm/fake.py`

**Interfaces:**
- Consumes: 空的 `grep_code.data["matches"]`
- Produces: FailureReport 分析型 final answer；零次 `apply_patch`；`AgentRun.success=False`

- [ ] **Step 1: 写失败集成测试**

创建临时 workspace，其中测试失败输出可被 Analyzer 解析，但测试只调用未在任何非测试源码中定义的 `unknown_behavior()`。运行 approved repair 后断言：

```python
assert not result.success
assert "failure_reports:" in result.final_answer
assert not any(step.tool_call.name == "apply_patch" for step in result.steps if step.tool_call)
assert result.written_memories == []
assert MemoryStore(sqlite_store).list_memory() == []
```

并断言 trace 有 `pytest_failure_analyzed`，步骤有 `grep_code`。

- [ ] **Step 2: 运行聚焦测试确认 RED**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_fix_pytest_without_source_candidate_only_reports_analysis`

Expected: FAIL，因为当前 planner 会继续固定 demo patch。

- [ ] **Step 3: 写最小停止逻辑和报告格式**

当 grep 无非测试源码候选时返回 final answer，至少包含：

```text
failure_reports: <serialized reports>
candidate_test_file: <path or none>
candidate_source_file: none
patch_status: not_generated
final_test_status: failed
```

不调用 patch 或 git diff。

- [ ] **Step 4: 运行聚焦测试确认 GREEN**

Run: `python -m pytest -q tests/test_fix_pytest_demo.py::test_fix_pytest_without_source_candidate_only_reports_analysis`

Expected: PASS。

### Task 4: 同步文档并完成验证

**Files:**
- Modify: `README.md`
- Modify: `docs/audit/PYTEST_REPAIR_STRATEGY.md`

**Interfaces:**
- Consumes: Tasks 1–3 的实际行为
- Produces: 与实现一致的流程、trace、失败边界和仍保留的 demo recipe 说明

- [ ] **Step 1: 更新 README**

将 Pytest Fix Demo 步骤改为 Analyzer、独立 trace、候选测试读取、源码 grep、现有 recipe、最终复测；明确找不到源码时不生成 patch，运行失败且不写 memory。

- [ ] **Step 2: 更新 repair strategy**

将接入 Analyzer 的计划标记为完成，记录 `pytest_failure_analyzed`、候选定位规则以及未做的 RepairPlanner/PatchStrategy 泛化。

- [ ] **Step 3: 运行全量测试**

Run: `python -m pytest -q`

Expected: 所有测试通过，exit code 0。

- [ ] **Step 4: 检查改动范围**

Run: `git diff --check && git status --short`

Expected: 无 whitespace error；只出现计划内源码、测试和文档文件，以及用户原有未跟踪文件。
