# MiniCode 项目事实审计

> 历史快照说明：本文主体记录 2026-07-06 的初始审计，部分测试数量、pytest
> 定位流程和架构缺口已被后续实现取代。当前简历证据与可演示状态以
> `docs/audit/RESUME_EVIDENCE_MATRIX.md` 为准；当前架构全景与面试口径见
> `docs/interview/MINICODE_TECHNICAL_HANDBOOK.md`。例如本文第 4 节第 7 项的
> max-steps 假成功问题已修复，当前测试数已从 45 增至 313，并新增真实 Kimi Code
> provider；本文后续“外部 adapter 只有占位”的陈述只代表历史基线。

审计日期：2026-07-06

审计范围：仅审计 `/Users/sunliang/Documents/Playground/MiniCode`。已读取 `AGENTS.md`、`README.md`、`MINICODE.md`、`pyproject.toml`、`Makefile`、入口文件、测试目录、示例项目和 `minicode/` 核心源码。未修改业务代码。

## 1. 项目定位

MiniCode 是一个本地、离线优先的轻量级 AI Coding Agent Runtime 原型，主要面向作品集、简历和面试展示，而不是生产级 Claude Code 替代品。README 明确描述其目标是“小到能解释、完整到能运行、默认离线”，并强调使用确定性的 `RuleBasedLLM`，无需 OpenAI、Claude、Ollama 或网络访问（`README.md:3`, `README.md:5`, `README.md:12`）。`MINICODE.md` 也要求保持小型、确定性、易解释，并保留 Query Loop + ToolUse 主路径（`MINICODE.md:3`, `MINICODE.md:9`, `MINICODE.md:10`）。

项目展示的核心运行链路是：

```text
task -> skill routing -> memory retrieval -> tool use -> observation compression
-> patch proposal -> permission review -> test verification -> trace + memory
```

该链路在 README 中作为核心 runtime loop 展示（`README.md:7` 到 `README.md:10`），在 `Agent.run()` 中由 skill routing、collaboration plan、memory retrieval、context build、LLM/tool loop、permission review、tool execution、context compression、trace 和 memory write 串联实现（`minicode/agent/loop.py:92` 到 `minicode/agent/loop.py:324`）。

## 2. 技术栈和运行方式

技术栈：

- Python `>=3.11`，打包后端为 `setuptools.build_meta`，依赖 `pydantic>=2.6` 和 `typer>=0.12`，开发依赖为 `pytest>=8.0`（`pyproject.toml:1` 到 `pyproject.toml:19`）。
- CLI 使用 Typer，入口脚本 `minicode = "minicode.cli:app"`（`pyproject.toml:21`, `pyproject.toml:22`）。
- 数据持久化使用标准库 `sqlite3`，SQLite 文件位于 workspace 的 `.minicode/minicode.db`（`minicode/memory/store.py:23` 到 `minicode/memory/store.py:30`）。
- Trace 使用 JSONL 文件，路径位于 `.minicode/traces/`（`minicode/trace/logger.py:31` 到 `minicode/trace/logger.py:46`）。
- 测试运行使用 pytest；命令封装由 `RunTestsTool` 通过 `python -m pytest` 执行（`minicode/tools/shell_tools.py:63` 到 `minicode/tools/shell_tools.py:109`）。

安装与运行：

- README 给出的安装方式为 `python -m pip install -e .`，开发安装为 `python -m pip install -e ".[dev]"`（`README.md:88` 到 `README.md:99`）。
- 可直接运行 `python -m minicode ...`，也可安装后运行 `minicode ...`（`README.md:101` 到 `README.md:124`）。
- `minicode/__main__.py` 和 `minicode/main.py` 都导入并执行 `cli.app`，支持 `python -m minicode`（`minicode/__main__.py:1` 到 `minicode/__main__.py:5`, `minicode/main.py:1` 到 `minicode/main.py:5`）。
- CLI 包含 `run`、`skills`、`artifacts`、`memory`、`commands` 子命令（`minicode/cli.py:15` 到 `minicode/cli.py:23`）。
- Makefile 提供 `install`、`test`、`demo`、`clean` 目标；`demo` 会把示例项目复制到临时目录后执行修复闭环，避免改动原示例源码（`Makefile:3` 到 `Makefile:42`）。

## 3. 已实现功能和代码证据

### 3.1 Runtime Session 服务装配

`RuntimeSession.create()` 会解析 workspace、创建 runtime 目录、初始化 SQLite、同步 skill metadata、创建 artifact store、加载项目配置、创建 trace logger，并装配 Tool Registry、RuleBasedLLM、SecurityPolicy、ContextBuilder、SkillRouter、MemoryStore、CollaborationCoordinator、SlashCommandRegistry、HookManager、PermissionBroker（`minicode/runtime/session.py:50` 到 `minicode/runtime/session.py:84`）。测试验证了 session 状态、工具注册、permission broker、SQLite 和内置 skill 文件生成（`tests/test_runtime.py:16` 到 `tests/test_runtime.py:29`）。

### 3.2 项目指令加载

`ProjectConfigLoader` 支持读取 `.minicode/config.json`，并从 `MINICODE.md`、`CLAUDE.md`、`.minicode/instructions.md` 收集项目指令（`minicode/runtime/config.py:24` 到 `minicode/runtime/config.py:64`）。`ContextBuilder.build()` 会把项目指令注入上下文（`minicode/context/builder.py:35` 到 `minicode/context/builder.py:37`）。测试覆盖了 `MINICODE.md` 加载（`tests/test_runtime.py:31` 到 `tests/test_runtime.py:42`）。

### 3.3 Slash Commands

`SlashCommandRegistry` 内置 `/summary`、`/fix-pytest`、`/review`、`/docs`、`/safe-shell`，并把 slash command 渲染成普通任务文本（`minicode/runtime/commands.py:21` 到 `minicode/runtime/commands.py:80`）。`Agent.run()` 在正式执行前解析 slash command，并把解析事件写入 trace（`minicode/agent/loop.py:73` 到 `minicode/agent/loop.py:90`）。测试覆盖了命令解析、CLI list/show，以及 trace 中记录 slash command（`tests/test_runtime.py:44` 到 `tests/test_runtime.py:64`, `tests/test_runtime.py:92` 到 `tests/test_runtime.py:105`）。

### 3.4 Agent Query Loop + ToolUse

`Agent.run()` 的主流程包括：启动 run、skill routing、collaboration plan、memory retrieval、runtime/session trace、逐步构建 context、调用 `RuleBasedLLM.next_response()`、permission review、执行 tool、压缩观察结果、记录 trace、成功后写 memory（`minicode/agent/loop.py:79` 到 `minicode/agent/loop.py:324`）。`tests/test_agent.py` 验证了 repo summary 能成功运行、生成 `.minicode/minicode.db`、生成 JSONL trace，并记录 `tool_call`、`skill_selected`、`permission_events`、`run_finished`（`tests/test_agent.py:10` 到 `tests/test_agent.py:48`）。

### 3.5 离线确定性 LLM

实际执行模型是 `RuleBasedLLM`，它根据任务和已完成步骤决定下一次 tool call 或 final answer（`minicode/llm/fake.py:11` 到 `minicode/llm/fake.py:79`）。pytest 修复路径也是确定性规则：先跑测试，再列文件，读 `buggy_math/calculator.py`，预览 patch，审批后应用 patch，展示 git diff，再复跑 pytest（`minicode/llm/fake.py:81` 到 `minicode/llm/fake.py:167`）。OpenAI、Claude、Ollama adapter 仅保留类名，继承的 `ExternalLLMAdapter.next_response()` 主动抛出 `NotImplementedError`（`minicode/llm/base.py:23` 到 `minicode/llm/base.py:37`, `minicode/llm/adapters.py:6` 到 `minicode/llm/adapters.py:15`）。

### 3.6 Tool Registry 和内置工具

`create_default_registry()` 注册了 `list_files`、`read_file`、`grep_code`、`run_command`、`run_tests`、`apply_patch`、`git_diff`（`minicode/tools/registry.py:80` 到 `minicode/tools/registry.py:89`）。文件工具实现了目录遍历、文件读取、正则搜索和敏感路径跳过（`minicode/tools/file_tools.py:67` 到 `minicode/tools/file_tools.py:185`）。Shell 工具实现安全命令执行和 pytest 执行（`minicode/tools/shell_tools.py:19` 到 `minicode/tools/shell_tools.py:109`）。Patch 工具实现 search/replace patch preview/apply，并返回 unified diff（`minicode/tools/patch_tools.py:19` 到 `minicode/tools/patch_tools.py:80`）。Git 工具实现 `git diff --no-ext-diff --`（`minicode/tools/git_tools.py:16` 到 `minicode/tools/git_tools.py:52`）。测试覆盖文件工具、grep 和安全命令执行（`tests/test_tools.py:8` 到 `tests/test_tools.py:63`）。

### 3.7 Skill Registry 和 Skill Router

项目内置 5 个 skill：`repo_summary`、`fix_pytest`、`code_review`、`write_doc`、`safe_shell`。`SkillRegistry` 将内置能力物化为 Claude-style package：必需 `SKILL.md`，可选 `scripts/`、`references/`、`assets/`；同时兼容旧 JSON 和简化 YAML。Discovery 阶段只读 frontmatter，选中后才加载单个 Markdown body 与资源路径清单，资源正文不批量注入。`SkillRouter` 继续提供离线 recall/rerank。测试覆盖 package 生成、渐进加载、二进制 asset、symlink/体积边界、中文路由和 CLI。

后续实现增加 `.minicode/builtin-skills-lock.json`：只有仍匹配上次生成 hash 的
内置 Skill 才会随 bundled definition 刷新，用户修改过的 workspace Skill 保持不变；
历史 `fix_pytest` 缺失 `grep_code` 的生成版本会执行一次精确迁移。Agent Loop 的
no-progress guard 还允许一次受控动态重路由，排除已尝试 Skill，并明确禁止在
permission/collaboration denial 后通过重路由扩大权限。

### 3.8 Permission 和 Security 审查

`SecurityPolicy` 限制路径必须在 workspace 内，阻止 `.env`、`.ssh`、private key、secret/token/credential/password 等敏感路径，并拦截 `sudo`、`rm -rf`、`chmod 777`、`curl | sh`、`wget | sh`、`dd`、`mkfs`、外部路径和 shell 控制操作符（`minicode/security/policy.py:19` 到 `minicode/security/policy.py:161`）。`RiskClassifier` 将工具调用分为 `READ_ONLY`、`COMMAND_SAFE`、`WORKSPACE_WRITE`、`DANGEROUS`，并要求 workspace write 经过 `approved=True`（`minicode/security/risk.py:27` 到 `minicode/security/risk.py:202`）。`PermissionBroker` 在执行前调用 registry review，并将 permission event 写入 SQLite 和 trace（`minicode/runtime/permissions.py:22` 到 `minicode/runtime/permissions.py:59`）。测试覆盖路径越界、敏感文件、危险命令、`rm -rf` 未执行、workspace write 需审批、prompt-injection 文本标记等场景（`tests/test_security.py:12` 到 `tests/test_security.py:170`）。

### 3.9 Artifact-based Context Compression

`ContextCompressor` 对 `read_file`、`grep_code`、`run_command`、`run_tests` 的大输出进行压缩；超过 4000 字符时把原始输出写入 artifact，并在上下文保留 artifact id、summary、key lines、head/tail（`minicode/context/compressor.py:10` 到 `minicode/context/compressor.py:125`）。`ArtifactStore` 把原始内容写入 `.minicode/artifacts/*.txt`，并同步 SQLite metadata（`minicode/context/artifact_store.py:23` 到 `minicode/context/artifact_store.py:81`）。测试覆盖 artifact 写入、SQLite metadata、压缩内容长度、trace 中记录 artifact id、artifact CLI list/show（`tests/test_artifacts.py:22` 到 `tests/test_artifacts.py:117`）。

### 3.10 SQLite Memory System

SQLite schema 包含 `trace_runs`、`skill_metadata`、`artifacts`、`memories`、`permission_events`（`minicode/memory/store.py:28` 到 `minicode/memory/store.py:95`）。`MemoryStore` 支持 add/search/list/delete，搜索为关键词匹配，不是向量搜索（`minicode/memory/store.py:247` 到 `minicode/memory/store.py:360`）。`MemoryExtractor` 从成功 run 中提取 procedural memory，内容包括任务类型、工具、关键错误、结果和验证命令（`minicode/memory/extractor.py:16` 到 `minicode/memory/extractor.py:123`）。测试覆盖 memory 增删查、成功任务写入 memory、相似任务检索 memory、`persist_memory=False` 禁止写入，以及 memory CLI（`tests/test_memory.py:20` 到 `tests/test_memory.py:118`）。

### 3.11 JSONL Trace

`JSONLTraceLogger.create()` 为每个 run 创建 `.minicode/traces/<timestamp>-<run_id>.jsonl`，`record()` 逐行写 JSON event（`minicode/trace/logger.py:25` 到 `minicode/trace/logger.py:46`）。`Agent.run()` 会记录 runtime session、collaboration plan、retrieved memory、selected skill、run start、context built、LLM response、tool call、permission events、tool result、memory writes、run finish 等事件（`minicode/agent/loop.py:116` 到 `minicode/agent/loop.py:163`, `minicode/agent/loop.py:175` 到 `minicode/agent/loop.py:303`）。多处测试读取 trace 并断言关键 event 存在（`tests/test_agent.py:34` 到 `tests/test_agent.py:48`, `tests/test_artifacts.py:85` 到 `tests/test_artifacts.py:94`, `tests/test_collaboration.py:30` 到 `tests/test_collaboration.py:34`）。

### 3.12 中心化协作规划原型

`CollaborationCoordinator.plan()` 会根据 selected skill 生成受控角色阶段。`fix_pytest` 包括 tester、reader、patcher、patcher、tester，并设置质量门禁和审批要求（`minicode/collaboration/coordinator.py:17` 到 `minicode/collaboration/coordinator.py:105`）。该协作层不是多 worker 执行框架，代码注释也明确 main agent 仍是唯一 executor（`minicode/collaboration/coordinator.py:10` 到 `minicode/collaboration/coordinator.py:15`）。测试覆盖 fix pytest 的角色顺序、审批门禁，以及 trace 中记录 collaboration plan（`tests/test_collaboration.py:10` 到 `tests/test_collaboration.py:34`）。

### 3.13 离线 pytest 修复 demo

示例项目 `examples/buggy_project` 是刻意失败的 pytest demo。`average()` 当前返回 `sum(values) / (len(values) + 1)`（`examples/buggy_project/buggy_math/calculator.py:14` 到 `examples/buggy_project/buggy_math/calculator.py:17`），测试期望 `average([1, 2, 3]) == 2.0`（`examples/buggy_project/tests/test_calculator.py:21` 到 `examples/buggy_project/tests/test_calculator.py:24`）。`tests/test_fix_pytest_demo.py` 验证原示例项目会失败，并在临时拷贝中运行 `Agent.create(...).run("fix failing pytest", approved=True)`，断言 patch 修改为 `return sum(values) / len(values)`、最终 pytest `4 passed`、trace 有 permission events 和 artifact、SQLite 有 artifact 和 memory（`tests/test_fix_pytest_demo.py:17` 到 `tests/test_fix_pytest_demo.py:71`）。

## 4. 未完成、伪实现或风险点

1. 外部 LLM adapter 只是占位。`ExternalLLMAdapter.next_response()` 直接抛 `NotImplementedError`，OpenAI/Claude/Ollama 类只设置 `provider_name`（`minicode/llm/base.py:23` 到 `minicode/llm/base.py:37`, `minicode/llm/adapters.py:6` 到 `minicode/llm/adapters.py:15`）。不能宣称已经接入外部模型。

2. pytest 修复不是通用自动修复。`RuleBasedLLM` 对 `buggy_math/calculator.py` 和具体 search string 做了硬编码（`minicode/llm/fake.py:109` 到 `minicode/llm/fake.py:146`）。`ApplyPatchTool` 也只支持一次 search/replace（`minicode/tools/patch_tools.py:32` 到 `minicode/tools/patch_tools.py:60`）。README 也明确 patch generation 限于已知安全 search/replace 模式（`README.md:403` 到 `README.md:405`）。

3. Memory 是关键词检索，不是 embedding 或向量数据库。查询逻辑只是把 task 拆成词并在 title/content/tags 中做包含匹配（`minicode/memory/store.py:289` 到 `minicode/memory/store.py:360`）。README 明确写了 simple keyword search, not a vector database（`README.md:299`）。

4. 安全策略是规则式防线，不是生产沙箱。工具执行仍通过本地 subprocess 运行，安全依赖 `SecurityPolicy.validate_command()` 和 token/path 检查（`minicode/tools/shell_tools.py:24` 到 `minicode/tools/shell_tools.py:60`, `minicode/security/policy.py:74` 到 `minicode/security/policy.py:149`）。README 也明确 security policy is rule-based, not a full sandbox（`README.md:407`）。

5. Hook 目前只记录 metadata，不执行扩展脚本。`HookManager` 注释明确 MVP records hook points but does not execute arbitrary user scripts（`minicode/runtime/hooks.py:18` 到 `minicode/runtime/hooks.py:23`），`emit()` 返回状态 `"recorded"`（`minicode/runtime/hooks.py:45` 到 `minicode/runtime/hooks.py:60`）。

6. 协作层是计划记录，不是并行多 Agent。`CollaborationCoordinator` 注释说明 main agent remains the executor（`minicode/collaboration/coordinator.py:10` 到 `minicode/collaboration/coordinator.py:15`），README 也说明 collaboration stages are controlled plans, not uncontrolled worker agents（`README.md:80` 到 `README.md:87`）。

7. 成功状态语义偏宽。主循环若达到 `max_steps` 仍没有 final answer，会调用 summarize 并把 `success=True`（`minicode/agent/loop.py:272` 到 `minicode/agent/loop.py:275`）。如果未来接入真实模型或更复杂工具链，这可能把未完成任务标记为成功。

8. `RuntimeSession.create()` 会对传入 workspace 执行 `mkdir(parents=True, exist_ok=True)`（`minicode/runtime/session.py:51` 到 `minicode/runtime/session.py:53`）。如果 CLI 用户传错路径，可能创建意外目录。当前测试主要使用 `tmp_path`，未看到针对误传 workspace 的保护测试。

9. Skill YAML parser 是简化实现，只支持非常小的 YAML 子集。`_parse_simple_yaml()` 只处理顶层 `key: value` 和 `- item` 列表（`minicode/skills/registry.py:44` 到 `minicode/skills/registry.py:77`），不应宣传为完整 YAML parser。

10. 当前未发现 CI 配置、lockfile、typing/lint 配置或真实 package build 验证。`pyproject.toml` 定义了安装入口和 pytest 配置，但审计过程中未生成 build artifact，以遵守不修改 build 输出的要求（`pyproject.toml:21` 到 `pyproject.toml:28`）。

## 5. 测试与构建状态

已执行：

```bash
python -m pytest -q
```

结果：退出码 0，45 个测试全部通过。测试覆盖 agent loop、runtime session、tools、security、skills、memory、artifacts、collaboration 和 pytest repair demo。

已执行 CLI 烟测：

```bash
python -m minicode --help
python -m minicode commands list
```

结果：两个命令退出码均为 0。`--help` 正常展示 `run`、`skills`、`artifacts`、`memory`、`commands` 子命令；`commands list` 正常展示 `/docs`、`/fix-pytest`、`/review`、`/safe-shell`、`/summary`。

构建状态：

- 项目已配置 editable install 和 console script（`pyproject.toml:21` 到 `pyproject.toml:25`）。
- Makefile 提供 `install`、`test`、`demo`、`clean`（`Makefile:3` 到 `Makefile:42`）。
- 本次审计未运行 `python -m build`，因为会生成 `build/` 和 `dist/` 输出，用户要求不要修改生成文件或构建产物。

## 6. 简历或作品集可写亮点

可写但需保持边界：

- 设计并实现本地 AI Coding Agent Runtime 原型，包含 Runtime Session、Query Loop、ToolUse、Skill Router、Permission Review、Trace、Memory 和 Artifact Compression。证据集中在 `RuntimeSession.create()`、`Agent.run()`、Tool Registry 和 SQLite schema（`minicode/runtime/session.py:50` 到 `minicode/runtime/session.py:84`, `minicode/agent/loop.py:92` 到 `minicode/agent/loop.py:324`, `minicode/tools/registry.py:80` 到 `minicode/tools/registry.py:89`, `minicode/memory/store.py:28` 到 `minicode/memory/store.py:95`）。

- 实现离线可复现的 pytest repair demo：运行失败测试、压缩失败日志、定位源码、生成 patch preview、审批后应用 patch、展示 git diff 并复测通过。证据见 `RuleBasedLLM` repair path、`ApplyPatchTool`、示例项目和端到端测试（`minicode/llm/fake.py:81` 到 `minicode/llm/fake.py:167`, `minicode/tools/patch_tools.py:19` 到 `minicode/tools/patch_tools.py:80`, `tests/test_fix_pytest_demo.py:30` 到 `tests/test_fix_pytest_demo.py:71`）。

- 构建 rule-based Skill Router，支持中文任务路由到 pytest 修复和代码审查能力。证据见内置 skill 定义、路由器实现和中文测试（`minicode/skills/builtin.py:8` 到 `minicode/skills/builtin.py:79`, `minicode/skills/router.py:21` 到 `minicode/skills/router.py:149`, `tests/test_skills.py:25` 到 `tests/test_skills.py:38`）。

- 设计 SQLite-backed memory 和 artifact-based context compression，把成功执行经验、压缩后的大输出和 trace 串起来。证据见 memory schema、MemoryExtractor、ContextCompressor、ArtifactStore 和对应测试（`minicode/memory/store.py:65` 到 `minicode/memory/store.py:79`, `minicode/memory/extractor.py:16` 到 `minicode/memory/extractor.py:63`, `minicode/context/compressor.py:24` 到 `minicode/context/compressor.py:68`, `tests/test_artifacts.py:39` 到 `tests/test_artifacts.py:94`, `tests/test_memory.py:45` 到 `tests/test_memory.py:75`）。

- 实现权限和安全审查链路，在工具执行前拦截敏感路径、危险 shell、workspace write，并把 permission events 写入 SQLite/trace。证据见 `SecurityPolicy`、`RiskClassifier`、`PermissionBroker` 和安全测试（`minicode/security/policy.py:19` 到 `minicode/security/policy.py:161`, `minicode/security/risk.py:27` 到 `minicode/security/risk.py:202`, `minicode/runtime/permissions.py:22` 到 `minicode/runtime/permissions.py:59`, `tests/test_security.py:12` 到 `tests/test_security.py:170`）。

不建议写：

- “Claude Code 平替”或“生产级 coding agent”。
- “已接入 OpenAI/Claude/Ollama/Hermes”。
- “通用自动修复任意 pytest 失败”。
- “多 Agent 并行执行框架”。
- “向量数据库/embedding memory”。
- “生产级沙箱安全隔离”。

## 7. 下一步修复优先级

P0：

- 收紧成功状态语义。`max_steps` 耗尽、permission denied 或关键验证失败时，不应默认 `success=True`。建议新增测试覆盖“达到步数上限但未完成任务”和“工具被拒绝后的最终状态”（`minicode/agent/loop.py:272` 到 `minicode/agent/loop.py:275`）。

- 把 pytest repair 从硬编码 demo 拆成更通用的失败分析策略。至少让 RuleBasedLLM 基于 pytest 输出定位文件，而不是固定读取 `buggy_math/calculator.py` 和固定 search string（`minicode/llm/fake.py:109` 到 `minicode/llm/fake.py:146`）。

P1：

- 为 `RuntimeSession.create()` 的 workspace 行为增加保护或文档说明，避免错误路径被自动创建（`minicode/runtime/session.py:51` 到 `minicode/runtime/session.py:53`）。

- 补充 package build 或安装验证流程，例如在 CI 或手动脚本中验证 `python -m pip install -e ".[dev]"` 和 console script `minicode`，但不要把生成产物提交。

- 扩展 security 测试，覆盖更多命令参数组合、相对路径边界、软链接路径、可写命令审批和 command parsing 边界。

P2：

- 如果要增强作品集说服力，可增加一个非硬编码的第二个 repair demo，证明工具链不是只为 `average()` 案例服务。

- 为 skill YAML 支持范围写入文档，或改用成熟 YAML parser 并加依赖说明。

- 增加 lint/type check 或最小 CI 配置，让“可运行原型”更接近可维护工程项目。
