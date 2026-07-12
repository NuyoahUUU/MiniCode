# Collaboration Enforcement 设计

日期：2026-07-10

## 目标

让 `CollaborationPlan` 从 context/trace 中的静态说明，升级为 Main Agent 执行前的
中心化阶段约束和完成时质量门禁；不引入独立 worker、并发或 mailbox。

## 阶段审查

`CollaborationCoordinator.review_tool_call()` 接收 plan、当前阶段、ToolCall 和
approval，返回结构化 decision。调用只允许落在当前阶段或后续第一个匹配阶段，
禁止回退到已越过阶段或使用 plan 未声明的工具。

fix_pytest 特例保持声明式匹配：patch-propose 只匹配 `dry_run=True`，patch-apply
只匹配 `dry_run=False`；后者同时要求 approval。每次 decision 写
`collaboration_stage_reviewed` trace。

## 质量门禁

fix_pytest 增加四个机器可评估 gate：初始 pytest 失败已捕获、workspace write 前有
成功 preview、workspace write 获得 approval、最后 pytest 通过。运行结束时写
`collaboration_quality_gates` trace；任一 enforced gate 失败则 AgentRun 失败且不写
memory。现有 critical verification failure reason 保持兼容。

## 测试

- 阶段外工具拒绝；合法序列推进；未审批 patch apply 拒绝；
- 成功 demo 的 stage/gate trace 完整且 gates 全通过；
- 对本来已通过的 pytest 运行 fix_pytest，因“初始失败未捕获”门禁失败且不写 memory；
- 完整回归现有 repo summary、analysis-only demo 和失败语义。

## 边界

Main Agent 仍是唯一 executor；角色是受控阶段，不是真实多 Agent。quality gate 仅对
可由本地结构化 step 验证的 fix_pytest 约束执行，其他 skill 保持计划说明。
