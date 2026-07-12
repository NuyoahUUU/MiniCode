# Claude Code 架构文章整理：MiniCode 后续开发参考

来源文章：https://www.codefather.cn/post/2039551862717313025

> 说明：本文只整理公开文章中的架构观点，用于 MiniCode 的工程设计参考；不复制、复刻或依赖任何泄露源码。MiniCode 仍定位为本地、离线优先、实习生级 Coding Agent Runtime 原型。

## 1. 文章中的核心架构

文章把 Claude Code 类 Coding Agent 拆成 6 层：

1. CLI / 交互层
2. Agent Query Loop
3. Tool System / MCP 扩展
4. Memory System
5. Context Compression
6. Permission & Security

MiniCode 当前已经有这些层的雏形：

| 架构层 | MiniCode 当前模块 |
| --- | --- |
| CLI / 交互层 | `minicode/cli.py` |
| Runtime Session | `minicode/runtime/session.py` |
| Agent Query Loop | `minicode/agent/loop.py` |
| Tool System | `minicode/tools/` |
| Skill Router | `minicode/skills/` |
| Memory System | `minicode/memory/` |
| Context Compression | `minicode/context/` |
| Permission & Security | `minicode/security/`, `minicode/runtime/permissions.py` |
| Trace | `minicode/trace/` |
| Repair Analysis | `minicode/repair/pytest_analyzer.py` |

## 2. 对 MiniCode 最有价值的 11 个设计点

### 2.1 Query Loop 不需要复杂框架

文章强调核心 Agent 循环本质是朴素的 ReAct Loop：

```text
压缩上下文 -> 调模型 -> 解析工具调用 -> 执行工具 -> 追加观察 -> 继续循环
```

MiniCode 当前方向是对的：`Agent.run()` 保持简单循环，不引入复杂 Agent 框架。

后续优化：

- 把 loop 内的状态判断继续收紧，如 `max_steps`、关键验证、权限拒绝。
- 增加 `RunState` 或 `LoopState`，避免 `Agent.run()` 越来越长。
- 让失败原因结构化：`max_steps_exhausted`、`critical_verification_missing`、`critical_verification_failed`、`permission_denied`。

### 2.2 Tool Registry：渐进式发现与 fail-closed

文章在基础 Tool Registry 中列出 `SkillTool`，并描述了可选的
`ToolSearchTool`：当 MCP 工具很多时，先给模型“工具名 + 一行简介”的紧凑目录，模型
选择后再按需取得完整定义。这里能确认的是渐进式能力发现，不是 Skill Tree、Embedding
Top-K 或独立的向量 Skill Router。

MiniCode 已按这个方向实现一个小型 Skill 版本：Registry 保持扁平，首个 Kimi
control-plane 请求只接收 `name + scenario(intent) + permission`。合法选择后才把一个完整
`SkillDefinition` 注入执行 Context；明确 `null` 继续普通对话；只有 Kimi/协议不可用或
离线模式才调用原有词法 recall/rerank。选择请求非流式、不携带 Runtime Tool schemas，
不会进入 Tool Registry、Collaboration 或 Permission 链。

需要准确区分文章与 MiniCode 自己的增强：文章没有披露 `when_not_to_use` 字段、Skill
Tree 或 Embedding 路由；MiniCode 的三态选择协议和词法 fallback 是本项目为了可测试、
离线可用而做的工程设计。

文章还提到工具默认不是只读、默认不能并发，安全相关能力必须显式声明。

MiniCode 已实现 fail-closed `ToolMetadata`：

```text
ToolMetadata
- risk_profile
- is_read_only
- is_concurrency_safe
- is_destructive
- permission_level
- approval_required
- risk_notes
```

当前实现原则：

- BaseTool 默认 `BLOCKED` / `DANGEROUS`，已注册但未声明 metadata 的工具也拒绝。
- 7 个内置工具显式声明 workspace read、test command、shell command 或 patch profile。
- RiskClassifier 按 profile 集中分派，不再维护工具名 allow-list。
- shell command 与 patch 继续根据具体输入动态升级或降级风险。
- 入参解析失败时，不执行工具。
- 模型选择 Skill 只确定候选工作流，真正可调用工具仍是
  `Skill tools ∩ registered tools ∩ collaboration stage`，之后还要经过
  PermissionBroker、RiskClassifier、SecurityPolicy 和 Registry 二次复核。

`is_concurrency_safe` 当前只作为事实声明；MiniCode 仍然每轮执行一个工具，尚未实现
批处理或并发 orchestration。

### 2.3 读写分离的工具执行

文章提到连续只读工具可以并发，写工具必须串行，并且上下文修改要等一批工具完成后按顺序应用。

MiniCode 当前每轮只执行一个工具，还没有批处理。

短期不必做真并发，但可以先做结构准备：

```text
ToolOrchestrator
- partition tool calls into read-only batches and write batches
- execute read-only batch safely
- serialize workspace writes
- record batch trace
```

适合后续做：

- 并发 `read_file`
- 并发 `grep_code`
- 串行 `apply_patch`
- 串行 `run_command`

### 2.4 System Prompt 静态/动态分界

文章提到系统提示词被切成静态部分和动态部分，以便缓存静态前缀。

MiniCode 当前已经有 Kimi Code Adapter 使用的 system/user prompt，但尚未把 prompt 拆成可缓存的
静态/动态 section；`ContextBuilder` 仍输出一个动态字符串。

建议新增：

```text
PromptSections
- static_policy
- static_tool_summary
- dynamic_workspace_state
- dynamic_project_instructions
- dynamic_memory
- dynamic_observations
```

价值：

- 后续接 OpenAI / Claude / Ollama 时更容易做 prompt cache。
- 项目指令、git 状态、memory、tool observation 不会污染静态提示词。
- 面试时能讲清楚“上下文治理”不是简单字符串拼接。

### 2.5 Agentic Search 优先于重型 RAG

文章提到 Claude Code 对记忆和历史对话使用 grep，而不是一开始就上向量数据库。

MiniCode 当前选择 SQLite + keyword search 是合理的。

建议继续坚持：

- 短期不引入向量数据库。
- 让 Agent 自己决定 grep 什么。
- 代码事实实时读源码，不长期写入 memory。
- Memory 只记录偏好、流程、坑点、验证方式。

当前状态：`MemoryExtractor` 已改为只从结构化 AgentStep 提取有序工具流程、
FailureReport 错误类型和验证命令；不再复制 task、final answer、自由文本错误行、
源码路径、行号、diff 或代码片段。失败任务仍只写 trace。

### 2.6 三层记忆架构

文章总结的记忆温度分层很适合 MiniCode：

| 记忆层 | 含义 | MiniCode 可落地方式 |
| --- | --- | --- |
| 热数据 | 每次常驻加载的索引 | `.minicode/memory/MEMORY.md` |
| 温数据 | 按需召回的经验文件 | SQLite memories + markdown mirror |
| 冷数据 | 历史 trace / transcript | `.minicode/traces/*.jsonl` + grep |

建议新增热索引：

```text
.minicode/memory/MEMORY.md
- 最多 200 行
- 最多 25KB
- 每条只放 title / tags / pointer
- 超限时追加 WARNING
```

重要边界：

- 不把“某函数在第几行”写入长期 memory。
- 代码事实必须从当前源码读取。
- memory 记录“修复流程、踩坑、用户偏好、验证命令”。
- MiniCode 当前仍是 SQLite keyword memory，没有实现上表中的 MEMORY.md 热索引或
  Markdown 温数据层。

### 2.7 多级上下文压缩

文章提到五级压缩：轻裁剪、工具结果外置、对话折叠、自动压缩、应急压缩。

MiniCode 当前已实现两层压缩：单个大工具结果的 artifact offload，以及多轮累计
上下文的 budgeting。后者优先保留核心运行字段和最新 observation，并把 included / dropped
step indexes、最终字符数与 truncated 状态写入 trace。它修复了简单头部截断会丢失
最新工具结果的问题。

当前仍未实现对话摘要折叠、自动压缩、API 超长后的 reactive compact 或压缩失败
断路器，因此不能宣称完整五级压缩。

建议演进为：

```text
Level 1: Snip
- 旧工具结果只保留工具名、状态、artifact_id

Level 2: Artifact Offload
- 大文件、大日志、大 grep 输出写入 .minicode/artifacts/

Level 3: Summary Collapse
- 对中间步骤生成结构化摘要

Level 4: Auto Compact
- context 超过阈值时自动压缩

Level 5: Reactive Compact
- 模型或本地限制报超长时触发兜底压缩
```

还应增加断路器：

```text
MAX_COMPACT_FAILURES = 3
```

连续压缩失败后停止重试，避免死循环。

### 2.8 权限结果取最严格

文章提到权限判断来自多层：运行模式、hooks、自定义规则、模型分类器、命令安全检查、配置规则，并取最严格结果。

MiniCode 当前有 `RiskClassifier` + `SecurityPolicy` + `PermissionBroker`。

建议改造成 risk lattice：

```text
READ_ONLY < COMMAND_SAFE < WORKSPACE_WRITE < DANGEROUS
```

多来源判断时取最高风险：

```text
final_risk = max(policy_risk, hook_risk, command_risk, classifier_risk)
```

短期要补的安全用例：

- Unicode whitespace 混淆
- zsh 特殊危险命令
- 引号/注释错位
- 换行注入
- shell alias / function 绕过

### 2.9 Feature Flag 控制实验能力

文章提到很多实验功能通过 Feature Flag 控制。

MiniCode 可以增加一个轻量配置：

```json
{
  "features": {
    "tool_batching": false,
    "memory_entrypoint": false,
    "prompt_sections": false,
    "pytest_failure_analyzer": true
  }
}
```

来源：

```text
.minicode/config.json
```

作用：

- 新功能可以先隐藏在 flag 后面。
- demo 路径保持稳定。
- 面试时能讲灰度、回滚和实验能力。

### 2.10 Coordinator Mode 只做中心化计划

文章提到多 Agent 协作可以分为 Research、Synthesis、Implementation、Verification。

MiniCode 当前 `CollaborationCoordinator` 已从静态计划升级为中心化执行约束，但仍不
是真多 Agent：

建议继续保持边界：

```text
Main Agent owns control.
Sub tasks are plans, not independent executors.
Each tool call is checked against the current/next allowed stage.
All writes still require PermissionBroker.
```

`fix_pytest` 还会结构化评估初始失败、写前 preview、写 approval 和最终复测四个
gate，并把 stage decision 与 gate result 写入 trace。阶段拒绝发生在
PermissionBroker 之前，被拒调用不会执行。

未来如要增强为：

```text
research -> synthesis -> implementation -> verification
```

仍应保持当前边界：短期不做并行 worker，不做 mailbox。

### 2.11 启动性能和交互体验

文章提到启动速度、动态加载、早期输入捕获、预连接等细节。

MiniCode 目前是 Python CLI，没必要优先做这些。

可做的小优化：

- `minicode --version` 快速返回，不初始化 RuntimeSession。
- `skills list` 不创建 trace。
- `commands list` 不读取 workspace。

## 3. MiniCode 后续开发路线

### P0：保持正确性

已完成：

- `max_steps` 耗尽不再 success。
- `fix_pytest` 缺少最终验证不再 success。
- 最终 `run_tests` 失败不再 success。
- 失败任务只写 trace，不写长期 memory。
- `PytestFailureAnalyzer` 第一版已完成。

继续做：

1. 将 `PytestFailureAnalyzer` 接入 `RuleBasedLLM._next_fix_pytest_response`
2. 基于 `FailureReport.file_path` 选择候选测试文件
3. 基于测试 import / grep 选择候选源码文件
4. 找不到候选源码时只输出分析报告，不生成 patch

### P1：补 Runtime 工程骨架

1. `ToolMetadata` + fail-closed 默认值
2. `ToolOrchestrator` 读写分离批处理结构
3. `PromptSections` 静态/动态上下文边界
4. `.minicode/memory/MEMORY.md` 热索引
5. 权限 risk lattice
6. `.minicode/config.json` Feature Flags

### P2：增强演示说服力

1. 增加第二个 buggy demo，证明不是只修 `average()`
2. 增加 context compression ladder
3. 增加 compact failure circuit breaker
4. 增加 trace replay / inspect 命令
5. 增加 package install smoke test 或 CI

## 4. 推荐下一步任务

下一步建议只做一件事：

```text
把 PytestFailureAnalyzer 接入 fix_pytest Skill 的前半段：
run_tests -> FailureAnalyzer -> list_files -> read candidate test file -> grep candidate source
```

不要立刻改 patch 生成。这样能先把“失败理解”和“补丁生成”解耦，避免继续加深硬编码。

## 5. 简历和面试表述边界

可以写：

- 参考 Claude Code 类 Coding Agent 的公开架构分析，完善 MiniCode 的 Runtime 分层。
- 设计 Query Loop、ToolUse、Skill Router、Memory、Context Compression、Permission Broker 等模块。
- 使用 keyword/grep-based memory 与 artifact-based compression，避免过早引入向量数据库。
- 从 pytest 修复 demo 中抽象 FailureAnalyzer，为通用 repair planner 做准备。

不要写：

- 复刻 Claude Code。
- 使用或依赖泄露源码。
- 已实现生产级多 Agent。
- 已实现通用自动修复任意 pytest 失败。
- 已接入真实 Claude/OpenAI/Ollama 模型；当前只接入 Kimi Code。
