# Context Budgeting 设计

日期：2026-07-10

## 目标

修复 `ContextBuilder` 在总长度超限时直接执行 `context[:max_chars]`、从而可能
丢失最新工具 observation 的架构错误。新增可审计的上下文预算结果，为简历中的
“Artifact-based Context Compression”提供多轮上下文治理证据。

## 架构边界

Context Budgeting 与现有 Artifact Compression 分工如下：

- `ContextCompressor` 管理单个大工具结果，将原文外置到 artifact；
- `ContextBuilder` 管理多轮累计内容，在总预算内选择上下文 section；
- 不实现 tokenizer、真实模型 Prompt Cache、自动摘要或五级压缩状态机。

## 接口

新增 `ContextBuildResult`：

```python
class ContextBuildResult(BaseModel):
    content: str
    included_step_indexes: list[int]
    dropped_step_indexes: list[int]
    truncated: bool
```

`ContextBuilder.build_with_metadata(...) -> ContextBuildResult` 执行预算构建。
现有 `build(...) -> str` 保留，并返回 `build_with_metadata(...).content`，避免破坏
现有调用者和测试。

Agent loop 改用 `build_with_metadata()`，把 `content` 传给 LLM，并在
`context_built` trace payload 中记录 included/dropped indexes 与 truncated。

## Section 优先级

上下文按以下 section 构建：

1. 核心运行信息：Task、Workspace、Approved；
2. 项目指令；
3. retrieved memories；
4. collaboration plan；
5. observations。

核心运行信息具有最高优先级。项目指令、memory 和 collaboration 沿用现有单项
数量与字符限制。若非 observation section 已超过总预算，从末尾裁剪并添加
`[context section truncated]`，但不得删除 Task、Workspace 和 Approved 标签。

## Observation 预算

每个 observation 保持现有格式：

```text
[step] tool_name ok=<bool>
<tool result content>
```

选择规则：

1. 从最新 step 向最旧 step 尝试放入剩余预算；
2. 被选中的 observations 在最终文本中恢复为时间顺序；
3. 最新 observation 即使无法完整放入，也保留其尾部内容；
4. 其他无法放入的 observation 记录为 dropped；
5. 有 dropped step 时加入 `[context compacted] dropped observation steps: ...`；
6. 最终 `content` 长度不得超过 `max_chars`。

保留尾部是因为命令、pytest 和 traceback 的汇总状态通常位于输出末尾；单个原始
大结果仍应先经过 Artifact Compression。

## Trace

`context_built` 事件新增：

```json
{
  "included_step_indexes": [3, 4],
  "dropped_step_indexes": [1, 2],
  "truncated": true,
  "context_chars": 16000
}
```

这只记录预算决策，不重复存储上下文正文或敏感文件内容。

## 测试策略

严格测试先行：

1. 构造小 `max_chars` 和多个 AgentStep，证明旧实现丢失最新 observation；
2. 修正后断言核心信息和最新 observation 存在、旧 observation 被丢弃；
3. 断言最终长度不超过预算，metadata 与 compact notice 一致；
4. 断言 `build()` 兼容返回字符串；
5. 运行 Agent 并断言 `context_built` trace 包含预算 metadata；
6. 运行 `python -m pytest -q` 完整回归。

## 非目标

- 不改变 ToolResult 或 ArtifactStore schema；
- 不引入 token 估算依赖；
- 不实现 Claude Code 的完整五级压缩；
- 不接入真实 OpenAI、Claude 或 Ollama API；
- 不把 MiniCode 宣称为 Claude Code 平替。
