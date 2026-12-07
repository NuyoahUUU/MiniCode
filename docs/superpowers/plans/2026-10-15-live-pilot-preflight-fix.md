# Live Pilot Preflight 最小修复计划

目标：修复 Provider 假 PASS 与 Pilot 读取完整数据集/执行完整 CI 的边界问题。沿用现有 Runtime、Oracle、预算账本与冻结标准。

执行方式：在当前脏工作区串行执行，保留原修改；不提交、不推送、不运行付费 Provider、不执行 HELD_OUT_TEST、不改授权。

- [x] Provider：先新增缺失/占位/UNKNOWN/身份错配反例，确认失败；再在 Pilot 配置和准入层验证 Endpoint、模型映射、Usage、Token 上界及完整价格证据。
- [x] 数据边界：新增冻结摘要绑定的 VALIDATION 输入视图（不含 offline_plan）；只读取白名单 fixture；保留常规完整 loader 和 Gate。
- [x] Preflight：替换强制完整 CI 为明确的 Pilot 专项检查集；必需安全/预算/Oracle/恢复检查继续 fail-closed；完整 CI 状态单独报告。
- [x] 测试：验证文件读取白名单、禁止完整 loader、禁止 HELD_OUT 执行、参考解法不进入输入、VALIDATION 可用、常规 CI 入口保留；运行 Provider、Token/Cost、Offline Plan 及相关模块回归。
- [x] 交付：只读核对本机 Provider 脱敏配置，报告价格/Token 缺项与逐项 Readiness；全量 pytest/make ci 标为 NOT RUN。

验证命令以实际测试文件和节点为准，记录在本轮报告。缺少外部合同不通过自填参数解决。
