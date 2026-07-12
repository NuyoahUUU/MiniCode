# Pytest Repair 通用化评估

日期：2026-07-06

## 当前问题

当前 `fix_pytest` 闭环能稳定演示，但修复策略仍是 demo-oriented：

- `PytestFailureAnalyzer` 已接入失败 `run_tests` 结果，结构化报告会写入
  `ToolResult.data["failure_reports"]` 和独立的
  `pytest_failure_analyzed` trace 事件
- `RuleBasedLLM` 已根据 FailureReport 读取候选测试文件，并结合失败测试体的
  import/调用标识符通过 `grep_code` 定位候选源码
- patch search/replace 固定为 `len(values) + 1` -> `len(values)`
- 成功条件原先只看 agent 是否产出 final answer，已在本轮修复为最后一次 `run_tests` 必须通过

因此它可以作为 Runtime 闭环 demo，但不能宣称“通用自动修复任意 pytest 失败”。

## 建议目标

把 pytest repair 拆成三层，保持离线可运行：

1. `FailureAnalyzer`
   - 从 pytest 输出中解析失败测试名、文件、行号、异常类型、断言摘要
   - 输出结构化 `FailureReport`

2. `RepairPlanner`
   - 根据 `FailureReport` 选择候选源码文件
   - 优先使用 traceback 文件、测试 import、函数名 grep、git diff 相关文件
   - 输出候选读取文件和 patch plan

3. `PatchStrategy`
   - 保留安全的 search/replace patch preview/apply
   - 先实现少量规则策略：off-by-one、缺少边界判断、明显常量错误、导入路径错误
   - 未来外部 LLM adapter 只负责生成 patch proposal，不绕过权限审查和验证

## Agent Loop 成功条件

pytest repair 的成功语义应保持严格：

- 至少执行过一次 `run_tests`
- 如果执行了 patch apply，必须再次执行 `run_tests`
- 最后一次 `run_tests` 必须 `ok=True`
- `max_steps` 耗尽、缺失验证或最终验证失败都应 `success=False`
- 失败任务只写 trace，不写长期 memory

本轮已实现最后两条关键约束。

## 小步演进计划

1. 新增 `minicode/repair/pytest_analyzer.py`
   - 输入 `ToolResult` 或 pytest 文本
   - 输出失败测试、文件、行号、错误摘要
   - 加单元测试覆盖当前 demo 输出
   - 状态：已完成并接入 Agent loop；失败报告可供 RuleBasedLLM 消费且可在
     trace 中审计

2. 改造 `RuleBasedLLM._next_fix_pytest_response`
   - 先基于 `FailureReport` 选择读取文件
   - 找不到候选文件时只输出分析报告，不生成 patch
   - 状态：已完成前半段接入；当前只选择首个失败报告和首个非测试 Python
     源码候选

3. 增加第二个 buggy demo
   - 使用不同包名、不同函数名、不同断言内容
   - 验证策略不是只服务 `buggy_math/calculator.py`
   - 状态：已新增 `examples/buggy_discount_project`，覆盖不同包名与函数名；
     Analyzer 和源码定位可找到 `pricing/discount.py`，但不生成 patch

4. 抽出 patch recipe
   - 当前 average 修复作为一个 recipe
   - 新 demo 增加第二个 recipe
   - 保持所有写操作继续走 `apply_patch` + `--yes`
   - 状态：未开始；discount demo 当前刻意保持 analysis-only

## 当前实际流程

```text
run_tests
-> PytestFailureAnalyzer + pytest_failure_analyzed trace
-> list_files
-> read candidate test file
-> grep candidate source definition
-> read candidate source file
-> existing average patch recipe (demo match only)
-> run_tests verification
```

找不到有效测试文件、grep 不到非测试源码、或源码不匹配当前 demo recipe 时，
流程只输出包含 FailureReport 和候选状态的分析报告，不调用 `apply_patch`。
首轮测试仍失败且没有通过的最终复测，因此运行保持 `success=False`，只写 trace，
不写长期 memory。

## 暂不做

- 不引入向量数据库
- 不让 RuleBasedLLM 猜测复杂业务逻辑
- 不绕过 permission review
- 不宣称生产级自动修复
- 不在本阶段接入真实 OpenAI/Claude/Ollama API
