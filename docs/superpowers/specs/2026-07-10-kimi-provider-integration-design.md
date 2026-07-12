# Kimi Provider Integration Design

日期：2026-07-10

## 目标

在不破坏离线 demo 的前提下，为 MiniCode 增加可选的 Kimi Code OpenAI-compatible
provider。工作区没有启用外部模型时继续使用 `RuleBasedLLM`；Kimi 网络或响应失败时，按配置
回退到 `RuleBasedLLM`，所有 ToolCall 仍经过现有 stage、permission、schema、trace 和 quality
gate。

## 已确认事实

- 用户现有 API Key 在 `https://api.kimi.com/coding/v1` 与模型 `kimi-for-coding` 上返回 HTTP 200；
- 同一个 Key 配合 `https://api.moonshot.cn/v1` 返回 HTTP 401，因为 Kimi Code 与开放平台的
  Key/endpoint 不可混用；
- 当前 RuntimeSession 固定实例化 `RuleBasedLLM`，没有读取 `MINICODE_LLM_*`；
- 外部 adapter 只有 `NotImplementedError` 占位；
- 直接导入 `RuntimeSession` 会因 package `__init__` 的 eager import 触发循环导入。

## 方案选择

### 方案 A：在 RuntimeSession 中直接写 urllib 请求

改动少，但配置、HTTP、响应解析和 fallback 全部耦合到 composition root，无法单测，也会让
Session 承担业务逻辑。拒绝。

### 方案 B：新增 provider-neutral settings/factory、Kimi adapter 和 fallback wrapper

配置、provider、HTTP transport、响应解析、fallback 各有独立职责；RuntimeSession 只装配。
不增加第三方依赖，可用注入 transport 做离线测试。采用此方案。

### 方案 C：引入 OpenAI SDK

tool calling 适配更省代码，但为单一 provider 增加依赖和版本面，不符合当前标准库优先边界。
本轮不采用。

## 组件设计

### `minicode/llm/config.py`

`LLMSettings` 从 workspace `.env.local` 和 process environment 读取配置，process environment
优先。解析过程不执行 shell、不插值、不打印 API Key；Key 使用 Pydantic `SecretStr`。

字段：enabled、provider、api_key、base_url、model、timeout_seconds、max_retries、max_tokens、
fallback。

### `minicode/llm/kimi.py`

`KimiAdapter` 实现 `BaseLLM.next_response()`：

1. 将 MiniCode tool spec 转成 OpenAI function tool schema；
2. 发送 task、runtime context 和 tools；
3. 只读取首个 tool call，JSON 参数解析为 `ToolCall`；
4. 无 tool call 时把 message content 作为 final answer；
5. 不保存或暴露 reasoning content；
6. 401/403/400 等非瞬时错误直接失败；429/5xx/timeout 按 max_retries 重试；
7. 错误信息在进入 trace 前清除 API Key。

HTTP transport 是可注入 callable，pytest 不访问真实网络。

### `minicode/llm/factory.py`

`create_llm(settings)`：

- disabled/rule_based -> `RuleBasedLLM`；
- kimi/kimi_code/moonshot -> `KimiAdapter`；
- fallback=rule_based -> 用 `FallbackLLM` 包装；
- enabled 但缺少 key/base/model -> 启动时明确报配置错误；
- 未知 provider -> fail closed。

### Runtime 与 Trace

RuntimeSession 保存 `llm_settings`，Agent 只依赖 `BaseLLM`。Runtime session trace 增加 provider、
model 和 fallback，但不包含 key。`LLMResponse` 增加可选 provider/model/fallback metadata，使单次
API 回退可审计。

### CLI

- `minicode llm status`：显示脱敏配置和实际 adapter 类型；
- `minicode llm smoke`：直接调用主 Kimi adapter，不允许 fallback 掩盖错误，输出 provider/model、
  reply、finish metadata，不输出 key。

### 循环导入

把 `minicode.agent` 和 `minicode.runtime` 的 eager package exports 改为 lazy `__getattr__`，保持
现有 `from minicode.agent import Agent` API，同时允许独立导入 `RuntimeSession`。

## 安全边界

- `.env.local` 必须被 gitignore；仓库只新增 `.env.example`；
- API Key 不进入 Pydantic dump、CLI、trace、异常文本或测试 fixture；
- Kimi 只能提出 ToolCall，不能直接访问文件或 subprocess；
- provider 错误不能绕过 collaboration/permission；
- live smoke 是显式 CLI 命令，pytest 始终离线；
- 本轮只支持 OpenAI-compatible 非流式调用，不实现 streaming 或并行 tool calls。

## 验收

- 配置解析、环境覆盖、SecretStr、错误配置均有测试；
- tool call、final answer、invalid response、retry、fallback 均有离线测试；
- RuntimeSession 根据 `.env.local` 选择 Kimi wrapper；
- 直接导入 RuntimeSession 不再循环；
- `python -m pytest -q` 全部通过；
- `make demo` 继续离线使用 RuleBasedLLM 并通过；
- `python -m minicode llm smoke --workspace .` 对真实 Kimi 返回成功；
- README 和面试文档明确“可选真实 Kimi + 离线 fallback”，不再宣称只有 adapter 占位。
