from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class HarnessSpecError(ValueError):
    """Raised when a HarnessSpec file cannot be loaded or fails validation."""


class LLMPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    top_p: float | None = Field(default=None, gt=0.0, le=1.0)
    executor_max_tokens: int | None = Field(default=None, ge=32, le=32768)
    intent_max_tokens: int = Field(default=64, ge=16, le=1024)
    memory_analysis_max_tokens: int = Field(default=768, ge=64, le=4096)
    skill_selection_max_tokens: int | None = Field(default=None, ge=16, le=2048)
    max_retries: int | None = Field(default=None, ge=0, le=5)


class ContextPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_context_tokens: int = Field(default=4000, ge=256, le=128000)
    output_reserve_tokens: int | None = Field(default=None, ge=0, le=32768)
    compression_threshold_bytes: int = Field(default=4000, ge=256, le=1_000_000)
    max_observation_bytes: int = Field(default=4000, ge=256, le=1_000_000)
    observation_retention_ratio: float = Field(default=1.0, gt=0.0, le=1.0)
    memory_retrieval_limit: int = Field(default=5, ge=0, le=50)


class ControlPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_steps: int = Field(default=10, ge=1, le=100)
    no_progress_equivalent_observations: int = Field(default=3, ge=2, le=20)
    no_progress_semantic_redundant_calls: int = Field(default=2, ge=1, le=20)
    skill_reroute_enabled: bool = True
    max_skill_reroute_attempts: int = Field(default=1, ge=0, le=5)
    stage_tool_overrides: dict[str, dict[str, list[str]]] = Field(
        default_factory=dict
    )

    @field_validator("stage_tool_overrides")
    @classmethod
    def _validate_stage_tool_overrides(
        cls,
        value: dict[str, dict[str, list[str]]],
    ) -> dict[str, dict[str, list[str]]]:
        normalized: dict[str, dict[str, list[str]]] = {}
        for skill_name, stage_map in value.items():
            if not isinstance(skill_name, str) or not skill_name.strip():
                raise ValueError("stage_tool_overrides skill key must be non-empty.")
            normalized_stages: dict[str, list[str]] = {}
            for stage_id, tools in stage_map.items():
                if not isinstance(stage_id, str) or not stage_id.strip():
                    raise ValueError(
                        "stage_tool_overrides stage_id must be non-empty."
                    )
                normalized_tools: list[str] = []
                for tool_name in tools:
                    if not isinstance(tool_name, str) or not tool_name.strip():
                        raise ValueError(
                            "stage_tool_overrides tool name must be non-empty."
                        )
                    normalized_tools.append(tool_name.strip())
                normalized_stages[stage_id.strip()] = normalized_tools
            normalized[skill_name.strip()] = normalized_stages
        return normalized


class PromptPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    base_system_prompt: str | None = None
    base_system_append: str = ""
    reflection_prompt_template: str | None = None
    mutation_prompt_template: str | None = None


class HarnessSpec(BaseModel):
    """Typed, serializable configuration for MiniCode's Agent Harness."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    name: str = "default"
    description: str = "Default MiniCode harness matching baseline v1/v2 behavior."
    llm: LLMPolicy = Field(default_factory=LLMPolicy)
    context: ContextPolicy = Field(default_factory=ContextPolicy)
    control: ControlPolicy = Field(default_factory=ControlPolicy)
    prompt: PromptPolicy = Field(default_factory=PromptPolicy)

    def canonical_policy_payload(self) -> dict[str, Any]:
        """Return only policy fields used to compute spec_hash (excluding name/description)."""
        return {
            "schema_version": self.schema_version,
            "llm": self.llm.model_dump(mode="json"),
            "context": self.context.model_dump(mode="json"),
            "control": self.control.model_dump(mode="json"),
            "prompt": self.prompt.model_dump(mode="json"),
        }

    @property
    def spec_hash(self) -> str:
        encoded = json.dumps(
            self.canonical_policy_payload(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            indent=indent,
            sort_keys=True,
            ensure_ascii=False,
        )


def default_harness() -> HarnessSpec:
    return HarnessSpec()


def load_harness_spec(path: Path) -> HarnessSpec:
    resolved = path.expanduser()
    if not resolved.exists() or not resolved.is_file():
        raise HarnessSpecError(f"Harness config file not found: {resolved}")
    try:
        raw_text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise HarnessSpecError(f"Failed to read harness config {resolved}: {exc}") from exc
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise HarnessSpecError(
            f"Invalid JSON in harness config {resolved}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise HarnessSpecError(
            f"Harness config {resolved} must contain a JSON object."
        )
    try:
        return HarnessSpec.model_validate(payload)
    except ValidationError as exc:
        raise HarnessSpecError(
            f"Invalid HarnessSpec in {resolved}: {exc}"
        ) from exc


def save_harness_spec(spec: HarnessSpec, path: Path) -> Path:
    resolved = path.expanduser()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    resolved.write_text(spec.to_json() + "\n", encoding="utf-8")
    return resolved
