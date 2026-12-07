from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import SecretStr

from minicode.runtime.budget import BudgetExhausted, TrialBudget, budget_scope
from minicode.llm.config import LLMSettings
from minicode.llm.kimi import KimiAdapter, LLMTransientError
from minicode.llm.claude import ClaudeAdapter


def settings():
    return LLMSettings(enabled=True, provider='claude', api_key=SecretStr('test'),
                       base_url='https://provider.invalid', model='test', max_retries=5)


def test_atomic_attempt_reservation():
    budget = TrialBudget(max_model_calls=5, max_wall_time_seconds=60)
    def reserve(_):
        try:
            budget.reserve_model_attempt()
            return True
        except BudgetExhausted:
            return False
    with ThreadPoolExecutor(max_workers=16) as pool:
        assert sum(pool.map(reserve, range(100))) == 5
    assert budget.snapshot()['model_call_count'] == 5
    assert budget.reason == 'max_model_calls_exhausted'


@pytest.mark.parametrize('adapter', [KimiAdapter, ClaudeAdapter])
def test_retries_are_attempts_and_never_send_sixth_request(adapter):
    sent = []
    def transport(*args):
        sent.append(args)
        raise LLMTransientError('retry')
    provider = adapter(settings(), transport=transport)
    budget = TrialBudget(max_model_calls=5, max_wall_time_seconds=60)
    with budget_scope(budget), pytest.raises(BudgetExhausted):
        provider._request_with_retries({'max_tokens': 32})
    assert len(sent) == 5
    assert budget.snapshot()['model_call_count'] == 5


def test_reaching_cap_without_requesting_more_is_not_exhaustion():
    budget = TrialBudget(max_model_calls=1, max_wall_time_seconds=60)
    budget.reserve_model_attempt()
    budget.check()
    assert budget.reason is None


def test_deadline_blocks_model_and_tool_boundaries():
    now = [0.0]
    budget = TrialBudget(max_model_calls=5, max_wall_time_seconds=1, clock=lambda: now[0])
    now[0] = 1.0
    with pytest.raises(BudgetExhausted, match='wall_time_exhausted'):
        budget.reserve_model_attempt()
    assert budget.snapshot()['model_call_count'] == 0


def test_usage_missing_is_unknown_not_zero():
    budget = TrialBudget(max_model_calls=1, max_wall_time_seconds=60)
    budget.reserve_model_attempt()
    budget.record_usage(None)
    assert budget.snapshot()['token_usage']['complete'] is False


@pytest.mark.parametrize('adapter', [KimiAdapter, ClaudeAdapter])
def test_stream_retry_is_charged_before_transport(adapter):
    sent = []
    def transport(*args):
        sent.append(args)
        raise LLMTransientError('stream retry')
    provider = adapter(settings(), stream_transport=transport)
    budget = TrialBudget(max_model_calls=2, max_wall_time_seconds=60)
    with budget_scope(budget), pytest.raises(BudgetExhausted):
        provider._request_stream_with_retries({'max_tokens': 32}, [], lambda _: None)
    assert len(sent) == 2


def test_failed_attempt_counts_and_cannot_be_refunded():
    def transport(*args):
        raise RuntimeError('unexpected transport failure')
    provider = KimiAdapter(settings(), transport=transport)
    budget = TrialBudget(max_model_calls=1, max_wall_time_seconds=60)
    from minicode.llm.kimi import LLMAdapterError
    with budget_scope(budget), pytest.raises(LLMAdapterError):
        provider._request_with_retries({})
    assert budget.calls == 1


def test_hard_token_budget_fails_before_any_request():
    sent = []
    provider = ClaudeAdapter(settings(), transport=lambda *args: sent.append(args))
    budget = TrialBudget(max_model_calls=3, max_wall_time_seconds=60, max_tokens=5000)
    with budget_scope(budget), pytest.raises(ValueError, match='hard_token_budget_not_supported'):
        provider._request_with_retries({})
    assert not sent


def test_usage_is_recorded_at_transport_boundary():
    provider = ClaudeAdapter(settings(), transport=lambda *args: {
        'usage': {'prompt_tokens': 17, 'completion_tokens': 3}})
    budget = TrialBudget(max_model_calls=1, max_wall_time_seconds=60)
    with budget_scope(budget):
        provider._request_with_retries({})
    assert budget.snapshot()['token_usage'] == {
        'prompt_tokens': 17, 'completion_tokens': 3, 'total_tokens': 20, 'complete': True}
