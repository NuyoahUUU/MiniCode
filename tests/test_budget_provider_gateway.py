import pytest
from pydantic import SecretStr
from minicode.llm.claude import ClaudeAdapter
from minicode.llm.kimi import KimiAdapter, LLMTransientError
from minicode.llm.config import LLMSettings
from minicode.runtime.budget import TrialBudget, budget_scope, BudgetExhausted
from minicode.runtime.experiment_budget import ExperimentBudgetLedger, PriceSnapshot, RequestBound
from minicode.runtime.model_resources import ModelResourceBudget, model_resource_scope


def resources(tmp_path, **kwargs):
    ledger=ExperimentBudgetLedger(tmp_path/'journal.db',experiment_id='e',max_tokens=1000,
        max_cost='1',max_model_calls=5,timeout_seconds=60,price=PriceSnapshot(
        provider='claude',model='test',version='synthetic',currency='USD',effective_date='2026-10-15',
        source='test-fixture',input_per_million='1',output_per_million='2'))
    ledger.start_trial('t',arm='OFF',max_tokens=1000,max_model_calls=5)
    return ModelResourceBudget(ledger,'t',request_input_bound=100,max_output_tokens=32,
        bound_source='synthetic-test-contract',bound_verified=True,**kwargs)


@pytest.mark.parametrize('adapter',[ClaudeAdapter,KimiAdapter])
def test_gateway_settles_before_return_and_limits_each_output(tmp_path,adapter):
    resource=resources(tmp_path)
    # Price and adapter identity must match, no silent provider mismatch.
    settings=LLMSettings(enabled=True,provider='claude',model='test',api_key=SecretStr('SYNTHETIC'),max_retries=0)
    sent=[]
    def transport(url,payload,headers,timeout):
        sent.append(dict(payload))
        return {'usage':{'prompt_tokens':10,'completion_tokens':2}}
    provider=adapter(settings,transport=transport)
    trial=TrialBudget(max_model_calls=5,max_wall_time_seconds=60,max_tokens=1000)
    with budget_scope(trial),model_resource_scope(resource):
        provider._request_with_retries({'model':'test','max_tokens':128,'messages':[]})
    assert sent[0]['max_tokens']==32
    assert resource.ledger.snapshot()['reported_tokens']==12
    assert resource.ledger.snapshot()['request_count']==trial.calls==1


def test_retry_error_usage_unknown_stops_before_second_send(tmp_path):
    resource=resources(tmp_path)
    sent=[]
    def transport(*args):
        sent.append(1)
        raise LLMTransientError('synthetic failure')
    provider=ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model='test',
        api_key=SecretStr('test'),max_retries=5),transport=transport)
    with budget_scope(TrialBudget(max_model_calls=5,max_wall_time_seconds=60)),model_resource_scope(resource):
        with pytest.raises(BudgetExhausted,match='unknown_usage'):
            provider._request_with_retries({'model':'test','max_tokens':32})
    assert len(sent)==1
    assert resource.ledger.snapshot()['reserved_tokens']==132


def test_unverified_bound_blocks_before_transport(tmp_path):
    resource=resources(tmp_path)
    resource.bound_verified=False
    with model_resource_scope(resource),pytest.raises(ValueError,match='request_bound_unverified'):
        resource.start({'max_tokens':32,'model':'test'})
    assert resource.ledger.snapshot()['request_count']==0


def test_stream_usage_is_settled_once_not_once_per_chunk(tmp_path):
    resource=resources(tmp_path)
    from minicode.runtime.model_resources import resource_attempt
    with model_resource_scope(resource),resource_attempt({'model':'test','max_tokens':32},'claude'):
        resource.observe_usage({'prompt_tokens':10,'completion_tokens':2})
        resource.observe_usage({'prompt_tokens':10,'completion_tokens':2})
    assert resource.ledger.snapshot()['reported_tokens']==12
    assert sum(e['event']=='BUDGET_SETTLED' for e in resource.ledger.events())==1


def test_resource_scope_is_visible_in_trial_evidence(tmp_path):
    resource=resources(tmp_path)
    trial=TrialBudget(max_model_calls=5,max_wall_time_seconds=60)
    with model_resource_scope(resource):
        assert trial.snapshot()['experiment_budget']['experiment_id']=='e'


def test_trial_smaller_token_limit_cannot_be_bypassed_by_resource_scope(tmp_path):
    resource=resources(tmp_path)
    trial=TrialBudget(max_model_calls=5,max_wall_time_seconds=60,max_tokens=5)
    provider=ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model='test',api_key=SecretStr('test')),
        transport=lambda *args: pytest.fail('must not send'))
    with budget_scope(trial),model_resource_scope(resource),pytest.raises(BudgetExhausted,match='trial_tokens'):
        provider._request_with_retries({'model':'test','max_tokens':32})


def test_trusted_late_response_settles_even_when_trial_deadline_has_expired(tmp_path):
    resource=resources(tmp_path)
    now=[0.0]
    trial=TrialBudget(max_model_calls=2,max_wall_time_seconds=1,clock=lambda:now[0])
    def transport(*args):
        now[0]=2.0
        return {'usage':{'prompt_tokens':5,'completion_tokens':2}}
    provider=ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model='test',api_key=SecretStr('test')),
        transport=transport)
    with budget_scope(trial),model_resource_scope(resource),pytest.raises(BudgetExhausted,match='wall_time'):
        provider._request_with_retries({'model':'test','max_tokens':32})
    assert resource.ledger.snapshot()['reported_tokens']==7
    assert resource.ledger.snapshot()['unknown_usage_count']==0


@pytest.mark.parametrize('reason',['unknown_usage','request_bound_violated'])
def test_uncertain_provider_usage_is_error_not_capability_timeout(reason):
    from test_eval_coding_verdict import _result
    from minicode.eval.coding_verdict import CodingVerdictEngine,CodingFailureStage
    from minicode.eval.coding_contracts import CodingTrialVerdict
    evidence,observation=_result()
    evidence.terminal_reason=reason
    verdict=CodingVerdictEngine().decide(evidence,observation)
    assert verdict.verdict==CodingTrialVerdict.ERROR
    assert verdict.primary_failure_stage==CodingFailureStage.PROVIDER


def test_tighter_trial_call_limit_does_not_create_phantom_unknown_request(tmp_path):
    resource=resources(tmp_path)
    trial=TrialBudget(max_model_calls=1,max_wall_time_seconds=60)
    sent=[]
    def transport(*args):
        sent.append(1)
        return {'usage':{'prompt_tokens':5,'completion_tokens':2}}
    provider=ClaudeAdapter(LLMSettings(enabled=True,provider='claude',model='test',api_key=SecretStr('test')),
        transport=transport)
    with budget_scope(trial),model_resource_scope(resource):
        provider._request_with_retries({'model':'test','max_tokens':32})
        with pytest.raises(BudgetExhausted):
            provider._request_with_retries({'model':'test','max_tokens':32})
    assert sent==[1]
    assert resource.ledger.snapshot()['request_count']==1
    assert resource.ledger.snapshot()['unknown_usage_count']==0

    assert trial.snapshot()['terminal_reason']=='trial_calls_exhausted'
