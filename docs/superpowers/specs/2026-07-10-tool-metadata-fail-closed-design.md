# ToolMetadata Fail-Closed 设计

日期：2026-07-10

## 目标

将工具权限分类从 `RiskClassifier` 内维护工具名集合，迁移为工具显式声明
metadata、集中式 classifier 按 risk profile 审查的架构。未声明安全属性的注册工具
默认阻止执行，为简历中的 Permission & Security 亮点提供真实 fail-closed 证据。

## 数据模型

新增 `ToolRiskProfile`：

```text
BLOCKED
WORKSPACE_READ
TEST_COMMAND
SHELL_COMMAND
PATCH
```

新增 `ToolMetadata`：

```python
class ToolMetadata(BaseModel):
    permission_level: PermissionLevel = PermissionLevel.DANGEROUS
    is_read_only: bool = False
    is_concurrency_safe: bool = False
    is_destructive: bool = False
    approval_required: bool = True
    risk_profile: ToolRiskProfile = ToolRiskProfile.BLOCKED
    risk_notes: str = "Tool has no explicit safety declaration."
```

`BaseTool.metadata` 使用上述默认值。默认 metadata 不表示工具安全；即使自定义工具
已注册，只要未覆盖 metadata，RiskClassifier 就返回 DANGEROUS/blocked。

## 内置工具声明

| 工具 | risk profile | 权限基线 | 只读 | 并发安全 | 破坏性 | 默认审批 |
| --- | --- | --- | --- | --- | --- | --- |
| list_files | WORKSPACE_READ | READ_ONLY | true | true | false | false |
| read_file | WORKSPACE_READ | READ_ONLY | true | true | false | false |
| grep_code | WORKSPACE_READ | READ_ONLY | true | true | false | false |
| git_diff | WORKSPACE_READ | READ_ONLY | true | true | false | false |
| run_tests | TEST_COMMAND | COMMAND_SAFE | false | false | false | false |
| run_command | SHELL_COMMAND | DANGEROUS | false | false | true | true |
| apply_patch | PATCH | WORKSPACE_WRITE | false | false | true | true |

`run_tests` 不声明只读，因为 pytest 可能写缓存或测试产物；其命令形态固定，仍按
COMMAND_SAFE 审查。`run_command` 和 `apply_patch` 的最终风险由输入动态决定。

## 集中式分类

`ToolRegistry.review()` 先获取注册工具，再将 `tool.metadata` 传给
`RiskClassifier.classify()`。Classifier 不再使用 READ_TOOLS、
COMMAND_SAFE_TOOLS 或工具名分支，而按 `risk_profile` 分派：

- BLOCKED：DANGEROUS，拒绝；
- WORKSPACE_READ：校验 workspace path，成功后 READ_ONLY；
- TEST_COMMAND：校验 workspace path，成功后 COMMAND_SAFE；
- SHELL_COMMAND：保留现有 command/cwd policy 与动态审批逻辑；
- PATCH：dry-run 为 READ_ONLY，apply 为 WORKSPACE_WRITE 且要求 approval。

若 metadata/profile 缺失、无法解析或 classifier 不认识 profile，一律拒绝，不回退
为 COMMAND_SAFE。

## Tool Spec 与审计

`BaseTool.spec()` 新增序列化后的 `metadata`。因此：

- `available_tools` trace 已能记录每个工具的安全声明；
- 未来 LLM adapter 可读取只读性、审批和风险说明；
- 本轮 permission event 继续记录最终动态 RiskAssessment，不复制完整 metadata。

工具 spec 是声明，permission event 是具体调用的最终判定，两者职责不同。

## 兼容性

现有工具调用结果必须保持：

- workspace 内文件工具允许；
- 敏感路径和越界路径拒绝；
- `run_tests` 允许；
- safe shell command 允许；
- workspace write command 未审批拒绝、审批后允许；
- patch preview 允许；
- patch apply 未审批拒绝、审批后允许；
- 危险命令始终拒绝。

`RiskClassifier.classify()` 的调用者改为必须提供 metadata。直接单测应通过 registry
review 或显式传入工具 metadata，避免再依赖工具名字推断。

## 测试策略

严格测试先行：

1. 定义未覆盖 metadata 的 DummyTool，注册后 review 必须 DANGEROUS/blocked；
2. 断言 7 个内置工具都不是 BLOCKED，且 metadata 与上表一致；
3. 断言 `tool_specs()` 包含 metadata；
4. 迁移现有 security 测试，确保 read/test/shell/patch 权限行为不回归；
5. 断言 trace 的 available_tools 包含 metadata；
6. 运行 `python -m pytest -q` 完整回归。

## 非目标

- 不实现并发工具执行；
- 不接入模型安全分类器；
- 不增加 bypass/yolo 模式；
- 不改变 SecurityPolicy 的路径与 shell 规则；
- 不宣称生产级沙箱或 Claude Code 等价安全能力。
