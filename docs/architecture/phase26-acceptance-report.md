# Phase 2.6：Live Pilot 安全隔离与预算验收报告

日期：2026-10-15。结论：**LIVE_PILOT_READY = NOT_READY**。
本轮完成容器工具/Oracle 隔离、三级 Token 与实验费用预算、持久化 journal 和自动准入检查；真实 Provider 的模型、输入成本上界和价格仍未核定。没有进行真实付费模型调用，没有进行 Memory 效果实验。

## 1. 修改前基线

- 目录：`/Users/sunliang/Documents/Playground/MiniCode`；分支 `release/v1`，HEAD `ffe0b136ec76f8e304b367fb6d5c46dd098157ca`。
- 开始时已有大量 Phase 2.4/2.5 暂存、未暂存及未跟踪成果；沿用当前工作区增量开发，未 reset/clean/stash、未暂存、未提交、未推送。
- 初始完整 pytest 通过，与 Phase 2.5 的 **1327 passed、14 skipped** 基线一致。
- 旧进程后端不提供宿主机读取/网络隔离，单 Trial 请求上限已有，Token/费用/总实验 journal 未闭环。本轮复用已有调用计数和 Ledger，没有重复实现另一套 Runtime。

## 2. 宿主机隔离

新增显式选择的 `ContainerSandbox`，旧离线后端保持原用途，Live 不自动降级。
实际测试镜像：`sha256:bfaf70af89b2569b3fe3e207d1cbab7ac1e440bd5d34b1a4e53da38fdb4ccfc2`。

- 唯一任务快照挂载；排除 `.git`、`.minicode`、敏感文件、虚拟环境与缓存；拒绝符号链接及特殊文件。
- 非 root、只读根文件系统、无网络、无 capability、no-new-privileges、私有 PID/IPC；限制 CPU、内存/swap、进程数、文件大小、描述符、输出与墙钟。
- 不挂载 HOME、SSH/云凭据或 Docker socket；Provider Key 留在宿主可信 Gateway。
- 原生文件读/列出/搜索/补丁也进入容器 Worker。正常 pytest 与子进程共享隔离；补丁仅在成功后同步复制已批准文件。
- `git_diff`、`read_skill_resource` 在此路径拒绝，防止未迁移入口回落宿主执行。当前固定 Coding 任务可以正常完成，不是“拒绝所有操作”的假通过。
- 独立 Oracle 的基线及后验代码执行同样进入单独容器。冻结 `coding_oracle.py` 未修改，使用 JSON 包装其原判定，不反序列化 pickle。
- 镜像排除候选 Memory 池、离线 Provider 和非必要 Eval 模块；不只检查 Prompt 是否干净。

**Sandbox/Oracle 14 项实测全部通过、0 skipped。** 覆盖合法读/pytest、越界/穿越/symlink、Python/Shell、模拟宿主秘密、模拟 Provider Key、网络、只读、正常修复、超时回收、控制进程遭 SIGKILL 后的容器内墙钟终止，以及研究工件不可读。
所有攻击探针仅使用临时模拟文件和模拟凭据，没有读取真实 SSH Key、真实 Provider Key 或用户私密文件。

容器不是针对内核/运行时漏洞的绝对安全保证。Docker daemon、镜像与内核仍是可信基础；按实际配置与探针验收，不能由“有 Docker”推断安全。

## 3. Token Budget

新增独立 `ExperimentBudgetLedger` 与 transport 级 `ModelResourceBudget`，三级预算均在请求前检查：

| 级别 | 实际约束 |
| --- | --- |
| Request | 核定的输入上界、实际输出 cap、传输 payload 大小；无法核定上界则拒绝 |
| Trial | Token、调用次数；与已有 TrialBudget 取更严格限制，拒绝时不生成虚假的未知请求 |
| Experiment | OFF/ON 共享已报告与预留占用、调用总数、deadline；预留采用数据库原子事务 |

`max_tokens` 和 `temperature=0` 在实际发送边界强制设置；重试与 stream 仍走同一预算入口。
OpenAI-compatible Usage 对输入/输出、缓存/Reasoning 子集显式校验；不重复计子集，不把未知 Provider 字段猜成已有合同。
完整 Usage 结算；流式累计 Usage 仅结算一次。错误、部分流、缺失/异常 Usage 保留预留并停止后续发送。
可信完整响应即使迟于本地 deadline，也保留真实报告的 Usage。Provider 超过上界则保存实际值并停止，不截断实际数据制造合规。

本轮未实现通用 Token 上界证明。`request_bound_source` 和核定标志必须对应实际 Provider/Model 合同；默认未核定，**TOKEN_BUDGET_ENFORCED = NOT_VERIFIED**。
本地字节数不是 Provider Token 数；Reserved、Reported、Estimated（未估算时 null）、UNKNOWN_USAGE 分开记录。

## 4. Cost Budget

PriceSnapshot 明确 Provider/Model、版本、生效日、来源、币种、输入/输出/缓存价格与 Reasoning 口径；金额使用 Decimal 字符串。
缺失、非法、身份/币种不符或执行路径不支持的价格口径不能通过准入。缓存价格未知时不假设折扣。

- Estimated Cost：根据请求上界预留。
- Reported Usage Cost：根据可信 Usage 和配置价格计算。
- Billed Cost：没有账单连接器，保持 null。

当前没有真实价格来源，因此没有编造或报告真实实验预计费用。旧配置的 1 USD 是声明的本地预算额度，不是已核定价格或账单保证。
测试中的价格全部标记为 synthetic/test，仅验证计算与停止，不代表任何实际 Provider 价格。
本地准入不是绝对支付硬上限。`require_provider_spending_cap=true` 时，当前缺少实际 Provider 支付/配额证明，必须 NOT_VERIFIED、保持 NOT_READY；默认不要求该绝对账单保证，因此该项 NOT_APPLICABLE。

## 5. Budget Ledger

SQLite `BEGIN IMMEDIATE` 和 `synchronous=FULL` 保证跨连接/进程预留与事件同事务提交。稳定 request ID、幂等结算、冲突回调拒绝、持久 deadline 和配置绑定均有测试。

- 并发预留不重复使用父余额；Token、调用与费用拒绝记录 BUDGET_EXHAUSTED。
- 真正子进程 `os._exit` 后，已预留/已开始的占用仍存在；恢复标记 UNKNOWN_USAGE，不自动重发或释放。
- 可信人工对账可幂等结算，保留此前未知状态与事件历史。
- schedule 在执行前持久化；总额耗尽时剩余项为 NOT_EXECUTED，已执行预算失败仍出现在报告与分母。
- 预算、事件、schedule 从单事务导出，携带事件序号；Trial 结果是终止时快照，迟到对账以最新 SQLite/事件为准。
- 正式 Pilot 输出保留 Trial 实际工作区、Trace、ToolCallLedger、Checkpoint；它们不进入工具挂载。

最新预算专项 **35 passed**；扩大后的 Ledger/Checkpoint/恢复专项曾实测 **105 passed**，全部相关测试也纳入最终完整 pytest。
新增容器副作用不确定探针在补丁复制后抛错，验证 STARTED 保留、UNKNOWN_EFFECT、retry_allowed=false；正常容器修复验证 Checkpoint/Trace/终态一致。

六题 × 两臂的真实 Runtime + Mock transport 样本：**12 个独立 Provider 对象、12 次模拟请求、84 个模拟报告 Token**，OFF/ON 各 6 次、各 42 Token。测试价格计算值 0.000108 USD 仅为 synthetic 示例，Billed Cost=null。
单调用总额样本：仅 1 次 Mock 请求，余下 **11 个 Trial 明确 NOT_EXECUTED**；没有静默丢弃计划任务。

## 6. Offline Plan 隔离

保留原零参数 Provider 工厂、Live 不传 offline_plan、拒绝 v1 内嵌答案 directive 的边界。
现有真实适配器 wire payload/Trace 秘密标记测试与新增镜像内容探针通过：冻结数据集、参考计划、候选池与离线 Provider 不在工具环境中。
Oracle 包装也不向容器传递参考补丁内容；原冻结判定仍由独立检查执行。

参考答案/实验臂专项 **37 passed、0 skipped**。不把伪造 capability 的 Mock 数据流测试当作 OS 证明；OS 证明来自另列的 14 项容器实测。

## 7. Experiment Isolation

仍使用 VALIDATION 的 6 个任务，不使用 HELD_OUT_TEST。准备检查逐题核对同初始文件、独立 Workspace/SQLiteStore、OFF 零播种、ON 仅本题候选。
两臂模型、完整独立请求、temperature、输出与执行预算、权限、Oracle、终止规则相同；每 Trial 新建 Provider，拒绝复用对象，不共享本地响应缓存或会话 ID。
六题的 12 个配对 Mock Trial 已运行并保存，预算共享、内容存储隔离；Mock 结果明确标记 MOCK，Live 成功率始终 NOT_RUN。
这些结果不证明 Memory 改善真实模型，也不能证明远端 Provider 的内部实现。

## 8. 测试结果

| 检查 | 结果 |
| --- | --- |
| 最终完整 pytest（make ci） | **1373 passed，14 skipped，0 failed** |
| Sandbox/Oracle OS 专项 | **14 passed，0 skipped** |
| 最新 Token/Cost/Budget 专项 | **35 passed** |
| Memory Suite | **18/18 PASSED，报告校验通过** |
| Coding Benchmark v1 | **GO，0 findings** |
| Coding Benchmark v2 | **GO，0 findings，20/20 离线能力任务成功** |
| Oracle 验证 | **20/20 任务有效，80/80 探针 PASS**；原始结果保留在 benchmark-validation.json |
| 完整 make ci | **退出码 0**；源码运行前后摘要相同 |
| 冻结资产/Oracle 文件 | **93 个文件摘要检查，0 变化** |
| git diff --check | **通过** |

最终全量耗时 162.80 秒，单机 Python 3.12；未运行 GitHub 云端 CI 或 Python 3.11 矩阵。
首次 CI 的 120 个收集错误来自 `.venv/bin/pytest` 不带项目根导入路径；Makefile 改为同一解释器的 `python -m pytest` 后完整通过，没有删测试或降低断言。

完整证据目录：`/private/tmp/minicode-phase26-evidence/`。
重点：`ci-verified.log`、`ci-verification.json`、`final-readiness.json`、`container-verified.xml`、`budget-final.xml`、`memory/report.json`、`paired-mock/`、`budget-stop-mock/`、`frozen-verification.json`。

## 9. 剩余风险

1. 尚未选择真实 Model/端点并核定其输入 Token 上界、Usage/Reasoning 口径与完整价格快照；不能声称已可运行真实付费实验。
2. Provider 接受请求后的取消、实际 Usage 和最终账单可能不确定；不能由本地 timeout 推断零费用。未知占用必须人工可信对账。
3. Docker/kernel/image 仍需信任；普通工作区路径判断不能代替本轮容器边界。宿主硬崩溃可能留下已退出 Docker 元数据/证据文件，需按标签和账本人工回收，不能直接重试工具。
4. 仅支持当前 OpenAI-compatible Usage；原生 Anthropic/独立 Reasoning 计费和未迁移工具拒绝。Oracle/工具回收属于有界安全排空，可能略越过实验 deadline，但不会继续启动 Trial/请求。
5. 默认仓库配置未绑定本机镜像；本机验证所选不可变镜像不自动替用户选择未来运行环境。
6. VALIDATION 仍仅包含 3 个 Bugfix、3 个 Test Repair，固定 fix_pytest；没有新增 Benchmark、Skill 或 Memory 架构。

## 10. Live Pilot Readiness

下表来自已选择上述不可变镜像的自动检查，付费请求为 0：

| 准入项 | 状态 |
| --- | --- |
| HOST_FILESYSTEM_ISOLATED | PASS |
| PROVIDER_SECRETS_ISOLATED | PASS |
| NETWORK_POLICY_ENFORCED | PASS |
| MODEL_CALL_LIMIT_ENFORCED | PASS |
| TOKEN_BUDGET_ENFORCED | **NOT_VERIFIED：实际 Provider 请求输入上界未核定** |
| EXPERIMENT_BUDGET_ENFORCED | PASS |
| COST_LIMIT_CONFIGURED | **FAIL：完整价格快照缺失** |
| PROVIDER_SPENDING_CAP_VERIFIED | NOT_APPLICABLE；要求绝对账单上限时则 NOT_VERIFIED |
| OFFLINE_PLAN_NOT_EXPOSED | PASS |
| INDEPENDENT_ORACLE_VERIFIED | PASS |
| EXPERIMENT_ARMS_ISOLATED | PASS |
| LEDGER_RECOVERY_VERIFIED | PASS |
| CI_REGRESSION_PASSED | PASS |
| PROVIDER_PARAMETERS_CONFIGURED | **FAIL：Model/端点仍为占位配置** |

**LIVE_PILOT_READY = NOT_READY**。NOT_VERIFIED 没有被当作 PASS。
默认 `validation-v1.json`、新 `smoke-v1.json` 均为 `authorized=false`；READY 资格也不等于真实付费授权。

## 11. 下一阶段

先核定真实 Provider/Model、可靠请求上界与来源、价格快照、允许费用及停止条件，显式选择并重新验证 Sandbox 镜像。
需要绝对支出上限时先取得可执行的 Provider 侧限制证据；当前没有可用接口，不应豁免。
只有必需准入项全部通过后，才考虑另行授权一个最小 Smoke Pilot。本轮不建议立即发起真实模型实验。
