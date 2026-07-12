# MiniCode 七天掌握计划

目标不是七天背完文档，而是做到：能脱稿画架构、能沿代码追踪一次 run、能解释失败路径、能
现场演示，并能对所有边界诚实作答。每天建议 60–90 分钟。

## 第 1 天：项目边界与总架构

阅读：`README.md`、`MINICODE.md`、技术手册第 1–7 节和 `minicode/runtime/session.py`。

练习：

1. 写下“项目是什么、为什么做、没有做什么”各三句话；
2. 不看文档画总体架构图；
3. 口述 RuntimeSession 创建的主要服务；
4. 分别用 30 秒和 90 秒介绍项目。

验收：不能把 RuleBasedLLM 说成真实模型，不能把项目说成 Claude Code 平替。

## 第 2 天：Query Loop 与 ToolUse

阅读：`minicode/agent/models.py`、`loop.py`、`minicode/llm/base.py`、`fake.py`、
`minicode/tools/base.py`、`registry.py`、`tests/test_agent.py` 和 `test_tools.py`。

练习：

1. 从 task 开始画出一轮循环；
2. 手写 ToolCall、ToolResult、AgentStep、AgentRun 的职责；
3. 解释 final answer 与 success 的区别；
4. 找出 max steps 失败路径。

验收：能解释为什么模型不能直接调用 Python 函数。

## 第 3 天：Skill、Context、Artifact

阅读：`minicode/skills/`、`.minicode/skills/*/SKILL.md`、`minicode/context/`、
`tests/test_skills.py`、`test_context_builder.py` 和 `test_artifacts.py`。

练习：

1. 说出 Skill、Tool、Agent 的区别；
2. 给一个中文任务手工判断它为何命中 fix_pytest；
3. 画双层压缩；
4. 解释 artifact id 如何从 ToolResult 连回原始文本。

验收：能说出字符预算的局限以及 token-aware 的演进方法。

## 第 4 天：Security、Permission、Collaboration

阅读：`minicode/security/`、`minicode/runtime/permissions.py`、
`minicode/collaboration/`、`tests/test_security.py` 和 `tests/test_collaboration.py`。

练习：

1. 画 stage → permission → schema → execute；
2. 说出五个 ToolMetadata profile；
3. 解释 fail closed；
4. 分别举出路径越界、敏感读取、危险命令、未审批写入的拒绝例子；
5. 解释为什么 Collaboration 不是多 Agent。

验收：不能把应用层 policy 说成 OS sandbox；能解释 `.minicode` runtime-owned writes 与源码写入
审批的区别，并能指出 blocklist、显式解释器和环境变量是当前安全边界。

## 第 5 天：Pytest Repair 闭环

阅读：`minicode/repair/pytest_analyzer.py`、`minicode/agent/loop.py` 中 fix_pytest 分支、
`tests/test_pytest_analyzer.py`、`tests/test_fix_pytest_demo.py` 和两个 `examples/buggy_*` fixture。

练习：

1. 背出九个工具调用和四个 gate；
2. 沿 trace 说出 Analyzer 在哪一步工作；
3. 对比 calculator repair 与 discount analysis-only；
4. 解释找不到源码、初始已通过、最终未验证三条失败路径。

验收：能明确 locator 的通用程度高于 patch recipe。

## 第 6 天：Trace、Memory 与测试证据

阅读：`minicode/trace/logger.py`、`minicode/memory/`、`minicode/runtime/models.py` 中
SQLite schema、`tests/test_memory.py` 和 `docs/audit/RESUME_EVIDENCE_MATRIX.md`。

练习：

1. 列出 SQLite 五张表；
2. 解释 Trace、Artifact、Memory 的生命周期差异；
3. 解释为什么失败只写 trace；
4. 找出 memory code-fact filtering 的测试；
5. 为五条简历 bullet 各指出代码与测试证据。

验收：不能把 JSONL Trace 说成严格 event-sourcing replay。

## 第 7 天：完整模拟面试与演示

执行：

1. 运行 `python -m pytest -q`；
2. 运行 `make demo` 或 README 中等价命令；
3. 先做 90 秒 pitch，再做 10 分钟白板讲解；
4. 随机抽取面试手册 20 个 Q&A，限制每题 60 秒；
5. 演示一次成功 repair 和一次 analysis-only；
6. 最后回答“最大技术债、下一步、为什么不用框架”。

评分表：

| 项目 | 0 分 | 1 分 | 2 分 |
| --- | --- | --- | --- |
| 架构 | 只能背模块名 | 能讲主链路 | 能讲主链路和失败路径 |
| 证据 | 没有证据 | 能指代码 | 能指代码、测试和 trace |
| 边界 | 有夸大 | 被问后承认 | 主动说明并给出演进方案 |
| Demo | 只展示结果 | 能解释步骤 | 能解释每个控制点 |
| 深挖 | 只讲 what | 能讲 how | 能讲 why、tradeoff、failure |

总分 8 分以上再把项目作为主项目讲；低于 8 分就回到对应模块重读和口述。

## 每次复习都用的五个问题

对任意模块都回答：

1. 它的输入和输出是什么？
2. 它为什么不能由相邻模块兼任？
3. 它失败时谁负责停止流程？
4. 它在 trace 或 SQLite 留下什么证据？
5. 对应哪一个自动化测试？

能把这五个问题回答完整，就达到了“理解代码”而不是“记住名词”。
