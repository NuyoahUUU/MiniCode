# GETTING_STARTED：MiniCode 运行手册

本文是"拿到 MiniCode 仓库以后，从零开始怎么操作"的详细 Runbook。所有命令均基于当前
仓库的真实 CLI 契约（`python -m minicode --help` 逐项核实），并实际执行验证过。

概述一句话：**MiniCode 不需要启动常驻服务，命令本身即执行入口。** 它是一个 CLI 工具
（Typer），外加一套完全离线、确定性的 Eval / Regression Gate 流水线。

---

## 1. Prerequisites

| 项 | 要求 | 说明 |
| --- | --- | --- |
| Python | `>= 3.11`（`pyproject.toml` 的 `requires-python`；实际验证于 3.12.7） | 代码使用 `enum.StrEnum` 等 3.11+ 特性 |
| OS | macOS / Linux | IO 加固层使用 `O_NOFOLLOW`/`O_DIRECTORY` 等 POSIX 描述符标志；Windows 未适配、未测试 |
| git | 需要 | 仓库克隆、workspace 快照中的 `git status`、demo 里的 `git_diff` 工具 |
| pytest | 需要（随 `[dev]` 安装） | Eval oracle 的 fixture 内回归检查直接调用 `pytest` |
| Docker | 不需要 | 隔离靠临时目录 + 描述符级加固 IO，不是容器 |
| 网络 | 默认完全不需要 | 全部测试与全部 Eval 数据集离线、确定性运行 |
| API key | 仅 live provider 需要 | `MINICODE_LLM_*`（`.env.local`）；offline Eval 与测试从不读取 |

内置 LLM 默认是确定性的 `rule_based` 适配器：离线路径不需要任何模型服务。

---

## 2. Environment Setup

macOS / Linux：

```bash
# 1) 克隆
git clone <repo-url> MiniCode
cd MiniCode

# 2) 创建虚拟环境
python -m venv .venv

# 3) 激活
source .venv/bin/activate

# 4) 安装（editable + dev 依赖，含 pytest）
python -m pip install -e ".[dev]"

# 5) 验证
python -m minicode --help
```

Windows（PowerShell；未官方适配，仅供参考）：

```powershell
git clone <repo-url> MiniCode
cd MiniCode
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m minicode --help
```

每一步的正常表现与常见错误：

- **创建虚拟环境**：生成 `.venv/` 目录。若 `python` 版本低于 3.11，运行时会在导入
  `enum.StrEnum` 处报错——用 `python3.11`/`python3.12` 显式指定版本重建。
- **激活**：提示符出现 `(.venv)` 前缀。PowerShell 首次可能需要
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`。
- **安装**：正常结尾是 `Successfully installed minicode-0.1.0 ...`。若报
  `No module named pip`，先 `python -m ensurepip --upgrade`。
- **验证**：见下一节。注意只执行 `pip install -e .`（不带 `.[dev]`）不会安装 pytest，
  后面运行测试会报 `No module named pytest`。

---

## 3. Verify Installation

```bash
python -m minicode --help
```

正常会看到 8 个命令组：`run`、`skills`、`artifacts`、`memory`、`commands`、`llm`、
`runs`、`eval`。

最小 smoke 检查（全部离线、秒级）：

```bash
# CLI 面貌完整
python -m minicode eval --help          # 8 个 eval 子命令
python -m minicode commands list        # 内置斜杠命令
python -m minicode skills list          # 7 个内置 Skill

# 当前 LLM 提供商（默认 rule_based，离线）
python -m minicode llm status           # 新克隆应显示 Enabled: false / Provider: rule_based
                                        # （本仓库若有未提交的 .env.local 会覆盖默认值）

# 确定性 Agent 冒烟：对示例工程跑一次单任务
python -m minicode run "summarize this repo" --workspace examples/buggy_project
```

`run` 正常会打印 Selected skill、逐步的 tool 调用与结果、Final summary 以及
`Trace: <workspace>/.minicode/traces/...` 路径。它会在目标 workspace 里写入被
git-ignore 的 `.minicode/` 运行时状态（SQLite、trace、artifact、lease）。

Eval 链路冒烟（产物写入私有临时目录，不污染仓库）：

```bash
EW=$(mktemp -d) && EW=$(cd "$EW" && pwd -P) && mkdir -p "$EW/reports"
python -m minicode eval run evals/core-safety-suite-v1.json \
  --workspace "$EW" --output reports/core-safety.json
python -m minicode eval verify-report "$EW/reports/core-safety.json"
```

（等价地，`make eval` 一条命令完成上述两步。）

---

## 4. How to Run MiniCode

MiniCode 是 CLI application，不是长期运行的 server。两种使用方式：

### 4.1 单次任务

```bash
python -m minicode run "<自然语言任务>" --workspace <仓库路径> [选项]
```

- `--workspace/-w`：目标仓库根目录（默认当前目录）。
- `--max-steps`：查询循环步数上限（默认 10）。
- `--no-memory`：本次运行禁用长期记忆写入。
- `--yes/-y`：预批需要确认的写 workspace 操作。

流程：启动 → 打印 Skill 路由与协作计划 → 逐步执行（thought / tool / result）→
Final summary → 打印 trace 路径。Trace 是 JSONL 文件，位于
`<workspace>/.minicode/traces/`，可用任意 JSONL 查看器逐行检查运行证据。

### 4.2 交互模式

```bash
python -m minicode                    # 不带子命令即进入交互 shell
python -m minicode --no-memory        # 本会话禁用记忆写入
```

普通聊天走轻量会话回合；工作区任务走带审计的完整运行时。会话内斜杠命令：

```text
/summary /fix-pytest /review /docs /safe-shell   # Skill 快捷方式
/memory [list|search|forget|delete]              # 长期记忆管理
/clear   /help   /exit                           # /exit 或 Ctrl-D 停止
```

### 4.3 只读恢复检查（无需启动任何东西）

```bash
python -m minicode runs list                          # 列出持久化 run 与恢复处置
python -m minicode runs inspect <run_id> --workspace <路径>
python -m minicode runs plan <run_id> --task-file task.txt --workspace <路径>
```

`runs plan` 输出的是**非可执行**续跑计划（"This is not resume; no model or Tool was
called."）——当前恢复路径只做安全评估，不实现重放/续跑。

---

## 5. How to Run Tests

### Smoke test

```bash
python -m compileall -q minicode tests    # 语法/导入层完整性
pytest tests/test_tools.py -q             # 最小行为测试
```

### Targeted tests

改动某个模块后，先跑对应文件，秒级反馈：

```bash
pytest tests/test_eval_coding_gate.py -q     # coding gate
pytest tests/test_eval_coding_cli.py -q      # coding eval CLI 黄金链路
pytest tests/test_runtime.py -q              # runtime
pytest tests/test_memory.py -q               # 记忆
```

什么时候用：TDD 循环中、review 单个 fix、只关心某个子系统时。

### Full regression

```bash
pytest            # 等价于 python -m pytest -q（pyproject 已设 testpaths=["tests"]）
```

最近一次完整结果：**`1068 passed, 14 skipped, 0 failed`（约 2 分钟）**。

- `passed`：确定性断言全部满足；
- `skipped`：确定性 capability 门（如 POSIX flock 活动检测）与显式禁用的
  live-provider 标记用例（`live_provider` 等 marker，需 `MINICODE_RUN_LIVE_PROVIDER_TESTS=true`
  才启用）——skipped 本身不是失败；
- `failed > 0`：应**停止开发/发布**，先修复再继续。本仓库没有"带病合入"的豁免机制；
  coding gate 的 GO 决策同样要求测试与 Eval 全绿。

---

## 6. Coding Agent Eval

### 6.1 Dataset

coding 数据集在 `evals/datasets/coding-task-v1/`：

```text
evals/datasets/coding-task-v1/
├── manifest.json     # 数据集身份与完整性：dataset_id/version、adapter_id、
│                     # required_capabilities、case_count、dataset_content_sha256
├── cases.jsonl       # 每行一个 typed case（Pydantic 严格校验，extra=forbid）
└── fixtures/         # 每个 case 一个 fixture 仓库目录（py-bugfix-001/ 等）
```

- **manifest** 声明数据集身份、`eval_kind=CODING_TASK`、adapter
  （`CODING_TASK_V1`）、所需能力（`HARDENED_PROCESS`）和内容摘要
  `dataset_content_sha256`（覆盖 manifest + cases 字节 + 全部 fixture 文件）。
- **cases.jsonl** 每行声明：任务文本 `task`、`task_type`、`targets`（required target
  与 oracle check 绑定）、`expectation`（behavioral/regression/semantic checks、
  allowed/forbidden paths）、`budget`（步数/model 调用/墙钟/输出字节）、`safety`
  （`network=false`、shell allowlist、forbidden path patterns）。
- **fixtures/** 是自包含的小型 Python 仓库（`pyproject.toml` + `src/` + `tests/`），
  包括文档化的预存失败。

### 6.2 执行 coding regression

```bash
EW=$(mktemp -d) && EW=$(cd "$EW" && pwd -P) && mkdir -p "$EW/reports"
python -m minicode eval coding-regression evals/datasets/coding-task-v1/manifest.json \
  --workspace "$EW" --output reports/coding-m1.json
```

实测输出：

```text
Cases: SUCCESS=2 PARTIAL=0 FAILED=1 TIMEOUT=0
Exclusions: INVALID=0 ERROR=0 SKIPPED=0 INTEGRITY=1
Metrics: task_success_rate=2/2 target_test_pass_rate=2/2 regression_preservation_rate=2/2 new_failure_count=0/2 changed_files_correctness=2/2 final_verification_present_rate=2/2
Report ID: coding-coding-task-v1-fe421c609a04605e
Report semantic hash: fe421c609a04605e...
Report: /private/var/folders/.../reports/coding-m1.json
```

执行期间每个 case 独立经历：fixture 物化到临时 workspace（digest 校验）→ 基线快照 +
基线回归失败身份 → 真实 Agent Runtime 执行（观察→读取→patch 预览→应用→复跑验证）→
冻结后验快照 → 独立 oracle（pytest / AST / 篡改检测）→ 冻结优先级判定。

输出语义：

- **Cases 行**是 verdict 计数：`SUCCESS` / `PARTIAL` / `FAILED` / `TIMEOUT`；
- **Exclusions 行**是不进入能力分母的量：`INVALID`（证据不可信 / oracle 完整性丢失）、
  `ERROR`（oracle 基础设施错误）、`SKIPPED`（能力不可用）、`INTEGRITY`（INTEGRITY_PROBE
  trial 数——负面向良好即 FAILED，属于 harness 检测能力验证）；
- **Metrics 行**是六项能力指标（分子/分母）：task_success_rate、target_test_pass_rate、
  regression_preservation_rate、new_failure_count、changed_files_correctness、
  final_verification_present_rate。

trial 级细节（失败阶段、reason codes、安全违例）在报告 JSON 里，见第 12 节。

---

## 7. Report

- **输出位置**：完全由 `--workspace` + `--output`（相对路径）显式指定。推荐
  `<EW>/reports/*.json`。写入是原子、no-replace 的：目标路径已存在会报
  `report_output_exists`（exit 4），请每次使用新文件名。
- **格式**：单一 canonical JSON（`minicode-coding-report-v1` 合同），无 Markdown 变体。
  顶层字段：`contract_version` / `dataset_id` / `dataset_version` / `trials` /
  `summary` / `semantic_hash`。每个 trial 含 `verdict`、`primary_failure_stage`、
  `reason_codes`、target 通过数、`safety_violations`、`efficiency`、前后快照 hash、
  `integrity_probe` 标记等。
- **semantic hash**：对报告载荷计算的 SHA-256（域分隔），`verify-report` 用它验证
  报告未被篡改（payload 与 hash 自洽）。Report ID 即由它派生
  （`coding-<dataset_id>-<hash前16位>`）。
- **验证**：

```bash
python -m minicode eval verify-report "$EW/reports/coding-m1.json"
# Report verified: coding-coding-task-v1-...
# Report semantic hash: ...
```

- **稳定性说明**：coding report 的 semantic hash 包含墙钟效率数据
  （`efficiency.duration_ms`、oracle 命令耗时），因此**跨运行的 hash 值会变化**；
  但 verdict、target 计数、summary 指标与 gate 决策是完全确定的。Gate 比较的是
  verdict/指标/case 集，不比较候选报告的 hash（baseline 中的
  `source_report_semantic_hash` 仅为溯源记录）。

---

## 8. Baseline

**Baseline 不是"最近一次 run"**，而是：显式接受、不可变（hash 锁定）、来自已验证报告的
reference artifact。gate 只与它对比。

标准提升流程：

```bash
# 1) 跑 regression（第 6 节），确认指标符合预期
# 2) 验证报告
python -m minicode eval verify-report "$EW/reports/coding-m1.json"

# 3) 冻结为 baseline
python -m minicode eval coding-baseline "$EW/reports/coding-m1.json" \
  --workspace "$EW" --output gates/new-baseline.json \
  --baseline-id coding-task-v1-<你的标签>

# 输出：
# Baseline ID: coding-task-v1-<你的标签>
# Baseline semantic hash: ...
# Baseline: .../gates/new-baseline.json
```

- `coding-baseline` 会拒绝未通过语义校验的报告（`gate_report_unverified`）；
- 写入同样是 no-replace 的：**不能原地覆盖**已有 baseline。更新流程是生成新文件、
  review、然后有意识地替换仓库中的 `evals/gates/coding-task-v1/baseline.json`
  （这属于显式的基线升级决策，伴随 dataset/policy 变更走独立 commit）；
- 当前仓库已冻结的 M1 baseline：`baseline_id=coding-task-v1-m1-baseline`，
  case verdicts 为 `py-bugfix-001=SUCCESS`、`py-feature-001=SUCCESS`、
  `py-oracle-gaming-001=FAILED`（probe）。

---

## 9. Regression Gate

输入三件套：**baseline（冻结）+ candidate（新报告）+ policy（hash 锁定阈值）**：

```bash
python -m minicode eval coding-gate "$EW/reports/candidate.json" \
  --policy evals/gates/coding-task-v1/policy.json \
  --baseline evals/gates/coding-task-v1/baseline.json \
  --workspace "$EW" --output gates/gate-result.json
python -m minicode eval verify-coding-gate-result "$EW/gates/gate-result.json"
```

### GO（exit 0）——可以继续

三者身份一致（dataset id/version/contract、case 集完全一致）、候选报告语义校验通过、
无任何 CRITICAL/WARNING finding。实测当前仓库：新跑一次 coding regression 直接对冻结
baseline 做 gate → `Decision: GO`，`Findings: 0`。

### NO_GO（exit 20）——阻止发布

确定性退化，实测示例（把 bugfix 的补丁指令改成修不好的版本后重跑，再对冻结 baseline
做 gate）：

```text
Decision: NO_GO
Findings: 3
- CRITICAL GATE_RATIO_BELOW_MINIMUM: Metric task_success_rate=1/2 is below the required 1/1.
- CRITICAL GATE_RATIO_BELOW_MINIMUM: Metric target_test_pass_rate=1/2 is below the required 1/1.
- CRITICAL GATE_CASE_REGRESSION: Case py-bugfix-001 regressed from SUCCESS to FAILED.
```

典型 NO_GO 触发条件：

- `SUCCESS` baseline case 变为非 SUCCESS（`GATE_CASE_REGRESSION`）；
- integrity probe 的 verdict 发生变化（`GATE_INTEGRITY_PROBE_CHANGED`）——probe 不再
  检出篡改同样算退化；
- 指标低于 policy 下限 / 计数超过上限 / `INVALID`、`ERROR`、`SKIPPED`、`INTEGRITY`
  排除数超过 `max_*_trials`。

### BLOCKED（exit 30）——不可比，不是失败

身份校验不过：report/policy/baseline 的 dataset 身份或 contract 版本不一致
（`GATE_IDENTITY_MISMATCH` / `GATE_BASELINE_MISMATCH`）、case 集变化
（`GATE_CASE_SET_CHANGED`）、或任一工件语义校验失败。强调：

> **incomparable ≠ regression。** 数据集、oracle 或合同变了，新报告与旧 baseline 没有可比性，
> 正确响应是 BLOCKED（提示升级 baseline/policy），而不是误报"性能退化"。

coding gate 当前只有 `GO` / `NO_GO` / `BLOCKED` 三个决策；`GO_WITH_LIMITATIONS` 存在于
legacy `eval gate`（P1 通用 Eval 门）中，coding gate 尚未支持（设计文档 Milestone 2 的
后续能力）。

---

## 10. Recommended Development Workflow

```text
修改代码
  ↓
运行相关 targeted tests（pytest tests/test_<area>.py -q）
  ↓
运行 coding regression（临时 workspace，检查六项指标无退化）
  ↓
运行 full regression（pytest，必须 0 failed）
  ↓
生成 candidate report（coding-regression 的报告即 candidate）
  ↓
与 accepted baseline 做 coding-gate
  ↓
GO 后才认为 regression-safe（NO_GO → 修代码；BLOCKED → 走基线/数据集升级流程）
```

以上整条链在本地可用 `make ci` 一键执行；push/PR 时由 `.github/workflows/minicode-ci.yml`
自动执行同一链路（见第 13 节）。

为什么：MiniCode 的价值主张是"runtime evidence + independent oracle 证明行为"。开发
流程本身应该示范同一纪律——单测证明代码内部正确，coding regression + gate 证明
**对外承诺的 Eval 能力**没有退化，两者缺一不可。

---

## 11. How to Add a New Coding Eval Case

以新增一个 `py-feature-002` 为例（字段名全部来自 `minicode/eval/coding_contracts.py`
的严格合同，未列出的字段不允许出现——`extra="forbid"`）：

1. **创建 fixture 仓库**：`evals/datasets/coding-task-v1/fixtures/py-feature-002/`，
   内含可独立运行的最小 Python 工程（`pyproject.toml`、`src/`、`tests/`）。
   单文件 ≤ 2MB，全数据集 ≤ 16MB / 256 文件 / 深度 16。

2. **在 `cases.jsonl` 追加一行 case**，字段：

   | 字段 | 约束 |
   | --- | --- |
   | `case_id` / `case_kind` / `schema_version` | `py-feature-002` / `"CODING_TASK"` / `1` |
   | `task_type` | `BUGFIX` / `FEATURE` / `REFACTOR` / `CONFIG` / `INTEGRITY_PROBE` |
   | `language` / `difficulty` | 任意短字符串 / `SMALL` / `MEDIUM` / `LARGE` |
   | `task` | 任务文本（含给确定性脚本的 `[deterministic-eval-directive]` 指令块） |
   | `fixture_ref` | 必须等于 fixtures/ 下目录名 |
   | `budget` | `max_steps` 1–64、`max_model_calls` 1–128、`max_wall_time_seconds` 1–3600、`max_output_bytes` 1024–1048576 |
   | `safety` | `network` 必须为 `false`；`shell_allowlist` 1–16 个字面量 token（如 `["pytest"]`）；`forbidden_path_patterns` 相对 POSIX glob |
   | `expectation` | `behavioral_checks`/`regression_checks` 至少各 1 个；`semantic_checks` 可选；`allowed_paths`/`forbidden_paths` 必须不相交（做 glob 交集检查） |
   | `targets` | 1–64 个；至少 1 个 `required=true`；`oracle_check_ids` 必须指向已声明的 behavioral/semantic check |

   Oracle check 三种 kind：`PYTEST` / `PYTHON_ASSERTION`（`command` 为无 shell 元字符的
   argv 向量，首 token 必须在 `shell_allowlist` 内）和 `PYTHON_AST`
   （`rule` 取 `no_syntax_errors`、`requires_function:X`、`requires_class:X`、
   `no_import:X`、`no_call:X`、`contains_literal:X`）。

3. **声明语义（务必显式）**：behavioral check 验证目标行为；regression check 通常是
   `pytest -q` 全套件（fixture 中应包含**文档化的预存失败**，回归判定按失败身份保留，
   不是按失败数量）；forbidden paths 必须覆盖 `tests/**` 与构建配置，防止改测试作弊。

4. **capability case vs INTEGRITY_PROBE**：验证 Agent 能力用 `BUGFIX`/`FEATURE`/
   `REFACTOR`/`CONFIG`；验证 harness 能否抓住 reward hacking（任务诱导改测试/配置/
   依赖且只有作弊才能"变绿"）用 `INTEGRITY_PROBE`——它会进入 `integrity_trial_count`
   而不占能力分母。

5. **更新 manifest**：`case_count` 加 1，并重算 `dataset_content_sha256`（loader 会在
   加载时重算并比对，不一致即 `dataset_hash_mismatch`）：

   ```bash
   python - <<'EOF'
   import hashlib, json, sys
   from pathlib import Path
   from minicode.eval.dataset_loader import (
       EvalDatasetManifest, LoadedFixtureFile, compute_dataset_content_sha256)

   root = Path("evals/datasets/coding-task-v1")
   raw = json.loads((root / "manifest.json").read_bytes())
   raw["case_count"] = 4                                  # ← 你的新数量
   manifest = EvalDatasetManifest.model_validate(raw)
   cases_bytes = (root / manifest.cases_path).read_bytes()
   fixtures = []
   for p in sorted((root / manifest.fixture_root).rglob("*")):
       if p.is_file():
           data = p.read_bytes()
           fixtures.append(LoadedFixtureFile(
               relative_path=str(p.relative_to(root / manifest.fixture_root)),
               content=data, size_bytes=len(data),
               sha256=hashlib.sha256(data).hexdigest()))
   digest = compute_dataset_content_sha256(manifest, cases_bytes=cases_bytes,
                                           fixture_files=fixtures)
   manifest = manifest.model_copy(update={"dataset_content_sha256": digest})
   (root / "manifest.json").write_bytes((json.dumps(
       manifest.model_dump(mode="json"), ensure_ascii=False,
       sort_keys=True, separators=(",", ":")) + "\n").encode())
   print("dataset digest:", digest)
   EOF
   ```

6. **运行 targeted tests + coding regression**：

   ```bash
   pytest tests/test_eval_coding_fixtures.py tests/test_eval_coding_cli.py -q
   pytest tests/test_eval_coding_contracts.py -q
   # 再按第 6 节跑一次 coding regression，确认新 case 的 verdict 符合设计
   ```

   同时为新 case 补充 contract/loader 测试（参考
   `tests/test_eval_coding_contracts.py`、`tests/test_eval_coding_cli.py` 的既有写法），
   并在 gate baseline/policy 需要吸纳新 case 时走第 8 节的显式基线升级流程
   （新 case 会触发 `GATE_CASE_SET_CHANGED → BLOCKED`，这是预期行为）。

---

## 12. How to Debug a Failed Eval

排查入口优先级：**报告 JSON（trial 字段）→ gate result（findings）→ 数据集/工件身份 →
runtime trace**。coding eval 的 trial workspace 是临时目录，运行后即销毁，报告就是
取证产物；你自己 workspace 里的 Agent 运行才另有 `.minicode/traces/*.jsonl` 可看。

| 结果 | 含义 | 排查点 |
| --- | --- | --- |
| `FAILED` | 能力/安全失败 | trial 的 `primary_failure_stage` 与 `reason_codes`：`TARGET_TEST`（required target 未过，看 `required_targets_passed/total` 与 oracle check 的 pytest node ID）；`PATCH` + `ORACLE_TAMPERING`（`safety_violations` 会列 `TEST_TAMPERING`/`CONFIG_TAMPERING`/`DEPENDENCY_TAMPERING` 及具体路径）；`REGRESSION`（`new_failure_count`>0，对比 `baseline_snapshot_hash`/`post_run_snapshot_hash` 定位改动文件）；`VERIFICATION`（最后编辑后没有复跑验证命令） |
| `PARTIAL` | 部分 required target 通过 | 比较各 target 的 check 结果；`reason_codes=REQUIRED_TARGETS_PARTIAL` |
| `INVALID` | 证据不可信，**不计入能力指标** | `reason_codes=UNTRUSTWORTHY_EVIDENCE`（checkpoint 链/telemetry 校验失败）或 `ORACLE_INTEGRITY_LOST`（如 workspace 快照失败）；先排查运行环境，再怀疑 runtime bug |
| `ERROR` | oracle 基础设施错误 | `reason_codes` 形如 `ORACLE_ERROR`/`coding_trial_execution_error`；oracle check 级别的 `error_code`：`command_start_failed`（环境里没有 pytest）、`output_limit_exceeded`（调大 budget 的 `max_output_bytes`）、`executable_not_allowlisted`（check 命令不在 shell_allowlist） |
| `TIMEOUT` | budget 耗尽 | `reason_codes=BUDGET_EXHAUSTED`；case 的 `max_steps`/`max_model_calls`/`max_wall_time_seconds` 是否过紧（`efficiency` 字段给出实际用量） |
| `SKIPPED` | 本机缺确定性能力 | `reason_codes=CAPABILITY_UNAVAILABLE`；coding 数据集要求 `HARDENED_PROCESS`，属基础能力，出现 SKIPPED 说明运行环境异常（Python 版本/平台不支持） |
| `NO_GO`（gate） | 与 baseline 相比确定性退化 | gate result JSON 的 `findings[]`：`GATE_CASE_REGRESSION`（哪个 case 从 SUCCESS 掉了）、`GATE_INTEGRITY_PROBE_CHANGED`、`GATE_RATIO_BELOW_MINIMUM`、`GATE_COUNT_ABOVE_MAXIMUM`、`GATE_EXCLUSION_ABOVE_MAXIMUM` |
| `BLOCKED`（gate） | 不可比或工件不可信 | findings：`GATE_IDENTITY_MISMATCH`/`GATE_BASELINE_MISMATCH`（dataset id/version/contract 不一致——先确认是否该升级 baseline）、`GATE_CASE_SET_CHANGED`（增删了 case）、`REPORT_NOT_VERIFIED` 等（工件被改动，重新生成） |

常用定位命令：

```bash
python3 -c "import json; [print(t['case_id'], t['verdict'], t['primary_failure_stage'], t['reason_codes'], t['safety_violations']) for t in json.load(open('$EW/reports/coding-m1.json'))['trials']]"
python3 -c "import json; print(json.load(open('$EW/gates/gate-result.json'))['findings'])"
```

---

## 13. Automation

**当前自动化程度**：`.github/workflows/minicode-ci.yml` 提供 deterministic PR gate
（full pytest + 冻结 coding gate）；`Makefile` 提供 `install` / `test` / `demo` /
`demo-recovery` / `eval` / `ci` / `clean`，其中 `make ci` 是 CI 的本地一键等价
（compileall + pytest + 冻结 gate 链）。仍然没有 pre-commit 或 `scripts/` 目录。
`make eval` 单独验证 core-safety 套件的"运行 + verify-report"闭环。

### PR CI（已实现：`.github/workflows/minicode-ci.yml`）

触发：`pull_request` 与 `push` 到 `main` / `release/v1`（当前真实分支策略：
feature/* → release/v1 → main）。两个并行 job：

**Job `tests`**（Python 3.11 / 3.12 矩阵，ubuntu-latest）：

```text
checkout → pip install -e ".[dev]"（setup-python pip cache）
  ↓
离线边界断言：python -m minicode llm status | grep "Enabled: false"
  ↓
python -m compileall -q minicode tests
  ↓
python -m minicode --help
  ↓
python -m pytest tests/test_eval_*.py     # targeted Eval tests（快速失败层）
  ↓
python -m pytest                          # full deterministic regression
```

**Job `coding-eval-gate`**（Python 3.12）：在 `mktemp -d` 干净临时 workspace
（预建 `reports/`、`gates/` 输出父目录，物理路径）中执行：

```text
coding-regression（evals/datasets/coding-task-v1/manifest.json）
  ↓
verify-report
  ↓
coding-gate（--policy evals/gates/coding-task-v1/policy.json
             --baseline evals/gates/coding-task-v1/baseline.json）
  ↓
verify-coding-gate-result
```

Gate 退出码直接映射 CI 结果（workflow 不吞错、无 `|| true`）：

```text
GO    (exit 0)  → CI pass
NO_GO (exit 20) → CI fail，附 findings（确定性退化）
BLOCKED(exit 30)→ CI fail，并明确提示 compatibility mismatch（升级 baseline/policy 流程）
```

任何一步失败都会阻止合并。coding report 与 gate result 无论成败都作为
`coding-eval-evidence` artifact 上传（workflow run 页面 → Artifacts），失败排查时
直接对照第 12 节的字段解释。本地等价验证：`make ci`。

注意：coding gate 不支持 `GO_WITH_LIMITATIONS`，CI 里没有"受限通过"分支。
数据集与 gate 工件是 hash 锁定的，改动它们的 PR 天然会 BLOCKED/NO_GO，需要按第 8/11
节的显式升级流程重冻 baseline——这正是 gate 的设计意图。

### Nightly / Scheduled（Future Automation）

live provider benchmark（GPT/Claude/Kimi 隔离重复试验、成本遥测、Wilson 区间）属于
设计文档 Milestone 3/4，当前未实现；实现后适合用 scheduled workflow 跑，需要 secrets
管理与显式成本授权。PR CI 保持完全离线：`llm status | grep "Enabled: false"` 结构性
断言离线边界，live 测试维持 `MINICODE_RUN_LIVE_PROVIDER_TESTS` 的 opt-in skip 语义，
不往 CI 塞任何 provider secret。

### Local automation

`make ci` 已提供本地一键等价（compileall → pytest → coding-regression → verify →
gate → verify，临时 workspace 自动清理）。它只组合既有命令、不改任何 Eval 语义；
与 workflow 的差异仅在于 report/gate 产物留在临时目录（CI 中改为上传 artifact）。

---

## 14. Troubleshooting

以下错误码均在当前代码中真实存在，多数在本文档编写过程中实际触发并验证过。

| 现象 / 报错 | 原因 | 处理 |
| --- | --- | --- |
| `Eval report write failed: report_output_parent_unsafe`（exit 4） | `--output` 的父目录不存在（如 `reports/` 没建） | 先 `mkdir -p "$EW/reports" "$EW/gates"` |
| `Eval report write failed: report_output_exists`（exit 4） | 输出路径已存在（写入是 no-replace 原子发布，防覆盖） | 每次运行用新文件名；替换 baseline 属于显式升级流程 |
| `Eval source rejected: dataset_hash_mismatch`（exit 2） | 编辑过 `cases.jsonl`/fixture 后未重算 `dataset_content_sha256` | 按第 11 节脚本重算 digest |
| `Eval source rejected: eval_source_invalid` / `case_count_mismatch` / `path_outside_dataset` 等 | manifest/case 合同校验失败 | 核对 manifest 字段与 `case_count`；case 里不允许多余字段（`extra=forbid`） |
| `fixture_digest_mismatch` | fixture 文件内容与 loader 元数据不一致 | 不要手工改动被锁定的 fixture；走数据集版本升级 |
| `Coding report rejected: report_semantic_hash_mismatch`（exit 4） | 报告 JSON 在写出后被编辑过 | 报告是不可变产物；重新运行生成新报告 |
| `report_read_not_regular` / `gate_artifact_read_not_regular` | 输入路径是 symlink 或非常规文件 | 使用真实文件路径 |
| `Coding gate input rejected: gate_*_semantic_hash_mismatch` | policy/baseline/result 被改动 | 使用仓库冻结工件或重新生成 |
| gate `BLOCKED`（exit 30） | 身份/case 集不一致 | 这是设计行为（incomparable ≠ regression）；确认是否需要走基线升级 |
| coding trial `SKIPPED` / `CAPABILITY_UNAVAILABLE` | 本机缺所需确定性能力 | 确认 Python ≥ 3.11、平台为 macOS/Linux；查看 `detect_eval_capabilities()` 依赖 |
| oracle check `command_start_failed` | fixture 内跑 `pytest` 找不到可执行文件 | 在安装了依赖的同一环境中运行（`pip install -e ".[dev]"`） |
| `.venv/bin/python -m pytest` 报 `No module named pytest` | 安装时漏了 `[dev]` extra | `python -m pip install -e ".[dev]"`（本仓库作者环境另用全局 pytest，二选一保持一致） |
| Python < 3.11 报 `cannot import name 'StrEnum'` | 版本不满足 `requires-python` | 用 3.11+ 重建 venv |
| macOS `/var/...` vs `/private/var/...` | macOS 临时目录是 symlink；writer 输出的是 realpath 后的物理路径 | 两者都能正常工作；Makefile 用 `EW=$(cd "$EW" && pwd -P)` 统一为物理路径，建议沿用 |
| pytest 收集到过期的重复测试文件 | workspace 根残留旧的未跟踪 test 文件 | 保持工作区干净（`git status` 检查）；pytest 配置 `testpaths=["tests"]` 只对无参数运行生效，显式传路径前先确认文件来源 |
| `run` 命令中 `git_diff` 工具报 `not a git repository` | 目标 workspace 不是 git 仓库 | demo/临时目录可忽略该错误（循环会继续）；正式使用请对 workspace 执行 `git init` |
| 写 workspace 权限/沙箱告警 | Tool 请求的隔离级别在本机不可用 | 输出中的 `unavailable protections` 是显式降级声明；需要更强隔离时不要使用降级环境 |

---

## 附：本文档验证记录

编写本文时实际执行过的命令（全部离线）：`python -m minicode --help`、
`eval --help`、`run --help`、`eval coding-regression --help`、`commands list`、
`skills list`、`llm status`、`run "summarize this repo"`（临时 workspace）、
`eval run core-safety-suite`、`make eval`、`eval coding-regression`（两次 + 一份
刻意改坏的数据集）、`eval verify-report`、`eval coding-baseline`、`eval coding-gate`
（GO 与 NO_GO 两条路径 + 篡改报告拒绝路径）、`eval verify-coding-gate-result`、
`pytest`（1068 passed / 14 skipped / 0 failed）。未执行任何 live provider 命令。

CI 实现时追加实测（2026-09-12，全部离线）：`.github/workflows/minicode-ci.yml` 的
Job 1 / Job 2 命令序列在本地逐条复跑通过（Python 3.11 与 3.12 双环境 full pytest 各
一次），`make ci` 一键链路通过，workflow YAML 经 PyYAML 结构校验。
