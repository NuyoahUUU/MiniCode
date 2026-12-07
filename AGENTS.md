# Project Agent Instructions

## Scope

This file applies to the `MiniCode` project only. Do not inspect or modify sibling projects unless the user explicitly asks.

## Workflow

- Read `README.md`, `MINICODE.md`, dependency files, entrypoints, tests, and core modules before making claims.
- Prefer small, focused changes.
- Do not modify generated files, build outputs, virtual environments, dependency folders, caches, logs, or temporary files.
- For audit tasks, cite concrete files and line numbers where possible.
- Run focused tests or smoke checks when available.

## Audit Output

For project audits, report:

- Project purpose
- Tech stack
- Implemented features with code evidence
- Missing, partial, or risky areas
- Test/build status
- Resume or portfolio highlights
- Recommended next steps

## 语言与汇报规范（必须遵守）

1. 所有面向用户的自然语言回复必须使用简体中文。包括执行计划、进度更新、代码审计、问题分析、测试结果、最终报告和后续建议。
2. 可以保留英文技术术语，例如 Agent Runtime、ToolCallLedger、Checkpoint、Memory、Skill、Oracle、Regression Gate，但必须使用中文解释技术含义。
3. 代码、类名、函数名、文件路径、CLI 命令、异常码、JSON 字段等保持原样，不强制翻译。
4. 文档和报告优先使用中文标题，例如「架构审计」「问题分析」「修改内容」「测试验证」「已知限制」「下一阶段」。
5. 如果仓库已有英文文档规范，遵守文件本身的规范，但向用户汇报时仍必须使用中文。
6. 遇到错误、测试失败或设计缺陷，必须使用中文解释问题原因、影响范围、修复方式及验证结果。
7. 不允许连续输出大段英文进度信息。每完成一个阶段，用简体中文汇报阶段成果。
8. 不得为了翻译而修改已有代码标识符、协议字段或机器可读的结果格式。

该语言规范适用于后续所有开发任务，除非用户明确要求使用其他语言。
