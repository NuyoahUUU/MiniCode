# Phase 2.5 实施计划

目标：让固定预算 Coding Eval 的请求计数、终止归因、证据和实验隔离可验证；不产生付费调用，不 commit/push。

架构：在现有 Runner → Adapter → Agent → Provider 链路中传递一个运行级预算；Provider 每次实际请求（包括重试）原子预留调用额度。Agent 在模型/工具边界检查期限，执行网关在审批校验后收紧命令期限和输出。独立 Oracle 保持独立预算。保留冻结数据集、Baseline 和 Gold。

执行：当前会话串行实施，用户已授权直接开发；不派生 agent。

- [x] 基线：核实 Git、完整 pytest、现有流程与副作用安全语义。
- [x] 请求预算：先失败测试覆盖并发、重试、流式、错误、提前成功，再接入 Provider 与 Coding Adapter。
- [x] 终止与证据：明确步数/调用/时间耗尽及 Provider 失败，保留高层 Verdict，预算耗尽留在分母；补运行预算证据。
- [x] Trial/Tool/Oracle：收紧执行期限且不异步打断写操作，Ledger 沿用现有终态/UNKNOWN_EFFECT 流程。
- [x] 答案边界：Live 工厂不接收 Eval 请求/参考计划，v1 内嵌答案拒绝 Live；缺宿主机读隔离则 fail closed；录制 Mock Live 请求验证。
- [x] 实验：快照绑定内容，按任务限制候选集合；真实隔离 fixture 与 Store，记录控制变量、配对重复及统计。
- [x] Pilot：VALIDATION-only、authorized=false，配置调用/token/总量/时间/输出/费用与停止、恢复规则；复用 CodingEvalRunner。
- [x] 验收：全量 pytest、Memory Suite、v1/v2 Gate、完整 make ci；中文报告证据与 LIVE_PILOT_READY/NOT_READY。

已知设计约束：当前沙箱不提供宿主机读隔离；不得以 Prompt 未含答案推导模型绝对不可访问答案。Provider 的 token usage 缺失或未知计费不可宣称严格费用闭环，必须阻止正式准入。

验收：本地完整 CI 退出码 0；1327 passed/14 skipped；Memory 18/18；双 Gate GO。Pilot 为 NOT_READY，完整限制与待接入预算见验收报告，未将其标为已实施。
