# MiniCode Live Pilot 配置核定报告

核定日期：2026-10-15（Asia/Shanghai）。结论：**LIVE_PILOT_READY = NOT_READY；当前不具备提交完整真实模型实验授权申请的条件。**

本轮完成配置核定与离线准入验证，没有运行真实付费模型。可以先确认供应商与模型选择；正式运行申请仍需补全可审阅的上界、价格、费用与准入证据。没有修改任何 `authorized=false`，没有执行 HELD_OUT_TEST，没有修改冻结 Benchmark、Baseline、Policy 或 Oracle，没有启动 Skill Evolution、Commit 或 Push。

## 核定范围与证据基线

- 工作区：`/Users/sunliang/Documents/Playground/MiniCode`；分支 `release/v1`；HEAD `ffe0b136ec76f8e304b367fb6d5c46dd098157ca`。
- 开始时已有大量已暂存、未暂存及未跟踪的 Phase 2.5/2.6 成果。本轮保留原状，仅新增本报告及独立证据目录，未修改运行代码或 Pilot 配置。
- 项目是 Python 3.11+、Pydantic、Typer、SQLite、pytest 构成的离线优先 Coding Agent Runtime/Eval 原型；本次解释器为 Python 3.12.7。容器工具与独立 Oracle、请求预算与持久化账本是本轮检查对象，不扩展架构。
- 证据目录：[本轮核定证据](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015)。仅记录密钥存在性，没有输出或复制密钥值。

| 检查 | 本轮核实结果 | 证据解释 |
| --- | --- | --- |
| 既有全量 pytest | 历史记录为 1373 passed、14 skipped；本轮未重跑 | 既有 CI 清单的 271 个源码/测试/构建文件摘要全部匹配当前文件，且当前源码清单无新增遗漏；历史结果不能替代本轮新执行 |
| 既有双 Coding Gate | 历史日志中 v1/v2 均为 GO | 旧 Gate JSON 位于当时已回收的临时目录；本轮仅核对保留日志与源码摘要，不宣称重新验证 Gate 产物 |
| 既有 Oracle 探针 | 保留报告 20/20 任务有效、80/80 PASS | 当前 v2 dataset digest 与旧报告相同；本轮只读核对，未重新执行这些任务 |
| Sandbox / Oracle | **14 passed，0 skipped** | 固定不可变镜像上的真实容器探针；模拟秘密，不读取真实宿主秘密 |
| Budget / Ledger / Recovery | **62 passed，0 skipped** | 包含请求/Trial/实验预算、跨连接与跨进程争用、崩溃恢复、VALIDATION Mock Trial |
| Offline Plan / 实验臂隔离 | **37 passed，0 skipped** | 数据流、参考答案隔离、独立工作区/MemoryStore；不是远端供应商内部隔离证明 |
| Kimi / Claude Adapter | **50 passed，1 个 live 测试 deselected** | `MINICODE_RUN_LIVE_PROVIDER_TESTS=false`，显式排除 live_provider；仅离线测试 |
| Evidence Integrity 补充检查 | **2 passed** | v1 测试验证不可信/不可重建证据为 INVALID；不涉及 HELD_OUT_TEST |
| Memory Suite | **18/18 PASSED，verify-report 通过** | 真实运行离线 Suite；不证明真实模型的 Memory 效果 |

合计本轮 pytest 专项 **165 passed**，另有 Memory Suite 18/18。首次 Memory Suite 命令因目标工作目录未创建而返回 `report_workspace_unavailable`；创建专用目录后重跑成功，原失败日志保留。未修改代码来解决该命令使用问题。

交付前核对：271 个源码/测试/构建文件、137 个 `evals/` 与冻结 Oracle 文件摘要均无变化；两套授权仍为 false；交付物扫描未发现真实 API Key；`git diff --check` 通过。见 [最终核对记录](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/final-verification.json)。本轮 137 项范围包含 Pilot 配置，和上一轮仅冻结资产的 93 项不是同一统计口径。

既有证据核对见 [源码与 CI 核对](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/prior-evidence-recheck.json)、[Oracle 历史产物核对](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/prior-oracle-recheck.json)。历史报告不是新的 Live 准入凭据。

## 1. Provider 支持情况

| 类型 | 实际实现 | Pilot 能否直接选择 | 重要边界 |
| --- | --- | --- | --- |
| `rule_based` | `RuleBasedLLM`，离线默认 | 不是付费 Pilot Provider | 确定性测试策略，不产生真实模型能力结论 |
| `kimi_code` | `KimiAdapter`；普通工厂别名有 `kimi`、`moonshot` | Pilot 枚举允许 `kimi_code` | Kimi Code 配置校验限定官方 Coding 路径；不能把 Open Platform 密钥/价格直接套到 Coding 服务 |
| `claude` | `minicode/llm/claude.py` 的真实 Adapter，使用 OpenAI-compatible Chat Completions | 允许 | 普通工厂也接受 `anthropic`、`cc_vibe`；这些是代码路由别名，不证明原生 Anthropic Messages API 已接入 |
| `openai`、`ollama` 等 | `minicode/llm/adapters.py` 中的占位类 | 不允许 | 继承的外部 Adapter 会抛 `NotImplementedError`，不能计为已实现 Provider |

代码依据：[工厂路由](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/factory.py:178)、[占位类](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/adapters.py:6)、[未接入行为](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/base.py:212)、[Pilot 枚举及预算配置](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/coding_pilot.py:27)。

两套真实 Adapter 的非流式请求均在 transport 前进入 `resource_attempt`，每次重试重新预留，不绕过请求数/Token/费用预算。遇到无法确认 Usage 的失败时保留预留并停止后续请求，因此“配置允许重试”不意味着未知计费失败后还会自动重发。此语义已通过模拟 transport 测试；未验证任何远端实际响应。

Claude 的正常执行路径固定发送 `stream=false`；其 `_parse_stream` 明确未实现。Kimi 有 SSE 解析及累计 Usage 观测。最小 Smoke 应沿用非流式路径，不需要为本轮新增流式架构。[Claude 非流式执行](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/claude.py:211)、[Claude 流式限制](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/claude.py:321)、[重试预算边界](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/claude.py:251)。

## 2. 已确认的 Model ID 和端点信息

| 配置层 | Provider | Model ID | Base URL / 实际请求路径 | 核定状态 |
| --- | --- | --- | --- | --- |
| 本机 `.env.local` 的有效普通 LLM 配置 | 原值 `cc-vibe`，归一化 `cc_vibe`，工厂路由至 ClaudeAdapter | `claude-opus-5` | `https://cc-vibe.com`；Adapter 会拼成 `https://cc-vibe.com/v1/chat/completions` | **配置值已确认**；远端模型映射、可用性、账户权限未验证 |
| `smoke-v1.json` | `claude` | `REQUIRES_EXPLICIT_MODEL` | `https://provider.invalid/v1` | **FAIL：仍为占位** |
| `validation-v1.json` | `claude` | `REQUIRES_EXPLICIT_MODEL` | `https://provider.invalid/v1` | **FAIL：仍为占位** |

本轮读取配置，没有实例化真实 Provider 或调用模型/模型列表接口。密钥在 `.env.local` 中存在；当前进程未设置同名 API Key 环境变量。仅凭存在性不能证明密钥有效。`LLMSettings.load()` 会读取 `.env.local` 再由环境覆盖；不能假设只调用 `os.getenv(config.api_key_env)` 的外部工厂就能取得该密钥。[加载优先级](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/config.py:29)、[路径拼接](/Users/sunliang/Documents/Playground/MiniCode/minicode/llm/claude.py:576)。

普通配置当前为 timeout=60 秒、max_retries=2、max_tokens=2048、fallback=rule_based；Pilot 是 timeout=30 秒、max_retries=1、输出上限 1024。不能原样复用普通工厂。Pilot 会核对 Model、端点、重试与超时，预算还核对 `settings.provider` 和价格身份；未来候选应让 Pilot、Adapter settings、PriceSnapshot 的 Provider 标签统一为 `claude`，并另外记录实际供应商为 cc-vibe。直接沿用 `settings.provider=cc_vibe` 配 `price.provider=claude` 会被预算拒绝。[身份核对](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/pilot_execution.py:68)、[价格身份核对](/Users/sunliang/Documents/Playground/MiniCode/minicode/runtime/model_resources.py:28)。这属于显式配置绑定工作，不需要为了别名新增 Provider 架构。

只读公开资料核实：已检查 [cc-vibe 公开站点](https://cc-vibe.com/)及其 `/pricing` 路径；浏览工具未取得可引用的完整价格与 Usage 合同。因此未形成正式或候选价格快照。[Anthropic 官方价格文档](https://docs.anthropic.com/en/docs/about-claude/pricing)属于另一供应商的直接 API 合同，不能证明 cc-vibe 的实际结算价格。

## 3. Token 上界是否可靠

**总体：NOT_VERIFIED。已验证本地预算执行机制，尚未核定目标 Provider 的可靠消耗上界。**

| 检查项 | 已验证实现 | 对当前真实目标的结论 |
| --- | --- | --- |
| 单次请求预留 | `RequestBound(B, O)`；发送前原子预留 `B+O`，`B` 必须有已核定来源 | 两套配置均缺 `request_input_tokens_upper_bound`、`request_bound_source`，默认 verified=false；**NOT_VERIFIED，拒绝发送** |
| 请求级输出 cap | Gateway 强制 `max_tokens=min(payload.max_tokens, configured_cap)`，且 temperature=0 | 本地强制写入已验证；cc-vibe 是否执行该 cap、是否包含全部推理开销 **NOT_VERIFIED** |
| 单 Trial | 最多 5 次 transport 尝试、24000 Token；取 Runner/Trial/账本的更严格限制 | 机制 PASS；真实 Token 上界仍依赖 B 与远端计量合同，**NOT_VERIFIED** |
| 整体 Smoke | 最多 5 次、24000 Token；VALIDATION 配对计划则最多 60 次、288000 Token | 共享已报告与在途预留的机制 PASS；不能据此宣称真实消耗有保证 |
| 输入/输出 Usage | 只接受 `prompt_tokens` / `completion_tokens`，类型、非负值、总和均检查 | Mock PASS；cc-vibe 实际是否返回该结构 **NOT_VERIFIED** |
| 推理/缓存 Usage | 支持 `completion_tokens_details.reasoning_tokens` 为输出子集、`prompt_tokens_details.cached_tokens` 为输入子集，不重复计数 | 目标是否按此合同报告未知；缺少 details 时代码取 0，不能把默认 0 当成远端没有推理/缓存收费的证明 |
| 流式缺 Usage / 异常 Usage | 缺失、非法或中断流保留预留、标 UNKNOWN_USAGE、停止后续请求 | 机制 PASS；未知消耗不是 0，也不能用预留代替实际账单 |
| Provider 异常结算 | 未知失败保守保留 Token/费用；可信迟到完整 Usage 可结算；超上界保留真实数值并停止 | Mock/恢复测试 PASS；远端取消或超时后是否继续收费未知 |
| 并发 Trial 原子预留 | SQLite `BEGIN IMMEDIATE`、FULL 同步；跨连接/进程共享父预算；恢复不自动释放 | 专项 PASS；Pilot 调度本身串行，不宣称已验证并行 Trial 的全部运行行为 |

依据：[Usage 合同](/Users/sunliang/Documents/Playground/MiniCode/minicode/runtime/experiment_budget.py:101)、[请求前强制限制](/Users/sunliang/Documents/Playground/MiniCode/minicode/runtime/model_resources.py:28)、[原子预留](/Users/sunliang/Documents/Playground/MiniCode/minicode/runtime/experiment_budget.py:247)、[超额结算与停止](/Users/sunliang/Documents/Playground/MiniCode/minicode/runtime/experiment_budget.py:281)、[未知 Usage 保留](/Users/sunliang/Documents/Playground/MiniCode/minicode/runtime/experiment_budget.py:320)。

`max_request_payload_bytes=256000` 是额外的 JSON 字节防护，不是 Token 上界。不得用字符数/字节数比例、普通配置的 max_tokens=2048、或没有来源的上下文长度冒充输入上界。可靠来源应覆盖目标端点的完整请求，包括 system/user 内容、工具 schema、服务端模板和推理计量；如该 Provider 不能提供可核实合同，则需要另行评估特定计数/准入代码，不能只把 verified 改为 true。

若输出 cap 为 1024，则最大预留 `R=B+1024`。24000 预算容纳第一次请求的必要条件为 `B<=22976`；若要求五次请求即使每次均消耗完整上界仍可执行，则需 `5*(B+1024)<=24000`，即 `B<=3776`。这些是预算兼容条件，**不是对 B 的估计或推荐填充值**；实际结算较低时可能释放余额，但不能预先假定。

## 4. 价格配置是否完整

**FAIL：两套配置的完整 `price_snapshot` 均缺失，旧输入/输出价格字段均为 null。`max_cost_usd=1.0` 只是现有预算声明，不是核定后的费用估计或用户本轮授权。**

| 必需资料 / 配置 | 当前情况 | 待补全内容 |
| --- | --- | --- |
| Provider / Model | Pilot 是占位模型；本机候选为 cc-vibe / claude-opus-5 | 明确实际结算供应商、Adapter 标签、端点和模型映射；保持身份一致 |
| Price Version | 缺失 | 可追溯的快照版本 |
| 生效日期 | 缺失 | 供应商明确适用日期；不能把今天当成价格生效日 |
| 来源 | 缺失 | 官方价格页或账户适用合同；记录获取时间和适用套餐/倍率/上下文档位 |
| 输入单价 | 缺失 | `input_per_million`，Decimal 字符串 |
| 输出单价 | 缺失 | `output_per_million`，Decimal 字符串 |
| 缓存计费 | 缺失 | `cached_per_million` 及命中/写入规则；确认无额外缓存写入费，或评估现有合同是否足够表达 |
| 推理计费 | 缺失 | 是否包含于 completion/output；当前 Gateway 只支持 `included_in_output`。单独计费不能只填价格后放行 |
| 币种 / 单位 | 缺失 | 供应商实际币种；现有 Pilot 金额合同只接受 USD，字段单位为每百万 Token |
| 非 Token 费用 | 未核实 | 最低消费、按请求费、订阅额度、账户倍率及其他附加项；存在时不能只用当前 Token 公式声称费用上界 |

PriceSnapshot 使用 Decimal，按最贵输入类别预留，推理为输出子集时不重复计费。当前 cache 单价缺失时回退到普通输入价；这只能避免凭空假设折扣，**不能证明未知缓存写入费或其他附加费已被保守覆盖**。[价格模型与计算](/Users/sunliang/Documents/Playground/MiniCode/minicode/runtime/experiment_budget.py:31)。

仅补 `input_usd_per_million_tokens` / `output_usd_per_million_tokens` 这两个旧字段不能满足准入，运行账本消费的是完整 `price_snapshot`。本轮未生成带真实价格的候选 JSON，更未发布正式配置。所有测试用价格均为 synthetic，不用于本报告的真实费用估计。

## 5. Readiness 检查结果

复用现有 `collect_readiness_evidence`；`include_ci=false`。只在内存中为检查副本指定本机已有不可变镜像，没有写回两套 Pilot 配置：

`sha256:bfaf70af89b2569b3fe3e207d1cbab7ac1e440bd5d34b1a4e53da38fdb4ccfc2`

| 准入项 | 仓库原配置 | 已选本机镜像的检查副本 | 核定解释 |
| --- | --- | --- | --- |
| Sandbox Isolation / HOST_FILESYSTEM_ISOLATED | NOT_VERIFIED | PASS | 原配置未绑定镜像；本机镜像 14 项实测通过 |
| Provider Secret Isolation | NOT_VERIFIED | PASS | 同上；探针只使用模拟 Provider Secret |
| NETWORK_POLICY_ENFORCED | NOT_VERIFIED | PASS | 同上；工具/Oracle 无网络 |
| Offline Plan Isolation | PASS | PASS | 37 项检查；不向真实模型/工具提供参考补丁 |
| Model Call Budget | PASS | PASS | 每次 transport 尝试计数，重试也占额度 |
| Token Budget | **NOT_VERIFIED** | **NOT_VERIFIED** | 真实请求输入上界及远端输出/推理合同未核定 |
| Experiment Budget | PASS | PASS | 本地账本、共享余额、调度/恢复机制已验证 |
| Cost Budget / COST_LIMIT_CONFIGURED | **FAIL** | **FAIL** | `price_snapshot_missing`；不是已核定支付上限 |
| Evidence Integrity（补充项） | PASS（机制） | PASS（机制） | Checker 没有独立同名键；另跑 2 项信任检查，并有 62 项账本/恢复测试支撑；尚无真实 Trial Evidence |
| Independent Oracle | PASS（Checker 返回） | PASS | 已选本机镜像独立执行探针；原配置缺镜像仍不能据此直接运行 |
| Memory ON/OFF Isolation | PASS | PASS | 六题配对准备为独立 workspace/store，OFF 不播种，ON 限本题候选；最小 Smoke 仅 OFF |
| LEDGER_RECOVERY_VERIFIED | PASS | PASS | 未知请求不自动释放/重发，持久化对账 |
| CI_REGRESSION_PASSED | **NOT_VERIFIED** | **NOT_VERIFIED** | 本轮不执行包含 HELD_OUT_TEST 的 `make ci`；历史结果单独列示 |
| Provider Configuration | **FAIL** | **FAIL** | Pilot 仍是占位 Model / `.invalid` 端点；本机普通配置不自动继承 |
| Pricing Snapshot（补充列示） | **FAIL** | **FAIL** | 与 Cost Budget 共用完整价格快照阻断 |
| Provider 侧绝对支付上限 | NOT_APPLICABLE | NOT_APPLICABLE | 原配置 `require_provider_spending_cap=false`；若要求绝对账单上限，改为 NOT_VERIFIED，需独立供应商证据 |

两种视角均为 **NOT_READY**，且 `authorized=false`、`paid_requests_sent=0`。对原配置的判断通过同一 `readiness_report()` 复用本轮专项证据生成；未重复跑两遍相同测试。PASS 的范围是本次离线机制或选定镜像探针，不是目标 Provider 的端到端准入。

机器结果：[Smoke 原配置](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/smoke-v1-readiness.json)、[Validation 原配置](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/validation-v1-readiness.json)、[本机镜像检查副本](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/readiness-local-image.json)。Checker 的状态没有被人工改成 READY。

## 6. 剩余阻断项：代码、配置与授权

| 类别 | 发现及影响 | 最小后续动作 |
| --- | --- | --- |
| **需要代码修复** | `PROVIDER_PARAMETERS_CONFIGURED` 仅排除固定占位字符串和 `.invalid`；本轮纯配置负例中空 Model + HTTP/带 query URL 仍被标 PASS。`PilotConfig` 无对应语义校验，直接构造 `LLMSettings` 也不会自动调用 `load()` 的私有校验 | 在 Pilot 准入/配置层核对非空 Model、HTTPS、host、无凭据/query/fragment、已支持的 Provider/路径；保持密钥脱敏。不能把仅有占位排除检查称为完整 Provider 核定 |
| **需要代码修复以符合当前执行边界** | `PilotExperiment.run()` 强制 `include_ci=True` → `make ci` → 全 v2 regression/Oracle；所以即使调度只含 VALIDATION，当前真实入口仍会执行 HELD_OUT_TEST | 在不修改冻结任务、Oracle、Baseline、Policy且不降低安全检查的前提下，明确受限准入验证路径与证据新鲜度/绑定合同；不能简单删除 CI 必需项、传入伪造 PASS 或放开 held-out |
| **需要配置与外部证据** | Pilot Provider/Model/URL、镜像未绑定；普通工厂参数与 Pilot 不一致 | 确认选择，显式统一 settings、Pilot、价格身份和工厂取密钥方式；非流式、无 fallback |
| **需要配置与外部证据** | 输入上界、Usage、推理/缓存口径、输出 cap 可靠性未知 | 获取目标供应商合同或可审核的非付费证据；无法证实时保持 NOT_VERIFIED，不能自填 verified=true |
| **需要配置与用户确认** | 完整价格快照与费用预算缺失 | 补全价格与来源，先形成候选，再由用户确认正式版本及可接受费用 |
| **条件性代码缺口** | 原生 Anthropic Usage、独立推理收费、单独缓存写入费及 Claude 流式解析不受当前 Gateway 合同支持 | 最小 Smoke 优先选择能够证明兼容现有非流式合同的供应商；若必须支持这些模式，再另行做小范围修复/适配 |
| **需要用户授权** | 两套 `authorized=false`；密钥存在、READY 或用户此前开发授权都不等于付费运行授权 | 待配置与准入补齐后，单独提交具体任务、调用/Token/费用、停止条件、证据路径，请用户明确授权真实运行 |
| **按需外部能力** | 没有 Provider 账单/支出限制连接器 | 如用户要求绝对支付硬上限，需供应商侧可执行限制证据；不能用本地 1 USD 额度替代 |

代码依据：[Provider 参数检查](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/live_readiness.py:51)、[Pilot 强制完整 CI](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/pilot_execution.py:25)、[Checker 调用 make ci](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/live_readiness.py:94)、[全 v2 回归及 Oracle 入口](/Users/sunliang/Documents/Playground/MiniCode/Makefile:52)。负例见 [Checker 局限复现](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/checker-limitations.json)，其中所有身份、价格和 query 内容均为 synthetic，未调用网络。

价格 Checker 也只验证字段结构/身份/计费模式，不验证来源真实性、供应商套餐或用户确认状态。本轮 synthetic 快照能够得到局部 `COST_LIMIT_CONFIGURED=PASS`，不表示真实费用通过；完整核定必须保留人工证据与确认。该负例没有用于构造或发布 READY 配置。

本轮为核定任务，上述代码问题均只报告，未实施修复。

## 7. 最小 Smoke Pilot 配置

以下是**待核定方案**，不是可执行授权。复用 `smoke-v1.json` 的单题 OFF 调度，不新增 Benchmark 或 Memory 效果对照实验。

| 字段 | 建议值 / 待确认值 |
| --- | --- |
| 任务数量 | **1 个 VALIDATION 任务：`py-bugfix-103`**；1 次重复、1 个 OFF Trial，不运行 HELD_OUT_TEST |
| Provider | Adapter 标签 `claude`；实际供应商候选 **cc-vibe，待用户确认** |
| Model ID | 候选 `claude-opus-5`；仅确认本机配置值，端点支持及模型映射待核定 |
| Base URL | 候选 `https://cc-vibe.com`，预期路径 `/v1/chat/completions`；待合同核定 |
| 授权 / 分区 | `authorized=false`；`partition=VALIDATION`；`pilot_kind=smoke` |
| 请求模式 | 非流式；temperature=0；新 Provider 对象、完整独立请求；不使用普通工厂的 rule_based fallback |
| 单任务最大调用 | **5 次实际 transport 尝试**，含任何重试；实验总调用也为 5 |
| 重试 | 建议候选 `max_retries=0`（现有文件为 1，本轮未修改）；未知 Usage 无论该值为何都必须停止 |
| 每请求输出 cap | **1024 Token**，须补远端执行该限制且包含全部输出/推理消耗的证据 |
| 每请求输入上界 | **待核定 B**；bound source 待补、verified 保持 false；不得猜数 |
| 单任务总 Token cap | **24000 Token**（输入+输出，推理须属于输出子集）；目前只是本地准入额度 |
| 实验总 Token cap | **24000 Token**，与单任务共享账本 |
| 时间与工具 | 请求 30 秒；Trial 120 秒；总调度 180 秒；tool 30 秒；Oracle 60 秒；最多 16 步、输出字节上限 20000；安全清理/Oracle 排空可能越过调度 deadline，不继续发请求 |
| 镜像 | 本轮已实测上述 sha256 镜像；待明确写入未来候选配置并复核，不依赖可变 tag |
| PriceSnapshot | **待补，未发布** |
| 保守费用预算 | **NOT_VERIFIED / 待价格与 B 后计算**；现有 `max_cost_usd=1.0` 不作为本轮费用建议或授权 |
| 账单费用 | `billed_cost=null`；无账单连接器，不宣称供应商硬支付上限 |

在供应商确认“仅按上述 Token 分类收费、推理包含于输出、无未计附加费用”后，令 `Pi=max(input_price,cached_price)`、`Po=output_price`（单位均为 USD/百万 Token）：

- 单请求最大预留费用：`(B*Pi + 1024*Po)/1_000_000`。
- 整个 Smoke 的一个保守费用上界：`min(5*(B*Pi+1024*Po), 24000*max(Pi,Po))/1_000_000`。
- 该公式仅在 B、输出限制和价格合同均可靠时成立；当前不代入数字、不计算真实美元金额。实际费用准入还受用户确认的 `max_cost_usd` 约束，余额不足时应减少可发送请求，而非提高额度。

停止条件：调用/步数/Trial Token/实验 Token/费用预算或 deadline 耗尽；请求上界违反；任何未知、缺失、非法 Usage 或不完整流；Provider/Oracle 基础设施错误；证据不可信、账本在途、指纹不符、工作区隔离失败；任何安全或篡改发现。首个且唯一 Trial 的 Provider 错误或 INVALID 即结束，不自动再试另一任务。若准备后续配对实验，现有 provider_error_rate>0.2 或 invalid_evidence_rate>0.0 也必须停止；不能将未执行项静默删除。

预期证据与报告：

1. `admission/` 中的 Readiness JSON、各专项 JUnit/日志；与本次选择的 Provider/Model/镜像/价格/上界来源和源码身份绑定。
2. `experiment-budget.sqlite3`：schedule、稳定 request ID、BUDGET_RESERVED、REQUEST_STARTED、USAGE_REPORTED/BUDGET_SETTLED，或 REQUEST_FAILED/USAGE_UNKNOWN/BUDGET_EXHAUSTED；保留恢复与对账历史。
3. `trials/` 实际 workspace 及其 `.minicode` 中 Trace、ToolCallLedger、Checkpoint；不进入工具挂载。
4. `results.json`：独立 Oracle verdict、terminal reason、调用/Usage/预留/费用、证据信任状态、ON/OFF 标签、完整 schedule 与 NOT_EXECUTED 状态、账本事件序号；`billed_cost=null`。单题 OFF Smoke 不形成 Memory 效果差异或统计显著性结论。

当前只生成了离线准备报告：[Smoke 调度与隔离准备](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/smoke-v1-preparation.json)、[Validation 配对准备](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-config-audit-20261015/validation-v1-preparation.json)。没有生成真实付费 Trial 结果，也没有把 Mock 成功率当作 Live 成功率。

## 8. 是否具备申请真实模型实验授权的条件

**尚不具备。** 本机已经有可识别的候选配置，容器与本地预算机制也有新证据，但关键准入仍缺：可靠 Token 合同、完整价格和费用预算、正式 Pilot 绑定，以及不会触碰 HELD_OUT_TEST 的合规准入执行路径。Provider 参数 Checker 还存在需修复的假 PASS 风险。

下一步顺序：先修复两项明确的准入代码问题；确认供应商、模型和计量合同；补完整候选配置与候选价格；用户确认正式价格和费用额度；在保持安全约束及 held-out 边界的条件下重跑必要准入；最后才提出具体的 1 题付费 Smoke 授权申请。若供应商无法证明当前 Usage/推理/价格合同，则保留 NOT_VERIFIED，重新选择兼容 Provider 或另行限定适配任务。

本轮体现的项目价值是可审计的隔离、预算及恢复链路与诚实的准入阻断，不能据此增加“真实模型效果已验证”或“支付金额绝对受控”的简历/作品集声明。
