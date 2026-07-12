# PytestFailureAnalyzer 接入 fix_pytest 前半段设计

日期：2026-07-10

## 目标

在不改变现有 patch recipe 的前提下，将 `PytestFailureAnalyzer` 接入
`fix_pytest` 的失败理解与源码定位阶段，使流程从固定读取源码演进为：

```text
run_tests
-> analyze failure + trace
-> list_files
-> read candidate test file
-> grep candidate source
-> read candidate source
-> existing demo patch recipe
-> run_tests verification
```

MiniCode 继续保持本地、离线优先、实习生级 AI Coding Agent Runtime 原型定位，
不扩展为通用 pytest 自动修复器。

## 方案与边界

采用 Agent loop 分析、`RuleBasedLLM` 消费结构化结果的方案：

1. 首个失败的 `run_tests` 工具结果返回后，Agent loop 调用
   `PytestFailureAnalyzer`。
2. 分析结果以字典列表写入该 `ToolResult.data["failure_reports"]`，供后续
   query loop 决策使用。
3. 同时写入独立的 `pytest_failure_analyzed` trace 事件，payload 包含 step、
   tool name 和结构化 reports。
4. `RuleBasedLLM` 不重复解析 pytest 文本，只从既有步骤读取 reports。

不新增 Analyzer 工具，不增加新的权限类型，不改变 `FailureReport` schema，
不抽象或扩展 patch recipe。

## 候选文件定位

### 测试文件

`RuleBasedLLM` 在 `list_files` 后读取首个有效 `FailureReport.file_path`：

- 路径必须出现在 `list_files` 的结构化 `files` 列表中；
- 读取继续通过现有 `read_file` 工具和 PermissionBroker；
- 路径缺失或不在 workspace 文件列表中时停止修复，只输出分析报告。

### 源码文件

读取候选测试文件后，从其内容中保守提取导入符号，并结合
`FailureReport.assertion_summary` 中的调用标识符构造 grep pattern。优先搜索
函数或类定义，例如 `def average`，并排除当前测试文件自身。

`grep_code` 的结构化 `matches` 是候选源码的唯一依据。首个非测试 Python 文件
作为候选源码；没有命中时停止修复，只输出分析报告。`fix_pytest` 内置 skill 的
工具清单补充 `grep_code`，权限仍为现有只读审查。

当前 demo 只有在候选源码等于 `buggy_math/calculator.py` 时，才继续原有
`average()` search/replace patch recipe。其他候选源码只产生分析报告，不猜测补丁。

## 失败与成功语义

以下任一情况均不调用 `apply_patch`：

- Analyzer 没有生成 FailureReport；
- FailureReport 没有有效测试文件路径；
- 候选测试文件不在 workspace 文件列表中；
- 测试文件无法提供可用搜索标识符；
- grep 找不到非测试源码；
- 候选源码不匹配当前 demo recipe。

这类运行输出结构化分析报告。首轮 `run_tests` 已失败且没有成功复测，因此现有
Agent 关键验证门禁会令运行保持 `success=False`。失败运行只写 trace，不写长期
memory。

当前 demo 应保持以下成功条件：应用 patch 后必须再次执行 `run_tests`，且最后一次
结果 `ok=True`，否则 `success=False`。

## 安全模型

所有工具调用继续经过 `PermissionBroker`、`RiskClassifier` 和
`SecurityPolicy`：

- `list_files`、`read_file`、`grep_code` 为受审查的只读操作；
- patch preview 为只读审查；
- workspace patch apply 仍要求显式 approval；
- `run_tests` 仍按安全命令审查；
- 不直接读取 workspace 外路径或敏感路径。

Analyzer 只处理已有 `run_tests` 文本，不新增文件访问能力。

## 测试策略

严格使用测试先行：

1. 新增失败测试，断言失败 pytest 结果被写入
   `ToolResult.data["failure_reports"]`，且 trace 包含
   `pytest_failure_analyzed`。
2. 更新 demo 集成测试，断言工具顺序至少包含
   `run_tests -> list_files -> read_file(test) -> grep_code -> read_file(source)`，
   然后才允许 patch preview/apply；最终仍为 `4 passed`。
3. 新增无源码候选测试，断言不调用 `apply_patch`、运行失败、分析报告包含
   FailureReport、SQLite memory 为空、trace 保留分析事件。
4. 每个红绿循环运行聚焦测试；完成后运行 `python -m pytest -q`。

## 修改范围

预计只修改：

- `minicode/agent/loop.py`：分析失败测试、附加结构化数据、写 trace；
- `minicode/llm/fake.py`：按 FailureReport 驱动测试文件与源码候选定位；
- `minicode/skills/builtin.py`：为 `fix_pytest` 声明 `grep_code`；
- `tests/test_fix_pytest_demo.py`：接入链路、trace 和无候选场景测试；
- 必要时 `tests/test_pytest_analyzer.py`：仅补解析边界测试；
- `README.md` 与 `docs/audit/PYTEST_REPAIR_STRATEGY.md`：同步实际流程与限制。

不修改生成文件、缓存、build/dist、虚拟环境、示例项目原始 bug，也不引入新依赖。
