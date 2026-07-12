# MiniCode 简历写法

## 项目名称

MiniCode｜本地 AI Coding Agent Runtime 原型

## 技术栈

Python、Typer、Pydantic、SQLite、pytest、Kimi Code API、OpenAI-compatible Tool Calling、Runtime Session、Slash Commands、Skill Router、Memory System、Artifact-based Context Compression、JSONL Trace

## 项目描述

参考 Claude Code 类 Coding Agent 的公开交互与运行形态，独立实现一个本地可运行的轻量级 AI Coding Agent Runtime 原型。项目基于 Runtime Session + Query Loop + ToolUse 构建“任务理解、项目指令加载、Slash Command 解析、Skill 路由、记忆检索、工具调用、结果观察、上下文压缩、补丁生成、权限审查、测试验证、Trace 记录、Memory 沉淀”的闭环，并提供离线可演示的 pytest 修复 demo。

## 主要职责

- 设计并实现 Agent Query Loop 与 Tool Registry，支持文件检索、代码搜索、命令执行、pytest、git diff、patch preview/apply 等工具调用。
- 设计 Runtime Session 层，将 SQLite、Trace、Tool Registry、Skill Registry、Memory、Artifact、PermissionBroker、Hook、Slash Command 等服务统一装配，解耦 CLI 与 Agent Loop。
- 实现可选 Kimi Code Provider：安全解析 gitignored `.env.local`，将 Tool Registry schema 转为 OpenAI function tools，解析真实 ToolCall，并通过 bounded retry、SecretStr/error redaction 和 RuleBasedLLM fallback 保持离线可用性。
- 实现项目级指令加载与 Slash Command 机制，支持从 `MINICODE.md`/`CLAUDE.md` 注入仓库上下文，并将 `/summary`、`/fix-pytest` 等命令映射到标准任务闭环。
- 设计渐进式 Skill Discovery，将 `repo_summary`、`fix_pytest`、`code_review`、`write_doc`、`safe_shell` 等能力配置化；首轮只向 Kimi 暴露 `name + scenario + permission`，选中后展开单个完整 Skill，明确 no-match 保持普通对话，模型不可用或离线时才走可解释的词法 recall/rerank。
- 实现 SQLite-backed Memory System，从成功运行的结构化 AgentStep 中提炼工具流程、失败类型和验证命令，并通过 memory hygiene 避免长期保存源码路径、行号、diff 等易过期事实。
- 实现两层 Context Compression：将大文件、大日志、pytest 失败输出外置保存到 `.minicode/artifacts/`，并通过多轮 context budgeting 优先保留最新工具结果，记录被裁剪 step 和最终上下文大小。
- 实现中心化协作调度原型，由 Main Agent 强制执行 tester、reader、patcher、reviewer 等受控阶段；工具调用先通过阶段 allowed-tools/approval 审查，任务结束再评估结构化质量门禁。
- 实现 fail-closed ToolMetadata 与 Permission & Security 审查机制，工具显式声明读写、并发安全、破坏性和 risk profile；未声明工具默认阻止，并拦截敏感路径、路径越界与危险 shell 命令。
- 构建 pytest 修复闭环 demo：运行失败测试、压缩失败日志、定位源码、生成 patch diff、经 `--yes` 确认后应用修复并再次验证测试通过。

## 项目成果

- 交付可运行 CLI：`python -m minicode` 与 `minicode`。
- 支持 repo summary 与 pytest repair 两类离线 demo。
- 通过 JSONL trace、SQLite memory、artifact store 和 permission events 实现可追踪执行链路。
- 提供 313 条 pytest 用例覆盖工具、安全、Runtime、Kimi Adapter/配置/fallback、Claude-style Skill packages、active-Skill 资源隔离、显式调用、渐进式 Discovery、受控动态重路由、Memory、压缩、pytest 修复闭环和协作调度。
- 输出 GitHub-ready README、架构设计文档、简历材料和 Makefile 演示命令。

## 简历 Bullet 版本

- 设计并实现 **MiniCode 本地 AI Coding Agent Runtime 原型**，抽象 Runtime Session、项目指令、Slash Commands 与 Query Loop + ToolUse 执行闭环，支持 Skill 路由、工具调用、上下文压缩、权限审查、Trace 记录与 Memory 沉淀。
- 接入 **Kimi Code OpenAI-compatible Provider**，实现 tool schema 转换、真实 ToolCall 解析、重试与脱敏错误处理，并在 provider 故障时自动回退确定性 RuleBasedLLM。
- 实现 **渐进式 Skill Discovery 与中心化协作调度原型**，通过 compact catalog 让 Kimi 语义选择并按需展开 active Skill，离线使用词法 fallback；在 PermissionBroker 前继续强制校验角色阶段、allowed tools 和 approval。
- 构建 **两层 Context Compression 与 SQLite Memory System**，将大日志外置为 artifact、优先保留最新 observation，并从成功运行的结构化 step 提炼不含易过期代码事实的 procedural memory。
- 实现 **pytest 修复闭环 Demo**：自动运行失败测试、压缩失败日志、定位 bug、生成 patch preview、经 `--yes` 应用修复、展示 git diff 并二次验证测试通过。
- 设计 **fail-closed ToolMetadata 与 Permission & Security 审查机制**，由工具显式声明 risk profile，未声明能力默认阻止；动态审查 shell/patch 输入并将 permission events 写入 SQLite 与 JSONL trace。

## 注意不要夸大的说法

- 不要写“Claude Code 平替”。
- 不要写“已接入 Hermes”。
- 不要写“生产级多 Agent 平台”。
- 不要写“向量数据库记忆系统”。
- 可以写“参考 Claude Code 类工具的运行机制”和“中心化协作调度原型”。

## 面试学习资料

- `docs/interview/MINICODE_TECHNICAL_HANDBOOK.md`：完整技术原理和源码导航；
- `docs/interview/MINICODE_INTERVIEW_PLAYBOOK.md`：项目讲稿、深挖题和陷阱题；
- `docs/interview/MINICODE_7_DAY_STUDY_PLAN.md`：七天脱稿掌握计划；
- `docs/audit/RESUME_EVIDENCE_MATRIX.md`：所有简历声明的证据与边界。
