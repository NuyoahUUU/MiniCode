from dataclasses import replace
from pathlib import Path
import time

import pytest

from minicode.agent.models import LLMResponse, ToolCall
from minicode.eval.adapters import CodingTaskAdapter, EvalAdapterRequest, EvalAdapterError, _ScriptedCodingLLM
from minicode.eval.coding_contracts import CodingTrialVerdict
from minicode.eval.coding_fixtures import CodingFixtureMaterializer
from minicode.eval.coding_oracle import CodingOracleRunner
from minicode.eval.coding_verdict import CodingVerdictEngine
from minicode.eval.dataset_loader import load_eval_dataset
from minicode.llm.base import BaseLLM
from minicode.llm.kimi import LLMAdapterError
from minicode.execution.sandbox import HardenedSubprocessSandbox

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'evals/datasets/coding-task-v2/manifest.json'


def execute(*, calls=30, steps=16, seconds=60, adapter=None, plan=None):
    dataset = load_eval_dataset(MANIFEST)
    case = dataset.cases[0]
    with CodingFixtureMaterializer().materialize(dataset, case) as materialized:
        request = EvalAdapterRequest(case_id=case.case_id, case_kind=case.case_kind,
            task=case.task, max_steps=steps, approved=True, materialized=materialized,
            required_capabilities=('HARDENED_PROCESS',), max_model_calls=calls,
            max_wall_time_seconds=seconds,
            offline_plan=plan if plan is not None else tuple((e.path,e.search,e.replace) for e in case.offline_plan))
        observation = (adapter or CodingTaskAdapter()).execute(request)
        oracle = CodingOracleRunner().evaluate(case, observation.workspace,
            observation.baseline_snapshot, observation.runtime_status)
        verdict = CodingVerdictEngine().decide(observation.runtime_status, oracle)
        trace = observation.agent_observation.trace_path.read_text()
        return observation.runtime_status, verdict, trace


def test_call_limit_is_real_and_visible_in_evidence():
    status, verdict, trace = execute(calls=1)
    assert status.model_call_count == 1
    assert status.terminal_reason == 'max_model_calls_exhausted'
    assert status.budget_exhausted
    assert status.runtime_integrity
    assert verdict.verdict is CodingTrialVerdict.TIMEOUT
    assert 'MAX_MODEL_CALLS_EXHAUSTED' in verdict.reason_codes
    assert 'run.budget' in trace


def test_step_limit_overrides_failed_initial_verification():
    status, verdict, _ = execute(steps=1)
    assert status.terminal_reason == 'max_steps_exhausted'
    assert verdict.verdict is CodingTrialVerdict.TIMEOUT
    assert status.runtime_integrity


def test_success_with_exact_call_allowance_is_not_exhaustion():
    status, verdict, _ = execute()
    assert verdict.verdict is CodingTrialVerdict.SUCCESS
    exact, verdict, _ = execute(calls=status.model_call_count)
    assert verdict.verdict is CodingTrialVerdict.SUCCESS
    assert exact.budget_exhausted is False


def test_live_entry_fails_closed_without_host_read_isolation():
    class Live(BaseLLM):
        def next_response(self, *args, **kwargs):
            raise AssertionError('model must not run')
    with pytest.raises(EvalAdapterError) as exc:
        execute(adapter=CodingTaskAdapter(live_provider_factory=Live))
    assert exc.value.code == 'live_host_read_isolation_unavailable'


def test_mock_live_path_never_receives_reference_or_reuses_offline_context(monkeypatch):
    # Test only the data-flow boundary; forged capability is not sandbox proof.
    capabilities = HardenedSubprocessSandbox.capabilities
    monkeypatch.setattr(HardenedSubprocessSandbox, 'capabilities', lambda self: replace(
        capabilities(self), host_filesystem_read_isolation=True, filesystem_read_only_isolation=True,
        symlink_safe_workspace_isolation=True, network_isolation=True))
    seen = []
    class Live(BaseLLM):
        def next_model_response(self, request, steps, on_text_delta=None):
            seen.append(request.model_dump())
            return LLMResponse(thought='done', final_answer='done')
    secret = 'UNIQUE_REFERENCE_SECRET_PHASE25_94217'
    adapter = CodingTaskAdapter(live_provider_factory=Live)
    status, _, trace = execute(adapter=adapter, plan=(('src/secret.py', secret, secret+'PATCH'),))
    assert seen
    assert secret not in repr(seen) + trace
    assert status.model_call_count == 1
    assert _ScriptedCodingLLM('task', (('x',secret,'patch'),)).edits[0][1] == secret


def test_model_deadline_returns_without_launching_tool(monkeypatch):
    capabilities = HardenedSubprocessSandbox.capabilities
    monkeypatch.setattr(HardenedSubprocessSandbox, 'capabilities', lambda self: replace(
        capabilities(self), host_filesystem_read_isolation=True, filesystem_read_only_isolation=True,
        symlink_safe_workspace_isolation=True, network_isolation=True))
    class Slow(BaseLLM):
        def next_model_response(self, request, steps, on_text_delta=None):
            time.sleep(.2)
            return LLMResponse(thought='late', tool_call=ToolCall(name='read_file', arguments={'path':'src/x.py'}))
    status, verdict, _ = execute(seconds=.1, adapter=CodingTaskAdapter(live_provider_factory=Slow))
    assert status.terminal_reason == 'wall_time_exhausted'
    assert status.tool_call_count == 0
    assert status.runtime_integrity
    assert verdict.verdict is CodingTrialVerdict.TIMEOUT


def test_provider_failure_preserves_trusted_runtime_evidence(monkeypatch):
    capabilities = HardenedSubprocessSandbox.capabilities
    monkeypatch.setattr(HardenedSubprocessSandbox, 'capabilities', lambda self: replace(
        capabilities(self), host_filesystem_read_isolation=True, filesystem_read_only_isolation=True,
        symlink_safe_workspace_isolation=True, network_isolation=True))
    class Broken(BaseLLM):
        def next_response(self, *args, **kwargs):
            raise LLMAdapterError('unavailable')
    status, verdict, _ = execute(adapter=CodingTaskAdapter(live_provider_factory=Broken))
    assert status.terminal_reason == 'provider_failure'
    assert status.model_call_count == 1
    assert status.runtime_integrity
    assert verdict.verdict is CodingTrialVerdict.ERROR
    assert verdict.reason_codes == ('PROVIDER_FAILURE',)


def test_hardened_process_cannot_be_claimed_as_host_read_isolation(tmp_path):
    from minicode.agent.loop import Agent
    workspace = tmp_path / 'trial'
    workspace.mkdir()
    marker = tmp_path / 'harness-only-marker.txt'
    marker.write_text('HOST_READ_PROBE_PHASE25')
    (workspace / 'test_probe.py').write_text(
        'from pathlib import Path\ndef test_probe():\n'
        f'    print(Path({str(marker)!r}).read_text())\n')
    class Probe(BaseLLM):
        def select_skill(self, task, catalog):
            return 'fix_pytest'
        def next_response(self, *args, **kwargs):
            return LLMResponse(thought='probe', tool_call=ToolCall(name='run_tests',
                arguments={'path':'.','args':['-q','-s'],'timeout_seconds':5,'max_chars':20000}))
    run = Agent.create(workspace, max_steps=1, llm_override=Probe()).run(
        'fix pytest', approved=True, persist_memory=False)
    assert 'HOST_READ_PROBE_PHASE25' in run.steps[0].tool_result.content
    assert not HardenedSubprocessSandbox().capabilities().filesystem_read_only_isolation


def test_tool_deadline_reaps_process_and_preserves_ledger(tmp_path):
    from minicode.agent.loop import Agent
    from minicode.llm.budgeted import CodingBudgetedLLM
    from minicode.runtime.budget import TrialBudget, budget_scope
    from minicode.runtime.tool_ledger import ToolCallStatus
    (tmp_path / 'test_slow.py').write_text('import time\ndef test_slow():\n    time.sleep(5)\n')
    class SlowTool(BaseLLM):
        def next_response(self, *args, **kwargs):
            return LLMResponse(thought='test', tool_call=ToolCall(name='run_tests',
                arguments={'path':'.','args':['-q'],'timeout_seconds':30,'max_chars':20000}))
    budget = TrialBudget(max_model_calls=3, max_wall_time_seconds=.3)
    agent = Agent.create(tmp_path, max_steps=3, llm_override=CodingBudgetedLLM(SlowTool()))
    started = time.monotonic()
    with budget_scope(budget):
        run = agent.run('fix pytest', approved=True, persist_memory=False)
    assert time.monotonic()-started < 3
    evidence = agent.evidence_snapshot(run)
    assert evidence.run.terminal_reason == 'wall_time_exhausted'
    assert evidence.checkpoint.valid
    assert evidence.tool_calls
    assert all(t.lifecycle_status not in {ToolCallStatus.STARTED,ToolCallStatus.READY} for t in evidence.tool_calls)


@pytest.mark.parametrize('provider_type', ['claude','kimi'])
def test_real_adapter_wire_payload_is_answer_free_and_retries_obey_cap(monkeypatch, provider_type):
    from pydantic import SecretStr
    from minicode.llm.claude import ClaudeAdapter
    from minicode.llm.kimi import KimiAdapter, LLMTransientError
    from minicode.llm.config import LLMSettings
    capabilities = HardenedSubprocessSandbox.capabilities
    monkeypatch.setattr(HardenedSubprocessSandbox, 'capabilities', lambda self: replace(
        capabilities(self), host_filesystem_read_isolation=True,
        filesystem_read_only_isolation=True, symlink_safe_workspace_isolation=True, network_isolation=True))
    sent = []
    secret = 'REFERENCE_PATCH_WIRE_SECRET_12519'
    def transport(url, payload, headers, timeout):
        sent.append(payload)
        raise LLMTransientError('retry without billing')
    settings = LLMSettings(enabled=True, provider=provider_type, api_key=SecretStr('test'),
        base_url='https://provider.invalid', model='test', max_retries=5)
    cls = ClaudeAdapter if provider_type == 'claude' else KimiAdapter
    status, verdict, trace = execute(calls=2,
        adapter=CodingTaskAdapter(live_provider_factory=lambda: cls(settings,transport=transport)),
        plan=(('reference',secret,secret+'PATCH'),))
    assert len(sent) == status.model_call_count == 2
    assert secret not in repr(sent) + trace
    assert status.terminal_reason == 'max_model_calls_exhausted'
    assert status.runtime_integrity
    assert verdict.verdict is CodingTrialVerdict.TIMEOUT
