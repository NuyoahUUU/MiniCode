# MiniCode 面试作战手册

版本：2026-07-10

这不是一份只靠背诵的答案清单，而是一套“主张—机制—证据—边界”的回答方法。每个技术
亮点都必须能落到具体代码、测试或 demo；没有实现的能力要明确说没有实现。

## 1. 回答任何问题的四段式

1. **主张**：先用一句话说清你做了什么；
2. **机制**：解释数据如何流动、由哪些组件协作；
3. **证据**：给出类名、事件名、测试或 demo 结果；
4. **边界**：说明当前简化点以及下一步如何演进。

示例：

> 我实现的不是简单聊天 CLI，而是一个可审计的 Agent Query Loop。每轮由决策器返回
> ToolCall，Agent 先做 stage review，再交给 PermissionBroker 和 ToolRegistry，结果压缩后
> 进入下一轮上下文。`tests/test_fix_pytest_demo.py` 覆盖了成功、无验证、stage denial、
> 找不到源码和初始测试已通过等路径。Runtime 可选择真实 Kimi 或离线 RuleBasedLLM，
> 但无论哪个 provider，安全、工具和验证逻辑都留在 Runtime。

## 2. 30 秒项目介绍

> MiniCode 是我用 Python 实现的本地、离线优先 AI Coding Agent Runtime 原型。它不是
> Claude Code 平替，重点是复现 Coding Agent 的运行时闭环：任务先经过 Skill 路由和
> Memory 检索，再由 Query Loop 选择工具；每次工具调用都要经过阶段约束、风险分类和
> 权限审查；大输出会写入 Artifact 并压缩上下文；最终通过测试门禁决定是否成功，成功
> 经验才写入 SQLite Memory，全程记录 JSONL Trace。项目包含一个可重复的 pytest repair
> demo，可把 `1 failed, 3 passed` 修复为 `4 passed`。

## 3. 90 秒项目介绍

> 我做 MiniCode 的出发点是：真正的 Coding Agent 不只是“模型加几个函数”，而是一个
> 有状态、有权限、有验证、有记忆的 Runtime。
>
> 我把系统分成几层。`RuntimeSession` 是 Composition Root，装配配置、Skill、工具、
> SecurityPolicy、Context、Memory、Trace 和 Agent。Agent 运行的是一个 ReAct 风格的
> Query Loop：构建上下文，让决策器返回 ToolCall，先通过 Collaboration stage review，
> 再通过 PermissionBroker，最后由 ToolRegistry 做 Pydantic 参数校验并执行。工具结果不会
> 原样无限进入上下文，长结果会保存成 Artifact，ContextBuilder 还会在总预算内优先保留
> 系统约束、当前任务和最新观察。
>
> 最完整的场景是 `fix_pytest`。系统先运行测试，`PytestFailureAnalyzer` 把 pytest 文本解析成
> FailureReport，然后读取候选测试文件、定位源码、预览 patch、等待写权限审批、应用 patch、
> 查看 diff 并重新运行测试。成功不是模型自己宣布的，而是由 initial failure、preview before
> write、write approval、final tests passed 四个门禁共同决定。失败任务只写 trace，不写长期
> memory。
>
> 当前默认和 pytest demo 使用确定性 `RuleBasedLLM`，同时可选接入真实 Kimi Code。Kimi 的
> function ToolCall 会转换成同一个 ToolCall 协议；API 失败时可脱敏回退规则模型。真实模型也
> 不能绕过 stage、permission、schema 和 gate。

## 4. 三分钟项目讲稿

### 4.1 问题

我想验证的问题不是“能不能让模型写一段代码”，而是：

- 模型选择的动作如何受到控制？
- 输出太长时如何保留有效上下文？
- 写文件和危险命令如何审查？
- 如何防止模型在测试未通过时虚报成功？
- 一次运行如何追踪、复盘并形成可复用经验？

### 4.2 架构

入口是 Typer CLI。CLI 创建 `RuntimeSession`，Session 统一装配一次运行需要的服务。任务进入
Agent 后，先解析 Slash Command，再从 compact catalog 进行模型优先的 Skill discovery；只有
选中 Skill 才检索相关 Memory，并由 `CollaborationCoordinator` 生成阶段计划。

每一轮循环中，`ContextBuilder` 把项目指令、任务、compact catalog、active Skill 完整定义、
Memory、历史步骤和协作计划组装成预算受限的上下文；其他 Skill 不会展开完整定义。
配置的 `KimiAdapter`、`FallbackLLM` 或 `RuleBasedLLM` 根据上下文返回 ToolCall。ToolCall 不会直接执行，而是先过
阶段审查，再过 `PermissionBroker`；RiskClassifier 依赖工具声明的 `ToolMetadata` 选择风险策略，
未声明 metadata 的工具默认阻止。通过后，`ToolRegistry` 用 Pydantic 校验参数并执行工具。

长结果由 `ContextCompressor` 提取摘要和关键行，完整输出写入 ArtifactStore；Artifact 元数据
同时保存在 SQLite。结果作为 `AgentStep` 回到下一轮。所有关键节点写入 JSONL Trace。

### 4.3 pytest repair

`fix_pytest` 不是一上来就套 patch。第一次 `run_tests` 失败后，Analyzer 先解析失败测试名、文件、
行号、错误类型和断言摘要。系统据此列目录、读取候选测试文件、从 import 提取源码候选、grep
符号并读取源码。只有命中当前受支持的 calculator demo recipe 才预览 patch；第二个 discount
demo 能完成失败分析和源码定位，但明确不生成 patch，证明定位与 patch recipe 已经解耦。

写操作使用 `PATCH` 风险档案，必须获得审批。应用后还要运行 `git_diff` 和最终 `run_tests`。
四个 quality gates 必须全部满足，run 才标记 success。它们验证初始失败、写前 preview、写入审批
和最终 pytest。若一开始测试就是通过的、写入未审批或最终测试未通过，均返回失败并只保留 trace。

### 4.4 结果与取舍

项目目前有 313 条测试，覆盖工具、安全、Kimi 配置/Adapter/fallback、Skill Discovery/Packages/Resources、Context、Memory、Artifact、Runtime、协作阶段、
Analyzer 和端到端 repair。最重要的工程取舍是：

- 真实 Kimi 为可选 provider，同时保留 RuleBased offline fallback；
- 不做通用 AST 修复，只实现 bounded recipe，避免夸大；
- 不上向量库，先用可解释的关键词打分；
- 安全采用 fail-closed metadata 和 workspace policy，但明确不是 OS 级 sandbox；
- Memory 只沉淀成功的 procedure，不缓存易过期的代码事实。

## 5. 十分钟白板讲解顺序

在白板上只画六个方框：

```text
CLI -> RuntimeSession -> Agent Query Loop -> Review/Permission/Tools
                              |                       |
                              v                       v
                     Context/Artifact          Trace/SQLite Memory
```

按下面顺序讲：

1. **边界**：本地 Runtime 原型，可选真实 Kimi，但不是通用模型产品；
2. **Session**：把生命周期与 Agent 业务循环分开；
3. **Loop**：context → decision → tool call → review → execute → observation；
4. **控制面**：stage 管流程，permission 管风险，schema 管参数；
5. **数据面**：tool result、artifact、trace、memory 各自保存什么；
6. **成功语义**：quality gate，而不是 final answer 文本；
7. **案例**：pytest repair 的九个工具调用；
8. **取舍**：Kimi + deterministic fallback、关键词检索、bounded patch；
9. **证据**：313 tests、Kimi smoke/Agent trace 与 pytest demo；
10. **下一步**：usage/cost accounting、token budget、通用 patch proposal，但不削弱安全门禁。

## 6. 五条简历技术亮点逐条拆解

### 6.1 Runtime Session + Query Loop

**可以写：**

> 设计并实现本地 AI Coding Agent Runtime，以 RuntimeSession 统一装配 Skill、Tool、Context、
> Memory、Security 与 Trace 服务，通过 10-step Query Loop 驱动任务理解、工具调用和结果验证。

**必须讲清：**

- `RuntimeSession.create()` 是 Composition Root，不是简单数据类；
- Query Loop 的每轮状态保存为 `AgentStep`；
- 决策器只能返回 `tool_call` 或 `final_answer`；
- 默认最大步数是 10，CLI 和 Agent 共用 `DEFAULT_MAX_STEPS`；
- 达到上限、工具失败或 gate 未满足都不能算成功；
- LLM adapter 可以替换，但 Runtime 控制逻辑不应交给 provider。

**证据：** `minicode/runtime/session.py`、`minicode/agent/loop.py`、
`tests/test_agent.py`、`tests/test_runtime.py`。

**追问：为什么不用 LangChain？**

这个项目的目标是展示 Runtime 内核。如果直接依赖高层框架，ToolUse、上下文、权限、trace 和
success semantics 会被框架抽象遮住。这里不是否定框架，而是为了让关键机制可解释、可测试。

### 6.2 Progressive Skill Discovery

**可以写：**

> 构建渐进式 Skill Discovery：首轮只向 Kimi 暴露 name、触发场景和权限摘要，模型选择后再展开
> 单个完整 Skill；明确 no-match 保持普通对话，模型不可用或离线时使用确定性词法 fallback。

**必须讲清：**

- Skill 是任务级行为配置，不是 Python 函数，也不是独立 Agent；
- Registry 负责物化五个内置 Claude-style Skill 包，并兼容项目级 JSON/YAML；
- 每个包由必需的 `SKILL.md` 与可选 `scripts/references/assets` 组成；首轮只读
  frontmatter，命中后才加载 Markdown instructions 和资源路径清单；
- compact catalog 严格只有 `name/scenario/permission`，scenario 来自现有 intent；
- Kimi discovery 是非流式 control-plane 请求，不携带 Runtime Tool schemas；
- 合法 `null` 不触发词法补选；只有 selection unavailable 或离线才使用规则 recall/rerank；
- 词法 fallback 可解释、可重复，但模型路径能处理更多语义改写；
- 工具是否能执行仍由 Registry、stage 和 permission 决定，Skill 不能越权。

**证据：** `minicode/skills/discovery.py`、`minicode/skills/registry.py`、
`minicode/skills/router.py`、`minicode/llm/kimi.py`、`tests/test_skill_discovery.py`。

### 6.3 Context Compression + Artifact

**可以写：**

> 实现双层上下文治理：对单个大工具结果进行 artifact offload 与关键行摘要，对完整 prompt 按
> 预算裁剪，并保留核心约束、当前任务和最新 observation。

**必须讲清：**

- 第一层发生在工具结果进入 step 之前；
- 超过阈值的完整原文写入 `.minicode/artifacts`，SQLite 只存元数据；
- ToolResult 保存 artifact id 和 compressed observation；
- 第二层发生在每轮 prompt 构建时；
- 当前预算按字符，不是真实 tokenizer，这是明确技术债；
- 最新 observation 优先级高，避免保留旧日志却截断当前错误。

**证据：** `minicode/context/compressor.py`、`builder.py`、`artifact_store.py`、
`tests/test_artifacts.py`、`tests/test_context_builder.py`。

### 6.4 Security + Collaboration Control Plane

**可以写：**

> 设计 fail-closed 工具安全模型，以 ToolMetadata 风险档案驱动路径、命令与写权限检查，并通过
> Collaboration stage enforcement 约束 fix workflow 的工具顺序和审批点。

**必须讲清：**

- 三层控制分别是：stage 是否允许、permission 是否安全、schema 是否合法；
- ToolMetadata 默认 `BLOCKED`，新增工具漏声明不会被静默放行；
- 敏感路径、workspace escape、危险命令会被阻断；
- 写文件与 patch apply 需要明确 approval；
- Collaboration 是单 Agent 的中心化阶段协调，不是生产级多 Agent；
- 当前安全是应用层策略，不是容器、seccomp 或 OS sandbox。

**证据：** `minicode/security/`、`runtime/permissions.py`、`tools/base.py`、
`collaboration/`、`tests/test_security.py`、`tests/test_collaboration.py`。

### 6.5 Verified Repair + Trace + Memory Hygiene

**可以写：**

> 打通 pytest failure analysis、候选源码定位、受控 patch 与测试验证闭环，以四项 quality gates
> 定义成功；运行写入 JSONL Trace，且仅成功任务提取 procedural memory，避免失败经验和代码
> 事实污染长期记忆。

**必须讲清：**

- Analyzer 输出结构化 FailureReport；
- 定位和 patch generation 已解耦；
- 当前只有 calculator demo 有 patch recipe；
- success 需要初始失败、写前 preview、workspace write 审批和最终测试通过；
- trace 是逐事件审计流，memory 是跨 run 的精选经验，二者不能混为一谈；
- 失败 run 只写 trace，不写长期 memory。

**证据：** `minicode/repair/pytest_analyzer.py`、`agent/loop.py`、
`memory/extractor.py`、`trace/logger.py`、`tests/test_fix_pytest_demo.py`、
`tests/test_memory.py`。

## 7. 架构与 Runtime 高频问题

### Q1：MiniCode 到底是什么？

它是本地、离线优先的 AI Coding Agent Runtime 原型，用确定性决策器展示任务路由、ToolUse、
上下文治理、安全审查、验证、Trace 和 Memory 的完整闭环。它不是 Claude Code 平替，也不是
通用自动修复器。

### Q2：为什么叫 Runtime？

核心价值不在生成一句回答，而在管理一次 Agent 运行的生命周期和状态：依赖装配、循环、工具执行、
权限、上下文、持久化、失败语义和审计都由 Runtime 负责。

### Q3：RuntimeSession 解决什么问题？

它集中创建并连接 SQLite、Skill、Artifact、Tool、Security、Context、Memory、Trace、Command、
Hook 和 Agent。这样 Agent 只关注循环，测试也能替换单个依赖。

### Q4：为什么不在 CLI 里直接 new Agent？

那会让 CLI 同时承担参数解析、基础设施创建和业务流程。Session 把组合与执行分开，也为未来
多种入口复用同一 Runtime 留出接口。

### Q5：Query Loop 是 ReAct 吗？

是 ReAct 风格：模型产生 thought/action，Runtime 执行 ToolCall 并返回 observation，再进入下一轮。
但 MiniCode 更强调执行前审查、结构化结果、预算和 gate，不只是文本形式的 Thought/Action。

### Q6：一轮循环有哪些关键阶段？

构建 context、请求 LLMResponse、记录 model response、审查 stage、请求 permission、验证参数、
执行工具、分析特殊结果、压缩 observation、记录 AgentStep、评估 gate，再决定继续或结束。

### Q7：为什么最大 10 步？

它是防止错误 planner 无限循环的运行时保险。10 足以覆盖当前 repair 的 9 次工具调用。这个数字
不是理论最优，生产系统应按任务类型、成本和剩余预算动态调整。

### Q8：超过最大步数会怎样？

run 标记失败，写入失败 trace，不应产生成功 memory。测试专门覆盖了 max-step exhaustion。

### Q9：final_answer 是否等于成功？

不等于。普通只读任务可在正常结束时成功；修复任务必须满足 quality gates。final_answer 是输出，
success 是 Runtime 根据执行证据计算的状态。

### Q10：为什么把 success 语义放在 Runtime？

模型可能误判或虚报。可验证任务的成功必须由可观察证据决定，例如 return code、diff 和审批状态，
而不是自然语言中的“已完成”。

### Q11：为什么接入 Kimi 后还保留 RuleBasedLLM？

Kimi 证明真实模型能提出 function ToolCall；RuleBasedLLM 保证 pytest demo、自动化测试和 API
故障仍可离线确定复现。二者共用 `BaseLLM.next_response()`，模型能力与 Runtime correctness 分开验证。

### Q12：RuleBasedLLM 还算 LLM 吗？

严格说它是 LLM 接口的 fake/deterministic planner，不是神经网络模型。项目现在调用大模型的是
`KimiAdapter`；RuleBasedLLM 是离线 planner 和 fallback，不能把二者混成同一种能力。

### Q13：真实 Kimi 是如何接入而不改写 Runtime 的？

`LLMSettings` 加载脱敏配置，factory 选择 `KimiAdapter`，Adapter 把 Tool specs 转为 OpenAI function
schema，再把 Kimi tool_calls 转成 `LLMResponse/ToolCall`。Tool Registry、Permission、Context、
Trace、Gate 和 Memory 只依赖 BaseLLM 协议，因此主链路没有 provider 分支。

### Q14：Kimi streaming 如何实现？

交互模式使用真实 SSE：文本 delta 立即输出，ToolCall 的 name/arguments 按 index 聚合后再交给
Runtime。公开前言后发生异常会升级为 `LLMPartialStreamError`，禁止切换 fallback 混流；显式
`length/content_filter` 也 fail closed。一次多 Tool 提议只选择 index 0，仍保持每步串行执行。

### Q15：异常如何处理？

工具的预期错误封装为 `ToolResult(ok=False, error=...)`；运行级异常或预算耗尽记录为失败事件。
原则是错误必须进入 trace，不能被当成成功观察吞掉。

## 8. ToolUse 高频问题

### Q16：ToolCall 为什么用结构化模型？

名称和参数可序列化、可校验、可 trace，也能避免让模型直接执行 Python。结构化协议是模型与
Runtime 的安全边界。

### Q17：ToolRegistry 做什么？

注册工具、暴露 specs、按名称解析调用、用 Pydantic 校验 arguments，再执行工具并返回统一的
ToolResult。它是能力目录和调用入口，不负责决定业务顺序。

### Q18：目前有哪七个工具？

`list_files`、`read_file`、`grep_code`、`run_command`、`run_tests`、`apply_patch`、`git_diff`。

### Q19：为什么 run_tests 与 run_command 分开？

测试是高频且语义明确的验证动作，可以使用更窄的参数和风险档案；通用命令的攻击面更大，应
采用更保守的策略。

### Q20：ToolResult 中 content 和 data 有何区别？

`content` 面向下一轮模型阅读；`data` 面向 Runtime 的结构化判断，例如 returncode、files、matches
和 FailureReport。控制逻辑尽量读取 data，而不是解析自然语言 content。

### Q21：为什么还要保存 error 字段？

`ok` 只表达状态，`error` 保存明确的机器可读错误信息，便于 trace、CLI 展示和测试断言。

### Q22：新增工具最容易犯什么错？

只实现 execute，却漏掉 metadata、参数模型和风险测试。MiniCode 的默认 metadata 是 BLOCKED，
因此遗漏声明会 fail closed，而不是自动获得读权限。

### Q23：工具名改了安全规则会失效吗？

核心风险分类依赖 metadata profile，不依赖工具名称。测试用自定义名称验证了这一点，避免
name-based coupling。

### Q24：为什么 git_diff 也是工具？

diff 是 patch 是否真正落地的验证证据，同时也应被统一记录和压缩。把它纳入 ToolUse 后，
quality gate 可以读取结构化执行历史。实现还会先枚举 tracked paths、过滤敏感文件，并禁用
ext-diff/textconv helper；绑定 clean/process filter 的路径也在 diff 前省略，避免把
READ_ONLY 工具变成隐式代码执行入口。检测只看 `filter` 属性是否存在，不把
`unset/unspecified` 字符串当安全哨兵；子模块递归也被关闭。

## 9. Skill 路由高频问题

### Q25：Skill 和 Tool 有什么区别？

Tool 是可执行原子能力；Skill 是针对任务的行为配置，描述意图、示例、允许的工具提示和系统
说明。Skill 告诉 Agent“如何做”，Tool 提供“能做什么”。

### Q26：Skill 和 Agent 有什么区别？

Skill 没有独立循环、状态、mailbox 或执行线程，所以不是 Agent。当前系统只有一个主 Agent。

### Q27：渐进式 Skill Discovery 怎么工作？

Registry 先把完整定义投影成 `name/scenario/permission`。Kimi 在私有非流式请求中选择一个注册
名称或 `null`；选中后才加载该 Skill 的 `SKILL.md` 正文、tools/boundary 和
scripts/references/assets 路径清单。资源正文按需通过受审查的 Tool 读取，不会整包注入。
模型不可用或离线时才运行原有两阶段词法 recall/rerank，route source 会进入 trace。

### Q28：为什么不用 embedding？

项目边界明确不引入向量数据库。当前五个 Skill 先用 compact catalog 让 Kimi 做语义选择，离线
再用规则打分；源码定位继续使用 list_files/read_file/grep_code 的 Agentic Search。规模增大时可
增加分组或名称检索，但当前不把 embedding 写成已实现或必选方向。

### Q29：中文任务怎么路由？

Kimi 路径直接比较中文任务与场景描述；离线 fallback 仍利用内置 intents、tags 和 examples 的
中文表达做包含与重叠打分。测试覆盖中文 pytest 修复和代码审查的离线路由。

### Q30：Skill 能否绕过权限？

不能。模型只返回 Registry 中的 Skill 名称。有效工具先取 `Skill.tools ∩ registered tools`，再被
Coordinator stage 收窄；具体调用还要经过 strict schema normalization、PermissionBroker、
RiskClassifier、SecurityPolicy 和 ToolRegistry 二次复核。

### Q31：项目级 Skill 如何扩展？

首选在 `.minicode/skills/<name>/SKILL.md` 写 YAML frontmatter 和 Markdown instructions，按需增加
`scripts/`、`references/`、`assets/`。旧 JSON 或简单 YAML 仍兼容；简单 YAML parser 不等于完整
YAML 规范实现。`allowed-tools` 只是能力上限，脚本仍必须经过 Runtime 工具和权限审查。

### Q31.1：Skill 如何按需读取 reference 或 asset？

active Skill 必须声明 `read_skill_resource`。模型只传包内相对路径，Skill 身份来自执行上下文；
Resolver 校验 inventory、workspace/package containment、symlink、敏感路径、大小和编码，再经过完整
ToolExecutor 安全链返回 Observation。binary asset 只返回 metadata，script 只可读取而不会自动执行。

### Q31.2：如何手动指定 Skill？

使用 `/skill <name> [task]`。它生成 `route_source=manual`，跳过模型和词法选择，但不会跳过 Tool
ceiling、Collaboration、Permission、SecurityPolicy、Trace 或验证。`disable-model-invocation` 不阻止
显式调用，`user-invocable=false` 会阻止。

## 10. Context 与 Artifact 高频问题

### Q32：为什么需要两层压缩？

单个工具结果可能极大，而多轮历史累积也会超预算。第一层处理“一个 observation 太大”，第二层
处理“整个 prompt 太大”，两者解决的问题不同。

### Q33：第一层如何压缩？

超过阈值后，将完整输出持久化为 artifact，压缩文本保留头尾、关键错误/断言/定义行和 artifact
引用。ToolResult 同时保留 `raw_output_artifact_id`。

### Q34：为什么不直接截断？

直接截断会永久丢失原始证据。Artifact offload 让模型看到短 observation，同时用户或后续工具仍
能通过 id 找回完整内容。

### Q35：第二层预算怎么分？

核心标签和系统约束优先保留，历史 observation 在剩余预算内选择，最新观察优先。构建结果还记录
是否截断、使用预算和包含的 observation 数量，并写入 context trace。

### Q36：为什么最新 observation 优先？

当前错误、刚生成的 diff 或最新测试结果通常最影响下一步。如果只从头部保留历史，很容易留下
过时信息并删除决策所需的新证据。

### Q37：字符预算有什么问题？

字符数与 provider token 不完全对应，中英文差异也明显。当前实现足以验证预算算法，接真实模型
后应改成 provider-aware tokenizer，并为 system、tool schema、output 预留 token。

### Q38：Artifact 与 Memory 有什么区别？

Artifact 是某次运行中的原始大输出，强调可追溯；Memory 是跨 run 复用的精选经验，强调长期价值。
Artifact 不是知识库，Memory 也不应该保存整段日志。

### Q39：Artifact 为什么文件与 SQLite 都存？

大正文放文件更简单、可检查；SQLite 保存 id、路径、大小、摘要和时间等 metadata，便于 list/search
和与 trace 关联。

## 11. Security 与 Permission 高频问题

### Q40：安全链路是什么？

`CollaborationCoordinator.review_tool_call` 先判断当前阶段是否允许；允许后 PermissionBroker 调用
RiskClassifier 和 SecurityPolicy；最后 ToolRegistry 校验参数并执行。顺序上尽量在真正执行前拒绝。

### Q41：Stage review 和 Permission review 为什么不能合并？

Stage review 回答“这个动作是否符合当前 workflow”；Permission 回答“这个动作本身是否安全且
获得授权”。例如 `apply_patch` 可能路径安全，但在 analysis 阶段仍不该执行。

### Q42：ToolMetadata 有什么核心概念？

最关键的是风险 profile。内置 profile 包括 BLOCKED、WORKSPACE_READ、TEST_COMMAND、
SHELL_COMMAND、PATCH。它让风险来自工具能力声明，而不是名称猜测。

### Q43：什么叫 fail closed？

系统无法确认工具风险时默认拒绝。具体表现是 ToolMetadata 默认 BLOCKED，未声明 metadata 的新工具
不会自动按低风险执行。

### Q44：路径安全怎么做？

将目标路径解析到规范绝对路径，确认它位于 workspace 内，并阻止敏感文件或目录。`..` escape、
workspace 外绝对路径、`.env` 等敏感读取都有测试。

### Q45：符号链接会怎样？

使用 resolved path 做 workspace 包含判断，可以避免普通 symlink 指向 workspace 外后仍按表面路径
放行。生产系统还需要考虑 TOCTOU、挂载点和底层文件描述符策略。

### Q46：命令安全怎么做？

RiskClassifier 先按命令 profile 分类，SecurityPolicy 阻止明显危险模式，并为测试命令提供更窄的
允许路径。危险命令测试覆盖 `rm -rf` 等情况。

### Q47：这算 shell sandbox 吗？

不算。它是应用层 allow/deny policy，没有容器隔离、系统调用过滤、资源配额或网络隔离。面试时
必须称为安全审查或 policy enforcement，不能称生产级 sandbox。

### Q48：Prompt injection 怎么处理？

读取文件时会标记可疑的 prompt injection 文本，把文件内容视为不可信数据而不是高优先级指令。
当前是启发式检测，不是完整的内容安全系统。

### Q49：为什么 workspace write 必须审批？

读操作通常可逆，写操作会改变用户代码。把 preview 与 apply 分开，并在 apply 前要求 approval，
可以让用户看到拟议改动后再授权。

### Q50：Permission event 为什么要持久化？

为了回答“哪个动作在何时因为什么规则被允许或拒绝”。它既写 trace，也可进入 SQLite 的
permission_events，方便审计而不是只在终端闪过。

## 12. Collaboration 与 Quality Gate 高频问题

### Q51：CollaborationCoordinator 是多 Agent 吗？

不是。它把复杂任务拆成有角色语义的阶段，并集中约束阶段顺序、允许工具、approval 和 gate。
没有独立 worker、并行 Agent 或消息系统，所以应称 orchestration/control plane 原型。

### Q52：fix_pytest 有哪些阶段？

实际五个 stage 是 `test-collect`、`source-localize`、`patch-propose`、`patch-apply`、`verify`；
对应角色依次为 tester、reader、patcher、patcher、tester。最终报告由主 Agent 生成，不是独立
reporter stage。

### Q53：为什么阶段要声明 allowed tools？

它把 planner 的自由动作限制在当前职责范围。例如分析阶段不能直接写文件，验证阶段不能跳过 diff
直接宣布成功。

### Q54：可选阶段怎么处理？

只有满足模型定义的 skip 条件才推进，且跳过也应形成可解释状态。不能通过任意跳阶段绕过审批。

### Q55：四个 repair gate 是什么？

四个 gate 是 `initial_pytest_failure`、`patch_preview_before_write`、
`workspace_write_approved`、`final_pytest_passed`。其中 preview 与 approval gate 在没有实际写入时
按“无需约束”通过；最终 success 还会检查至少存在测试结果、最后一次测试通过且没有 stage denial。

### Q56：为什么初始测试已经通过反而是失败 run？

因为任务语义是“修复失败测试”。若没有初始失败证据，就不能证明修复行为发生。系统可以报告无需
修复，但不能把它计为成功的 repair run 或写入修复经验。

### Q57：最终 pytest 通过就一定成功吗？

不一定。测试本来就通过时 initial-failure gate 会失败；发生写入却没有 preview 或审批时相应 gate
也会失败；stage denial 同样会阻止成功。这是 evidence-based success，而不是单指标成功。

### Q58：Gate 失败后 Memory 怎么处理？

只写完整 trace，不调用成功经验提取。这样失败流程仍可复盘，但不会污染跨任务检索。

## 13. Pytest Repair 高频问题

### Q59：repair 流程的九个工具调用是什么？

初始 `run_tests`、`list_files`、`read_file` 测试、`grep_code` 候选符号、`read_file` 源码、
`apply_patch` preview、`apply_patch` apply、`git_diff`、最终 `run_tests`。FailureAnalyzer 是
run_tests 结果处理器，不单独算工具。

### Q60：PytestFailureAnalyzer 解析什么？

失败测试名、测试文件、行号、异常类型和断言摘要，输出 `FailureReport` 列表。它采用保守
解析：信息不足时返回空字段或空列表，而不是编造事实。

### Q61：为什么 Analyzer 放在流程前半段？

先把自由文本变成结构化线索，后续定位才能基于失败文件和符号执行，而不是直接依赖 hard-coded
路径或盲目扫描整个仓库。

### Q62：如何从测试定位源码？

先读取 FailureReport 指向的测试文件，再从 import 与被调用符号提取候选，使用 grep 在 workspace
定位定义或引用，最后读取候选源码确认上下文。

### Q63：绝对测试路径如何处理？

Analyzer 会把 workspace 内绝对路径规范化为相对路径，避免后续 read_file 同时处理多种路径形态；
workspace 外路径仍要经过安全策略。

### Q64：为什么不立刻让模型生成通用 patch？

当前没有真实模型，规则生成通用代码修改风险很大。项目选择 bounded recipe：只有明确命中 demo
模式才产生 patch，其余情况只输出分析报告。这是能力边界，不是失败。

### Q65：第二个 discount demo 有什么意义？

它能解析失败并定位到候选源码，但没有 patch recipe，因此停止在 analysis-only。这个测试证明
FailureAnalyzer/locator 与 calculator 的 patch 逻辑不是完全绑死的。

### Q66：找不到候选源码怎么办？

输出结构化分析结果，不调用 patch，不把任务标记为成功，也不写长期 memory；全过程仍写 trace。

### Q67：Patch preview 和 apply 为什么分开？

preview 计算并展示拟议变化，不修改 workspace；apply 是真正写操作，需要 approval。分离后可以
把人类确认点放在副作用之前。

### Q68：这个 demo 是否证明可以修所有 pytest？

不能。它证明 Runtime 能闭环执行一个受控修复，并能对另一个 demo 做通用化的失败解析与定位。
patch generation 仍是明确限定的 recipe。

## 14. Trace、SQLite 与 Memory 高频问题

### Q69：为什么同时需要 JSONL 和 SQLite？

JSONL 适合按时间追加完整事件流，便于肉眼检查和复盘；SQLite 适合结构化查询 metadata、Memory、
Artifact 和 permission event。它们是事件日志与状态索引的不同职责。

### Q70：Trace 里记录哪些事件？

运行开始、Session 信息、命令解析、Skill 候选、Memory 检索、协作计划、每轮 context、模型响应、
stage review、permission、tool call/result、failure analysis、artifact、quality gate、final 或 run_failed。

### Q71：Trace 能完全 replay 吗？

当前能审计动作和结果，但不是严格 event-sourcing replay：文件系统外部状态、时间和命令环境未被
完整快照。可以称可观测与复盘，不应称确定性全量重放。

### Q72：SQLite 有哪些表？

`trace_runs`、`skill_metadata`、`artifacts`、`memories`、`permission_events`。

### Q73：Memory 保存什么？

保存跨任务可复用的 procedural memory，例如“修复前先运行测试、修改后必须重新验证”，以及标题、
标签、置信度和来源 run。它不应保存某个函数当前返回值之类易过期代码事实。

### Q74：为什么只写成功 Memory？

失败步骤可能包含错误操作或未验证猜测。Trace 保留失败细节供复盘，Memory 只接收 gate 验证后的
procedure，降低错误经验反复影响后续任务的风险。

### Q75：Memory 怎么检索？

当前采用关键词评分，考虑 query term 匹配、标题、标签和 confidence，再排序返回。优点是透明、
轻量；缺点是同义表达召回弱。

### Q76：为什么不把代码片段存进 Memory？

代码事实会随 workspace 变化而过期，长期缓存容易产生 stale context。需要代码事实时应重新读取
workspace；Memory 更适合保存稳定的流程经验。

### Q77：Memory 与 Skill 如何协作？

Skill 提供预定义的任务方法和约束，Memory 提供历史成功经验。两者一起进入 ContextBuilder，但
都不能替代实时工具证据。

## 15. Testing 与工程质量高频问题

### Q78：313 个测试如何分层？

包括数据/组件单元测试、Kimi config/Adapter/factory/fallback 与 Skill discovery 离线测试、Runtime
集成测试、安全拒绝测试、CLI 测试和 repair 端到端测试。重点不是数量本身，而是 selected、none、
invalid、unavailable 以及工具越权反例都被覆盖。

### Q79：最关键的端到端测试是什么？

`test_minicode_fix_pytest_demo_closes_loop`：复制失败项目到临时目录，确认初始 pytest 失败，运行
MiniCode 后验证 patch、diff、最终测试、trace、artifact/permission 和 memory 行为。

### Q80：有哪些负向测试？

最大步数耗尽、没有最终通过、缺少 verification、stage denial、找不到源码、初始 suite 已通过、
未声明 metadata、workspace escape、敏感文件、危险命令和未审批写入等。

### Q81：为什么负向测试比 happy path 更能说明 Runtime？

Agent Runtime 的难点是错误条件下不能越权、不能假成功、不能污染状态。只测成功 demo 无法证明
控制面有效。

### Q82：测试为什么复制 demo 到 tmp_path？

修复测试会修改文件。复制到临时 workspace 可保证仓库 fixture 不被污染，测试可重复且彼此隔离。

### Q83：如何保证 CLI 与 Python API 行为一致？

CLI 最终走同一个 RuntimeSession/Agent，且有 CLI 端到端测试验证默认 step budget 能闭环，避免入口
参数与 Agent 默认值漂移。

## 16. 设计取舍与技术债追问

### Q84：这个项目最难的部分是什么？

不是写某个工具，而是定义跨模块的一致成功语义：stage、permission、ToolResult、gate、trace 和
memory 必须对同一次动作有一致判断。否则很容易出现 patch 未应用却写入成功 memory 的漏洞。

### Q85：你修过最有代表性的架构问题是什么？

一是把 pytest 自由文本解析接到 repair 前半段，避免先验硬编码测试路径；二是让安全依赖 metadata
而不是工具名；三是把最终测试通过从“模型结论”改成 quality gate；四是失败 run 禁止写 memory。

### Q86：当前最大的技术债是什么？

Kimi 已支持 SSE，但仍是每步单 ToolCall、没有 token/cost ledger；RuleBased patch recipe 仍规则化；字符预算
不是真 token、命令策略不是 OS sandbox、关键词检索语义召回弱、协作阶段没有真正多 Agent。

### Q87：如果再做一周，优先做什么？

先为 Kimi 增加 recorded/replay fixture 和 usage/cost ledger；再把 patch proposal
抽象成独立接口，增加新的 analysis-only fixture 和 recipe；同时引入 token estimator 与 trace
schema version。不会先上向量库或重写框架。

### Q88：接入真实 Kimi 后，安全面发生了什么变化？

不可信输出和随机动作增多，因此现有控制面更重要。当前已做到 SecretStr、错误脱敏、timeout、
bounded retry、unknown tool 拒绝、SSE partial-stream 防混流和 RuleBased fallback；仍缺网络 policy、secret broker、
并发控制、provider usage/cost accounting 和 OS sandbox。

### Q89：如果支持并行工具，怎么改？

ToolCall 需要批次 id 和依赖关系；Coordinator 检查无写冲突后调度；Trace 记录开始/完成顺序；Context
按因果关系合并结果；写工具仍串行或加 workspace lock。当前没有实现，不能说已有并行调度。

### Q90：为什么没有向量数据库？

当前数据量和任务不需要，向量库会增加依赖、部署和解释成本。先用 SQLite+关键词验证 memory 生命周期
和 hygiene，比先优化召回更符合项目目标。

### Q91：为什么不用 AST patch？

AST 对结构化 Python 修改更稳，但仍需要正确的修改意图生成。当前先验证 preview/approval/apply/diff/
test 的控制闭环。下一步可让 PatchProposal 支持文本 diff 和 AST transform 两种 backend。

### Q92：怎么扩展到其他测试框架？

抽象 FailureAnalyzer 协议，让 pytest、unittest、Jest 各自产生统一 FailureReport；定位和 gate 复用，
测试命令和 parser 由 Skill/adapter 选择。当前只有 pytest 实现。

### Q93：这个架构哪里可能过度设计？

对当前两个 demo 来说，Session、Coordinator、Artifact、SQLite 和 Trace 确实比脚本复杂。但项目目标
就是学习 Runtime 横切关注点。通过小模块和测试控制复杂度，同时避免把它宣称成生产系统。

### Q94：哪里没有过度设计？

权限、成功 gate、失败 trace 和 memory hygiene 即便在小型自动修改工具中也很必要，因为一旦涉及
workspace write，错误成本就明显高于普通文本生成。

### Q95：Quality Gate 是否显式检查 patch 已应用和 diff 非空？

当前没有。四个已实现 gate 检查初始失败、写前 preview、写入审批和最终 pytest；正常 calculator
demo 的 stage 顺序会执行 apply 与 git_diff，端到端测试也断言源码确实改变，但 gate evaluator
本身尚未检查 `data.applied=True` 或非空 diff。这是应该主动承认的缺口，下一步应增加
`patch_applied` 和 `diff_observed` 两个结构化 gate，防止外部状态变化造成极端假阳性。

### Q96：是否所有 workspace 写入都经过 --yes？

工具引起的源代码写入必须经过 stage review、PermissionBroker 和 approval；但受信任的 Runtime
基础设施会直接创建 `.minicode/` 下的 SQLite、trace、artifact 和内置 Skill 文件。这些是运行时
记账，不是模型任意写入，但严格来说也是 workspace write。生产化应把状态目录移到独立受控位置，
或为 runtime-owned writes 建立单独 policy，而不能笼统宣称“任何写入都经过 --yes”。

### Q97：run_command 是否已经安全到可以执行任意命令？

不可以。当前优点是 `subprocess.run(argv)` 默认不经过 shell，并会阻止已知危险模式、路径越界和
敏感路径；策略现在使用窄 executable allowlist，未知 executable、显式 shell、Python
`-c` 和非 pytest Python module 默认拒绝。通用文件观察也不走 Shell，而是使用带 workspace 与
sensitive-path 审查的结构化工具；Git diff 也只通过固定 argv 的 `git_diff` Tool 获取。它仍没有
sanitized env、资源/网络隔离或系统调用级
约束，因此不能执行任意命令，生产化仍需要 OS/container sandbox。

### Q98：安全测试通过是否证明系统绝对安全？

不证明。测试只证明列举的拒绝规则和调用顺序没有回归，例如 `rm -rf`、`.env`、workspace escape、
未审批 patch。安全测试是证据的一部分，不是完备性证明；项目一直将其定位为 policy prototype。

### Q99：完整 SkillDefinition 是否被注入每轮 context？

只注入当前 active Skill。首轮 discovery 仅看到 compact catalog；合法选择后，ContextBuilder 在
Query Loop 中加入该 Skill 的 metadata、Markdown instructions、resource base 和资源路径清单。
其他 Skill 仍只有 compact metadata；无 Skill 时完全没有 active definition 和 callable tools。

### Q100：RuntimeSession 已经解耦了依赖，为什么 Agent 还保存很多同名字段？

`Agent.create()` 当前把 Session 内的服务引用复制到 Agent dataclass，便于现有调用和测试替换；它们
不是创建了两份实例，但字段重复会增加装配漂移风险。更干净的演进是 Agent 只保存 session，并通过
session 访问服务，或者按 Protocol 注入较小的 RunDependencies；这是小步重构点，不影响当前行为。

### Q101：有哪些 Slash Command，它们会走捷径吗？

有 `/summary`、`/fix-pytest`、`/review`、`/docs`、`/safe-shell`。Registry 只把命令和尾部参数渲染成
标准自然语言 task，之后仍走 Skill 路由、Memory、Coordinator、Permission、Trace 和 Gate；它们
不是绕过 Runtime 的隐藏命令。

### Q102：MiniCode 会加载哪些项目指令？AGENTS.md 也会吗？

ProjectConfigLoader 通过 ProjectRuleResolver 按发现顺序加载 `AGENTS.md`、
`.minicode/instructions.md`、`MINICODE.md`、`CLAUDE.md`，并读取
`.minicode/config.json`。每个来源独立保留 provenance、prompt order 和 authority；`AGENTS.md`
与 `.minicode/instructions.md` 属于项目规则，`MINICODE.md` 与 `CLAUDE.md` 属于兼容项目上下文。
这些文本不能覆盖代码级 SecurityPolicy 或 PermissionBroker。

### Q103：`.minicode/config.json` 能控制哪些功能？

当前 loader 会保留整个 settings 字典，并使用其中的 `project_name`；其他任意设置尚未接成完整
feature flags。因此可以说有项目配置容器和 project name override，不能说已有成熟配置中心。

### Q104：HookManager 能执行脚本吗？

不能。它支持 `session_start`、`before_tool`、`after_tool`、`run_finish` 四个事件，读取
`.minicode/hooks.json` 后只把命中的 hook metadata 和 payload keys 记录为 `hook_event`。不执行
用户脚本是刻意的安全边界。

### Q105：PlannerState 为什么单独存在？

它封装对历史 AgentStep 的查询，例如某工具/路径是否调用过、最后一次 list_files 返回什么。这样
RuleBasedLLM 不必在每个分支重复遍历步骤；但当前 helper 很小，仍不是通用 planner state machine。

### Q106：如果 LLMResponse 既没有 ToolCall 也没有 final answer 呢？

Agent 使用 ContextBuilder 的确定性 summarize 兜底并结束循环。若一直有动作但在最大步数内没有
结束，则标记 `max_steps_exhausted`，不能把兜底摘要当作成功完成。

### Q107：为什么 FailureAnalyzer 要在 ContextCompressor 前运行？

因为长 pytest 文本可能被压缩或外置。先从原始 `result.content` 提取 FailureReport，再把报告放入
`ToolResult.data`，后续 planner 即使只看到压缩 observation，也能读取稳定的结构化失败信息。

### Q108：CLI 如何找回 Artifact？

`artifacts list` 从 SQLite 读取 metadata，`artifacts show <id>` 再按记录路径读取完整文本。Artifact
id 同时存在 ToolResult 与 trace 中，因此能从一次压缩 observation 回溯到原始输出。

### Q109：Memory CLI 的 list/search/delete 是否属于 Agent ToolUse？

不属于。它们是用户显式调用的管理命令，直接操作 SQLite；Agent 在 run 开始时只调用 search，
成功结束时调用 add。当前没有把 memory 管理暴露成模型可自由调用的 Tool。

### Q110：固定 run_tests 为什么标为 COMMAND_SAFE，是否真的没有副作用？

它比通用 shell 窄，因为命令固定为 `python -m pytest` 且 cwd 必须在 workspace；但 pytest 会 import
并执行仓库代码，所以仍可能有副作用。`COMMAND_SAFE` 是原型中的 permission classification，
不是进程隔离保证，生产系统仍需 sandbox、超时、资源和网络限制。

### Q111：Skill Router 完全匹配不到时选什么？

Kimi 明确返回 `null` 时就是 no match，不再用关键词强行补选。Collaboration plan 和 callable tools
为空，也不召回或写 procedural Memory，真实 Provider 继续普通对话。离线词法 Router 最高分为零
也返回 `None`。命中 Skill 时，可调用工具严格等于 Skill 声明与 Registry 的交集，Stage 只能收窄。

### Q112：`--yes` 是单次 patch 审批还是整次 run 审批？

当前是传给 `Agent.run(approved=True)` 的 run-wide 布尔值。每个写工具仍会经过 stage 和 risk review，
但不会逐次弹出交互确认。生产系统应使用 scoped approval token，至少绑定 tool、path、operation 和
有效期，避免一次授权范围过大。

### Q113：Session id、Trace id 和 SQLite run id 是同一个吗？

不是。Session 有 `sess_...` id；JSONLTraceLogger 有顶层 trace `run_id`；`SQLiteStore.start_run()`
又生成 `trace_runs.id`，部分事件 payload 会带这个数据库 id。Memory/permission 主要关联 trace logger
id。当前能审计但标识体系偏复杂，下一步应统一 canonical run id，并把 session id 单独作为父级。

### Q114：同一个 Agent 实例可以连续 run 多个任务吗？

代码允许调用，但 RuntimeSession 创建时只创建一个 trace logger，因此多个 run 会追加到同一 JSONL
path 并共享顶层 trace id，而 SQLite 会生成不同 run row。典型 CLI 每次都会创建新 Agent，所以 demo
不受影响；API 生产化应做到 per-run trace 或明确禁止实例复用。

### Q115：项目指令有多长，优先级如何处理？

Loader 按 `MINICODE.md`、`CLAUDE.md`、`.minicode/instructions.md` 顺序拼接；ContextBuilder 只取合并
文本前 3000 字符，之后还可能受总字符预算裁剪。当前没有冲突优先级、层级覆盖或安全等级，项目
指令也不是代码级 policy。

### Q116：七个工具各自如何限制资源？

文件列表、读取、grep 和输出都有 Pydantic 数量/字符上限；shell/test 有 timeout；Context 还有二次
预算。具体默认值见技术手册 13.4。它们能防普通失控输出，但没有 CPU/memory/process 数量配额。

### Q117：git_diff 能看到新建但未跟踪的文件吗？

不能。工具只展示经过敏感路径和 filter-attribute 过滤的 tracked working-tree diff，并显式禁用
ext-diff/textconv 与 submodule recursion；未跟踪文件需要专门工具。当前 gate 也没有用
git_diff 内容做非空检查。

### Q118：run_tests 的额外 pytest args 都安全吗？

executable 固定，外部 path/config、`-p` 插件注入和 `--pyargs` 会在 Permission review 与执行前
拒绝；但 workspace 内被测试代码本身仍可能产生副作用，所以只能说比任意 command 更窄。生产化
仍需 sanitized env、资源限制、网络隔离和 OS/container sandbox。

### Q119：非法工具参数会让 Agent 崩溃吗？

Provider ToolCall 先做 strict Pydantic normalization，字符串布尔值、越界值、未知字段或未知 Tool
会在 Collaboration 前变成 `invalid_tool_call` 失败，不产生 permission event 或执行。通过该边界后，
工具内部的文件错误、非法正则、timeout 等仍封装为 `ToolResult(ok=False)`；若最后没有成功观察恢复，
run 以 `tool_execution_failed` 结束且不写 Memory。

### Q120：PytestFailureAnalyzer 最容易漏掉什么？

它依赖 pytest 下划线失败 section header 和 `file.py:line:ErrorType` location，适合当前 deterministic
demo。collection error、fixture/setup error、插件自定义格式、只有短 summary 的输出、复杂参数化
node id 都可能解析不全；绝对路径也只对含 `/tests/` 的常见形式做规范化。

### Q121：Kimi 配置从哪里来，优先级是什么？

`LLMSettings.load()` 先安全解析 workspace `.env.local`，再用 process environment 中同名
`MINICODE_LLM_*` 覆盖。解析器只按文本拆 key/value，不执行 shell、命令替换或变量插值；Key 使用
Pydantic SecretStr。

### Q122：为什么原来的 moonshot.cn 配置会 401？

用户的 Key 属于 Kimi Code 会员平台，而 `https://api.moonshot.cn/v1` 是按量计费开放平台；两套
Key/endpoint 不可互换。Kimi Code OpenAI-compatible 地址是
`https://api.kimi.com/coding/v1`，稳定模型 ID 是 `kimi-for-coding`。

### Q123：API Key 如何避免泄漏？

Key 只存在 LLMSettings 的 SecretStr 和请求 Authorization header。RuntimeSessionState 只暴露
enabled/provider/model/fallback；CLI status 只显示 configured 布尔值；HTTP/fallback error 会替换
secret；自动化和真实 Agent trace 都检查 Key 不存在。

### Q124：MiniCode Tool spec 如何变成 Kimi function tool？

Adapter 把 `name`、`description`、Pydantic `args_schema` 映射成 OpenAI 的
`type=function/function{name,description,parameters}`。返回时只接受 Registry 已提供的 tool name，
arguments 必须是能解析为 JSON object 的字符串。

### Q125：Kimi 故障时 fallback 如何审计？

`FallbackLLM` 只捕获 `LLMAdapterError`，调用 RuleBasedLLM，并在 LLMResponse 写入 provider、
fallback_from 和脱敏 fallback_reason。Skill discovery 单独记录 `route_source=lexical_fallback` 和
脱敏原因；有效 `null` 记录为 `model_no_match`，不能伪装成故障。编程异常不会被无条件吞掉。

### Q126：哪些 Kimi 错误会重试？

HTTP 429、5xx、timeout、socket/URL transient error 在 `max_retries` 内重试；401/403/400 等认证或
请求错误直接失败。`llm smoke` 不经过 fallback，因此可以真实暴露配置问题。

### Q127：Kimi 的 reasoning content 会进入 Trace 吗？

不会。Adapter 只使用 content、tool_calls 和返回 model，不把 `reasoning_content` 写入 LLMResponse、
context 或 trace。ToolCall 没有 content 时使用固定 thought 描述。

### Q128：为什么不用 OpenAI SDK？

Kimi 接口是 OpenAI-compatible，目前 JSON 与 SSE 都由 urllib 实现。这样保持标准库优先、依赖少、
JSON/SSE transport 都可注入测试。若未来加入多 provider、复杂 usage accounting 或更完整协议，再评估 SDK。

### Q129：如何证明不是只配了环境变量？

有三层证据：provider-only smoke 返回 `MINICODE_KIMI_OK`；RuntimeSession 实例类型是 Kimi
FallbackLLM；完整 Agent run 中 Kimi 连续提出 list_files/read_file，stage 与 permission 均审查，
trace 的三个 model response 都记录 kimi_code/kimi-for-coding 且没有 Key。

### Q130：真实 Kimi 输出是否一定正确？

不一定。真实 repo-summary smoke 中模型曾根据有限观察给出不精确的测试文件数量，这恰好说明模型
文本不能作为结构化事实或 success gate。可验证任务必须依赖 ToolResult.data、测试 returncode 和
quality gates；总结类输出还需要更充分读取或事实后处理。

## 17. 面试陷阱题：不能说错的边界

### 陷阱 1：“你实现了 Claude Code？”

正确回答：

> 没有。我参考的是公开可讨论的 Agent Runtime 思路，做了一个 mini 架构原型，复现其中部分
> 模块边界和控制闭环。真实 Claude Code 的模型能力、沙箱、压缩、并发和生产基础设施都远超本项目。

### 陷阱 2：“你的 Agent 会自己修任意代码吗？”

正确回答：

> 不会。FailureAnalyzer 和 locator 有一定通用性，但 patch 目前只对一个 calculator demo 使用
> bounded recipe；其他场景停在 analysis-only。

### 陷阱 3：“你用了大模型，效果如何？”

正确回答：

> 当前接入了 Kimi Code，真实 smoke 和 Agent ToolCall 都通过；同时保留 RuleBasedLLM 做离线 demo
> 和 fallback。我不把一次生成当准确率结论，项目主要用测试、trace 和 gate 证明 Runtime 行为。

### 陷阱 4：“你做了沙箱？”

正确回答：

> 我做的是应用层 SecurityPolicy 和 PermissionBroker，不是 OS sandbox。它能阻止路径越界、敏感读取、
> 危险命令和未审批写入，但还没有容器或 syscall 级隔离。

### 陷阱 5：“你做了多 Agent？”

正确回答：

> 当前是单 Agent + 中心化 Collaboration stages。角色是阶段职责，不是独立运行的 Agent。

### 陷阱 6：“你做了 RAG/向量记忆？”

正确回答：

> 没有向量库。Memory 使用 SQLite 和可解释的关键词评分，并重点解决成功写入和代码事实过滤。

### 陷阱 7：“测试通过为什么还可能失败？”

正确回答：

> 因为 repair success 需要初始失败、写前 preview、写入审批与最终 pytest 四项证据。测试本来就
> 通过时，initial-failure gate 会明确失败，不能把“无需修复”记成修复成功。

### 陷阱 8：“Trace 就能完全重放吧？”

正确回答：

> 当前 Trace 足够审计和复盘，但没有快照所有外部状态，不能承诺严格 replay。

## 18. Live Demo 演示脚本

### 18.1 演示前

先说明：demo 会复制或重置受控示例，避免修改主项目源代码；写 patch 时使用显式 approval。

### 18.2 演示顺序

1. 在 `examples/buggy_project` 运行 pytest，展示 `1 failed, 3 passed`；
2. 展示任务：修复 pytest；
3. 运行 MiniCode repair；
4. 指出 Analyzer 解析出的 test/file/line/error/assertion；
5. 指出 list/read/grep/read 的定位链；
6. 展示 patch preview 与 approval；
7. 展示 git diff；
8. 展示最终 `4 passed`；
9. 打开 JSONL trace，找 stage、permission、failure report、context、gate；
10. 查看 memory，只看到成功 procedure；
11. 运行 discount analysis-only demo，说明定位成功但无 recipe，因此不写 patch。

### 18.3 演示时的讲法

不要逐行读终端。始终围绕三个问题：

- Runtime 为什么允许这一步？
- 这一步产生了什么可验证证据？
- 如果失败，系统会在哪一层停止？

### 18.4 Demo 失败时如何救场

如果环境问题导致命令失败，不要硬说成功。展示已有测试与 trace fixture，说明失败属于环境还是
Runtime，并指向对应 event。可审计性本身就是项目亮点。

## 19. 源码导览题

如果面试官让你现场打开代码，按这个顺序：

1. `minicode/runtime/session.py`：看对象如何装配；
2. `minicode/agent/loop.py`：看主循环和 fix_pytest 分支；
3. `minicode/tools/base.py` 与 `registry.py`：看 Tool 协议；
4. `minicode/runtime/permissions.py`：看审查入口；
5. `minicode/security/risk.py` 与 `policy.py`：看风险规则；
6. `minicode/context/compressor.py` 与 `builder.py`：看两层上下文；
7. `minicode/repair/pytest_analyzer.py`：看结构化失败；
8. `minicode/collaboration/coordinator.py`：看 stage 与 gate；
9. `minicode/memory/extractor.py`：看 success-only/hygiene；
10. `tests/test_fix_pytest_demo.py`：用端到端证据收尾。

每打开一个文件都先说它的单一职责，再指出输入、输出、失败路径，不要陷入逐行念代码。

## 20. 反向设计题

### 20.1 “删掉 CollaborationCoordinator 可以吗？”

普通只读任务可以退化为更简单循环，但 fix workflow 会失去工具顺序、角色边界和统一 gate。可以
简化模型，不能把这些约束重新散落进 LLM prompt，否则难测试、难审计。

### 20.2 “全部放 SQLite，不要 JSONL？”

可以，但会牺牲 append-only、流式查看和故障时的低耦合写入。合理方案是保留事件日志作为事实源，
异步或同步投影到 SQLite 查询表；当前小项目采用双存储的简单版本。

### 20.3 “让 Skill 自己带 Python 执行代码？”

那会扩大供应链和权限攻击面。当前 Skill 是声明式数据，执行能力必须来自受控 Tool Registry。
若未来支持 executable skill，需要签名、来源信任、隔离和独立 permission scope。

### 20.4 “只要最后 pytest 绿了就写 memory？”

不够。必须确认初始失败、实际修改和 diff，否则可能把“什么都没做”的流程当成修复经验。

### 20.5 “压缩后删掉原始日志节约空间？”

短期可以设置 retention，但不能在同一时刻只留摘要，否则审计和误压缩恢复都失去依据。更好的做法
是 artifact retention policy，而不是压缩即删除。

## 21. 行为面试 STAR 素材

### 21.1 架构边界

- **S**：作品集需要体现 Agent 架构，同时不能让真实 API 成为测试和 demo 的单点依赖；
- **T**：实现一个可选真实 provider、仍能离线重复、模块边界清晰的 Runtime；
- **A**：定义 LLM adapter、ToolCall/Result、Session、Context、Permission、Trace 和 Memory 接口，
  用 Kimi/RuleBased 两种实现驱动；
- **R**：形成可测试的完整闭环，313 tests 覆盖核心正反路径，真实 Kimi ToolCall 也走同一控制面。

### 21.2 修复假成功

- **S**：修复流程可能在没有 patch、没有最终验证时仍生成“完成”回答；
- **T**：让成功由证据而不是文本决定；
- **A**：增加 initial failure、preview before write、write approval、final tests passed 四项 gate，
  并让失败只写 trace；
- **R**：passing suite、missing verification、no source candidate 等反例均被自动化测试阻止。

### 21.3 安全解耦

- **S**：按工具名分类风险导致重命名或新工具漏审查；
- **T**：让安全策略依赖能力而非命名；
- **A**：引入 ToolMetadata profiles，默认 BLOCKED，Registry 将 metadata 交给 RiskClassifier；
- **R**：自定义工具名仍按 metadata 正确分类，漏 metadata 的工具被拒绝。

### 21.4 Context 退化

- **S**：长历史裁剪可能保留早期日志却丢掉最新失败；
- **T**：在固定预算内保留真正影响下一步的信息；
- **A**：拆分单 observation artifact offload 与全局 budget，提升最新 observation 优先级；
- **R**：测试验证长输入下核心标签和最新观察仍在 context 中。

## 22. 面试前自测清单

不看文档，确认你能回答：

- [ ] 一句话区分 Runtime、Agent、Skill、Tool；
- [ ] 画出从 CLI 到 ToolResult 的完整调用链；
- [ ] 解释为什么 stage review 在 permission 前；
- [ ] 说出七个工具和五个 risk profile；
- [ ] 说出双层 context compression 的区别；
- [ ] 说出 Artifact、Trace、Memory 的不同生命周期；
- [ ] 说出 fix_pytest 九个工具调用；
- [ ] 说出 FailureReport 五个字段；
- [ ] 说出四个 quality gates；
- [ ] 解释 passing suite 为什么不算 repair success；
- [ ] 解释 success-only memory 和 code-fact filtering；
- [ ] 说清 KimiAdapter、FallbackLLM 和 RuleBasedLLM 的分工；
- [ ] 解释 Kimi Key/endpoint、SecretStr、retry 和 fallback trace；
- [ ] 明确这不是通用修复器、沙箱、向量 RAG 或多 Agent；
- [ ] 指出至少三个负向测试；
- [ ] 提出三个不破坏当前架构的下一步演进方向。

## 23. 最后要形成的项目心智模型

MiniCode 的核心不是某个 patch recipe，而是下面这条不变量：

```text
模型只能提议动作
动作必须经过流程约束、风险审查和参数校验
结果必须在预算内回到循环并保留原始证据
成功必须由可验证 gate 决定
失败进入 Trace，只有成功 procedure 进入长期 Memory
```

只要能围绕这条不变量解释每个模块，你就不是在背项目，而是真正理解了它。
