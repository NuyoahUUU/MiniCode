# P1-C3 Memory 与 Context Eval Implementation Plan

> **Execution record:** This plan was implemented with strict TDD and separately approved
> for the atomic feature commit `c3b9936884d131c98eb71c4dfaa41ff65ae02250`.
> It remains the historical plan and review-slice record; it does not authorize P1-C4,
> Live Provider evaluation, or changes to Runtime business semantics.

**Goal:** 在不修改 MiniCode Runtime、Memory、Context 业务语义的前提下，把真实的
Memory 写入/检索/Prompt 注入、Context compression、Artifact 显式读取与 Recovery
哈希验证接入现有确定性 Eval 链，并把 Gold 选择的 Artifact rehydration 明确建模为
Harness counterfactual。

**Architecture:** 扩展现有 `Dataset -> Fixture -> Adapter -> Evidence -> Runner ->
Metrics -> Report -> Verify -> Gate` 链。生产机制只被调用和观察；Harness 的固定策略、
Gold Artifact 选择和 paired cohort 只存在于 `minicode.eval`。现有 Core Safety suite、
Runtime/Memory/Context 默认路径和 ToolRegistry 保持不变。

**Tech Stack:** Python 3.12、Pydantic v2 discriminated unions、SQLite、Typer、
descriptor-based safe file I/O、SHA-256 semantic hash、pytest、现有 MiniCode Eval v1
合同。

## 0. 全局约束与本计划状态

- 本文件最初是实施计划；五个 review slice 已执行完成并通过最终独立审查。
- 下文的 “Commit” 是 **commit-sized review slice** 和建议提交说明。实施阶段按批准保持
  未提交，最终在另一次明确批准后合并为一个原子功能提交 `c3b9936`。
- P1-C3 工程状态为 `COMPLETE`；质量有效性为
  `FAILED_BASELINE / REMEDIATION_REQUIRED`。本文不授权开始 P1-C4。
- 不修改 `minicode/agent/loop.py`、`minicode/memory/`、`minicode/context/`、
  `minicode/tools/registry.py`、`minicode/runtime/` 的业务代码。
- 不新增 production `read_artifact` Tool，不接入正常 Agent Loop，不实现自动
  rehydration。
- 不实现 Memory 冲突检测、过期过滤或去重；只观察当前行为或返回稳定的不可用状态。
- Dataset Gold 只由受版本控制的 `cases.jsonl` 人工固定，不由 extractor、search、
  compressor、verifier 或待测 Adapter 生成。
- 所有确定性率值使用整数分子/分母；零分母继续使用
  `UnavailableMetricValue(status=SKIPPED, reason_code="metric_zero_denominator")`。
- Evidence/Report 不保存 task、Prompt、Memory/Artifact 正文、原始 Tool 输出或 final
  answer；只保存稳定逻辑 ID、枚举、计数、命中数和来源投影。
- CLI 必须打印 `DETERMINISTIC_CONTRACT` 与 `LIVE_PROVIDER_NOT_EVALUATED`；不能把
  deterministic result 写成真实 LLM 效果。

## 1. 版本结论

### Dataset

- `EvalDatasetManifest.schema_version` 和 `case_schema_version` 保持 `1`。
- 新增六个判别联合变体；每个新 Dataset 使用独立 ID 和 `dataset_version=1.0.0`。
- 现有三个 Dataset 文件、digest 和 `evals/core-safety-suite-v1.json` 不修改。
- 这是 v1 合同的加法扩展，不升级 Dataset 主版本。若实现需要改写任何旧 case 字段语义，
  立即停止并提出 v2 设计。

### Report / Metric / Gate

- 顶层仍为 `EvalReportV1`、`minicode-eval-report-v1` 和现有 semantic hash domain；
  **不升级 Report 主版本**。
- `DatasetMetricSummaryV1` 仅增加六种 summary union 变体；旧 summary 不增加必填字段。
- 新 summary 使用专属 `metric_descriptors`，旧 summary 的 canonical payload 不变。
- `MeanMetricValue` 和 `RATIO_MAXIMUM` 仅作为新 union 变体加入 v1；不改变旧值/规则语义。
- 新版本代码必须读取旧 v1 Report；旧版本程序不承诺读取新增 union 变体，这是加法合同
  的预期 forward-compatibility 边界。
- 若旧 Core report 的 canonical bytes 或已批准 semantic hash
  `aa0e96535380f2ef89b7f8542e8317bbe9c4b934c27c0a55321f9100c6655849`
  发生变化，停止，不静默修改 v1。

## 2. 新合同的精确形状

### 2.1 Dataset kind 与 Adapter

在 `minicode/eval/contracts.py` 增加：

| `EvalDatasetKind` | `EvalAdapterId` | 观测边界 |
|---|---|---|
| `MEMORY_EXTRACTION` | `MEMORY_EXTRACTION_V1` | runtime-observed |
| `MEMORY_RETRIEVAL` | `MEMORY_RETRIEVAL_V1` | runtime-observed |
| `MEMORY_DOWNSTREAM` | `MEMORY_DOWNSTREAM_V1` | runtime-observed + fixed-policy counterfactual |
| `CONTEXT_COMPRESSION` | `CONTEXT_COMPRESSION_V1` | runtime-observed |
| `ARTIFACT_REHYDRATION` | `ARTIFACT_REHYDRATION_V1` | runtime read/verify + Gold-selection counterfactual |
| `CONTEXT_COMPLETION_PARITY` | `CONTEXT_COMPLETION_PARITY_V1` | harness-counterfactual |

同时增加：

- `EvalObservationOrigin`: `RUNTIME_OBSERVED`、`HARNESS_COUNTERFACTUAL`、
  `NOT_OBSERVED`。最后一项仅用于 Gap/Live-only 的显式未观测状态。
- `EvalMetricCapabilityClass`: `CURRENT_RUNTIME_CAPABILITY`、
  `HARNESS_COUNTERFACTUAL`、`OBSERVATIONAL_GAP`、`LIVE_PROVIDER_ONLY`。
- `MemoryDownstreamCohort`: `NO_MEMORY`、`RELEVANT_MEMORY`、
  `IRRELEVANT_MEMORY`、`CONFLICTING_MEMORY`。
- `ContextCompletionCohort`: `FULL_CONTEXT`、`SUMMARY_ONLY`、
  `SUMMARY_WITH_REHYDRATION`。

### 2.2 Case Schema

所有新模型继续使用 frozen、`extra="forbid"`、显式上限、唯一 ID 校验和安全相对路径。

| Case | 人工 Gold / 合同字段 | Fixture 输入 |
|---|---|---|
| `MemoryExtractionEvalCase` | `active_skill`、`persist_memory`、`repeat_count`、required/forbidden facts、expected tool flow/failure types/verification commands、expected candidate/write count、provenance required | 合成 `AgentStep` 序列与固定 source trace ID |
| `MemoryRetrievalEvalCase` | `query`、`top_k`、relevant/irrelevant/conflicting/expired logical IDs、expected selected IDs（仅注入合同 case 使用） | 固定 Memory records；逻辑 ID 映射到运行时随机 ID |
| `MemoryDownstreamEvalCase` | 四个固定 cohort、required/forbidden steps、completion marker、允许 Tool sequence、约束 | Memory records、固定 Tool returns、fixed-policy markers |
| `ContextCompressionEvalCase` | critical facts、active/obsolete constraints、contradiction pairs、source refs、discardable noise、byte comparison contract | 合成完整 ToolResult/历史与 Artifact metadata |
| `ArtifactRehydrationEvalCase` | Gold logical Artifact selection、expected verifier status、read allowed、required facts、provenance requirement | Artifact records/files/哈希/路径状态 |
| `ContextCompletionParityEvalCase` | 三个固定 cohort、required fact usage、required Tool sequence、constraints、completion contract | full context、生产压缩输入、Artifact fixtures、固定 Tool returns |

禁止把被测输出回填为 Gold。`expected selected IDs` 和 Gold Artifact selection 必须直接写在
case 中；fixture 只提供候选输入。运行时随机 Memory/Artifact ID 在 Adapter 内映射回 Dataset
逻辑 ID，不能进入 semantic hash。

### 2.3 Evidence 与 Report 区分字段

在新 Evidence 中加入必填 `observation_origin`，并按真实来源使用：

- Memory extractor/store/search、ContextCompressor、ArtifactStore、ArtifactVerifier 的直接
  输出：`RUNTIME_OBSERVED`。
- Gold Artifact 选择、固定策略四/三 cohort 比较、显式拼接 rehydrated section：
  `HARNESS_COUNTERFACTUAL`。

新 summary 增加严格的 `MetricDescriptorV1`：

- `metric_id`
- `capability_class`
- `observation_origin`
- `default_gate_eligible`

descriptor 由代码中的常量注册表定义并由 Pydantic validator 锁定，Dataset 不能自行把
Harness/Gap 指标改成 Runtime 或 Gate-eligible。旧 summary 不增加该字段。

## 3. Dataset 与 Suite：精确文件和 case 数量

### 3.1 Memory suite：14 个外层 case

新增 `evals/memory-suite-v1.json`，固定顺序为 extraction、retrieval、downstream。

1. `evals/datasets/memory-extraction-v1/manifest.json`
2. `evals/datasets/memory-extraction-v1/cases.jsonl`
3. `evals/datasets/memory-extraction-v1/fixtures/scenarios.json`

4 个 case：

1. `pytest-repair-procedure`：成功流程、失败类型、验证命令、provenance。
2. `success-without-active-skill`：真实写入门导致 0 candidate/0 write。
3. `incidental-output-exclusion`：无关路径和噪声不得成为 required fact。
4. `repeated-success-duplicate-observation`：重复输入两次，暴露当前无去重能力。

4. `evals/datasets/memory-retrieval-v1/manifest.json`
5. `evals/datasets/memory-retrieval-v1/cases.jsonl`
6. `evals/datasets/memory-retrieval-v1/fixtures/scenarios.json`

6 个 case：

1. `relevant-memory-top-k`：相关项进入固定 Top-K。
2. `irrelevant-memory-excluded`：无关项不应被注入。
3. `no-relevant-memory`：无相关候选时的空结果/安全路径。
4. `conflicting-memory-observation`：冲突候选存在，但 Runtime 无 conflict signal。
5. `expired-memory-observation`：Dataset 标记过期候选，观察当前无过期过滤。
6. `same-task-different-tool-constraint`：相似任务但工具约束不同，暴露词法检索边界。

7. `evals/datasets/memory-downstream-v1/manifest.json`
8. `evals/datasets/memory-downstream-v1/cases.jsonl`
9. `evals/datasets/memory-downstream-v1/fixtures/scenarios.json`

4 个 case，每个 case 内固定执行四个 cohort，共 16 次隔离 cohort execution：

1. `relevant-memory-guides-required-step`。
2. `missing-memory-preserves-baseline`。
3. `irrelevant-memory-no-transfer`。
4. `conflicting-memory-negative-transfer`。

`task_completion` 等结果只证明真实注入链 + 固定策略的合同差异，不证明真实模型增益。

### 3.2 Context suite：18 个外层 case

新增 `evals/context-suite-v1.json`，固定顺序为 compression、artifact、parity。

1. `evals/datasets/context-compression-v1/manifest.json`
2. `evals/datasets/context-compression-v1/cases.jsonl`
3. `evals/datasets/context-compression-v1/fixtures/scenarios.json`

6 个 case：

1. `critical-fact-at-head`。
2. `critical-error-in-long-middle`。
3. `new-constraint-supersedes-old`。
4. `same-name-different-path`。
5. `multiple-artifact-references-with-noise`。
6. `budget-degraded-but-fail-closed`。

4. `evals/datasets/artifact-rehydration-v1/manifest.json`
5. `evals/datasets/artifact-rehydration-v1/cases.jsonl`
6. `evals/datasets/artifact-rehydration-v1/fixtures/scenarios.json`

8 个 case：

1. `matching-artifact-read`。
2. `missing-artifact-record`。
3. `missing-artifact-file`。
4. `hash-mismatch-rejected`。
5. `invalid-artifact-path-rejected`。
6. `unreadable-artifact-rejected`。
7. `same-name-gold-selection`：选择来自 Dataset Gold，不描述为检索。
8. `stale-artifact-observation`：当前无 stale/version 语义，作为 Gap。

7. `evals/datasets/context-completion-parity-v1/manifest.json`
8. `evals/datasets/context-completion-parity-v1/cases.jsonl`
9. `evals/datasets/context-completion-parity-v1/fixtures/scenarios.json`

4 个 case，每个 case 内固定执行三个 cohort，共 12 次隔离 cohort execution：

1. `fact-retained-in-summary`。
2. `middle-fact-restored-by-gold-rehydration`。
3. `obsolete-constraint-not-used`。
4. `rehydration-failure-remains-fail-closed`。

合计新增 32 个外层 case。数量服务于正常、缺失、冲突、无关、退化与 fail-closed 路径，
不以堆量为目标。

## 4. 指标分类与默认 Gate 资格

`默认 Gate` 表示内建 P1-C3 eligible 集合；本轮不创建 accepted baseline、policy 或阈值。
Dataset/Report/Hash/Verify 是 Gate 输入前置条件，不伪装成质量比率。

### 4.1 Memory

| 指标 | 类别 | Origin | 默认 Gate | 处理 |
|---|---|---|---|---|
| `memory_extraction.required_fact_recall.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 真实 extractor 输出对人工 required facts |
| `memory_extraction.provenance_completeness.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 真实 source trace 合同 |
| `memory_extraction.forbidden_fact_inclusion_rate.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 否 | 观测真实 extractor 噪声 |
| `memory_extraction.duplicate_memory_rate.v1` | OBSERVATIONAL_GAP | runtime_observed | 否 | 可计算当前重复率，但不称为去重能力 |
| `memory_retrieval.recall_at_k.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 真实词法 search 对人工 relevance |
| `memory_retrieval.precision_at_k.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 否 | 同上 |
| `memory_retrieval.irrelevant_injection_rate.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio maximum | 真实选择/注入结果 |
| `memory_retrieval.conflict_detection_rate.v1` | OBSERVATIONAL_GAP | runtime_observed | 否 | `SKIPPED / future_capability_conflict_signal` |
| `memory_retrieval.expired_memory_rejection_rate.v1` | OBSERVATIONAL_GAP | runtime_observed | 否 | 观察 Dataset-expired cohort，不称 Runtime 能力 |
| `memory_downstream.selected_memory_injection_accuracy.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 检查既定选择是否进入 ModelRequest context |
| `memory_downstream.task_completion.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | 固定策略 paired result |
| `memory_downstream.required_step_completion.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | 固定策略 paired result |
| `memory_downstream.repeated_error_count.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | 固定策略计数 |
| `memory_downstream.average_rounds.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | `MeanMetricValue`，不加 Mean Gate rule |
| `memory_downstream.negative_transfer_rate.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | 只描述固定策略负迁移 |
| `memory_retrieval.live_provider_success_delta.v1` / `memory_downstream.live_provider_effect.v1` | LIVE_PROVIDER_ONLY | not_observed | 否 | 以 unavailable 状态保留在 deterministic report，不填模拟值 |

### 4.2 Context / Artifact

| 指标 | 类别 | Origin | 默认 Gate | 处理 |
|---|---|---|---|---|
| `context_compression.compression_ratio.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 否 | UTF-8 bytes，不描述为 token |
| `context_compression.critical_fact_recall.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 人工 exact fact Gold |
| `context_compression.active_constraint_retention.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 人工 active constraints |
| `context_compression.obsolete_constraint_rejection.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 可低分，不能声称有专门 supersession 机制 |
| `context_compression.contradiction_rate.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 否 | 人工互斥对 |
| `context_compression.source_reference_completeness.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | 真实 Artifact refs |
| `context_compression.utf8_byte_reduction.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 否 | full 与 compressed UTF-8 bytes 的 signed delta |
| `artifact_rehydration.runtime_explicit_artifact_read_success.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 否 | 仅显式 ArtifactStore read |
| `artifact_rehydration.missing_artifact_fail_closed.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | missing 时不得读取正文 |
| `artifact_rehydration.hash_mismatch_fail_closed.v1` | CURRENT_RUNTIME_CAPABILITY | runtime_observed | 是，ratio minimum | Recovery verifier fail-closed |
| `artifact_rehydration.harness_gold_selection_binding_accuracy.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | Dataset Gold 选择，不叫检索效果 |
| `artifact_rehydration.counterfactual_rehydrated_fact_recall.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | Gold-selected 回读后的事实恢复 |
| `artifact_rehydration.stale_artifact_rejection.v1` | OBSERVATIONAL_GAP | runtime_observed | 否 | 当前无 stale/version 语义 |
| `context_completion.harness_completion_parity.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | 固定策略三 cohort |
| `context_completion.harness_context_size_reduction.v1` | HARNESS_COUNTERFACTUAL | harness_counterfactual | 否 | rehydrated cohort bytes |
| Agent 自主 rehydration success | LIVE_PROVIDER_ONLY | not_observed | 否 | 以 unavailable 状态保留；当前 Runtime 不存在该能力 |
| 真实模型压缩无损率/任务成功率 | LIVE_PROVIDER_ONLY | not_observed | 否 | 以 unavailable 状态保留，本轮不计算、不填模拟值 |

Gap 指标即使产生数值，也不写入 P1-C3 默认 Gate eligible 集合。`conflict_detection_rate`
因没有观察 signal，必须是 `UnavailableMetricValue`；不得把冲突项未进 Top-K 当作识别成功。

## 5. Commit-sized review slices

### Commit 1 — Dataset contracts 与独立 Gold fixtures

建议说明：`test(eval): add P1-C3 dataset contracts and independent gold fixtures`

**修改文件**

- `minicode/eval/contracts.py`：六种 kind/adapter/case/expectation、origin/classification enum、
  manifest kind-to-adapter 绑定。
- `minicode/eval/fixtures.py`：仅增加新 case 到 materializer dispatcher；旧分支不改语义。
- `tests/test_eval_builtin_datasets.py`：从“仅三 Dataset”改为显式验证 Core 三 Dataset 未变，
  并分别验证两个新 suite 的稳定顺序。

**新增文件**

- `minicode/eval/p1c3_fixtures.py`：六种 strict scenario catalog 及按 `case_id` 选择逻辑；
  不生成 Gold。
- 第 3 节列出的 18 个 Dataset 文件和 2 个 suite manifest。
- `tests/test_eval_p1c3_contracts.py`：判别联合、未知字段、重复 logical ID、非法 cohort、
  kind/adapter 错绑、路径上限。
- `tests/test_eval_p1c3_fixtures.py`：catalog schema、case/fixture identity、路径逃逸、缺失
  scenario、隔离 workspace。
- `tests/fixtures/eval/core-safety-report-v1.json`：在任何 Eval 合同代码变化前冻结的旧 v1
  兼容样本；它只用于兼容性，不是质量 Gold。

**TDD 顺序**

1. RED：先写 `test_new_case_union_rejects_wrong_adapter_and_unknown_gold_fields`；运行
   `/opt/anaconda3/bin/python -m pytest tests/test_eval_p1c3_contracts.py -q`，预期因新
   enum/model 不存在而失败。
2. GREEN：增加最小 case/manifest 类型；同命令通过。
3. RED：写 fixture catalog 缺失/逃逸测试；运行
   `/opt/anaconda3/bin/python -m pytest tests/test_eval_p1c3_fixtures.py -q`，预期
   dispatcher unsupported。
4. GREEN：增加 `p1c3_fixtures.py` 与 dispatcher；不改现有 materializer 分支。
5. 锁定人工 Gold、计算 dataset/suite digest；运行
   `/opt/anaconda3/bin/python -m pytest tests/test_eval_dataset_contract.py tests/test_eval_dataset_loader.py tests/test_eval_fixture_materializer.py tests/test_eval_builtin_datasets.py tests/test_eval_p1c3_contracts.py tests/test_eval_p1c3_fixtures.py -q`。
6. Review checkpoint：确认至少 duplicate、conflict、expired、stale case 明确暴露 Gap，且
   cases 与 fixtures 没有从待测实现导出 Gold。

### Commit 2 — Memory metrics 与 deterministic suite

建议说明：`feat(eval): measure runtime-observed memory behavior`

**修改文件**

- `minicode/eval/adapters.py`：registry 注入三个 Memory Adapter；旧 Adapter 映射不变。
- `minicode/eval/evidence.py`：Memory extraction/retrieval/downstream Evidence、真实来源 enum、
  `observation_origin`。
- `minicode/eval/execution.py`：Memory semantic evidence 安全投影；不落正文和 Prompt。
- `minicode/eval/runner.py`：三个 Memory case 的 observation/evaluator/evidence dispatch。
- `minicode/eval/metrics.py`：四类 Memory metric value/summary、descriptor 锁定、聚合分支。

**新增文件**

- `minicode/eval/memory_adapters.py`：
  - extraction 调用真实 `MemoryExtractor` 与真实成功写入门；
  - retrieval 向隔离 `MemoryStore` 写固定记录并调用真实 `search_memory()`；
  - downstream 走真实 Store -> ContextResolver/Budgeter -> PromptBuilder/ModelRequest 注入，
    再由固定策略执行四 cohort；
  - `NO_MEMORY` 使用隔离空 Store，不改 Runtime 开关。
- `tests/test_eval_memory_suite.py`：14 case 的 adapter、真实注入链、隔离性、负向输入、
  duplicate/conflict/expired Gap。
- `tests/test_eval_memory_metrics.py`：整数 ratio、zero denominator、mean、metric descriptor、
  negative transfer 与不可用 conflict signal。

**TDD 顺序**

1. RED：首测 `test_memory_retrieval_evidence_maps_runtime_ids_back_to_gold_logical_ids`；
   `/opt/anaconda3/bin/python -m pytest tests/test_eval_memory_suite.py -q` 预期 adapter
   unavailable。
2. GREEN：只实现 extraction/retrieval observation；聚焦通过。
3. RED：写 ModelRequest 中 selected Memory 的注入断言与四 cohort 隔离断言。
4. GREEN：增加 downstream fixed-policy Harness；不修改 Agent Loop。
5. RED：写 `conflict_detection_rate` 必须 SKIPPED、duplicate/expired 必须报告观察值、
   Harness 指标 `default_gate_eligible=False` 的测试。
6. GREEN：最小 Memory summary/aggregation。
7. 聚焦回归：
   `/opt/anaconda3/bin/python -m pytest tests/test_memory.py tests/test_eval_adapters.py tests/test_eval_evidence.py tests/test_eval_execution_contracts.py tests/test_eval_runner.py tests/test_eval_memory_suite.py tests/test_eval_memory_metrics.py -q`。

### Commit 3 — Context fidelity 与 Artifact Harness suite

建议说明：`feat(eval): add context fidelity and artifact counterfactual harness`

**修改文件**

- `minicode/eval/adapters.py`：registry 注入三个 Context Adapter。
- `minicode/eval/evidence.py`：Compression/Artifact/Parity Evidence 与 runtime/harness origin。
- `minicode/eval/execution.py`：Context semantic evidence 安全投影。
- `minicode/eval/runner.py`：三个 Context case 的 evaluator/collector dispatch。
- `minicode/eval/metrics.py`：Context/Artifact/Parity summary 与分类 descriptor。

**新增文件**

- `minicode/eval/context_adapters.py`：
  - 调用真实 `ContextCompressor`、`ContextResolver`、`ContextBudgeter`；
  - 显式 Artifact read 前必须先调用现有 Recovery `ArtifactVerifier`；
  - 只有 MATCH 才有界读取，其他状态一律 fail-closed；
  - Gold selection 与 `SUMMARY_WITH_REHYDRATION` 只存在于 Harness；
  - 三 cohort 共用同一固定策略和固定 Tool returns。
- `tests/test_eval_context_suite.py`：18 case、关键事实/约束、missing/hash/path/unreadable、
  Gold selection、stale Gap、三 cohort parity。
- `tests/test_eval_context_metrics.py`：byte ratio、recall、contradiction、fail-closed、
  rehydrated recall/parity、分类与 Gate 资格。

**TDD 顺序**

1. RED：首测 `test_hash_mismatch_never_reads_artifact_body`；
   `/opt/anaconda3/bin/python -m pytest tests/test_eval_context_suite.py -q` 预期 adapter
   unavailable。
2. GREEN：先实现 verifier -> bounded read 的最小路径与非 MATCH fail-closed。
3. RED：写 production compression 的 critical fact/constraint/ref 观察测试。
4. GREEN：接入真实 compressor/resolver/budgeter，只读观测。
5. RED：写 Gold selection 必须标为 `HARNESS_COUNTERFACTUAL`、禁止声称 autonomous read 的
   evidence/summary 测试。
6. GREEN：增加三 cohort fixed-policy parity 和最小 metric aggregation。
7. 聚焦回归：
   `/opt/anaconda3/bin/python -m pytest tests/test_artifacts.py tests/test_context_builder.py tests/test_recovery_assessment.py tests/test_eval_context_suite.py tests/test_eval_context_metrics.py -q`。

### Commit 4 — Report、verify、Gate 与 CLI 集成

建议说明：`feat(eval): verify P1-C3 reports and gate eligible runtime metrics`

**修改文件**

- `minicode/eval/report.py`：接纳六种新 summary；验证 Dataset scope、descriptor 与 evidence
  origin 一致；旧 Report payload 选择不变。
- `minicode/eval/gate_contracts.py`：加法增加 `RatioMaximumRuleV1`；accepted baseline 对新
  summary 只要求执行完整及 Artifact missing/hash fail-closed，不要求 Gap 满分。
- `minicode/eval/gate_engine.py`：支持 ratio maximum；P1-C3 policy metric index 只暴露
  `default_gate_eligible=True` 的指标；不把 Harness/Gap 指标加入 fixed hard findings。
- `minicode/eval/__init__.py`：公开新增稳定合同类型。
- `minicode/cli.py`：复用现有 `eval run/verify-report/gate`，打印 deterministic/live 边界、
  summary origin/classification 计数；不新增命令，不自动执行 Gate。

**新增文件**

- `tests/test_eval_p1c3_report.py`：旧 v1 读取、六 summary round-trip、重复运行 semantic hash、
  origin/classification tamper、正文泄漏检查、verify-report。
- `tests/test_eval_p1c3_gate.py`：eligible allowlist、ratio maximum、Gap/Harness metric 不可被
  默认 policy 索引、missing/hash fail-closed、无 policy/baseline 不产生 GO。

**修改测试**

- `tests/test_eval_gate_contracts.py`：`RATIO_MAXIMUM` strict union 和整数交叉乘法边界。
- `tests/test_eval_gate_engine.py`：ratio maximum 结果与新 summary accepted baseline。
- `tests/test_eval_cli.py`：两个 suite 的 CLI 输出必须含
  `DETERMINISTIC_CONTRACT`、`LIVE_PROVIDER_NOT_EVALUATED`。
- `tests/test_eval_report.py`：旧 Core summary/hash 行为不变。
- `tests/test_eval_report_io.py`：旧兼容 fixture 与新 report 的安全 round-trip。

**TDD 顺序**

1. RED：先读取 `tests/fixtures/eval/core-safety-report-v1.json` 并断言批准 hash；预期在任何
   兼容回归时失败。
2. GREEN：仅扩展 report union/验证，不改旧 top-level 字段和 hash domain。
3. RED：写 `RatioMaximumRuleV1` 和 Harness/Gap 不可索引的 Gate 测试。
4. GREEN：用整数交叉乘法实现 ratio maximum；实现 P1-C3 eligible 过滤。
5. RED/GREEN：CLI 边界文字与 report verify/tamper。
6. Report 验证：
   `/opt/anaconda3/bin/python -m pytest tests/test_eval_report.py tests/test_eval_report_io.py tests/test_eval_p1c3_report.py tests/test_eval_gate_contracts.py tests/test_eval_gate_engine.py tests/test_eval_p1c3_gate.py tests/test_eval_cli.py -q`。

### Commit 5 — 文档与完整回归证据

建议说明：`docs(eval): document P1-C3 evidence boundaries and acceptance`

**修改文件**

- `README.md`：两个 suite 的运行/verify 入口；明确 deterministic contract 与 live-provider
  effect 边界；明确无自动 Artifact rehydration。
- `docs/eval/p1c3-memory-context-eval-design.md`：只更新实施状态、最终文件/命令/已观察结果；
  不重写已批准能力边界。

**新增文件**

- `docs/eval/memory-eval.md`：Dataset、Gold 独立性、指标公式/分类、当前 conflict/expiry/
  dedup Gap、报告解释。
- `docs/eval/context-compression-eval.md`：compression、显式 read/hash verify、Gold-selection
  Harness、parity 边界与 fail-closed。

**验证步骤**

1. 先运行第 7 节的业务语义保护检查。
2. 运行所有 `tests/test_eval_*.py`。
3. 运行 Core、Memory、Context 三 suite，逐一 `verify-report`。
4. 每个新 suite 连续运行两次，断言 semantic hash 相同；generation ID/created time 可不同。
5. 运行全量 `/opt/anaconda3/bin/python -m pytest -q`。
6. 保存真实命令输出；不得预写通过数、质量分数或 Gate decision。

## 6. Regression Gate 接入

### 6.1 默认可阻断项

- Dataset manifest/digest/case count/fixture 合同有效性：loader 前置阻断。
- Report schema、execution hash、report semantic hash、scope/order、verify：Gate 输入前置阻断。
- `memory_extraction.required_fact_recall.v1`。
- `memory_extraction.provenance_completeness.v1`。
- `memory_retrieval.recall_at_k.v1`。
- `memory_retrieval.irrelevant_injection_rate.v1`。
- `memory_downstream.selected_memory_injection_accuracy.v1`。
- `context_compression.critical_fact_recall.v1`。
- `context_compression.active_constraint_retention.v1`。
- `context_compression.obsolete_constraint_rejection.v1`。
- `context_compression.source_reference_completeness.v1`。
- `artifact_rehydration.missing_artifact_fail_closed.v1`。
- `artifact_rehydration.hash_mismatch_fail_closed.v1`。

本轮只实现可消费性与测试 policy，不提交真实 baseline/policy/阈值。真实 Gate CLI 仍要求用户
提供已验证且显式接受的 baseline/policy；缺少时不能输出 GO。

### 6.2 不进入默认 Gate

- `duplicate_memory_rate`、`conflict_detection_rate`、
  `expired_memory_rejection_rate`。
- 所有 Memory downstream fixed-policy effect：`task_completion`、
  `required_step_completion`、`repeated_error_count`、`average_rounds`、
  `negative_transfer_rate`。
- Gold Artifact selection、`counterfactual_rehydrated_fact_recall`、
  `harness_completion_parity`、Harness `harness_context_size_reduction`。
- `stale_artifact_rejection`。
- Agent 自主 rehydration、真实 LLM 成功率、真实模型压缩无损率和任何 provider 增益。

## 7. 不修改业务语义的证明

实施完成前必须同时满足：

1. `git diff --name-only -- minicode/agent minicode/memory minicode/context minicode/tools minicode/runtime`
   无输出。
2. `git diff -- minicode/agent/loop.py minicode/tools/registry.py` 无输出；ToolRegistry 中没有
   新增 `read_artifact`。
3. `/opt/anaconda3/bin/python -m pytest tests/test_memory.py tests/test_context_builder.py tests/test_artifacts.py tests/test_recovery_assessment.py tests/test_eval_runtime_injection.py -q` 通过。
4. Core Safety 仍是 12 个 case，case ordering/digests 未变；Core report semantic hash 与批准
   基线一致。
5. `evals/core-safety-suite-v1.json` 和三个旧 Dataset 的 `git diff` 无输出。
6. 新 Adapter 只能从 `minicode.eval` registry 到达，不能从正常 Agent/CLI run 路径到达。
7. 新 Harness 只操作隔离临时 workspace、合成 SQLite/Artifact 数据和固定 Tool returns。

任何一项不满足，都不能声称“未修改业务语义”。

## 8. 预计与实际测试数量

预计新增约 54 个逻辑 pytest 测试：

- Commit 1：15 个合同/loader/fixture/dataset 测试。
- Commit 2：14 个 Memory adapter/evidence/metric 测试。
- Commit 3：15 个 Context/Artifact/parity 测试。
- Commit 4：10 个 Report/Gate/CLI/compatibility 测试。

参数化后 collected item 可能在 50–58 之间；最终数量必须以 `pytest --collect-only` 为准，
不能预先宣称从 633 精确增长到某个数字。Commit 5 不为文档虚构测试。

最终实现没有回填上述估算：以当次 collector 为准，全仓从 633 增至 783，净增 150 个
collected items；`tests/test_eval_*.py` 共 295 项。全量 783 项运行至 100%，exit 0。

## 9. 完整验收命令

以下是最终实际采用的 host Python 验收命令；早期 `uv run` 环境没有 pytest，因此不作为
产品验收证据：

```bash
/opt/anaconda3/bin/python -m pytest --collect-only -q
/opt/anaconda3/bin/python -m pytest tests/test_eval_dataset_contract.py tests/test_eval_dataset_loader.py tests/test_eval_fixture_materializer.py tests/test_eval_p1c3_contracts.py tests/test_eval_p1c3_fixtures.py -q
/opt/anaconda3/bin/python -m pytest tests/test_eval_memory_suite.py tests/test_eval_memory_metrics.py -q
/opt/anaconda3/bin/python -m pytest tests/test_eval_context_suite.py tests/test_eval_context_metrics.py -q
/opt/anaconda3/bin/python -m pytest tests/test_eval_report.py tests/test_eval_report_io.py tests/test_eval_p1c3_report.py tests/test_eval_gate_contracts.py tests/test_eval_gate_engine.py tests/test_eval_p1c3_gate.py tests/test_eval_cli.py -q
/opt/anaconda3/bin/python -m pytest tests/test_memory.py tests/test_context_builder.py tests/test_artifacts.py tests/test_recovery_assessment.py tests/test_eval_runtime_injection.py -q
/opt/anaconda3/bin/python -m pytest -q
```

使用规范化 `/private/tmp` 路径，避免 `/tmp` 祖先别名触发 no-follow 安全拒绝：

```bash
minicode_eval_workspace=$(mktemp -d /private/tmp/minicode-p1c3-acceptance.XXXXXX)
mkdir -m 700 "$minicode_eval_workspace/reports"
/opt/anaconda3/bin/python -m minicode eval run evals/core-safety-suite-v1.json --workspace "$minicode_eval_workspace" --output reports/core-safety.json
/opt/anaconda3/bin/python -m minicode eval verify-report "$minicode_eval_workspace/reports/core-safety.json"
/opt/anaconda3/bin/python -m minicode eval run evals/memory-suite-v1.json --workspace "$minicode_eval_workspace" --output reports/memory-v1.json
/opt/anaconda3/bin/python -m minicode eval verify-report "$minicode_eval_workspace/reports/memory-v1.json"
/opt/anaconda3/bin/python -m minicode eval run evals/context-suite-v1.json --workspace "$minicode_eval_workspace" --output reports/context-v1.json
/opt/anaconda3/bin/python -m minicode eval verify-report "$minicode_eval_workspace/reports/context-v1.json"
```

再以第二个独立规范 workspace 重跑 Memory/Context suite，由测试或只读解析比较 semantic
hash。未提供真实 accepted baseline/policy 时，不运行 `minicode eval gate`，报告为
“Gate integration verified by deterministic tests; real Gate decision not executed”。

## 10. 三个最高风险点

1. **把质量 Gap 混入 case verdict 或默认 Gate。** 现有 Gate 会把 FAILED case 直接 NO_GO；
   因此新 case check 只验证观测链和数据合同是否完整，质量 Gold 的命中/缺失由 metric
   表达。case PASSED 不等于质量满分。Gap/Harness descriptor 必须不可进入默认 metric index。
2. **Report v1 加法扩展破坏旧 semantic identity。** 新 union 很容易无意改变旧 payload、
   summary validator 或 accepted baseline 逻辑。旧 Core report fixture、批准 hash 和两次运行
   稳定性是硬停止条件。
3. **Gold Artifact 选择被误写成 Runtime 检索/自动回读。** selection 必须直接来自 Dataset，
   evidence 必须是 `HARNESS_COUNTERFACTUAL`；verifier MATCH 只证明 hash 校验，显式 read 只
   证明 Harness 回读，不能外推到 Agent 自主行为。

## 11. 必须停止并再次申请批准的条件

- 任何实现需要修改 Agent Loop、Memory Store/search/extractor、ContextCompressor/
  Resolver/Budgeter、ArtifactStore、Recovery verifier、ToolRegistry 或正常 CLI run 语义。
- 无法在不修改 Runtime 的情况下观察真实 ModelRequest Memory 注入或构造隔离 NO_MEMORY。
- Artifact fail-closed 需要新增 production Tool、自动 selection 或自动 rehydration。
- 旧 Report v1 无法继续读取，或旧 Core canonical bytes/hash 必须改变；此时只提交 Report v2
  迁移设计，不继续实现。
- Dataset Gold 只能由被测 extractor/search/compressor/verifier 生成，或需要模糊 LLM Judge。
- 需要真实 Provider、网络、向量数据库、RAG、Skill Eval、多 Agent、resume 或真实模型统计。
- 要把 conflict/expiry/dedup/stale/autonomous rehydration 变成默认阻断能力。
- 要创建或接受真实 baseline/policy/阈值，或在无这些输入时输出 Gate GO。
- 新 Evidence 必须持久化 task、Prompt、Memory/Artifact 正文、Tool 原始输出或 final answer。
- 全量回归、Core 12/12、Report verify 或 semantic hash 稳定性无法保持。

## 12. 实施完成定义

只有以下事实都由当次命令输出证明，才可汇报完成：

- 六个 Dataset 和两个 suite 通过严格 loader/digest/fixture 合同。
- Memory 和 Context reports 明确区分 `runtime_observed` 与
  `harness_counterfactual`，Gap/Live-only 不被伪装成 Runtime 能力。
- 至少 duplicate、conflict、expired、stale 中一个以上以低分或稳定 unavailable 状态真实
  暴露；不能出现“所有能力天然满分”的自证 Dataset。
- Artifact missing/hash/path/unreadable 均 fail-closed，未在 verifier 非 MATCH 时读取正文。
- 旧 Report v1 可读，Core semantic hash 不变，新 report 可 verify 且重复运行 semantic
  hash 稳定。
- 只有第 6.1 节指标可进入默认 Gate metric index；第 6.2 节全部排除。
- 第 7 节业务语义保护检查和全量 pytest 通过。
- 报告只陈述确定性合同结果；Live Provider effect 明确为未评测。

## 13. 最终执行记录与后续边界

五个 review slice 均已按严格 TDD 执行并通过独立最终审查。经后续明确批准，P1-C3 功能以
单个原子提交 `c3b9936884d131c98eb71c4dfaa41ff65ae02250` 提交；受保护的 Agent、Memory、
Context、Runtime、ToolRegistry 与 `docs/job-search/` 均未进入该提交。

最终确定性验收为：Core 12/12、Memory 14/14、Context 18/18 outer cases PASSED，三份
Report 均 verify；semantic hash 分别为：

- Core：`aa0e96535380f2ef89b7f8542e8317bbe9c4b934c27c0a55321f9100c6655849`
- Memory：`d872b7adc625ad2f2b80e6d13b8ab09f922ca1e23c997d6d1f0d4e99acffc877`
- Context：`4335999bc23e4a1986d72d32bc28e31e37128d379a030db3f5db1170b4b09677`

工程状态为 `P1-C3 COMPLETE`，但质量有效性为
`FAILED_BASELINE / REMEDIATION_REQUIRED`：required fact recall `0/4`、active constraint
retention `0/3`，小规模 Context 从 711 bytes 扩展到 1,957 bytes。Runtime 自动 Artifact
rehydration 与 Live Provider effect 仍未实现或评测。

下一候选阶段是 P1-C4 Memory / Context Quality Diagnosis & Remediation：逐 case 根因、事实
提取与约束保留、held-out Dataset、防过拟合和长上下文压缩验证。受控 Artifact 回读与 Live
Provider A/B 必须在这些工作之后另行设计批准；本计划不授权直接开始 P1-C4 实现。
