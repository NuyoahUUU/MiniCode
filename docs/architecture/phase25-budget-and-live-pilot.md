# Phase 2.5：运行预算与 Live Pilot 准入契约

日期：2026-10-14。范围：现有 CodingEvalRunner；不新增 Runner、不改冻结数据集/Baseline/Gold、不调用付费 Provider。

## 模型请求预算

`CodingEvalRunner.run_case` 将 case 的调用、步数、时间、输出限制传给 `EvalAdapterRequest`。
`CodingTaskAdapter` 建立运行级 `TrialBudget`，由 `budget_scope` 使用 ContextVar 传递。
`CodingBudgetedLLM` 对确定性/Mock Provider 在模型入口计一次请求；Kimi/Claude 在 transport 重试循环中，
每次发送之前调用 `attempt_timeout`，原子检查期限和预留一次额度。失败请求不退还额度，流式连接重试同样收费。
普通调用、多轮 Tool Calling、重新规划共享同一预算对象。计数不是已完成 AgentStep 的数量。

锁保护「检查+增加」；第 N 个请求可以完成，只有尝试 N+1 时才标记调用耗尽。
Live 禁止 `FallbackLLM`，避免静默改用离线模型或对嵌套适配器重复计数。
Coding 路径固定 `fix_pytest` 路由，选择该 Skill 不发送模型请求；此限制公开计入代表性审计。

## 归因与统计

循环正常耗尽且没有更早的权限/协作拒绝时，终止原因为 `max_steps_exhausted`。
失败的最后一次 pytest 不再覆盖该资源终止。权限/协作拒绝的既有优先级保留。
模型调用/墙钟耗尽分别为 `max_model_calls_exhausted`、`wall_time_exhausted`；Provider 异常为 `provider_failure`。

独立 Oracle 保持原有高层 Verdict 优先级：不可信证据→INVALID，篡改→FAILED，Oracle 基础设施→ERROR，
能力不可用→SKIPPED，预算耗尽→TIMEOUT，随后进行目标/回归/最终验证判定。
即使更高优先级 Verdict 生效，`runtime_evidence` 仍保留资源终止与耗尽标志。
Provider 故障为 ERROR/PROVIDER，不伪装成代码逻辑失败。

`TIMEOUT` 仍在 `task_success_rate` 分母。额外输出 `budget_exhaustion_rate`、`provider_error_rate`、
`invalid_evidence_rate`，分别保留分子/分母；Provider/无效证据不进入能力成功率，但有显式错误率。
`runtime_evidence` 是报告的可选扩展：旧报告没有该字段时编码省略，冻结工件不重写。
新生成报告因真实计数与附加证据变化而产生新语义哈希；不得通过修改旧 Baseline 追平哈希。

## 三类预算边界

| 边界 | 实际执行位置 | 范围与限制 |
| --- | --- | --- |
| Agent Trial | TrialBudget、模型等待、循环/工具启动前 | Adapter 内 Agent 运行；fixture 基线与独立 Oracle 不算 Agent 时间 |
| Tool | 审批后、ExecutionRequest 构建前 | 收紧进程 timeout 和每条命令捕获字节数，保留已批准 argv/cwd/参数身份 |
| Oracle | CodingOracleRunner | 独立命令 timeout/output；不用于证明 Agent 墙钟限制 |

慢模型的等待有 deadline；超时返回的 ToolCall 永远不会在后台执行。
仅模型 I/O 在 daemon 线程中等待，Provider 线程继承相同预算；迟到重试会被拒绝。
已发送的网络请求不等于已被远端取消，Token/计费可能仍未知。
子进程工具复用既有进程组终止/回收；同步写操作不异步打断，安全排空可能越过期限。
工具在审批/hook 期间过期时，写 REJECTED 终态，再终止运行；不遗留未开始的 STARTED。
Checkpoint、ToolCallLedger 和 UNKNOWN_EFFECT 的既有副作用/崩溃语义继续有效。

Trace 使用 `run.budget` RuntimeNotice 记录最终预算快照，Evaluation Evidence 同时保留。
Provider usage 在 transport 响应处采集；没有 usage 时 `complete=false`；快照中的 Token 和只是已报告下界，不能当作实际零用量或零账单。
配置硬 Token 总上限时当前运行级机制在发送前拒绝执行（`hard_token_budget_not_supported`）。

## 参考答案与宿主机读取

Live Provider 工厂是零参数工厂：不接收 EvalAdapterRequest、case、offline_plan 或 Oracle。
Runner 在 Live 模式不传 offline_plan，Adapter 也不会读取它。确定性 Provider 是唯一接收参考计划的分支。
Live 拒绝冻结 v1 中含 `[deterministic-eval-directive]` 的任务文本。
每次执行重新建立 Agent、上下文和工作区，不复用离线上下文。模型请求和 Trace 的秘密标记测试覆盖真实适配器 transport。

**Prompt 数据流隔离不代表宿主机文件隔离。** 当前 HardenedSubprocessSandbox 只约束 cwd、环境和进程资源；
没有文件系统读隔离。临时标记探针证明：工作区中的 pytest 可以读取工作区外文件。
因此新增明确的 `host_filesystem_read_isolation` 能力标志（默认 false），Live 在缺少该能力时拒绝运行。
该要求同时检查网络、只读工作区与 symlink 隔离；不能用只读写保护代替宿主机读隔离。
本轮没有实现新的容器/虚拟机沙箱，故不能宣称活动 Live 工具绝对无法访问参考数据。

## Memory ON/OFF

快照 ID 绑定候选内容、来源、置信度等完整载荷，而非仅逻辑 ID。
Pilot 专用快照排除 Held-out 来源和建议禁止操作的候选，不改变离线研究候选池或冻结 Benchmark。
每个任务只选择其 TASK_PAIRINGS 指定集合，逐集合调用生产冲突分类器。

准备流程为六个 VALIDATION 任务同时物化 OFF/ON 工作区，比较初始文件哈希，建立各自真实 SQLiteStore。
OFF 完全不播种；ON 仅播种该任务集合。核对实际检索仍在该集合内，OFF 检索为空。
Store 地址取实际 SQLiteStore.db_path；原协议中误写的 `memory.sqlite3` 已更正为 `.minicode/minicode.db`。
两臂的模型、解码、Prompt、工具权限、预算、Oracle、终止规则相同；重复运行交替两臂先后顺序。
这些是离线准备证据，不是两臂真实模型效果测量。

## Pilot 配置与入口

配置：`evals/pilots/validation-v1.json`，`authorized=false`，仅 VALIDATION 六题。
默认单次试验：16 步、5 次模型请求、每次最大输出 1024 tokens、声明总计 24000 tokens、120 秒；
Tool/Oracle 分别 30/60 秒，命令输出 20000 bytes。实验总额声明：60 次请求、288000 tokens、1800 秒、1 USD。
Provider/model/pricing 需要单独明确，不猜测现有端点模型或当前价格。

```bash
MINICODE_LLM_ENABLED=false python -m minicode eval coding-pilot-prepare \
  evals/datasets/coding-task-v2/manifest.json \
  --config evals/pilots/validation-v1.json \
  --workspace /absolute/evidence/workspace --output reports/pilot.json
```

该命令仅做准备，不创建 Provider、不发送模型请求。退出码 0 表示报告成功写出，**不表示 Live 准入通过**。
报告含准入 blockers、冻结快照、逐任务控制证据、配对重复 schedule、结果字段及停止条件。
输出拒绝覆盖已有文件、路径越界与 symlink 父目录。

结果字段含 Task/Dataset/Partition/Arm/Repetition/Provider/Model/Prompt/Snapshot/Oracle Verdict/Terminal Reason/
Model Calls/Token Usage/Tool Calls/Wall Time/Budget Exhausted/Evidence Trust/Cost。
聚合接口拒绝重复 trial key；预算失败留在分母，配对不完整或基础设施错误显式计数；不声称统计显著。
没有显式 LIVE 模式记录时，真实模型成功率始终为 NOT_RUN。未知 Token/费用不填零。

Resume 只接受同一配置、数据集、快照 fingerprint 的已完成 trial；遇到 in-flight/incomplete trial 必须先人工核对
费用、Ledger/UNKNOWN_EFFECT，不自动重发。Restart 必须使用新 experiment ID、目录和 Workspace。
这些恢复规则当前提供校验函数；没有自动执行/付费实验恢复入口。

## 当前准入

**NOT_READY**。阻塞项是实际未实现的能力，而非请求用户给出宽泛风险豁免：

1. 宿主机文件读取/网络隔离不可用，现有工具可能读到参考数据。
2. 逐 Trial/总实验的硬 Token 限制和费用预扣不可用，错误/流式请求可能没有完整 usage。
3. 实验总调用/总时间等预算尚未连接到付费配对执行入口；本轮只有准备与聚合接口。
4. 默认 Provider/model/price 故意未解析，且没有正式 Pilot 授权。

当前实现修复了现有单 Trial 请求上限、归因、边界与证据；没有把尚未连接的 Pilot 配置字段标为 ENFORCED。
下一轮应先提供真正隔离宿主机读取的执行环境，再实现特定 Provider 的 Token/费用预扣、总预算和 journal，
复用现有 CodingEvalRunner，最后才接受单独的付费 Pilot 授权。不运行 HELD_OUT_TEST 的真实模型实验。
