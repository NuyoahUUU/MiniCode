# 第二个 Pytest 分析 Demo 设计

日期：2026-07-10

## 目标

新增一个可独立运行的失败 pytest 示例项目，验证 `fix_pytest` 已能根据
FailureReport、测试文件 import 和 grep 结果定位不同包名与函数名的候选源码，
同时证明 patch 生成仍受现有 demo recipe 限制。

## 示例结构

新增 `examples/buggy_discount_project/`：

```text
README.md
pyproject.toml
pricing/
  __init__.py
  discount.py
tests/
  test_discount.py
```

`pricing.discount.discount_price()` 包含一个确定性的折扣计算错误。
`tests/test_discount.py` 从 `pricing` 显式导入该函数，并通过普通断言产生
`AssertionError`。项目不依赖网络、外部模型或新增第三方依赖。

## 预期运行链路

对临时副本运行：

```text
run_tests
-> pytest_failure_analyzed
-> list_files
-> read_file(tests/test_discount.py)
-> grep_code(def discount_price)
-> read_file(pricing/discount.py)
-> analysis-only final answer
```

由于候选源码不是 `buggy_math/calculator.py`，`RuleBasedLLM` 不调用
`apply_patch`，也不尝试猜测折扣业务逻辑。

## 成功与失败语义

该 demo 用于展示分析边界，不是成功修复演示：

- 初始 pytest 必须稳定失败；
- FailureReport 必须包含测试名、相对测试路径、行号和 `AssertionError`；
- final answer 必须包含候选测试文件、候选源码文件、
  `patch_status: not_generated` 和 `final_test_status: failed`；
- AgentRun 必须为 `success=False`；
- 不得产生任何 `apply_patch` tool call；
- 失败运行只写 trace，不写长期 memory；
- 示例源码在运行前后保持不变。

## 安全边界

测试通过现有 Agent 与工具注册表执行。`run_tests`、`list_files`、
`read_file` 和 `grep_code` 继续经过 PermissionBroker 与 SecurityPolicy。
测试只在 pytest 临时目录复制并运行 demo，不修改仓库中的示例源文件。

## 测试策略

严格测试先行：

1. 先新增集成测试，引用尚不存在的示例目录，确认 RED。
2. 新增最小示例文件，使初始 pytest 失败断言通过。
3. 验证 Agent 工具顺序、FailureReport、候选源码、无 patch、失败 memory
   为空以及 trace 事件。
4. 运行 `python -m pytest -q` 完整回归。

## 文档

README 增加“analysis-only second demo”运行方式，明确它不会自动修复。
`docs/audit/PYTEST_REPAIR_STRATEGY.md` 将“增加第二个 buggy demo”标记为完成，
并保留“第二个 patch recipe”未完成状态。

## 非目标

- 不新增 discount patch recipe；
- 不修改 `FailureReport` schema；
- 不引入 RepairPlanner 新抽象；
- 不改变权限、安全、memory 或成功门禁；
- 不宣称支持通用 pytest 自动修复。
