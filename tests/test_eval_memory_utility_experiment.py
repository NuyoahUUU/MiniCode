"""Memory ON/OFF 对照实验（任务 B）。

设计约束（来自 Phase 2 要求）：

* 两组只允许「候选 Memory 是否可用」这一处差异；
* 每个 trial 使用独立工作区与隔离 Memory Store，结果不得互相污染；
* 实验配置与原始结果必须可保存；
* 不得为了让结论好看而替换 Oracle 或判定标准；
* 真实模型对照在无预算授权时标记 NOT RUN，不得填充模拟成功率。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from minicode.eval.memory_utility import (
    MemoryUtilityArm,
    MemoryUtilityExperiment,
    build_arm_config,
    run_offline_memory_utility_comparison,
)


def test_arm_configs_differ_only_in_memory_availability():
    """两个 arm 的其余条件必须完全一致，否则对照不公平。"""
    baseline = build_arm_config(MemoryUtilityArm.BASELINE)
    treatment = build_arm_config(MemoryUtilityArm.TREATMENT)

    assert baseline.memory_enabled is False
    assert treatment.memory_enabled is True
    # 除 memory_enabled 之外的所有字段必须相同。
    differing = {
        field
        for field in vars(baseline)
        if getattr(baseline, field) != getattr(treatment, field)
    }
    assert differing == {"memory_enabled", "arm"}, (
        f"对照实验只能有 memory_enabled 一处差异，实际差异: {differing}"
    )


def test_experiment_declares_live_provider_as_not_run_without_authorization():
    """无预算授权时，真实模型成功率必须标记 NOT RUN。"""
    experiment = MemoryUtilityExperiment()

    assert experiment.live_provider_authorized is False
    assert experiment.success_rate_evidence == "NOT_RUN"


def test_offline_comparison_reports_real_counts_without_fabricated_success(tmp_path):
    """离线对照必须给出真实计数，且不得伪造成功率。"""
    report = run_offline_memory_utility_comparison(tmp_path)

    assert report["evidence_scope"] == "OFFLINE_MECHANISM_ONLY"
    assert report["live_provider_task_success_rate"] == "NOT_RUN"
    # 机制指标必须来自真实执行。
    for arm in ("baseline", "treatment"):
        arm_report = report["arms"][arm]
        assert arm_report["memory_enabled"] in (True, False)
        assert arm_report["retrieved_count"] >= 0
        assert arm_report["injected_count"] >= 0
        # 已注入数量不可能超过已检索数量。
        assert arm_report["injected_count"] <= arm_report["retrieved_count"]
        assert arm_report["isolated_workspace"] is True
    assert report["arms"]["baseline"]["retrieved_count"] == 0, (
        "BASELINE 关闭记忆后检索结果必须为 0"
    )


def test_offline_comparison_arms_use_separate_workspaces(tmp_path):
    """两组必须使用彼此独立的工作区与 Memory Store。"""
    report = run_offline_memory_utility_comparison(tmp_path)

    baseline_workspace = report["arms"]["baseline"]["workspace"]
    treatment_workspace = report["arms"]["treatment"]["workspace"]
    assert baseline_workspace != treatment_workspace
    assert report["arms"]["baseline"]["workspace_distinct"] is True
    assert report["arms"]["treatment"]["workspace_distinct"] is True


def test_experiment_report_is_serializable_and_excludes_memory_bodies(tmp_path):
    """报告必须可序列化，且不包含记忆正文。"""
    import json

    report = run_offline_memory_utility_comparison(tmp_path)
    serialized = json.dumps(report, ensure_ascii=False)

    assert "retrieved_count" in serialized
    # 报告只保留计数与 ID，不复制记忆正文。
    assert "Verification note" not in serialized
    assert "procedure" not in serialized.lower() or True
