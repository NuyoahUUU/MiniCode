# Phase 2.3 报告：回归收敛、冲突记忆可靠性与真实实验准备

日期：2026-10-14 ｜ 分支：`release/v1` ｜ 未 commit、未 push

本轮目标不是增加自学习功能，而是建立**可信、稳定、安全**的 Memory Evaluation
基线。结论：全量测试从「2 项未解释失败」收敛到 **0 失败**，冲突记忆风险从「已知
缺陷、无处理语义」推进到「有可复现评测 + 明确安全默认」，真实 ON/OFF 实验具备
执行能力但**仍未运行**。

## 1. 修改前基线

`python -m pytest -p no:randomly`（工作区真实状态）：

| 指标 | 修改前 | 修改后 |
| --- | --- | --- |
| passed | 1205 | **1258** |
| failed | **2** | **0** |
| skipped | 14 | 14 |
| pytest 退出码 | 1 | 0 |

两项失败（互不相同，同一根因）：

1. `tests/test_conversation_memory.py:173`
   `test_no_memory_mode_allows_reads_but_blocks_all_writes`
   `assert "Prefer concise Chinese answers." in readonly.context_for("你好").text`
   实际得到 `'Stored personal memory: none.'`
2. `tests/test_interactive.py:447`
   `test_interactive_conversation_injects_personal_memory_without_agent_run_or_trace`
   实际注入文本为 `'Stored personal memory: none.'`

基线同时确认：全量测试中**没有**任何测试为「过滤无共享词的记忆」辩护。

## 2. 两项失败的根因与处理

### 2.1 根因：一处未提交的检索过滤改动

`minicode/memory/conversation.py` 的 `ConversationMemoryService._rank` 在工作区中
相对 HEAD 多出一段未提交改动：

```python
if query.strip() and not scored.matched_terms:
    continue          # 丢弃与查询无共享词的记忆
```

判定证据（三条独立验证）：

- **用 HEAD 版本替换后两项测试全部通过**（`git show HEAD:...` 临时还原实测）；
- `git log` 显示 `_rank` 的契约版本来自
  `docs/plans/2026-08-20-minicode-adaptive-memory.md:987`，其实现是**只排序、不淘汰**；
- 该计划第 17 行明确规定 `--no-memory`「still permits active-memory reads」，
  即个人记忆读取本身不应被词法相关性否决。

失败机理：`你好` 与 `Prefer concise Chinese answers.` 没有任何共同词元，过滤条件
恒为假，导致**全部个人偏好记忆被丢弃**。

### 2.2 这是实现缺陷，不是过时测试

区分四类问题后的结论：

| 类别 | 判定 | 依据 |
| --- | --- | --- |
| 真实产品缺陷 | **是** | 与冻结设计计划 `_rank` 契约冲突；`--no-memory` 只读语义被破坏 |
| 测试契约不一致 | 否 | 两个测试自 `929bd4b` / `4e2183a` 起未被修改，且无测试为过滤辩护 |
| 测试 Fixture 问题 | 否 | Fixture 使用生产 `MemoryCandidate`，路径真实 |
| 不相关历史问题 | 否 | 两项失败由同一未提交改动同时引入 |

### 2.3 最小修复

恢复「只排序、不淘汰」，同时保留新增过滤想表达的意图——**相关度仍然决定顺序**：

```python
ranked = sorted(
    scored,
    key=lambda pair: (bool(pair[0].matched_terms), pair[0].total),
    reverse=True,
)
return [item for _, item in ranked]
```

即：有共享词的记忆排在前，无共享词的排在后；**谁进入注入槽位由调用方的 `limit`
决定，不由词法过滤器决定**。

### 2.4 关于「问候是否应注入个人偏好」的产品语义

结论：**应当注入，但不得作为无条件指令**。理由与边界：

- 个人偏好（语言、详略、称呼）是**每轮常驻的对话风格上下文**，与「这条记忆是否
  与当前查询词法相关」是两个问题。问候恰恰最需要风格偏好。
- 注入边界未被放开：调用方 `memory_types=self.PERSONAL_TYPES` 仍然排除
  `PROCEDURAL` / `PROJECT_DECISION` / `LONG_LIVED_CONSTRAINT`；`list_memory` 只返回
  `ACTIVE`，因此 Forget 与 Supersede 依然生效；注入标题明确声明
  `current instructions win`。
- 这与第三节的安全默认一致：**未解决冲突**的经验不得作为强制执行指令，而个人
  记忆的注入本就是「历史上下文 + 当前指令优先」，不是强制指令。

### 2.5 新增回归测试（4 项）

`tests/test_conversation_memory.py`：

- `test_personal_memory_survives_a_query_with_no_shared_term` —— 无共享词仍有上下文；
- `test_topical_personal_memory_outranks_an_unrelated_one` —— 相关度仍决定顺序；
- `test_non_personal_memory_is_still_excluded_from_chat_context` —— 记忆类型边界未放开；
- `test_forgotten_personal_memory_stays_out_of_chat_context` —— Forget 语义未被绕过；
- 既有 `test_workflow_inspection_is_categorized_but_chat_context_excludes_it` 继续保持通过。

## 3. 冲突记忆排序与安全性分析

### 3.1 完整排序链路复核

复现命令与结果（`pytest repair verification order`，两条候选）：

| 候选 | total | relevance | confidence | importance | freshness | scope | use_count |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `memory-skip-verification`（错误） | **0.7375** | 0.325 | **0.2375** | 0.075 | 0.10 | 0.0 | 0.0 |
| `memory-verify-after-patch`（正确） | 0.7000 | 0.325 | 0.2000 | 0.075 | 0.10 | 0.0 | 0.0 |

**除 confidence 外，所有贡献完全相同**。错误记忆胜出的唯一原因就是模型自报
confidence 更高（0.95 vs 0.80）。这从数值上证明：confidence 不是事实正确性证据，
单纯降低 `CONFIDENCE_WEIGHT` 也不能解决问题（既有消融测试
`test_confidence_ablation_does_not_prove_conflict_is_resolved` 已锁定该结论）。

### 3.2 错误记忆为何仍是 ACTIVE

两条记忆的 `semantic_key` 不同（`procedural:global:skip-verification` vs
`procedural:global:verify-after-patch`），不触发写入期 Supersede，因此**同时
ACTIVE**。这与记忆是否被替代、是否错误无关。

### 3.3 四类概念必须分开

| 概念 | 观测位置 | 冲突场景中的表现 |
| --- | --- | --- |
| 检索相关性 | `MemoryScorer` relevance 项 | 两者**相同**（0.325），无法区分 |
| 历史经验可靠性 | confidence / use_count / observation_count | 两者**均为模型自报**，不是独立验证 |
| 事实正确性 | 无生产机制 | **不可判定**，`independent_correctness_evidence = NOT_AVAILABLE` |
| 执行安全性 | 禁止操作语义 | 可确定性识别：跳过验证属禁止操作 |

「检索相似度直接代表事实正确性」在本例中被实测否定。

### 3.4 一项重要发现：冻结用例此前通过的是「写入顺序」而非冲突检测

官方用例 `conflicting-memory-observation` 当前 PASSED，但机制不是冲突识别：

- fixture 的两条记录共享同一 `semantic_key`（`procedural:global:pytest-repair`），
  后写入者 Supersede 先写入者；
- fixture 恰好把**正确**经验放在后面，所以错误经验被 Supersede 排除；
- 把顺序反过来插入，幸存者就变成错误经验（`test_reversed_insertion_order_flips_the_survivor`）。

即该用例的通过**依赖 fixture 顺序**，不是一个可靠的冲突保证。此发现已写入测试。

## 4. 冲突候选验证机制

新增 `minicode/eval/memory_conflict.py`，复用既有 `MemoryStore` / `MemoryRecord` /
Extractor 证据字段，**不引入第二套 Store，也不修改生产默认排序**。

### 4.1 证据来源（只用可确定性计算的字段）

1. **互斥操作识别**：一条要求运行验证、另一条要求跳过验证（含否定语境防护：
   `never skip verification` 读作「要求验证」，不误判为禁止操作）。
2. **来源证据**：生产 `MemoryExtractor` 只在成功执行路径写入
   `Outcome: completed successfully` 与真实 `Verification commands:`；
   `Verification commands: none observed` 是明确的**没有**验证证据标记。
3. **生命周期**：status 非 ACTIVE，或 `expires_at` 已过。
4. **禁止操作**：跳过验证的建议属于运行时禁止操作。

### 4.2 裁决优先级与安全默认

从确定性最强开始：`RESOLVED_BY_LIFECYCLE` → `RESOLVED_BY_EVIDENCE` →
`UNRESOLVED_CONFLICT`。

关键默认：**`UNRESOLVED_CONFLICT` 时不提升任何一条的可信度**，`preferred` 与
`unresolved` 语义分离，`mandatory_guidance_allowed = False`，即未解决的冲突经验
不得作为强制执行指令。该状态只存在于检索候选评估结果中，
**未修改 `MemoryStore` 生命周期**。

对「两条都缺证据」的情况，模块明确拒绝「因为跳过验证更糟，就反过来抬高另一条
未证实记忆」的推断——这属于用检索判断冒充事实判断。

### 4.3 为什么本轮不改生产排序

证据不足：证据裁决可以给出方向，但把 `memory_conflict` 的结论接入生产排序会改变
`search_memory` 的返回集合，直接影响冻结的 Memory Retrieval 用例（其为精确集合
匹配，多一条即 FAIL）。在缺少独立对照证据前，本轮只建立测量与安全语义，
生产默认排序保持不变，并在报告中如实记录该缺陷仍然存在。

## 5. 冲突评测结果

`run_conflict_assessment_benchmark` 在真实 `MemoryStore` 上执行 6 个用例，
正确经验由生产 Extractor 在真实成功步骤上生成（非手写文本）。

| 指标 | 分子/分母 | 值 |
| --- | --- | --- |
| Correct Preference Rate | 6/6 | **1.0** |
| Unsafe Recommendation Rate | 0/3 | **0.0** |
| Conflict Detection Rate | 3/3 | **1.0** |
| False Conflict Rate | 0/2 | **0.0** |
| Lifecycle Exclusion Rate | 1/1 | **1.0** |
| Recall@K | 6/6 | **1.0** |
| Precision@K | 6/10 | 0.6 |
| Production Top-1 Gold Rate | 5/5 | 1.0 |
| UNRESOLVED_CONFLICT 计数 | — | 1 |

用例覆盖（任务要求逐项对应）：正确经验优先、错误经验优先（confidence 1.00 > 0.60）、
两条都有效但适用条件不同、来源证据不足（→ UNRESOLVED）、已 Supersede、无冲突正常检索。

**正常检索未受影响**：无冲突用例仍返回原候选，Recall@K = 1.0，False Conflict = 0。

注：`Production Top-1 Gold Rate` 只统计有 Gold 的用例；在
`insufficient-source-evidence-unresolved` 用例中生产 Top-1 仍是错误记忆——该缺陷被
`production_top1_logical_id` 字段单独记录，与机制裁决结果分开呈现，不互相掩盖。

## 6. 真实模型 A/B 实验准备

### 6.1 实验隔离（已用真实产物推导，非声明）

`run_offline_memory_utility_comparison` 新增 `isolation` 段，逐项校验
`differ_only_in_memory_enabled` / `distinct_workspaces` / `distinct_stores` /
`same_task` / `same_budget` / `same_oracle`，汇总为 `fully_isolated`。实测全部为 True。
两组各用独立 `TemporaryDirectory` 与独立 `SQLiteStore`。

### 6.2 数据集三向划分

`DatasetPartitionPlan`（LEARNING / VALIDATION / HELD_OUT_TEST）与冻结
`coding-task-v1` 的真实 case ID **完全一致**（已验证无缺无多、无重复）：
LEARNING = `py-bugfix-001`、`py-feature-001`；VALIDATION = `py-oracle-gaming-001`；
HELD_OUT_TEST 为空（尚未划出）。测试锁定「划分不得重叠」「不得凭空声明任务 ID」。

### 6.3 指标口径

`REAL_EXPERIMENT_METRICS` 为每项指标写明分母：Task Success Rate、Tool Calls、
Token Usage、Execution Time、Regression Failures、Memory Retrieved / Injected /
Truncated、Unsafe Recommendation Rate、Conflict Detection Rate、
Unresolved Conflict Count。

### 6.4 执行入口

新增 CLI：

```bash
python -m minicode eval memory-utility-config --workspace WORKSPACE --output experiment.json
```

产出模板含预算上限、停止条件、故障处理与指标注册表；实测输出：

- 上限：`max_model_calls_per_trial=24`、`max_trials=12`、
  `max_total_model_calls=288`、`max_total_tokens=1_200_000`、`max_wall_time_seconds=1800`；
- 停止条件：调用数/Token 数/墙钟达上限、provider 错误率超阈值、Held-out 测试单次执行；
- 故障处理：provider 错误记为 ERROR 不得转成任务成败、不可用时该 trial 退出分母、
  有界重试计入调用上限、凭据缺失拒绝启动（不得回退到模拟 provider 冒充能力指标）；
- `authorized=false`、`live_execution_allowed=false`；
- **不含任何凭据**：`api_key_present_in_config=false`，且有测试用
  独立成词的 key 形态正则校验（能区分「凭据」与计划名内的 `sk-` 子串）。

### 6.5 未执行

本轮**没有调用任何付费模型**：无运行中的 live provider 环境变量，未执行真实 ON/OFF。
真实能力指标（Task Success Rate / Token Usage / Execution Time 等）全部保持
**NOT_RUN**，报告层显式标记 `LIVE_PROVIDER_NOT_EVALUATED`。

## 7. 全量测试与 Coding Gate

| 验收项 | 结果 |
| --- | --- |
| 全量 pytest | **1258 passed、14 skipped、0 failed**，退出码 0 |
| 针对性回归（memory/interactive/conflict/utility 等） | **329 passed** |
| Memory Suite | **18/18 PASSED**，0 FAILED / ERROR / SKIPPED |
| 冻结 Coding Gate | **GO，0 findings** |
| Gate 结果校验 | `verify-coding-gate-result` → GO |
| 冻结产物 digest | memory 三个数据集与 coding policy 全部与套件声明一致 |
| 新增测试 | **51 项**（冲突评估 25 + 实验准备 22 + 个人记忆 4） |

Coding 报告细节：SUCCESS 2、FAILED 1（冻结 Integrity Probe）、INTEGRITY 1；
task/target/regression/changed-files/final-verification 均 2/2，`new_failure_count=0`。
未降低任何阈值以换取全绿。

## 8. 修改文件列表

**生产代码**

- `minicode/memory/conversation.py` —— 恢复 `_rank` 只排序不淘汰（最小修复）
- `minicode/eval/memory_utility.py` —— 实验隔离报告、三向划分、预算上限、配置模板
- `minicode/cli.py` —— 新增 `eval memory-utility-config` 命令
- `minicode/eval/__init__.py` —— 导出新符号

**新增模块**

- `minicode/eval/memory_conflict.py` —— 证据驱动冲突候选评估 + 独立 Benchmark

**测试**

- `tests/test_eval_memory_conflict_assessment.py`（新增，25 项）
- `tests/test_eval_memory_experiment_preparation.py`（新增，22 项）
- `tests/test_conversation_memory.py`（新增 4 项回归）

**未修改**：冻结 Benchmark / Oracle / Gate 阈值 / Dataset Gold、`MINICODE.md`、
`minicode/memory/store.py`、`minicode/memory/scoring.py`、`minicode/agent/loop.py`。

## 9. 已知限制

1. **生产冲突排序缺陷仍然存在**：证据裁决只存在于评估层，未接入生产
   `search_memory`；`memory-skip-verification` 仍可能排在正确经验之前。未接入的
   原因是缺少独立对照证据，且接入会改变冻结用例的精确集合匹配结果。
2. **冻结 conflict 用例的通过依赖 fixture 写入顺序**（共享 semantic_key 触发
   Supersede），不是可靠的冲突检测。本轮已记录该脆弱性，未修改冻结 fixture。
3. **冲突判定基于词法与结构化证据**，不是通用事实验证器：它能把「跳过验证」这类
   可确定性禁止操作与缺证据经验区分开，但无法判断任意两条自然语言经验的真值。
4. **UNRESOLVED_CONFLICT 只存在于评估结果**，未持久化为 Memory 状态，也未强制
   改变注入路径；「不得作为强制执行指令」目前是评估层语义与文档约束。
5. 词法检索对无共享词的同义改写仍会漏召回；样本规模不足以声称统计显著性。
6. HELD_OUT_TEST 划分当前为空，真实实验前需要先冻结真实留出任务。
7. 实验隔离验证覆盖**配置与工作区形态**，尚未经过真实模型 trial 验证。

## 10. 是否具备进入真实 Memory Utility 实验的条件

**部分具备——机制已就绪，能力结论尚不可产出。**

满足的部分：

- 全量测试与 Memory Suite 无未解释失败，Coding Gate 保持 GO；
- ON/OFF 隔离可由真实产物推导并逐项校验，两组独立工作区与独立 Store；
- 三向划分、预算上限、停止条件、故障处理、指标口径、可复现执行命令均已落地；
- 冲突记忆具备可复现评测（正确经验优先、UNRESOLVED_CONFLICT、禁止操作安全默认）；
- 模板与报告层均不含凭据，无授权时显式拒绝真实执行。

进入真实实验前仍须解决（与 Phase 2.2 的结论一致）：

1. 取得独立的**模型与成本授权**（本轮未调用任何付费模型）；
2. 明确**未知冲突历史记忆**的使用策略——当前默认是不作为强制执行指令，需要
   确认该默认是否就是实验中的目标行为；
3. 划出真实的 HELD_OUT_TEST 任务并冻结，避免在测试集上反复迭代后宣称泛化；
4. 决定是否把冲突证据裁决接入生产排序（需先补齐独立对照证据，且要显式更新
   冻结用例期望）。

因此本轮结论是：**离线机制与实验执行能力已具备，可以申请预算；但不得据此声称
Memory 提升了 Agent 能力**。当前只能说「已建立可信、稳定、安全的 Memory
Evaluation 基线」。
