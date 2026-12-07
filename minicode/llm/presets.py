from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


ProtocolKind = Literal["openai_compatible", "anthropic"]
AuthMode = Literal["bearer", "x_api_key", "optional_bearer"]

_REASONING_PREFIX_RE = re.compile(r"^(?:o1|o3|o4)(?:$|[-_./:])")


@dataclass(frozen=True)
class ProviderPreset:
    name: str
    aliases: tuple[str, ...]
    protocol: ProtocolKind
    default_base_url: str
    default_model: str
    auth_mode: AuthMode = "bearer"
    default_headers: tuple[tuple[str, str], ...] = ()
    requires_api_key: bool = True
    allow_local_http: bool = False
    inject_opencode_session: bool = False
    description: str = ""


BUILTIN_PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        name="opencode_go",
        aliases=("opencode",),
        protocol="openai_compatible",
        default_base_url="https://opencode.ai/zen/go/v1",
        default_model="glm-5",
        inject_opencode_session=True,
        description="OpenCode Go OpenAI-compatible gateway (auto x-opencode-session header).",
    ),
    ProviderPreset(
        name="openai",
        aliases=(),
        protocol="openai_compatible",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4.1-mini",
        description="OpenAI official /chat/completions endpoint.",
    ),
    ProviderPreset(
        name="anthropic",
        aliases=(),
        protocol="anthropic",
        default_base_url="https://api.anthropic.com",
        default_model="claude-sonnet-4-20250514",
        auth_mode="x_api_key",
        description="Anthropic native /v1/messages endpoint.",
    ),
    ProviderPreset(
        name="claude",
        aliases=("cc_vibe",),
        protocol="openai_compatible",
        default_base_url="https://api.anthropic.com/v1",
        default_model="claude-opus-5",
        description="Claude OpenAI-compatible relay (set MINICODE_LLM_PROTOCOL=anthropic for native /v1/messages).",
    ),
    ProviderPreset(
        name="deepseek",
        aliases=(),
        protocol="openai_compatible",
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        description="DeepSeek API (supports deepseek-chat and deepseek-reasoner).",
    ),
    ProviderPreset(
        name="qwen",
        aliases=("dashscope", "aliyun"),
        protocol="openai_compatible",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        description="Alibaba Cloud Bailian / DashScope Qwen compatible endpoint.",
    ),
    ProviderPreset(
        name="zhipu",
        aliases=("glm", "bigmodel"),
        protocol="openai_compatible",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4-plus",
        description="Zhipu AI BigModel GLM OpenAI-compatible endpoint.",
    ),
    ProviderPreset(
        name="kimi_code",
        aliases=("kimi",),
        protocol="openai_compatible",
        default_base_url="https://api.kimi.com/coding/v1",
        default_model="kimi-for-coding",
        description="Kimi Code dedicated coding endpoint.",
    ),
    ProviderPreset(
        name="moonshot",
        aliases=(),
        protocol="openai_compatible",
        default_base_url="https://api.moonshot.cn/v1",
        default_model="moonshot-v1-8k",
        description="Moonshot AI open platform endpoint.",
    ),
    ProviderPreset(
        name="siliconflow",
        aliases=(),
        protocol="openai_compatible",
        default_base_url="https://api.siliconflow.cn/v1",
        default_model="Qwen/Qwen2.5-Coder-32B-Instruct",
        description="SiliconFlow OpenAI-compatible inference endpoint.",
    ),
    ProviderPreset(
        name="openrouter",
        aliases=(),
        protocol="openai_compatible",
        default_base_url="https://openrouter.ai/api/v1",
        default_model="anthropic/claude-3.7-sonnet",
        default_headers=(("X-Title", "MiniCode"),),
        description="OpenRouter multi-model gateway.",
    ),
    ProviderPreset(
        name="volcengine",
        aliases=("doubao", "ark"),
        protocol="openai_compatible",
        default_base_url="https://ark.cn-beijing.volces.com/api/v3",
        default_model="doubao-1-5-pro-32k-250115",
        description="Volcengine Ark / Doubao endpoint.",
    ),
    ProviderPreset(
        name="gemini",
        aliases=("google",),
        protocol="openai_compatible",
        default_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-2.5-flash",
        description="Google Gemini OpenAI-compatible endpoint.",
    ),
    ProviderPreset(
        name="ollama",
        aliases=("vllm", "local"),
        protocol="openai_compatible",
        default_base_url="http://localhost:11434/v1",
        default_model="qwen2.5-coder:14b",
        auth_mode="optional_bearer",
        requires_api_key=False,
        allow_local_http=True,
        description="Local Ollama / vLLM server (localhost http allowed, API key optional).",
    ),
    ProviderPreset(
        name="openai_compatible",
        aliases=(),
        protocol="openai_compatible",
        default_base_url="",
        default_model="",
        allow_local_http=True,
        description="Custom OpenAI /chat/completions compatible gateway.",
    ),
    ProviderPreset(
        name="anthropic_compatible",
        aliases=(),
        protocol="anthropic",
        default_base_url="",
        default_model="",
        auth_mode="x_api_key",
        allow_local_http=True,
        description="Custom Anthropic /v1/messages compatible gateway.",
    ),
)

_PRESET_INDEX: dict[str, ProviderPreset] = {}
for _preset in BUILTIN_PROVIDER_PRESETS:
    _PRESET_INDEX[_preset.name] = _preset
    for _alias in _preset.aliases:
        _PRESET_INDEX[_alias] = _preset


def list_provider_presets() -> tuple[ProviderPreset, ...]:
    return BUILTIN_PROVIDER_PRESETS


def get_provider_preset(provider: str) -> ProviderPreset | None:
    normalized = provider.strip().lower().replace("-", "_")
    return _PRESET_INDEX.get(normalized)


def normalize_protocol(raw: str | None) -> ProtocolKind | None:
    if raw is None:
        return None
    normalized = raw.strip().lower().replace("-", "_")
    if not normalized:
        return None
    if normalized in {"openai", "openai_compatible"}:
        return "openai_compatible"
    if normalized in {"anthropic", "anthropic_compatible", "anthropic_messages"}:
        return "anthropic"
    raise ValueError(
        f"Unsupported LLM protocol {raw!r}; expected 'openai_compatible' or 'anthropic'."
    )


def is_reasoning_model(model_name: str | None) -> bool:
    if not model_name:
        return False
    lowered = model_name.strip().lower()
    tail = lowered.rsplit("/", 1)[-1]
    if _REASONING_PREFIX_RE.match(tail):
        return True
    return (
        "reasoner" in tail
        or "qwq" in tail
        or tail.endswith("-r1")
        or "-r1-" in tail
        or "thinking" in tail
    )
