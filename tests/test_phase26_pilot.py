import json
from pathlib import Path
import pytest
from minicode.eval.coding_pilot import PilotConfig,prepare_pilot
from minicode.eval.live_readiness import readiness_report
from minicode.eval.pilot_execution import PilotExperiment

ROOT=Path(__file__).resolve().parents[1]
MANIFEST=ROOT/'evals/datasets/coding-task-v2/manifest.json'


def test_not_verified_never_becomes_ready_and_strict_cap_requires_provider_proof():
    report=readiness_report(PilotConfig(),{})
    assert report['LIVE_PILOT_READY']=='NOT_READY'
    assert report['checks']['TOKEN_BUDGET_ENFORCED']['status']=='NOT_VERIFIED'
    assert report['checks']['PROVIDER_SPENDING_CAP_VERIFIED']['status']=='NOT_APPLICABLE'
    strict=readiness_report(PilotConfig(require_provider_spending_cap=True),{})
    assert strict['checks']['PROVIDER_SPENDING_CAP_VERIFIED']['status']=='NOT_VERIFIED'


def test_default_unauthorized_rejects_before_factory_or_journal(tmp_path):
    called=[]
    with pytest.raises(ValueError,match='pilot_not_authorized'):
        PilotExperiment(PilotConfig(),MANIFEST,tmp_path).run(provider_factory=lambda:called.append(1))
    assert not called
    assert not list(tmp_path.iterdir())


def test_smoke_config_remains_unauthorized_and_contains_one_trial():
    config=PilotConfig.model_validate_json((ROOT/'evals/pilots/smoke-v1.json').read_text())
    report=prepare_pilot(config,MANIFEST)
    assert config.authorized is False
    assert len(report['schedule'])==1
    assert report['schedule'][0]['arm']=='OFF'


def test_missing_price_never_claims_cost_limit():
    statuses={key:{'status':'PASS','evidence':'synthetic'} for key in (
        'HOST_FILESYSTEM_ISOLATED','PROVIDER_SECRETS_ISOLATED','NETWORK_POLICY_ENFORCED',
        'MODEL_CALL_LIMIT_ENFORCED','TOKEN_BUDGET_ENFORCED','EXPERIMENT_BUDGET_ENFORCED',
        'OFFLINE_PLAN_NOT_EXPOSED','INDEPENDENT_ORACLE_VERIFIED','EXPERIMENT_ARMS_ISOLATED',
        'LEDGER_RECOVERY_VERIFIED','CI_REGRESSION_PASSED')}
    report=readiness_report(PilotConfig(),statuses)
    assert report['LIVE_PILOT_READY']=='NOT_READY'
    assert report['checks']['COST_LIMIT_CONFIGURED']['status']=='FAIL'


def test_shared_experiment_cap_preserves_all_unexecuted_schedule_entries(tmp_path,monkeypatch):
    from minicode.eval import pilot_execution
    from minicode.runtime.experiment_budget import PriceSnapshot
    from dataclasses import asdict
    from test_container_sandbox import image_id
    from minicode.llm.claude import ClaudeAdapter
    from minicode.llm.config import LLMSettings
    from pydantic import SecretStr
    monkeypatch.setattr(pilot_execution,'collect_readiness_evidence',lambda *a,**kw:{'LIVE_PILOT_READY':'READY'})
    config=PilotConfig(authorized=True,model='synthetic',base_url='https://provider.invalid/v1',
        sandbox_image_id=image_id(),request_input_tokens_upper_bound=100,
        request_bound_source='synthetic-test-bound',request_bound_verified=True,
        total_max_model_calls=1,price_snapshot=asdict(PriceSnapshot(provider='claude',model='synthetic',
        version='test',currency='USD',effective_date='2026-10-15',source='synthetic-test-price',
        input_per_million='1',output_per_million='2')))
    sent=[]
    def factory():
        def transport(*args):
            sent.append(1)
            return {'choices':[{'finish_reason':'stop','message':{'content':'synthetic final'}}],
                'usage':{'prompt_tokens':5,'completion_tokens':2}}
        return ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model=config.model,
            base_url=config.base_url,api_key=SecretStr('SYNTHETIC'),max_retries=config.max_retries,
            timeout_seconds=config.request_timeout_seconds),transport=transport)
    result=PilotExperiment(config,MANIFEST,tmp_path).run(provider_factory=factory)
    assert sent==[1]
    assert len(result['schedule'])==12
    assert sum(r['state']=='COMPLETED' for r in result['schedule'])==1
    assert sum(r['state']=='NOT_EXECUTED' for r in result['schedule'])==11
    assert result['summary']['live_task_success_rate']=='NOT_RUN'
    assert result['budget']['reported_tokens']==7
    assert result['budget']['arms']['OFF']['request_count']==1


def test_real_transport_cannot_bypass_pilot_budget_admission():
    from minicode.eval.adapters import CodingTaskAdapter,EvalAdapterError
    from minicode.llm.claude import ClaudeAdapter
    from minicode.llm.config import LLMSettings
    from pydantic import SecretStr
    from test_pilot_validation_boundary import execute_validation
    provider=ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model='synthetic',
        base_url='https://provider.invalid/v1',api_key=SecretStr('SYNTHETIC')))
    with pytest.raises(EvalAdapterError) as exc:
        execute_validation(CodingTaskAdapter(live_provider_factory=lambda:provider))
    assert exc.value.code=='live_experiment_budget_required'


def test_all_six_validation_tasks_use_fresh_paired_providers_and_shared_journal(tmp_path,monkeypatch):
    from minicode.eval import pilot_execution
    from minicode.runtime.experiment_budget import PriceSnapshot
    from dataclasses import asdict
    from test_container_sandbox import image_id
    from minicode.llm.claude import ClaudeAdapter
    from minicode.llm.config import LLMSettings
    from pydantic import SecretStr
    monkeypatch.setattr(pilot_execution,'collect_readiness_evidence',lambda *a,**kw:{'LIVE_PILOT_READY':'READY'})
    config=PilotConfig(authorized=True,model='synthetic',base_url='https://provider.invalid/v1',
        sandbox_image_id=image_id(),request_input_tokens_upper_bound=100,
        request_bound_source='synthetic-test-bound',request_bound_verified=True,
        price_snapshot=asdict(PriceSnapshot(provider='claude',model='synthetic',version='test',currency='USD',
        effective_date='2026-10-15',source='synthetic-test-price',input_per_million='1',output_per_million='2')))
    providers=[];payloads=[]
    def factory():
        def transport(url,payload,*args):
            payloads.append(payload)
            return {'choices':[{'finish_reason':'stop','message':{'content':'synthetic final'}}],
                'usage':{'prompt_tokens':5,'completion_tokens':2}}
        provider=ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model=config.model,
            base_url=config.base_url,api_key=SecretStr('SYNTHETIC'),max_retries=config.max_retries,
            timeout_seconds=config.request_timeout_seconds),transport=transport)
        providers.append(provider)
        return provider
    result=PilotExperiment(config,MANIFEST,tmp_path).run(provider_factory=factory)
    assert len(providers)==len({id(p) for p in providers})==12
    assert len(payloads)==len(result['trials'])==12
    assert len({r['task_id'] for r in result['trials']})==6
    assert all(r['state']=='COMPLETED' for r in result['schedule'])
    assert result['budget']['arms']['OFF']['request_count']==6
    assert result['budget']['arms']['ON']['request_count']==6
    assert result['budget']['reported_tokens']==84
    assert result['summary']['live_task_success_rate']=='NOT_RUN'
    assert all(p.get('temperature')==0 for p in payloads)
    assert all('offline_plan' not in json.dumps(p) for p in payloads)


def test_pilot_retains_runtime_evidence_outside_sandbox_for_recovery(tmp_path):
    from minicode.eval.coding_fixtures import CodingFixtureMaterializer
    from minicode.eval.pilot_inputs import load_pilot_dataset
    dataset=load_pilot_dataset(MANIFEST)
    locations=[]
    with CodingFixtureMaterializer(temporary_root=tmp_path,retain_workspace=True,
            workspace_created=lambda p:locations.append(p)).materialize(dataset,dataset.cases[0]) as fixture:
        path=fixture.workspace
    assert path.is_dir() and locations==[path]


def test_pilot_rejects_implicit_adapter_model_before_transport(tmp_path,monkeypatch):
    from minicode.eval import pilot_execution
    from minicode.runtime.experiment_budget import PriceSnapshot
    from dataclasses import asdict
    from test_container_sandbox import image_id
    from minicode.llm.claude import ClaudeAdapter
    from minicode.llm.config import LLMSettings
    from pydantic import SecretStr
    monkeypatch.setattr(pilot_execution,'collect_readiness_evidence',lambda *a,**kw:{'LIVE_PILOT_READY':'READY'})
    config=PilotConfig(authorized=True,pilot_kind='smoke',model='claude-opus-5',
        base_url='https://provider.invalid/v1',sandbox_image_id=image_id(),
        request_input_tokens_upper_bound=100,request_bound_source='synthetic',request_bound_verified=True,
        price_snapshot=asdict(PriceSnapshot(provider='claude',model='claude-opus-5',version='synthetic',
            currency='USD',effective_date='2026-10-15',source='synthetic',input_per_million='1',output_per_million='2')))
    sent=[]
    def factory():
        return ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model='',
            base_url=config.base_url,api_key=SecretStr('SYNTHETIC'),max_retries=config.max_retries,
            timeout_seconds=config.request_timeout_seconds),transport=lambda *a:sent.append(1))
    with pytest.raises(ValueError,match='pilot_provider_settings_mismatch'):
        PilotExperiment(config,MANIFEST,tmp_path).run(provider_factory=factory)
    assert not sent
