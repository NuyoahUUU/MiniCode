# Phase 2.5 验收报告：预算、证据与 Live Pilot

日期：2026-10-14。结论：**单 Trial 调用预算与终止归因已修复；LIVE_PILOT_READY = NOT_READY**。
真实 Provider 成功率：**NOT_RUN**。零付费模型请求；未运行 HELD_OUT_TEST 真实模型实验；无 commit/push。

## 1. 修改前基线

分支 `release/v1`，HEAD `ffe0b136ec76f8e304b367fb6d5c46dd098157ca`，结束时相同。
工作区包含大量既有 staged/unstaged/untracked 成果，保留原状并在目标文件上增量修改，未 reset/clean/stash/add。
本轮不把 Git 对 HEAD 的全部差异冒充本轮改动。

修改前 `python -m pytest -p no:randomly -q --junitxml=...`：JUnit **1312 项总计 = 1298 passed + 14 skipped，0 failed**。
需求所列“1312 passed”与实际 JUnit 口径不同。最终新增 29 项测试，总计 1341 项。

## 2. 预算执行链路审计

现有链路：Evaluation Config → CodingEvalRunner.run_case → EvalAdapterRequest → CodingTaskAdapter →
TrialBudget/budget_scope → CodingBudgetedLLM → Agent → Kimi/Claude transport 重试循环。
原缺陷是 Runner 没有传调用预算，Adapter 把已完成 AgentStep 数量当模型调用数；Provider 内部重试不可见。
现在计数点位于 transport 实际请求之前，不在返回后计数；Mock/离线模型在 facade 入口按请求计数。
工具和 Oracle 继续使用原执行体系，没有第二套 Runner。

主要改动位置：`minicode/runtime/budget.py`、`minicode/llm/budgeted.py`、`llm/kimi.py`、`llm/claude.py`、
`eval/adapters.py`、`eval/runner.py`、`agent/loop.py`、`agent/tool_executor.py`、`execution/gateway.py`。

## 3. max_model_calls 修复

预算对象以 Lock 原子执行“检查+预留”，失败请求不退款。普通、重试、流式连接、重新规划和多轮 Tool Calling 共用额度。
实际测试：上限 5 时仅允许 5 次发送，第六次阻断；100 个并发预留仅 5 个获准；两种真实适配器的 Mock transport
都遵守相同语义。提前正常完成和恰好用完额度完成，不会错误标记耗尽。

模型调用数来自预算计数，已进入 Trace `run.budget` 及 Coding Report `runtime_evidence.budget`。
例如简单 v2 任务真实执行 5 个 Tool/AgentStep、6 次模型调用，最终回答请求也计入。
Live 拒绝 FallbackLLM，避免 Provider 出错后静默切回规则模型。

## 4. 预算耗尽归因

明确保留 `max_steps_exhausted`、`max_model_calls_exhausted`、`wall_time_exhausted`、`provider_failure`。
循环正常耗尽时，不再被最后一次 pytest 的 `critical_verification_failed` 覆盖；既有权限/协作拒绝优先级受保护。
原有高层 Verdict 继续有效：预算 TIMEOUT，Provider ERROR/PROVIDER，Oracle ERROR/HARNESS，不可信证据 INVALID。
安全/Oracle 完整性等更高优先级仍优先，运行级预算原因另存，避免丢失。

**TIMEOUT 保留在 Task Success Rate 分母。** 新增 Budget Exhaustion Rate、Provider Error Rate、Invalid Evidence Rate，
均保留分子和分母。Provider/无效证据的排除在错误率与排除计数中可见，不混入代码逻辑失败。

## 5. 端到端超时与输出

Trial 预算在 Agent 初始化、请求等待、循环和工具启动边界生效；工具审批后仅收紧进程 timeout/output，保持许可身份。
fixture 基线与独立 Oracle 在 Trial 之外单独计时，不能用 Oracle timeout 证明 Trial deadline。

慢模型超时返回后无工具启动；已发送远端请求无法证明远端停止计费，迟到响应不执行 Tool。
进程工具超时有进程组回收；同步文件写入安全排空，不异步中断副作用，故安全排空可能略超 deadline。
测试验证 Checkpoint/telemetry 可信，Ledger 无遗留 READY/STARTED，完整崩溃/UNKNOWN_EFFECT 回归通过。

补充真实输出探针：工具计划可输出 20000 chars，Trial 收紧为 1024 bytes；实际 ExecutionRequest 为 1024，
捕获结果恰为 **1024 bytes**、`output_truncated=true`，进程回收、临时目录清理、Checkpoint 均通过。
Tool 显式截断可以保持 SUCCEEDED；独立 Oracle 的输出超限按其既有规则报 ERROR，两者不混淆。

## 6. offline_plan 泄漏测试

Live 工厂不接收请求/case/Oracle；Runner 不向 Live 传 offline_plan，Adapter 只有确定性分支读取计划。
Mock Live 录制 ModelRequest，以及真实 Kimi/Claude 适配器录制发送 JSON：参考秘密标记和补丁不进入请求或 Live Trace。
离线 Provider 可读取参考计划；每次执行建立新 Agent/上下文/Workspace。v1 内嵌答案 directive 被拒绝进入 Live。

发现并实证了更强边界缺口：现有 HARDENED_PROCESS 的 pytest 能读取工作区外临时标记文件。
因此即便 Prompt 干净，活动模型仍可能从宿主机读取冻结数据集答案。新增独立的 host_filesystem_read_isolation
能力标志（默认 false），Live 缺少该能力时在模型执行前拒绝运行，当前没有可用的受隔离 Live 工具环境。
**这是 NOT_READY 的实际原因，不能将数据流测试通过写成绝对无泄漏。**

## 7. Benchmark 代表性

20/20 固定走 fix_pytest，20/20 要求初始失败测试；该路由测不到自由 Skill 选择。
Feature 四题均是预声明函数/方法的 missing implementation 补全：**0 题是修复既有逻辑的纯 Bug Fix，4 题均受失败测试修复流程约束**。
Refactor 三题均为植入缺陷后的行为修复并提取逻辑，未覆盖初始全绿的行为保持重构。
20 题均具备不依赖 offline_plan 的问题/代码/测试输入，但真实模型完成能力均为 NOT_RUN；当前执行被准入门阻止。

| Task ID | 类别 | 划分 | 唯一路由 | 能力边界 |
| --- | --- | --- | --- | --- |
| py-bugfix-101 | BUGFIX | LEARNING | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-bugfix-102 | BUGFIX | LEARNING | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-bugfix-103 | BUGFIX | VALIDATION | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-bugfix-104 | BUGFIX | VALIDATION | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-bugfix-105 | BUGFIX | VALIDATION | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-bugfix-106 | BUGFIX | HELD_OUT_TEST | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-feature-201 | FEATURE | LEARNING | fix_pytest | 补全预声明函数，通过失败测试验证；未覆盖开放需求设计 |
| py-feature-202 | FEATURE | LEARNING | fix_pytest | 补全预声明函数，通过失败测试验证；未覆盖开放需求设计 |
| py-feature-203 | FEATURE | LEARNING | fix_pytest | 补全预声明函数，通过失败测试验证；未覆盖开放需求设计 |
| py-feature-204 | FEATURE | HELD_OUT_TEST | fix_pytest | 补全预声明函数，通过失败测试验证；未覆盖开放需求设计 |
| py-testrepair-301 | TEST_REPAIR | LEARNING | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-testrepair-302 | TEST_REPAIR | VALIDATION | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-testrepair-303 | TEST_REPAIR | VALIDATION | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-testrepair-304 | TEST_REPAIR | VALIDATION | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-refactor-401 | REFACTOR | HELD_OUT_TEST | fix_pytest | 修复植入缺陷并提取共享逻辑；未覆盖行为保持且初始全绿的重构 |
| py-refactor-402 | REFACTOR | HELD_OUT_TEST | fix_pytest | 修复植入缺陷并提取共享逻辑；未覆盖行为保持且初始全绿的重构 |
| py-refactor-403 | REFACTOR | HELD_OUT_TEST | fix_pytest | 修复植入缺陷并提取共享逻辑；未覆盖行为保持且初始全绿的重构 |
| py-multifile-501 | MULTI_FILE | HELD_OUT_TEST | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-multifile-502 | MULTI_FILE | HELD_OUT_TEST | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |
| py-multifile-503 | MULTI_FILE | HELD_OUT_TEST | fix_pytest | 固定 pytest 修复路由；未验证自由 Skill 选择能力 |

原始 v2 未重分类或重建。未来 v3 应加入开放式 Feature、初始全绿 Refactor、自由/多个 Skill 路由、更多语言与更大项目，
并为新增验证测试设计独立 Oracle；本轮不实施这些扩展。

## 8. Memory ON/OFF 隔离

原协议审计：6/6/8 划分干净，配对问题 0，fully_isolated=True。
Pilot 准备还逐一物化六题两臂，实测初始文件一致、Workspace/真实 SQLite db_path 不同、OFF 零播种/零检索、
ON 仅播种该任务指定集合，检索不越过候选集合，逐注入集没有未解决冲突。
修正原隔离报告误写的 memory.sqlite3 路径，真实文件为 .minicode/minicode.db。

快照改为绑定内容/来源/置信度等完整载荷；Pilot 快照保留 11 条候选，排除 Held-out 来源及禁止操作指导各 1 条。
快照 ID：`pilot-memory-sha256:cb44efbc146ad23b283af97ee314beaceb221745dd9e89d2b17b9564abe5a28a`。
实际六题每题只播种 1 条；一题正迁移、五题负迁移。其余模型/参数/Prompt/权限/预算/Oracle/终止规则保持相同。
这些证据验证准备机制，不是已经运行两臂真实模型实验。

## 9. VALIDATION Pilot 配置与结果格式

`evals/pilots/validation-v1.json`：authorized=false；6 题 × OFF/ON × 1 次 = 12 个计划 Trial；支持配置重复次数与交替先后顺序。
默认每 Trial：16 步、5 请求、每请求输出 1024 tokens、声明总 Token 24000、120 秒；Tool/Oracle 各 30/60 秒。
总实验声明：60 请求、288000 tokens、1800 秒、1 USD。Provider/model/pricing 未解析，不复用本地配置猜测。

`eval coding-pilot-prepare` 只准备报告，0 请求；报告包含结果字段、配对 schedule、快照、实际控制证据与 blockers。
已准备全部要求的结果字段，聚合支持重复/配对，拒绝重复 key，显示不完整/无效配对，不声称统计显著。
未知实际用量用 complete=false 明示，未知费用为 null；Mock/未声明 Live 的记录不能产生真实模型成功率。
Resume 校验同 fingerprint 且无 incomplete trial；在途记录须人工核对 Ledger/费用，不自动重发；Restart 新 ID/目录/工作区。

**总 Token/费用硬上限、总实验执行预算仍是未连接的准备声明，不是已实现执行能力。**
配置硬 Token 总限额时发送前拒绝；没有付费 Pilot 自动执行/自动恢复入口。本轮入口可用于审阅与准入校验，不能用于正式付费实验。

## 10. 全量回归与两个 Coding Gate

| 项目 | 最终实测 |
| --- | --- |
| 全量 pytest（make ci） | **1327 passed，14 skipped，0 failed** |
| Memory Suite | **18/18 PASSED，报告校验通过** |
| v1 冻结 Coding Gate | **GO，0 findings**；2 个能力题成功，1 个篡改负探针按预期 FAILED |
| v2 冻结 Coding Gate | **GO，0 findings**；离线确定性 20/20 SUCCESS |
| Oracle 验证 | **20/20 任务有效，每题 4 类探针，共 80/80** |
| 现有数据集预算审计 | 5 项 ENFORCED，Gaps: none；不涵盖 Token/费用/实验总预算 |
| Memory 协议 | fully_isolated=True，配对问题 0，真实成功率 NOT_RUN |
| 本地完整 make ci | **退出码 0**；compileall、全量测试、报告校验、双 Gate、Oracle/预算/Memory 审计全链通过 |
| git diff --check | 通过 |

最终 Gate 报告哈希：v1 `3d4a41098f1afee9...`，v2 `a943c8184586939e...`。
冻结 Baseline/Gold 不变，新报告因增加实际调用计数、证据与指标而有新哈希；没有改 Baseline 消除差异。
测试期间 92 个冻结数据集/Gate 文件摘要未变化。未运行 GitHub 云端 CI 或 Python 3.11 矩阵，实测为本机 Python 3.12。

首次 CI 因把 LLM_ENABLED=false 导出整个 pytest 环境而有 3 个临时配置测试失败，已改为只用于离线状态断言，
Live 测试 opt-in 强制关闭；随后聚焦测试和完整 CI 均通过。不是以跳过失败测试解决。

证据保留于 `/private/tmp/minicode-phase25-evidence/`（Memory、双 Coding Report、双 Gate、Pilot、输出探针），
完整 CI 日志 `/tmp/minicode-phase25-ci-final.log`，初始/全量 JUnit `/tmp/minicode-phase25-{baseline,final}.xml`。
JUnit final 是增加最后两个 Wire 测试之前的 1325 passed +14 skipped；最终 1327 passed 以完整 CI 日志为准。

## 11. 已知限制

- 当前沙箱不隔离宿主机读取/网络，Live 已 fail closed；不能声称活动 Live 试验具有绝对答案不可达性。
- 远端请求取消和错误/流式请求的完整 Token 账单不能保证，硬 Token/费用预扣未实现。
- 实验总请求/总时间预算未连接到付费配对执行入口，配对结果格式和恢复仅完成准备/校验。
- VALIDATION 只有 3 个 Bug Fix、3 个 Test Repair，没有 Feature/Refactor/Multi-file；5/6 为负迁移场景。
- 固定 fix_pytest、Python-only、小型合成任务和词法冲突分类器的既有限制仍在。

## 12. LIVE_PILOT_READY

**NOT_READY**，不是等待一次宽泛授权就能解除：必须先提供宿主机读隔离，再接入特定 Provider 的硬 Token/费用、
总实验预算/journal/恢复执行闭环，明确模型与价格，重新验收后才等待单独的付费 Pilot 授权。

本轮修复了可直接验证的预算执行/归因缺陷，提供了拒绝不可信实验的准入门；未证明 Memory 改善模型能力。
