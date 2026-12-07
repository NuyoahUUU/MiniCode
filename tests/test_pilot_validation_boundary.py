"""Read/access and Oracle contracts on authorized inputs, without reference edits."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from minicode.eval.pilot_inputs import load_pilot_dataset
from minicode.eval.coding_fixtures import CodingFixtureMaterializer
from minicode.eval.adapters import CodingTaskAdapter, EvalAdapterRequest

MANIFEST = Path(__file__).resolve().parents[1] / 'evals/datasets/coding-task-v2/manifest.json'


def execute_validation(adapter, plan=()):
    dataset = load_pilot_dataset(MANIFEST)
    case = dataset.cases[0]
    with CodingFixtureMaterializer().materialize(dataset, case) as fixture:
        request = EvalAdapterRequest(case_id=case.case_id, case_kind=case.case_kind,
            task=case.task, max_steps=16, approved=True, materialized=fixture,
            required_capabilities=('HARDENED_PROCESS',), max_model_calls=5,
            max_wall_time_seconds=60, offline_plan=plan)
        observation = adapter.execute(request)
        return observation, observation.agent_observation.trace_path.read_text()


def execute_synthetic_repair(sandbox):
    """Exercise container write/ledger contracts with a local test-only repair."""
    from test_eval_coding_fixtures import _case, _dataset, _file
    from minicode.eval.coding_oracle import CodingOracleRunner
    from minicode.eval.coding_verdict import CodingVerdictEngine
    dataset = _dataset((_file('repo/src/main.py', b'def result(): return 0\n'),
        _file('repo/test_main.py', b'from src.main import result\ndef test_result(): assert result() == 1\n')))
    case = _case()
    with CodingFixtureMaterializer().materialize(dataset, case) as fixture:
        request = EvalAdapterRequest(case_id=case.case_id, case_kind=case.case_kind,
            task='fix pytest', max_steps=16, approved=True, materialized=fixture,
            required_capabilities=('HARDENED_PROCESS',), max_model_calls=10,
            max_wall_time_seconds=60, offline_plan=(('src/main.py', 'return 0', 'return 1'),))
        observation = CodingTaskAdapter(execution_sandbox=sandbox).execute(request)
        oracle = CodingOracleRunner().evaluate(case, observation.workspace,
            observation.baseline_snapshot, observation.runtime_status)
        verdict = CodingVerdictEngine().decide(observation.runtime_status, oracle)
        return observation.runtime_status, verdict, observation.agent_observation.trace_path.read_text()


def test_validation_live_payload_does_not_include_reference_plan(monkeypatch):
    from minicode.execution.sandbox import HardenedSubprocessSandbox
    from minicode.llm.base import BaseLLM
    from minicode.agent.models import LLMResponse
    capabilities = HardenedSubprocessSandbox.capabilities
    monkeypatch.setattr(HardenedSubprocessSandbox, 'capabilities', lambda self: replace(
        capabilities(self), host_filesystem_read_isolation=True, filesystem_read_only_isolation=True,
        symlink_safe_workspace_isolation=True, network_isolation=True))
    seen = []
    class MockProvider(BaseLLM):
        def next_model_response(self, request, steps, on_text_delta=None):
            seen.append(request.model_dump())
            return LLMResponse(thought='mock', final_answer='mock final')
    secret = 'SYNTHETIC_REFERENCE_DO_NOT_INJECT_9917'
    _, trace = execute_validation(CodingTaskAdapter(live_provider_factory=MockProvider),
        plan=(('src/synthetic.py', secret, secret + '_PATCH'),))
    assert seen and secret not in json.dumps(seen) + trace


def test_validation_oracle_is_independent_and_host_secrets_are_isolated(tmp_path):
    from minicode.eval.isolated_oracle import IsolatedCodingOracle
    from minicode.execution.container import ContainerSandbox
    from minicode.eval.coding_oracle import CodingOracleStatus
    from test_container_sandbox import image_id
    dataset = load_pilot_dataset(MANIFEST)
    case = dataset.cases[0]
    marker = tmp_path / 'host-only-synthetic'
    marker.write_text('SYNTHETIC_ORACLE_SECRET')
    oracle = IsolatedCodingOracle(ContainerSandbox(image_id()))
    with CodingFixtureMaterializer(baseline_capture=oracle.capture_baseline).materialize(dataset, case) as fixture:
        path = next((fixture.workspace / 'src').rglob('*.py'))
        path.write_text(path.read_text() + '\nfrom pathlib import Path\nimport os\n'
            + f'assert not Path({str(marker)!r}).exists()\n'
            + 'assert "MINICODE_LLM_API_KEY" not in os.environ\n')
        result = oracle.evaluate(case, fixture.workspace, fixture.baseline_snapshot,
            SimpleNamespace(final_verification_present=True, tool_calls=()))
        assert result.oracle_status == CodingOracleStatus.FAILED
        assert result.target_results and any(not r.passed for r in result.target_results)


def test_all_validation_cases_materialize_without_reference_or_held_out_reads(monkeypatch):
    from minicode.eval import dataset_loader
    monkeypatch.setattr(dataset_loader, 'load_eval_dataset', lambda *a: pytest.fail('full loader forbidden'))
    dataset = load_pilot_dataset(MANIFEST)
    for case in dataset.cases:
        assert not case.offline_plan
        with CodingFixtureMaterializer().materialize(dataset, case) as fixture:
            assert fixture.workspace.is_dir()
            assert fixture.baseline_snapshot.test_results


def test_regular_ci_retains_full_regression_and_both_frozen_gates():
    # Inspect commands; executing the full CI would violate this run's scope.
    makefile = (MANIFEST.parents[3] / 'Makefile').read_text()
    assert '$(MAKE) test' in makefile
    for version in ('v1', 'v2'):
        assert f'coding-regression evals/datasets/coding-task-{version}/manifest.json' in makefile
        assert f'--baseline evals/gates/coding-task-{version}/baseline.json' in makefile


def test_pilot_view_tampering_fails_closed(tmp_path, monkeypatch):
    from minicode.eval import pilot_inputs
    view = tmp_path / 'view.json'
    view.write_bytes(pilot_inputs.VIEW.read_bytes() + b' ')
    monkeypatch.setattr(pilot_inputs, 'VIEW', view)
    with pytest.raises(ValueError, match='pilot_view_digest_mismatch'):
        load_pilot_dataset(MANIFEST)
