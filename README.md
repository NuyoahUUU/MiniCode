# MiniCode

MiniCode 是一个本地、离线优先的 AI coding-agent 运行时原型,用于作品集与面试演示。它展示了一个受控的
Agent 执行闭环:任务输入 → Skill 路由 → 上下文装配 → ToolUse 权限审查 → 执行 → 观察压缩 →
验证 → Trace 落盘 → 长期记忆,并附带一套确定性离线 Eval 体系。

默认走确定性的 `RuleBasedLLM` 路径,无需网络与密钥即可完整运行;Kimi Code 与显式配置的
Claude 兼容端点是可选适配器,不参与离线 Eval 合同。MiniCode 不是 Claude Code 的替代品,
也不是生产级沙箱。

## 快速开始

要求 Python 3.11+:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m minicode --help
```

运行内置演示:

```bash
make demo             # 确定性修复流(临时工作区,输出 Runtime Evidence 投影)
make demo-recovery    # 恢复安全合同:UNKNOWN_EFFECT 如何阻断不安全重试
make eval             # 在私有临时工作区运行并校验确定性安全报告
```

## 项目结构

```text
├── minicode/              # 全部生产源码
│   ├── cli.py             # Typer CLI 入口(8 个子命令组)
│   ├── interactive.py     # 交互式 shell:意图分类、会话回合、/ 斜杠命令
│   ├── persistence.py     # SQLite 持久化所有权拆分(Artifact/Memory/SecurityAudit/
│   │                      #   SkillMetadata/Trace 五类 Persistence)
│   ├── agent/             # 查询循环与编排
│   │   ├── loop.py        #   Agent 主循环
│   │   ├── coordinators.py#   RunLifecycle / ContextSkill / ToolStep 协调器
│   │   └── state.py / models.py / events.py / planner.py /
│   │       termination.py / tool_executor.py
│   ├── context/           # 上下文装配
│   │   ├── resolver.py → budget.py → prompt_builder.py   # 主路径:解析→预算→构建
│   │   ├── compressor.py / artifact_store.py             # 观察压缩与 Artifact 存储
│   │   └── builder.py     # 兼容路径的文本序列化
│   ├── skills/            # Skill 体系
│   │   ├── router.py / reroute.py / discovery.py / registry.py
│   │   ├── intent.py      #   会话意图分类(普通聊天 vs 工作区任务)
│   │   └── builtin.py     #   7 个内置 Skill
│   ├── tools/             # 内置工具:file / git / patch / shell / skill
│   ├── execution/         # 执行网关与沙箱(gateway / sandbox / environment)
│   ├── security/          # 风险评估、权限策略、审批、脱敏、红队提示注入防护
│   ├── runtime/           # 运行时会话与恢复
│   │   ├── session.py / run_context.py / run_lease.py    # 会话与运行身份
│   │   ├── checkpoints.py / checkpoint_verifier.py / continuation.py
│   │   ├── recovery*.py   #   只读恢复安全评估(重放/续跑未实现)
│   │   ├── evidence.py    #   Runtime Evidence Facade(统一证据快照)
│   │   ├── permissions.py / tool_ledger.py / tool_lifecycle.py /
│   │   │   conversation.py / commands.py / project_rules.py / hooks.py
│   ├── memory/            # 长期记忆
│   │   ├── store.py       #   SQLite 记忆存储(打分检索、生命周期)
│   │   ├── scoring.py     #   自适应记忆打分排序
│   │   ├── conversation.py#   会话记忆服务(显式 remember/correct/forget + 推断候选)
│   │   └── extractor.py / models.py
│   ├── llm/               # LLM 适配层
│   │   ├── factory.py / resolver.py / config.py         # 提供商解析与降级
│   │   ├── kimi.py / claude.py / fake.py / adapters.py / base.py
│   ├── eval/              # 确定性离线评估
│   │   ├── runner.py / adapters.py / contracts.py / dataset_loader.py / fixtures.py
│   │   ├── gate_engine.py / gate_contracts.py / gate_io.py   # 评估门(Gate)
│   │   └── metrics.py / report.py / report_io.py / quality.py / policy.py / evidence.py
│   ├── trace/             # JSONL Trace:schema / logger / projection / validation
│   ├── repair/            # pytest 失败分析器
│   ├── prompts/           # 系统提示词
│   └── collaboration/     # 协作阶段模型
├── evals/                 # hash 锁定的离线数据集(runtime/tool-safety/recovery/
│                          #   memory-retrieval/extraction/downstream/context-compression 等)
├── tests/                 # 87 个测试文件,全部确定性、可离线运行
├── examples/              # demo 脚本与示例工程(buggy_project 等)
├── docs/                  # 架构文档、指南、设计规格与实施计划
└── Makefile               # install / test / demo / demo-recovery / eval / clean
```

## CLI 命令

```bash
python -m minicode run "summarize this repo" --workspace .   # 单次任务
python -m minicode                                         # 进入交互模式
python -m minicode skills list|show|route "fix failing pytest"
python -m minicode memory list|search|forget|delete
python -m minicode artifacts list                          # 查看压缩观察 Artifact
python -m minicode runs list|inspect|plan                  # 只读恢复安全检查
python -m minicode llm status|smoke                        # 查看与冒烟测试当前提供商
python -m minicode eval run|verify-report|gate|verify-gate-result
python -m minicode commands list                           # 列出斜杠命令
```

常用全局选项:`--workspace/-w` 指定工作区;`--max-steps` 限制查询循环步数;
`--no-memory` 禁用长期记忆写入;`run -y` 预批需要确认的写工作区操作。

## 交互模式与自适应记忆

不带子命令启动即进入交互 shell。普通聊天走轻量会话回合,不创建 Agent Trace;工作区任务仍走
带审计的完整运行时。会话中可用的斜杠命令:

```text
/summary /fix-pytest /review /docs /safe-shell   # Skill 快捷方式
/memory  /memory list workflow  /memory search "concise answers"
/memory forget mem_...  /memory delete mem_...
/clear   /help   /exit
```

自适应记忆行为:

- 显式 remember / correct / forget 请求立即更新结构化 SQLite 记忆;
- 普通对话中稳定的事实先作为**候选**保留,重复出现才会被提升为活跃记忆;
- 原始聊天记录不会作为记忆存储;`/clear` 只清空进程内有界会话历史;
- `--no-memory` 可对本次会话禁用记忆写入(读取不受影响)。

## Skill 体系

内置 7 个 Skill,按权限级别分为 `read_only`(只读)与 `workspace_command`(经安全策略的
工作区命令):`repo_summary`、`code_review`、`file_read`、`file_list`、`write_doc`、
`fix_pytest`、`safe_shell`。词法路由提供确定性兜底,模型路由失败时自动回退,并可重路由
排除已尝试的 Skill。

## LLM 提供商配置

默认 `rule_based`(确定性、离线)。启用真实提供商时,将配置写入本地 `.env.local`
(参考 `.env.example` 模板,**切勿提交**):

```bash
MINICODE_LLM_ENABLED=true
MINICODE_LLM_PROVIDER=kimi_code        # 或 claude(OpenAI 兼容端点)
MINICODE_LLM_API_KEY=...
MINICODE_LLM_BASE_URL=...
MINICODE_LLM_FALLBACK=rule_based       # 提供商失败时降级
```

`python -m minicode llm status` 查看脱敏配置,`llm smoke` 直连冒烟测试(不掩盖失败)。
在线提供商的 pytest 用例默认禁用(`MINICODE_RUN_LIVE_PROVIDER_TESTS`),不属于离线发布门。

## 测试与 Eval

```bash
python -m pytest -q        # 全量确定性测试套件
make eval                  # 运行并校验规范性安全报告
```

Eval 报告是运行输出,除非某个规范性 Artifact 被显式提升并评审,否则一律不入库。

## 文档

- [系统总览与运行时边界](docs/architecture/system-overview.md)
- [运行状态与检查点](docs/architecture/runtime-state-and-checkpoints.md)
- [恢复评估](docs/architecture/recovery.md)
- [安全执行边界](docs/architecture/security-execution-boundary.md)
- [上下文与 Artifact Eval](docs/guides/context-evaluation.md)
- [记忆 Eval](docs/guides/memory-evaluation.md)
- [开发指南](docs/guides/development.md) · [文档索引](docs/README.md)

历史 Phase 材料、审计、整改与求职资料保存在被忽略的 `.local-archive/` 目录,不属于公开
V1 合同的一部分。

## 局限

MiniCode 是本地原型,不承诺:生产级 OS/容器隔离、普适的自然语言上下文质量、在线提供商
质量、自治多 Agent 执行、可执行的续跑/重放、ToolUse 恰好一次语义,或通用自动 pytest
修复系统。

## License

尚未为本仓库选择许可证。
