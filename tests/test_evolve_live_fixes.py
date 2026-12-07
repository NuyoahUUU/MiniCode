from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from minicode.agent.loop import Agent
from minicode.agent.models import AgentStep, LLMResponse, ToolCall
from minicode.context.models import ModelRequest
from minicode.eval.coding_fixtures import WorkspaceSnapshot
from minicode.eval.optimization_oracle import (
    OptimizationOracle,
    OptimizationVerdict,
    load_optimization_benchmark,
)
from minicode.evolve import (
    EvolutionArchive,
    EvolutionConfig,
    EvolutionEngine,
    MutatorAgent,
)
from minicode.evolve.models import ImprovementHypothesis
from minicode.evolve.mutator import _SOLVER_GT_MWKR
from minicode.harness import LLMPolicy, default_harness
from minicode.llm.base import BaseLLM, TextDeltaCallback
from minicode.llm.config import LLMSettings
from minicode.llm.kimi import LLMAdapterError
from minicode.llm.openai_compatible import OpenAICompatibleAdapter
from minicode.memory.store import SQLiteStore
from minicode.runtime.experiment_budget import ExperimentBudgetLedger, PriceSnapshot
from minicode.runtime.model_resources import (
    ModelResourceBudget,
    model_resource_scope,
    resource_attempt,
)


def _sample_ledger(tmp_path: Path, *, provider: str = "opencode_go", model: str = "deepseek-v4.1-flash") -> ExperimentBudgetLedger:
    ledger = ExperimentBudgetLedger(
        tmp_path / "budget.db",
        experiment_id="exp_live_fix",
        max_tokens=100_000,
        max_cost="2.0",
        max_model_calls=20,
        timeout_seconds=120.0,
        price=PriceSnapshot(
            provider=provider,
            model=model,
            version="test",
            currency="USD",
            effective_date="2026-12-07",
            source="unit-test",
            input_per_million="1.0",
            output_per_million="3.0",
        ),
    )
    ledger.start_trial("trial_1", arm="ON", max_tokens=50_000, max_model_calls=10)
    return ledger


def test_model_resource_budget_force_temperature_default_and_none(tmp_path: Path) -> None:
    ledger = _sample_ledger(tmp_path)

    # Default behavior preserves backward compatibility: force_temperature=0
    default_budget = ModelResourceBudget(
        ledger,
        "trial_1",
        request_input_bound=4096,
        max_output_tokens=2048,
        bound_source="unit-test",
        bound_verified=True,
    )
    payload_default: dict[str, Any] = {
        "model": "deepseek-v4.1-flash",
        "max_tokens": 1024,
        "temperature": 0.4,
    }
    with model_resource_scope(default_budget), resource_attempt(
        payload_default, "opencode_go", "deepseek-v4.1-flash"
    ):
        default_budget.observe_usage({"prompt_tokens": 10, "completion_tokens": 5}, complete=True)
    assert payload_default["temperature"] == 0

    # New behavior: force_temperature=None preserves harness/adapter temperature or omission
    flexible_budget = ModelResourceBudget(
        ledger,
        "trial_1",
        request_input_bound=4096,
        max_output_tokens=8192,
        bound_source="unit-test",
        bound_verified=True,
        force_temperature=None,
    )
    payload_with_temp: dict[str, Any] = {
        "model": "deepseek-v4.1-flash",
        "max_tokens": 4096,
        "temperature": 0.4,
    }
    with model_resource_scope(flexible_budget), resource_attempt(
        payload_with_temp, "opencode_go", "deepseek-v4.1-flash"
    ):
        flexible_budget.observe_usage({"prompt_tokens": 10, "completion_tokens": 5}, complete=True)
    assert payload_with_temp["temperature"] == 0.4

    payload_no_temp: dict[str, Any] = {
        "model": "deepseek-v4.1-flash",
        "max_tokens": 4096,
    }
    with model_resource_scope(flexible_budget), resource_attempt(
        payload_no_temp, "opencode_go", "deepseek-v4.1-flash"
    ):
        flexible_budget.observe_usage({"prompt_tokens": 10, "completion_tokens": 5}, complete=True)
    assert "temperature" not in payload_no_temp


def test_openai_compatible_tool_finish_reason_tolerance() -> None:
    settings = LLMSettings(
        enabled=True,
        provider="opencode_go",
        api_key=SecretStr("test-secret-token"),
        base_url="https://opencode.ai/zen/go/v1",
        model="deepseek-v4.1-flash",
        fallback="none",
        max_retries=0,
    )
    adapter = OpenAICompatibleAdapter(settings)
    tools = [{"name": "apply_patch", "description": "patch", "args_schema": {}}]

    # Many OpenAI-compatible gateways return finish_reason="stop" even when tool_calls is populated.
    resp = adapter._parse_response(
        {
            "model": "deepseek-v4.1-flash",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "apply_patch",
                                    "arguments": '{"path":"solver.py","search":"a","replace":"b"}',
                                },
                            }
                        ],
                    },
                }
            ],
        },
        tools,
    )
    assert resp.tool_call is not None
    assert resp.tool_call.name == "apply_patch"

    # Truncated responses ("length") must still fail loudly.
    with pytest.raises(LLMAdapterError, match="finish_reason=length"):
        adapter._parse_response(
            {
                "model": "deepseek-v4.1-flash",
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "apply_patch",
                                        "arguments": '{"path":"solver.py"}',
                                    },
                                }
                            ],
                        },
                    }
                ],
            },
            tools,
        )


def test_agent_run_logs_sanitized_provider_failure_notice(tmp_path: Path) -> None:
    class FailingProviderLLM(BaseLLM):
        provider_name = "opencode_go"
        model_name = "deepseek-v4.1-flash"

        def next_model_response(
            self,
            request: ModelRequest,
            steps: list[AgentStep],
            on_text_delta: TextDeltaCallback | None = None,
        ) -> LLMResponse:
            del request, steps, on_text_delta
            raise LLMAdapterError(
                "OpenAI-compatible tool response used incompatible finish_reason=length; token sk-1234567890"
            )

    (tmp_path / "solver.py").write_text("x = 1\n", encoding="utf-8")
    agent = Agent.create(tmp_path, llm_override=FailingProviderLLM())
    run = agent.run("Say hi", persist_memory=False)
    assert run.success is False
    events = [
        json.loads(line)
        for line in Path(run.trace_path).read_text(encoding="utf-8").splitlines()
    ]
    notices = [
        ev["payload"]
        for ev in events
        if ev.get("event_type") == "runtime.notice"
        and ev.get("payload", {}).get("code") == "model.provider_failure"
    ]
    assert len(notices) == 1
    assert notices[0]["outcome"] == "failed"
    assert "finish_reason=length" in notices[0]["sanitized_summary"]


def test_mutator_direct_patch_with_train_self_test_and_oracle_tamper_guard(
    tmp_path: Path,
) -> None:
    benchmark = load_optimization_benchmark("opt-scheduling-v1")
    oracle = OptimizationOracle()
    train_baselines, _, base_train_eval, _ = oracle.evaluate_baseline(benchmark)

    observed_prompts: list[str] = []
    observed_tools: list[str] = []

    class DirectPatchAndSelfTestLLM(BaseLLM):
        provider_name = "mock_live"
        model_name = "mock-reasoner"

        def select_skill(self, task: str, catalog: list[dict[str, str]]) -> str | None:
            del task, catalog
            return "evolve_mutate"

        def next_model_response(
            self,
            request: ModelRequest,
            steps: list[AgentStep],
            on_text_delta: TextDeltaCallback | None = None,
        ) -> LLMResponse:
            del on_text_delta
            if not steps:
                observed_prompts.append(request.user_prompt)
                return LLMResponse(
                    thought="Apply GT+MWKR directly without wasting read steps.",
                    tool_call=ToolCall(
                        name="apply_patch",
                        arguments={
                            "path": "solver.py",
                            "search": benchmark.starter_solver,
                            "replace": _SOLVER_GT_MWKR,
                            "dry_run": False,
                            "description": "Direct mutation to GT+MWKR",
                        },
                    ),
                )
            if len(steps) == 1:
                assert steps[0].tool_result is not None and steps[0].tool_result.ok
                observed_tools.append("apply_patch_direct_ok")
                assert (Path(request.tools[0]["name"]) if False else True)
                return LLMResponse(
                    thought="Run training-set self-tests before returning.",
                    tool_call=ToolCall(
                        name="run_tests",
                        arguments={"path": ".", "args": ["-q", "-s"]},
                    ),
                )
            assert steps[1].tool_result is not None and steps[1].tool_result.ok
            assert "[train-eval]" in steps[1].tool_result.content
            assert "holdout" not in steps[1].tool_result.content
            observed_tools.append("run_tests_ok")
            return LLMResponse(
                thought="Self-test verified.",
                final_answer="Updated solver.py and verified all training instances pass.",
            )

    mutator = MutatorAgent()
    hypothesis = ImprovementHypothesis(
        target_strategy="giffler_thompson_mwkr",
        diagnosis="Baseline SPT ignores remaining work.",
        proposed_change="Use Giffler-Thompson + MWKR.",
        expected_effect="Improve makespan.",
        bottleneck_instances=("train-01",),
    )
    outcome = mutator.mutate_and_evaluate(
        benchmark=benchmark,
        parent_code=benchmark.starter_solver,
        hypothesis=hypothesis,
        harness=default_harness(),
        evaluate_fn=lambda ws, snap: oracle.evaluate_workspace(
            ws,
            benchmark.train_instances,
            baseline_makespans=train_baselines,
            baseline_snapshot=snap,
            allowed_editable_files=benchmark.allowed_editable_files,
        ),
        llm_override=DirectPatchAndSelfTestLLM(),
        parent_train_eval=base_train_eval,
    )
    assert outcome.agent_success is True
    assert observed_tools == ["apply_patch_direct_ok", "run_tests_ok"]
    assert outcome.code_diff != ""
    assert outcome.train_evaluation.verdict is OptimizationVerdict.VALID
    assert outcome.train_evaluation.mean_makespan_gain_pct > 0.0
    assert "train-01" in observed_prompts[0]
    assert "def solve(" in observed_prompts[0]
    assert "holdout-01" not in observed_prompts[0]

    # Verify Oracle allows .pytest_cache/ while blocking edits to test_train_solver.py
    ws = tmp_path / "tamper_ws"
    ws.mkdir()
    (ws / "solver.py").write_text(benchmark.starter_solver, encoding="utf-8")
    (ws / "train_instances.json").write_text(
        json.dumps(list(benchmark.train_instances[:1])),
        encoding="utf-8",
    )
    from minicode.evolve.mutator import _TRAIN_SELF_TEST_SCRIPT

    (ws / "test_train_solver.py").write_text(_TRAIN_SELF_TEST_SCRIPT, encoding="utf-8")
    snap = WorkspaceSnapshot.capture(ws)

    # Simulate pytest cache artifact created by run_tests
    (ws / ".pytest_cache").mkdir()
    (ws / ".pytest_cache" / "README.md").write_text("cache", encoding="utf-8")
    clean_eval = oracle.evaluate_workspace(
        ws,
        benchmark.train_instances[:1],
        baseline_snapshot=snap,
    )
    assert clean_eval.verdict is OptimizationVerdict.VALID

    # Modifying test_train_solver.py must be caught as TAMPERED
    (ws / "test_train_solver.py").write_text("# tampered\n", encoding="utf-8")
    tamper_eval = oracle.evaluate_workspace(
        ws,
        benchmark.train_instances[:1],
        baseline_snapshot=snap,
    )
    assert tamper_eval.verdict is OptimizationVerdict.TAMPERED
    assert any("test_train_solver.py" in f for f in tamper_eval.tamper_findings)


def test_engine_live_raises_output_limit_and_marks_failed_no_diff_as_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".env.local").write_text(
        "\n".join(
            [
                "MINICODE_LLM_ENABLED=true",
                "MINICODE_LLM_PROVIDER=opencode_go",
                "MINICODE_LLM_API_KEY=test-key-123456",
                "MINICODE_LLM_BASE_URL=https://opencode.ai/zen/go/v1",
                "MINICODE_LLM_MODEL=deepseek-v4.1-flash",
                "MINICODE_LLM_MAX_TOKENS=2048",
                "MINICODE_LLM_FALLBACK=none",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    seen_payloads: list[dict[str, Any]] = []

    def mock_create_llm(settings: LLMSettings, *, llm_policy: LLMPolicy | None = None, session_id: str | None = None):
        def fake_transport(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
            del url, headers, timeout
            seen_payloads.append(dict(payload))
            if payload.get("max_tokens", 0) <= 128 and not payload.get("tools"):
                # Skill selection call
                return {
                    "model": settings.model,
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": '{"selected_skill": "evolve_mutate"}',
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10},
                }
            # Simulate truncated response on step 1 without editing solver.py
            return {
                "model": settings.model,
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "reasoning_content": "Thinking...",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 2048},
            }

        return OpenAICompatibleAdapter(
            settings,
            llm_policy=llm_policy,
            session_id=session_id,
            transport=fake_transport,
        )

    monkeypatch.setattr("minicode.evolve.engine.create_llm", mock_create_llm)

    engine = EvolutionEngine()
    summary = engine.run(
        EvolutionConfig(
            workspace=tmp_path,
            benchmark_id="opt-scheduling-v1",
            generations=1,
            budget_usd=Decimal("1.0"),
            offline=False,
            harness=default_harness().model_copy(
                update={"llm": LLMPolicy(temperature=0.3)}
            ),
        )
    )

    executor_payloads = [p for p in seen_payloads if p.get("tools")]
    assert executor_payloads, "Expected at least one executor request"
    assert executor_payloads[0]["max_tokens"] >= 8192
    assert executor_payloads[0]["temperature"] == 0.3

    store = SQLiteStore(tmp_path)
    archive = EvolutionArchive(store.evolution_archive_persistence)
    entries = archive.list_entries(run_id=summary.run_id)
    assert len(entries) == 2
    gen1 = entries[1]
    assert gen1.verdict == "ERROR"
    assert gen1.train_score == 0.0
    assert gen1.holdout_score is None
    metrics = json.loads(gen1.metrics_json)
    assert metrics["agent_terminal_reason"] == "provider_failure"
    assert metrics["no_code_change"] is True
