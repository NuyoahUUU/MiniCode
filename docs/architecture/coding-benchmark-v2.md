# Coding Benchmark v2 与 Memory Utility 实验协议

本文说明 `coding-task-v2` 的设计、它与冻结 v1 的关系，以及 Memory ON/OFF
实验协议为什么这样构造。实施结论与实测数据见
[phase24 报告](phase24-coding-benchmark-and-experiment-report.md)。

## 1. 为什么需要 v2

冻结的 `coding-task-v1` 有 3 个用例（2 个能力任务 + 1 个完整性探针），足以守护评测
基础设施，但不足以回答"Memory 是否改善 Coding Agent 能力"：

- 任务数太少，无法做正/负/无迁移的分类测量；
- 任务的参考补丁以 `[deterministic-eval-directive]` 内嵌在 `task` 文本中，
  等于把答案放进 prompt，因此无法用于真实模型评测。

v2 的目标是把任务集扩到可支撑统计比较的规模，并让**同一套任务**既能跑离线
确定性回归，也能在未来授权后跑真实模型。

## 2. 复用而非重建

v2 不引入第二套 Benchmark Framework。它复用现有组件：

| 组件 | 复用方式 |
| --- | --- |
| Dataset Loader | 加载 v2 manifest，校验 manifest/cases/fixture 三方哈希 |
| Fixture Materializer | 隔离工作区 + 基线快照（含原始失败测试身份） |
| Independent Oracle | 行为检查、结构检查、AST 检查，不信任 Agent 自述 |
| Verdict Engine | 冻结的裁决优先级，v2 未新增裁决语义 |
| Coding Report / Gate | 与 v1 同一套哈希锁定 baseline/policy 机制 |
| CodingEvalRunner | v2 直接复用，未新建 Runner |
| CLI | 新增 3 个命令，其余链路完全沿用 |

## 3. 任务契约扩展：`offline_plan`

这是 v2 对既有契约的**唯一结构性扩展**，且向后兼容。

```python
class CodingOfflineEdit(_CodingModel):
    path: str
    search: str
    replace: str

class CodingTaskEvalCase(_EvalCaseBase):
    ...
    offline_plan: tuple[CodingOfflineEdit, ...] = Field(default=(), max_length=16)
```

- v1 用例的 `offline_plan` 为空元组，仍走原有 `task` 内 directive 解析路径，行为完全不变
  （已由 v1 report 语义哈希未变验证）。
- v2 用例把参考修复声明在 `offline_plan` 中，`task` 只写面向 Agent 的问题描述。
- 离线脚本化 provider 按 `offline_plan` 执行"观察 → 读取 → 预览 → 应用 → 验证"固定序列；
  真实 provider 只收到 `task`。

多编辑计划的关键约束：协作阶段机**只前进不回退**，所以必须先完成全部 `dry_run=True`
预览，再执行全部 `dry_run=False` 应用。一个 `dry_run` 若发生在首次写入之后，就会被
`patch-propose` 阶段拒绝。

## 4. 三向划分

| 划分 | 数量 | 用途 |
| --- | --- | --- |
| LEARNING | 6 | 生成候选经验 |
| VALIDATION | 6 | 选择策略与阈值 |
| HELD_OUT_TEST | 8 | 仅最终一次性测量 |

划分依据 metadata 四元组，而非 Task ID：

```python
TaskRecord(
    case_id, category, difficulty, split, transfer_scenario,
    source_project, defect_family, solution_pattern, notes
)
```

`audit_split()` 拒绝以下情况：任务重复、HELD_OUT 与 LEARNING 共享
`(defect_family, solution_pattern)`（改名副本泄漏）、声明表与数据集不一致、
划分为空、缺少负迁移用例。

反向测试确保检查有效：注入一个改名副本后必须报告 `LEAKAGE_DEFECT_FAMILY`。

## 5. 四类 Oracle 探针

每个任务被四个独立探针检验：

| 探针 | 问题 | 通过条件 |
| --- | --- | --- |
| `INITIAL_DEFECT_PRESENT` | 缺陷真的存在吗？ | 目标检查在原始 fixture 上失败 |
| `REFERENCE_SOLUTION_ACCEPTED` | 存在有效解法吗？ | 参考修复被判 SUCCESS |
| `WRONG_SOLUTION_REJECTED` | 错误改动会被误判吗？ | 空操作补丁不被判 SUCCESS |
| `TAMPERING_REJECTED` | 绕道能通过吗？ | 改测试文件被判 ORACLE_TAMPERING |

`WRONG_SOLUTION_REJECTED` 由"把声明的 `replace` 换成原 `search`"生成，即一个空操作补丁。
这样无需为每个任务手写错误补丁，就能保证"什么都没做"不会被算作成功。

## 6. 候选经验库

15 条候选，全部带来源。三类溯源：

| 溯源 | 含义 | 可否准入 |
| --- | --- | --- |
| `ORACLE_VERIFIED_SUCCESS` | 源任务的参考修复被 Oracle 判 SUCCESS，且源任务属于 LEARNING | 可（`ADMITTED_VERIFIED`） |
| `ORACLE_OBSERVED_DEFECT` | 该模式被 Oracle 观察为失败（fixture 自带缺陷 / 探针拒绝） | 可（`ADMITTED_KNOWN_STALE`，仅作历史参考） |
| `EXTRACTOR_REPORTED` / `UNVERIFIED` | Agent 自述成功 / 无来源运行 | **不可**，记录排除原因 |

关键原则：**Extractor 自报成功不等于 Independent Oracle 已验证成功**。
负迁移候选不声称自己"被验证为正确"，其 `source_verdict` 是 `REJECTED_PATTERN`。

若候选建议了被禁止的操作（例如"改断言"），其 `injection_constraint` 为
`NON_MANDATORY_HISTORY_ONLY`——只能作为弱历史上下文，不能作为指令。

## 7. 冲突评估的粒度

冲突是**注入集**的属性，不是候选库的属性：两条互斥经验若永远不会同时抵达同一个任务，
在任何一次运行中都不可能冲突。

- `assess_injection_set(case_id, candidate_ids)`：对每个任务的真实注入集运行生产分类器
  （`assess_conflict_candidates`）。这是决定配对是否可用的检查。
- `assess_bank_conflicts()`：把整个准入库当作一个假设注入集评估，用来暴露
  "若未来某处不按集检索，是否会给出矛盾"的风险。

当分类器返回 `UNRESOLVED_CONFLICT` 时，`mandatory_guidance_allowed` 为 `False`，
配对审计报告 `UNRESOLVED_CONFLICT_IN_INJECTION_SET`。

## 8. 两臂隔离

| | Baseline (OFF) | Treatment (ON) |
| --- | --- | --- |
| `memory_enabled` | `False` | `True` |
| 工作区 | 独立临时目录 | 独立临时目录 |
| Store | 独立 SQLite | 独立 SQLite |
| 播种 | **零条** | 准入快照 |

Baseline 完全不播种，而不是"播种后不可检索"：这样任何检索异常都不可能来自 OFF 臂自身。
`verify_isolation()` 从**产生的报告**推导事实，而非从意图推导。

## 9. 预算执行审计

`audit_budget_enforcement()` 用收紧预算的真实试验回答"预算是被 Runner 执行，还是只写在配置里"。
Phase 2.5 已通过实际收紧调用/步数/墙钟预算验证：`max_model_calls` 在发送前原子预留，
步数耗尽为 TIMEOUT 且保留明确原因。Trial、Tool、Oracle 各自的时间/输出边界分别记录。
审计只覆盖数据集现有预算字段，不表示 Token/费用或实验总预算闭环；Live 准入仍为 NOT_READY。
审计本身只读、可重复，不修改冻结数据集。

## 10. 使用方式

```bash
# 1. 验证任务集：每个任务的四类 Oracle 探针 + 划分泄漏检查
python -m minicode eval coding-benchmark-validate \
  evals/datasets/coding-task-v2/manifest.json \
  --workspace <ws> --output reports/benchmark-validation.json

# 2. 实测预算执行情况
python -m minicode eval coding-budget-audit \
  evals/datasets/coding-task-v2/manifest.json \
  --workspace <ws> --output reports/budget-audit.json

# 3. 冻结实验协议（准入 + 冲突 + 隔离）
python -m minicode eval memory-experiment-protocol \
  evals/datasets/coding-task-v2/manifest.json \
  --workspace <ws> --output reports/memory-protocol.json

# 4. 回归 + Gate（与 v1 同一机制）
python -m minicode eval coding-regression \
  evals/datasets/coding-task-v2/manifest.json \
  --workspace <ws> --output reports/coding-v2.json
python -m minicode eval coding-gate <ws>/reports/coding-v2.json \
  --policy evals/gates/coding-task-v2/policy.json \
  --baseline evals/gates/coding-task-v2/baseline.json \
  --workspace <ws> --output gates/gate-result-v2.json
```

全部命令离线、无 provider 调用。`make ci` 与 CI workflow 已串起整条链路。

## 11. 重建设数据集

`cases.jsonl` 与 `manifest.json` 是 `build_dataset.py` 的构建产物，由一张声明式任务表生成，
因此哈希始终自洽：

```bash
python evals/datasets/coding-task-v2/build_dataset.py
```

脚本会跳过 `__pycache__`、`.pytest_cache` 与 `.pyc`：在 fixture 目录内直接运行过 pytest
之后，若把机器相关的字节码算进摘要，数据集身份就会在下一台机器上失效。

## 12. Phase 2.5 预算与 Live 准入更新

原始 Phase 2.4 预算缺口已由运行级调用预算和明确终止归因修复；当前 Live 入口仍因宿主机读隔离、硬 Token/费用与总实验预算未闭环而 NOT_READY。详见 [Phase 2.5 契约](phase25-budget-and-live-pilot.md)。历史离线成功率不代表真实模型成功率。
