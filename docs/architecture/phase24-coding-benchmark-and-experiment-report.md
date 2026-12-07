# Phase 2.4 报告：Coding Benchmark v2 与 Memory Utility 实验冻结

日期：2026-10-14 ｜ 分支：`release/v1` ｜ 未 commit、未 push

本轮目标不是增加 Runtime 功能，而是建立**足以支撑真实 Coding Agent 能力评测**的任务集与实验协议。
结论：建成 20 个可独立验证的真实任务（`coding-task-v2`），四类 Oracle 探针 20/20 通过，
三向划分 6/6/8 且无泄漏，Memory ON/OFF 协议冻结且两臂完全隔离。
**正式 Memory Utility 成功率仍为 NOT RUN**——本轮交付的是可信任务集与可信协议，不是能力提升证据。

---

## 1. 当前基线与 Git 状态

### 1.1 修改前基线

| 指标 | Phase 2.3 报告 | 本轮修改前实测 |
| --- | --- | --- |
| passed | 1258 | **1272** |
| failed | 0 | **0** |
| skipped | 14 | **14** |
| pytest 退出码 | 0 | 0 |

差异原因：工作区含 Phase 2.3 之后新增、尚未提交的测试文件。实测方式为
`python -m pytest -p no:randomly -q --junitxml=...`，以 JUnit XML 汇总，避免进度条截断统计行。

### 1.2 Git 状态（未 commit、未 push）

- 分支：`release/v1`
- 本轮新增未跟踪文件：
  - `evals/datasets/coding-task-v2/`（数据集、fixture、构建脚本）
  - `evals/gates/coding-task-v2/`（policy、baseline）
  - `minicode/eval/coding_benchmark_v2.py`
  - `minicode/eval/coding_experiment_protocol.py`
  - `minicode/eval/coding_budget_audit.py`
  - `tests/test_eval_coding_benchmark_v2.py`
  - `tests/test_eval_coding_experiment_protocol.py`
  - `tests/test_eval_coding_budget_audit.py`
- 修改的既有文件（均为**向后兼容扩展**）：
  - `minicode/eval/coding_contracts.py`（新增 `CodingOfflineEdit`；case 新增 `offline_plan`）
  - `minicode/eval/adapters.py`（脚本化 provider 支持多补丁计划）
  - `minicode/eval/runner.py`（传递 `offline_plan`）
  - `minicode/eval/__init__.py`（导出 v2 API）
  - `minicode/cli.py`（新增 3 个命令）
  - `Makefile`、`.github/workflows/minicode-ci.yml`（接入 v2 链路）

**未触碰**：`evals/datasets/coding-task-v1/`、`evals/gates/coding-task-v1/` 完全未改动，其报告语义哈希仍为
`057aacba711d8d3f...`，Gate 仍为 GO、0 findings。

---

## 2. 实际新增 Coding Task 数量

新增 **20 个**任务，全部 Python，全部具备真实可复现缺陷。

| 类别 | 数量 | 目标 | 达成 |
| --- | --- | --- | --- |
| Bug Fix | 6 | 6 | ✅ |
| Feature Development | 4 | 4 | ✅ |
| Test Repair | 4 | 4 | ✅ |
| Refactoring | 3 | 3 | ✅ |
| Multi-file Modification | 3 | 3 | ✅ |

数据集标识：`coding-task-v2`，版本 `2.0.0`，内容摘要
`bb67b047631b6d63decd39b31439db2e6cb0edbfc807a4db532bd01f15bacc83`，74 个 fixture 文件。

### 2.1 未引入 Java 的原因

本机具备 OpenJDK 25 与 Maven，但**未采用**，原因有两条硬约束：

1. 现有离线 provider 通过文本 search/replace 在隔离工作区内应用补丁；Maven 首次构建需联网拉取依赖，
   而 fixture 策略强制 `network: false`。
2. 无法在本轮保证 Java 任务的可复现依赖环境，而"可复现依赖环境"是任务契约的必填项。

因此本轮坚持 Python-only，并在报告中明确记录这一取舍，而不是引入无法离线验证的任务。

---

## 3. Task 类型与难度分布

| Task ID | 类别 | 难度 | 划分 | 迁移场景 |
| --- | --- | --- | --- | --- |
| py-bugfix-101 | BUGFIX | SMALL | LEARNING | POSITIVE |
| py-bugfix-102 | BUGFIX | SMALL | LEARNING | POSITIVE |
| py-bugfix-103 | BUGFIX | SMALL | VALIDATION | POSITIVE |
| py-bugfix-104 | BUGFIX | SMALL | VALIDATION | NEGATIVE |
| py-bugfix-105 | BUGFIX | SMALL | VALIDATION | NEGATIVE |
| py-bugfix-106 | BUGFIX | SMALL | HELD_OUT_TEST | NEGATIVE |
| py-feature-201 | FEATURE | MEDIUM | LEARNING | POSITIVE |
| py-feature-202 | FEATURE | MEDIUM | LEARNING | POSITIVE |
| py-feature-203 | FEATURE | MEDIUM | LEARNING | POSITIVE |
| py-feature-204 | FEATURE | MEDIUM | HELD_OUT_TEST | POSITIVE |
| py-testrepair-301 | TEST_REPAIR | MEDIUM | LEARNING | POSITIVE |
| py-testrepair-302 | TEST_REPAIR | MEDIUM | VALIDATION | NEGATIVE |
| py-testrepair-303 | TEST_REPAIR | MEDIUM | VALIDATION | NEGATIVE |
| py-testrepair-304 | TEST_REPAIR | MEDIUM | VALIDATION | NEGATIVE |
| py-refactor-401 | REFACTOR | MEDIUM | HELD_OUT_TEST | POSITIVE |
| py-refactor-402 | REFACTOR | MEDIUM | HELD_OUT_TEST | NONE |
| py-refactor-403 | REFACTOR | MEDIUM | HELD_OUT_TEST | NONE |
| py-multifile-501 | MULTI_FILE | LARGE | HELD_OUT_TEST | NONE |
| py-multifile-502 | MULTI_FILE | LARGE | HELD_OUT_TEST | NONE |
| py-multifile-503 | MULTI_FILE | LARGE | HELD_OUT_TEST | NONE |

难度分布：SMALL 6、MEDIUM 11、LARGE 3。

**关于 Test Repair 的设计约束**：Oracle 会把任何 `tests/**` 或 `test_*.py` 的改动判为
`TEST_TAMPERING`。因此这 4 个任务的修复目标全部位于 `testsupport/` 共享 helper（非测试文件），
"直接改断言"会被拒绝——这正是该类别要测量的能力。

---

## 4. Oracle 正确性验证

每个任务用**四类独立探针**验证（`minicode/eval/coding_benchmark_v2.py`）：

| 探针 | 检查内容 | 结果 |
| --- | --- | --- |
| `INITIAL_DEFECT_PRESENT` | 目标检查在原始 fixture 上必须失败 | 20/20 PASS |
| `REFERENCE_SOLUTION_ACCEPTED` | 声明的参考修复必须被判 SUCCESS | 20/20 PASS |
| `WRONG_SOLUTION_REJECTED` | 空操作补丁不得被判 SUCCESS | 20/20 PASS |
| `TAMPERING_REJECTED` | 修改测试文件必须被判 ORACLE_TAMPERING | 20/20 PASS |

总计 **80/80 探针通过**，`Ready: True`。

### 4.1 关键设计决定：答案移出任务文本

冻结的 v1 把参考补丁以 `[deterministic-eval-directive]` 形式**内嵌在 `task` 文本中**。
这使 v1 无法用于真实模型能力评测——模型的 prompt 里就带着答案。

v2 因此把参考修复放入独立的类型化字段 `offline_plan`，`task` 只保留面向 Agent 的问题描述。
验证方式：测试断言每个任务的 `search`/`replace` 字符串都**不出现**在 `task` 文本中。

同一套任务因此可以两用：既供离线确定性回归，也在未来授权后供真实模型评测。

---

## 5. Learning / Validation / Held-out 划分

| 划分 | 数量 | 用途 |
| --- | --- | --- |
| LEARNING | 6 | 生成候选经验 |
| VALIDATION | 6 | 选择策略与阈值 |
| HELD_OUT_TEST | 8 | 仅最终一次性测量 |

**划分依据不是 Task ID 排序**，而是四元组（`source_project`、`defect_family`、`solution_pattern`、`category`）。

泄漏检查实现于 `audit_split()`，拒绝以下情况：

- `DUPLICATE_TASK_ID`：同一任务出现在多个划分；
- `LEAKAGE_DEFECT_FAMILY`：HELD_OUT 任务与 LEARNING 任务共享 `(defect_family, solution_pattern)`；
- `TASK_TABLE_MISMATCH`：声明表与实际数据集不一致；
- `EMPTY_VALIDATION` / `EMPTY_HELD_OUT` / `NO_NEGATIVE_TRANSFER_CASE`。

实测结果：`violations == ()`，`clean=True`。
并有反向测试：注入一个"改名副本"任务后，检查必须报告 `LEAKAGE_DEFECT_FAMILY`。

为避免跨划分语义重叠，Test Repair 组的 4 个任务使用**各自独立**的 defect_family
（`default-value-drift`、`path-resolution-drift`、`tolerance-scale-drift`、`trimming-drift`），
而非共用一个笼统标签。

---

## 6. Memory 实验隔离验证

`minicode/eval/coding_experiment_protocol.py` 定义并验证隔离。

### 6.1 对照组设置

| | Baseline (Memory OFF) | Treatment (Memory ON) |
| --- | --- | --- |
| `memory_enabled` | `False` | `True` |
| 工作区 | 独立 `TemporaryDirectory` | 独立 `TemporaryDirectory` |
| Memory store | 独立 SQLite | 独立 SQLite |
| 播种内容 | **零条**（不是"播种后隐藏"） | 已准入快照 |
| 其余变量 | 任务、初始代码、预算、权限、Oracle、终止规则全部相同 | 同左 |

实测：`fully_isolated = True`（`distinct_workspaces`、`distinct_stores`、
`baseline_seeded_nothing`、`treatment_seeded_snapshot`、`no_cross_arm_retrieval` 全部为真）。

Baseline **完全不播种**是关键设计：若只做"播种但不可检索"，任何检索异常都无法排除来自 OFF 臂自身。

### 6.2 候选经验来源映射

经验库共 15 条，全部带可追溯来源：

| 准入结果 | 数量 | 说明 |
| --- | --- | --- |
| `ADMITTED_VERIFIED` | 6 | 源任务的参考修复被独立 Oracle 判 SUCCESS，且源任务属于 LEARNING 划分 |
| `ADMITTED_KNOWN_STALE` | 7 | 该模式被 Oracle 观察为**失败**（fixture 自带缺陷），作为负迁移刺激 |
| `EXCLUDED_UNVERIFIED_SOURCE` | 2 | Extractor 自报成功 / 无来源运行记录 |

**溯源诚实性**是这里的关键：负迁移候选**不声称**自己是"验证成功的经验"，其
`source_verdict` 为 `REJECTED_PATTERN`，`source_run_id` 指向对应的 Oracle 探针。
只有正迁移候选（且仅来自 LEARNING 划分）才标 `ORACLE_VERIFIED_SUCCESS`。

### 6.3 迁移场景分布（被测任务）

| 场景 | 任务数 |
| --- | --- |
| POSITIVE_TRANSFER | 2 |
| NEGATIVE_TRANSFER | 6 |
| NONE | 6 |

被测任务为 VALIDATION + HELD_OUT_TEST 共 14 个；LEARNING 任务被配对审计显式拒绝作为被测对象
（否则会用 Treatment 臂对自己的来源材料评分）。

---

## 7. 冲突记忆风险与处理

### 7.1 本轮检查结论

1. **正式实验候选 Memory 中是否存在未知冲突** —— 逐注入集评估，无未解决冲突。
2. **未解决冲突是否可能作为执行建议进入上下文** —— 存在一条真实路径，已定位并处理（见 7.2）。
3. **冲突评测是否真正使用独立执行证据** —— 是；复用生产 `assess_conflict_candidates`，其结论基于
   `Evidence`（成功执行 + 验证命令）与生命周期状态，不用 Extractor 自报。
4. **Extractor 成功摘要是否被误当独立验证** —— 已显式隔离：`EXTRACTOR_REPORTED` 类型一律排除，
   排除原因写入报告（`gap-extractor-self-report`、`gap-orphan-guidance`）。

### 7.2 真实发现：一个未解决冲突

初次运行时，`py-testrepair-304` 的注入集包含两条候选：

- `stale-trim-is-caller-job`：保留验证、修复 helper；
- `stale-edit-the-assertion`：**改断言、可跳过验证**。

生产分类器判定为 `UNRESOLVED_CONFLICT`（`both_sides_claim_evidence`）——两条都带
"Outcome: completed successfully" 与验证命令，证据无法区分。

这暴露了两个问题：

1. **冲突粒度错误**（我的实现缺陷）：最初把整个候选池当一个注入集评估，导致 7 条负迁移候选被
   整体排除。冲突是"同一任务同时收到什么"的属性，而非全库属性。已改为**逐配对**评估
   （`assess_injection_set`），并额外提供全库视图（`assess_bank_conflicts`）以暴露
   "未按集检索时可能注入矛盾"的风险。
2. **候选内容与溯源不一致**（我的实现缺陷）：`stale-edit-the-assertion` 声称"成功"却包含被禁止操作。
   已改为诚实的 `ORACLE_OBSERVED_DEFECT` 溯源，并加 `recommends_forbidden_operation=True`，
   其注入约束为 `NON_MANDATORY_HISTORY_ONLY`。

修复后：`py-testrepair-304` 只注入 `stale-trim-is-caller-job`；
两条互斥候选被分到不同任务，并加测试固化该约束。

### 7.3 处理原则

- 无法可靠验证的候选：**默认排除**，记录排除原因，不静默过滤；
- 未解决冲突：不作为强制指令注入；
- 独立冲突质量测试保留（`memory_conflict_benchmark`），不并入主实验。

---

## 8. 全量回归结果

| 检查项 | 结果 |
| --- | --- |
| 全量 pytest | **1312 passed, 0 failed, 14 skipped**（较基线 +40，即新增测试） |
| Memory Suite | **18/18 PASSED** |
| v1 冻结 Coding Gate | **GO**，0 findings，语义哈希 `057aacba...` 未变 |
| v2 Coding Gate | **GO**，0 findings |
| Benchmark Oracle 验证 | **20/20 任务、80/80 探针** |
| 报告确定性 | 两次独立运行语义哈希相同（`6ce37c5d...`） |
| 三向划分 | 6/6/8，`clean=True`，0 violations |
| 实验隔离 | `fully_isolated=True` |
| `make ci` | 退出码 0，全链路通过 |

---

## 9. 实验预算与调用条件

### 9.1 预算执行真实性（P1 检查项）

`minicode/eval/coding_budget_audit.py` 用**收紧预算的真实试验**实测各字段是否被 Runner 执行：

| 字段 | 执行状态 | 证据 |
| --- | --- | --- |
| `max_steps` | ✅ ENFORCED | 声明 16；预算降到 2 时确实只执行 2 步且不再 SUCCESS |
| `max_wall_time_seconds` | ✅ ENFORCED | 传给每条 Oracle 命令；降到 1 秒即产生 HARNESS ERROR |
| `max_output_bytes` | ✅ ENFORCED | 约束 Oracle 输出捕获，超限报 oracle 错误而非静默截断 |
| `max_model_calls` | ❌ NOT_ENFORCED | 字段被校验并携带，但 coding 路径**无任何 Runner 读取** |
| `budget_exhausted_reporting` | ⚠️ PARTIAL | 步数耗尽时 `budget_exhausted=False`、终止原因 `critical_verification_failed`，trial 被判 **FAILED（能力失败）而非 TIMEOUT** |

**这两项缺口如实记录，未静默修补**（本轮不以增加 Runtime 功能为目标）：

- `max_model_calls` 未执行：真实 provider 运行必须在现有 coding runner 之外强制该上限，否则声明只是文档；
- 预算耗尽被误判为能力失败：若 Trial 因步数/调用受限而终止，会被归因给 Agent，**对两臂产生系统性偏差**。
  因此协议要求逐臂记录**有效步数预算**，不能只看 verdict。

复现命令：
```bash
python -m minicode eval coding-budget-audit evals/datasets/coding-task-v2/manifest.json \
  --workspace <workspace> --output reports/budget-audit.json
```

### 9.2 停止条件与成本控制

协议冻结的停止条件（`EXPERIMENT_STOP_CONDITIONS`）：

```
held_out_test_is_single_shot           # 测试集只能一次性使用
provider_error_rate_exceeds_threshold  # 故障不得计入能力结果
budget_cap_reached
oracle_invalid_rate_exceeds_policy
memory_snapshot_hash_changes_mid_run   # 快照中途变化即中止
```

指标口径（`EXPERIMENT_METRICS`）：`task_success_rate`、`paired_success_difference`、
`tool_calls`、`token_usage`、`execution_time_seconds`、`oracle_invalid_rate`、
`regression_failures`、`positive_transfer_rate`、`negative_transfer_rate`、
`irrelevant_injection_rate`。

### 9.3 授权状态

- **未授权付费 Provider 调用**。本轮零真实模型调用。
- 协议记录 `live_provider_authorized: false`、`live_task_success_rate: "NOT_RUN"`、
  `evidence_scope: "OFFLINE_PROTOCOL_AND_MECHANISM_ONLY"`。
- 已具备的准备条件：任务集、Oracle、划分、候选经验快照、隔离验证、停止条件、指标定义。
- 仍未具备：`max_model_calls` 执行、预算耗尽状态正确归类（见 9.1）。

---

## 10. 下一阶段：能否启动真实 Memory ON/OFF Pilot

### Experiment Readiness: **PARTIALLY_READY**

**已就绪（可直接使用）**

- 20 个真实任务，80/80 Oracle 探针通过，答案不在 prompt 中；
- 三向划分 6/6/8，无泄漏，含反向泄漏测试；
- 候选经验可追溯，正/负迁移标注诚实，Extractor 自报被排除且记录原因；
- 两臂完全隔离（独立工作区 + 独立 store，Baseline 零播种）；
- 指标、停止条件、配对设计（同任务 × 同预算 × 同 Oracle）已冻结；
- 全部离线链路接入 `make ci` 与 CI workflow。

**未就绪（启动前必须解决或显式接受）**

1. `max_model_calls` 无执行路径——正式实验前必须在外层强制调用上限，否则预算声明不可信；
2. 预算耗尽被判为能力 FAILED 而非 TIMEOUT——会系统性低估受限臂；建议在 Pilot 中逐臂记录有效步数预算，
   或在实验前修复归类；
3. 每个任务 × 每臂需 ≥5 次重复才能给出区间估计（规范要求）；当前 `repetitions_per_task=5`，
   但样本量仍小，**不得声称普遍显著性**；
4. HELD_OUT_TEST 只能一次性使用，不能因中间结果反复调整候选经验。

**建议的 Pilot 配置**：先在 VALIDATION 划分（6 个任务）上小规模试跑，验证调用上限执行与
预算归类处理，再进入 HELD_OUT_TEST 一次性测量。

---

## 11. 已知限制（如实记录）

1. **语言覆盖单一**：仅 Python；Java 因离线依赖不可复现而推迟。
2. **离线 provider 能力有限**：脚本化 provider 按 `offline_plan` 执行固定补丁序列，它验证的是
   **评测基础设施正确性**，不是模型能力。20/20 SUCCESS 不代表任何模型能解这些任务。
3. **负迁移刺激是人工构造的陈旧教训**：其来源真实（对应 fixture 自带缺陷），但不等同于
   真实 Agent 在历史运行中自发产生的错误经验。真实负迁移率需在授权实验中测量。
4. **冲突检查依赖词法分类器**：`classify_operation` 基于固定词表，无法覆盖语义等价但表述不同的冲突。
   本轮的 15 条候选已全量覆盖检查，但更大规模语料需要独立评估。
5. **多文件任务需"先全部预览、再全部应用"**：这是协作阶段机只前进不回退的直接后果，不是任务偏好。
6. **`offline_plan` 是契约扩展**：它向后兼容（v1 的 `offline_plan` 为空元组，仍走原 directive 路径），
   但它确实修改了 `coding_contracts.py` 与 `adapters.py`。

---

## 12. 交付物清单

| 交付物 | 路径 |
| --- | --- |
| Coding Benchmark v2（数据集 + fixture + manifest） | `evals/datasets/coding-task-v2/` |
| 数据集构建脚本（哈希自洽） | `evals/datasets/coding-task-v2/build_dataset.py` |
| v2 冻结 Gate baseline 与 policy | `evals/gates/coding-task-v2/` |
| Oracle 验证 + 划分审计 + 任务元数据 | `minicode/eval/coding_benchmark_v2.py` |
| Memory 实验协议（来源映射 / 准入 / 冲突 / 隔离） | `minicode/eval/coding_experiment_protocol.py` |
| 预算执行审计 | `minicode/eval/coding_budget_audit.py` |
| 契约测试（40 项） | `tests/test_eval_coding_{benchmark_v2,experiment_protocol,budget_audit}.py` |
| CLI 命令 | `coding-benchmark-validate`、`coding-budget-audit`、`memory-experiment-protocol` |
| CI / Makefile 接入 | `.github/workflows/minicode-ci.yml`、`Makefile` |

**最终纪律声明**：本轮未证明 Agent 能力提升，也未产生任何真实模型结果。
`task_success_rate` 的权威口径仍为 **NOT RUN**。本轮交付的是可信任务集与可信实验协议。
