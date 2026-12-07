# MiniCode：Live Pilot Preflight 修复与配置核定

日期：2026-10-16（本轮于 10 月 15 日开始，证据目录沿用起始日期）。

**结论：固定本机不可变 Sandbox 镜像的检查副本，CODE_PREFLIGHT=PASS；LIVE_PILOT_READY=NOT_READY。**
仓库两份原始 Pilot 配置均未修改，authorized=false；由于未绑定镜像，它们自身的 CODE_PREFLIGHT 仍为 NOT_VERIFIED。不能把检查副本的镜像绑定视为原配置已获准。
本轮付费请求为 0，HELD_OUT_TEST 任务执行为 0；未 Commit、Push、修改授权或变更冻结 Gate 标准。

## 1. 修改前基线

- 实际目录：`/Users/sunliang/Documents/Playground/MiniCode`；分支 `release/v1`；HEAD `ffe0b136ec76f8e304b367fb6d5c46dd098157ca`。
- 开始时已有大量 staged、unstaged、untracked 成果，包括 Phase 2.6 文件；在原工作区串行小范围修复，保留原修改与暂存状态。
- 容器、三级 Token Budget、共享 Cost Ledger、恢复机制已有实现，本轮复用。
- 1373 passed / 14 skipped、165 项配置专项、Memory Suite 18/18、双 Coding Gate GO 均为此前结果，**不充当本轮重跑证据**。
- 初始 Checker 只排除固定模型占位字符串和 URL 中的 `.invalid`；Pilot 强制完整 CI，且准备/物化还会打开完整 cases.jsonl。
- 本轮修复前 TDD：首组反例 **15 failed / 2 passed**；输入上界单一标记与不完整价格反例 **2 failed**；补充 UNKNOWN 覆盖反例 **2 failed**；隐式默认模型发送前检查反例 **1 failed**。均先观察失败再修复。

## 2. Provider 假 PASS：根因和修复

代码依据：[Provider 核定](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/provider_preflight.py:49)、[准入聚合](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/live_readiness.py:19)、[发送前身份核对](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/pilot_execution.py:72)。

| 根因 | 修复后行为 |
| --- | --- |
| 空/空白/占位 Model 不等于固定占位字符串即可 PASS | 拒绝缺失、UNKNOWN、占位或非法 Model ID |
| 未校验 HTTPS、host、凭据、query、fragment、Adapter 路径 | 校验 URL 语义、保留域名和支持路径；Kimi Code 限定 Coding 端点；错误不回显原 URL |
| 有别名即默认能力已验证 | 缺少与 Provider/Model/Endpoint 绑定的已审阅服务契约，返回 NOT_VERIFIED；PASS 仅表示服务契约核定，不表示能力实测 |
| 单独声明 request_bound_verified 即保留 Token PASS | 要求服务 Usage/输出限制合同、上下文窗口、最大输出与完整输入上界证据一致，并检查首次请求能进入 Trial/实验额度 |
| 只有输入/输出价格也能 PASS | Pilot 要求显式缓存和推理口径、完整快照、实际计费方、单位、来源/版本匹配的价格核定、无未计附加收费 |
| 配置计算可覆盖显式 UNKNOWN 证据 | UNKNOWN、非法状态、必需项 NOT_APPLICABLE 都不能被配置升级为 PASS |
| Adapter 空 model 会隐式选默认别名 | 发送前核对 settings 的 enabled、显式 provider/model、凭据存在性以及原有 URL/重试/超时；不匹配拒绝发送 |

新增 `provider_contract` 与 `pricing_approval` 默认均为空，旧配置仍可解析，但不能因此通过准入。
其中 verified 是对可追溯证据的审阅记录，不能为变绿而自填 true；本项目没有自动核验供应商合同真伪的外部服务。
没有降低 Usage 支持范围或费用标准，也未修改 Ledger 的历史费用计算逻辑。

## 3. Pilot Preflight 与常规 CI 隔离

常规 `make ci` 保留全量测试、v1/v2 完整回归、冻结 Baseline/Policy Gate 与原有审计链。本轮没有改 Makefile 或 workflow，也没有执行该命令。

Pilot 使用固定专项检查集，覆盖容器隔离、预算/恢复、独立 Oracle、参考解法隔离、实验臂控制及 VALIDATION 输入。`PilotExperiment` 不再要求启动完整 CI；旧 `--include-ci` 参数只兼容解析，帮助信息明确说明不会运行完整 CI。
`PILOT_REGRESSION_PASSED` 和 `VALIDATION_INPUTS_VERIFIED` 是必需项；完整 CI 另报 NOT_RUN。

新 [VALIDATION 输入视图](/Users/sunliang/Documents/Playground/MiniCode/evals/pilots/validation-inputs-v1.json) 包含 6 个授权 case 的任务、安全及 Oracle 契约，移除 offline_plan，并记录 24 个相关 fixture 的大小/摘要。
生成视图时只解析 VALIDATION 记录，未解析或导出 HELD_OUT_TEST 的参考补丁；全冻结资产的前后检查仅使用摘要。

[受限加载器](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/pilot_inputs.py:20) 绑定视图 SHA256、原 manifest 字节摘要及原 dataset digest，只读白名单 fixture。
物化对内存中的精确 cases bytes 与 fixture 重算独立视图摘要；不再重读原 cases.jsonl。报告分别保留视图 digest 和 source_dataset_content_sha256，**不宣称重新验证 HELD_OUT_TEST 内容或其任务效果**。

[Preflight 测试防护](/Users/sunliang/Documents/Playground/MiniCode/minicode/eval/pilot_test_guard.py:6) 在测试进程内禁止完整 loader、原 cases.jsonl 读取、非 VALIDATION 冻结题执行、真实 Provider transport 及 Python 网络连接。
防护首次拦截了两项旧容器测试的完整数据集 helper；现改用本地合成修复题，仍检验成功修复、Checkpoint、Ledger、未知副作用与禁止重试的原断言。
独立容器 Oracle 使用授权的未修复任务验证失败目标与宿主秘密隔离，不读取参考修复。

## 4. 修改文件与本轮测试证据

| 文件 | 本轮变化 |
| --- | --- |
| `minicode/eval/provider_preflight.py` | 新增小型 Provider/Usage/Token/价格合同检查 |
| `minicode/eval/live_readiness.py` | 受限专项采集、UNKNOWN 聚合、双结论、配置/源码/输入摘要绑定 |
| `minicode/eval/pilot_inputs.py`、`evals/pilots/validation-inputs-v1.json` | 授权输入视图与白名单摘要校验 |
| `minicode/eval/pilot_test_guard.py` | 专项测试期的数据访问与付费请求防护 |
| `minicode/eval/coding_pilot.py`、`minicode/eval/pilot_execution.py` | 使用受限输入与 Preflight；发送前核对显式 settings |
| `minicode/eval/dataset_loader.py`、`minicode/eval/coding_fixtures.py` | 新增可选内存 cases bytes；完整 loader 默认校验路径保留 |
| `minicode/cli.py` | 说明旧参数语义，展示 CODE_PREFLIGHT |
| `tests/test_live_pilot_preflight.py`、`tests/test_pilot_validation_boundary.py` | 新增 Provider 反例、UNKNOWN、输入访问、Oracle、参考补丁隔离、常规 CI 入口保留测试 |
| `tests/test_phase26_pilot.py`、`tests/test_container_sandbox.py` | 改用受限/合成输入；补充隐式模型反例 |
| `docs/architecture/phase26-isolation-and-budget.md` | 更新权威准入契约 |
| `docs/superpowers/plans/2026-10-15-live-pilot-preflight-fix.md`、本文 | 实施计划与交付记录 |

最终证据：[汇总 JSON](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/verification-summary.json)。

| 验证 | 本轮结果 | 证据 |
| --- | --- | --- |
| 容器 / Oracle / VALIDATION 边界 | 18 passed，0 skipped | [sandbox.xml](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/admission-final/sandbox.xml) |
| Token / Cost / Ledger / 恢复 / Mock Pilot | 63 passed，0 skipped | [budget.xml](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/admission-final/budget.xml) |
| Provider Checker / 缺失及占位反例 / Offline Plan / 配对隔离 | 70 passed，0 skipped | [isolation.xml](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/admission-final/isolation.xml) |
| 受影响 loader、fixture、合同、配置及 Adapter 回归 | 121 passed，1 个 live_provider deselected | [affected-regression-final.xml](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/affected-regression-final.xml) |
| 全量 pytest | **NOT RUN** | 不引用历史通过数作为本轮结果 |
| make ci / 双完整冻结 Gate | **NOT RUN** | 包含 HELD_OUT_TEST，按本轮边界不执行 |
| 编译检查、git diff --check | PASS | 聚焦 compileall 与最终差异检查 |

合计 **272 次通过执行，267 个不同测试节点**；5 个共享边界测试在两个专项组内重复执行。
最终失败/错误/跳过均为 0，另明确排除 1 个付费测试。初次普通回归有 1 项受 MINICODE_LLM_ENABLED=false 环境覆盖影响；去掉该覆盖后 121 项全部通过，未为此修改生产代码。
最终检查以当前源码执行，不沿用第一轮被边界防护拒绝的 FAIL 报告；失败尝试日志仍保留在同一证据目录。

主要命令：

```bash
# collect_readiness_evidence 内的三组固定专项均带同一防护插件：
python -m pytest -p minicode.eval.pilot_test_guard <固定专项测试文件> --junitxml=<本组证据>

# 受影响模块回归；每个测试自行设置需要的启用状态，仍排除付费测试：
env -u MINICODE_LLM_ENABLED MINICODE_RUN_LIVE_PROVIDER_TESTS=false python -m pytest \
  tests/test_eval_dataset_loader.py tests/test_eval_coding_fixtures.py \
  tests/test_eval_coding_contracts.py tests/test_llm_config.py \
  tests/test_claude_adapter.py tests/test_kimi_adapter.py tests/test_llm_factory.py \
  -m 'not live_provider'
```

最终与修改前摘要比对：原有 `evals/datasets`、`evals/gates`、`evals/pilots` 的 **132 个文件全部未变**；仅新增独立输入视图。冻结 Oracle、Baseline、Policy 和 Gate 通过标准没有修改。

## 5. Provider 参数已确认清单

本轮通过 `LLMSettings.load()` 只读核对有效本地配置，并静态核对 Adapter；未请求模型列表或模型生成。
脱敏机器记录：[provider-metadata-redacted.json](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/provider-metadata-redacted.json)。

| 项目 | 已确认本地事实 | 真实服务结论 |
| --- | --- | --- |
| Provider 类型 | 原配置 cc-vibe，归一化 cc_vibe，路由 ClaudeAdapter | 实际计费法律实体/账户套餐尚待核定 |
| Endpoint 标识 | cc-vibe.com；Adapter 路径 /v1/chat/completions | 兼容性/账户权限 NOT_VERIFIED |
| Model ID / 别名 | claude-opus-5 | 别名映射与模型规格 NOT_VERIFIED；未当作官方模型规格 |
| Adapter | OpenAI-compatible Chat Completions，非流式 ClaudeAdapter | 不是原生 Anthropic Messages 计量适配 |
| 请求字段 | 本地发送 model/messages/stream=false/max_tokens；需要工具时 tools/tool_choice；预算边界强制 temperature=0 | 目标服务支持/执行情况 NOT_VERIFIED |
| max_output_tokens | Pilot 用 max_output_tokens_per_request 表示本地 cap，wire 字段实际是 max_tokens | 远端是否支持 max_output_tokens 及是否执行 max_tokens 均 NOT_VERIFIED |
| Usage 映射 | prompt_tokens → input；completion_tokens → output；details.cached_tokens/reasoning_tokens 为各自子集 | 目标 Usage/缓存/推理计量合同 NOT_VERIFIED |
| 普通配置 | timeout=60 秒、重试=2、max_tokens=2048、fallback=rule_based | 不自动继承为 Pilot 配置或授权 |
| Token 上界证据来源 | MISSING | 不存在已核定安全请求上界 |

Pilot 原配置仍是 claude / REQUIRES_EXPLICIT_MODEL / provider.invalid。普通工厂参数与 Pilot 的 timeout=30 秒、重试=1、输出 cap=1024 不同，未来必须显式绑定。
未输出 API Key、Authorization Header 或其他敏感值。

## 6. Token 上界缺失清单

| 类别 | 当前状态 | 必需补充 |
| --- | --- | --- |
| 上下文窗口 | MISSING | 目标别名、端点和请求模式的可核验服务合同；不能用其他官方模型窗口代替 |
| 请求实际输入 | MISSING | 覆盖 system/user、工具 schema、服务端模板的输入 Token 上界 B 及来源；真实 Usage 尚未产生 |
| 最大输出 | 本地 cap=1024；远端保证 NOT_VERIFIED | max_tokens 执行保证、最大允许输出和所有输出/推理开销包含规则 |
| 推理 Token | NOT_VERIFIED | 必须证明是 completion/output 子集；单独推理收费不在当前 Gateway 执行合同内 |
| Provider Usage | NOT_VERIFIED | 输入/输出/缓存/推理字段、缺失 details 的含义、重试和失败请求计量口径 |
| 本地预留 | 机制 PASS；实际上界 MISSING | 预留 B+O，不等于实际使用量；不得用 JSON 字节或字符比例猜 B |
| Trial / 实验额度 | 本地原子约束 PASS | 原 Smoke 为 5 调用、24000 Token、180 秒；受首次 B+1024 可准入约束 |

无法证明上界的请求继续 fail-closed。预算耗尽、未知 Usage、超出已核定上界或不完整账本不会被视为零消耗。

## 7. 完整价格快照缺失清单

| 资料 | 当前值 / 状态 |
| --- | --- |
| Input Token 单价 | **MISSING** |
| Output Token 单价 | **MISSING** |
| Cached Token 价格及读/写收费规则 | **MISSING** |
| Reasoning Token 口径 | **MISSING**；当前只支持 included_in_output，不猜测独立推理价格 |
| 计费单位 | **MISSING**；账本字段支持每百万 Token，尚未核定供应商单位 |
| 币种 | **MISSING**；当前 Pilot 费用合同只接受 USD，不等于已确认供应商币种 |
| 生效日期 | **MISSING**；不把本轮日期当作价格生效日期 |
| 实际计费 Provider | 候选 cc-vibe；法律实体、账户套餐/倍率 **MISSING** |
| 价格证据来源 | **MISSING** |
| 价格版本与正式核定 | **MISSING** |
| 非 Token 附加费/最低消费/缓存写入费 | **MISSING**；须证明已覆盖或不适用 |

原 max_cost_usd=1.0 只是未授权配置额度，不是已核定估算、价格或本轮费用许可。
本地 Estimated Cost、按 Provider Usage 与快照计算的 Reported Usage Cost、实际 Billed Cost 分开；无账单连接器，真实账单费用保持未知，不宣称绝对支付硬上限。

## 8. 当前 Readiness 逐项结果

镜像检查副本使用 `sha256:bfaf70af89b2569b3fe3e207d1cbab7ac1e440bd5d34b1a4e53da38fdb4ccfc2`；不修改仓库原配置。
[本机固定镜像结果](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/readiness-final-local-image.json)、[Smoke 原配置](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/smoke-v1-readiness-fixed.json)、[Validation 原配置](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/validation-v1-readiness-fixed.json)。

| 检查项 | 固定镜像副本 | 两份原配置 |
| --- | --- | --- |
| HOST_FILESYSTEM_ISOLATED | PASS | NOT_VERIFIED：未绑定镜像 |
| PROVIDER_SECRETS_ISOLATED | PASS | NOT_VERIFIED：未绑定镜像 |
| NETWORK_POLICY_ENFORCED | PASS | NOT_VERIFIED：未绑定镜像 |
| MODEL_CALL_LIMIT_ENFORCED | PASS | PASS |
| TOKEN_BUDGET_MECHANISM_VERIFIED | PASS | PASS |
| TOKEN_BUDGET_ENFORCED（含远端合同） | NOT_VERIFIED | NOT_VERIFIED |
| EXPERIMENT_BUDGET_ENFORCED | PASS | PASS |
| COST_LIMIT_CONFIGURED | FAIL | FAIL |
| OFFLINE_PLAN_NOT_EXPOSED | PASS | PASS |
| INDEPENDENT_ORACLE_VERIFIED | PASS | PASS：机制证据，非原配置的镜像绑定证明 |
| EXPERIMENT_ARMS_ISOLATED | PASS | PASS |
| LEDGER_RECOVERY_VERIFIED | PASS | PASS |
| PILOT_REGRESSION_PASSED | PASS | PASS：复用本次同源码专项证据 |
| VALIDATION_INPUTS_VERIFIED | PASS | PASS |
| PROVIDER_PARAMETERS_CONFIGURED | FAIL：仍是占位 Pilot 参数 | FAIL |
| PROVIDER_USAGE_VERIFIED | NOT_VERIFIED | NOT_VERIFIED |
| PROVIDER_SPENDING_CAP_VERIFIED | NOT_APPLICABLE：当前未要求严格供应商支付上限 | 相同；若要求则 NOT_VERIFIED |
| CI_REGRESSION_PASSED | NOT_RUN | NOT_RUN |
| PILOT_AUTHORIZED | FAIL：false | FAIL：false |
| CODE_PREFLIGHT | **PASS** | **NOT_VERIFIED** |
| LIVE_PILOT_READY | **NOT_READY** | **NOT_READY** |

镜像副本通过不等于真实模型能力验证。原配置报告复用本轮机制证据，同时重新应用缺失镜像和外部合同的阻断；未制造两轮完整独立验证的说法。

## 9. 仍需用户提供或授权的事项

1. 明确真实 Provider/账户、别名对应模型、端点与请求/Usage 服务合同及证据来源。
2. 补充上下文窗口、完整请求输入上界 B、最大输出/推理计量与 cap 保证；无法核定则不运行。
3. 提供账户适用的完整价格、缓存/推理与附加费规则、生效日期、版本、币种和实际计费方；审阅后才记录核定状态。
4. 确认正式 Pilot 使用的不可变镜像与显式 settings、费用/Token/调用额度和停止条件；普通 LLM 配置不自动继承。
5. 若要求绝对账单支付上限，提供可执行的供应商支付/配额限制证据。
6. 条件补齐后，另行明确授权具体的付费 Smoke。本轮开发授权不等于运行授权，也未更改 authorized。

## 10. 最小 Smoke Pilot 的执行前置条件

沿用现有 Smoke 的 **py-bugfix-103 / VALIDATION / 1 次 OFF Trial**，不增加任务或 Memory 效果实验。
离线准备结果：[Smoke](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/smoke-v1-preparation-fixed.json)、[Validation](/Users/sunliang/Documents/Playground/MiniCode/artifacts/live-pilot-preflight-fix-20261015/validation-v1-preparation-fixed.json)，调度分别为 1 和 12，配对控制均通过。

执行前必须同时具备：核定的 Provider/模型映射与 Usage 合同、可靠 B 与输出上限、完整价格及费用预算、固定镜像、匹配的显式 Adapter settings、全新且无在途请求的账本/工作区、当前源码上的专项 PASS，以及用户对具体付费动作的明确授权。
任何 UNKNOWN Usage、预算耗尽、上界违反、Provider/Oracle 错误、证据不可信或隔离失败都停止后续发送；保留预留与审计记录，不自动重发或换题。

当前仅完成代码修复和离线验证；上述外部合同与授权尚未满足，因此不能执行真实 Smoke。
