# MiniCode：Live Pilot 最终配置收敛与工程冻结

日期：2026-10-16，Asia/Shanghai。

**最终结论：本机固定镜像检查副本 CODE_PREFLIGHT=PASS；LIVE_PILOT_READY=NOT_READY；authorized=false。**
本轮真实模型请求 0，HELD_OUT_TEST 任务执行 0；未创建 Commit、Push 或新增 Agent 能力。后续等待实际 Provider 合同和实验授权，不继续扩建基础设施。

## 1. 当前工程基线

- 项目目录：`/Users/sunliang/Documents/Playground/MiniCode`。
- 分支：`release/v1`；HEAD：`ffe0b136ec76f8e304b367fb6d5c46dd098157ca`。
- 工作区在开始时已有大量 staged、unstaged、untracked 修改；**HEAD 单独不足以重建当前工作区**。原暂存状态及源码均保留。
- 项目是 Python 离线优先 Coding Agent Runtime 原型；核心依赖 Pydantic、Typer、SQLite、pytest。入口为 `minicode.cli:app`。本轮只做配置记录、验证与报告，不更改运行逻辑。
- 本轮运行环境：宿主 macOS 27.0 / arm64，项目 `.venv` Python 3.12.7，pytest 9.1.1、pydantic 2.13.4、typer 0.27.0。依赖文件只有版本下界，不能据此宣称安装环境完全锁定。
- 完整工作区起始状态、索引差异摘要、逐文件源码与冻结资产摘要：[baseline.json](../../artifacts/live-pilot-freeze-20261016/baseline.json)。源码、索引和冻结资产的结束核对见 [final-integrity.json](../../artifacts/live-pilot-freeze-20261016/final-integrity.json)。
- 本轮准入绑定的宿主源码摘要：`3f5ce5bdf211ef62cf768e5cf5a2d3efc83f05a2e3f32685f614c1c5d0c20132`。
- VALIDATION 输入视图 SHA256：`ac721ac4cea02f886df60b1c07e43d470b023e113d1d056fa61cdd6c1047420b`。
- 上轮的 267 个不同节点 / 272 次通过执行是历史证据；本轮没有宣称全部重跑。
- 结束完整性核对 PASS：278 个已有源码/测试及入口文件、137 个已有 evals 文件摘要均未变化，HEAD 与 Git 索引未变化，`git diff --check` 通过。本轮仅新增本机引用、报告与证据，并在 `docs/README.md` 增加报告入口；新增文件尚未提交。

## 2. 已验证安全能力

| 验收项 | 本轮状态 | 证据与边界 |
| --- | --- | --- |
| Provider 参数 Checker | PASS | 缺失/占位模型、非法端点、未审阅合同及不完整价格不能获得假 PASS；不代表真实 Provider 合同已确认 |
| Sandbox 隔离 | PASS | 固定本机镜像；宿主秘密、凭据、网络、只读挂载、超时清理及原生工具边界探针 |
| Token / Cost Budget 机制 | PASS | 每次发送尝试预留、共享实验额度、Usage 核对、超额阻断；远端可靠上界和真实价格另报未知 |
| Budget Recovery | PASS | 在途/未知费用保留预留，恢复不自动重发；ToolCallLedger 未知副作用不盲目重试 |
| Offline Plan 隔离 | PASS | VALIDATION 视图无参考补丁，mock payload/trace 中不暴露注入的参考标记 |
| Memory Suite | PASS | 18/18，确定性执行合同；真实模型记忆收益 NOT_RUN |
| Live Pilot Preflight 机制 | PASS | 本机副本 CODE_PREFLIGHT=PASS，外部合同缺失时仍 NOT_READY |
| VALIDATION 配对隔离 | PASS | 六题独立工作区/Memory Store；只做离线准备与 mock，不代表付费 ON/OFF 实验 |
| 原 Pilot 配置的镜像绑定 | NOT_VERIFIED | 两份原配置没有 sandbox_image_id；不能继承副本的环境 PASS |

主要代码依据：`minicode/eval/provider_preflight.py:49`、`:83`、`:93`、`:104`；`minicode/execution/container.py:117`；`minicode/eval/live_readiness.py:61`；`minicode/eval/pilot_inputs.py:20`；`minicode/eval/pilot_execution.py:19`。这些机制是工程展示材料，不能包装为真实模型能力结果。

## 3. 容器环境可复现性

| 项目 | 已核实事实 / 状态 |
| --- | --- |
| 本地名称 | `minicode-sandbox:phase26`，标签可变，不能用它代替固定身份 |
| 不可变本地 Image ID | `sha256:bfaf70af89b2569b3fe3e207d1cbab7ac1e440bd5d34b1a4e53da38fdb4ccfc2` |
| Registry RepoDigest | MISSING，`RepoDigests=[]`；上述 Image ID **不是**已核实的仓库 Manifest Digest |
| 镜像平台 | `linux/amd64`；容器进程报告 `x86_64` |
| 已验证运行平台 | macOS arm64 + Docker Desktop 4.87.0 + Engine 29.7.2；daemon 为 linux/arm64；amd64 容器运行成功；具体模拟实现 NOT_VERIFIED |
| 镜像内依赖 | Python 3.12.14、pytest 8.4.2、pydantic 2.12.3、typer 0.20.0，与宿主环境分别记录 |
| 可访问可信分发来源 | NOT_VERIFIED；没有已核实的 registry 引用、签名或发布证明 |
| 现有 recipe 重建同一 Image ID | NOT_VERIFIED；不能声称成立 |
| 原生 linux/amd64、新 arm64、其他 Docker/OS 环境 | NOT_VERIFIED，不能外推本机结果 |

镜像历史末层额外 COPY `isolated_oracle_worker.py`；现有 `docker/sandbox/Dockerfile` 没有该步骤。`FROM python:3.12-slim` 可变，构建入口未固定平台，传递依赖也未完整锁定。因此原样执行 `docker/sandbox/build.py` 只能作为构建入口，不能视为相同镜像的重建证明；本轮未重建、拉取或重新打标签。

容器中审计了 108 个 Python 模块，7 个与当前宿主不同：`cli.py`、`eval/__init__.py`、`eval/coding_fixtures.py`、`eval/dataset_loader.py`、`execution/container.py`、`runtime/experiment_budget.py`、`runtime/model_resources.py`。其中 Eval namespace 在构建器中刻意裁剪；差异全部记录，不一概解释成缺陷，也不宣称镜像等于当前源码。

新增可纳入版本管理的 [本机安全配置引用](../../docker/sandbox/local-validation-v1.json)，仅记录本机身份、运行参数及证据绑定，`reference_kind=LOCAL_VALIDATION_RECORD_ONLY`。它不是可加载的 PilotConfig，不授予镜像来源信任或付费权限。由于可信可分发来源尚未核定，**不把该镜像写入两份原 Pilot 配置作为通用默认值**。实际本机准入使用留存在证据目录的 [未授权检查副本](../../artifacts/live-pilot-freeze-20261016/smoke-local-check-only.json)。

安全运行参数由已有 ContainerSandbox 强制执行并在 create 后 inspect：

- `--pull=never --network=none --read-only --user 65534:65534 --cap-drop=ALL --security-opt=no-new-privileges:true --ipc=private`；禁止 privileged、额外 capability、设备与宿主 PID namespace。
- `--cpus=1`，memory 与 swap 均 536870912 字节，工具 PID 上限 32、Oracle 64；默认 CPU 60 秒、nofile 256、文件大小 16 MiB，另受请求墙钟和输出限额约束。
- `/tmp` 为 `rw,noexec,nosuid,nodev,size=64m,mode=1777` tmpfs，临时 HOME；通过 `python -I` 加载镜像内模块，关闭用户 site 和 pytest 插件自动加载。
- 仅挂载经过敏感路径过滤的临时任务副本到 `/workspace`；拒绝符号链接/特殊文件，不挂载仓库根目录、Git、宿主 HOME、Runtime 账本、Provider 配置或 Docker socket。
- 普通工具/pytest 和 Oracle 挂载只读。已审批原生 `apply_patch` 才临时可写该副本，校验后回写指定目标；不向任意 shell 开放宿主可写挂载。
- Oracle 是单独容器调用及独立快照，使用同一安全参数。它读取独立的任务副本，无 Agent 凭据或参考解法。
- Provider 请求仅在宿主受预算网关约束；凭据不通过 env、mount 或请求载荷送入工具/Oracle 容器。容器禁网不意味着宿主 Provider 网络已禁用。

新环境需要：取得经过信任核定的同一镜像工件或独立审阅的新镜像；若转移本机工件，另行导出/传输/校验摘要并核对加载后的 Image ID；匹配平台或验证兼容运行；具备可信 Docker daemon、cgroup/安全限制和 bind mount 权限；保留当前脏工作区对应源码/依赖/输入摘要；重新跑本报告的受控准入。获取工件和验证均完成前仍为 NOT_VERIFIED。没有镜像时不能自动回退宿主执行。可信 daemon、镜像、内核仍是隔离的信任前提。

镜像原始元数据、构建历史、内嵌模块摘要分别见 [image-inspect.json](../../artifacts/live-pilot-freeze-20261016/image-inspect.json)、[image-history.json](../../artifacts/live-pilot-freeze-20261016/image-history.json)、[image-content-audit.json](../../artifacts/live-pilot-freeze-20261016/image-content-audit.json)。

## 4. Provider 配置核定结果

只读调用 `LLMSettings.load()`，输出白名单元数据；未打印 API Key、Headers 或原始环境文件。未调用模型目录、生成接口或账单接口。

| 合同项目 | 本地可确认事实 | 真实服务核定 |
| --- | --- | --- |
| 实际 Provider | settings 为 `cc_vibe`，本地路由 ClaudeAdapter | 服务域名为 cc-vibe.com；上游 Provider、计费法律实体和账户套餐 NOT_VERIFIED |
| Endpoint 类型 | HTTPS，配置 path 为空；Adapter 拼接 `/v1/chat/completions`；OpenAI-compatible 非流式 Chat Completions | 远端实际兼容性/账户权限 NOT_VERIFIED；不是原生 Anthropic Messages 适配 |
| Model Alias → 实际 Model ID | 配置 alias=`claude-opus-5` | 映射 MISSING；模型身份及实际能力 NOT_VERIFIED |
| 最大输入 | 没有可靠输入 Token 上界或上下文窗口合同 | MISSING |
| 最大输出 | 普通 settings.max_tokens=2048；Smoke cap=1024；wire 字段 `max_tokens` | 远端模型最大输出、cap 执行保证 NOT_VERIFIED |
| Usage 格式 | 本地接受 `prompt_tokens`、`completion_tokens`；可选 `total_tokens` 必须等于两者之和 | 远端返回格式、失败/重试计量合同 NOT_VERIFIED |
| Reasoning Token | 本地读取 `completion_tokens_details.reasoning_tokens`，必须是输出子集 | 是否包含在 output 和收费口径 NOT_VERIFIED |
| Cached Token | 本地读取 `prompt_tokens_details.cached_tokens`，必须是输入子集；缺 details 默认为 0 | 缺字段的真实含义、缓存读/写收费 NOT_VERIFIED |
| 计费服务提供方 | 不能用适配器名 `claude` 代表收费实体 | MISSING |
| 完整价格快照 | 未配置账户适用价格证据及核定记录 | MISSING |

本轮核查了 [CCVibe 公开主页](https://cc-vibe.com/)；页面宣传的网关、额度或折扣不足以证明此别名、端点和账户的完整计量合同。对站内别名/价格/文档的公开检索未取得充分资料，**这不等于断言该服务不存在相关资料**。不引用其他模型或官方同名模型规格替代核定。脱敏记录见 [provider-metadata-redacted.json](../../artifacts/live-pilot-freeze-20261016/provider-metadata-redacted.json)。

普通 settings 的 enabled=true 不是 Pilot 授权。其 provider=`cc_vibe`、timeout=60、max_retries=2 与 Pilot 支持的 Adapter 身份 `claude`、timeout=30、max_retries=1 不同，不能直接继承。未来需显式创建与审阅合同匹配的 Pilot settings；设置字符串 `claude` 只表示本地 Adapter 路由，不证明远端是 Anthropic。发送前还会核对模型、URL、重试、超时和凭据存在性。

## 5. Token / Cost 合同缺口

| 必需证据 | 状态 | 需要的具体内容 |
| --- | --- | --- |
| Provider / model / endpoint 服务合同 | MISSING | 可追溯来源、真实 resolved_model、计费方、模型能力与账户适用性 |
| 可靠请求输入上界 B | MISSING | 覆盖 system/user、工具 schema、历史上下文、服务端模板的可靠上界及来源，不能用字符/JSON 字节比例猜测 |
| 输出 O 和上下文窗口 | NOT_VERIFIED | 远端 `max_tokens` 执行保证、最大输出、上下文窗口、推理是否包括在输出内 |
| Usage 口径 | NOT_VERIFIED | 输入/输出/缓存/推理字段及包含关系、缺失字段含义、失败与重试请求计量 |
| Input / Output / Cached 单价 | MISSING | 每类价格，缓存读写与额外收费规则；不能把未知缓存价格当作免费或折扣 |
| Reasoning 计费 | MISSING | 当前 Pilot 要求 `included_in_output`；另收费合同不在当前执行支持范围内 |
| 币种、单位、生效日期、版本、来源、计费实体 | MISSING | 当前执行合同要求 USD、每百万 Token；须证明价格已生效且适用本账户 |
| 额外费用 | MISSING | 附加费、倍率、最低消费、缓存写入等须已覆盖或有证据不适用 |
| 正式价格审阅 | MISSING | `pricing_approval` 与 `price_snapshot` 的身份、来源、版本和计费方匹配 |

本地预算配置为 5 次模型发送尝试、实验总 Token 24000、Trial Token 24000、单次输出 cap 1024、`max_cost_usd=1.0`。调用次数包括重试的发送尝试，**不是允许 5 次再额外无限重试**。预算机制 PASS；真实请求可准入性 NOT_VERIFIED。至少要证明首次 `B+1024 <= 24000` 且在模型窗口内；五次完整请求能否都进入额度取决于每次可靠预留与实际结算，不能由配置额度推断。

`max_cost_usd=1.0` 只是本地未授权配置额度。Estimated Cost、基于 Provider Usage 和价格快照计算的 Reported Usage Cost、实际 Billed Cost 分开；当前无账单连接器，不能保证供应商账单绝对不超过 1 美元。

现有 `require_provider_spending_cap=false`，供应商支付硬上限按当前策略为 NOT_APPLICABLE；这不表示供应商已设置费用限制。若用户要求绝对支付上限，应要求并核实 Provider 侧限额，启用严格要求后该项当前为 NOT_VERIFIED、继续阻断。此政策需在未来付费授权时明确确认。

## 6. 受控回归结果

先静态检查现有测试和调用链，随后只运行已有 `collect_readiness_evidence` 三组专项，全部加载 `minicode.eval.pilot_test_guard`。该插件禁止完整 dataset loader、原 cases.jsonl、非 VALIDATION 冻结题读取/执行、真实 Provider JSON transport 及 Python socket.connect；不降低任何原断言。它是限定测试进程的防护，不能概括为整台宿主的通用安全边界。

| 本轮验证 | 状态 | 执行结果 |
| --- | --- | --- |
| Sandbox / 独立 Oracle / VALIDATION 边界 | PASS | 18 passed，0 skipped |
| Token / Cost / Ledger / Recovery / mock Pilot | PASS | 63 passed，0 skipped |
| Provider Checker / Offline Plan / 配对隔离 / Preflight | PASS | 70 passed，0 skipped |
| pytest 总计 | PASS | 151 次通过执行，146 个不同节点；5 个边界节点在两组重复执行；失败/错误/跳过均为 0 |
| Memory Suite | PASS | 18 PASSED、0 FAILED/ERROR/SKIPPED，8 extraction + 6 retrieval + 4 downstream |
| Memory 报告语义验证 | PASS | `evalrpt_529f6787df26f6c3`；semantic hash=`529f6787df26f6c305537d9656554be0dfc97315c238ab2388d677b0ab87a924` |
| Smoke 离线准备 | PASS | 精确调度 `py-bugfix-103 / repetition=0 / OFF`；不创建真实 Provider |
| Validation 离线配对控制 | PASS | 6 题 / 12 个调度项，独立工作区与 Store；非真实模型运行 |

Memory 单独在审计防护进程中运行：只允许加载三份 Memory 数据集，拒绝 coding-task-v2/非 VALIDATION 路径与网络连接，替换真实 JSON/SSE transport 为拒绝函数。与禁止所有 cases.jsonl 的 Pilot 插件分开执行，避免禁止 Memory Suite 自己的合法输入。首次报告写入因 `memory/` 父目录不存在返回 `report_output_parent_unsafe`；补建目录后按相同合同重跑并验证报告，生产代码未修改。该首次输出失败记录亦保留。

证据：[verification-summary.json](../../artifacts/live-pilot-freeze-20261016/verification-summary.json)、[admission/](../../artifacts/live-pilot-freeze-20261016/admission/)、[Memory report](../../artifacts/live-pilot-freeze-20261016/memory/report.json)。

在**已确认本机存在精确 Image ID**的条件下，可用已有 CLI 重跑专项。输出目录必须全新；预期因外部准入未满足返回 30，而不是把它误判为专项测试失败：

```bash
# 在项目根目录，以全新路径保存本次未授权的检查副本
freeze_workspace=$(mktemp -d)
freeze_workspace=$(cd "$freeze_workspace" && pwd -P)
.venv/bin/python - "$freeze_workspace" <<'PY'
from pathlib import Path
import json, sys
reference = json.loads(Path('docker/sandbox/local-validation-v1.json').read_text())
config = json.loads(Path('evals/pilots/smoke-v1.json').read_text())
assert config['authorized'] is False
config['sandbox_image_id'] = reference['image']['local_image_id']
Path(sys.argv[1], 'check-only.json').write_text(json.dumps(config))
PY
.venv/bin/python -m minicode eval coding-pilot-readiness \
  --config "$freeze_workspace/check-only.json" \
  --output-directory "$freeze_workspace/admission"
```

这只是重新验证本机的入口。镜像、源码、输入、依赖或主机变化时，旧 PASS 失效；不能修改 verified 字段或复制历史 XML 来通过准入。

## 7. 尚未执行的测试及原因

| 排除范围 | 状态 | 原因 / 本轮未覆盖内容 |
| --- | --- | --- |
| 完整 pytest | NOT_RUN | 会包含完整 v2 loader/fixture/参考解法路径，无法保证 HELD_OUT_TEST 不被读取或执行 |
| make ci / 双完整冻结 Gate | NOT_RUN | 调用全量 pytest、完整 v2 coding-regression、benchmark-validate、budget-audit；含 HELD_OUT_TEST |
| `test_eval_coding_benchmark_v2.py` | NOT_RUN | 完整 v2 读取、逐题参考修复/错误解/篡改探针及全数据集验证 |
| `test_eval_coding_budget_audit.py` | NOT_RUN | 全 v2 预算审计与完整 loader，含未授权输入 |
| `test_eval_coding_experiment_protocol.py` | NOT_RUN | 部分测试完整读取/物化 v2；整个文件未纳入本轮白名单 |
| `test_eval_phase25_runtime.py` | NOT_RUN | 完整 v2 loader 与 offline_plan 执行路径 |
| `test_eval_memory_experiment_preparation.py` | NOT_RUN | 其中准备流程完整加载 coding-task-v2；不是本轮独立 Memory Suite |
| `test_isolated_oracle.py` | NOT_RUN | 第 17 行完整加载 v2 后使用参考修复；本轮改用既有 VALIDATION Oracle 隔离探针覆盖隔离机制，未改该测试 |
| 上轮其余受影响 loader/fixture/Adapter 回归及其余仓库测试 | NOT_RUN | 本轮无运行代码修改，仅跑上述受控准入与 Memory；不把未重跑结果计入当前通过数 |
| 真实 Provider smoke / HELD_OUT_TEST / Memory 付费实验 | NOT_RUN | 缺合同与付费授权，本轮明确禁止 |

该表按文件保守排除，并非声称每个被排除文件的所有测试都会执行 HELD_OUT_TEST。其余未在三组清单或 Memory Suite 内的用例也全部 NOT_RUN。普通 CI 入口及冻结 Gate 标准保留，不能用本轮受控 PASS 替代完整发布回归。

本轮冻结完整性核对对现有 evals 文件仅计算不透明字节摘要，不解析 HELD_OUT_TEST 记录、参考补丁或评价任务效果；回归进程不读取这些冻结输入。摘要未变化不能当作隐藏题通过证据。

## 8. 首次 Smoke Pilot 预估成本

**MISSING，暂不计算。** 缺少完整可信价格快照及请求输入上界。不能用营销折扣、别名推测或本地 1 美元额度编造估算。本轮真实模型调用 0；未产生模型请求费用。真实账户账单未查询。

## 9. 最终 Smoke 执行清单及仍需用户确认的事项

固定范围：`py-bugfix-103`，`VALIDATION`，Memory OFF，1 Trial，最多 5 次模型发送尝试，实验总 Token 配置额度 24000。独立保留的任务 Workspace、独立容器 Oracle、宿主证据根目录与共享预算账本；不增加任务或效果实验。

| 强制核查 | 当前状态 | 启动前动作 |
| --- | --- | --- |
| Provider 身份 | NOT_VERIFIED | 提供服务/账户/计费方及实际上游身份证据，显式绑定 endpoint 与本地 Adapter |
| 模型身份及适用能力 | NOT_VERIFIED | 核定 alias 到 resolved_model、工具调用/参数支持；未发送实测请求，不宣称质量已验证 |
| Token 请求可靠上界 | NOT_VERIFIED | 提供可审阅 B、窗口和输出 cap 保证，验证每次发送均能保守准入 |
| 价格核定 | MISSING | 完整账户价格快照与正式核定，包含缓存、推理、单位、币种、日期、版本、来源和额外费规则 |
| 本地预算 | 配置/机制 PASS；实际请求准入 NOT_VERIFIED | 确认 5 次 / 24000 Token / 本地 1 美元配置额度与停止条件；价格和 B 补齐后重核，不保证一定执行满 5 次 |
| Provider 费用硬上限政策 | 当前未强制；限制能力 NOT_VERIFIED | 用户确认是否要求绝对支付上限；若要求，补 Provider 侧可执行限制证据，否则不得宣称本地预算限制真实账单 |
| 容器环境 | 精确本机镜像 PASS；原配置绑定与其他环境 NOT_VERIFIED | 选择受信任的实际镜像、绑定不可变身份并在目标环境重跑；补齐分发/重建来源后才能宣称可移植 |
| 用户明确付费授权 | FAIL | 当前 authorized=false；其余项满足后另行授权具体 Provider、任务、额度和动作 |

执行时还必须满足：新 experiment_id、新证据目录和 Workspace，无在途/未知请求，显式 settings 与合同一致；当前源码上的受控准入重新通过。不要直接调用普通 `llm smoke` 绕开 Pilot 网关。

保留配置/合同/价格来源、源码与输入摘要、容器身份和准入报告、完整 Workspace、Oracle 基线与结果、Trace、Checkpoint、ToolCallLedger、experiment-budget.sqlite3、请求预留/Usage/费用、调度与停止原因。API Key 不进入这些证据或容器。

未知 Usage/成本、超出已核定上界、预算/时间耗尽、Provider/Oracle 错误、证据不可信、隔离失败均停止后续发送；在途费用保守留账，人工核对后再决定后续，不自动重发、换题或恢复付费请求。任何强制项未通过，禁止启动真实模型。

## 10. LIVE_PILOT_READY 最终结论与冻结边界

**LIVE_PILOT_READY=NOT_READY，authorized=false。**

- **代码阻断：** 本轮受控范围内未发现新的代码阻断；本机固定镜像副本 CODE_PREFLIGHT=PASS。未运行的全量/隐藏题覆盖仍未知，不能宣称全仓库无缺陷。
- **环境与配置阻断：** 原 Pilot 的 model/endpoint 仍为占位值，缺少真实 Provider、Token、Usage、完整价格合同；原配置未绑定镜像，镜像可信分发与同构建复现未知。原配置 CODE_PREFLIGHT=NOT_VERIFIED；只检查副本 PASS 不升级原配置。
- **用户授权阻断：** 本轮不构成任何付费授权，PILOT_AUTHORIZED=FAIL；保持 false。硬支付上限政策也待用户在正式授权时确认。

新增本机安全引用和本报告，只把当前可验证事实固定下来；未为变绿填写任何合同 verified=true，未改变冻结 Oracle、Baseline、Policy 或 Gate 标准。配置源头不可靠的部分保持缺失，不创建新的预算系统、Provider 适配器、发布流水线或镜像基础设施。后续仅在实际参数与授权到位时恢复具体 Smoke 工作。
