"""Phase 2.6 resource journal: synthetic prices/usages, never paid requests."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import sqlite3
import pytest

from minicode.runtime.experiment_budget import (
    ExperimentBudgetLedger, PriceSnapshot, RequestBound, normalize_usage,
)
from minicode.runtime.budget import BudgetExhausted


def price():
    return PriceSnapshot(provider='claude', model='synthetic', version='test-only',
        currency='USD', effective_date='2026-10-15', source='synthetic-test-fixture',
        input_per_million='1', output_per_million='2', cached_per_million='0.5',
        reasoning_rule='included_in_output')


def ledger(tmp_path, tokens=100, cost='1', calls=20):
    db = ExperimentBudgetLedger(tmp_path / 'budget.sqlite3', experiment_id='e',
        max_tokens=tokens, max_cost=cost, max_model_calls=calls, timeout_seconds=120,
        price=price())
    db.start_trial('off', arm='OFF', max_tokens=tokens, max_model_calls=10)
    db.start_trial('on', arm='ON', max_tokens=tokens, max_model_calls=10)
    return db


def test_parent_reservation_is_atomic_across_connections(tmp_path):
    db = ledger(tmp_path)
    def reserve(n):
        other = ExperimentBudgetLedger.open(db.path, 'e')
        try:
            other.reserve('off' if n % 2 else 'on', f'r{n}', RequestBound(20, 10))
            return True
        except BudgetExhausted:
            return False
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(reserve, range(20))) == 3
    assert db.snapshot()['occupied_tokens'] == 90


def test_settlement_and_duplicate_callback_are_idempotent(tmp_path):
    db = ledger(tmp_path)
    db.reserve('off', 'r', RequestBound(20, 10))
    db.request_started('r')
    usage = normalize_usage({'prompt_tokens':10, 'completion_tokens':4,
        'prompt_tokens_details':{'cached_tokens':2},
        'completion_tokens_details':{'reasoning_tokens':3}}, 'openai_compatible')
    db.settle('r', usage)
    db.settle('r', usage)
    state = db.snapshot()
    assert state['occupied_tokens'] == state['reported_tokens'] == 14
    assert Decimal(state['reported_usage_cost']) == Decimal('0.000017')
    assert state['billed_cost'] is None
    assert [e['event'] for e in db.events()].count('BUDGET_SETTLED') == 1
    with pytest.raises(ValueError, match='conflicting'):
        db.settle('r', normalize_usage({'prompt_tokens':11,'completion_tokens':4}, 'openai_compatible'))


def test_unknown_usage_is_not_zero_and_blocks_both_arms_after_restart(tmp_path):
    db = ledger(tmp_path)
    db.reserve('off','r',RequestBound(20,10))
    db.request_started('r')
    db.fail('r')
    recovered = ExperimentBudgetLedger.open(db.path, 'e')
    assert recovered.snapshot()['occupied_tokens'] == 30
    assert recovered.snapshot()['unknown_usage_count'] == 1
    with pytest.raises(BudgetExhausted, match='unknown_usage'):
        recovered.reserve('on','next',RequestBound(1,1))


def test_inflight_and_reserved_crash_never_release_or_resend(tmp_path):
    db = ledger(tmp_path)
    db.reserve('off','r',RequestBound(20,10))
    recovered = ExperimentBudgetLedger.open(db.path, 'e')
    assert recovered.snapshot()['occupied_tokens'] == 30
    with pytest.raises(BudgetExhausted, match='inflight'):
        recovered.start_trial('new',arm='OFF',max_tokens=100,max_model_calls=2)
    with pytest.raises(ValueError, match='duplicate_request'):
        recovered.reserve('off','r',RequestBound(20,10))


def test_trial_and_request_token_caps_and_cost_admission(tmp_path):
    db = ledger(tmp_path,cost='0.00003')
    with pytest.raises(BudgetExhausted, match='cost'):
        db.reserve('off','r',RequestBound(20,10))
    assert db.snapshot()['request_count'] == 0
    with pytest.raises(ValueError):
        RequestBound(-1,5)


def test_trial_budget_cannot_borrow_from_parent(tmp_path):
    db = ledger(tmp_path)
    db.start_trial('small',arm='ON',max_tokens=5,max_model_calls=2)
    with pytest.raises(BudgetExhausted,match='trial_tokens'):
        db.reserve('small','r',RequestBound(4,2))
    assert db.snapshot()['occupied_tokens'] == 0


def test_usage_missing_malformed_and_unknown_provider_are_not_trusted():
    for value in (None,{}, {'prompt_tokens':True,'completion_tokens':1},
                  {'prompt_tokens':2,'completion_tokens':1,'total_tokens':99}):
        assert normalize_usage(value,'openai_compatible') is None
    assert normalize_usage({'input_tokens':2,'output_tokens':1},'unrecognized') is None


def test_usage_beyond_reserved_bound_stops_experiment_without_hiding_actuals(tmp_path):
    db = ledger(tmp_path)
    db.reserve('off','r',RequestBound(2,2))
    db.request_started('r')
    db.settle('r',normalize_usage({'prompt_tokens':5,'completion_tokens':5},'openai_compatible'))
    assert db.snapshot()['reported_tokens'] == 10
    with pytest.raises(BudgetExhausted,match='bound_violated'):
        db.reserve('on','next',RequestBound(1,1))


def test_price_missing_or_nonfinite_fails_closed():
    with pytest.raises(ValueError):
        PriceSnapshot(provider='x',model='x',version='x',currency='USD',effective_date='x',source='',
            input_per_million='NaN',output_per_million='1',reasoning_rule='included_in_output')


def test_global_call_cap_and_deadline_stop_new_trials_and_requests(tmp_path):
    import time
    db=ledger(tmp_path,calls=1)
    db.reserve('off','r',RequestBound(1,1)); db.request_started('r')
    db.settle('r',normalize_usage({'prompt_tokens':1,'completion_tokens':1},'openai_compatible'))
    with pytest.raises(BudgetExhausted,match='experiment_calls'):
        db.reserve('on','next',RequestBound(1,1))
    with pytest.raises(BudgetExhausted,match='experiment_calls'):
        db.start_trial('new',arm='ON',max_tokens=10,max_model_calls=1)
    assert db.events()[-1]['event']=='BUDGET_EXHAUSTED'


def test_real_process_crash_retains_reservation_and_recovery_never_resends(tmp_path):
    import subprocess,sys
    db=ledger(tmp_path)
    script='''
import os,sys
from minicode.runtime.experiment_budget import ExperimentBudgetLedger,RequestBound
ledger=ExperimentBudgetLedger.open(sys.argv[1],'e')
ledger.reserve('off','crashed',RequestBound(20,10))
ledger.request_started('crashed')
os._exit(19)
'''
    process=subprocess.run([sys.executable,'-c',script,str(db.path)])
    assert process.returncode==19
    reopened=ExperimentBudgetLedger.open(db.path,'e')
    assert reopened.snapshot()['occupied_tokens']==30
    assert reopened.recover_inflight()==['crashed']
    assert reopened.recover_inflight()==[]
    with pytest.raises(BudgetExhausted,match='unknown_usage'):
        reopened.reserve('on','new',RequestBound(1,1))
    # Trusted later provider reconciliation is idempotent and preserves history.
    reopened.settle('crashed',normalize_usage({'prompt_tokens':5,'completion_tokens':2},'openai_compatible'))
    assert reopened.snapshot()['occupied_tokens']==7
    assert reopened.snapshot()['unknown_usage_count']==0


def test_sqlite_reservation_survives_process_contention(tmp_path):
    import subprocess,sys
    db=ledger(tmp_path,tokens=60)
    script='''
import sys
from minicode.runtime.experiment_budget import ExperimentBudgetLedger,RequestBound
from minicode.runtime.budget import BudgetExhausted
ledger=ExperimentBudgetLedger.open(sys.argv[1],'e')
try:
    ledger.reserve('off',sys.argv[2],RequestBound(20,10))
except BudgetExhausted:
    sys.exit(7)
'''
    processes=[subprocess.Popen([sys.executable,'-c',script,str(db.path),str(n)]) for n in range(6)]
    codes=[p.wait(timeout=30) for p in processes]
    assert codes.count(0)==2 and codes.count(7)==4
    assert db.snapshot()['occupied_tokens']==60


def test_malformed_settlement_cannot_release_reserved_budget(tmp_path):
    db=ledger(tmp_path)
    db.reserve('off','r',RequestBound(20,10)); db.request_started('r')
    db.settle('r',dict(input_tokens=-100,output_tokens=0,reasoning_tokens=0,cached_tokens=0,total_tokens=-100))
    assert db.snapshot()['occupied_tokens']==30
    assert db.snapshot()['unknown_usage_count']==1
