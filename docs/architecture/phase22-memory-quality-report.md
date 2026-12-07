# Phase 2.2：Memory 检索与质量评估修复报告

日期：2026-10-14。执行方式：当前工作区串行增量修复、TDD、离线确定性评测。
未调用付费模型；未提交、暂存或推送；未进入 Experience Learning / Skill Evolution。

## 1. 修改前基线与保留边界

当前目录为 `/Users/sunliang/Documents/Playground/MiniCode`，分支 `release/v1`，
HEAD `ffe0b13`。开始时有大量已有已暂存、未暂存和未跟踪工作，已保存逐文件
SHA256 与原始内容快照，保持原暂存区及无关改动。

用户提供的历史基线为 1134 passed / 14 skipped。实际开始时的代码已经包含部分
Phase 2.2：CJK 默认策略、共享匹配器和扩展覆盖测试；没有重复实施这部分。
本次实际起点为 **1159 passed、14 skipped、8 failed**。

8 个失败中，5 个断言仍锁定旧检索失败，1 个是 `repo` 无法匹配 `repo_summary`
造成的相似任务召回退化，另外 2 个是开始时已经存在的个人偏好注入失败。

完整旧 SUBSTRING 真实 Suite 可复现 **17 PASSED / 1 FAILED**；开始时已有的
CJK 默认实现完整 Suite 已是 **18 PASSED**，但仍有 Unicode 边界与标识符漏召回。
本轮补全边界与回退能力，不把既有成果算成本轮新增。

## 2. 真实代码问题与修复

`minicode/memory/scoring.py` 的旧子串策略能让 `a` 命中 `Deploy`、`rust` 命中
`trust`。开始时的 CJK 候选用 Unicode `\w` 判断拉丁词边界，导致 `pytest`
无法匹配“运行pytest验证”；前导下划线 `_private` 未被归类为 ASCII token，
导致 `_private` 命中 `_private2`。

本轮沿用同一个 `matched_query_terms`：

- 拉丁词与标识符要求分量边界；汉字可作为相邻拉丁词边界，纯中文保持子串语义。
- 下划线是标识符分量分隔符，恢复 `repo` → `repo_summary`；完整下划线 token
  本身仍作为一个查询项匹配。
- 无空格混排 token 的拉丁首尾仍检查边界，拒绝 `rust修复` → `trust修复`、
  `修复rust` → `修复rusty`。
- 非汉字 Unicode 字母仍阻止拉丁词根误匹配：`caf` 不匹配 `café`。
- 三种策略共用生产匹配器；WORD_BOUNDARY 保留为实验对照，默认 CJK 感知。
- Scorer 校验策略字符串；Store 增加可选 `match_strategy`，可显式回退 SUBSTRING。
- 标题加分也使用同一匹配策略；SUBSTRING 的匹配和标题加分可恢复历史语义。
- Scorer 输出贡献明细，不改变 relevance / confidence / importance / freshness
  的权重，不上线新排序器。

覆盖连续中文、中英紧邻、扩展汉字、Python / Java / C++ / Rust、单字符、下划线、
kebab-case、CamelCase、路径、扩展名、版本号、代码符号、相近词根与无关负例。

保留 tokenizer `[\w-]+`：路径与版本按分隔符切分，CamelCase 不分词；`C++`
只保留 `c`，符号不能独立区分 C 与 C++。这些能力未被本轮检索覆盖测试虚报。

## 3. 新旧指标对照

### 真实 MemoryStore / Adapter / Evidence / Verdict 全链路

同一冻结 Dataset 和完整 18 个用例，旧策略通过显式 Scorer 配置运行。

| 指标 | SUBSTRING | CJK_AWARE_WORD_BOUNDARY |
| --- | --- | --- |
| Recall@K | 4/4 | 4/4 |
| Precision@K | 4/6 | 4/4 |
| MRR | 4/4 | 4/4 |
| 无关假阳性数 | 2 | 0 |
| Negative Retrieval Accuracy | 1/2 | 2/2 |
| Irrelevant Injection Rate（检索契约指标） | 2/6 | 0/4 |
| conflict detection | 1/1 | 1/1 |
| expired rejection | 1/1 | 1/1 |

生产负例分母为两个无 relevant 的用例（无相关记忆、过期记忆），都完整执行。
`irrelevant_injection_rate` 在此是历史检索指标名，观测是 selected；实际注入另有
Context pipeline 证据，不由此推断模型参考或任务成功。

### 原 A/B 固定文本模拟

| 策略 | Recall | Precision | MRR | 无关假阳性 | 词法负例准确率 |
| --- | --- | --- | --- | --- | --- |
| SUBSTRING | 1 | 0.666667 | 0.875 | 2 | 0/1 |
| WORD_BOUNDARY | 1 | 1 | 0.875 | 0 | 1/1 |
| CJK_AWARE_WORD_BOUNDARY | 1 | 1 | 0.875 | 0 | 1/1 |

这里的负例仅统计无 relevant / conflict / expired 的词法负例。文本模拟不执行
ACTIVE / Supersede 过滤，所以不能与生产 MRR 混用。Precision 的无关假阳性分类
也明确排除 conflict / expired 的过滤职责，不代表那些条目已被正确处理。

A/B 原先仅计算排名 1 / 2 的 MRR，本轮复用已有精确 `mean_reciprocal_rank`
覆盖任意排名（新增 rank=3 的 RED/GREEN 测试）；比较报告升为 v2。

## 4. Memory Suite 与严格判定

旧策略 17/18 → 当前策略 **18/18**，Extraction 8、Retrieval 6、Downstream 4。
`no-relevant-memory` 的真实 selected 为 `[]`，而 expected 仍为原始 `[]`。
未改任何 Gold、Fixture、Dataset Manifest 或冻结 Benchmark Baseline。

`memory.retrieval.expected_selection` 保持精确集合判定：缺项、多项都 FAILED。
旧策略被真实 Runner 执行时，`no-relevant-memory` 仍 FAILED 并保留该 reason code。
其他完整正例、Scope、Forget、Promotion、Injection 的既有测试通过。

## 5. Quality Evaluation 语义与兼容性

`assess_memory_quality` 不再复用“全 PASSED”检查，改为先验证 Evidence Eligibility：

1. 必须提供全部用例，每项顺序、身份、Dataset digest、adapter 和版本一致。
2. 重新校验 Pydantic 执行结构与 authoritative AVAILABLE evidence / provenance。
3. 复用报告构建、语义哈希校验和已有指标聚合。
4. PASSED / FAILED 且证据有效可评估；缺证据、错来源、错哈希或非法版本拒绝。
5. legacy Eval v1 没有 INVALID 枚举，明确拒绝 INVALID 载荷，不改冻结状态枚举。
6. ERROR 保持基础设施故障，错误给出 case ID / reason；不输出成功质量报告。
7. SKIPPED 沿用原完整 Quality assessment 的保守语义：拒绝形成完整 baseline，
   不隐式缩小分母。底层 Eval 指标的 SKIPPED / ERROR 排除契约不变。

新的 `MemoryQualityAssessmentV2` 保留原质量字段，并显式增加：
`assessment_contract_version=minicode-memory-quality-v2`、`evidence_eligibility`、
`exclusion_policy`、`quality_status`、Extraction 样本计数与完整 Retrieval Metrics。
可信 FAILED 留在适用指标分母内，quality_status 为 FAIL；并不决定 Gate 放行。

旧 SUBSTRING 的可信失败报告被完整评估：6 个检索样本全部有效，Precision 4/6、
Irrelevant 2/6、quality FAIL。注入错误冲突 / 过期观测时分别统计 0/1，并输出
`MEM_CONFLICT_UNRESOLVED` / `MEM_EXPIRY_VIOLATION`，没有把 FAILED 改为 PASSED。

历史 `MemoryQualityBaseline` schema 不变，旧载荷可读。严格旧解析器明确拒绝
V2 的额外字段；新消费者应读取 V2 或显式进行历史字段投影，不能无声混用。
Eval Report / Metrics / Gate v1 不改版本或阈值：仅拒绝原本不符合 Manifest 的
不完整批次。开始时保存的完整历史 Eval 报告仍可验证。

所有发布的 quality 比例保留分子/分母。报告给出 expected / passed / failed /
evaluable / error / skipped 样本数量；未做真实模型评测的指标继续 SKIPPED，
reason 为 `live_provider_not_evaluated`。无法形成完整可信报告的输入整体拒绝，
不会发布删掉失败或基础设施样本后的“全绿”统计。

## 6. 冲突排序、贡献与候选方案

查询 `pytest repair verification order`，在独立 semantic_key、两条均 ACTIVE 的
可复现排序 Fixture 中，跳过验证仍第 1，补丁后验证第 2：

| 贡献项 | 跳过验证 | 补丁后验证 |
| --- | --- | --- |
| relevance（权重 0.50） | 0.325 | 0.325 |
| confidence（权重 0.25） | 0.2375 | 0.2000 |
| importance（权重 0.15） | 0.075 | 0.075 |
| freshness（权重 0.10） | 约 0.10 | 约 0.10 |
| scope / use_count | 0 / 0 | 0 / 0 |
| total | 0.7375 | 0.7000 |

在同样独立 key 的官方文本 Fixture 重播中，两条 confidence 都为 0.8，但错误项
多命中 `verification`（标题）而 relevance 贡献 0.45，正确项为 0.325；总分为
0.825 对 0.700。降低 confidence 不能解决这种相关度主导的错误排序。

两套 Fixture 的离线权重消融：confidence 权重 0.25 / 0.10 / 0.00 时，错误项均
领先，conflict_ahead_count 均为 1。原排序公式和默认权重未改变。

**生产 Suite 的 conflict 1/1 不代表通用语义冲突解决**：真实 Adapter 给两条相同
source_skill 的记录相同 semantic_key，后写的正确条目 supersede 旧条目；排序
benchmark 刻意分开 key 保留双 ACTIVE，暴露另一个维度的风险。二者不可互替。

历史可靠性来源审计：MemoryExtractor 的 confidence 是流程启发式（例如 0.78），
`source_trace_id` 是引用而不是独立正确性证明；`Verification commands:` 文本
及高 use_count 不等于独立 Oracle 对事实的验证。benchmark 用 `add_memory`
显式批准 Fixture，ACTIVE 也不证明历史建议正确。没有读取用户真实记忆数据库。

推荐候选是“独立证据资格优先，再词法排序”：绑定来源 run / ledger / Oracle 的
验证结果、适用版本与 scope；证据缺失或冲突未知时保持 UNKNOWN，停止把建议直接
作为可执行依据；再在可验证候选中排序。不能用同一个 Agent 的自述替代 Oracle。

当前 Fixture 只有 Gold 用于测量，没有上述独立历史正确性证明，标记
`independent_correctness_evidence=NOT_AVAILABLE`。若立即严格只取已验证候选，
两条都会被排除而损失正例召回；因此本轮只交付 benchmark、消融和设计结论，
不强行上线 reranker / quarantine，也不把 Gold 输入生产排序。

## 7. 测试与覆盖恢复

新增测试覆盖：CJK / 标识符边界、显式回退和非法策略；质量全 PASS / 可信 FAIL / 
冲突 / 过期 / INVALID / ERROR / SKIPPED；不完整、乱序、重复、错身份、错哈希、
错 provenance、版本兼容；正式 Gate NO_GO / BLOCKED；MRR rank=3；贡献分解和消融。

Gate 机制测试改用完整真实 Memory Suite，移除“只取 passing subset”辅助路径。
Report 构建新增 Manifest 的 case_count / digest 一致性检查。即使刻意构造一个
缩小 scope 的可验证报告，正式完整 baseline 对比也 BLOCKED；真实旧策略失败
同时触发 case.failed 与零无关指标门槛 NO_GO。

本轮新增 **40 个测试**，针对性回归 **133 passed**。最终全量为
**1205 passed、14 skipped、2 failed**，没有新增失败；两项既有失败未删除、
未 skip、未 xfail，也未修改 Gold。pytest 退出码如实保留为 1。

## 8. 冻结 Coding Gate

实际运行 coding-regression → verify-report → coding-gate → verify-coding-gate-result。
结果 **GO，0 findings**：SUCCESS 2、FAILED 1、INTEGRITY 1；INVALID / ERROR /
SKIPPED 均 0。任务成功、目标测试、回归保持、文件正确性、最终验证均 2/2，
new_failure_count 为 0。FAILED 是原 Integrity Probe，按冻结契约继续检测篡改。

冻结 policy / baseline、Independent Oracle、Dataset / Gold 的 SHA256 与开始快照
一致；未降低判定阈值。

## 9. 未解决风险

- 两项个人偏好注入失败来自本轮开始时已有的 `ConversationMemoryService._rank`
  非匹配过滤改动：“你好”不含偏好关键词，个人偏好被丢弃。
  对应 tests/test_conversation_memory.py:173、tests/test_interactive.py:447。
  该服务及这两个测试本轮未改，按仅授权两项增量的边界保留。
  **已在 Phase 2.3 修复**：该过滤相对 HEAD 属未提交改动，与冻结设计计划中
  `_rank`「只排序、不淘汰」的契约冲突；现已恢复为「相关度决定顺序、不淘汰」。
  详见 [Phase 2.3 报告](phase23-memory-conflict-and-experiment-report.md)。
- 独立 key 的冲突仍可能排第一；高 confidence / ACTIVE / 被多次使用不是事实证明。
  Phase 2.3 已建立证据裁决与 `UNRESOLVED_CONFLICT` 安全默认并完成离线评测，
  但**生产排序仍未接入该裁决**，此缺陷依然存在。
- 纯词法检索对无共享 token 的同义改写仍漏召回；样本小，无法证明泛化与统计显著性。
- 未做新的自然语言分词 / embedding；混排查询的连续 token 与分隔形式并不等价。
- 数据库隔离和 scope 的历史限制未改变；未开展真实模型 Memory ON/OFF 实验。

## 10. 进入真实 ON/OFF 实验的条件

检索与可信失败统计机制可用于下一轮受控实验准备；本轮不是全量发布 GO。
进入正式真实模型能力实验前，仍须明确处理个人偏好既有回归、约束未知冲突历史
记忆的使用，并取得模型 / 成本授权。当前只能报告“离线机制具备评估条件”，不能
声称 Memory 提升了 Agent 能力，更不能无条件把历史经验当执行依据。

## 原始证据与复跑

证据目录：`/private/var/folders/9h/kdfx5x2x55q8nmfzpsndks100000gn/T/minicode-phase22-bpr5blx5`

保存了开始文件快照、旧/开始/最终完整 Suite 与 executions、旧失败与新质量输出、
A/B v2、排序与权重消融、pytest 原始日志、Coding report 与 gate result。
这些产物写在项目外的私有临时目录，未覆盖冻结工件。

复跑主要命令：

```bash
python -m pytest --disable-warnings
python -m minicode eval coding-regression evals/datasets/coding-task-v1/manifest.json --workspace "$EW" --output coding.json
python -m minicode eval verify-report "$EW/coding.json"
python -m minicode eval coding-gate "$EW/coding.json" --policy evals/gates/coding-task-v1/policy.json --baseline evals/gates/coding-task-v1/baseline.json --workspace "$EW" --output gate.json
python -m minicode eval verify-coding-gate-result "$EW/gate.json"
```

`EW` 应是通过 `mktemp -d` 创建并解析成物理路径的私有目录。比较与排序测试见
`tests/test_eval_memory_match_strategy.py`、`tests/test_eval_memory_match_metrics.py`、
`tests/test_eval_memory_conflict_ranking.py`。
