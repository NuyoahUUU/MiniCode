from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from minicode.harness.spec import HarnessSpec


class ArchiveEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidate_id: str
    run_id: str
    parent_id: str | None = None
    generation: int = Field(ge=0)
    benchmark_id: str
    mode: Literal["code", "meta-harness"] = "code"
    code_diff: str = ""
    code_sha256: str
    harness_spec_hash: str
    train_score: float = Field(ge=0.0)
    holdout_score: float | None = Field(default=None, ge=0.0)
    latency_ms: float = Field(ge=0.0)
    token_cost: str = "0"
    total_tokens: int = Field(default=0, ge=0)
    verdict: str
    trace_ref: str = ""
    hypothesis_json: str = "{}"
    metrics_json: str = "{}"
    created_at: str


class ImprovementHypothesis(BaseModel):
    model_config = ConfigDict(frozen=True)

    target_strategy: str
    diagnosis: str
    proposed_change: str
    expected_effect: str
    risk_notes: str = ""
    bottleneck_instances: tuple[str, ...] = ()


class EvolutionConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    workspace: Path
    benchmark_id: str = "opt-scheduling-v1"
    generations: int = Field(default=15, ge=1, le=200)
    budget_usd: Decimal = Field(default=Decimal("2.0"), gt=Decimal("0"))
    max_tokens: int = Field(default=500_000, ge=100)
    max_model_calls: int = Field(default=200, ge=1)
    timeout_seconds: float = Field(default=1800.0, gt=0.0)
    seed: int = 42
    offline: bool = False
    mode: Literal["code", "meta-harness"] = "code"
    stagnation_patience: int = Field(default=3, ge=1, le=50)
    stagnation_temp_step: float = Field(default=0.2, gt=0.0, le=1.0)
    max_temperature: float = Field(default=1.2, gt=0.0, le=2.0)
    max_stagnation_escalations: int = Field(default=2, ge=0, le=10)
    elite_ratio: float = Field(default=0.5, ge=0.0, le=1.0)
    pareto_ratio: float = Field(default=0.3, ge=0.0, le=1.0)
    oracle_timeout_seconds: float = Field(default=15.0, gt=0.0, le=300.0)
    harness: HarnessSpec | None = None


class EvolutionRunSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    benchmark_id: str
    mode: Literal["code", "meta-harness"] = "code"
    generations_completed: int = Field(ge=0)
    total_candidates: int = Field(ge=1)
    baseline_train_score: float = Field(ge=0.0)
    baseline_holdout_score: float = Field(ge=0.0)
    best_candidate_id: str
    best_train_score: float = Field(ge=0.0)
    best_holdout_score: float | None = Field(default=None, ge=0.0)
    best_train_makespan_gain_pct: float = 0.0
    best_holdout_makespan_gain_pct: float | None = None
    best_harness_spec_hash: str
    best_harness_path: str | None = None
    baseline_pass_rate: float | None = None
    best_pass_rate: float | None = None
    pareto_candidate_ids: tuple[str, ...] = ()
    total_token_cost: str = "0"
    total_tokens: int = Field(default=0, ge=0)
    stopped_reason: str = "completed"
    early_stopped: bool = False
    budget_exhausted: bool = False
    temperature_escalations: int = Field(default=0, ge=0)
