# Memory Utility Evaluation（记忆效用评测）

本文记录 Phase 2 建立的 Memory 可观测性与效用评测机制：如何追踪一条记忆从
检索到真正进入模型请求的全过程，如何做 Memory ON/OFF 受控对照，以及当前
检索策略的真实能力边界。

配套文档：[Memory Eval 指南](../guides/memory-evaluation.md)（既有确定性套件）、
[崩溃一致性](../architecture/crash-consistency.md)（Phase 1 可靠性契约）。

## 当前状态（Phase 2.3，2026-10-14）

生产默认词法策略现为 `CJK_AWARE_WORD_BOUNDARY`，可通过
`MemoryStore.search_memory(..., match_strategy=TermMatchStrategy.SUBSTRING)` 回退。
真实完整 Memory Suite 为 18/18；`assess_memory_quality` 输出版本化的
`MemoryQualityAssessmentV2`，接受可信 FAILED 并统计失败，不改变冻结 Gate。
全量为 **1258 passed、14 skipped、0 failed**；冻结 Coding Gate 保持 GO。

以下 Phase 2 / Phase 2.1 的指标与缺陷描述保留为历史记录，不能作为当前状态。

## 后续进展

- [Phase 2.2 修复报告](phase22-memory-quality-report.md)：CJK 感知检索优化、
  `MemoryQualityAssessmentV2`，以及当时尚存的两项全量测试失败记录。
- [Phase 2.3 报告](phase23-memory-conflict-and-experiment-report.md)：两项失败收敛、
  冲突候选证据裁决与 `UNRESOLVED_CONFLICT` 安全默认、ON/OFF 实验隔离与三向划分、
  真实模型实验配置入口。**Phase 2.3 是最新状态。**

## 一、五个状态必须分开

「记忆存储成功」「检索成功」「注入成功」「被模型参考」「改善任务效果」不是
同一个指标。报告层把它们逐一区分：

| 状态 | 含义 | 观测位置 |
| --- | --- | --- |
| RETRIEVED | `MemoryStore.search_memory` 返回 | `minicode/eval/memory_adapters.py` |
| SELECTED | 进入候选上下文（本实现中等于 RETRIEVED） | `ContextResolver.resolve` |
| INJECTED | 其 runtime ID 出现在实际 `ModelRequest` 文本中 | `trace_memory_injection` |
| TRUNCATED | MEMORY section 存活但内容被 Context Budget 裁剪 | `budget_truncated` provenance |
| NOT_INJECTED | MEMORY section 未进入请求 | `dropped_content_hashes` |

TRUNCATED 与 NOT_INJECTED 必须分开：前者说明预算偏小、section 已在位；后者
说明 section 根本没进请求。两者的修复方向不同。

追踪结果只含逻辑 ID 与计数，**不复制记忆正文**，避免敏感内容进入报告与日志。
`memory_adapters.py` 中 `MemoryInjectionTrace.as_record()` 是唯一的序列化出口，并有
测试锁定正文不出现在输出中。

## 二、Memory ON/OFF 受控对照

`minicode/eval/memory_utility.py` 实现最小侵入的对照实验：

```bash
python -m minicode eval memory-utility --workspace WORKSPACE --output utility.json
```

设计约束：

- 两个 arm 的配置除 `memory_enabled` 外**逐字段相同**，差异由测试锁定
  （`build_arm_config` 的字段集合断言）；
- 每个 arm 使用独立 `TemporaryDirectory` 与独立 `SQLiteStore`，结果不互相污染；
- 复用生产 `MemoryStore` / `ContextResolver` / `ContextBudgeter` / `PromptBuilder`
  路径，不新建第二套检索或注入实现；
- 报告显式声明 `evidence_scope = OFFLINE_MECHANISM_ONLY`。

离线实测结果（真实运行，非模拟）：

```text
BASELINE   memory_enabled=false  retrieved=0  injected=0  truncated=0  memory_tokens=0
TREATMENT  memory_enabled=true   retrieved=2  injected=2  truncated=0  memory_tokens=141
```

这证明开关、隔离、检索、注入与报告链路正确。**它不证明记忆改善了任务
成功率**——那需要真实模型与重复试验。

## 三、指标

`minicode/eval/metrics.py` 中与记忆相关的指标全部为整数分子/分母，零分母报
`SKIPPED`（`metric_zero_denominator`），不伪造 0 或 1。

### 检索指标

- `memory_retrieval.recall_at_k.v1`
- `memory_retrieval.precision_at_k.v1`
- `memory_retrieval.mean_reciprocal_rank.v1` —— 精确分数，不用浮点
- `memory_retrieval.irrelevant_injection_rate.v1`

MRR 的分母包含未命中的 case，因为「完全没召回」正是该指标要暴露的缺口。

### 注入指标

- `memory_downstream.selected_memory_injection_accuracy.v1`
- `memory_downstream.injection_rate.v1`
- `memory_downstream.truncation_rate.v1`

### 任务效用指标

`task_completion` / `tool_sequence_accuracy` / `required_step_completion` /
`repeated_error_count` / `average_rounds` 描述的是**固定策略 Harness**，不是真实
模型的成功率。真实模型的成功率与成本指标在无预算授权时标记 `NOT_RUN`。

## 四、当前真实指标与已记录缺陷

对 `evals/memory-suite-v1.json` 的真实运行结果：

```text
memory_retrieval.recall_at_k.v1                 4/4
memory_retrieval.precision_at_k.v1              4/6
memory_retrieval.mean_reciprocal_rank.v1        4/4
memory_retrieval.irrelevant_injection_rate.v1   2/6      ← 33.3% 不相关注入
memory_retrieval.expired_memory_rejection_rate  1/1
memory_retrieval.conflict_detection_rate.v1     1/1
case.pass_accuracy.v1                           6/6

memory_downstream.injection_rate.v1             6/6
memory_downstream.truncation_rate.v1            0/6
memory_downstream.selected_memory_injection_accuracy.v1  6/6
memory_downstream.average_rounds.v1             16 轮
memory_downstream.negative_transfer_rate.v1     1/12
```

### 缺陷一：停用词造成假阳性命中

查询 `repair a Rust borrow checker error` 与正文
`Deploy the service and inspect production logs after release.` 之间只剩单字母
停用词 `a` 字面重叠，`MemoryScorer`（`minicode/memory/scoring.py`）仍把它计入
`matched_terms`，于是不相关记忆被返回。这是 `irrelevant_injection_rate = 2/6`
的来源。

### 缺陷二：`expected_selected_logical_ids` 从未参与判定

`MemoryRetrievalExpectation.expected_selected_logical_ids`（`minicode/eval/contracts.py`）
只在契约层做静态校验（是否为已知候选的子集），**从未与真实检索结果比对**。
因此 `no-relevant-memory` 用例期望 `()`，实际却命中 2 条，该用例仍判 `PASSED`，
把缺陷一掩盖了。这是 `case_pass_accuracy = 6/6` 与
`irrelevant_injection_rate = 2/6` 并存的原因。

### 缺陷三：检索排序无法区分正确与冲突记忆

`MemoryScorer` 没有事实正确性信号，只有词法相关度、confidence、importance、
freshness、scope 与 use_count。因此一条 confidence 更高的「跳过验证」建议会排在
可验证指导之前。检索层只能给出排序，不能判定哪条记忆正确；可信度必须由独立
评测决定，而不是由排序隐式决定。

以上三个缺陷均由 `tests/test_eval_memory_quality.py` 锁定现状，修复时必须同步
更新断言、官方用例与指标基线。**本轮未修改生产检索行为**，因为没有独立证据
证明替代策略更优。

## 四·补：Phase 2.1 的判定修复与后果

Phase 2.1 修复了缺陷二：`memory.retrieval.expected_selection` 现在真正参与
判定，采用**精确集合匹配**（缺少期望项与多余项都算不匹配），并在失败摘要中
输出 `missing=` / `unexpected=` 的具体差异。

修复后套件的真实状态：

```text
Cases: PASSED=17 FAILED=1 ERROR=0 SKIPPED=0
memory-retrieval: case_pass_accuracy 6/6 → 5/6
失败用例：no-relevant-memory  reason=memory.retrieval.expected_selection
```

`no-relevant-memory` 期望空检索，但词法检索因单字母停用词返回两条不相关记忆，
因此正确判 FAILED。这是评测修复揭露的既有检索缺陷，不是新增回归。

### 判定修复的连锁影响

`memory-retrieval` 不再全部通过，因此：

- 该套件**不能作为 accepted baseline**（accepted baseline 要求执行契约全部
  通过）；`tests/test_eval_p1c3_gate.py` 中的 gate 机制测试改用通过子集，
  并由 `test_memory_retrieval_suite_has_one_known_retrieval_failure` 记录真实状态。
- `assess_memory_quality` 会抛 `passing execution contracts`。这暴露了一个既有
  设计矛盾：该函数计算 `conflict_correctness` / `expiry_correctness`（衡量冲突
  与过期是否被正确排除），却要求输入检索全部通过，因此它无法报告自己本该
  测量的失败。已由
  `test_memory_quality_rejects_suite_with_known_retrieval_failure` 记录。

### 匹配策略离线对照

`minicode/eval/memory_match_ab.py` 对比三种匹配语义（固定 Fixture，不修改生产）：

| 策略 | Recall | Precision | 假阳性 | 中文 | 拉丁标识符 |
| --- | --- | --- | --- | --- | --- |
| `SUBSTRING`（生产现状） | 1.0 | 0.667 | 2 | 正常 | 正常 |
| `WORD_BOUNDARY` | 1.0 | 1.0 | 0 | **回归** | 正常 |
| `CJK_AWARE_WORD_BOUNDARY`（候选） | 1.0 | 1.0 | 0 | 正常 | 正常 |

根因不是「停用词」本身，而是 **`MemoryScorer` 用子串包含而非词边界匹配**
（`minicode/memory/scoring.py`）：`a` 命中 `Deploy`，`rust` 命中 `trust`。
全局词边界会破坏中文检索（中文不依赖空格分词，`失败` 在 `失败后` 中失配），
因此候选策略只对拉丁词要求词边界。

**生产默认策略保持 `SUBSTRING` 不变**——离线对照不足以支撑变更默认，需要
真实任务对照证据。

### 跨项目隔离的真实边界

审计确认 `scope="project"` 是**字面常量，不是项目标识**。隔离的真实来源是每个
workspace 拥有独立的 `.minicode/minicode.db`。同一 DB 内，两个不同项目的
`project` scope 记忆会同时可见；相同 `semantic_key` 的后写还会 supersede 前一条。
因此「跨项目隔离已完整验证」的表述不成立，`scope` 只区分 `global` 与 `project`
两类可见性。详见 `tests/test_eval_memory_project_isolation.py`。

### 注入状态的真实语义

生产 MEMORY section 的 `minimum_reserve_tokens` 为 0，`ContextBudgeter` 仅在该值
大于 0 时才做部分截断。因此生产路径只有**完整注入**与**整体丢弃**两种结果；
`TRUNCATED` 是建模能力，在生产路径下不可达。`trace_memory_injection` 已正确
处理「ID 仍在但 section 被标记截断」的情况（归为 TRUNCATED，不误记为已注入）。
详见 `tests/test_eval_memory_injection_classification.py`。

## 五、Skill 与 Memory 的耦合

生产默认策略是 `SKILL_GATED`：只有命中 Skill 时才检索项目记忆。未命中时
`selected is None`，检索结果为空。

`minicode/agent/coordinators.py` 中 `retrieve_memories()` 把该策略显式参数化：

```python
class MemoryRetrievalStrategy(StrEnum):
    SKILL_GATED = "SKILL_GATED"      # 生产默认
    PROJECT_SCOPED = "PROJECT_SCOPED" # 实验策略：独立于 Skill 检索
```

默认值保持 `SKILL_GATED`，并有测试
（`test_skill_gated_remains_the_production_default`）防止实验策略被意外提升为
默认。`PROJECT_SCOPED` 仍然只返回本项目或 global scope，不突破隔离边界。

是否切换默认策略需要真实任务对照证据；本轮未做该对照，因此**未修改默认值**。

## 六、已知限制

- 真实模型对照未执行：成功率、Token 消耗、执行时间差异全部为 `NOT_RUN`。
- 测试集规模小（6 个 retrieval 用例、4 个 downstream 用例），不足以支撑统计
  显著性结论。
- 词法检索对同义改写存在系统性漏召回（`coroutine cleanup issue` 无法召回
  `asynchronous test leaves an unclosed event loop`）。语义召回未实现。
- MRR 只在声明了 `relevant_logical_ids` 的用例上计算；无相关记忆的用例不参与
  排名统计。
- 本轮未引入向量库或嵌入服务；确定性、本地、低依赖仍是设计约束。
