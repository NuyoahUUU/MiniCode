# MiniCode 技术全景手册

版本：2026-07-11

用途：帮助项目作者从代码、数据流、设计取舍、失败路径和演示证据五个维度完整理解
MiniCode。本文只描述仓库中已经实现的能力。

## 1. 先记住这四句话

1. MiniCode 是本地、离线优先的 AI Coding Agent Runtime 原型，不是 Claude Code
   平替，也不是通用自动修复平台。
2. 它真正展示的是 Agent 的运行时闭环：任务进入后如何路由、构建上下文、选择工具、
   审查权限、执行工具、压缩结果、验证成功、记录 trace 并沉淀 memory。
3. Runtime 默认和 pytest demo 仍使用确定性 `RuleBasedLLM`；workspace 可选启用真实
   Kimi Code。两者实现同一个 `BaseLLM.next_response()` 契约，Kimi 在交互模式使用真实 SSE，
   故障可在尚未输出文本时脱敏回退到规则模型。
4. 最有说服力的演示是 pytest repair：初始 `1 failed, 3 passed`，经过 9 个受控工具
   步骤修复后变为 `4 passed`，同时产出 artifact、permission event、quality gate、
   JSONL trace 和 procedural memory。

## 2. 项目为什么存在

普通的 LLM CLI 往往只有“输入字符串、返回字符串”。Coding Agent 要解决的问题更复杂：

- 它如何知道当前任务属于总结、修测试还是代码审查？
- 它如何决定下一步读什么文件、运行什么命令？
- 工具参数不合法或路径越界时谁阻止执行？
- 大日志如何避免塞满上下文？
- 写文件为什么必须审批？
- 模型说“修好了”时，系统如何确认测试真的通过？
- 一次执行如何被审计和复盘？
- 哪些经验可以跨任务复用，哪些代码事实不应该长期缓存？

MiniCode 的目标是用一个规模可控的 Python 项目，把这些 Runtime 问题串成闭环。
它保留离线默认，是为了让作品集 demo 确定、便宜、可重复；同时用可选 Kimi provider 证明
真实模型的 function ToolCall 也能进入同一 Runtime 控制链。

## 3. 系统边界

### 3.1 已实现

- Typer CLI 与 `python -m minicode` 入口；
- 裸 `minicode` 多轮交互、12 条/12,000 字符短期历史、`/clear` 与真实 SSE 输出；
- RuntimeSession 服务装配；
- Slash Command 与项目指令加载；
- Query Loop + ToolUse；
- Kimi Code OpenAI-compatible provider、安全 `.env.local`、bounded retry、错误脱敏和
  RuleBasedLLM fallback；
- 5 个配置化 Skill、模型优先的渐进式 discovery 和离线词法 fallback；
- 7 个 Pydantic 参数工具；
- fail-closed ToolMetadata；
- Collaboration stage enforcement 与 pytest quality gates；
- SecurityPolicy、RiskClassifier、PermissionBroker；
- 单结果 artifact offload + 多轮 context budgeting；
- SQLite keyword memory + memory hygiene；
- JSONL trace；
- PytestFailureAnalyzer 与两个失败 demo；
- 有审批的 bounded patch preview/apply/verify 闭环；
- 逐次 ToolCall 审批与公开 Agent event；
- 覆盖单元、集成和端到端路径的 pytest 自动化测试集。

### 3.2 没有实现

- 真实 OpenAI、Claude 或 Ollama 调用；当前真实 provider 只有 Kimi Code；
- thinking block、prompt cache 或 token/cost ledger；
- 持久化聊天记录与会话恢复；
- 向量数据库或 embedding；
- 通用代码修复策略；
- 生产级 shell sandbox；
- 真正的并行工具调度；
- 独立 worker、mailbox 或生产级多 Agent；
- Claude Code 的完整五级压缩；
- 三层自愈 Memory。

面试时主动说清边界不会减分。相反，它说明你能区分“Runtime 架构原型”和“生产产品”。

## 4. 总体架构

```mermaid
flowchart TD
    User["用户任务 / Slash Command"] --> CLI["Typer CLI / Interactive Shell"]
    CLI --> ChatHistory["Bounded ConversationSession"]
    CLI --> Session["RuntimeSession"]
    Session --> Config["ProjectConfig"]
    Session --> Agent["Main Agent Query Loop"]

    Agent --> Router["SkillRouter"]
    Router --> SkillFiles[".minicode/skills"]
    Agent --> MemorySearch["MemoryStore.search_memory"]
    Agent --> Coordinator["CollaborationCoordinator"]
    Agent --> Context["ContextBuilder"]
    Agent --> Factory["LLM Provider Factory"]
    Factory --> Kimi["Kimi Code API"]
    Factory --> Rule["RuleBasedLLM / fallback"]

    Kimi --> Stream["SSE text delta / aggregated ToolCall"]
    Stream --> ToolCall["ToolCall"]
    Rule --> ToolCall
    ToolCall --> StageReview["Collaboration stage review"]
    StageReview --> Permission["PermissionBroker"]
    Permission --> Risk["RiskClassifier + SecurityPolicy"]
    Risk --> Registry["ToolRegistry"]
    Registry --> Tools["File / Shell / Test / Patch / Git"]

    Tools --> Compressor["ContextCompressor"]
    Compressor --> Artifact["ArtifactStore"]
    Tools --> Steps["AgentStep observations"]
    Steps --> Context

    Agent --> Gates["Quality gate evaluation"]
    Gates --> Trace["JSONL Trace"]
    Gates --> Result["AgentRun"]
    Result --> MemoryExtractor["MemoryExtractor on success only"]
    MemoryExtractor --> SQLite["SQLite"]
```

理解这张图的关键是：LLM 只负责提出“下一步动作”，它没有直接执行权限。动作要依次
经过协作阶段审查、权限审查和工具参数校验，结果还要经过压缩、验证和审计。

## 5. 目录职责

| 目录 | 职责 | 面试关键词 |
| --- | --- | --- |
| `minicode/runtime/` | 工作区生命周期、配置、短期会话、Slash Command、Hook、PermissionBroker | Composition Root、依赖装配 |
| `minicode/agent/` | Query Loop、公开事件、步骤状态、运行结果 | ReAct、状态机、成功语义 |
| `minicode/llm/` | BaseLLM、Kimi SSE/ToolCall、factory/fallback、离线 RuleBasedLLM | Provider 解耦、真实流式、故障回退 |
| `minicode/tools/` | 工具协议、注册表、7 个内置工具 | Tool Calling、Pydantic schema |
| `minicode/security/` | ToolMetadata、风险分类、路径与命令策略 | fail-closed、最小权限 |
| `minicode/skills/` | Skill 定义、Registry、Router | 配置化能力、召回与 rerank |
| `minicode/collaboration/` | 角色阶段、allowed tools、approval、quality gates | 中心化调度、非多 Agent |
| `minicode/context/` | ContextBuilder、预算裁剪、ArtifactStore、单结果压缩 | Context Engineering |
| `minicode/memory/` | SQLite schema、关键词检索、成功经验提取 | procedural memory、hygiene |
| `minicode/repair/` | pytest 失败结构化解析 | FailureReport、保守解析 |
| `minicode/trace/` | JSONL 事件写入 | 可观测性、审计、复盘 |
| `examples/` | 可重复的 repair 与 analysis-only demo | 作品集演示 |
| `tests/` | 单元/集成/端到端 pytest 测试 | correctness、回归保护 |

## 6. 关键数据模型

### 6.1 ToolCall

```text
name: 工具名
arguments: 结构化参数字典
```

ToolCall 是决策器与 Tool Registry 之间的协议。LLM 不返回任意 Python 函数调用，
而是返回可序列化、可审计的名称和参数。

### 6.2 ToolResult

```text
name
ok
content
data
error
raw_output_artifact_id
compressed_observation
```

`content` 是给下一轮决策看的观察文本；`data` 保存机器可读字段，例如 files、matches、
returncode、summary、failure_reports。`raw_output_artifact_id` 把压缩后的 observation
关联回完整原文。

### 6.3 LLMResponse

每一轮只有两种有效输出：

- `tool_call`：继续执行；
- `final_answer`：结束循环。

如果两者都没有，Agent 使用 ContextBuilder 的确定性 summary 兜底。
模型还携带可选的 provider、model、fallback_from 和 fallback_reason；这些字段用于 trace，
fallback reason 会脱敏，Kimi reasoning content 不进入模型。

### 6.4 AgentStep

一个 step 保存：step index、thought、ToolCall、ToolResult。所有历史步骤组成 Query
Loop 的短期状态，也是 context、quality gate、memory extractor 的共同输入。

### 6.5 AgentRun

最终返回 task、workspace、final answer、steps、trace path、success、selected skill、
候选 skill、读写 memory、permission events 和 collaboration plan。

### 6.6 FailureReport

```text
test_name
file_path
line_number
error_type
assertion_summary
```

它把 pytest 自由文本变成 repair planner 可以使用的结构化事实。

## 7. RuntimeSession：为什么要单独存在

`RuntimeSession.create()` 是项目的 Composition Root。它负责一次性创建并连接：

- workspace；
- SQLiteStore；
- SkillRegistry 与 skill metadata 同步；
- ArtifactStore；
- ProjectConfig；
- JSONLTraceLogger；
- ToolRegistry；
- LLMSettings、provider factory 和 BaseLLM 实例；
- SecurityPolicy；
- ContextBuilder 与 ContextCompressor；
- MemoryStore 与 MemoryExtractor；
- CollaborationCoordinator；
- SlashCommandRegistry；
- HookManager；
- PermissionBroker。

为什么不全部写在 `Agent.__init__`？因为 Agent 应该负责执行循环，不应该同时负责读取
配置、创建数据库、建立目录和构造所有依赖。RuntimeSession 把生命周期与业务循环分开，
也使测试可以直接替换 `agent.llm` 来模拟异常 planner。

## 8. CLI 与 Slash Command

CLI 有七组能力：

- 裸 `minicode`：进入交互会话；
- `run`：执行自然语言任务；
- `skills`：list/show/route；
- `artifacts`：list/show；
- `memory`：list/search/delete；
- `commands`：list/show。
- `llm`：status/smoke，前者只显示脱敏配置，后者绕过 fallback 检查真实 provider。

`run` 的关键参数：

- `--workspace/-w`：工作区；
- `--max-steps`：循环上限，默认与 Agent 共用 `DEFAULT_MAX_STEPS=10`；
- `--no-memory`：成功也不写长期 memory；
- `--yes/-y`：批准 workspace write。

交互模式不提供全局 `--yes`。每个可批准的 ToolCall 都显示脱敏参数摘要并默认拒绝；
`/clear` 只清空进程内 ConversationSession，不删除 SQLite Memory。Ctrl-D 或 `/exit` 退出。

Slash Command 不绕过 Agent。`/fix-pytest calculator` 会被渲染成
`fix failing pytest calculator`，之后仍经过 Skill Router、协作阶段、权限、trace 和
memory。这个设计避免维护两套执行路径。

| Slash Command | 渲染后的标准任务 |
| --- | --- |
| `/summary [args]` | `summarize this repo [args]` |
| `/fix-pytest [args]` | `fix failing pytest [args]` |
| `/review [args]` | `review current changes [args]` |
| `/docs [args]` | `write documentation suggestions [args]` |
| `/safe-shell [args]` | `run safe shell command [args]` |

## 9. ProjectConfig 与 Hooks

ProjectConfigLoader 读取：

- `.minicode/config.json`；
- `MINICODE.md`；
- `CLAUDE.md`；
- `.minicode/instructions.md`。

它检查文件解析后仍在 workspace 内，并把项目指令注入每轮 context。
`AGENTS.md` 不是 MiniCode Runtime 当前加载的指令文件；本仓库中的 `AGENTS.md` 是开发本项目时
给外部 coding agent 的约束，不能把它误说成 MiniCode 已实现的 instruction source。

`.minicode/config.json` 当前主要提供 `project_name` 和通用 `settings` 容器。除 project name 外，
任意 settings 还没有形成 feature-flag 行为，不能宣称已有完整配置系统。

HookManager 支持 `session_start`、`before_tool`、`after_tool`、`run_finish` 四个点。
当前 hook 只记录 metadata，不执行用户脚本。原因是任意脚本 hook 会绕过 Tool Registry
和 SecurityPolicy，破坏安全边界。

## 10. Query Loop 完整执行顺序

一次 `Agent.run()` 的实际顺序如下：

1. 解析 Slash Command；
2. 在 SQLite 创建 running 状态的 trace run；
3. Registry 生成只含 `name/scenario/permission` 的 compact Skill catalog；
4. Kimi 通过私有非流式请求返回注册 Skill 名或 `null`；离线直接走词法路由，选择
   unavailable 才词法 fallback，invalid 则 fail closed；
5. 选中后只展开一个完整 SkillDefinition，并取其声明与 Registry 的工具交集，Coordinator
   再按阶段收窄；
6. 命中 skill 时 MemoryStore 用任务关键词召回最多 5 条 memory；无 skill 时跳过；
7. 写 runtime、discovery、plan、memory、skill、run_started trace；
8. 进入最多 10 轮的 loop；
9. ContextBuilder 注入 compact catalog、active Skill、项目约束、Memory、plan 和 observation；
10. 只把当前/下一协作阶段可见的 Tool spec 交给 LLM；无 skill 时传空列表；
11. KimiAdapter 通过 SSE 返回完整文本或聚合完成的单个 ToolCall；显式 length/filter finish
    reason 直接失败；
12. ToolCall 先按注册 Tool 的 Pydantic schema 做 strict normalization；
13. canonical ToolCall 经过 Collaboration stage review；
14. RiskClassifier/SecurityPolicy 做参数预审；只有 `approval_required` 才询问用户；
15. PermissionBroker 使用本次调用的批准结果复审并写 SQLite + trace；
16. 允许后推进 stage、触发 before_tool；ToolRegistry 再次复审后执行，再触发 after_tool；
17. 失败 pytest 先由 PytestFailureAnalyzer 生成 FailureReport；
18. ContextCompressor 对大结果做 artifact offload；
19. 结果封装为 AgentStep，并写 tool_result 与公开 tool event；
20. Progress Guard 对稳定的只读成功或工具失败做规范化指纹；权限/协作拒绝使用专用原因；同一
    workspace 内相同调用得到相同观察时提前失败结束；`run_tests` 明确不参与；
21. 下一轮重新构建 context；
22. 循环结束后评估 collaboration quality gates；
23. 计算 failure reason 和 success；
24. 普通 Skill 的最后 Tool 若仍失败则 run 失败；只有命中 skill、成功且未禁用 memory 时才提取
    procedural memory；普通异常与取消都会回滚本轮已写 Memory；
25. 写 run_finished 与 run_finish hook；
26. SQLite trace_runs 更新为 success、failed 或 cancelled；
27. 返回 AgentRun。

这条链是整个项目最重要的面试主线。任何模块都可以放回这 27 步中定位。

## 11. Skill 系统

### 11.1 SkillDefinition

加载后的字段包括 metadata、Markdown instructions、resource base，以及
scripts/references/assets 路径清单。
Pydantic 设置 `extra="forbid"`，拼错字段不会被静默忽略。

### 11.2 五个内置 Skill

- `repo_summary`；
- `fix_pytest`；
- `code_review`；
- `write_doc`；
- `safe_shell`。

首次初始化时，它们被物化到 `.minicode/skills/<name>/SKILL.md`，并可带
`scripts/references/assets`。用户也可增加兼容 JSON 或项目支持的
简化 YAML skill。这里要诚实：YAML parser 只支持顶层 scalar 和 list，不是完整 YAML。

### 11.3 模型优先的渐进式 Discovery

首轮 discovery 请求只包含任务和 compact catalog：

```text
name + scenario(intent) + permission
```

它是独立、非流式的 control-plane 请求，不带 Runtime Tool schemas，也不会成为可执行
ToolCall。模型返回注册名称后，Registry 才加载该 Skill 的 `SKILL.md` body 和资源清单，
ContextResolver 再把它们交给预算管线。其他 Skill 仍保持 compact metadata。

必须区分三种语义：合法名称表示选中；合法 `null` 表示 no match，不进行词法补选；只有
provider/协议 unavailable 才进入词法 fallback。未知名称或畸形结构 fail closed 为无 Skill。
Trace 用 `model`、`model_no_match`、`model_invalid`、`lexical`、`lexical_fallback` 标记来源。

### 11.4 Skill Resource 与手动调用

`read_skill_resource` 只能读取 active Skill inventory 中的一个相对路径。Skill identity 不由模型
传入，而是随 `ToolExecutionRequest` 进入不可变 `ToolContext`；路径仍经过 containment、symlink、
敏感文件、大小和 UTF-8/binary 检查，并走完整权限链。结果是普通 Observation，script 不会执行。

`/skill <name> [task]` 使用 `route_source=manual`。它只跳过 discovery，不跳过 Collaboration、
Permission、Context、Trace 和 success gate。`user-invocable` 控制显式入口，
`disable-model-invocation` 只控制自动选择。

### 11.5 词法 fallback

离线模式或 model selection unavailable 时，原有两阶段路由仍保留。第一阶段 recall：

- skill name 命中：+4；
- 每个 tag 命中：+2；
- intent 词命中：+1；
- example overlap：每个 +1.5。

第二阶段 rerank：

- name：额外 +8；
- tag：每个额外 +3；
- intent：每个额外 +1.5；
- example token overlap：每个 +2；
- tool hint：每个 +1。

最后按 score 降序、name 升序排序，保证确定性。中文 tag 使用子串匹配，英文使用 token
匹配。它不是 embedding router，而是无网络时可解释、可测试的降级路径，每个候选都记录 reasons。

最高分为 `0.0` 时不再按字母顺序误选 `code_review`，而是返回 `selected_skill=None`。
这条无 Skill 路径的 collaboration tasks 和 callable tools 都为空，不召回或写入 procedural
Memory；Kimi 可以进行普通对话或根据 compact Catalog 解释 Runtime 能力。RuleBasedLLM
只能返回明确的离线能力边界，不能伪装成开放聊天模型。

## 12. LLM Provider：Kimi + RuleBased fallback

`BaseLLM.select_skill()` 定义可选的私有 discovery 接口，默认返回 unavailable 而不是扩大权限；
`BaseLLM.next_response()` 定义正常 Query Loop 接口。`LLMSettings` 安全读取 process environment 与
workspace `.env.local`，environment 优先；API Key 使用 `SecretStr`，不会进入 session state、
CLI、trace 或异常正文。

`KimiAdapter` 使用标准库 urllib 调用 `https://api.kimi.com/coding/v1/chat/completions`，并把
Tool Registry spec 转成 OpenAI function tool：

```text
MiniCode spec: name + description + args_schema
-> OpenAI tool: type=function + function{name, description, parameters}
-> Kimi canonical tool_call (stream index 0 / JSON list item 0)
-> ToolCall(name, parsed JSON arguments)
```

非交互调用保持普通 JSON response；交互调用设置 `stream=true`。SSE parser 按 `data:` 行解析，
文本 delta 立即交给终端并同步聚合为完整 final answer；ToolCall 的 name 和 arguments 分片在
Adapter 内聚合完成、校验 JSON 和已授权 Tool 名后才交给 Agent。Kimi 允许先输出公开操作前言
再发送 ToolCall；该前言不作为 final answer，也不写入 LLMResponse/Trace。若 Kimi 偶发一次
提议多个 indexed ToolCall，Adapter 只构造 index 0，并在 LLMResponse/Trace 记录其余调用的
数量；其余调用的名称和参数不会进入 Agent，也不会排队或执行。ToolCall 后继续输出文本、
未知主工具、非法索引、主参数非法 JSON、缺少 `[DONE]` 或空内容仍然 fail closed。HTTP 429、5xx、timeout/URLError
属于 transient error，在 `max_retries` 范围内重试；401/403/400 等不重试。它不保存
`reasoning_content`。

`FallbackLLM` 只捕获尚未公开输出文本的 provider adapter error，使用 RuleBasedLLM 继续同一步，
并在 LLMResponse 记录 fallback_from/reason。若已经输出部分文本，`LLMPartialStreamError`
直接结束本轮；SSE 迭代器或回调的未分类异常也会在这一边界升级为 partial stream，禁止把两个
provider 的文本拼在一起。`FallbackLLM` 本身不捕获任意 Python 编程错误。

RuleBasedLLM 仍然有重要价值：

- 保持 demo 完全离线；
- 每次工具序列可重复；
- 测试不受模型随机性影响；
- pytest demo 不依赖网络和账户额度。

Kimi 路径的边界：每轮只处理一个 ToolCall、无 token/cost ledger、无并行 ToolCall；OpenAI、
Claude、Ollama adapter 仍是占位。RuleBasedLLM 的 patch 决策仍只理解 bounded demo recipe。

## 13. Tool Registry 与七个工具

### 13.1 BaseTool

每个工具必须提供 name、description、Pydantic args schema、ToolMetadata 和 `run()`。
`invoke()` 先做 Pydantic 参数解析，任何异常都转成 `ok=False` 的 ToolResult，而不是让
整个 Agent 进程崩溃。

### 13.2 工具清单

| 工具 | 功能 | 关键结构化 data |
| --- | --- | --- |
| `list_files` | 列出 workspace 文件，跳过缓存/构建/敏感项 | files、root、truncated |
| `read_file` | 读取文本并标记 prompt injection | path、chars、truncated、prompt_injection_risk |
| `grep_code` | 正则逐文件搜索 | matches、pattern |
| `run_command` | shlex 拆分后运行安全命令 | command、cwd、returncode |
| `run_tests` | 固定运行 `python -m pytest` | command、returncode、summary |
| `apply_patch` | 单次 search/replace preview 或 apply | changed_files、applied、diff |
| `git_diff` | `ls-files`/`check-attr --all` preflight 后执行禁用 helper/submodule recursion 的固定 diff | returncode、truncated、omitted_sensitive_paths、omitted_filter_paths |

### 13.3 为什么 ToolResult 同时有 content 和 data

content 面向下一轮“阅读”；data 面向程序逻辑。比如 FailureAnalyzer 结果放在
`data.failure_reports`，这样 planner 不需要重新解析已经压缩的 pytest 文本。

### 13.4 参数上限与边界行为

| 工具 | 主要参数约束 | 容易忽略的行为 |
| --- | --- | --- |
| `list_files` | `max_files` 默认 120，范围 1–1000 | 默认跳过隐藏项、`.git`、`.minicode`、缓存、venv、build/dist 和 egg-info |
| `read_file` | `max_chars` 默认 8000，范围 1–50000 | UTF-8 错误使用 replacement character；返回完整字符数与 truncated |
| `grep_code` | `max_results` 默认 80，范围 1–1000 | 使用 Python regex；无匹配仍是 `ok=True`，非法 regex 转为 ToolResult error |
| `run_command` | timeout 默认 10 秒、最大 60；输出默认 12000、最大 50000 字符 | argv 执行，不默认启 shell；非零 return code 为 `ok=False` |
| `run_tests` | timeout 默认 30 秒、最大 180；输出默认 20000、最大 80000 字符 | 固定 executable 为 `python -m pytest`；外部 path/config、插件注入参数会在执行前拒绝 |
| `apply_patch` | path/search/replace/dry_run/description | 只替换首个 search；replace 已存在时返回 already_applied；preview 不写文件 |
| `git_diff` | 输出默认 12000、最大 50000 字符 | 只看 tracked working-tree diff；敏感路径被省略，不显示 untracked 文件 |

Pydantic 参数失败、文件不存在、非法正则、timeout 等工具级异常统一由 `BaseTool.invoke()` 转成
`ToolResult(ok=False)`；它们通常不会让整个 Agent Python 进程直接崩溃。

## 14. fail-closed ToolMetadata

默认 ToolMetadata 是：

```text
permission_level = DANGEROUS
is_read_only = false
is_concurrency_safe = false
is_destructive = false
approval_required = true
risk_profile = BLOCKED
```

含义：注册成功不等于获得执行权限。自定义工具如果忘记声明 metadata，会被阻止。

内置 profile：

- 文件工具和 git_diff：`WORKSPACE_READ`；
- run_tests：`TEST_COMMAND`；
- run_command：`SHELL_COMMAND`；
- apply_patch：`PATCH`。

`is_concurrency_safe` 只是未来信息，不代表当前已经并发执行。

## 15. 两级执行审查

### 15.1 第一级：Collaboration Stage Review

它回答：“这个工具在当前工作阶段是否应该被调用？”

例如 fix_pytest 必须按以下阶段推进：

```text
test-collect
-> source-localize
-> patch-propose
-> patch-apply (requires approval)
-> verify
```

首步直接 read_file 会被拒绝；apply patch 不能跳过 preview；未经 approval 的写阶段可在
只预览模式下跳过，但不能执行写入。阶段拒绝发生在 PermissionBroker 之前，因此不会产生
permission event，也不会触发工具。

### 15.2 第二级：Permission Review

它回答：“这个具体工具和参数是否安全？”

PermissionBroker 获取 RiskAssessment 后同时写：

- SQLite `permission_events`；
- JSONL `permission_events` trace。

Stage Review 是工作流正确性；Permission Review 是操作安全性。两者不能互相替代。

one-shot `minicode run --yes` 仍为整次自动化 run 授权；裸 `minicode` 交互模式改为每个
ToolCall 单独预审和确认，批准结果不会传播到下一次调用。绝对禁止的路径或命令不会弹确认，
防止用户通过交互提示绕过 SecurityPolicy。

这里还有一个必须说清的 trust boundary：模型/工具导致的源码写入要经过两级审查；但受信任的
Runtime 组件会直接创建 `.minicode/` 下的数据库、trace、artifact 和内置 Skill 文件。这类
runtime-owned state 当前不走 `--yes`。生产化应把状态目录与用户源码分离，或为内部状态写入建立
独立 policy，不能把当前实现描述成“workspace 中任何字节写入都经过用户审批”。

## 16. SecurityPolicy 与 RiskClassifier

### 16.1 路径安全

所有 path 先 resolve，再验证必须相对 workspace。阻止：

- `../` 越界；
- `.env*`；
- `.ssh`；
- 私钥名称；
- secret/token/credential/password 等敏感路径。

### 16.2 命令安全

命令先由 `shlex.split()` 解析。策略阻止：

- sudo；
- rm -rf；
- chmod 777；
- curl/wget pipe shell；
- dd；
- mkfs；
- shell control operators；
- home path；
- workspace 外绝对或相对路径；
- 敏感文件路径。

### 16.3 动态权限

- 固定 run_tests：COMMAND_SAFE；
- patch preview：READ_ONLY；
- patch apply：WORKSPACE_WRITE，需要 approval；
- run_command 的 pytest/version 命令可为 COMMAND_SAFE；
- 无 option 且目标经过 workspace/sensitive-path 校验的 touch/mkdir 为 WORKSPACE_WRITE；
- cp/mv/tee/pip 不进入写入白名单，approval 也不能把它们升级为可执行；
- blocked profile 或策略异常为 DANGEROUS。

`run_command` 使用窄 executable allowlist；未知 executable、显式 shell、Python
`-c` 和非 pytest Python module 默认拒绝。正常执行使用 argv 而非隐式 shell。固定 `run_tests`
还会校验外部 path/config 和插件注入参数，但仍会执行 workspace 中的 pytest 代码，因此
`COMMAND_SAFE` 只是当前 policy 分类，不代表操作系统级无副作用。

`cat`、`grep`、`rg`、`head`、`tail`、`wc`、`ls` 这类通用文件观察命令不通过
`run_command` 放行；Runtime 要求模型使用 `read_file`、`grep_code`、`list_files`，从而统一执行
workspace/sensitive-path 审查，也避免 `rg --pre` 这类“命令内部再次启动进程”的绕过。
Git 同样不从 `run_command` 放行。`git_diff` 先用 NUL 分隔的 `ls-files` 枚举 tracked paths，
逐个执行 workspace/sensitive-path 校验，并通过 `check-attr --all` 省略绑定 clean/process
filter 的文件；实际使用 `check-attr --all` 判断属性是否存在，不依赖 `unset/unspecified` 文本值。
随后只对允许路径运行禁用 ext-diff、textconv、fsmonitor、submodule recursion 和 pathspec magic
的固定 argv。这避免 `--output`、外部 helper、子模块递归和 revision/pathspec 语法扩大权限。

### 16.4 Prompt Injection

read_file 检测常见指令注入短语后，不把文件当作可信指令，而是在 observation 前增加
security warning，并在 data 中标记 `prompt_injection_risk=True`。这只是标记机制，不是
完整 prompt injection 防御系统。

## 17. Context Engineering：两层治理

### 17.1 第一层：单个 ToolResult 的 Artifact Offload

对 read_file、grep_code、run_command、run_tests：

- 不超过 4000 字符：原样进入 observation；
- 超过 4000 字符：完整原文写入 `.minicode/artifacts/<id>.txt`；
- SQLite 保存 artifact metadata；
- context 只保留 summary、最多 20 条 key lines、head、tail 和 artifact id；
- 压缩 observation 最大 4000 字符。

Key line 正则关注 error、failed、traceback、assert、warning、class、def、import、TODO
等信号。

### 17.2 第二层：多轮 Context Budgeting

ContextBuilder 总预算默认 16000 字符，最小允许 128。优先级：

1. Task、Workspace、Approved；
2. 项目指令；
3. 最多 5 条 memory；
4. collaboration plan；
5. observations。

Observations 从最新 step 向旧 step 选择，但最终恢复时间顺序。最新单条过大时保留首部
标识和尾部状态；旧 step 被丢弃时写 `[context compacted]`。trace 记录 included/dropped
step indexes、truncated 和 context_chars。

为什么不能简单 `context[:max_chars]`？因为它会保留最旧信息、丢掉最新工具结果，Agent
下一轮可能看不到刚刚发生的错误或验证状态。

## 18. SQLite 数据层

`.minicode/minicode.db` 有五张表：

| 表 | 用途 |
| --- | --- |
| `trace_runs` | run id、task、trace path、running/success/failed/cancelled、时间 |
| `skill_metadata` | skill name、description、enabled、更新时间 |
| `artifacts` | artifact id、类型、文件路径、摘要、metadata |
| `memories` | memory 内容、tags、来源 trace、confidence、时间 |
| `permission_events` | tool、权限等级、allowed、approved、原因、建议、metadata |

SQLite 负责可查询状态，JSONL 负责按时间回放事件。二者互补，而不是重复：数据库便于列表
和检索，JSONL 保留完整执行时间线。

## 19. Memory System

### 19.1 写入门禁

只有命中 Skill、`success=True` 且 `persist_memory=True` 才调用 MemoryExtractor。失败、
max_steps、no-progress、取消、阶段/权限拒绝、quality gate 失败、最终 pytest 失败和普通对话
都不写长期 memory。若 Ctrl-C 发生在 Memory 写入后的收尾阶段，本轮新写记录会按 id 删除。

### 19.2 Procedural Memory 内容

```text
Task type
Procedure: 按首次出现去重的工具序列
Failure signals: FailureReport.error_type
Outcome: 通用成功描述
Verification commands
```

不会写入 task 原文、final answer、源码路径、行号、diff 或代码片段，避免代码变更后
memory 变成错误事实。

### 19.3 检索

查询按空格拆词，至少 2 个字符；在 title/content/tags 中做包含匹配。评分：

- 每个匹配词 +3；
- confidence 最多 +1；
- 标题命中额外 +2；
- tag 命中额外 +1。

排序后返回最多 5 条注入 context。它是 keyword search，不是 embedding。

## 20. Trace System

每个 RuntimeSession 创建一个 JSONL 文件：

```text
.minicode/traces/<UTC timestamp>-<trace uuid>.jsonl
```

one-shot 命令通常只有一个 run；交互 Session 的多轮 run 追加到同一个文件，以
`payload.run_id` 对应 SQLite `trace_runs.id`。顶层 `run_id` 是该 Trace 文件的 UUID。
每行还包含 ts、event、payload。主要事件按顺序包括：

```text
slash_command_resolved (optional)
runtime_session
hook_event
collaboration_plan
memories_retrieved
skill_selected
run_started
context_built
llm_response
tool_call
collaboration_stage_reviewed
permission_events
pytest_failure_analyzed (when applicable)
tool_result
agent_loop_stopped (when no progress is detected)
collaboration_quality_gates
memories_written / memories_skipped
run_finished
```

普通异常记录 `run_failed`，SQLite run 更新为 failed；Ctrl-C 记录 `run_cancelled` 和
`run_finished(failure_reason=cancelled)`，SQLite run 更新为 cancelled。

## 21. PytestFailureAnalyzer

Analyzer 是保守的正则解析器，不尝试理解所有 pytest 插件格式。

步骤：

1. 找 `_____ test_name _____` failure header；
2. 把输出按 failure section 分段；
3. 搜索 `file.py:line: ErrorType`；
4. 抽取首个 `E assert ...`，没有则使用首个 E 行；
5. 绝对测试路径若含 `/tests/`，规范化为 `tests/...`；
6. 返回 FailureReport 列表。

为什么先分析再压缩？因为 Analyzer 需要完整 pytest 原文；完成结构化提取后，长日志可以
安全外置，FailureReport 仍留在 ToolResult.data。

## 22. pytest repair 的 9 个工具步骤

以 `examples/buggy_project` 为例：

1. `run_tests`：得到 1 failed, 3 passed；
2. Analyzer：生成 `tests/test_calculator.py`、line 24、AssertionError；
3. `list_files`：确认测试路径确实存在于 workspace；
4. `read_file(tests/test_calculator.py)`；
5. 从失败测试函数体的调用与 import 交集得到 `average`；
6. `grep_code` 搜 `def average`，定位 `buggy_math/calculator.py`；
7. `read_file` 读取候选源码；
8. `apply_patch(dry_run=True)` 生成 preview；
9. `apply_patch(dry_run=False)` 经 `--yes` 写入；
10. `git_diff` 展示实际变更；
11. `run_tests` 复测为 4 passed；
12. ContextBuilder 生成 final summary。

这里“9 个工具步骤”不计算 Analyzer，因为 Analyzer 是 run_tests 结果处理，不是独立工具；
上面的编号为了讲清分析动作展开到了 12 项。

## 23. 如何定位候选源码

RuleBasedLLM 不再固定第一步读取 calculator：

1. 取首个 FailureReport；
2. 验证 report.file_path 在 list_files 结果中；
3. 读取失败测试；
4. 提取 `from x import y` 的导入符号；
5. 找对应失败测试函数体内的调用；
6. 调用名与导入名取交集；
7. grep `^(def|class) <identifier>`；
8. 排除测试文件与 `tests/` 下定义；
9. 选择首个非测试 Python 候选。

如果任何一步失败，只输出 analysis report，不生成 patch。

## 24. Patch 为什么仍是 bounded recipe

当前只有当候选源码正好是 `buggy_math/calculator.py`，才使用：

```text
search:  return sum(values) / (len(values) + 1)
replace: return sum(values) / len(values)
```

ApplyPatchTool 只替换第一次命中；找不到 search 时拒绝；若 replace 已存在则返回
already_applied。preview 和 apply 使用相同 diff 生成逻辑。

这是刻意的安全边界：Failure Analysis 和 Source Localization 已经泛化一小步，但 Patch
Generation 没有假装能理解任意业务代码。

## 25. 第二个 analysis-only demo

`examples/buggy_discount_project` 使用：

- 包：`pricing`；
- 函数：`discount_price`；
- 测试：`tests/test_discount.py`；
- 实际：120.0；
- 期望：80.0。

MiniCode 能定位 `pricing/discount.py`，但因为没有 discount recipe，所以输出
`patch_status: not_generated`，运行失败，不写 memory。这个 demo 证明“定位逻辑不再只认
calculator”，同时证明系统遵守 patch 边界。

## 26. Collaboration Quality Gates

fix_pytest plan 声明四个 enforced gate id：

1. `initial_pytest_failure`；
2. `patch_preview_before_write`；
3. `workspace_write_approved`；
4. `final_pytest_passed`。

Evaluator 使用结构化 AgentStep 判断，不相信 final answer 文本。

一个容易忽略的案例：用户对本来已通过的项目运行 fix_pytest。旧逻辑可能因为最后一次
pytest 是绿色而判 success；现在 initial failure gate 会失败，任务不写 memory。

## 27. 成功语义与失败原因

### 27.1 普通任务

生成 final answer 且没有阶段拒绝，视为成功。

### 27.2 fix_pytest

额外要求：

- 至少有 run_tests；
- 最后 run_tests 必须通过；
- 初始 run_tests 必须失败；
- enforced quality gates 全通过；
- 没有 collaboration stage denial。

### 27.3 Failure reason

- `max_steps_exhausted`；
- `critical_verification_missing`；
- `critical_verification_failed`；
- `initial_pytest_failure_missing`；
- `collaboration_stage_denied`；
- `collaboration_quality_gate_failed`；
- `permission_denied`；
- `no_progress_unchanged_observation`；
- `cancelled`（中断事件，不返回 AgentRun）。

这些状态会写入 run_finished trace，并决定 SQLite run status 与是否允许 memory 写入。

## 28. 测试体系

| 测试文件 | 覆盖重点 |
| --- | --- |
| `test_agent.py` | Repo summary 成功链路、trace/SQLite、max steps 失败语义 |
| `test_runtime.py` | Session 装配、项目指令、Slash Command、Hook |
| `test_tools.py` | 文件、grep、shell 工具 |
| `test_security.py` | 路径、敏感文件、危险命令、approval、fail-closed metadata |
| `test_skills.py` | Skill materialization、中文路由、YAML 子集、CLI |
| `test_skill_discovery.py` | 模型选择、explicit none、invalid、离线/不可用词法 fallback |
| `test_artifacts.py` | artifact 文件、SQLite metadata、压缩、CLI |
| `test_context_builder.py` | 最新 observation 优先、预算、核心字段 |
| `test_memory.py` | CRUD、检索、成功写入、禁用、hygiene |
| `test_collaboration.py` | 阶段角色、顺序、approval、trace |
| `test_pytest_analyzer.py` | FailureReport 与路径规范化 |
| `test_fix_pytest_demo.py` | repair E2E、CLI 默认预算、失败门禁、analysis-only demo |
| `test_llm_config.py` | dotenv 安全、环境覆盖、SecretStr、provider 配置拒绝 |
| `test_kimi_adapter.py` | function schema、ToolCall/final parse、非法响应、重试 |
| `test_llm_factory.py` | provider factory、fallback metadata、Runtime/trace 脱敏 |
| `test_llm_cli.py` | redacted status 与 provider-only smoke |
| `test_agent_events.py` | 流式公开事件、逐次审批、拒绝无副作用 |
| `test_interactive.py` | 会话预算、裸 CLI、多轮历史、审批提示、Ctrl-D |

测试数量会随回归场景增长，应以 `python -m pytest --collect-only -q` 的当前输出为准。
面试时不要只报数量，要说清单元、集成、端到端各自证明什么。

## 29. 重要设计取舍

### 为什么不用 LangChain 等 Agent 框架？

项目目标是展示 Runtime 核心机制。自己实现小型 loop 能清楚说明状态、工具审查、trace 和
成功语义，避免框架替你隐藏关键步骤。

### 为什么同时保留 Kimi 和 RuleBasedLLM？

Kimi 证明真实 function ToolCall 能进入 Runtime；RuleBased 保证 pytest demo、测试和 provider
故障场景仍可离线复现。模型能力与 Runtime correctness 分开验证。

### 为什么不用向量数据库？

项目 memory 规模小，procedural 内容结构化，关键词检索简单、无索引过期、易解释。

### 为什么 SQLite + JSONL 都要？

SQLite 便于查询状态和 CLI 管理；JSONL 便于按时间回放完整执行链。

### 为什么先 stage review 再 permission review？

先判断“流程上该不该做”，再判断“操作上安不安全”。不该出现的动作无需进入权限层。

### 为什么 patch 不能直接写？

preview 让用户看到 diff；apply 要显式 approval；最后测试验证结果。三者分别解决可见性、
授权和正确性。

### 为什么 memory 不保存 final answer？

final answer 可能含代码路径、行号和 diff，这些会过期。Memory 只保存可复用流程。

### 为什么 ContextBuilder 优先最新 observation？

Agent 下一步最依赖刚执行的结果。保留旧结果、丢新结果会破坏反馈闭环。

## 30. 技术债与下一步

真实且值得承认的技术债：

- Agent.run 已接近 500 行，可逐步抽 RunState/ToolExecutor，但不能大重构；
- Agent dataclass 重复保存 Session 中的服务引用，未来可收敛为 session 或更小的依赖协议；
- RuntimeSession 会创建传入 workspace 及 `.minicode` 内部状态，缺少“路径拼错时拒绝创建”和
  runtime state 独立目录；
- RuleBasedLLM 与 patch recipe 仍紧耦合；
- Kimi 已支持 SSE 文本与 ToolCall 分片，但每轮仍只有一个 ToolCall；没有 token/cost accounting、
  协作式 cancellation 或并行 tool-call orchestration；
- FailureAnalyzer 不覆盖 collection error、fixture error 和所有插件格式；
- RiskClassifier 的 shell 策略是规则集，不是 OS sandbox；
- run_command 已使用窄 allowlist，但仍没有 sanitized env、网络/资源隔离和系统调用级 sandbox；
- Context Budget 使用字符数而非真实 token；
- project instructions 在进入 support context 前最多取 3000 字符，每条 memory content 最多取
  1200 字符；当前没有 instruction priority/override 模型；
- ToolMetadata 有 concurrency 字段，但没有 batch orchestrator；
- 其他 skill 的文本 quality gates 尚未全部机器化；
- 当前 gate 没有单独检查 `ToolResult.data.applied=True` 或非空 `git_diff`；正常 demo
  通过 stage 顺序和 E2E 断言覆盖实际写入，但生产化应增加 `patch_applied` 与
  `diff_observed` gate；
- SQLite schema 没有 migration version；
- session id、JSONL trace id 与 SQLite trace_runs id 是三个不同标识；交互会话的多轮 run 会
  复用同一 trace logger/path，后续可增加独立 turn id；
- one-shot `--yes` 仍是整次 run 的布尔授权；只有交互模式实现了逐次确认；
- 无 CI、lockfile、typing/lint gate；
- OpenAI、Claude、Ollama adapter 仍只有接口占位。

合理演进顺序：RunState 抽取 → RepairPlanner/Recipe 分离 → 更多 analyzer 用例 →
ToolOrchestrator 只读批处理 → 配置 feature flags → package/CI smoke。

## 31. 推荐代码阅读顺序

1. `minicode/agent/models.py`：先懂协议；
2. `minicode/runtime/session.py`：看服务怎么装配；
3. `minicode/agent/loop.py`：掌握主链路；
4. `minicode/llm/config.py`、`kimi.py`、`factory.py`：看真实 provider、脱敏、重试与 fallback；
5. `minicode/llm/fake.py`：看离线下一步如何决策；
6. `minicode/tools/base.py` 与 `registry.py`：看 ToolUse；
7. `minicode/security/models.py`、`risk.py`、`policy.py`：看两层安全；
8. `minicode/collaboration/coordinator.py`：看 stage 和 gate；
9. `minicode/context/compressor.py`、`builder.py`：看两层压缩；
10. `minicode/memory/extractor.py`、`store.py`：看成功经验沉淀；
11. `minicode/repair/pytest_analyzer.py`：看失败结构化；
12. `tests/test_fix_pytest_demo.py` 与 `test_kimi_adapter.py`：从两个 E2E/边界反向串联。

## 32. 术语表

| 术语 | 在 MiniCode 中的含义 |
| --- | --- |
| Runtime | 组织一次 Agent 执行生命周期的基础设施与规则 |
| Query Loop | 决策、动作、观察、再决策的循环 |
| ToolUse | LLMResponse 通过 ToolCall 请求结构化工具执行 |
| Skill | 任务能力定义和路由信号，不是独立 executor |
| Stage | Main Agent 必须遵守的角色化工具阶段 |
| Quality Gate | 运行结束时由结构化 step 验证的成功条件 |
| Permission | 对具体工具参数的风险和授权判断 |
| Artifact | 被外置保存的完整大结果 |
| Context Budget | 多轮上下文总字符预算 |
| Trace | JSONL 时间线审计记录 |
| Memory | 成功任务提炼出的可复用 procedural 经验 |
| FailureReport | pytest 失败的结构化表示 |
| Recipe | 受限、确定性的 patch search/replace 规则 |

## 33. 一句话总结每个亮点

- Runtime Session：把工作区级依赖和生命周期从 Agent loop 中解耦。
- Query Loop：以 ToolCall/ToolResult 构成可重复的决策—执行—观察闭环。
- Skill Discovery：compact metadata 让 Kimi 语义选择，active Skill 按需展开，离线用可解释词法 fallback。
- ToolMetadata：未声明安全属性的工具默认拒绝。
- Collaboration：角色阶段真正限制工具顺序，质量门禁真正限制 success。
- Security：流程正确性和操作安全性分两级审查。
- Context：大结果外置，多轮预算优先保留最新 observation。
- Memory：只从成功运行的结构化 AgentStep 沉淀不含易过期代码事实的 procedural 经验。
- Trace：一次运行的每个关键决策都有 JSONL 证据。
- Pytest Repair：FailureReport 驱动定位，preview/approval/apply/verify 关闭修复闭环。
