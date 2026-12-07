# Phase 2.6：隔离与实验预算契约

日期：2026-10-15。承接 Phase 2.5，新增能力仅用于受控 Coding Pilot；不扩展 Memory/Skill/Benchmark，不修改冻结 Oracle、Baseline、Policy、Gold。

2026-10-16 准入修订：Provider 语义/合同检查和 VALIDATION 专项 Preflight 见本文末节；完整 CI 与 Pilot 准入分别报告。

## 隔离边界与威胁模型

旧 `HardenedSubprocessSandbox` 仍是离线默认后端，其 cwd/环境/资源约束不等于宿主机读取或网络隔离。
新 `ContainerSandbox` 必须显式传入完整 `sha256:` 镜像 ID，Docker 不可用或配置不符时拒绝执行，不降级。
Docker daemon、构建输入、容器镜像和内核属于可信计算基础；容器不是防内核漏洞的完整安全保证。
安全配置依据 [Docker 安全说明](https://docs.docker.com/engine/security/) 和 [container run 参数](https://docs.docker.com/reference/cli/docker/container/run/)。

| 入口 | Pilot 路径 | 边界 |
| --- | --- | --- |
| read_file/list_files/grep_code/apply_patch | image 内 `container_worker` | 同一 SecurityPolicy 重新校验；原生操作不在 Provider 进程执行 |
| run_tests/run_command、Python/Shell、pytest 子进程、依赖 | 原 Gateway/Permit → 容器 | 同一 PID/网络/文件系统与资源约束 |
| git_diff、read_skill_resource | 显式拒绝 | 尚未迁移的入口不落回宿主机；固定修复任务不依赖它们 |
| Oracle 基线与后验检查 | `IsolatedCodingOracle` → 单独容器 | 调用未改动的 CodingOracleRunner/capture_baseline_snapshot；JSON 传输，不反序列化 pickle |
| Runtime、Provider Gateway、两类账本 | 可信宿主控制面 | 工具不能访问其数据库、配置、凭据、Trace 或其他 Trial |

工具仅看到过滤后的任务快照。`.git`、`.minicode`、虚拟环境、缓存和 SecurityPolicy 判为敏感的文件不复制；符号链接、特殊文件、超额快照均拒绝。
不挂载宿主 HOME、原工作区、Docker socket、凭据、其他 Trial、参考数据集。普通命令的快照始终只读；apply_patch 仅可写自己的临时副本，成功后由可信控制面同步复制唯一已批准文件。

实际 daemon 配置在启动前检查：UID/GID 65534、只读根目录、唯一任务挂载、network=none、cap-drop=ALL、no-new-privileges、私有 IPC/PID、CPU、内存/禁 swap、PIDs 限制。
进程同时受 CPU/文件大小/文件描述符限制；tmpfs 为独立 64 MiB `/tmp`，禁止执行、设备与 suid。镜像内 supervisor 提供独立墙钟终止，宿主 Gateway 另有超时与 `rm --force` 后复查。
普通退出、超时与子进程终止均回收容器和快照。宿主遭 SIGKILL 时可能留下已退出的 Docker 元数据/证据目录，须人工按账本定位回收；不自动重发未知工具。

审批、Permit、TOOL_STARTED 和工具终态仍由原 Runtime 管理。复制结果或回收无法确认时抛出 `SandboxEffectUnknown`，不写普通 FAILED 伪装确定性失败；保留 STARTED，恢复判为 UNKNOWN_EFFECT、retry_allowed=false。
Pilot 保留实际 Trial 工作区下的 `.minicode`，可在原绝对路径检查 Ledger/Checkpoint；Sandbox 临时快照与这些持久化审计文件职责不同。

## 预算账本

`ExperimentBudgetLedger` 是独立 SQLite 数据库，放在实验输出目录，不放入工具可见工作区。
使用 `BEGIN IMMEDIATE`、`synchronous=FULL`，请求行与事件同事务提交；跨连接与进程共用真实余额，不以线程计数器作为预算唯一来源。

- Request：显式核定的输入 Token 上界 + 实际传输 `max_tokens` 上限；输出与 temperature=0 在发送边界强制设置。
- Trial：Token 与请求次数。Runner 的 `execution_limits` 只能收紧冻结 case 的步数、调用、时间、输出限制；不改变 case/Oracle 身份。
- Experiment：OFF/ON 共用 Token、费用、请求数和持久 deadline；每次预留都检查父/子余额，正在预留的资源也占余额。

`ModelResourceBudget` 在 Kimi/Claude 的每个 transport 尝试之前记录 BUDGET_RESERVED、REQUEST_STARTED。原 TrialBudget 调用计数继续保留。
单请求没有可靠输入成本上界时拒绝。`request_bound_verified` 是操作方对具体 Provider/Model/端点合同的核定，必须给出 `request_bound_source`；本项目没有实现通用 tokenizer 硬上界证明。
`max_request_payload_bytes` 只是额外防护，绝不是 Token 估算器或 Provider 实际 Usage。默认上界未核定，准入不能通过。

当前只接入显式 `openai_compatible` Usage：prompt_tokens/completion_tokens、各自 details 中的 cached/reasoning 子集。
Reasoning 包含在 completion 中时不重复计 Token；Cached 包含在 prompt 中时不重复计 Token。字段类型、子集或总量异常视为 UNKNOWN_USAGE。
不将原生 Anthropic、独立 reasoning 计费或其他未知字段静默映射到此合同。独立 reasoning 价格可表达，但当前 Gateway 不支持该执行口径，会拒绝。

完整响应按可信 Usage 结算；stream 的累计 Usage 仅在完整结束后结算一次。部分流、失败/缺失/异常 Usage 保留全部预留，记录 REQUEST_FAILED/USAGE_UNKNOWN，并阻止两臂继续发送。
可信完整响应即使晚于本地 deadline，仍结算已报告用量；超时不意味着 Provider 已取消请求或停止计费。
回调同 request ID 幂等；冲突回调拒绝。实际 Usage 超出预留时保留实际值、停止实验，暴露上界违反，不截断实际数据来制造达标。
UNKNOWN_USAGE/request_bound_violated 归为 Provider ERROR；Token/费用/调用/时间耗尽归为 TIMEOUT，保留能力指标分母。

事件至少包括 BUDGET_RESERVED、REQUEST_STARTED、USAGE_REPORTED、BUDGET_SETTLED、REQUEST_FAILED、USAGE_UNKNOWN、BUDGET_EXHAUSTED，以及 schedule/Trial/工作区事件。
预算、事件与 schedule 从同一个事务导出，报告携带最后事件序号。报告中的 Trial 结果是 Trial 终止时快照；迟到对账以最新数据库/事件导出为准。

## 费用与价格

PriceSnapshot 要求 Provider/Model、版本、币种、生效日、明确来源，以及输入/输出和可选缓存/reasoning 价格，金额以 Decimal 字符串计算。
Pilot 当前金额字段使用 USD，因此其他币种不能通过准入。不猜测已有端点价格，默认配置价格为空。
预留采用类别最大单价：不把未知缓存折扣算作保证。

- Estimated Cost：按请求上界与快照预留的估算金额。
- Reported Usage Cost：按 Provider Usage 与配置价格算出的金额。
- Billed Cost：真实账单，保持 null；没有账单连接器，不能声称绝对支付硬上限。

严格要求 Provider 侧支付/配额硬约束时，`require_provider_spending_cap=true`；当前没有可验证的 Provider 账单/配额接口，该项必为 NOT_VERIFIED，不能靠配置自证 PASS。

## 调度与恢复

`PilotExperiment` 仅编排现有 CodingEvalRunner，不实现第二套 Agent/Oracle 判定。
默认 authorized=false，先检查授权，再做目录写入；真实默认 transport 还要求已获准的实验资源 scope 与容器后端，不能从 Adapter 绕过预算准入。
每 Trial 重新建立 Provider/Agent/工作区/SQLite MemoryStore；拒绝复用 Provider 对象，发送完整独立请求，没有共享会话 ID 或本地响应缓存。
ON 仅播种冻结配对候选；OFF 不播种。两臂的模型、temperature、输出/执行预算、工具权限、Oracle、终止规则相同。
Mock transport 单独标记 MOCK，不能产生 Live 成功率。

实验 journal 在执行前存 schedule、配置/数据集/候选 fingerprint。耗尽/阈值终止时剩余条目标记 NOT_EXECUTED，已执行 Trial 保留原 verdict、调用、Usage 和费用。
启动恢复检查在途 schedule/请求：保留预留、标记未知、拒绝自动重发。人工依据可信 Provider Usage/账单对账后才可结算；不擅自释放预留。
同 experiment ID 配置不变，不重置 deadline 或总额度。Restart 使用新 ID/工作区；旧证据不覆盖。结果 JSON 原子替换，SQLite 仍是权威来源。

## 准入与配置

`validation-v1.json` 保留默认未授权、6 个 VALIDATION 任务 × OFF/ON。
`smoke-v1.json` 同样未授权，只安排一个 OFF Trial。真实运行的 Provider、Model、价格、上界、次数/停止条件仍须单独核定。

```bash
# 从源文件白名单构建：不发送 .env、.git、冻结数据集或其他目录。
python docker/sandbox/build.py
# 如 registry metadata 不可达且基础镜像已在本机，可显式使用本机 builder：
DOCKER_BUILDKIT=0 python docker/sandbox/build.py

# 只做固定离线准入检查，不创建 Provider，不发送付费请求。
python -m minicode eval coding-pilot-readiness \
  --config evals/pilots/validation-v1.json \
  --output-directory /absolute/new/evidence-directory
```

准入项为 PASS/FAIL/NOT_VERIFIED/NOT_APPLICABLE；必需项不允许以 NOT_APPLICABLE 豁免。
CI_REGRESSION_PASSED 在 Pilot 中始终为 NOT_RUN，不参与 Pilot 的专项准入；常规 `make ci` 继续执行全量回归、双冻结 Gate 及原有审计链。
Pilot 必须通过 PILOT_REGRESSION_PASSED、VALIDATION_INPUTS_VERIFIED 以及原有隔离、预算、恢复和 Oracle 检查。OS 测试镜像/运行时缺失或测试 skipped 时仍为 NOT_VERIFIED。
READY 的退出码为 0，NOT_READY 的退出码为 30；prepare 的退出码 0 仍只表示准备报告写出。
默认 Pilot 未指定不可变镜像、Provider/Model/完整价格和可靠请求上界，因此仍为 NOT_READY。READY 也不自动授权付费。

## 2026-10-16：Preflight 边界与 Provider 合同

`coding-pilot-readiness` 仅执行固定专项 pytest，兼容保留的 `--include-ci` 也不会启动 `make ci`。
`PilotExperiment.run()` 使用相同受限入口。测试进程通过 `pilot_test_guard` 禁止完整 dataset loader、原始 cases.jsonl 读取、非 VALIDATION 冻结任务执行、真实 Provider transport 和 Python 网络连接。
容器、独立 Oracle、预算账本、并发预留、未知 Usage、崩溃恢复、Offline Plan 隔离及配对控制均继续验证；不把缺失或 skipped 证据改成 PASS。

`validation-inputs-v1.json` 是独立的、源码摘要固定的授权输入视图：只含 6 个 VALIDATION case 的任务/安全/Oracle 契约（移除 offline_plan）和 24 个 fixture 文件的大小/摘要。
它绑定原冻结 manifest 的字节摘要和原 dataset digest。加载器只读取这份视图、原 manifest 及逐个白名单 fixture；物化使用内存中的精确 cases bytes 重算视图摘要，不再打开完整 cases.jsonl。
输入视图摘要与完整数据集摘要分开报告，不能把视图验证冒充全数据集验证。完整 loader 的默认行为、冻结数据、Oracle、Baseline、Policy 和 Gate 阈值保持原样。

`PilotConfig` 新增两个默认缺失的核定对象，未提供时不能准入：

- `provider_contract`：`verified`、证据 `source`、与 Pilot 完全相同的 `provider/model/base_url`、实际 `billing_provider`、可核验 `resolved_model`，以及 `usage_schema`、`output_limit_parameter`、推理/缓存包含规则、上下文窗口、最大输出及 `input_bound_source`。
- `pricing_approval`：`verified`、核定 `source`、相同 Provider/Model/Endpoint 与实际计费方、价格版本和来源、计费单位及 `no_additional_charges`。它必须与完整 PriceSnapshot 一致。

以上 `verified=true` 只能表示操作者已审阅对应证据，不会自动核验供应商声明，也不等于模型能力已实测；不能为通过 Checker 自填核定标记。
服务契约证据必须覆盖完整请求（system/user 内容、工具 schema、服务端模板），并证明输出限制包含全部推理消耗。当前仅支持 OpenAI-compatible Usage、`max_tokens` 和推理计入输出/缓存计入输入的合同；其他口径拒绝准入。
价格必须显式包含输入、输出、缓存、reasoning_rule、币种、生效日、版本与来源，并证明没有当前账本无法表达的附加费用；Ledger 的历史缓存回退规则不构成完整价格证明。

`CODE_PREFLIGHT` 只表示本次隔离、预算机制、恢复、Oracle 与授权输入检查的代码证据；缺少本次证据不能通过。
`LIVE_PILOT_READY` 额外要求真实 Provider/Usage/Token 上界/完整价格/费用合同与显式 `authorized=true`，并在严格支付上限模式要求供应商侧限制证据。UNKNOWN、NOT_VERIFIED 和必需项的 NOT_APPLICABLE 均不能变成 PASS。
默认配置的 authorized 仍为 false；本轮未发送付费请求。
