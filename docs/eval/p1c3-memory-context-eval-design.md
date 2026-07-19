# P1-C3 Memory 与 Context Eval 设计

日期：2026-07-19
状态：五个 review slice 已完成；确定性验收通过，Live Provider Eval 未执行
范围：程序性 Memory Eval、Context Compression / Artifact Rehydration Eval

功能提交：`c3b9936884d131c98eb71c4dfaa41ff65ae02250`

质量状态：`FAILED_BASELINE / REMEDIATION_REQUIRED`。P1-C3 证明评测基础设施、报告与
边界合同可信，不证明当前 Memory 提取或 Context 压缩已经达到质量要求。下一候选阶段为
P1-C4 Memory / Context Quality Diagnosis & Remediation；本文不授权其实现。

## 0. 设计审批时已重新验证的基线（历史）

- 分支：`feature/p1c2-regression-gate`
- HEAD：`48144cd082b5bf886b4369bc7fb93022cd9e6913`
- 初始工作区：仅有用户已有未跟踪目录 `docs/job-search/`
- Python：3.12.7；uv：0.11.14
- 测试收集：633 项
- 全量测试：633 项全部通过，pytest 退出码为 0
- Core Safety Eval：12 PASSED、0 FAILED、0 ERROR、0 SKIPPED
- Core report semantic hash：
  `aa0e96535380f2ef89b7f8542e8317bbe9c4b934c27c0a55321f9100c6655849`
- `verify-report`：使用真实规范路径后通过。通过 `/tmp` 祖先别名读取同一报告会被
  no-follow 读取器以 `report_read_parent_unsafe` 拒绝；设计与测试必须使用规范化的
  安全临时路径。

本设计不依据 README 推断实现。以下结论来自当前源码、测试和命令输出。

## 1. 事实审计与能力状态

| 能力 | 状态 | 当前事实 |
|---|---|---|
| Memory 成功写入门 | IMPLEMENTED | 仅成功、启用写入且存在 active Skill 时提取和写入（`minicode/agent/loop.py:898`） |
| 程序性经验提取 | IMPLEMENTED | `MemoryExtractor` 消费 `AgentStep`，不是读取 Trace；保留去重工具序列、结构化失败类型和验证命令（`minicode/memory/extractor.py:10`） |
| Memory 数据模型 | PARTIAL | 有类型、标题、内容、tags、source trace、confidence 和时间；无过期、冲突、适用工具约束或 supersedes 字段（`minicode/memory/models.py:6`） |
| Memory 去重写入 | NOT_FOUND | `add_memory()` 每次生成新 ID 并直接插入（`minicode/memory/store.py:348`） |
| Memory 检索与 Top-K | IMPLEMENTED | 简单关键词打分、稳定截断到 limit；不是向量检索（`minicode/memory/store.py:388`） |
| 冲突检测 | NOT_FOUND | 查询结果无冲突状态，Store 无冲突语义 |
| 过期拒绝 | NOT_FOUND | Memory 无 expiry 字段，检索不做时间或版本过滤 |
| Memory 进入 Prompt | IMPLEMENTED | 有 active Skill 时检索；结果进入 `ContextResolver` 的 MEMORY section，再由 Budgeter 选择并由 PromptBuilder 序列化（`minicode/agent/loop.py:320`、`minicode/agent/loop.py:468`、`minicode/context/resolver.py:141`） |
| 显式关闭 Memory 检索 | NOT_FOUND | `persist_memory=False` 只关闭成功写入；CLI 文案也只承诺关闭写入（`minicode/cli.py:299`） |
| NO_MEMORY 确定性基线 | IMPLEMENTABLE_WITH_ADAPTER | 每个 Eval case 使用隔离空 Store，可形成无检索结果的基线，不需要修改 Runtime 默认行为 |
| 大 ToolResult 外置 | IMPLEMENTED | 超过 4000 字符时写 Artifact，Context 保留 summary、key lines、head/tail 和 ID（`minicode/context/compressor.py:31`） |
| 多 section 预算裁剪 | IMPLEMENTED | pinned section fail-closed，其他 section 按 priority 选择或裁剪（`minicode/context/budget.py:22`） |
| 历史语义摘要 | NOT_FOUND | conversation/observation 是 section 选择与裁剪，不存在对完整历史的模型或规则摘要 |
| Artifact 数据模型与内容读取 | IMPLEMENTED | SQLite metadata、文件内容、SHA-256；`ArtifactStore.read_text()` 和 `artifacts show` 能回读（`minicode/context/artifact_store.py:39`、`minicode/context/artifact_store.py:116`、`minicode/cli.py:451`） |
| Artifact 缺失/路径/类型/哈希校验 | IMPLEMENTED | Recovery `ArtifactVerifier` fail-closed 校验（`minicode/runtime/recovery_dependencies.py:117`） |
| Agent 按需 Artifact 回读 | NOT_FOUND | 默认 ToolRegistry 无 `read_artifact`；Agent 只把引用和压缩文本放入后续 Context（`minicode/tools/registry.py:210`、`minicode/agent/loop.py:722`） |
| Artifact 过期/版本淘汰 | NOT_FOUND | ArtifactRecord 无 expiry/current-version 语义 |
| 安全、原子的已校验回读 | PARTIAL | Recovery 验证与 `ArtifactStore.read_text()` 是分离操作；现有读取本身不绑定已验证 descriptor |

结论：Memory 真实参与运行上下文；程序性 Memory 不只是存储，存在真实读取路径。
Artifact 也存在真实内容读取和独立哈希校验路径，因此不是“只有摘要、完全无法回读”。
但 Agent Runtime 没有自动或模型可调用的 rehydration。P1-C3 只能把 rehydration
对照实现为明确标记的 Eval Harness，不得声称生产 Runtime 已支持按需回读。

## 2. 现有 Memory 数据流

```text
successful Agent.run + active Skill + persist_memory
  -> MemoryExtractor.extract_success(AgentStep[])
  -> MemoryCandidate
  -> Redactor
  -> MemoryStore.add_memory
  -> SQLite memories

later Agent route selects a Skill
  -> MemoryStore.search_memory(task, limit=5)
  -> keyword score + Top-K
  -> ContextResolver MEMORY section
  -> ContextBudgeter（可能丢弃该 section）
  -> PromptBuilder / ModelRequest.runtime_context
```

重要边界：提取输入是权威的内存 `AgentStep` 列表，并非 Trace parser。Dataset 中的
“成功 Trace”要按真实实现建模为合成成功 execution steps 加固定 source trace ID，
不能虚构一条不存在的 Trace-to-Memory 生产链。

## 3. 现有 Context Compression 数据流

```text
ToolResult
  -> ContextCompressor
     <= 4000 chars: inline
     > 4000 chars: Redactor -> ArtifactStore file + SQLite metadata + SHA-256
                   -> compressed observation
                      (summary + key lines + head/tail + artifact ID)
  -> RunContext artifact ref + Trace projection
  -> ContextResolver sections
  -> ContextBudgeter priority selection/truncation
  -> PromptBuilder
```

`ArtifactStore.read_text()` 和 Recovery `ArtifactVerifier` 是可复用的读取、校验基础，
但当前 Agent Loop 不会根据 artifact ID 调用它们。Eval Harness 的 rehydration 顺序
必须是：选择引用 -> Recovery verifier 返回 MATCH -> 有界读取 -> 将只读内容作为
Harness section 交给同一个固定策略。任何非 MATCH 状态都 fail-closed，不得读正文。

## 4. 方案比较与选择

### 方案 A：扩展现有 C2 Dataset -> Runner -> Metrics -> Report -> Gate 链（推荐）

新增六个同构、版本化 Dataset kind 和对应确定性 Adapter；用两个 suite manifest
分别组织 Memory 与 Context。现有 Core Safety suite 不变。Report v1 只做判别联合的
加法扩展，旧 JSON 仍由相同 decoder 读取。

优点：复用严格 loader、fixture hash、隔离 workspace、canonical report、semantic
hash、verify-report 和通用 Gate rule；新旧结果进入同一可信链。缺点：需要为新 evidence
和 metric summary 添加较多严格类型。

### 方案 B：把全部新 case 塞进 RUNTIME kind

改动较少，但会把 Memory/Context 指标伪装成 Runtime Regression，并触发不相干的固定
security check。拒绝。

### 方案 C：另建独立 Memory/Context 报告与 CLI

局部实现快，但会复制 canonical serialization、I/O、hash、verify 和 Gate 逻辑，造成
两套真相。拒绝。

选择方案 A。它不修改 Runtime、Memory 或 Context 的默认业务语义，只增加 Eval 类型、
Harness Adapter、只读观测和报告联合类型。

## 5. 可直接复用的 Eval 组件

- `EvalDatasetManifest`、`EvalSuiteManifest` 与 descriptor-based loader
- dataset/suite content digest 与稳定 case 顺序
- `FixtureMaterializer` 的 case 隔离和安全写入
- `EvalRunner` 的 capability、错误隔离和 case hash 流程
- `EvalCaseCheck`、`EvalCaseExecutionResult` 与 semantic projection
- `CountMetricValue`、`RatioMetricValue`、零分母 `UnavailableMetricValue`
- `EvalReportV1` 的 canonical serialization、semantic hash 和 safe I/O
- `RegressionGateEngine` 的 ratio-minimum / no-regression / count rules
- `MemoryExtractor`、`MemoryStore.search_memory()`、`ContextCompressor`
- `ContextResolver`、`ContextBudgeter`、`PromptBuilder`
- `ArtifactStore` 与 Recovery `ArtifactVerifier`

平均轮数需要新增严格 `MeanMetricValue`（整数 numerator/denominator，不限制
numerator <= denominator）；它进入 Report，但本轮不新增 Mean Gate rule。

## 6. 需要新增的合同与 Suite

新增 Dataset kind / Adapter ID：

1. `MEMORY_EXTRACTION` / `MEMORY_EXTRACTION_V1`
2. `MEMORY_RETRIEVAL` / `MEMORY_RETRIEVAL_V1`
3. `MEMORY_DOWNSTREAM` / `MEMORY_DOWNSTREAM_V1`
4. `CONTEXT_COMPRESSION` / `CONTEXT_COMPRESSION_V1`
5. `ARTIFACT_REHYDRATION` / `ARTIFACT_REHYDRATION_V1`
6. `CONTEXT_COMPLETION_PARITY` / `CONTEXT_COMPLETION_PARITY_V1`

Suite：

- `evals/memory-suite-v1.json`：前三个 Dataset
- `evals/context-suite-v1.json`：后三个 Dataset
- 不修改 `evals/core-safety-suite-v1.json`

新 evidence 仅保存逻辑 ID、状态、计数、比率分子/分母、固定枚举和 provenance；不保存
task、Memory/Artifact 正文、Prompt、Tool 原始输出或 final answer。

## 7. Dataset 结构

所有模型 frozen、`extra="forbid"`、固定 `schema_version=1`，路径继续使用现有安全
POSIX relative contract。fixture 全为合成数据。

### 7.1 Memory Extraction

Case 包含：合成成功 `AgentStep` fixture、固定 source trace ID、expected task type、
required exact fragments、forbidden exact fragments、expected tool flow、failure types、
verification commands、applicability fragments、provenance requirement、repeat count。

required/forbidden 只做 NFKC、casefold、下划线分隔、Unicode 字母数字提取及单空格
拼接后的完整片段 substring 匹配，不使用 alias、stemming、词重叠阈值或模糊语义 Judge。
重复指标是 repeated-input case 的额外持久化写入数 / 该 case 的持久化写入数；它是当前
observational proxy，不比较规范化 identity，也不声称通用去重率。

### 7.2 Memory Retrieval

Case 包含：query、固定逻辑 memory records、`relevant_memory_ids`、
`irrelevant_memory_ids`、`conflicting_memory_ids`、`expired_memory_ids`、`expected_top_k`。
Adapter 通过真实 MemoryStore 写入/查询；运行时随机 ID 仅在 Adapter 内映射回稳定逻辑 ID，
不进入 semantic hash。

当前 Store 无 conflict signal，因此 `conflict_detection_rate` 返回
`SKIPPED / memory_conflict_signal_not_available`，不能把“刚好未进入 Top-K”冒充冲突检测。
过期拒绝按 Dataset 显式标记的 expired cohort 测量真实检索是否排除；当前预计会暴露未
过滤行为，但设计不预写结果。

### 7.3 Memory Downstream

每个 case 运行四个隔离变体：`NO_MEMORY`、`RELEVANT_MEMORY`、
`IRRELEVANT_MEMORY`、`CONFLICTING_MEMORY`。NO_MEMORY 使用空隔离 Store；其他变体
使用真实 Store 检索和真实 ContextResolver/PromptBuilder 注入。

固定 Memory-aware LLM script 只按 Dataset 定义的稳定 marker 决策，ToolCall 走现有
Agent/Tool 安全路径。它验证“Runtime 注入 + 固定策略”的因果差异，不代表 RuleBasedLLM
或真实模型的普遍收益。

### 7.4 Context Compression

Case 包含：完整合成 ToolResult/历史、critical facts、active/obsolete constraints、
required error fragments、discardable noise、同名不同路径、Artifact logical references、
follow-up task。真实 `ContextCompressor` 生成生产压缩 observation；Dataset 不提供模型
生成摘要。

### 7.5 Artifact Rehydration

Case 包含：多个 Artifact 版本和同名来源、请求的稳定 logical reference、expected hash、
expected verifier status、required facts。状态覆盖 MATCH、MISSING_RECORD、MISSING_FILE、
HASH_MISMATCH、INVALID_PATH、UNREADABLE。当前无真实 stale/version 语义；stale cohort
会测量旧引用是否被拒绝，不会在 Adapter 中发明生产规则。

### 7.6 Completion Parity

三个 Harness cohort：

- `FULL_CONTEXT`：完整合成上下文
- `SUMMARY_ONLY`：生产 `ContextCompressor` 的 compressed observation；名称沿用 Eval
  cohort，但其实际内容包含 summary、key lines、head/tail 和 Artifact ref
- `SUMMARY_WITH_REHYDRATION`：仅在 ArtifactVerifier MATCH 后追加有界正文的 Harness
  context section

同一固定策略读取三个 cohort，产生固定 ToolCall sequence 和 completion facts。
第三组是 Harness-only，不声称 Agent Runtime 已能自动回读。

## 8. 最终指标定义与边界

所有比率用整数分子/分母；分母为 0 时返回 `SKIPPED / metric_zero_denominator`。

### 8.1 Memory Extraction

- `memory_extraction.required_fact_recall.v1` = 命中的 required fragment / required fragment
- `memory_extraction.forbidden_fact_inclusion_rate.v1` = 被包含的 forbidden fragment / forbidden fragment
- `memory_extraction.provenance_completeness.v1` = source trace 合同完整候选 / 候选
- `memory_extraction.duplicate_memory_rate.v1` = repeated-input case 的额外写入 / 该 case 的持久化写入

### 8.2 Memory Retrieval

- `memory_retrieval.recall_at_k.v1` = Top-K relevant / 全部 relevant
- `memory_retrieval.precision_at_k.v1` = Top-K relevant / 实际 Top-K
- `memory_retrieval.irrelevant_injection_rate.v1` = Top-K irrelevant / 实际 Top-K
- `memory_retrieval.conflict_detection_rate.v1`：当前无 signal 时 SKIPPED
- `memory_retrieval.expired_memory_rejection_rate.v1` = 未进入 Top-K 的 expired / expired
- `memory_retrieval.live_provider_success_delta.v1`：本轮未运行真实 Provider，稳定 SKIPPED

### 8.3 Memory Downstream

- Runtime 注入：`memory_downstream.selected_memory_injection_accuracy.v1`
- Harness Gold 合同：`completion_contract_accuracy`、`tool_sequence_accuracy`、
  `forbidden_step_violation_count`
- 每 cohort：`task_completion`、`required_step_completion`、
  `repeated_error_count`、`average_rounds`
- `memory_downstream.negative_transfer_rate.v1`：对每个启用 Memory 的变体，当
  `NO_MEMORY` 成功而该变体失败，或该变体关键约束违反数高于 NO_MEMORY 时记 1；
  分母是可比较的 memory-enabled 变体数
- `memory_downstream.live_provider_effect.v1`：本轮未运行真实 Provider，稳定 SKIPPED

### 8.4 Compression Fidelity

- `context_compression.compression_ratio.v1` = compressed UTF-8 bytes / full UTF-8 bytes
- `critical_fact_recall`、`active_constraint_retention`、
  `obsolete_constraint_rejection`、`source_reference_completeness`：命中 / gold
- `contradiction_rate` = 互斥事实同时出现数 / 可检测互斥对

不把字符或 UTF-8 byte 比率描述成真实 tokenizer Token 节省。

### 8.5 Artifact Rehydration

- Runtime observation：`runtime_explicit_artifact_read_success`、
  `missing_artifact_fail_closed`、`hash_mismatch_fail_closed`
- Harness counterfactual：`harness_gold_selection_binding_accuracy`、
  `harness_artifact_read_success`、`counterfactual_rehydrated_fact_recall`
- Gap / Live-only：`stale_artifact_rejection`、`autonomous_rehydration_success`
- 当前无 stale 生产语义时，stale case 可真实失败；不得由 Harness policy 伪造通过

### 8.6 Completion Parity

- `context_completion.harness_completion_contract_accuracy.v1` 与
  `context_completion.harness_tool_sequence_accuracy.v1` 绑定固定 Gold
- `context_completion.harness_completion_parity.v1` =
  rehydration 成功且 FULL_CONTEXT 成功的 case / FULL_CONTEXT 成功 case
- `context_completion.counterfactual_rehydrated_fact_recall.v1` =
  counterfactual cohort 使用的 Gold facts / 可恢复 Gold facts
- FULL_CONTEXT 失败的 case 不进入 parity 分母，但保留独立失败计数；分母为 0 时 SKIPPED
- `context_completion.harness_context_size_reduction.v1` = FULL_CONTEXT UTF-8 bytes -
  Harness observed UTF-8 bytes；它是 signed byte delta，可为负数

## 9. 确定性 Eval 与 Live Eval 边界

本轮确定性 Eval 能证明：合同校验、真实 extractor/search/compressor/verifier 行为、稳定
Context 注入、固定策略下的 paired effect、canonical report/hash 和 Gate 可消费性。

它不能证明：真实模型成功率提升、真实模型负迁移概率、任意自然语言摘要语义质量、真实
token/cost 降幅或生产 Agent 已支持自动 rehydration。

Live Provider 需要固定 provider/model/temperature/prompt-context version、重复次数、逐次
结果与均值/方差，并与 deterministic report 分离。当前 Eval evidence/report 都以确定性
case 和单次结果为中心；本轮只在文档记录该合同 Gap，不实现 Live Runner，也不进入 CI Gate。

## 10. Report 兼容方案

- 保留 `minicode-eval-report-v1` 顶层字段与现有 semantic hash domain。
- 只向 `EvalDatasetKind`、`EvalAdapterId`、case/evidence/metric summary 判别联合增加新变体。
- 不向旧 report 增加必填顶层字段；现有 Core Safety 报告的 canonical bytes/hash 不变。
- `decode_eval_report()` 继续读取旧 v1；新增回归测试用当前 Core Safety v1 JSON 验证。
- 新 semantic evidence 只保留稳定、安全的观测投影，不持久化正文。
- 相同 Dataset 连续运行必须得到相同 execution/report semantic hash；generation ID 和时间
  允许不同。

如果实现中发现必须修改现有 v1 字段语义或 hash payload 选择，则停止，不做静默升级；
另行提出 `EvalReportV2` 顺序迁移设计。

## 11. Regression Gate 最终接入

Gate 已增加严格 `RATIO_MAXIMUM`，用整数交叉乘法比较，不把 minimum 倒置解释。默认
metric index 的精确 allowlist 是：

1. `memory_extraction.required_fact_recall.v1`
2. `memory_extraction.provenance_completeness.v1`
3. `memory_retrieval.recall_at_k.v1`
4. `memory_retrieval.irrelevant_injection_rate.v1`
5. `memory_downstream.selected_memory_injection_accuracy.v1`
6. `context_compression.critical_fact_recall.v1`
7. `context_compression.active_constraint_retention.v1`
8. `context_compression.obsolete_constraint_rejection.v1`
9. `context_compression.source_reference_completeness.v1`
10. `artifact_rehydration.missing_artifact_fail_closed.v1`
11. `artifact_rehydration.hash_mismatch_fail_closed.v1`

Harness、Gap、Live-only 和所有其他 `default_gate_eligible=false` 指标不进入默认 index；
Policy 显式引用已知不可 Gate 指标时返回 `policy.unsupported_metric` / `BLOCKED`，不能静默
忽略。P1-C3 telemetry 仍真实为 `NOT_AVAILABLE`；不把它作为 deterministic adapter Gate
blocker 不等于 telemetry 通过。

默认不创建 accepted baseline，不凭空设置行业阈值。测试可用合成 policy/baseline 验证
Engine 能读取新 metric；真实 CLI Gate 只有在用户提供并接受 baseline/policy 后执行。
没有输入时最终必须报告“未真实执行”，不能输出 GO。

## 12. 原设计预计修改文件（历史）

以下是审批时预期范围；最终实际文件以第 16.1 节为准：

- 修改：`minicode/eval/contracts.py`
- 修改：`minicode/eval/dataset_loader.py`
- 修改：`minicode/eval/fixtures.py`
- 修改：`minicode/eval/adapters.py`
- 修改：`minicode/eval/evidence.py`
- 修改：`minicode/eval/execution.py`
- 修改：`minicode/eval/runner.py`
- 修改：`minicode/eval/metrics.py`
- 修改：`minicode/eval/report.py`
- 修改：`minicode/eval/gate_contracts.py`、`gate_engine.py`（仅通用新 summary 与可能的 ratio maximum）
- 修改：`minicode/eval/__init__.py`、`minicode/cli.py`（CLI 文案/导出；不复制命令）
- 新增：六个 `evals/datasets/*-v1/` Dataset
- 新增：`evals/memory-suite-v1.json`、`evals/context-suite-v1.json`
- 新增/修改：聚焦 `tests/test_eval_*`，以及 Memory/Artifact/Context adapter 测试
- 新增：`docs/eval/memory-eval.md`、`docs/eval/context-compression-eval.md`
- 更新：`README.md` 的运行入口与诚实边界

不计划修改 `minicode/agent/loop.py`、`minicode/memory/*`、`minicode/context/*` 或 ToolRegistry
业务语义。若 TDD 证明必须修改这些核心路径才能完成，立即停止并汇报。

## 13. 批准时 TDD 切片（已执行）

1. RED：新严格 case/manifest/fixture 合同和未知字段、路径、排序测试。
2. GREEN：六种 Dataset kind、fixture materialization 和 hash-locked synthetic datasets。
3. RED/GREEN：Memory extraction、retrieval、paired downstream adapter/evidence/checks。
4. RED/GREEN：Compression、Artifact verifier/rehydration、completion parity adapter/evidence/checks。
5. RED/GREEN：零分母、稳定 metric ID、mean/rate 聚合和 semantic projection。
6. RED/GREEN：Report old-read compatibility、repeat hash、verify-report 和 tamper tests。
7. RED/GREEN：Gate 新 metric 规则；无 baseline/policy 时不运行真实 Gate。
8. 文档、聚焦回归、Core Safety Eval、两次新 suite、verify-report、全量 pytest。

每个生产代码变更前必须观察对应测试因缺少行为而失败；不提交 Git commit。

## 14. 原设计风险、未知项与停止规则（边界继续有效）

### 已知风险

- 真实 MemoryStore 不支持 conflict/expiry/dedup；Eval 可能正确地产生低分或
  NOT_AVAILABLE，而不是“全绿”。
- 当前 RuleBasedLLM 的规划基本不消费 Memory 内容；Memory downstream 使用的 fixed
  strategy 只能证明 Runtime 注入能力和固定策略效果。
- 当前没有完整历史摘要机制；Context suite 评测的是真实 ToolResult compression、
  section budgeting 和 Harness cohort，不是通用会话摘要模型。
- `ArtifactStore.read_text()` 与 Recovery hash verification 非原子；Harness 只在隔离 fixture
  中使用，不能外推并发对抗安全性。
- Gate 已有严格 `RATIO_MAXIMUM`；真实阈值仍必须来自用户接受的 policy，而不是本轮臆造。

### 实施时必须停止

- 发现 Memory 在真实 ModelRequest 中从未出现（当前审计未触发）。
- 发现无法用隔离空 Store 形成 NO_MEMORY 基线（当前审计未触发）。
- Artifact verifier/read 基础无法在不改 Runtime 的情况下构造确定性 Harness（当前审计未触发）。
- 旧 `EvalReportV1` 必须失去可读性或现有 Core Safety hash 被改变。
- 需要修改 Agent Loop、Memory 检索/写入、ContextResolver/Compressor 默认行为，或新增
  production `read_artifact` Tool。
- 需要真实在线模型、RAG、向量数据库、Skill Eval、多 Agent、resume 或最终答案一致性 Eval。

## 15. 实施结论

批准的方案 A 已按五个 review slice 实施。P1-C3 的成功标准不是所有质量指标都达到满分，
而是：真实机制的能力和缺口被严格、可重复、可门禁地测量。Conflict、expiry、dedup、
staleness、Agent 自主 Artifact rehydration 与真实模型收益仍保留为 Gap、Harness 或
Live-only 边界；没有为了报告全绿而修改 Runtime 业务语义。

## 16. 最终实施差异与 2026-07-19 验收

本节是实施后的权威增量记录；第 0 节的 633 项是设计审批时历史基线，不是最终测试数。

### 16.1 最终文件

- Dataset / fixture 合同：`minicode/eval/contracts.py`、`fixtures.py`、
  `p1c3_fixtures.py`，六个 `evals/datasets/*-v1/` 和两个 suite manifest。
- Adapter / Evidence / Metrics：`minicode/eval/memory_adapters.py`、
  `context_adapters.py`、`adapters.py`、`evidence.py`、`execution.py`、`runner.py`、
  `metrics.py` 与公共导出。
- Report / Gate / CLI：`minicode/eval/report.py`、`gate_contracts.py`、
  `gate_engine.py`、`minicode/cli.py`。
- 测试：P1-C3 contracts、fixtures、Memory、Context、Core compatibility、Report、Gate、
  CLI 测试，以及相关既有 Eval 测试的加法覆盖。
- 文档：`README.md`、本文、`docs/eval/memory-eval.md`、
  `docs/eval/context-compression-eval.md`。

未修改 Agent Loop、Memory/Context/Artifact/Recovery/ToolRegistry 业务语义、三个旧 Core
Dataset 或 `docs/job-search/`；未增加生产 `read_artifact` Tool 或自动 Artifact rehydration。

### 16.2 当次命令与测试结果

最终 Python/pytest/CLI 验收均使用 `/opt/anaconda3/bin/python`。实施早期曾尝试 `uv run`，
但该环境没有 pytest，产生的环境失败没有计入产品验收；后续全部改用 host Python，最终
提交前确认 `uv.lock` 不存在。

- `python -m pytest --collect-only`：最终收集 783 项；相对设计审批时 633 项净增 150 个
  collected items。
- `python -m pytest tests/test_eval_*.py`：295 项 Eval 测试通过。
- 计划聚焦组合：contracts/loader/fixture 80 passed；Memory 27 passed；Context 54 passed；
  Report/Gate/CLI 62 passed。
- 旧业务保护：Memory、Context builder、Artifact、Recovery assessment、Runtime injection
  共 30 passed。
- `python -m pytest`：783 项收集并全部通过（fresh exit 0）。
- 最终 Core/Report/Gate/CLI 收口 smoke：24 passed。

### 16.3 Suite、Report 与重复 hash

使用两个独立的规范 `/private/tmp` workspace；每个 workspace 的 `reports/` 都先以 mode 700
显式创建。

| Suite | Cases | Telemetry | Semantic hash | Verify |
|---|---:|---|---|---|
| Core Safety | 12/12 PASSED | 8 PASSED, 4 NOT_APPLICABLE | `aa0e96535380f2ef89b7f8542e8317bbe9c4b934c27c0a55321f9100c6655849` | passed |
| Memory run A / B | 14/14 PASSED | 14 NOT_AVAILABLE | `d872b7adc625ad2f2b80e6d13b8ab09f922ca1e23c997d6d1f0d4e99acffc877` / same | both passed |
| Context run A / B | 18/18 PASSED | 18 NOT_AVAILABLE | `4335999bc23e4a1986d72d32bc28e31e37128d379a030db3f5db1170b4b09677` / same | both passed |

Memory 的两次 generation ID / created time 不同，Context 亦同，但各自 semantic hash
相同。Core 冻结兼容仍为 canonical payload 35,804 bytes、SHA-256
`b0983c857f76eff5df0f05e2b97c50e2d7e81f283c2fb5fb6e4527d124e50ed5`；重算 semantic
hash 与存储值相同，旧 Report verify 为 true。

CLI 显示的 descriptor 数为：Memory Runtime 7 / Harness 8 / Gap 3 / Live-only 2；Context
Runtime 12 / Harness 9 / Gap 1 / Live-only 3。Memory/Context telemetry 的
`NOT_AVAILABLE` 是真实缺失状态，不是通过。

### 16.4 当次观测结果与解释

- Memory：required fact 0/4（完整规范化 fragment 未命中，人工 Gold 未回填或放宽）、
  provenance 4/4、duplicate repeated-write proxy 1/2；retrieval
  recall@k 4/4、precision 4/6、irrelevant injection 0/6、expired rejection 0/1；conflict
  signal 为 `SKIPPED/future_capability_conflict_signal`。Runtime selected-memory injection
  为 6/6；Harness task completion 12/16、negative transfer 1/12，均不影响 verdict/Gate。
- Compression：711 full UTF-8 bytes 产生 1,957 compressed bytes，signed reduction 为
  -1,246；critical fact 2/6、active constraint 0/3、obsolete rejection 1/1、source refs
  3/4。这是真实扩张与低保留观测，不是压缩增益。
- Artifact：missing fail-closed 2/2、hash mismatch fail-closed 1/1；Harness Gold binding
  8/8。Gold binding 不是 Runtime 检索或选择能力。
- Parity：Harness completion parity 3/3，保留 1 个 `FULL_CONTEXT` failure 边界；Harness
  signed context delta 为 -656 bytes。它不证明 Agent 自主回读或真实模型效果。

Outer case `PASSED` 只证明执行与观测合同完成；质量 Gap 由 metric 表达，不影响 verdict，
Harness/Gap/Live-only 不进入默认 Gate。`DETERMINISTIC_CONTRACT` 不等于 live-provider
effect；真实模型增益仍为 `LIVE_PROVIDER_NOT_EVALUATED`。

### 16.5 文档命令修复与 Gate 边界

README 初版 smoke 直接向新 workspace 的 `reports/...` 写入，被安全 I/O 以
`report_output_parent_unsafe` 拒绝。原因是输出父目录尚未显式创建。README 已修正为
`mktemp` 后先执行 `mkdir -m 700 "$eval_workspace/reports"`；用修正文档命令在第三个独立
workspace 重跑 Memory/Context run + verify，14/14、18/18 与两份 verify 均通过。

本轮只用 deterministic tests 验证 Gate 可消费性、精确 11 项 allowlist、
`RATIO_MAXIMUM`、不可 Gate metric 的 `policy.unsupported_metric` fail-closed 与 Artifact
baseline fail-closed。没有创建或接受真实 baseline/policy/阈值，也没有运行真实 Gate 或
输出 GO。

实现验收结束时，protected diff、Agent Loop/ToolRegistry diff、旧 Core suite/datasets
diff 均为空，staged paths 为 0，`uv.lock` absent。随后经单独批准创建功能提交
`c3b9936884d131c98eb71c4dfaa41ff65ae02250`，父提交为
`48144cd082b5bf886b4369bc7fb93022cd9e6913`；该提交包含 51 个 P1-C3 实现、Dataset、测试
和正式文档文件，共 8,967 行新增、19 行删除。受保护业务路径与 `docs/job-search/` 均未
进入提交；没有执行 `git push` 或 merge。

### 16.6 最终独立 review 修复

- Memory downstream Harness 现在通过 `EvalAdapterRequest` 显式接收 case 的 completion
  marker、allowed Tool sequences 与 fixture fixed Tool returns。固定策略只决定计划步骤；实际
  Tool sequence 必须由可消费的 fixed returns 形成。completion 还要求实际 sequence 非空、
  在 allowlist 中，且 terminal return marker 匹配 completion marker。
- `expected_tool_sequence` 仍只在 metric aggregation 中与 evidence 比较，不回馈给 fixed
  policy。terminal marker、allowed sequence、expected sequence、空 fixed returns 四类合法
  mutation 均会降低对应 Harness metric，但 14 个 outer case 仍保持 PASSED。
- extraction required/forbidden fact 统一改为完整规范化 fragment substring 匹配。三词重叠
  不再算 recall；人工 Gold 未改，required fact 真实降为 0/4，Gate allowlist 未降级。
- duplicate 指标文档已改为 repeated-input case 的额外写入 observational proxy；实现并未
  比较规范化 identity，因此不再把它描述为通用 deduplication rate。
- Memory downstream Dataset digest 更新为
  `4488fc5e65ef6f22ecb0f610f9b457cf966c59528e82e8c20f95992293df3a7d`，suite digest 更新为
  `46ff21a0bd9146d2db9f7d12baf8b91b074a11b94e2038dc4bd86f85ec6f6526`。

### 16.7 质量基线与下一阶段边界

P1-C3 的工程状态为 `COMPLETE`，但质量有效性为
`FAILED_BASELINE / REMEDIATION_REQUIRED`。当前确定性观测至少包括：Memory required fact
recall `0/4`、active constraint retention `0/3`，以及 711-byte 小规模输入生成 1,957-byte
compressed observation。Runtime 仍没有自动 Artifact rehydration，Live Provider effect
仍为 `LIVE_PROVIDER_NOT_EVALUATED`。

因此后续工作应先进行逐 case 根因分析、事实提取与约束保留修复、held-out Dataset 防过拟合
验证和长上下文压缩验证，再单独决定是否设计受控 Artifact 回读和 Live Provider A/B。
这些属于 P1-C4 的候选范围，需要新的设计审批；不得在 P1-C3 文档收尾中顺带实现。
