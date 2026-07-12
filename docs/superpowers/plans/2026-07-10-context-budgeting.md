# Context Budgeting Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 ContextBuilder 总长度截断会丢失最新 observation 的问题，并将预算决策记录到 trace。

**Architecture:** ContextBuilder 新增兼容的 metadata 构建接口，在保留核心运行信息后，从最新到最旧选择 observation，再按时间顺序输出。Agent loop 消费构建结果并记录 included/dropped step indexes、truncated 和 context chars。

**Tech Stack:** Python 3.11、Pydantic 2、pytest、JSONL trace。

## Global Constraints

- 保留 `ContextBuilder.build() -> str` 兼容行为。
- 不修改 ArtifactStore 或 ToolResult schema。
- 不引入 tokenizer、模型 API 或新依赖。
- 最终 context 不超过 `max_chars`。
- 完成后运行 `python -m pytest -q`。

---

### Task 1: 用测试锁定最新 observation 优先规则

**Files:**
- Create: `tests/test_context_builder.py`
- Modify: `minicode/context/builder.py`

**Interfaces:**
- Produces: `ContextBuildResult(content, included_step_indexes, dropped_step_indexes, truncated)`
- Produces: `ContextBuilder.build_with_metadata(...) -> ContextBuildResult`

- [ ] **Step 1: 写失败单测**

构造两个带明显 OLD/NEW 标识的 AgentStep 和小预算，断言核心标签与 NEW 存在、OLD 被丢弃、metadata 为 included `[2]`/dropped `[1]`、存在 compact notice、长度不超预算；另断言 `build()` 仍返回字符串。

- [ ] **Step 2: 运行单测确认 RED**

Run: `python -m pytest -q tests/test_context_builder.py`

Expected: FAIL，因为 `ContextBuildResult` 和 `build_with_metadata` 尚不存在。

- [ ] **Step 3: 实现 section 与 observation 预算**

新增 Pydantic result model；抽取 core/support/observation 格式化辅助函数；从新到旧选择 observation，恢复时间顺序；最新单条超预算时保留尾部；生成 compact notice 和 metadata；让 `build()` 委托新接口。

- [ ] **Step 4: 运行单测确认 GREEN**

Run: `python -m pytest -q tests/test_context_builder.py`

Expected: PASS。

### Task 2: 将预算 metadata 写入 Agent trace

**Files:**
- Modify: `tests/test_agent.py`
- Modify: `minicode/agent/loop.py`

**Interfaces:**
- Consumes: `ContextBuilder.build_with_metadata()`
- Produces: `context_built` payload 的 `included_step_indexes`、`dropped_step_indexes`、`truncated`、`context_chars`

- [ ] **Step 1: 写失败集成断言**

在 repo summary agent 测试中读取 `context_built` 事件，断言每个事件都有四个预算字段，且 `context_chars <= context_builder.max_chars`。

- [ ] **Step 2: 运行聚焦测试确认 RED**

Run: `python -m pytest -q tests/test_agent.py::test_agent_summarize_repo_creates_trace_and_db`

Expected: FAIL，因为 trace 尚无预算 metadata。

- [ ] **Step 3: 改造 Agent loop**

调用 `build_with_metadata()`，把 `.content` 传给 LLM，并将 metadata 写入既有 `context_built` 事件；不记录正文。

- [ ] **Step 4: 运行聚焦测试确认 GREEN**

Run: `python -m pytest -q tests/test_agent.py::test_agent_summarize_repo_creates_trace_and_db`

Expected: PASS。

### Task 3: 同步架构与简历证据

**Files:**
- Modify: `README.md`
- Modify: `docs/design.md`
- Modify: `docs/resume.md`
- Modify: `docs/claude_code_architecture_notes.md`

**Interfaces:**
- Produces: 准确区分 artifact offload 与 multi-turn context budgeting 的文档证据

- [ ] **Step 1: 更新文档**

记录最新 observation 优先、context compact notice、trace metadata；简历 bullet 使用“Artifact 外置 + 多轮预算裁剪”，不宣称完整五级压缩或 Prompt Cache。

- [ ] **Step 2: 最终验证**

Run: `PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider && git diff --check`

Expected: 全部测试通过、无 whitespace error、无新缓存。
