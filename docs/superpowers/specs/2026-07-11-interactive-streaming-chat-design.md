# Interactive Streaming Chat 设计

日期：2026-07-11

## 目标

为 MiniCode 增加 Claude Code 风格的终端入口：用户在工作区直接执行
`minicode` 后进入连续交互会话，Kimi 最终回答使用真实 SSE 流式输出，工具进度、
安全审查、Trace 和 Memory 仍由现有 Runtime 管理。

本轮同时修正零分 Skill 路由：没有正分匹配时返回 `selected_skill=None`，不创建
协作执行阶段、不向模型暴露可调用工具，也不写 procedural memory。普通问候和
Runtime 元信息查询进入无工具的直接回答路径，不再错误选择 `code_review (0.0)`。

## 已确认事实

- 当前 Typer CLI 必须通过 `minicode run "..."` 启动 Agent；`minicode` 无子命令只显示帮助；
- `Agent.run()` 每次处理一个独立任务，没有交互会话历史或逐次权限确认回调；
- `KimiAdapter` 固定发送 `stream: false`，`BaseLLM` 和 `FallbackLLM` 没有文本增量接口；
- Skill Router 在无召回结果时把所有 Skill 作为零分候选，并按名称选择
  `code_review`；
- Agent 无论当前协作阶段是什么，都把全部 Tool spec 发送给 Kimi，导致模型可能请求
  当前阶段禁止的工具；
- 用户确认交互式写操作采用逐次确认，不使用会话级全量自动批准；
- 用户确认没有匹配 Skill 时不选择或调用 Skill/Tool。

## 方案选择

### 方案 A：扩展现有 Runtime，增加交互会话、事件回调和 SSE Adapter

交互 CLI 仍调用 `Agent.run()`；Agent、LLM、权限系统通过小型回调接口输出文本增量、
工具进度和审批请求。所有行为继续经过 Skill Router、Collaboration、Permission、Trace
和 Memory。采用此方案。

### 方案 B：新增一个只连接 Kimi 的独立聊天循环

实现简单，但会绕过 Skill 路由、工具权限、Trace、Memory 和测试验证，形成第二套运行时。
这与 MiniCode 的 Runtime 原型定位冲突，不采用。

### 方案 C：等待完整响应后逐字打印

无需修改 Provider，但只是视觉上的伪流式，无法降低首 token 延迟，也不能真实验证 SSE
解析和流式 ToolCall 聚合。不采用。

## CLI 交互设计

直接运行：

```bash
cd /path/to/workspace
minicode
```

启动时显示精简信息：项目名、workspace、provider/model，以及 `/help`、`/clear`、
`/exit` 提示。随后显示输入提示符：

```text
MiniCode · MiniCode · kimi-for-coding
Workspace: /Users/sunliang/Documents/Playground/MiniCode
Type /help for commands, /exit to quit.

> 帮我总结项目架构
```

本地会话命令：

- `/help`：显示交互命令和现有 Runtime slash commands；
- `/clear`：清空当前进程内的短期对话历史，不删除 SQLite Memory；
- `/exit`、`/quit`：正常结束；
- Ctrl-D：等价于 `/exit`；
- Ctrl-C：取消当前输入或当前轮，回到提示符；连续空输入不创建 Agent run。

交互循环保持单线程、单轮同步执行。运行中键入的新文本由终端排队，不会修改正在执行的
任务；用户必须用 Ctrl-C 取消后再重新输入。可选加载标准库 `readline` 支持行编辑与历史，
残留 ANSI/控制字符在进入 Router、Trace 和 Conversation History 前清理。

Workspace 在会话创建时固定。自然语言提到 sibling project 不会触发父目录扫描或隐式切换；
应退出后在目标目录重启，或显式使用 `minicode --workspace <path>`。

已有 `/summary`、`/review`、`/docs`、`/fix-pytest`、`/safe-shell` 继续交给
RuntimeSession 的 SlashCommandRegistry 解析。已有 `minicode run`、`skills`、`memory`、
`artifacts`、`commands`、`llm` 子命令保持兼容；本轮不把 one-shot `run` 改成默认流式输出。

## 会话历史

交互进程持有一个 `ConversationSession`，保存有序的 user/assistant 文本消息。历史仅用于
当前进程的短期上下文，不直接写入 SQLite Memory。每轮仍产生完整 Agent run 和 Trace；
只有命中 Skill、成功完成且满足原有 Memory 门禁的任务，才允许提取 procedural memory。

为防止上下文无限增长，历史按最新消息优先限制在 12 条、总计 12,000 字符。超出预算时
从最旧的完整消息开始删除，不截断最新用户输入。`/clear` 立即清空该结构。

无 Skill 的普通对话不写长期 Memory，避免 `hello` 等内容污染后续关键词召回。

## 零匹配 Skill 与元信息回答

Skill Router 仅在最高分大于 `0.0` 时选择 Skill。没有候选或最高分为零时：

```text
selected_skill: none
collaboration tasks: 0
available callable tools: []
```

无 Skill 路径仍调用 Kimi 生成普通回答，但 LLM 请求中不包含 OpenAI function tools，
因此无法发起 ToolCall。RuleBased fallback 不执行仓库扫描；它返回明确的无工具回答或
能力边界说明。

Runtime context 增加两个严格区分的只读目录：

- `Available skills`：来自 `SkillRegistry.list_skills()` 的名称、描述、权限和边界；
- `Available tools`：来自 `ToolRegistry.tool_specs()` 的名称、描述和安全 metadata。

这两个目录是模型上下文数据，不代表工具被授权调用。对于“列出所有 Skill/Tool”这类
元信息问题，Kimi 可直接根据目录回答，无需扫描源码、调用 shell 或选择一个零分 Skill。
System prompt 明确禁止把 Skill 和 Tool 当作同一概念。

## Skill 命中后的 Tool 可见性

命中 Skill 后，Agent 不再把完整 Tool Registry 直接发送给 Kimi。每一步只发送当前
Collaboration stage 允许的 Tool spec；阶段成功推进后再更新下一步可见列表。

CollaborationCoordinator 仍是最终的顺序门禁，PermissionBroker 仍是最终的风险门禁。
模型侧过滤只减少无效请求，不能替代执行前审查。未知 Tool、越序 Tool 和未通过 schema
校验的参数继续 fail closed。

## 真实流式协议

`BaseLLM.next_response()` 增加可选的文本增量回调；不传回调时维持当前同步行为。
交互 CLI 传入回调，`KimiAdapter` 使用 `stream: true` 并解析 OpenAI-compatible SSE：

1. 忽略空行，解析 `data:` JSON，遇到 `[DONE]` 结束；
2. `content` delta 立即作为公开文本输出；若后续出现 ToolCall，该文本是公开操作前言，
   不是 final answer，也不写入 `LLMResponse` 或 Trace；
3. 纯文本响应在 Adapter 内聚合完整内容，用于 `LLMResponse`、Trace 和 Memory；
4. ToolCall 按 index 聚合 function name 和 arguments JSON；`reasoning_content` 始终忽略；
5. 只允许 `PREAMBLE -> TOOL -> DONE`：ToolCall 后继续输出文本、并行/畸形 ToolCall、
   参数 JSON 不完整、未知 Tool 或连接中断均 fail closed，不得执行半个 ToolCall；
6. FallbackLLM 在流开始前失败时可切换 RuleBasedLLM；已经向终端输出文本后发生错误时，
   不拼接另一个 provider 的回答，而是结束当前轮并显示脱敏错误，避免混合来源。

pytest 使用注入的 SSE transport/字节流，不访问真实网络。API Key 不进入事件、Trace、
异常或终端输出。

## Agent 事件与终端输出

Agent 增加 provider-neutral 的运行事件回调，仅传递可公开信息：

- `text_delta`：可公开的最终回答或 ToolCall 前言文本片段；
- `tool_started`：Tool 名称和脱敏后的参数摘要；
- `tool_finished`：成功/失败和压缩后的单行摘要；
- `approval_requested`：风险级别、Tool 名称、原因和安全参数摘要；
- `run_finished`：success、failure_reason 和 Trace 路径。

交互 CLI 不显示模型 thought 或 chain-of-thought。最终回答已经通过 `text_delta` 输出时不再
重复打印；非流式 fallback 或 RuleBased 结果只打印一次。

## 逐次权限确认

权限顺序固定为：

```text
Collaboration stage
-> RiskClassifier / SecurityPolicy 预审
-> 仅对“可批准”的操作询问用户
-> PermissionBroker 最终复审
-> ToolRegistry.execute
```

示例：

```text
Tool apply_patch wants to modify minicode/cli.py
Risk: WORKSPACE_WRITE
Reason: workspace write requires explicit approval
Approve this action? [y/N]
```

- 默认答案为否；
- 每次 ToolCall 单独询问，批准不传播到下一次调用；
- 绝对禁止的命令、敏感路径越界和 schema 错误直接拒绝，不出现可绕过的确认；
- 用户拒绝会生成失败 ToolResult 和 permission event，Agent 可解释拒绝，但不能改用绕过工具；
- one-shot `minicode run --yes` 为兼容已有自动化继续保留，交互模式不提供全会话 `--yes`。

## 错误处理

- Kimi 配置错误：启动交互模式时显示脱敏错误并退出，除非配置允许 RuleBased fallback；
- 网络错误发生在首个 token 前：按现有重试和 fallback 策略处理；
- 网络错误发生在已输出 token 后：当前轮失败，不混合 fallback 文本；
- Tool 被拒绝：显示一行拒绝原因，Trace 标记失败；
- Ctrl-C：不写成功 Memory；已开始的 Tool subprocess 按现有超时/终止能力处理；
- 未捕获异常：恢复终端换行，输出脱敏错误和 Trace 路径，不打印 API Key。

## 测试策略

严格测试先行，覆盖：

1. Router 零分返回 `selected_skill=None`，正分 Skill 行为不回归；
2. 无 Skill 时 Collaboration plan 为空、传给 LLM 的 tools 为空、没有 ToolCall 和
   procedural memory；
3. 元信息上下文准确区分五个内置 Skill 与七个 Tool；
4. Typer 无子命令进入交互模式，空输入、`/help`、`/clear`、`/exit`、Ctrl-D 正常；
5. 对话历史跨轮可见并按 12 条/12,000 字符截断；
6. SSE 文本分片实时回调并聚合为完整 final answer；
7. SSE ToolCall name/arguments 分片正确聚合，混合响应和坏 JSON fail closed；
8. 流开始前 fallback 与流开始后失败不混合 provider；
9. 当前 Collaboration stage 之外的 Tool 不发送给模型；
10. workspace write 逐次批准和拒绝，禁止操作不能通过确认绕过；
11. `minicode run`、Skill CLI、Kimi smoke、pytest repair demo 继续通过；
12. 每轮修改后运行聚焦测试，最终运行 `python -m pytest -q`。

## 文档同步

README 增加交互模式、流式输出、短期对话历史、逐次审批和无 Skill 直接回答示例；
技术手册说明 SSE、事件回调、零匹配门禁和与长期 Memory 的区别。不得宣称 MiniCode 是
Claude Code 平替，只能描述为学习其核心 Runtime 模式的本地原型。

## 非目标

- 不实现多 Agent、并行 ToolCall 或后台任务；
- 不增加 OpenAI/Claude/Ollama provider；
- 不引入 prompt-toolkit、Rich、OpenAI SDK 或其他新依赖；
- 不持久化完整聊天记录，不实现会话恢复；
- 不实现 token usage/cost 面板、终端全屏 UI 或自动补全；
- 不改变 pytest repair 的 patch recipe；
- 不引入向量数据库；
- 不宣称与 Claude Code 功能或安全能力等价。

## 验收标准

- 在 MiniCode workspace 执行 `minicode` 可连续对话并优雅退出；
- Kimi 最终回答有真实 SSE 增量，完整文本仍进入 Trace；
- 写操作和可审批危险命令逐次确认，拒绝后无副作用；
- `hello`、普通问答和 Skill/Tool 列表查询显示 `selected_skill=None` 且不调用 Tool；
- `/summary`、`/review`、`/fix-pytest` 等正分任务仍命中正确 Skill；
- 模型只看到当前阶段允许的 Tool；
- 无 Skill 对话不写 procedural memory，失败任务继续只写 Trace；
- `python -m pytest -q` 全部通过；
- README 与技术文档同步更新。
