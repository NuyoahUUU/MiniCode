# Memory Hygiene 设计

日期：2026-07-10

## 目标

收紧成功任务的 procedural memory：只保存可复用的执行流程、结构化失败类型和
验证命令，不复制 final answer、diff、源码路径、行号或源码片段，避免长期记忆与
当前代码事实不一致。

## 内容格式

成功 memory 使用固定结构：

```text
Task type: <selected skill>
Procedure: <ordered unique tool sequence>
Failure signals: <FailureReport.error_type values or none observed>
Outcome: completed successfully with required verification
Verification commands: <run_tests/run_command commands or none observed>
```

标题改为 `<task_type>: successful workflow`。tags 保留 task type、工具名和简短
任务 token，以维持关键词召回；content 不保存原始 task 或 final answer。

## 提取规则

- Procedure 来自实际 AgentStep tool call 顺序，按首次出现去重；
- Failure signals 优先读取 `run_tests.data.failure_reports[].error_type`；
- Verification commands 同时识别 `run_tests.data.command` 和测试/成功的
  `run_command`；
- 不从自由文本错误日志或 final answer 中复制行内容；
- 只有 Agent 成功且 persist_memory=True 时调用 extractor，现有写入门禁不变。

## 测试

- 构造含路径、行号、diff 和源码文本的 final answer，断言 memory content 不包含；
- 断言工具流程、AssertionError 和 `python -m pytest -q` 被保留；
- 保持成功写入、相似任务召回、失败不写入和 `--no-memory` 行为通过。

## 非目标

- 不实现 Markdown 三层 memory；
- 不引入向量数据库或模型摘要；
- 不迁移已有 SQLite memory；
- 不存储代码事实或声称自愈 memory。
