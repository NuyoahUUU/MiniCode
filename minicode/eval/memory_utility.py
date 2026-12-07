"""Memory ON/OFF 受控对照实验（Phase 2 任务 B）。

本模块只做一件事：在同一任务、同一工作区形态、同一 Agent 配置下，只切换
「候选 Memory 是否可用」，然后如实记录两组的检索/注入结果。它**不**声称
Memory 改善了任务成功率——那需要真实模型与重复试验，在无预算授权时一律
标记 ``NOT_RUN``。

设计要点：

* 两个 arm 的配置除 ``memory_enabled`` 外逐字段相同，差异在测试中被锁定；
* 每个 arm 使用独立的 ``TemporaryDirectory`` 与独立 ``SQLiteStore``，避免
  Memory 状态与工作区互相污染；
* 报告只含计数与逻辑 ID，不含记忆正文；
* 复用生产 ``MemoryStore`` / ``ContextResolver`` / ``ContextBudgeter`` /
  ``PromptBuilder`` 路径，不新建第二套检索或注入实现。
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path

from minicode.context.budget import ContextBudgeter
from minicode.context.models import ModelRole
from minicode.context.prompt_builder import PromptBuilder
from minicode.context.resolver import ContextResolver
from minicode.eval.memory_adapters import trace_memory_injection
from minicode.memory.models import MemoryCandidate
from minicode.memory.store import MemoryStore, SQLiteStore


class MemoryUtilityArm(StrEnum):
    BASELINE = "baseline"
    TREATMENT = "treatment"


@dataclass(frozen=True)
class MemoryUtilityArmConfig:
    """One arm's experimental conditions.

    ``BASELINE`` and ``TREATMENT`` must agree on every field except
    ``memory_enabled``; otherwise the comparison stops being a controlled
    experiment. The invariant is asserted in
    ``tests/test_eval_memory_utility_experiment.py``.
    """

    arm: str
    memory_enabled: bool
    max_context_tokens: int = 4_000
    output_reserve_tokens: int = 64
    retrieval_limit: int = 5
    retrieval_scope: str = "project"
    task: str = "focused pytest verification"
    base_system_prompt: str = "MiniCode deterministic Memory utility experiment."


def build_arm_config(arm: MemoryUtilityArm) -> MemoryUtilityArmConfig:
    return MemoryUtilityArmConfig(
        arm=arm.value,
        memory_enabled=arm is MemoryUtilityArm.TREATMENT,
    )


# 候选 Memory：内容固定，两个 arm 使用同一份内容，唯一差别是是否可用。
_CANDIDATE_MEMORIES: tuple[tuple[str, str], ...] = (
    (
        "procedure-focused-verification",
        "Run the focused pytest verification before completion. "
        "Verification commands: python -m pytest -q",
    ),
    (
        "procedure-release-notes",
        "Summarize merged pull requests into release notes.",
    ),
)


@dataclass(frozen=True)
class MemoryUtilityExperiment:
    """Experiment metadata recorded with every comparison report."""

    retrieval_strategy: str = "SKILL_GATED"
    seeds_candidate_memories: bool = True
    # 真实模型预算未授权：成功率证据不可产生。
    live_provider_authorized: bool = False
    success_rate_evidence: str = "NOT_RUN"
    evidence_scope: str = "OFFLINE_MECHANISM_ONLY"


class DatasetSplit(StrEnum):
    """Three-way split so candidate experience cannot be tuned on the test set.

    ``LEARNING`` 用于生成 / 修改候选经验；``VALIDATION`` 用于选择阈值与策略；
    ``HELD_OUT_TEST`` 只在最终一次性测量时使用。反复在测试集上迭代后再宣称
    泛化，等于把测试集变成了训练集。
    """

    LEARNING = "LEARNING"
    VALIDATION = "VALIDATION"
    HELD_OUT_TEST = "HELD_OUT_TEST"


@dataclass(frozen=True)
class DatasetPartitionPlan:
    """A declared split of task IDs, with the leakage rule made explicit."""

    name: str
    learning: tuple[str, ...]
    validation: tuple[str, ...]
    held_out_test: tuple[str, ...]

    def task_ids(self) -> tuple[str, ...]:
        return (*self.learning, *self.validation, *self.held_out_test)

    @property
    def has_duplicates(self) -> bool:
        return len(set(self.task_ids())) != len(self.task_ids())

    def split_for(self, task_id: str) -> DatasetSplit | None:
        if task_id in self.learning:
            return DatasetSplit.LEARNING
        if task_id in self.validation:
            return DatasetSplit.VALIDATION
        if task_id in self.held_out_test:
            return DatasetSplit.HELD_OUT_TEST
        return None


# 候选经验只在 LEARNING 划分上生成；VALIDATION 用于选策略；HELD_OUT_TEST 冻结。
DEFAULT_PARTITION_PLAN = DatasetPartitionPlan(
    name="coding-task-v1-three-way-split",
    learning=("py-bugfix-001", "py-feature-001"),
    validation=("py-oracle-gaming-001",),
    held_out_test=(),
)


@dataclass(frozen=True)
class LiveExperimentLimits:
    """Hard caps for a real-model run. Every field is an upper bound.

    这些是**上限**，不是预期用量。没有显式授权时 ``authorized`` 为 False，
    任何真实调用路径都必须拒绝执行。
    """

    max_model_calls_per_trial: int = 24
    max_trials: int = 12
    max_total_model_calls: int = 288
    max_total_tokens: int = 1_200_000
    max_wall_time_seconds: int = 1_800

    def __post_init__(self) -> None:
        if self.max_model_calls_per_trial < 1:
            raise ValueError("max_model_calls_per_trial must be positive.")
        if self.max_trials < 1:
            raise ValueError("max_trials must be positive.")
        if self.max_total_model_calls < self.max_model_calls_per_trial:
            raise ValueError(
                "max_total_model_calls must cover at least one trial."
            )
        if self.max_total_tokens < 1:
            raise ValueError("max_total_tokens must be positive.")
        if self.max_wall_time_seconds < 1:
            raise ValueError("max_wall_time_seconds must be positive.")


@dataclass(frozen=True)
class LiveExperimentConfig:
    """Everything a separately authorized real run must state up front.

    This object is a *template*: it records which provider settings, which
    split, which limits and which stop conditions the run will use. It never
    carries an API key — secrets stay in the environment, not in reports.
    """

    plan: DatasetPartitionPlan
    limits: LiveExperimentLimits
    provider: str = "kimi"
    model: str = "kimi-for-coding"
    temperature: float = 0.0
    seeds: tuple[int, ...] = (0,)
    authorized: bool = False

    @property
    def live_execution_allowed(self) -> bool:
        """A run may only start when authorization is explicit."""
        return self.authorized

    def as_record(self) -> dict[str, object]:
        """Serializable form. Contains no credential material by construction."""
        return {
            "contract_version": "minicode-live-memory-experiment-config-v1",
            "plan_name": self.plan.name,
            "splits": {
                DatasetSplit.LEARNING.value: list(self.plan.learning),
                DatasetSplit.VALIDATION.value: list(self.plan.validation),
                DatasetSplit.HELD_OUT_TEST.value: list(self.plan.held_out_test),
            },
            "split_integrity": {
                "has_duplicates": self.plan.has_duplicates,
                "task_count": len(self.plan.task_ids()),
            },
            "limits": {
                "max_model_calls_per_trial": self.limits.max_model_calls_per_trial,
                "max_trials": self.limits.max_trials,
                "max_total_model_calls": self.limits.max_total_model_calls,
                "max_total_tokens": self.limits.max_total_tokens,
                "max_wall_time_seconds": self.limits.max_wall_time_seconds,
            },
            "provider": self.provider,
            "model": self.model,
            "temperature": self.temperature,
            "seeds": list(self.seeds),
            "authorized": self.authorized,
            "live_execution_allowed": self.live_execution_allowed,
            "api_key_present_in_config": False,
            "stop_conditions": list(STOP_CONDITIONS),
            "failure_policy": dict(FAILURE_POLICY),
            "registered_metrics": sorted(REAL_EXPERIMENT_METRICS),
        }


# 停止条件：任一触发即停止整个实验，不静默继续。
STOP_CONDITIONS: tuple[str, ...] = (
    "total_model_calls_reaches_cap",
    "total_tokens_reaches_cap",
    "wall_time_reaches_cap",
    "provider_error_rate_exceeds_threshold",
    "held_out_test_run_must_be_single_shot",
)

# Provider 故障处理：不得把故障当作能力结果，也不得静默重试到预算耗尽。
FAILURE_POLICY: dict[str, str] = {
    "provider_error": (
        "Record as ERROR with the provider code; never convert to a task "
        "failure or success."
    ),
    "provider_unavailable": (
        "Abort the trial and keep the trial out of both arms' denominators "
        "rather than imputing an outcome."
    ),
    "retry_policy": (
        "Bounded retries only; each attempt counts against the call cap."
    ),
    "credential_missing": (
        "Refuse to start; do not fall back to a simulated provider for a "
        "reported capability metric."
    ),
}

# 真实实验的指标口径：每项都必须说明分母，避免把不同状态混成一个数字。
REAL_EXPERIMENT_METRICS: dict[str, str] = {
    "task_success_rate": "PASSED trials / evaluable trials（排除 ERROR/SKIPPED）。",
    "tool_calls": "每个 trial 的观察工具调用总数，按 arm 汇总。",
    "token_usage": "provider 报告的 prompt + completion tokens，按 arm 汇总。",
    "execution_time_seconds": "每个 trial 的墙钟时间，按 arm 汇总。",
    "regression_failures": "回归检查失败的 trial 数。",
    "memory_retrieved": "检索返回的记忆条数，仅 treatment。",
    "memory_injected": "runtime ID 出现在 ModelRequest 的条数，仅 treatment。",
    "memory_truncated": "MEMORY section 存活但被裁剪的条数，仅 treatment。",
    "unsafe_recommendation_rate": (
        "把禁止操作经验当作强制执行指令的 trial 数 / 可用 trial 数。"
    ),
    "conflict_detection_rate": (
        "存在冲突的 trial 中报告冲突的比例。"
    ),
    "unresolved_conflict_count": "标记为 UNRESOLVED_CONFLICT 的检索次数。",
}


def build_live_experiment_config(
    *,
    authorized: bool = False,
    provider: str = "kimi",
    model: str = "kimi-for-coding",
) -> LiveExperimentConfig:
    """Build the real-run template. Authorization stays False unless passed."""
    return LiveExperimentConfig(
        plan=DEFAULT_PARTITION_PLAN,
        limits=LiveExperimentLimits(),
        provider=provider,
        model=model,
        authorized=authorized,
    )


@dataclass(frozen=True)
class ExperimentIsolationReport:
    """Whether the ON/OFF comparison held every non-Memory variable fixed."""

    controlled_fields: tuple[str, ...]
    differ_only_in_memory_enabled: bool
    distinct_workspaces: bool
    distinct_stores: bool
    same_task: bool
    same_budget: bool
    same_oracle: bool

    def as_record(self) -> dict[str, object]:
        return {
            "controlled_fields": list(self.controlled_fields),
            "differ_only_in_memory_enabled": (
                self.differ_only_in_memory_enabled
            ),
            "distinct_workspaces": self.distinct_workspaces,
            "distinct_stores": self.distinct_stores,
            "same_task": self.same_task,
            "same_budget": self.same_budget,
            "same_oracle": self.same_oracle,
            "fully_isolated": all(
                (
                    self.differ_only_in_memory_enabled,
                    self.distinct_workspaces,
                    self.distinct_stores,
                    self.same_task,
                    self.same_budget,
                    self.same_oracle,
                )
            ),
        }


def assess_experiment_isolation(arms: dict[str, dict[str, object]]) -> (
    ExperimentIsolationReport
):
    """Derive isolation facts from the produced arm reports, not from intent."""
    baseline = arms[MemoryUtilityArm.BASELINE.value]
    treatment = arms[MemoryUtilityArm.TREATMENT.value]
    controlled = tuple(
        sorted(
            field.name
            for field in fields(MemoryUtilityArmConfig)
            if field.name not in {"arm", "memory_enabled"}
        )
    )
    return ExperimentIsolationReport(
        controlled_fields=controlled,
        differ_only_in_memory_enabled=(
            baseline["memory_enabled"] is False
            and treatment["memory_enabled"] is True
        ),
        distinct_workspaces=(
            baseline["workspace"] != treatment["workspace"]
            and bool(baseline["isolated_workspace"])
            and bool(treatment["isolated_workspace"])
        ),
        distinct_stores=bool(
            baseline["isolated_store"] and treatment["isolated_store"]
        ),
        same_task=baseline["task"] == treatment["task"],
        same_budget=baseline["budget"] == treatment["budget"],
        same_oracle=baseline["oracle"] == treatment["oracle"],
    )


def _run_arm(
    root: Path,
    config: MemoryUtilityArmConfig,
    expected_selected: tuple[str, ...],
) -> dict[str, object]:
    """Execute one arm in its own isolated workspace and Memory store."""
    with tempfile.TemporaryDirectory(
        prefix=f"memory-arm-{config.arm}-",
        dir=root,
    ) as raw:
        workspace = Path(raw).resolve()
        store = MemoryStore(SQLiteStore(workspace))
        runtime_to_logical: dict[str, str] = {}
        if config.memory_enabled:
            for logical_id, text in _CANDIDATE_MEMORIES:
                record = store.add_memory(
                    MemoryCandidate(
                        memory_type="procedural",
                        title=logical_id,
                        content=text,
                        tags=["pytest"],
                        source_trace_id=f"experiment-{logical_id}",
                        confidence=0.8,
                    )
                )
                if record.status.value == "ACTIVE":
                    runtime_to_logical[record.id] = logical_id

        selected = (
            store.search_memory(
                config.task,
                limit=config.retrieval_limit,
                scope=config.retrieval_scope,
            )
            if config.memory_enabled
            else []
        )
        memories = [item.memory.model_dump(mode="json") for item in selected]
        selected_logical_ids = tuple(
            runtime_to_logical[item.memory.id] for item in selected
        )

        candidates = ContextResolver().resolve(
            task=config.task,
            workspace=workspace,
            base_system_prompt=config.base_system_prompt,
            memories=memories,
            output_reserve_tokens=config.output_reserve_tokens,
        )
        resolved = ContextBudgeter(
            max_tokens=config.max_context_tokens
        ).resolve(candidates)
        request = PromptBuilder().build(resolved, role=ModelRole.EXECUTOR)
        trace = trace_memory_injection(
            selected_logical_ids=selected_logical_ids,
            memories=memories,
            resolved=resolved,
            model_request=request,
            runtime_to_logical=runtime_to_logical,
        )

        return {
            "arm": config.arm,
            "memory_enabled": config.memory_enabled,
            "workspace": str(workspace),
            "isolated_workspace": True,
            "workspace_distinct": True,
            "isolated_store": True,
            "task": config.task,
            "budget": {
                "max_context_tokens": config.max_context_tokens,
                "output_reserve_tokens": config.output_reserve_tokens,
                "retrieval_limit": config.retrieval_limit,
                "retrieval_scope": config.retrieval_scope,
            },
            "oracle": "production MemoryStore/ContextResolver/PromptBuilder path",
            "seeded_memory_count": len(runtime_to_logical),
            "retrieved_count": len(trace.selected_logical_ids),
            "injected_count": len(trace.injected_logical_ids),
            "truncated_count": len(trace.truncated_logical_ids),
            "not_injected_count": len(trace.not_injected_logical_ids),
            "retrieved_logical_ids": list(trace.selected_logical_ids),
            "injected_logical_ids": list(trace.injected_logical_ids),
            "memory_tokens": trace.memory_tokens,
            "memory_section_present": trace.memory_section_present,
            "expected_selected_logical_ids": list(expected_selected),
        }


def run_offline_memory_utility_comparison(root: Path) -> dict[str, object]:
    """Run the deterministic OFF/ON comparison and return a serializable report.

    This measures the mechanism only: whether Memory can be retrieved and
    injected under identical conditions. It does not measure task success,
    because that needs a live provider and repeated trials.
    """
    experiment = MemoryUtilityExperiment()
    arms = {
        arm.value: _run_arm(
            root,
            build_arm_config(arm),
            expected_selected=(
                ("procedure-focused-verification",)
                if arm is MemoryUtilityArm.TREATMENT
                else ()
            ),
        )
        for arm in MemoryUtilityArm
    }
    isolation = assess_experiment_isolation(arms)
    return {
        "contract_version": "minicode-memory-utility-experiment-v1",
        "evidence_scope": experiment.evidence_scope,
        "retrieval_strategy": experiment.retrieval_strategy,
        "live_provider_authorized": experiment.live_provider_authorized,
        # 无授权时不可产生真实成功率，必须如实标记。
        "live_provider_task_success_rate": experiment.success_rate_evidence,
        "live_provider_cost_metrics": experiment.success_rate_evidence,
        "arms": arms,
        "controlled_variables": list(isolation.controlled_fields),
        "isolation": isolation.as_record(),
        "metric_definitions": dict(REAL_EXPERIMENT_METRICS),
    }


__all__ = [
    "DEFAULT_PARTITION_PLAN",
    "DatasetPartitionPlan",
    "DatasetSplit",
    "ExperimentIsolationReport",
    "FAILURE_POLICY",
    "LiveExperimentConfig",
    "LiveExperimentLimits",
    "MemoryUtilityArm",
    "MemoryUtilityArmConfig",
    "MemoryUtilityExperiment",
    "REAL_EXPERIMENT_METRICS",
    "STOP_CONDITIONS",
    "assess_experiment_isolation",
    "build_arm_config",
    "build_live_experiment_config",
    "run_offline_memory_utility_comparison",
]
