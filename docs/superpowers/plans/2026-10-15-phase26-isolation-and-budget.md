# Phase 2.6 安全隔离与预算实施计划

目标：以最小改动补齐可验证的隔离与预算基础，保留未提交成果、冻结评测资产和 Live 默认拒绝。
架构：现有 Runtime/ToolCallLedger/CodingEvalRunner 保持单一路径；增加显式容器 Sandbox、独立 SQLite Experiment Budget Ledger 和准入检查。默认 authorized=false，不进行付费调用。

## 执行边界

- 当前 release/v1，HEAD ffe0b136；已有大量 Phase 2.4/2.5 修改，逐文件增量编辑，不暂存或提交。
- 不改变冻结 Oracle、Baseline、Policy、Gold，不新增 Agent/Memory 能力。
- Docker 使用不可变镜像 ID、非 root、只读根文件系统、独立 tmpfs、无网络、无额外 capability、无宿主 HOME/socket/key 挂载；只暴露经过校验的任务文件。
- 本地预算约束不是 Provider 账单硬上限。价格缺失、请求上界缺失、Usage 未知或恢复不确定时 fail closed。

## 任务与验收

- [x] 基线：完整 pytest；模拟秘密复现已有 subprocess 可读宿主机风险；记录 Docker 能力。
- [x] Sandbox：先新增真实容器测试（合法读/pytest、越界/穿越/symlink、Python/Shell、模拟凭据、网络、回收、timeout），观察失败；再实现 minicode/execution/container.py 与最小运行镜像配置。工具入口保持默认拒绝，全部未迁移入口在准入中可见。
- [x] Ledger：tests/test_experiment_budget.py 先验证原子预留、三级 Token、共享费用/calls/deadline、幂等、跨连接/进程、崩溃未知 Usage。实现 minicode/runtime/experiment_budget.py；采用 BEGIN IMMEDIATE，稳定 request ID，事件与状态同事务。
- [x] Gateway：接入现有 Kimi/Claude transport 重试边界，序列化请求字节保守上界只作为显式配置契约，未知 Provider 上界拒绝；支持 Usage 正规化，缺失/异常保留预留、停止后续请求；stream 单次结算。
- [x] Pilot：扩展现有配置（price snapshot、sandbox、request bound、strict cap），Smoke 默认未授权；新增准入状态报告、全实验调用/时间/Token/费用控制和未执行 schedule 记录，复用既有 Runner，不创建第二套 Coding Runtime。
- [x] 回归：Sandbox/Token/Cost/Recovery、offline_plan、ToolCallLedger/Checkpoint、Memory Suite、双 Coding Gate、完整 pytest、make ci；校验冻结资产摘要与 git diff --check。
- [x] 文档：中文验收报告逐项区分 PASS/FAIL/NOT_VERIFIED/NOT_APPLICABLE；证据不足维持 NOT_READY，不调用付费模型。
