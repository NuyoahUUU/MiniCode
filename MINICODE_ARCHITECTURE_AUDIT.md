# MiniCode 只读架构审计报告

审计日期：2026-07-12（Asia/Shanghai）
审计范围：`/Users/sunliang/Documents/Playground/MiniCode`
审计方式：只读代码/文档检查、无缓存测试、临时副本构建、临时工作区离线 smoke；未修改现有代码、未修复问题、未提交 Git。除本报告外，本次没有向仓库写入交付物。
证据格式：`文件路径:起始行-结束行`。对“仓库不存在某实现”的判断，同时给出全仓检索结果或依赖/文档中的反证。

状态词：

- `IMPLEMENTED_AND_VERIFIED`：代码存在，且本次由测试或实际运行验证。
- `IMPLEMENTED_NOT_VERIFIED`：代码存在，但本次无运行证据。
- `PARTIAL`：存在可运行子链路，但目标能力仍有明确缺口。
- `SCAFFOLD_ONLY`：只有接口、类型、占位实现、配置或文档。
- `NOT_IMPLEMENTED`：仓库中未发现实现。
- `UNKNOWN`：证据不足。

---

## 1. Executive Summary

**一句话定位。** MiniCode 是一个 Python 本地、离线优先的 Coding Agent Runtime 原型：以 Typer CLI 为入口，以单 Agent 串行 Query Loop 为执行核心，提供显式 RunState、typed context、Skill 路由、受策略约束的内置 Tool、Kimi 适配器、SQLite Memory、Artifact 与 JSONL Trace；项目自身也明确限定它不是 Claude Code 替代品（`README.md:1-16`，`pyproject.toml:5-14`）。

**当前成熟度。** 整体为“可运行、测试较强的原型”，不是生产 Runtime。当前代码已经超出“只有 while-loop”的阶段：`RuntimeSession` 统一组装服务，`RunState`、`ToolExecutor`、`TerminationPolicy`、`ContextResolver -> ContextBudgeter -> PromptBuilder` 都是显式组件（`minicode/runtime/session.py:29-91`，`minicode/agent/state.py:30-87`，`minicode/agent/tool_executor.py:24-185`，`minicode/agent/termination.py:9-73`）。但 1,045 行的 `Agent.run` 仍直接编排 Skill、Memory、Context、模型、Tool、pytest 分析、reroute、终止和记忆写入，因此只能评为 **显式 Runtime 边界已形成、核心 orchestration 仍集中**（`minicode/agent/loop.py:49-1045`）。

**已真实完成的核心能力。** 本次正式基线为 `317 passed in 10.05s`；隔离构建成功生成 wheel/sdist；离线实际运行完成 `CLI -> Skill -> Context -> 5 次 Tool -> Termination -> Trace`，共 42 条事件。代码和测试确认：

- 显式 session/run/step/model-call/tool-call 标识符和受控 RunState 转移（`minicode/agent/state.py:8-99`；`tests/test_runtime_architecture.py:101-136`）。
- 每轮 typed context 重建、近似 token 预算、外部基础 System Prompt、动态 Tool schema 集（`minicode/agent/loop.py:373-459`；`minicode/context/models.py:10-116`；`minicode/context/budget.py:16-94`）。
- 8 个 in-process Tool、严格 Pydantic 参数校验、Collaboration/Permission/Policy 的执行前链路（`minicode/tools/registry.py:31-178`；`minicode/agent/tool_executor.py:64-185`）。
- 渐进式 Skill：metadata discovery、Kimi 严格 JSON 选择或词法 fallback、只展开选中的 `SKILL.md`、精确资源读取（`minicode/skills/discovery.py:19-157`；`minicode/skills/registry.py:30-193`；`minicode/skills/resources.py:39-274`）。
- Kimi OpenAI-compatible HTTP/SSE、严格 ToolCall 解析、有限重试与 RuleBased fallback；但没有真实 provider smoke（`minicode/llm/kimi.py:48-176`，`minicode/llm/kimi.py:192-440`）。
- 大 Tool 输出 Artifact 外置、SQLite 关键词 procedural Memory、JSONL Trace（`minicode/context/compressor.py:24-137`；`minicode/memory/store.py:252-340`；`minicode/trace/logger.py:25-70`）。

**最关键的未完成能力。** MCP 全部 `NOT_IMPLEMENTED`；没有 Resources/Prompts/transport/initialize，也没有 MCP Tool bridge。没有可恢复 checkpoint、语义会话压缩、实际 provider token usage、Trace replay、Agent Eval、多 Agent 或 Prompt Cache。OpenAI/Claude/Ollama 只是占位类（`README.md:120-122`，`minicode/llm/adapters.py:1-15`，`minicode/llm/base.py:77-92`）。

**最大风险。** `run_tests` 被归为无审批 `COMMAND_SAFE`，但它会直接运行工作区 pytest 代码，并继承当前用户的环境、网络和文件系统权限；路径参数检查并不是 OS/container sandbox（`minicode/tools/shell_tools.py:71-124`，`minicode/security/policy.py:116-211`，`README.md:741-747`）。恶意仓库测试可以在 MiniCode 权限模型之外执行任意同用户代码。其次，Tool/pytest 输出可能未经通用 secret redaction 写入 Trace 或 Artifact（`minicode/trace/logger.py:53-70`，`minicode/context/artifact_store.py:30-56`）。

**最值得做的下一项工作。** 先建立“受信执行边界”：把 `run_tests` 和任何未来脚本/MCP Tool 放入统一的隔离执行器，至少实现最小环境变量 allowlist、默认断网、受限工作目录/文件系统、资源配额、明确审批与结构化审计。没有这层边界前，不应扩展自动 Skill 脚本执行、MCP 或更广的 shell 能力。

---

## 2. Repository Baseline

### 2.1 Git 与工作树

以下是**创建本报告前**记录的基线：

| 项目 | 结果 |
|---|---|
| 绝对路径 | `/Users/sunliang/Documents/Playground/MiniCode` |
| 分支 | `main` |
| HEAD | `5149bcd30b8c1120535eafb52918bb2c316e0f95` |
| HEAD 时间/主题 | `2026-07-11T00:33:17+08:00` / `docs: plan interactive streaming chat` |
| `git status --short` | 1 个 tracked modification，50 个 untracked 顶层条目 |
| dirty | `true`，且均为审计前既有状态 |

tracked modification 是 `docs/superpowers/specs/2026-07-11-interactive-streaming-chat-design.md`；其余大部分项目内容当前未被 HEAD 跟踪。HEAD 只跟踪两份 interactive streaming 文档，因此“Git diff 很小”不能代表仓库代码没有变化。报告中的代码证据基于当前文件系统快照，而不是 HEAD 快照。

### 2.2 语言、运行时、依赖与构建

| 项目 | 当前证据 |
|---|---|
| 语言 | Python；`requires-python = ">=3.11"`（`pyproject.toml:5-14`） |
| 本次运行时 | CPython 3.12.7 |
| 包管理/构建 | pip editable install；setuptools build backend + wheel（`pyproject.toml:1-3`，`Makefile:5-9`） |
| 当前安装工具 | uv 0.11.14 可用，但仓库无 `uv.lock`，不是项目声明的唯一包管理器 |
| runtime dependencies | Pydantic `>=2.6`、Typer `>=0.12`（`pyproject.toml:11-14`）；本机为 2.13.4 / 0.25.1 |
| dev dependency | pytest `>=8.0`（`pyproject.toml:16-19`）；本机为 9.1.1 |
| stdlib 关键依赖 | SQLite、urllib、subprocess、pathlib、json |
| MCP dependency | 无 |

### 2.3 目录树（适度裁剪）

仓库没有顶层 `src/`、`skills/`、`prompts/`；实际包采用顶层 `minicode/` layout，Skills/Prompts 位于包或 `.minicode` 运行目录。

```text
MiniCode/
├── pyproject.toml
├── Makefile
├── README.md
├── MINICODE.md
├── AGENTS.md
├── .env.example
├── .env.local                  # 存在；敏感配置，本次未读取内容
├── .minicode/                  # workspace runtime state（已存在）
│   ├── minicode.db
│   ├── builtin-skills-lock.json
│   ├── artifacts/*.txt
│   ├── traces/*.jsonl
│   └── skills/
│       ├── repo_summary/{SKILL.md,assets/}
│       ├── fix_pytest/{SKILL.md,assets/,references/,scripts/}
│       ├── code_review/{SKILL.md,references/}
│       ├── write_doc/{SKILL.md,assets/}
│       └── safe_shell/SKILL.md
├── minicode/
│   ├── __main__.py, main.py, cli.py, interactive.py
│   ├── agent/{loop,state,termination,tool_executor,planner,models,events}.py
│   ├── runtime/{session,config,project_rules,permissions,conversation,hooks,commands,models}.py
│   ├── context/{models,resolver,budget,prompt_builder,builder,compressor,artifact_store}.py
│   ├── prompts/{base_system.md,provider.py}
│   ├── tools/{base,registry,file_tools,shell_tools,git_tools,patch_tools,skill_tools}.py
│   ├── skills/{models,registry,discovery,router,reroute,invocation,resources,builtin}.py
│   ├── llm/{base,config,factory,resolver,fake,kimi,adapters}.py
│   ├── memory/{models,store,extractor}.py
│   ├── security/{models,policy,risk}.py
│   ├── collaboration/{models,coordinator}.py
│   ├── repair/{pytest_analyzer.py}
│   └── trace/{logger.py}
├── tests/
│   ├── test_agent.py, test_agent_events.py, test_agent_planner.py
│   ├── test_runtime.py, test_runtime_architecture.py
│   ├── test_context_builder.py, test_artifacts.py
│   ├── test_tools.py, test_security.py, test_collaboration.py
│   ├── test_skills.py, test_skill_discovery.py, test_skill_invocation.py
│   ├── test_skill_rerouting.py, test_skill_resources.py
│   ├── test_skill_resource_tool.py
│   ├── test_memory.py, test_pytest_analyzer.py, test_fix_pytest_demo.py
│   ├── test_kimi_adapter.py, test_llm_config.py, test_llm_factory.py
│   ├── test_llm_cli.py, test_interactive.py
│   └── ...                     # 共 317 个 collected cases
├── examples/{buggy_project,buggy_discount_project,demo_task.txt}
└── docs/
    ├── design.md, project_structure.md, resume.md
    ├── audit/*.md
    ├── interview/*.md
    └── superpowers/{plans,specs}/*.md
```

### 2.4 入口、CLI 与命令

- console script：`minicode = minicode.cli:app`（`pyproject.toml:21-22`）。
- module entry：`python -m minicode` -> `minicode.__main__:app`（`minicode/__main__.py:1-5`）。
- CLI app：Typer；无子命令时启动 interactive，`run` 是 one-shot（`minicode/cli.py:20-63`，`minicode/cli.py:66-134`）。
- 主命令：`run`、`skills list/show/route`、`artifacts list/show`、`memory list/search/delete`、`commands list/show`、`llm status/smoke`（`minicode/cli.py:20-34`，`minicode/cli.py:137-391`）。
- Runtime slash commands：`/summary`、`/fix-pytest`、`/review`、`/docs`、`/safe-shell`（`minicode/runtime/commands.py:47-80`）。

项目声明/可用命令：

```bash
python -m pip install -e .
python -m pip install -e ".[dev]"
python -m minicode
python -m minicode run "summarize this repo"
pytest
make install
make test
make demo
```

仓库没有声明 lint 或 typecheck 命令，也未将 ruff/mypy/pyright 放入 dev dependencies（`pyproject.toml:16-19`，`Makefile:3-42`）。构建后端支持 `python -m build`，本次在临时副本中验证通过。

### 2.5 “文档声称”与“代码确认”

| 文档声称 | 代码确认 | 状态/偏差 |
|---|---|---|
| Runtime Session、RunState、typed context | `RuntimeSession.create` 组装服务；Agent 每轮走 Resolver/Budgeter/PromptBuilder（`minicode/runtime/session.py:54-91`；`minicode/agent/loop.py:373-459`） | `IMPLEMENTED_AND_VERIFIED` |
| Kimi + RuleBased fallback | factory 构造 Kimi/Fallback；Kimi 有 HTTP/SSE/Tool parsing（`minicode/llm/factory.py:152-172`；`minicode/llm/kimi.py:48-176`） | 代码/模拟测试已验证；真实 API `IMPLEMENTED_NOT_VERIFIED` |
| 渐进 Skill discovery | metadata-only discovery，选中后加载正文和资源 inventory（`minicode/skills/registry.py:30-59`，`minicode/skills/registry.py:107-171`） | `IMPLEMENTED_AND_VERIFIED` |
| “七个 built-in tools” | Registry 实际注册 8 个，额外为 `read_skill_resource`（`minicode/tools/registry.py:168-178`） | 文档计数已漂移；README 列表也漏该 Tool（`README.md:37-45`） |
| Artifact + 两层压缩 | 每结果压缩真实；当前 Agent 的第二层实际是 typed `ContextBudgeter`，不是 README 所说 legacy `ContextBuilder`（`minicode/context/compressor.py:31-80`；`minicode/agent/loop.py:385-419`；`tests/test_runtime_architecture.py:494-510`） | 能力存在，文档组件名漂移 |
| Keyword Memory | SQLite procedural record + substring scoring（`minicode/memory/store.py:252-340`） | `IMPLEMENTED_AND_VERIFIED`，不是向量长期知识库 |
| MCP 为未来工作 | 无依赖、无 client/transport/session 实现；文档明确为 zero server（`README.md:120-122`） | `NOT_IMPLEMENTED`，文档准确 |
| Collaboration | 只有主 Agent；Coordinator 生成角色化阶段和 gates（`minicode/collaboration/coordinator.py:13-18`） | `PARTIAL`，不是多 Agent |
| OpenAI/Claude/Ollama | 三个类仅设置 `provider_name`，基类抛 `NotImplementedError`（`minicode/llm/adapters.py:1-15`；`minicode/llm/base.py:77-92`） | `SCAFFOLD_ONLY` |

---

## 3. Actual Runtime Architecture

### 3.1 实际模块图

```mermaid
flowchart TD
    CLI["Typer CLI / InteractiveShell"] --> Agent["Agent.run orchestration"]
    Agent --> Session["RuntimeSession services"]
    Session --> Config["ProjectConfig + rules snapshot"]
    Session --> Registry["in-process ToolRegistry"]
    Session --> Stores["SQLite + Trace + Artifact"]
    Agent --> Discovery["ProgressiveSkillDiscovery"]
    Discovery --> Router["Kimi selector or lexical SkillRouter"]
    Agent --> Context["ContextResolver -> Budgeter -> PromptBuilder"]
    Context --> Model["SingleModelResolver -> RuleBased/Kimi/Fallback"]
    Model --> Agent
    Agent --> Executor["ToolExecutor"]
    Executor --> Collaboration["CollaborationCoordinator"]
    Executor --> Permission["PermissionBroker + RiskClassifier"]
    Permission --> Policy["SecurityPolicy"]
    Executor --> Registry
    Registry --> Tools["8 built-in Tools"]
    Tools --> Compressor["ContextCompressor -> ArtifactStore"]
    Agent --> Termination["TerminationPolicy + quality gates"]
    Agent --> Memory["keyword retrieval / success extractor"]
```

静态 AST import 图检测到 162 条内部模块边、**无强连通循环依赖**。这不等于边界完全健康：`agent.loop` 直接依赖约 30 个内部模块，是明显的高耦合 orchestration hub（`minicode/agent/loop.py:6-44`）。

### 3.2 组件职责事实

- `RuntimeSession`：workspace 固定、初始化 DB/Skill/LLM/Policy/Trace/Memory/Hook/Registry，session 内复用（`minicode/runtime/session.py:29-106`）。
- `Agent.run`：解析手动 Skill/slash command、建立 run、发现/激活 Skill、检索 Memory、构造 Collaboration、每轮上下文和模型调用、Tool 执行、pytest failure analysis、压缩、reroute、quality gates、记忆写入和最终状态（`minicode/agent/loop.py:96-884`）。
- `ToolExecutor`：Collaboration preflight -> 可选交互审批 -> PermissionBroker -> hook -> registry execute（`minicode/agent/tool_executor.py:64-185`）。
- `TerminationPolicy`：纯 facts -> success/failure reason；不写状态或 Trace（`minicode/agent/termination.py:25-73`）。
- `PromptBuilder`：纯 serialization，不读文件/Registry（`minicode/context/prompt_builder.py:11-57`）。

结论：核心不是“纯简单 while-loop”，而是**一个 `for range(max_steps)` 串行 loop 周围已长出显式 Runtime 组件**。但 `Agent.run` 仍是事实上的 God Orchestrator。

---

## 4. End-to-End Execution Flow

### 4.1 实际时序

```mermaid
sequenceDiagram
    participant CLI
    participant A as Agent.run
    participant RS as RunState/SQLite/Trace
    participant S as Skill discovery
    participant C as Context pipeline
    participant M as Model Adapter
    participant E as ToolExecutor
    participant P as Collaboration/Permission/Policy
    participant T as ToolRegistry/Tool
    participant X as Compressor/Artifact
    participant TP as TerminationPolicy

    CLI->>A: task, workspace, max_steps, approved/history
    A->>RS: new run_id; start_run; bind_run; RunState.start
    A->>S: manual resolve or discover(task)
    S->>M: optional private select_skill(task, compact catalog)
    S-->>A: one full active Skill or no match
    A->>A: Memory query + Collaboration plan + active Tool ceiling
    loop index 1..max_steps
        A->>RS: begin_step -> step_id + model_call_id
        A->>C: base prompt + rules + task + active skill + memory + history + observations + visible schemas
        C-->>A: ModelRequest
        A->>M: next_model_response(request, prior steps)
        M-->>A: final_answer OR at most one ToolCall
        alt final answer
            A->>A: break
        else ToolCall
            A->>RS: new tool_call_id(parent=model_call_id)
            A->>E: ToolExecutionRequest
            E->>P: stage review -> risk review -> optional approval -> permission event
            P-->>E: allowed/denied
            E->>T: normalized execute (second policy review)
            T-->>E: ToolResult
            E-->>A: ToolExecutionOutcome
            A->>X: compress; maybe create Artifact
            A->>RS: append AgentStep + trace ToolResult
            A->>A: no-progress detection; optional one Skill reroute
        end
    end
    A->>TP: facts + quality gates + final_answer_present
    TP-->>A: success/failure_reason
    A->>A: successful-run Memory extraction/write
    A->>RS: run_finished + DB finish + RunState terminal
    A-->>CLI: AgentRun
```

### 4.2 必答链路事实

1. one-shot 用户请求先进入 `minicode.cli.run`，随后调用 `Agent.create(...).run(...)`（`minicode/cli.py:66-95`）。Interactive 由 `_run_turn` 传入历史、事件与审批 callback（`minicode/interactive.py:75-96`）。
2. `Agent.run` 当前承担的职责见 3.2，明显多于“只控制 loop”。
3. 循环条件是 `for index in range(1, self.max_steps + 1)`；默认 10（`minicode/agent/loop.py:46-46`，`minicode/agent/loop.py:373-375`）。
4. 每轮重新组装：基础 prompt、runtime security、task、session 初始加载的 rules、active Skill、当前检索 Memory、conversation history、此前 Tool observations、Collaboration、Skill catalog、当前可见 Tool schemas（`minicode/agent/loop.py:373-419`；`minicode/context/resolver.py:40-270`）。
5. Adapter 返回单个 `ToolCall`；Registry 严格 normalize；ToolExecutor 执行；结果压缩后写入 `AgentStep`，下一轮由 ContextResolver 重新序列化（`minicode/agent/loop.py:481-617`）。不是 OpenAI 原生 assistant/tool message 数组回写，而是 MiniCode 自有 `steps -> observation section`。
6. 并行 ToolCall **不支持**。Kimi 只选 index 0，其余计数但不排队（`minicode/llm/kimi.py:313-336`，`minicode/llm/kimi.py:529-535`）。
7. Tool 内异常被 `BaseTool.invoke` 转为 `ToolResult(ok=False)`；普通 Skill 最后一个失败 Tool 会令 Termination 失败；外层未处理异常则记录 `run_failed` 并重新抛出（`minicode/tools/base.py:33-43`；`minicode/agent/termination.py:38-47`；`minicode/agent/loop.py:876-884`）。
8. Tool schema 格式错误在 Agent 层转为 `invalid_tool_call` 并停止；Kimi JSON/finish reason/未知 Tool 错误抛 `LLMAdapterError`，由 fallback 或外层失败处理（`minicode/agent/loop.py:481-498`；`minicode/llm/kimi.py:476-552`）。
9. 无整 run timeout。LLM 有 1-300 秒配置 timeout；Tool 分别有 timeout；`KeyboardInterrupt` 记录 cancelled；max steps 触发 `max_steps_exhausted`（`minicode/llm/config.py:18-25`；`minicode/agent/termination.py:28-32`；`minicode/agent/loop.py:867-884`）。
10. 最终模型文本可触发 break，但最终成功由 `TerminationPolicy` + Collaboration gates 决定；无 final answer 时才由 legacy `ContextBuilder.summarize` 生成摘要（`minicode/agent/loop.py:748-784`）。
11. 没有模块级 mutable singleton；但 `RuntimeSession` 是 session-scoped mutable service container，SQLite/Trace/Artifact/Skill files 是 workspace-shared persistent state。
12. 同一 interactive session 保留：session_id、同一 Trace 文件、LLM/config/rules/hooks 快照、Registry 初始化状态、SQLite Memory/Artifact；每个 run 重建 run_id、RunState、steps、active Skill、retrieved memories。Conversation 由 `InteractiveShell` 单独保留最多 12 条/12,000 chars（`minicode/runtime/conversation.py:14-40`）。

### 4.3 本次实际路径示例

在临时 Git 工作区、强制离线 RuleBased 模式执行：

```text
python3 -m minicode run "summarize this repo" --workspace <temp> --no-memory
```

实际结果：选择 `repo_summary`（lexical score 15.0），顺序调用 `list_files -> read_file(README) -> read_file(pyproject) -> grep_code -> git_diff`，最终成功；Trace 42 条事件。首轮 `run_started.available_tools` 为 5 个，说明 schema 是当前 Skill/阶段的动态子集，不是全 Registry 广播。

---

## 5. RunState and Identifier Semantics

```mermaid
flowchart TD
    Session["Session sess_*\nRuntimeSession + one trace file"] --> Run["Run run_*\ncreated -> running -> terminal"]
    Run --> Step1["Step step_* / model_* "]
    Step1 --> Tool1["ToolCall tool_*\nparent=model_*"]
    Run --> Step2["Step step_* / model_*"]
    Step2 --> Tool2["optional tool_*"]
    Tool1 --> Art["optional art_*"]
    Run --> Final["AgentRun + run_finished"]
```

| 标识符 | 定义/创建 | 生命周期/唯一性 | 持久化与传播 | 风险/测试 | 状态 |
|---|---|---|---|---|---|
| `session_id` | `RuntimeSession.create` 调 `new_session_id`（`minicode/runtime/session.py:54-71`） | 一个 Agent/interactive RuntimeSession；UUID hex 前缀 `sess_` | Trace 文件名和每条事件、AgentRun；无独立 DB session 表 | 同 session 多 run 共用 Trace，语义清楚；测试 `tests/test_runtime_architecture.py:463-491` | `IMPLEMENTED_AND_VERIFIED` |
| `run_id` | 每次 `Agent.run` 调 `new_run_id`（`minicode/agent/loop.py:128-139`） | 每 run；`run_<uuid>` | `trace_runs` 主键、Trace、Tool request、AgentRun（`minicode/memory/store.py:97-123`） | 与 DB status 双写，尚无事务统一 | `IMPLEMENTED_AND_VERIFIED` |
| `call_id` | 无通用字段 | — | — | 由 `model_call_id`/`tool_call_id` 替代；用户要求的统一 generic call ID 不存在 | `NOT_IMPLEMENTED` |
| `model_call_id` | `begin_step` 或 router 时 `new_model_call_id`（`minicode/agent/state.py:64-76`） | 一次 router/executor model call | Trace；executor model ID 在 AgentStep；router ID 仅 route result/Trace | 不发给 provider；无 usage/latency record | `IMPLEMENTED_AND_VERIFIED` |
| `tool_call_id` | ToolCall 接受后创建（`minicode/agent/state.py:78-87`） | 一次被执行/拒绝的 Tool proposal | AgentStep、Trace、Permission trace payload | `step_id` 参数在 RunState 内被丢弃，仅靠外部 payload 链接（`minicode/agent/state.py:78-84`） | `IMPLEMENTED_AND_VERIFIED` |
| `message_id` | ConversationMessage 只有 role/content（`minicode/runtime/conversation.py:9-18`） | — | — | 无消息去重、引用或持久化 ID | `NOT_IMPLEMENTED` |
| `trace_id` | PermissionEvent 字段存在，但传入的是 `self.trace.run_id`（`minicode/runtime/permissions.py:42-57`） | 实际别名为 run_id；并非独立 Trace ID | Permission DB、Memory `source_trace_id` 也使用当前 run_id（`minicode/agent/loop.py:786-793`） | 命名语义混用：Trace 文件实际按 session 创建 | `PARTIAL` |
| `artifact_id` | `art_` + 16 hex（`minicode/context/artifact_store.py:30-40`） | 一个外置文本 | 文件、Artifact DB、ToolResult、Trace | Artifact DB 无 run_id 外键；靠 ToolResult Trace 间接关联 | `IMPLEMENTED_AND_VERIFIED` |

**RunState 贯穿性判断：`PARTIAL`。** 它真实控制状态转移和 ID 分配，但不持有 steps、active Skill、budget、cancel token、deadline 或 Tool outcome；ToolExecutor/Termination 接收复制出的 facts/IDs，而不是统一 RunState。SQLite run status 与 RunState 也由 Agent 手工双写（`minicode/agent/loop.py:817-865`）。

---

## 6. Context and Prompt Assembly

### 6.1 组件与调用关系

| 组件 | 实际职责 | 状态 |
|---|---|---|
| `BaseSystemPromptProvider` | 从包资源读取 `base_system.md`（`minicode/prompts/provider.py:6-14`） | `IMPLEMENTED_AND_VERIFIED` |
| `ProjectRuleResolver` | 从 workspace root 读取 4 个固定相对路径并保留 provenance/order/authority（`minicode/runtime/project_rules.py:19-55`） | `IMPLEMENTED_AND_VERIFIED` |
| `ContextResolver` | 生成 typed candidate sections，不做预算（`minicode/context/resolver.py:17-270`） | `IMPLEMENTED_AND_VERIFIED` |
| `ContextSection`/`ResolvedContext` | source/priority/pinned/authority/provenance/token estimate/hash（`minicode/context/models.py:43-103`） | `IMPLEMENTED_AND_VERIFIED` |
| `ContextBudgeter` | pinned fail-closed；按 priority 选取；rules 可保留 32-token 片段（`minicode/context/budget.py:22-94`） | `IMPLEMENTED_AND_VERIFIED` |
| `PromptBuilder` | 分离 system/user，排除 Tool schemas 文本，把 schemas 放 `ModelRequest.tools`（`minicode/context/prompt_builder.py:19-57`） | `IMPLEMENTED_AND_VERIFIED` |
| legacy `ContextBuilder` | 仍被 RuleBased summarization/兼容路径使用，但不再为 Agent 主模型上下文预算（`minicode/context/builder.py:18-193`；`tests/test_runtime_architecture.py:494-510`） | `PARTIAL/COMPATIBILITY` |

### 6.2 Rules、顺序与异常

- 支持：`AGENTS.md`、`.minicode/instructions.md`、`MINICODE.md`、`CLAUDE.md`，顺序 10/20/30/40（`minicode/runtime/project_rules.py:22-27`）。
- 只检查 workspace root；**没有从 workspace root 到 current directory 的逐层 ancestor/descendant rule traversal**。
- `AGENTS.md`/`.minicode/instructions.md` authority 是 `PROJECT_RULE`；兼容文件是 `PROJECT_CONTEXT`。Context 中额外赋 priority 85/75 和 minimum reserve 32（`minicode/context/resolver.py:74-90`）。
- 冲突只靠顺序和 authority 呈现；没有语义 merge/冲突诊断/last-wins 规则。
- 文件缺失跳过；symlink 若 resolve 到 workspace 外跳过；无大小上限；不可读/非 UTF-8 会在 session 初始化抛异常，没有逐文件降级（`minicode/runtime/project_rules.py:29-53`）。
- Rules 在 `RuntimeSession.create` 时加载一次；每轮使用同一快照，session 内文件变更不会刷新（`minicode/runtime/session.py:65-79`）。

### 6.3 最终拼接顺序与层级

候选创建顺序：base system -> runtime security -> task -> project rules/context -> active Skill policy + full selected definition -> memories -> collaboration -> compact skill catalog -> conversation -> observations -> compatibility runtime context -> Tool schemas（`minicode/context/resolver.py:40-270`）。Budgeter 会按 priority 选择 optional section，最后恢复原创建顺序（`minicode/context/budget.py:45-87`）。

- System role：base system + runtime security + PromptBuilder 的当前 Tool policy。
- User role：其余带 `[type source authority]` 的 section。
- Tool definitions：独立放 `ModelRequest.tools`，Kimi 转成 OpenAI function schemas（`minicode/llm/kimi.py:141-176`，`minicode/llm/kimi.py:635-651`）。
- Skill summaries：compact catalog 放 user context；full body 只放 selected Skill。
- Memory：user context 的 `MEMORY` section，最多 5 条，每条 content 最多 1,200 chars（`minicode/context/resolver.py:141-163`）。
- 会话摘要：没有语义 summary section；只有 bounded raw history。
- usage：记录 section 的**估算 token**（chars/4），不是 provider usage（`minicode/context/models.py:115-116`；`minicode/agent/loop.py:437-452`）。

### 6.4 System Prompt 是否完全外置

否。基础身份/不变量已外置到 `minicode/prompts/base_system.md:1-15`，canonical executor 使用外部 `ModelRequest.system_prompt`。但仍有三类硬编码：

1. Agent 硬编码 runtime security 文本（`minicode/agent/loop.py:385-395`）。
2. PromptBuilder 硬编码 Tool policy（`minicode/context/prompt_builder.py:28-35`）。
3. Kimi Adapter 的 legacy `next_response` 自行重建 executor prompt；private Skill selector 也硬编码独立 system prompt（`minicode/llm/kimi.py:68-130`）。

### 6.5 脱敏后的实际请求结构

```json
{
  "role": "executor",
  "task": "summarize this repo",
  "system_prompt": "<base_system.md>\n\n<runtime security>\n\nOnly function tools ...",
  "user_prompt": "[task source=runtime_task authority=user_context]...\n\n[project_rule source=AGENTS.md ...]...\n\n[active_skill ...]...\n\n[observation ...]...",
  "tools": [
    {"name": "list_files", "description": "...", "args_schema": {"type": "object", "properties": {}}}
  ]
}
```

Kimi provider payload再变为：

```json
{
  "model": "<configured model>",
  "messages": [
    {"role": "system", "content": "<ModelRequest.system_prompt>"},
    {"role": "user", "content": "<ModelRequest.user_prompt>"}
  ],
  "max_tokens": 2048,
  "stream": false,
  "tools": [{"type": "function", "function": {"name": "...", "parameters": {}}}],
  "tool_choice": "auto"
}
```

结构由 `minicode/context/prompt_builder.py:19-57` 和 `minicode/llm/kimi.py:141-176` 直接确认，并由 `tests/test_runtime_architecture.py:402-442` 验证。没有 snapshot 验证完整生产 prompt 字符串；现有测试验证关键 section、authority、Kimi system/user 映射。

---

## 7. Context Compaction

### 7.1 当前实现

存在两种非语义压缩：

1. Tool 输出超过 4,000 chars：当前 `ToolResult.content` 写 Artifact，prompt 中保留 summary/key lines/head/tail，最多 4,000 chars（`minicode/context/compressor.py:24-80`，`minicode/context/compressor.py:94-124`）。注意 `read_file`/`run_tests` 等 Tool 已先按自己的 `max_chars` 截断，所以 Artifact 的“raw output”不保证是上游文件或 subprocess 的完整原始输出。
2. 每轮 context：`ContextBudgeter` 用 `ceil(chars/4)` 估算 token，pinned section 必须 fit；optional 按 priority 选取/裁剪（`minicode/context/models.py:115-116`；`minicode/context/budget.py:39-94`）。

默认 Agent 预算为 `16000/4 + provider max_tokens`，同时 output reserve 等于 provider max_tokens，因此默认输入实际约 4,000 estimated tokens（`minicode/agent/loop.py:410-415`；`minicode/context/builder.py:18-23`）。

### 7.2 逐项结论

| 问题 | 结论 |
|---|---|
| 触发条件 | 单结果字符阈值或总 context 近似 token budget；非模型 usage/轮数 |
| 压缩模型 | 无；纯规则与截断 |
| 输入/保留 | 大输出保留 key/head/tail；context 按 section priority；最新 observation priority 随 step 增加 |
| 当前目标 | Task section存在但不是 pinned，极端预算下可能被丢弃；无独立 GoalState |
| 已完成/未完成任务 | 仅从 observations/steps 间接保留；无结构化 checklist |
| 修改文件/测试/错误 | 若仍在 ToolResult 或 Artifact 引用中则可见；无专门 pin |
| Active Skills | policy 小节 pinned；完整 Skill instructions 是 optional，可能被预算丢弃（`minicode/context/resolver.py:92-139`） |
| 权限状态 | task 文本含 Approved；permission events 不作为 context section回放 |
| Artifact 引用 | 仅位于 compressed observation；该 observation 若被丢弃，引用也丢失 |
| 边界标记 | `[compressed observation]`、`[context section budget-truncated]`；有 |
| 重复执行风险 | 有；压缩不生成 completed-action ledger；no-progress 只覆盖重复 read-only observation |
| 失败降级 | pinned 超预算直接抛 `ContextBudgetExceededError`；无低成本 summarizer fallback |
| 长任务回归 | 有 budget/no-progress 单测；无长任务恢复/任务保持率 eval |
| 实际 token usage | `NOT_IMPLEMENTED`；只有估算 |
| 中断恢复 | `NOT_IMPLEMENTED`；README 也承认 sessions cannot be resumed（`README.md:734-738`） |

成熟度：当前“Artifact + section budget”作为有界原型是 `IMPLEMENTED_AND_VERIFIED`；面向目标的长任务语义压缩/恢复能力为 `PARTIAL`。

---

## 8. Tool Runtime

### 8.1 Registry、schema 与 ToolResult

`ToolDefinition` 没有独立类型；`BaseTool.spec()` 组合 name/description/Pydantic JSON Schema/immutable metadata（`minicode/tools/base.py:27-51`）。`ToolRegistry` 负责注册、严格参数 normalize、risk review 和执行，因此同时承担注册+权限入口+执行分发（`minicode/tools/registry.py:31-165`）。唯一 ToolResult 是 `minicode.agent.models.ToolResult`（`minicode/agent/models.py:13-20`）。

本次实测 Registry：8 tools，全部 schema JSON 约 5,556 chars，按 chars/4 约 1,389 tokens。实际每轮不发送全部 8 个：先取 active Skill 声明与 registered 交集，再由 Collaboration 当前/下一阶段筛选（`minicode/agent/loop.py:180-215`，`minicode/agent/loop.py:373-395`；`minicode/collaboration/coordinator.py:156-176`）。

### 8.2 内置 Tool 表

| Tool | 参数 schema 摘要 | 行为/权限 | 限制/超时 | 错误/测试 | 状态 |
|---|---|---|---|---|---|
| `list_files` | `path="."`, `max_files 1..1000`, `include_hidden` | recursive read-only；跳过 hardcoded dirs/hidden/sensitive（`minicode/tools/file_tools.py:34-37`，`minicode/tools/file_tools.py:78-114`） | 无 timeout；最多文件数 | exception -> ToolResult；`tests/test_tools.py:8-43`，security suite | `IMPLEMENTED_AND_VERIFIED` |
| `read_file` | `path`, `max_chars 1..50000` | UTF-8 replace read；prompt-injection warning；workspace/sensitive policy（`minicode/tools/file_tools.py:40-43`，`minicode/tools/file_tools.py:117-154`） | 先读完整文件再截断；无 file-size/time budget | 同上；敏感/escape tests `tests/test_security.py:45-145` | `IMPLEMENTED_AND_VERIFIED` |
| `grep_code` | regex `pattern`, `path`, `max_results 1..1000`, hidden flag | Python `re`，逐文件全文解码（`minicode/tools/file_tools.py:45-49`，`minicode/tools/file_tools.py:157-206`） | 无 `.gitignore`、binary/size/time limit | OSError skip；regex error -> ToolResult | `IMPLEMENTED_AND_VERIFIED` |
| `run_command` | command/cwd/timeout 1..60/max_chars 1..50000 | `shlex.split` + `subprocess.run(shell=False)`；allowlist/risk；通常 approval（`minicode/tools/shell_tools.py:13-68`） | capture 全输出后截断；继承 env/network | returncode；security tests | `IMPLEMENTED_AND_VERIFIED` |
| `run_tests` | path/args/timeout 1..180/max_chars 1..80000 | 固定 `python -m pytest`；无审批 `COMMAND_SAFE`（`minicode/tools/shell_tools.py:71-124`） | pytest args allowlist；非 sandbox | returncode+summary；E2E fix tests | `IMPLEMENTED_AND_VERIFIED`，安全边界 `PARTIAL` |
| `apply_patch` | path/search/replace/dry_run/description | 单次 search/replace；preview read-only，apply approval（`minicode/tools/patch_tools.py:12-88`） | 无 size/atomic/no-follow descriptor | safe no-match error；fix demo/security tests | `IMPLEMENTED_AND_VERIFIED` |
| `git_diff` | path/max_chars 1..50000 | 固定 git argv；过滤 sensitive/filter；禁 ext-diff/textconv/submodule（`minicode/tools/git_tools.py:31-165`） | 三次 subprocess 各 10s | structured counts；多项 security tests `tests/test_security.py:530-650` | `IMPLEMENTED_AND_VERIFIED` |
| `read_skill_resource` | path/max_chars 1..50000 | active Skill 从 execution context 注入；exact inventory/no-follow/50KB/binary handling（`minicode/tools/skill_tools.py:11-56`） | 不执行脚本；text only | dedicated path/symlink/TOCTOU tests | `IMPLEMENTED_AND_VERIFIED` |

用户列出的名称对照：`write_file`、`edit_file`、`glob`、`list_directory`、`load_skill` 均 `NOT_IMPLEMENTED`；`apply_patch` 是窄 edit 等价物，`list_files` 是 recursive list，`grep_code` 对应 grep。Skill loading 是内部 Registry 动作，不是 ToolCall。

### 8.3 关键问题

- built-in 与 MCP 不共享 Registry，因为 MCP 不存在。
- Active Tool Set 已实现：Skill ceiling + Collaboration stage；`is_concurrency_safe` 目前仅 metadata，不调度并行（`minicode/security/models.py:24-33`）。
- Tool 名冲突在 `register` 时抛错（`minicode/tools/registry.py:35-38`）。
- ToolResult 会直接成为 observation；workspace 内容可 prompt-inject。`read_file` 只加 warning，Runtime Policy 在模型外仍可阻止越权。
- 大输出外置 Artifact；模型没有正式 `read_artifact` Tool。若 active Skill 同时允许 `read_file`，模型理论上可推断 `.minicode/artifacts/<id>.txt` 并读取最多 50KB，但这不是完整、受类型约束的 Artifact retrieval。
- `ToolExecutor` 独立类，可单测；目前专门测试至少覆盖 Collaboration denial 不调用工具（`tests/test_runtime_architecture.py:528-550`），其余 E2E 覆盖顺序。

---

## 9. Permission and Security

### 9.1 实际权限链

```text
model ToolCall
-> strict schema normalize
-> Collaboration stage review
-> Registry risk preflight
-> optional interactive approval
-> Collaboration re-review
-> PermissionBroker / RiskClassifier
-> permission event persisted
-> ToolRegistry.execute second review
-> Tool implementation path/command checks
```

证据：`minicode/agent/tool_executor.py:64-185`，`minicode/runtime/permissions.py:22-69`，`minicode/tools/registry.py:46-93`。

### 9.2 边界结论

- 文件读写：`Path.resolve(strict=False)` 后必须 relative to workspace；`..`、外部 absolute path、外部 symlink target 被拒（`minicode/security/policy.py:19-37`）。
- 敏感路径：`.env*`、`.ssh`、key/secret/token/credential/password 类名被阻止（`minicode/security/policy.py:39-72`）。
- shell：不用 shell，裸 executable allowlist；阻止 shell interpreter、Python `-c`、sudo、rm-rf、chmod 777、curl-pipe-shell、dd/mkfs、控制符和外部 path tokens（`minicode/security/policy.py:74-115`）。
- 网络：没有 Runtime network sandbox；只是 allowlist 中没有 curl/wget。pytest/工作区 Python 代码仍可自行联网。
- MCP trust boundary：不存在。
- Skill scripts：可读取为 text resource，但不会自动执行；若未来执行必须另建 Tool（`minicode/skills/resources.py:87-118`）。
- 删除：没有 Skill delete；只有受 hash 管理的 legacy flat file 精确 `unlink`，无递归 Skill 删除（`minicode/skills/builtin.py:198-229`）。

### 9.3 风险清单

#### S-01 — HIGH — pytest 是未隔离的同用户代码执行

- **证据**：`run_tests` 直接 `subprocess.run(["python", "-m", "pytest", ...])`，继承默认环境且无 sandbox/network policy（`minicode/tools/shell_tools.py:89-102`）。
- **触发**：在不可信仓库调用 `run_tests`，或 Skill 路由让模型选择该 Tool。
- **影响**：测试/插件/conftest 可读写当前用户可访问路径、读取环境变量、联网或启动子进程；超出 workspace path 参数检查。
- **当前缓解**：pytest argv allowlist、cwd containment、最长 180s；文档承认不是 OS/container sandbox（`README.md:741-747`）。
- **建议方向**：隔离 worker、最小 env allowlist、默认断网、只读 workspace + 显式 writable overlay、进程/CPU/内存限制；不可信仓库首次 test 执行需要审批。

#### S-02 — HIGH — Trace/Artifact 无通用 secret redaction

- **证据**：Trace 原样 JSON serialization payload（`minicode/trace/logger.py:53-70`）；Artifact 原样写文本（`minicode/context/artifact_store.py:30-56`）；ToolResult/最终答案进入 Trace（`minicode/agent/loop.py:594-606`，`minicode/agent/loop.py:817-824`）。
- **触发**：pytest、允许的命令、模型或工作区文本把 secret 打到输出。
- **影响**：secret 持久化到 `.minicode/traces`、`.minicode/artifacts` 或 SQLite metadata。
- **当前缓解**：直接敏感文件读取被阻；Kimi error/API key 有局部 redaction（`minicode/llm/factory.py:144-149`）。
- **建议方向**：统一 persistence redaction pipeline；环境变量/高熵/API key pattern scrub；敏感字段 denylist；Artifact 加密/权限/TTL；Trace 默认不存全文 model/tool payload。

#### S-03 — MEDIUM — 审批不是 cryptographically/call-bound capability

- **证据**：`ApprovalRequest` 只有 tool/risk/reason/arguments_summary，没有 run_id/tool_call_id/args hash（`minicode/agent/events.py:23-28`）；审批结果是 bool（`minicode/agent/tool_executor.py:81-100`）；one-shot `--yes` 对本 run 所有请求生效（`minicode/cli.py:85-95`）。
- **触发**：外部 UI/远程审批集成、长 run 多次写入，或使用 `--yes`。
- **影响**：难以证明批准的是哪一组不可变参数；自动化批准范围过宽。
- **当前缓解**：interactive 每个可审批 ToolCall 都重新询问，且同一函数内使用已 normalize 的 call；tests 验证不复用（`tests/test_agent_events.py:67-95`）。
- **建议方向**：approval token 绑定 `session/run/tool_call_id + canonical args hash + expiry`，执行前二次核对；one-shot approval 改为明确 scope。

#### S-04 — MEDIUM — workspace Skill 是未签名的供应链/提示信任源

- **证据**：Registry 自动读取 `.minicode/skills` 中 legacy JSON/YAML 和 packages（`minicode/skills/registry.py:61-105`）；选中正文进入模型 context（`minicode/context/resolver.py:92-139`）。legacy flat 文件没有 package 的 50KB/name regex/resource 限制。
- **触发**：打开含恶意 `.minicode/skills` 的仓库并提出匹配任务。
- **影响**：可操纵 Skill routing/instructions，并诱导模型请求该 Skill 声明的 Tool；与 S-01 组合可触发无隔离 pytest。
- **当前缓解**：package symlink/path/name 校验、Tool ceiling、Collaboration/Permission/Policy 在模型外执行。
- **建议方向**：workspace Skills 默认显式信任/启用；source provenance 和 signature/lock；legacy 格式同等大小/name 限制；禁止未信任 Skill 声明 command/test capabilities。

#### S-05 — MEDIUM — 文件/grep 先全文读入、缺少资源预算

- **证据**：`read_file` 先 `read_text` 再 max_chars 截断；`grep_code` rglob 后逐文件全文解码（`minicode/tools/file_tools.py:123-136`，`minicode/tools/file_tools.py:163-194`）。
- **触发**：仓库包含巨大/特殊文件或灾难性 regex。
- **影响**：内存、CPU、延迟 DoS；binary 被 replacement decode。
- **当前缓解**：硬编码 skip dirs、max results、Tool output 截断。
- **建议方向**：stat/file-count/total-bytes/deadline；binary detection；优先受控 ripgrep；regex timeout；stream read。

#### S-06 — LOW — 普通文件 Tool 缺少 Skill resource 同等级 no-follow/TOCTOU 防护

- **证据**：apply patch 在 path resolve 后再次按 path 打开/写入（`minicode/tools/patch_tools.py:32-68`）；Skill Resource 已实现 descriptor + `O_NOFOLLOW`，形成对照（`minicode/skills/resources.py:174-211`）。
- **触发**：并发进程在检查与写入间替换内部路径/symlink。
- **影响**：同 workspace 内错误目标写入，极端竞态下边界判断与实际打开对象不一致。
- **当前缓解**：workspace resolve、敏感检查、精确 search/replace、审批。
- **建议方向**：descriptor-based no-follow read/write、fstat 校验、临时文件原子替换。

无证据支持 `CRITICAL` 级风险；S-01 需要触发 Tool 执行，不是启动即任意代码执行。

---

## 10. Skill Lifecycle

### 10.1 生命周期图

```mermaid
flowchart LR
    Sync["built-in hash sync"] --> Scan["Discovery: frontmatter/legacy metadata"]
    Scan --> Catalog["compact name/scenario/permission catalog"]
    Catalog --> Route{"Routing"}
    Route -->|Kimi available| ModelSelect["private strict JSON selection"]
    Route -->|offline/unavailable| Lexical["token/substring recall + rule score"]
    ModelSelect --> Load["Load one SKILL.md body + inventory"]
    Lexical --> Load
    Load --> Active["run-local active_skill variables + Tool ceiling"]
    Active --> Prompt["instructions injected into Context"]
    Active --> Resource["optional read_skill_resource"]
    Resource --> Tools["normal Tool pipeline"]
    Tools --> Reroute["one bounded reroute on no progress"]
```

### 10.2 Discovery

- 扫描目录只有 `<workspace>/.minicode/skills`（`minicode/skills/registry.py:18-20`）。不扫描用户级/global Skills。
- package 扫描只遍历 root 一层；每个目录必须有 `SKILL.md`；resources inventory 内部递归（`minicode/skills/registry.py:61-92`，`minicode/skills/registry.py:173-193`）。
- session create 时 `list_skills()` 做一次全量同步/加载；每次 route/list/load 又会 `_discover_sources` 重扫 metadata。`_initialized` 只缓存 built-in sync 是否执行，不缓存 catalog（`minicode/skills/registry.py:23-38`）。因此文件变化可在后续调用刷新；当前 active Skill 不会中途自动刷新。
- Package 必须 YAML frontmatter；提取 `name/description/when_to_use/allowed-tools/permission/boundary/tags/examples/disable-model-invocation/user-invocable/source`。没有 version 字段；`model_invocable` 以反向 flag 表达（`minicode/skills/models.py:6-25`；`minicode/skills/registry.py:125-165`）。
- package name regex `[a-z0-9][a-z0-9_-]{0,63}`、SKILL 50KB/500 body lines、200 resource files；但无 package aggregate byte limit（`minicode/skills/registry.py:13-17`，`minicode/skills/registry.py:131-139`，`minicode/skills/registry.py:173-193`）。
- duplicate package name 抛错；legacy flat 与同名 package 时 legacy 优先（`setdefault`），这是兼容策略而非显式 priority model（`minicode/skills/registry.py:69-92`）。

### 10.3 Routing

- **存在独立 `SkillRouter`**（`minicode/skills/router.py:17-130`）。
- Kimi 可用时，`ProgressiveSkillDiscovery` 将 compact catalog 发给 `select_skill`，返回严格 JSON name/null；不可用才 lexical fallback；offline RuleBased 直接 lexical（`minicode/skills/discovery.py:24-138`）。
- Lexical 有两阶段：name/tag/intent/example coarse recall，随后 `_score` 手写权重再次排序。它是规则 rerank，不是 BM25、embedding 或学习型 reranker（`minicode/skills/router.py:60-130`）。
- **不使用 grep**。Skill discovery 是 `Path.iterdir`/frontmatter；routing 是字符串 token/substring；grep 只作为普通 code-search Tool。
- 自动 route 只选一个 Skill；reroute 最多一次且排除已尝试 Skill（`minicode/skills/reroute.py:22-41`）。不支持同时激活多 Skill。
- should-trigger 有少量回归测试（中英文 fix/review、no match）；没有成套 should-not-trigger dataset、准确率或冲突 eval（`tests/test_skills.py:228-249`）。
- 规模瓶颈：compact catalog 全量发送/线性评分；无 Top-K/index/budget。README 也明确（`README.md:719-724`）。

### 10.4 Loading

- `load_skill` Tool：`NOT_IMPLEMENTED`。内部输入是注册 name，`load_definition(name)` 解析 source（`minicode/skills/registry.py:50-59`）。
- 选中 package 后读取完整 SKILL body、hash 和 resources path inventory，但不递归读取资源内容（`minicode/skills/registry.py:107-171`）。
- 加载结果不作为 provider tool-role 消息；进入 `active_skill` context section（`minicode/context/resolver.py:92-139`）。
- `read_skill_resource` 是后续普通 Tool；active Skill identity 来自 `ToolExecutionRequest`，模型不能传 Skill name（`minicode/agent/tool_executor.py:24-38`；`minicode/tools/skill_tools.py:29-40`）。
- 加载没有独立 token cost/cache/event；`skill_selected` 有名称，完整定义没有 `skill_loaded` Trace。
- 没有 `ActiveSkillState` 类型。active Skill 是 `Agent.run` 局部变量；reroute 可替换；context budget 后执行权限变量仍有效，但完整 instructions 可能被 prompt budget 丢弃。

### 10.5 Execution

- Skill 不是可执行对象，只是 instruction + Tool ceiling + resource inventory。
- Skill 通过模型生成内置 ToolCall；MCP Tool 不存在。
- `scripts/` 可被读取但不自动执行；不提供 script runner。
- `allowed-tools` 是 ceiling，仍经过 Collaboration/Permission/Policy/Registry。
- scope 是当前 run；每次新 run 重新路由。结束由 Agent Loop/Termination，不是 Skill object。
- Skill failure 没有独立 recovery state；只有 Tool failure、no-progress reroute、run failure。
- Trace 可定位 discovery/selected/reroute/resource loaded，但无 Skill-specific child trace。

### 10.6 安装/删除

- 用户 Skill install/uninstall/delete CLI：全部 `NOT_IMPLEMENTED`。
- 内建“安装”实为 `write_builtin_skills` 的 hash-locked workspace materialization；可迁移一个 hash-confirmed legacy flat file到 package（`minicode/skills/builtin.py:184-229`）。
- 支持来源只有 hardcoded built-ins 和用户手工放入 workspace 的 package/legacy file；无 Git/URL/registry/signature。
- 内建冲突：用户修改的 package/legacy 保留；generated hash 匹配才刷新。
- 删除只对精确 managed legacy `flat_path.unlink()`；无递归删除，因此“递归删除逃逸 Skill root”当前为 `NOT_IMPLEMENTED/NOT_APPLICABLE`。

**成熟度：** package discovery/routing/loading/resource read 为 `IMPLEMENTED_AND_VERIFIED`；execution state、可信安装、multi-Skill、规模检索为 `PARTIAL`；安装/删除命令为 `NOT_IMPLEMENTED`。

---

## 11. MCP Implementation

全仓源码/测试/依赖检索未发现 MCP client/server 实现；`pyproject.toml:11-19` 无 MCP dependency，README 明确 zero servers（`README.md:120-122`）。Kimi SSE 是模型 provider streaming，不是 MCP SSE transport。

| MCP 能力 | 状态 | 证据/说明 |
|---|---|---|
| client | `NOT_IMPLEMENTED` | 无 client/session 类型 |
| server configuration | `NOT_IMPLEMENTED` | 无配置 schema |
| stdio transport | `NOT_IMPLEMENTED` | docs 只有未来 spec，不是代码 |
| SSE transport | `NOT_IMPLEMENTED` | Kimi SSE 不属于 MCP |
| Streamable HTTP | `NOT_IMPLEMENTED` | 无 |
| initialize / protocol version | `NOT_IMPLEMENTED` | 无 handshake/capability negotiation |
| `tools/list` / cache / listChanged | `NOT_IMPLEMENTED` | 无 |
| `tools/call` / Tool bridge | `NOT_IMPLEMENTED` | 无 |
| `resources/list/read` | `NOT_IMPLEMENTED` | `read_skill_resource` 是本地 Skill Tool，不是 MCP Resource |
| `prompts/list/get` | `NOT_IMPLEMENTED` | 无 |
| notifications/reconnect/timeout/auth | `NOT_IMPLEMENTED` | 无 |
| integration/smoke tests | `NO_TEST_COVERAGE` | 无 MCP tests |

因此“所有 MCP Tool schemas 是否每轮全部发送”答案是：当前没有 MCP schemas；内置 schemas 只发送动态可见子集。

---

## 12. Memory System

| 概念 | 实现/存储 | 写入/读取/生命周期 | 检索/预算 | 状态 |
|---|---|---|---|---|
| Project Rules | workspace files；session config snapshot | 人写；session start读；跨 run但不跨 workspace | 全部作为候选，按 ContextBudgeter | `IMPLEMENTED_AND_VERIFIED`，不是 Memory DB |
| User Preferences | 无专用模型/表 | — | — | `NOT_IMPLEMENTED` |
| Session History | `ConversationSession` process memory | Interactive append；最多12条/12k chars；不持久化（`minicode/runtime/conversation.py:14-40`） | raw history、oldest drop | `IMPLEMENTED_AND_VERIFIED` |
| Conversation Summary | 无语义 summary/checkpoint | — | — | `NOT_IMPLEMENTED` |
| Project Facts | 无自动 fact model | MemoryExtractor刻意不存 code facts（`minicode/memory/extractor.py:28-58`） | — | `NOT_IMPLEMENTED` |
| Procedural Memory | SQLite `memories` | 只有成功且 selected Skill 的 run 写入；workspace-local、跨 session（`minicode/agent/loop.py:786-815`） | query substring/手写 score，最多5条 | `IMPLEMENTED_AND_VERIFIED` |
| Episodic Memory | Trace 可视为事件日志，但不进入 Memory retrieval | JSONL 跨 session文件；无 episode query | 无 | `PARTIAL` |
| Artifacts | `.minicode/artifacts` + SQLite | Tool大输出写入；跨 run持久；无 cleanup | 不自动检索 | `IMPLEMENTED_AND_VERIFIED`，lifecycle `PARTIAL` |

Memory schema 包含 scope 隐含为 workspace DB、timestamps、source_trace_id、confidence，但没有 explicit project/session scope 字段、version/invalidated_at、冲突处理或自动失效（`minicode/memory/models.py:6-26`；`minicode/memory/store.py:67-77`）。Search 对最多 1,000 条记录做 substring 匹配，按 matched terms/title/tag/confidence 排序；不是 BM25/embedding/rerank（`minicode/memory/store.py:294-320`，`minicode/memory/store.py:358-365`）。

当前所谓 Memory **不只是规则加载/会话压缩**：确实有跨 session、workspace-local 的 procedural SQLite Memory。但它不是通用长期可检索知识记忆；没有项目事实、偏好、冲突/失效、语义检索或自动 consolidation。因此目标能力为 `PARTIAL`。

---

## 13. Code and Knowledge Retrieval

| 能力 | 状态 | 证据/限制 |
|---|---|---|
| 文件名/目录搜索 | `PARTIAL` | `list_files` recursive list，非专用 filename query |
| Glob | `NOT_IMPLEMENTED` | 无 Tool |
| grep/regex | `IMPLEMENTED_AND_VERIFIED` | Python `re` + rglob（`minicode/tools/file_tools.py:157-206`） |
| ignore rules | `PARTIAL` | hardcoded dirs/hidden/egg-info；不读 `.gitignore`（`minicode/tools/file_tools.py:13-22`，`minicode/tools/file_tools.py:52-75`） |
| binary/large-file handling | `PARTIAL` | Skill resources稳健；普通 grep/read 无 binary/size preflight |
| LSP/definition/references | `NOT_IMPLEMENTED` | 无 |
| AST/dependency graph | `NOT_IMPLEMENTED` | 无 Runtime Tool；本次审计 AST 图是外部只读分析，不是产品能力 |
| embedding/BM25/learned reranker | `NOT_IMPLEMENTED` | 无依赖/实现 |
| Artifact 保存 | `PARTIAL` | 大 grep/read 输出可被 compressor 外置；无 retrieval API |
| 质量测试 | `PARTIAL` | 基础 grep/path tests；无检索 recall/precision eval |

**grep 实际使用位置：**

- Skill discovery：否。
- Skill routing：否。
- Skill loading：否。
- Skill execution：是，作为 active Skill 可声明的普通 `grep_code` Tool。
- 普通代码搜索：是。
- Skill 内参考资料：否；参考资料走 `read_skill_resource` 精确路径。

代码证据：RuleBased repo summary 和 pytest localization 明确发出 `grep_code`（`minicode/llm/fake.py:92-103`，`minicode/llm/fake.py:227-238`）；Skill Router 只做字符串 token/substring（`minicode/skills/router.py:60-160`）。

当前代码搜索应继续优先 grep/LSP：代码符号/路径需要精确、最新、可定位行号的结果，仓库改动频繁；全仓 embedding 会引入索引新鲜度、chunk/symbol 边界和精确引用问题。语义向量更适合来源明确、跨会话、自然语言较多的 Memory/Project knowledge chunks，而不是替代 grep/LSP。

---

## 14. Model Adapters

| Adapter | 请求/Tool | streaming/usage | 错误/timeout/retry | 状态 |
|---|---|---|---|---|
| `RuleBasedLLM` | 读取 task/steps/visible tools；包含 repo summary、safe shell、bounded pytest 具体 planner（`minicode/llm/fake.py:13-315`） | 无；deterministic | 无 provider error | `IMPLEMENTED_AND_VERIFIED` |
| `KimiAdapter` | canonical ModelRequest -> OpenAI-compatible messages/function tools（`minicode/llm/kimi.py:132-176`） | SSE text/tool aggregation；**不记录 usage** | timeout 1..300；重试 0..5；429/5xx transient；无 backoff（`minicode/llm/kimi.py:442-474`） | 代码/模拟测试 `IMPLEMENTED_AND_VERIFIED`；live `IMPLEMENTED_NOT_VERIFIED` |
| `FallbackLLM` | 保留 canonical request；Kimi adapter error 后 RuleBased fallback；partial stream不混合（`minicode/llm/factory.py:22-149`） | 随 primary | 局部 secret redaction | `IMPLEMENTED_AND_VERIFIED` |
| OpenAI/Claude/Ollama | 只有 provider_name | 无 | 调用基类抛 NotImplemented | `SCAFFOLD_ONLY` |
| Fake/Mock | RuleBased 是产品离线实现；tests 还有注入 transport/LLM stubs | — | — | `IMPLEMENTED_AND_VERIFIED` |

Provider 差异：Kimi 可 private model Skill selection、HTTP/SSE、strict finish reason；RuleBased 走 lexical routing并在 adapter 内包含具体工具规划。后者说明 Adapter 边界并不纯：`RuleBasedLLM` 同时承担 planner/recipe/final summarization；Kimi legacy path和 Skill selector也包含 Agent/control-plane prompt 语义（`minicode/llm/kimi.py:68-130`）。

未实现：实际 usage/token/cost、rate-limit backoff、cancel token、多模态、prompt caching、provider-neutral stop reason 字段。Ctrl-C 只由外层捕获，不是 adapter cancellation protocol。

---

## 15. Termination Policy

输入：`selected_skill, steps, gate_results, collaboration_denied, permission_denied, final_answer_present`；输出：`success, failure_reason`（`minicode/agent/termination.py:9-32`）。调用点在 loop 完成/summary 后（`minicode/agent/loop.py:748-779`）。

| 终止条件 | 当前行为 |
|---|---|
| 正常 final answer | break；再过 Policy/gates |
| 无 ToolCall/无 final | legacy summarize 后 break（`minicode/agent/loop.py:512-518`） |
| 最大轮数 | final_answer_present=false -> `max_steps_exhausted` |
| 模型 stop reason | Kimi adapter校验；不兼容直接异常，不作为 TerminationFacts |
| Tool 连续失败 | 最后失败 Tool -> `tool_execution_failed`；read-only 同 observation 3 次触发 no-progress |
| 相同 Tool/无进展 | read-only fingerprint 3 equivalent observations；`list_files` 2 redundant after frontier（`minicode/agent/planner.py:14-18`，`minicode/agent/planner.py:52-195`） |
| token budget | 不是终止策略；ContextBudgetExceeded 异常 |
| 用户取消 | KeyboardInterrupt -> cancelled Trace/DB，重新抛出 |
| timeout | Tool/provider局部；无 run deadline |
| 权限/协作拒绝 | failure priority高于 max steps |
| Adapter 异常 | outer exception -> run_failed；无 AgentRun partial return |
| context overflow | pinned overflow异常；无降级/partial result |
| loop detection | 仅 read-only repeated observation；写 Tool、不同调用的语义循环无通用检测 |

`TerminationPolicy` 本身为 `IMPLEMENTED_AND_VERIFIED`（`tests/test_runtime_architecture.py:513-525`），但目标级 termination（deadline/token/cancel/recovery/generic progress）为 `PARTIAL`。

---

## 16. Trace and Artifact System

### 16.1 事件覆盖

每条 JSONL 统一包含 `ts/session_id/run_id/event/payload`，若 payload 有 step/model/tool/parent ID则提升到顶层（`minicode/trace/logger.py:53-70`）。

| 需求事件 | 当前映射 | 状态 |
|---|---|---|
| `session_started` | `runtime_session` + optional `hook_event(session_start)`，无同名事件 | `PARTIAL` |
| `run_started` | 有 | `IMPLEMENTED_AND_VERIFIED` |
| `model_request` | 无；只有 `context_built` usage，不存最终 request结构 | `NOT_IMPLEMENTED` |
| `model_response` | `llm_response` | `IMPLEMENTED_AND_VERIFIED` |
| `tool_requested` | `tool_call` | `IMPLEMENTED_AND_VERIFIED` |
| `permission_requested` | approvable时 `approval_requested`；所有 review 为 `permission_events` | `IMPLEMENTED_AND_VERIFIED` |
| `tool_started` | UI event only；Trace无 dedicated event | `PARTIAL` |
| `tool_completed/tool_failed` | 统一 `tool_result(ok=...)` | `PARTIAL` |
| `skill_discovered/selected/loaded` | `skill_discovery`,`skill_selected`；无完整 definition loaded event | `PARTIAL` |
| `context_compacted` | `context_built(truncated/dropped)`；无 dedicated event | `PARTIAL` |
| `artifact_created` | DB row + `tool_result.raw_output_artifact_id`；无 event | `PARTIAL` |
| `run_completed` | `run_finished(success=true)` | `IMPLEMENTED_AND_VERIFIED` |
| `run_failed` | exception 有 `run_failed`；policy failure只有 `run_finished(success=false)` | `PARTIAL` |

Trace 持久化、可人工检查但无 replay engine。时间戳可近似计算相邻事件 latency；没有显式 duration/usage/cost，无法可靠拆分 provider/network/tool latency。Full payload 有路由/Tool/permission 证据，但不存 `model_request`，诊断 prompt 问题仍不完整。

### 16.2 本次真实 smoke 的脱敏 Trace 摘要

```jsonl
{"event":"run_started","session_id":"sess_<redacted>","run_id":"run_<redacted>","available_tool_count":5}
{"event":"context_built","step_id":"step_<redacted>","model_call_id":"model_<redacted>","context_tokens":4222}
{"event":"llm_response","step_id":"step_<redacted>","model_call_id":"model_<redacted>"}
{"event":"tool_call","tool_call_id":"tool_<redacted>","parent_call_id":"model_<redacted>","tool":"list_files"}
{"event":"tool_result","tool_call_id":"tool_<redacted>","tool":"list_files","ok":true}
{"event":"run_finished","run_id":"run_<redacted>","success":true}
```

### 16.3 Artifact

- 生成：compressible Tool 输出 >4,000 chars（`minicode/context/compressor.py:31-55`）。
- path/name：`.minicode/artifacts/art_<16hex>.txt`（`minicode/context/artifact_store.py:23-40`）。
- metadata：type/path/summary/timestamp + tool/args/size/lines/fingerprint；SQLite持久（`minicode/context/artifact_store.py:41-56`）。
- preview：compressed observation 的 summary/key/head/tail。
- 完整读取：CLI `artifacts show` 或 `ArtifactStore.read_text` 可读取**已存 Artifact 全文**；但它可能已被 Tool 的 `max_chars` 预截断。模型无 dedicated Tool（`minicode/context/artifact_store.py:59-70`，`minicode/cli.py:195-236`）。
- lifecycle/cleanup：无 TTL/GC/size quota；跨 session 持久。
- Trace link：ToolResult 中 Artifact ID；Artifact record没有 run/trace字段。
- 跨 context compaction：仅当包含该 observation；无 pinned Artifact reference state。

---

## 17. Test and Evaluation Evidence

### 17.1 测试分类

仓库无 pytest markers 明确区分层级；按行为归类：

- unit：RunState、Budgeter、Router、Policy、ResourceResolver、Adapter parsers。
- integration：Agent + Registry + SQLite + Trace、Skill discovery、Memory、Artifact。
- end-to-end：pytest repair demo、CLI/interactive flows。
- smoke：CLI help/status/route；本次额外做临时工作区离线 run。
- security：`tests/test_security.py` + Skill resource TOCTOU/symlink tests。
- snapshot：`NOT_IMPLEMENTED`。
- eval：`NOT_IMPLEMENTED`；现有 tests 是 deterministic assertions，不是数据集/指标评估。

### 17.2 本次命令结果

| 类别 | 完整命令 | exit | 结果/耗时 |
|---|---|---:|---|
| test（正式） | `env -u MINICODE_LLM_ENABLED -u MINICODE_LLM_PROVIDER -u MINICODE_LLM_API_KEY -u MINICODE_LLM_BASE_URL -u MINICODE_LLM_MODEL -u MINICODE_LLM_FALLBACK PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -o addopts='' -p no:cacheprovider` | 0 | `317 passed in 10.05s`；0 failed，0 skipped |
| collect | `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest --collect-only -q -o addopts='' -p no:cacheprovider` | 0 | `317 tests collected in 0.17s` |
| 环境干扰复盘 | 首次错误地设置 `MINICODE_LLM_ENABLED=false` 后执行同套件 | 1 | `314 passed, 3 failed`；均因环境变量优先级覆盖测试临时 `.env.local`；去掉覆盖后三项 `3 passed in 0.42s` |
| lint | `PYTHONDONTWRITEBYTECODE=1 python3 -m ruff check .` | 1 | `No module named ruff`；项目无 lint dependency/config，记为 `NOT_IMPLEMENTED`，不是代码 lint 失败 |
| typecheck（补充探测，非项目声明命令） | `PYTHONDONTWRITEBYTECODE=1 python3 -m mypy minicode --cache-dir <temp> --no-incremental` | 1 | `34 errors in 18 files (checked 72 source files)`；主要为 Tool override variance、dict/object narrowing、provider property override、Run/Context typing |
| build（临时副本） | `python3 -m build --outdir <temp>/dist` | 0 | 成功生成 `minicode-0.1.0.tar.gz`、`minicode-0.1.0-py3-none-any.whl`，约 6.25s |
| CLI help/route | `python3 -m minicode --help`; `MINICODE_LLM_ENABLED=false python3 -m minicode skills route '帮我修复 pytest 报错' --workspace .` | 0 | route 选择 `fix_pytest`, score 22.5 |
| E2E offline smoke | `MINICODE_LLM_ENABLED=false python3 -m minicode run 'summarize this repo' --workspace <temp> --no-memory` | 0 | 5 Tool steps，run success，42 Trace events |
| diff check | `git diff --check` | 0 | 无 whitespace error；只检查 tracked diff |

### 17.3 能力—测试矩阵

| 能力 | 主要测试证据 | 覆盖判断 |
|---|---|---|
| Agent Loop | `tests/test_agent.py:318-1068`；fix E2E | 强，但无真实 provider长任务 |
| RunState/IDs | `tests/test_runtime_architecture.py:101-136`, `:463-491` | 强 |
| PromptBuilder/Context | `tests/test_runtime_architecture.py:139-460` | 强关键结构；无完整 snapshot |
| ProjectRuleResolver | `tests/test_runtime_architecture.py:139-200` | 顺序/provenance/authority；缺 unreadable/huge/nested rules |
| ToolExecutor | `tests/test_runtime_architecture.py:528-564` + Agent events | denial/顺序；缺每种异常/timeout统一 contract |
| TerminationPolicy | `tests/test_runtime_architecture.py:513-525` + `tests/test_fix_pytest_demo.py:210-367` | 关键 gates；缺 deadline/token/generic loop |
| Skill discovery/routing/loading | `tests/test_skill_discovery.py`, `tests/test_skills.py` | 强 deterministic 回归；无 eval dataset |
| Skill installation | built-in materialization/migration tests `tests/test_skills.py:15-225` | 仅 built-in sync；用户 install `NO_TEST_COVERAGE` |
| Skill path safety | `tests/test_skill_resources.py:67-216`, `tests/test_skills.py:198-225` | 强 |
| MCP init/list/call | 无 | `NO_TEST_COVERAGE` / `NOT_IMPLEMENTED` |
| Context compaction | `tests/test_context_builder.py`, `tests/test_artifacts.py`, budget tests | 当前规则强；长任务保持/恢复无覆盖 |
| Artifact externalization | `tests/test_artifacts.py:22-121` | write/compress/trace/CLI；无 cleanup/retrieval by model |
| Permissions/Security | `tests/test_security.py:45-650`, `tests/test_agent_events.py` | 规则层很强；无 OS sandbox/adversarial pytest |
| Adapter conversion | `tests/test_kimi_adapter.py`, `tests/test_runtime_architecture.py:402-460` | parser/stream/retry强；live auth/rate limit无 |

### 17.4 Eval 现状

Skill trigger/no-trigger 有单测示例，但没有独立 eval set、runner、aggregate metrics 或 model comparison。多 Skill 冲突、工具选择准确率、参数正确率、task completion、权限违规率、无进展率、token 成本、轮数、延迟、compact保持率均 `NOT_IMPLEMENTED`。

现有 Trace 足以离线派生：ToolCall/成功率、轮数、permission denial、no-progress、粗略 wall-clock latency、route source。无法可靠计算：provider token/cost（无 usage）、任务正确率（无 ground truth）、context compact 前后保持率（无 eval labels）、完整 model request 重放（无 request event）。本次不新增 Eval。

---

## 18. Module Boundaries and Technical Debt

### 18.1 依赖方向

```mermaid
flowchart LR
    CLI --> Agent
    Agent --> RuntimeSession
    Agent --> Skills
    Agent --> Context
    Agent --> LLM
    Agent --> ToolExecutor
    ToolExecutor --> Collaboration
    ToolExecutor --> Permissions
    ToolExecutor --> ToolRegistry
    ToolRegistry --> Tools
    Tools --> SecurityPolicy
    Context --> Models
    LLM --> Models
    Memory --> SQLite
    Trace --> JSONL
```

检查结果：

1. Agent 依赖 `BaseLLM` 抽象和 `SingleModelResolver`，不直接依赖 Kimi concrete；正确。
2. ToolExecutor 不依赖 CLI；正确。
3. Kimi adapter 依赖 PromptProvider，RuleBased adapter 依赖 ContextBuilder/Planner；Adapter 仍混入 Agent 级语义（`minicode/llm/fake.py:7-10`）。
4. PromptBuilder 不读文件；正确。
5. ProjectRuleResolver 可独立测试；正确。
6. ToolRegistry 同时注册、normalize、权限 review、execute；职责偏宽。
7. Memory DB 与 rules/session history 已分离；正确，但 `SQLiteStore` 同时存 trace run/artifact/memory/permission/skill metadata。
8. CLI 主要做 I/O/组装，无核心 loop；正确。
9. AST 检测无 import cycles。
10. `Agent.run` 是主要 God Object；`Agent` dataclass 也复制 RuntimeSession 多数 service refs（`minicode/agent/loop.py:49-68`）。
11. prompt/context 有 typed 新路径 + legacy ContextBuilder + Kimi legacy wrapper，存在重复 assembly 风险。
12. ToolResult 类型唯一；正确。
13. 类型边界仍不干净：本次 ad hoc mypy 34 errors，尤其 BaseTool override、object/dict narrowing、LLM property override。

### 18.2 主要技术债

- `Agent.run` 直接 new `ContextResolver/ContextBudgeter/PromptBuilder/ToolExecutor/TerminationPolicy`，难以替换策略或构造完整 Runtime test fixture（`minicode/agent/loop.py:373-419`，`:549-559`，`:765-778`）。
- `ContextBuilder` 主预算已废弃但仍承担 final summarize 和 RuleBased adapter逻辑；README仍把它描述为第二层 budget，发生文档/代码漂移。
- `RunState` 不是完整 execution state；active Skill/reroute/permission/steps是散落局部变量。
- Trace/Artifact/Memory schema 没有一致 foreign-key identity graph；`trace_id` 实际 alias run_id。
- ToolRegistry 没有 capability source namespace，未来接 MCP 时名称冲突/信任/权限不可直接扩展。
- 无正式 lint/typecheck gate；当前 runtime tests通过不代表静态边界健全。

---

## 19. Target Architecture Gap Analysis

| 能力 | 当前状态 | 代码证据 | 测试证据 | 主要缺口 | 优先级 |
|---|---|---|---|---|---|
| 显式 Agent Runtime | `PARTIAL` | Session/RunState/Executor/Policy已拆（`minicode/runtime/session.py:29-91`） | runtime architecture tests | Agent.run orchestration集中 | P1 |
| 可靠 Agent Loop | `PARTIAL` | max steps、fail/cancel、no-progress | Agent/fix tests强 | run deadline/token/cancel token/general loop/recovery | P1 |
| 分层 Context Runtime | `IMPLEMENTED_AND_VERIFIED` | typed sections/authority/budget/request | context tests强 | actual usage、full prompt snapshot、refresh | P1 |
| 渐进 Skill 加载 | `IMPLEMENTED_AND_VERIFIED` | metadata -> one full body -> resource | Skill tests强 | active lifecycle/cache/multi-Skill | P2 |
| 动态 Capability Discovery | `PARTIAL` | Skill Tool ceiling + stage visible set | collaboration tests | 只有固定内置 Tool，无 namespaced provider capabilities | P2 |
| MCP Client | `NOT_IMPLEMENTED` | 无 | 无 | 全协议栈 | P2 |
| 权限与 Sandbox | `PARTIAL` | rule policy强 | security tests强 | OS/process/env/network isolation | P0 |
| 长期 Memory | `PARTIAL` | SQLite keyword procedural | memory tests | facts/preferences/scope/conflict/expiry/semantic retrieval | P2 |
| Context Compaction | `PARTIAL` | artifact + rule budget | tests | semantic summary/checkpoint/recovery/usage | P1 |
| Artifact 管理 | `PARTIAL` | file + DB + preview | artifact tests | formal read Tool、run link、quota/GC/TTL | P2 |
| Trace 与 Replay | `PARTIAL` | JSONL linked IDs | trace tests + smoke | model_request/usage/durations/replay/redaction | P1 |
| Agent Eval | `NOT_IMPLEMENTED` | 无 | 无 | dataset/runner/metrics | P3 |
| 多 Agent | `NOT_IMPLEMENTED` | Coordinator明确主 Agent执行 | collaboration tests | workers/protocol/state | DEFER |
| Hooks | `SCAFFOLD_ONLY` | metadata-only recorded hooks（`minicode/runtime/hooks.py:18-60`） | runtime hook test | 不执行 extension | P3 |
| Prompt Cache | `NOT_IMPLEMENTED` | 无 | 无 | provider cache keys/metrics/invalidation | DEFER |

---

## 20. Prioritized Recommendations

### P0 — 建立隔离执行器和统一持久化脱敏边界

1. 把 pytest/command/future script/MCP call 统一到 ExecutionSandbox 接口。
2. 环境变量默认空白/allowlist，网络默认 deny，workspace 只读挂载 + 审批写 overlay。
3. 所有 Tool/Model payload 在进入 Trace/Artifact/DB 前经过同一 redactor。
4. Approval capability 绑定 call ID 和 canonical args hash。

### P1 — 收紧 Runtime orchestration 与可恢复状态

1. 将 `Agent.run` 的 route activation、context turn、tool turn、finalization 拆成纯/可测 Runtime services，但保持现有接口兼容。
2. 扩展 RunState 为 RunContext：deadline、active Skill、step ledger、artifact refs、permission state、termination reason。
3. Trace 增加脱敏 `model_request` metadata、provider usage、duration、compaction/checkpoint events。
4. 先做结构化 checkpoint/summary contract，再谈模型 semantic compaction。
5. 把 mypy 纳入 dev dependency/config，先消除 34 个现有错误，不要求大重构。

### P2 — Capability/Memory/Artifact 后续

1. ToolRegistry 引入 namespaced capability identity 和 source/trust metadata，为 MCP 做准备。
2. Artifact 增加 formal `read_artifact`（range/size/type）、run link、quota/TTL/GC。
3. 对 procedural/project knowledge memory 引入 BM25 + embedding + rule/learned rerank，前提是先有 scope/source/timestamp/invalidated_at。
4. Skill 数量达到数百前，不急于为当前 5 个 built-in 构建向量路由。

### P3/DEFER — 现在不应做

- 不应在 sandbox 前执行 Skill scripts 或扩大 shell allowlist。
- 不应在 namespaced capability/permission contract 前接大量 MCP servers。
- 不应把全仓代码默认向量化来替代 grep/LSP。
- 不应现在做多 Agent；单 Agent Runtime state、Trace、termination 仍需先收紧。
- 不应做 Prompt Cache；没有真实 usage/稳定 request identity 时收益不可测。
- 不应扩展更多 provider 占位类；先把 Kimi canonical path、usage、cancellation、live smoke做好。

---

## 21. Direct Answers to Key Questions

1. **核心是简单 while-loop，还是显式 Runtime？** 已形成显式 Runtime 边界，但执行核心仍是单 Agent 的 bounded `for` loop；结论 `PARTIAL`，不是纯 loop，也不是完整 Runtime。
2. **Agent.run 还承担哪些不该承担的职责？** Skill invocation/discovery/activation、Memory query/write、Collaboration plan、Context assembly、ToolExecutor构造、pytest-specific analysis、Artifact compression、reroute、quality gates、DB/Trace finalization。
3. **RunState 是否真正贯穿？** 部分。状态与 ID 真使用，但 steps/skill/permissions/deadline 不在 RunState，组件接收复制 facts。
4. **session_id、run_id、call_id 是否统一？** session/run清晰；generic call_id不存在；model/tool call分开；trace_id实际别名run_id，尚未完全统一。
5. **System Prompt 是否完全从 Adapter 剥离？** 否。canonical executor基础 prompt外置；legacy Kimi path、Skill selector、Tool policy/runtime security仍硬编码。
6. **Project Rules 是否参与每次模型上下文？** 是，session start加载一次，随后每轮作为 typed sections进入预算；session中途不刷新。
7. **Skill 路由由什么完成？** Kimi可用时 private strict JSON selector；offline/不可用时独立 SkillRouter 的词法召回+手写权重二次排序。
8. **Skill 路由是否使用 grep？** 否。
9. **grep 实际在哪？** 普通 code search，以及 repo_summary/pytest localization Skill execution；不在 discovery/routing/loading/reference读取。
10. **是否有独立 SkillRouter？** 有，`minicode/skills/router.py`。
11. **是否使用向量、BM25、reranker？** 无向量/BM25/学习型 reranker；有规则 `_score` 二次排序，可称 deterministic rule rerank。
12. **Skill 是否支持完整目录 Bundle？** 支持 `SKILL.md + scripts/references/assets`，但顶层只允许这四类；资源内容按需读，脚本不执行。
13. **Skill 安装是否有路径/供应链风险？** 无用户安装命令；package path安全较强，但 workspace/legacy Skill 未签名、自动参与路由，是供应链信任风险。
14. **Skill 加载后有生命周期状态？** 没有 `ActiveSkillState`；只有 run 局部 active variables 和 Trace名称。
15. **压缩后 Active Skill 是否有效？** Tool授权变量仍有效；pinned policy有效；完整 instructions 是 optional，极端预算下可能从模型 prompt 丢失。
16. **所有 MCP Tool schema 是否每轮全发？** 没有 MCP。内置 Tool schema只发当前 Skill/Collaboration阶段可见子集。
17. **MCP 支持 Tool/Resource/Prompt 哪些？** 全部不支持。
18. **Memory 是长期记忆还是规则/摘要？** 有真实跨session procedural SQLite keyword Memory；但不含通用长期事实/偏好/语义检索。Rules/history是另一路。
19. **最适合 BM25 + embedding + rerank 的数据？** 有 provenance/scope/timestamp/失效字段的 procedural Memory 与自然语言 Project Knowledge chunks；不是当前全仓代码。
20. **代码搜索为何仍优先 grep/LSP？** 精确路径/符号/行号、实时新鲜度、可解释性更好；embedding索引易陈旧且不擅长精确引用。
21. **最大的三个正确架构决策？** typed context authority/budget；Tool执行与模型提案分离并双重policy review；显式IDs+Trace/Artifact/成功后Memory的可审计链。
22. **最严重三个架构问题？** Agent.run God orchestration；RunState/compaction不可恢复且usage不真实；Capability Registry固定、MCP/namespace/replay缺失。
23. **最严重三个安全问题？** 未隔离pytest代码执行；Trace/Artifact无通用secret redaction；审批不绑定不可变call且workspace Skill未签名（后两项为MEDIUM，首项HIGH）。
24. **下一阶段实施顺序？** P0 sandbox+redaction+call-bound approval -> P1 Runtime state/orchestration/Trace usage/checkpoint -> P2 namespaced capability/MCP基础与Memory/Artifact lifecycle -> P3 eval；多Agent/cache延后。
25. **哪些现在不该做？** 自动Skill脚本、扩大shell、批量MCP、多Agent、全仓向量化、Prompt Cache、更多provider占位。

---

## 22. Evidence Index

| 主题 | 主证据 |
|---|---|
| CLI/入口 | `pyproject.toml:21-22`; `minicode/cli.py:20-134`; `minicode/__main__.py:1-5` |
| Runtime/Loop | `minicode/runtime/session.py:29-106`; `minicode/agent/loop.py:96-884` |
| RunState/IDs | `minicode/agent/state.py:8-99`; `tests/test_runtime_architecture.py:101-136` |
| ToolExecutor/Termination | `minicode/agent/tool_executor.py:24-253`; `minicode/agent/termination.py:9-73` |
| Context/Prompt | `minicode/context/models.py:10-116`; `minicode/context/resolver.py:17-276`; `minicode/context/budget.py:16-153`; `minicode/context/prompt_builder.py:11-57` |
| Rules | `minicode/runtime/project_rules.py:10-55`; `minicode/runtime/config.py:27-63` |
| Tools | `minicode/tools/registry.py:31-178`; `minicode/tools/file_tools.py:34-206`; `minicode/tools/shell_tools.py:13-124`; `minicode/tools/patch_tools.py:12-88`; `minicode/tools/git_tools.py:13-191` |
| Security | `minicode/security/policy.py:12-331`; `minicode/security/risk.py:26-273`; `minicode/runtime/permissions.py:15-70` |
| Skills | `minicode/skills/registry.py:13-276`; `minicode/skills/discovery.py:19-163`; `minicode/skills/router.py:17-161`; `minicode/skills/resources.py:39-274` |
| Adapters | `minicode/llm/base.py:26-92`; `minicode/llm/factory.py:22-172`; `minicode/llm/kimi.py:48-741`; `minicode/llm/fake.py:13-448` |
| Memory | `minicode/memory/models.py:6-26`; `minicode/memory/store.py:23-365`; `minicode/memory/extractor.py:7-119` |
| Trace/Artifact | `minicode/trace/logger.py:25-70`; `minicode/context/artifact_store.py:14-82`; `minicode/context/compressor.py:24-137` |
| Tests | `tests/test_runtime_architecture.py`; `tests/test_security.py`; `tests/test_skill_discovery.py`; `tests/test_kimi_adapter.py`; `tests/test_agent.py` |

---

## Machine-Readable Summary

```json
{
  "repository": {
    "path": "/Users/sunliang/Documents/Playground/MiniCode",
    "branch": "main",
    "head": "5149bcd30b8c1120535eafb52918bb2c316e0f95",
    "dirty": true
  },
  "verification": {
    "test": "IMPLEMENTED_AND_VERIFIED",
    "lint": "NOT_IMPLEMENTED",
    "typecheck": "PARTIAL",
    "build": "IMPLEMENTED_AND_VERIFIED"
  },
  "capabilities": {
    "run_state": "PARTIAL",
    "tool_executor": "IMPLEMENTED_AND_VERIFIED",
    "termination_policy": "IMPLEMENTED_AND_VERIFIED",
    "project_rules": "IMPLEMENTED_AND_VERIFIED",
    "context_compaction": "PARTIAL",
    "skills": "IMPLEMENTED_AND_VERIFIED",
    "mcp": "NOT_IMPLEMENTED",
    "memory": "PARTIAL",
    "artifacts": "PARTIAL",
    "tracing": "PARTIAL",
    "evals": "NOT_IMPLEMENTED"
  },
  "skill_routing": {
    "actual_mechanism": "Kimi strict JSON model selection; offline or unavailable provider uses deterministic lexical recall plus rule-weighted rerank",
    "uses_grep": false,
    "uses_bm25": false,
    "uses_embeddings": false,
    "uses_reranker": true
  },
  "top_strengths": [
    "Typed context authority, provenance, budgeting, and provider-neutral ModelRequest",
    "Strict Tool schemas with staged collaboration and defense-in-depth permission review",
    "Explicit execution identifiers with tested Trace, Artifact, and procedural Memory paths"
  ],
  "top_architecture_gaps": [
    "Agent.run remains a large orchestration hub",
    "Run state, compaction, usage accounting, checkpointing, and recovery are incomplete",
    "No namespaced dynamic capability layer, MCP client, or Trace replay"
  ],
  "top_security_risks": [
    "Unsandboxed pytest executes workspace code with user-process privileges",
    "Trace and Artifact persistence lacks a universal secret-redaction boundary",
    "Approvals are not bound to immutable call identity and workspace Skills are unsigned trust inputs"
  ],
  "recommended_next_phase": [
    "Build a sandboxed execution boundary for tests, commands, scripts, and future MCP Tools",
    "Add persistence redaction and call-bound approval tokens",
    "Consolidate Runtime orchestration and checkpointable RunState before expanding capabilities"
  ]
}
```
