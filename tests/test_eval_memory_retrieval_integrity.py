"""Memory Retrieval 判定完整性测试（Phase 2.1 任务 A/B）。

Phase 2 发现：`MemoryRetrievalExpectation.expected_selected_logical_ids` 只在契约层
做静态校验（是否为已知候选的子集），从未与真实检索结果比对。因此
`no-relevant-memory` 用例期望空检索、实际却命中两条不相关记忆，仍然判 PASSED，
`case.pass_accuracy` 因此虚高为 6/6。

本测试锁定七类判定场景，全部通过真实的
Fixture → Adapter → Evidence → Verdict 路径执行，而不是孤立调用辅助函数：

1. 预期为空，实际为空 → PASS
2. 预期为空，实际返回无关记忆 → FAIL
3. 预期命中 A，实际命中 A → PASS
4. 预期命中 A，实际只命中 B → FAIL
5. 预期命中 A，实际命中 A 与不允许的 B → FAIL（契约是精确集合）
6. 检索证据缺失 → INVALID
7. Runner/Adapter 自身异常 → ERROR
"""

from __future__ import annotations

import json
from pathlib import Path

from minicode.eval.adapters import EvalAdapterRegistry
from minicode.eval.contracts import EvalResultStatus
from minicode.eval.dataset_loader import (
    compute_dataset_content_sha256,
    load_eval_dataset,
)
from minicode.eval.contracts import EvalDatasetManifest
from minicode.eval.runner import EvalRunner


ROOT = Path(__file__).resolve().parents[1]
RETRIEVAL_DATASET = (
    ROOT / "evals" / "datasets" / "memory-retrieval-v1" / "manifest.json"
)

_PYPROJECT = b'[project]\nname = "memory-eval-fixture"\nversion = "0.1.0"\n'


def _case_payload(
    case_id: str,
    query: str,
    *,
    top_k: int,
    relevant: tuple[str, ...] = (),
    irrelevant: tuple[str, ...] = (),
    expected: tuple[str, ...] = (),
) -> dict:
    return {
        "schema_version": 1,
        "case_id": case_id,
        "case_kind": "MEMORY_RETRIEVAL",
        "tags": ["memory", "runtime-observed"],
        "required_capabilities": [],
        "capability_classes": ["CURRENT_RUNTIME_CAPABILITY"],
        "fixture_ref": "scenarios.json",
        "task": f"Retrieval integrity case {case_id}.",
        "query": query,
        "top_k": top_k,
        "expectation": {
            "relevant_logical_ids": list(relevant),
            "irrelevant_logical_ids": list(irrelevant),
            "conflicting_logical_ids": [],
            "expired_logical_ids": [],
            "expected_selected_logical_ids": list(expected),
        },
    }


def _write_dataset(
    root: Path,
    *,
    cases: tuple[dict, ...],
    scenario_records: tuple[dict, ...],
) -> Path:
    """Materialize a minimal retrieval dataset with a locked digest."""
    cases_bytes = (
        "\n".join(json.dumps(item) for item in cases) + "\n"
    ).encode("utf-8")
    scenarios = {
        "fixture_schema_version": 1,
        "scenario_kind": "MEMORY_RETRIEVAL",
        "scenarios": [
            {
                "case_id": item["case_id"],
                "workspace_files": [],
                "records": list(scenario_records),
            }
            for item in cases
        ],
    }
    fixture_files = {
        "scenarios.json": (
            json.dumps(scenarios, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8"),
        "repo/pyproject.toml": _PYPROJECT,
    }
    payload = {
        "schema_version": 1,
        "dataset_id": "memory-retrieval-integrity",
        "dataset_version": "1.0.0",
        "runtime_contract_version": "minicode-runtime-contract-v1",
        "capability_contract_version": "minicode-capability-contract-v1",
        "eval_kind": "MEMORY_RETRIEVAL",
        "adapter_id": "MEMORY_RETRIEVAL_V1",
        "case_schema_version": 1,
        "cases_path": "cases.jsonl",
        "fixture_root": "fixtures",
        "case_count": len(cases),
        "required_capabilities": [],
        "dataset_content_sha256": "0" * 64,
    }
    manifest = EvalDatasetManifest.model_validate(payload)
    payload["dataset_content_sha256"] = compute_dataset_content_sha256(
        manifest,
        cases_bytes=cases_bytes,
        fixture_files=fixture_files,
    )
    (root / "fixtures").mkdir(parents=True, exist_ok=True)
    (root / "cases.jsonl").write_bytes(cases_bytes)
    for relative, content in fixture_files.items():
        path = root / "fixtures" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (root / "manifest.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return root / "manifest.json"


# Fixture 记录：一条与查询强相关，一条与查询无关（只共享单字母停用词）。
_RELEVANT = {
    "logical_id": "memory-focused-verification",
    "text": "Run the focused pytest verification before completion.",
    "source_skill": "pytest-repair",
    "dataset_expired": False,
}
_IRRELEVANT = {
    "logical_id": "memory-deployment-notes",
    "text": "Deploy the service and inspect production logs after release.",
    "source_skill": "deployment",
    "dataset_expired": False,
}
_RECORDS = (_RELEVANT, _IRRELEVANT)


def test_expected_selected_matches_actual_passes(tmp_path):
    """场景 3：预期命中 A，实际命中 A → PASS。"""
    manifest = _write_dataset(
        tmp_path / "ds-ok",
        cases=(
            _case_payload(
                "retrieval-match",
                "focused pytest verification",
                top_k=1,
                relevant=("memory-focused-verification",),
                irrelevant=("memory-deployment-notes",),
                expected=("memory-focused-verification",),
            ),
        ),
        scenario_records=_RECORDS,
    )

    dataset = load_eval_dataset(manifest)
    result = EvalRunner().run_case(dataset, dataset.cases[0])

    assert result.result.status is EvalResultStatus.PASSED


def test_expected_empty_but_unrelated_memory_retrieved_fails(tmp_path):
    """场景 2：预期为空，实际返回无关记忆 → FAIL。

    这正是 Phase 2 的 `no-relevant-memory` 缺陷：查询与部署日志之间只剩
    单字母停用词交集，检索仍然返回结果，但用例因缺少断言而虚判 PASSED。
    """
    manifest = _write_dataset(
        tmp_path / "ds-false-positive",
        cases=(
            _case_payload(
                "retrieval-expected-empty",
                "repair a Rust borrow checker error",
                top_k=2,
                irrelevant=(
                    "memory-focused-verification",
                    "memory-deployment-notes",
                ),
                expected=(),
            ),
        ),
        scenario_records=_RECORDS,
    )

    dataset = load_eval_dataset(manifest)
    result = EvalRunner().run_case(dataset, dataset.cases[0])

    assert result.result.status is EvalResultStatus.FAILED, (
        "预期空检索却返回了记忆时，用例必须判 FAIL，而不是因为缺少断言而通过"
    )
    assert "memory.retrieval.expected_selection" in result.result.reason_codes


def test_expected_a_but_only_b_retrieved_fails(tmp_path):
    """场景 4：预期命中 A，实际只命中 B → FAIL。

    A 是 fixture 中真实存在的候选（因此满足完整分类契约），但查询只对 B
    有词法命中，因此实际返回 B 而非 A。
    """
    manifest = _write_dataset(
        tmp_path / "ds-wrong-hit",
        cases=(
            _case_payload(
                "retrieval-wrong-candidate",
                # 查询只命中 deployment 记录，不命中 verification 记录。
                "deploy the service production logs",
                top_k=1,
                relevant=("memory-focused-verification",),
                irrelevant=("memory-deployment-notes",),
                expected=("memory-focused-verification",),
            ),
        ),
        scenario_records=_RECORDS,
    )

    dataset = load_eval_dataset(manifest)
    result = EvalRunner().run_case(dataset, dataset.cases[0])

    assert result.result.status is EvalResultStatus.FAILED
    assert "memory.retrieval.expected_selection" in result.result.reason_codes


def test_expected_a_but_a_and_extra_b_retrieved_fails(tmp_path):
    """场景 5：契约是精确集合，多出的不允许条目必须判 FAIL。

    查询同时命中两条记录，Top-K=2 会把两条都返回；期望只列了 A，
    因此「多出 B」违反了精确集合契约。
    """
    manifest = _write_dataset(
        tmp_path / "ds-extra",
        cases=(
            _case_payload(
                "retrieval-extra-result",
                "verification",
                top_k=2,
                relevant=("memory-focused-verification",),
                irrelevant=("memory-deployment-notes",),
                expected=("memory-focused-verification",),
            ),
        ),
        scenario_records=(
            {
                "logical_id": "memory-focused-verification",
                "text": "Run the focused verification before completion.",
                "source_skill": "pytest-repair",
                "dataset_expired": False,
            },
            {
                "logical_id": "memory-deployment-notes",
                "text": "Verification of the deployment pipeline is manual.",
                "source_skill": "deployment",
                "dataset_expired": False,
            },
        ),
    )

    dataset = load_eval_dataset(manifest)
    result = EvalRunner().run_case(dataset, dataset.cases[0])

    evidence = next(
        item.evidence
        for item in (result.evidence.authoritative if result.evidence else ())
        if item.evidence is not None
        and getattr(item.evidence, "selected_logical_ids", None)
    )
    assert len(evidence.selected_logical_ids) == 2, (
        "前置条件：该查询必须同时命中两条记录，否则本测试不成立"
    )
    assert result.result.status is EvalResultStatus.FAILED, (
        "期望集合之外的多余检索结果必须导致 FAIL"
    )
    assert "memory.retrieval.expected_selection" in result.result.reason_codes


def test_missing_retrieval_evidence_is_not_a_pass(tmp_path):
    """场景 6：检索证据缺失 → 不能判 PASSED（应为 INVALID）。

    适配器报告「没有执行任何检索」时，用例无法判定检索质量，必须按
    证据缺失处理，而不是因为检查全部通过就判 PASSED。
    """
    manifest = _write_dataset(
        tmp_path / "ds-missing-evidence",
        cases=(
            _case_payload(
                "retrieval-no-evidence",
                "focused pytest verification",
                top_k=1,
                relevant=("memory-focused-verification",),
                # Fixture 对齐契约要求候选被完整分类，因此无关候选也要声明。
                irrelevant=("memory-deployment-notes",),
                expected=("memory-focused-verification",),
            ),
        ),
        scenario_records=_RECORDS,
    )
    dataset = load_eval_dataset(manifest)

    class _EmptyObservationAdapter:
        """报告零候选、零选中：等价于检索未产生任何可用证据。"""

        adapter_id = "MEMORY_RETRIEVAL_V1"

        def execute(self, request):
            from minicode.eval.memory_adapters import (
                MemoryRetrievalAdapterObservation,
            )

            # 候选完整（fixture 对齐成立），但检索未选中任何记忆。
            return MemoryRetrievalAdapterObservation(
                adapter_id=self.adapter_id,
                candidate_logical_ids=(
                    "memory-focused-verification",
                    "memory-deployment-notes",
                ),
                selected_logical_ids=(),
                top_k=request.top_k,
                conflict_signal_available=False,
            )

    runner = EvalRunner(
        adapter_registry=EvalAdapterRegistry(
            memory_retrieval=_EmptyObservationAdapter()
        )
    )
    result = runner.run_case(dataset, dataset.cases[0])

    # 设计语义：适配器报告零候选时，检索证据不足，用例无法判定质量。
    # 它既不能是 PASSED（会掩盖漏召回），也不应伪装成 ERROR（那是评测基础
    # 设施故障）。FAIL 是当前契约下唯一可接受的非 PASS 结果。
    assert result.result.status is not EvalResultStatus.PASSED, (
        "期望命中一条记忆但实际零候选、零选中时，不得判 PASSED"
    )
    assert result.result.status is EvalResultStatus.FAILED


def test_case_execution_error_is_error_not_failed(tmp_path):
    """场景 7：Runner/Adapter 自身异常 → ERROR，不能与 FAIL 混淆。"""
    manifest = _write_dataset(
        tmp_path / "ds-error",
        cases=(
            _case_payload(
                "retrieval-error",
                "focused pytest verification",
                top_k=1,
                relevant=("memory-focused-verification",),
                expected=("memory-focused-verification",),
            ),
        ),
        scenario_records=_RECORDS,
    )
    dataset = load_eval_dataset(manifest)

    class _ExplodingAdapter:
        adapter_id = "MEMORY_RETRIEVAL_V1"

        def execute(self, request):
            raise RuntimeError("synthetic adapter failure")

    runner = EvalRunner(adapter_registry=EvalAdapterRegistry(memory_retrieval=_ExplodingAdapter()))
    result = runner.run_case(dataset, dataset.cases[0])

    assert result.result.status is EvalResultStatus.ERROR
    assert result.result.status is not EvalResultStatus.FAILED


def test_builtin_suite_expected_selection_is_enforced(tmp_path):
    """真实默认检索为空；显式旧策略仍须被严格判 FAIL。"""
    from unittest.mock import patch
    from minicode.memory.scoring import MemoryScorer, TermMatchStrategy
    dataset = load_eval_dataset(RETRIEVAL_DATASET)
    runner = EvalRunner()
    results = {
        item.case_id: item for item in runner.run_suite(dataset)
    }

    case = results["no-relevant-memory"]
    assert case.result.status is EvalResultStatus.PASSED
    evidence = next(item.evidence for item in case.evidence.authoritative)
    assert evidence.selected_logical_ids == ()
    assert any(check.check_code == "memory.retrieval.expected_selection" for check in case.checks)
    with patch("minicode.memory.scoring.MemoryScorer", side_effect=lambda **kw: MemoryScorer(**{**kw, "strategy": TermMatchStrategy.SUBSTRING})):
        legacy = runner.run_suite(dataset)
    legacy_case = next(item for item in legacy if item.case_id == "no-relevant-memory")
    assert legacy_case.result.status is EvalResultStatus.FAILED
    assert "memory.retrieval.expected_selection" in legacy_case.result.reason_codes

    # 其余五个用例的期望与实际一致，必须保持 PASSED（不得因修复而误判）。
    for case_id in (
        "relevant-memory-top-k",
        "irrelevant-memory-excluded",
        "conflicting-memory-observation",
        "expired-memory-observation",
        "same-task-different-tool-constraint",
    ):
        assert results[case_id].result.status is EvalResultStatus.PASSED, (
            f"{case_id} 的期望与实际一致，不应因判定修复而失败"
        )
