# MiniCode 简历技术亮点证据矩阵

审计日期：2026-07-11

定位：MiniCode 是本地、离线优先、实习生级 AI Coding Agent Runtime 原型，参考
Claude Code 类工具的公开运行机制，但不是 Claude Code 平替。

## 证据矩阵

| 简历技术亮点 | 核心代码 | 自动化证据 | 可演示证据 | 状态与边界 |
| --- | --- | --- | --- | --- |
| Runtime Session + Query Loop + ToolUse | `minicode/runtime/session.py`, `minicode/agent/loop.py`, `minicode/tools/registry.py` | `tests/test_runtime.py`, `tests/test_agent.py`, `tests/test_tools.py` | `python -m minicode run "summarize this repo"` | 已实现；默认 RuleBasedLLM 离线执行，可选 Kimi Code，模型仍不能绕过 Runtime 控制面 |
| Kimi Code Provider + fallback | `minicode/llm/config.py`, `minicode/llm/kimi.py`, `minicode/llm/factory.py` | `tests/test_llm_config.py`, `tests/test_kimi_adapter.py`, `tests/test_llm_factory.py`, `tests/test_llm_cli.py` | `minicode llm status`; `minicode llm smoke`; real Agent repo summary | 已实现 JSON/SSE、分片与多提议降维、finish-reason fail-closed、partial-stream 防混流、SecretStr/error redaction、RuleBased fallback；不支持其他真实 provider 或并行执行 |
| Claude-style Skill Packages + Resource Runtime + Progressive Discovery | `minicode/skills/registry.py`, `minicode/skills/resources.py`, `minicode/skills/invocation.py`, `minicode/tools/skill_tools.py`, `minicode/skills/discovery.py`, `minicode/context/resolver.py` | `tests/test_skills.py`, `tests/test_skill_resources.py`, `tests/test_skill_resource_tool.py`, `tests/test_skill_invocation.py`, active-Skill/no-match/stage tests | `python -m minicode skills list`; `/skill code_review ...`; Kimi 语义选择；离线路由 | 已实现 `SKILL.md` + optional scripts/references/assets、metadata-only discovery、单 active body/inventory 展开、active-Skill 隔离资源读取和显式手动调用；legacy JSON/YAML 兼容；资源不批量注入、binary 不进 prompt、script 不自动执行，allowed-tools 不能绕过安全链 |
| 两层 Context Compression | `minicode/context/compressor.py`, `minicode/context/artifact_store.py`, `minicode/context/builder.py` | `tests/test_artifacts.py`, `tests/test_context_builder.py`, trace metadata assertions | `make demo` 后 `minicode artifacts list` | 已实现单结果 artifact offload 与多轮 budgeting；未实现 tokenizer、Prompt Cache 或完整五级压缩 |
| SQLite procedural Memory | `minicode/memory/store.py`, `minicode/memory/extractor.py` | `tests/test_memory.py`, fix failure/no-memory tests | `make demo` 后 `minicode memory list` | 只从成功运行的结构化 AgentStep 提取工具流程、结构化失败类型和验证命令；不存源码路径、行号、diff；无向量数据库 |
| fail-closed Permission & Security | `minicode/tools/registry.py`, `minicode/security/models.py`, `minicode/security/risk.py`, `minicode/security/policy.py`, `minicode/runtime/permissions.py` | strict ToolCall、review bypass、symlink/cwd、pytest args、Shell/Git/helper/sensitive-diff 负例 | `make demo` 中 preview/apply approval 与 permission events | strict canonical ToolCall → Stage → Broker → Registry defense-in-depth；窄命令 allowlist与两阶段安全 git diff；不是生产沙箱或模型安全分类器 |
| pytest repair 闭环 | `minicode/repair/pytest_analyzer.py`, `minicode/llm/fake.py`, `minicode/tools/patch_tools.py` | `tests/test_pytest_analyzer.py`, `tests/test_fix_pytest_demo.py` | `make demo`：`1 failed, 3 passed` → `4 passed` | FailureReport 驱动测试/源码定位；patch recipe 仍只覆盖 bounded average demo，第二 discount demo 为 analysis-only |
| JSONL Trace 与 SQLite 审计 | `minicode/trace/logger.py`, `minicode/memory/store.py`, `minicode/agent/loop.py` | Agent、artifact、collaboration、repair 测试读取真实 trace | 每次 CLI run 输出 trace path | 记录 runtime、skill、context budget、stage decision、permission、tool、quality gate、memory 与 run status |

## 2026-07-11 验证结果

执行命令：

```bash
python -m pytest -q -o addopts=''
python -m pytest -q -o addopts='' tests/test_agent.py tests/test_agent_events.py tests/test_collaboration.py tests/test_security.py tests/test_kimi_adapter.py tests/test_llm_factory.py
python -m minicode --help
python -m minicode commands list
python -m minicode llm status --workspace .
python -m minicode llm smoke --workspace .
python -m minicode skills route "帮我修复 pytest 报错" --workspace .
make demo
```

结果：

- pytest：313 条测试全部通过；其中 Agent、Skill Discovery、Skill packages/resources、Collaboration、Security、Kimi/factory
  聚焦矩阵单独通过；
- CLI：`run`、`skills`、`artifacts`、`memory`、`commands`、`llm` 正常展示；
- Kimi：provider-only smoke 返回 `MINICODE_KIMI_OK`；真实 Agent repo-summary run 在一次重复读取后
  继续完成受控 ToolCall，trace 中 provider/model 正确且不含 API Key；
- Skill Discovery：compact catalog 只含三个字段；模型 selected/none/invalid 与
  unavailable lexical fallback 均有测试，中文 pytest 修复的离线路由仍选择 `fix_pytest`；
- repair demo：初始 `1 failed, 3 passed`，MiniCode 运行 9 个工具步骤后最终
  `4 passed`；
- demo 产出 JSONL trace、pytest artifact、permission events 和一条经过 hygiene
  的 procedural memory；
- strict ToolCall、Skill declared∩registered authorization、stage/permission 顺序、失败 Memory
  回滚、finish-reason/no-progress 与 Shell/Git/pytest 路径绕过均有回归测试；
- CLI 与 Agent 共用 `DEFAULT_MAX_STEPS=10`，默认 demo 不再在复测前耗尽预算。

## 简历可用表述

- 设计并实现本地 AI Coding Agent Runtime 原型，完成 Runtime Session、Query Loop、
  ToolUse、渐进式 Skill Discovery、两层上下文压缩、Memory、权限审查和 Trace 闭环。
- 接入可选 Kimi Code provider，将工具 schema 转换为 OpenAI function tools，并实现安全配置、
  重试、错误脱敏、provider trace metadata 与 RuleBasedLLM fallback。
- 实现 compact Skill catalog、模型语义选择和 active Skill 按需展开；有效 no-match
  保持普通对话，模型不可用时退回确定性词法路由，不引入向量检索。
- 通过 fail-closed ToolMetadata、中心化 stage enforcement 和结构化 quality gates，
  在工具执行前约束角色阶段、允许工具和写入审批。
- 构建离线 pytest repair demo，基于 FailureReport 定位测试与候选源码，经 patch
  preview/approval/apply 后复测通过。

## 禁止夸大

- Claude Code 平替或源码复刻；
- 生产级多 Agent、并行 worker 或 mailbox；
- 通用自动修复任意 pytest 失败；
- 向量数据库、自愈三层 memory、真实 Prompt Cache 或完整五级压缩；
- 生产沙箱、YOLO 模型分类器或真实 OpenAI/Claude/Ollama 接入；当前真实 provider 仅 Kimi Code。
