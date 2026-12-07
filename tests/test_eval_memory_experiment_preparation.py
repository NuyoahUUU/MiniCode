"""实验隔离、数据集划分与真实实验配置（Phase 2.3 任务 P1）。

本文件验证真实 Memory Utility A/B 实验的**前提**是否成立：

1. 两个 arm 除 ``memory_enabled`` 外没有第二处差异；
2. 两组使用独立工作区与独立 Memory Store；
3. 数据集三向划分不重叠，且不鼓励在测试集上反复迭代；
4. 真实实验配置携带预算上限、停止条件与故障处理；
5. 无授权时不得产生任何真实模型能力指标。

排名与成功率相关的能力指标在无真实模型运行时一律保持 NOT RUN。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from minicode.cli import app
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.eval.memory_utility import (
    DEFAULT_PARTITION_PLAN,
    MemoryUtilityArm,
    FAILURE_POLICY,
    REAL_EXPERIMENT_METRICS,
    STOP_CONDITIONS,
    DatasetPartitionPlan,
    DatasetSplit,
    LiveExperimentConfig,
    LiveExperimentLimits,
    assess_experiment_isolation,
    build_arm_config,
    build_live_experiment_config,
    run_offline_memory_utility_comparison,
)


ROOT = Path(__file__).resolve().parents[1]
CODING_DATASET = ROOT / "evals" / "datasets" / "coding-task-v1"


# ---------------------------------------------------------------------------
# 实验隔离
# ---------------------------------------------------------------------------


def test_arm_configs_differ_only_in_memory_availability():
    baseline = build_arm_config(MemoryUtilityArm.BASELINE)
    treatment = build_arm_config(MemoryUtilityArm.TREATMENT)

    differing = {
        field
        for field in vars(baseline)
        if getattr(baseline, field) != getattr(treatment, field)
    }

    assert differing == {"memory_enabled", "arm"}


def test_isolated_comparison_report_proves_the_control(tmp_path):
    """隔离事实必须从真实产物推导，而不是从设计意图声明。"""
    report = run_offline_memory_utility_comparison(tmp_path)
    isolation = report["isolation"]

    assert isolation["differ_only_in_memory_enabled"] is True
    assert isolation["distinct_workspaces"] is True
    assert isolation["distinct_stores"] is True
    assert isolation["same_task"] is True
    assert isolation["same_budget"] is True
    assert isolation["same_oracle"] is True
    assert isolation["fully_isolated"] is True


def test_two_arms_use_separate_workspaces_and_stores(tmp_path):
    report = run_offline_memory_utility_comparison(tmp_path)
    arms = report["arms"]

    assert arms["baseline"]["workspace"] != arms["treatment"]["workspace"]
    assert arms["baseline"]["isolated_store"] is True
    assert arms["treatment"]["isolated_store"] is True
    assert arms["baseline"]["retrieved_count"] == 0


def test_isolation_assessment_flags_a_broken_control():
    """若某个 arm 未隔离，报告必须指出，而不是照样宣称对照有效。"""
    broken = {
        "baseline": {
            "memory_enabled": False,
            "workspace": "/same",
            "isolated_workspace": False,
            "isolated_store": False,
            "task": "t",
            "budget": {"b": 1},
            "oracle": "o",
        },
        "treatment": {
            "memory_enabled": True,
            "workspace": "/same",
            "isolated_workspace": True,
            "isolated_store": True,
            "task": "t",
            "budget": {"b": 1},
            "oracle": "o",
        },
    }

    isolation = assess_experiment_isolation(broken)

    assert isolation.distinct_workspaces is False
    assert isolation.as_record()["fully_isolated"] is False


# ---------------------------------------------------------------------------
# 数据集划分
# ---------------------------------------------------------------------------


def test_partition_has_no_overlap_between_splits():
    plan = DEFAULT_PARTITION_PLAN

    assert plan.has_duplicates is False
    combined = [*plan.learning, *plan.validation, *plan.held_out_test]
    assert len(set(combined)) == len(combined)


def test_partition_covers_the_frozen_coding_dataset_exactly():
    """划分必须使用真实存在的任务 ID，不能凭空声明。"""
    dataset = load_eval_dataset(CODING_DATASET / "manifest.json")
    real_ids = {case.case_id for case in dataset.cases}

    assert set(DEFAULT_PARTITION_PLAN.task_ids()) == real_ids


def test_split_lookup_assigns_every_task_once():
    plan = DEFAULT_PARTITION_PLAN
    assignments = [
        plan.split_for(item) for item in plan.task_ids()
    ]

    assert None not in assignments
    assert assignments.count(DatasetSplit.HELD_OUT_TEST) == len(
        plan.held_out_test
    )


def test_unknown_task_is_not_silently_assigned():
    assert DEFAULT_PARTITION_PLAN.split_for("not-a-task") is None


def test_partition_plan_detects_declared_duplicates():
    duplicated = DatasetPartitionPlan(
        name="bad",
        learning=("a",),
        validation=("a",),
        held_out_test=(),
    )

    assert duplicated.has_duplicates is True


# ---------------------------------------------------------------------------
# 真实实验配置
# ---------------------------------------------------------------------------


def test_live_config_is_unauthorized_by_default():
    config = build_live_experiment_config()

    assert config.authorized is False
    assert config.live_execution_allowed is False


def test_live_config_never_carries_credentials():
    """模板不得包含任何凭据字段或凭据形态的取值。

    断言必须能区分「凭据」与普通标识符：计划名 `...three-way-split` 内部含有
    `sk-` 子串，因此只匹配**独立成词**的 key 形态。
    """
    import re

    record = build_live_experiment_config().as_record()
    serialized = json.dumps(record, ensure_ascii=False).lower()

    assert record["api_key_present_in_config"] is False
    assert set(record) == {
        "contract_version",
        "plan_name",
        "splits",
        "split_integrity",
        "limits",
        "provider",
        "model",
        "temperature",
        "seeds",
        "authorized",
        "live_execution_allowed",
        "api_key_present_in_config",
        "stop_conditions",
        "failure_policy",
        "registered_metrics",
    }
    assert re.search(r'(?<![a-z0-9_-])sk-[a-z0-9_-]{8,}', serialized) is None
    # 唯一的例外是显式声明「配置中不含 api key」的布尔标记本身。
    declared_fields = " ".join(
        name for name in record if name != "api_key_present_in_config"
    )
    for field in ("api_key", "secret", "token", "password", "credential"):
        assert field not in declared_fields


def test_live_config_records_budget_caps_and_stop_conditions():
    record = build_live_experiment_config().as_record()

    assert record["limits"]["max_total_model_calls"] > 0
    assert record["limits"]["max_total_tokens"] > 0
    assert record["limits"]["max_wall_time_seconds"] > 0
    assert record["stop_conditions"] == list(STOP_CONDITIONS)
    assert record["failure_policy"] == FAILURE_POLICY


def test_live_config_declares_every_registered_metric():
    record = build_live_experiment_config().as_record()

    assert set(record["registered_metrics"]) == set(REAL_EXPERIMENT_METRICS)
    for definition in REAL_EXPERIMENT_METRICS.values():
        assert definition.strip()


def test_live_config_declares_splits_with_integrity():
    record = build_live_experiment_config().as_record()

    assert record["split_integrity"]["has_duplicates"] is False
    assert record["split_integrity"]["task_count"] == len(
        DEFAULT_PARTITION_PLAN.task_ids()
    )


def test_limits_reject_a_cap_smaller_than_one_trial():
    with pytest.raises(ValueError):
        LiveExperimentLimits(max_trials=2, max_total_model_calls=1)


def test_limits_reject_non_positive_values():
    with pytest.raises(ValueError):
        LiveExperimentLimits(max_total_tokens=0)
    with pytest.raises(ValueError):
        LiveExperimentLimits(max_wall_time_seconds=0)


def test_config_record_is_deterministic():
    first = build_live_experiment_config().as_record()
    second = build_live_experiment_config().as_record()

    assert first == second


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------


def test_cli_writes_config_without_authorizing_live_execution(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "memory-utility-config",
            "--workspace",
            str(workspace),
            "--output",
            "experiment-config.json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Live execution allowed: False" in result.output
    payload = json.loads(
        (workspace / "experiment-config.json").read_text(encoding="utf-8")
    )
    assert payload["authorized"] is False
    assert payload["live_execution_allowed"] is False


def test_cli_refuses_to_overwrite_an_existing_config(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    args = [
        "eval",
        "memory-utility-config",
        "--workspace",
        str(workspace),
        "--output",
        "experiment-config.json",
    ]
    CliRunner().invoke(app, args)

    second = CliRunner().invoke(app, args)

    assert second.exit_code == 2
    assert "report_output_exists" in second.output


def test_cli_rejects_output_outside_the_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    result = CliRunner().invoke(
        app,
        [
            "eval",
            "memory-utility-config",
            "--workspace",
            str(workspace),
            "--output",
            "../escaped.json",
        ],
    )

    assert result.exit_code == 2
    assert not (tmp_path / "escaped.json").exists()


def test_cli_reports_missing_workspace(tmp_path):
    result = CliRunner().invoke(
        app,
        [
            "eval",
            "memory-utility-config",
            "--workspace",
            str(tmp_path / "missing"),
            "--output",
            "experiment-config.json",
        ],
    )

    assert result.exit_code == 2
    assert "workspace_not_found" in result.output


# ---------------------------------------------------------------------------
# 能力指标边界
# ---------------------------------------------------------------------------


def test_offline_report_keeps_capability_metrics_not_run(tmp_path):
    """离线对照不得产生任何真实能力结论。"""
    report = run_offline_memory_utility_comparison(tmp_path)

    assert report["live_provider_authorized"] is False
    assert report["live_provider_task_success_rate"] == "NOT_RUN"
    assert report["live_provider_cost_metrics"] == "NOT_RUN"
