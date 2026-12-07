"""Durable model-resource journal, deliberately separate from ToolCallLedger.

All monetary values use Decimal strings; integer micro-units are not rounded down.
Reservations, state changes and audit events commit in one SQLite transaction.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from datetime import date
import json
import sqlite3
import time
from pathlib import Path
from typing import Literal

from minicode.runtime.budget import BudgetExhausted


def _decimal(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError('invalid_price_or_cost') from exc
    if not result.is_finite() or result < 0:
        raise ValueError('invalid_price_or_cost')
    return result


@dataclass(frozen=True)
class PriceSnapshot:
    provider: str
    model: str
    version: str
    currency: str
    effective_date: str
    source: str
    input_per_million: str
    output_per_million: str
    cached_per_million: str | None = None
    reasoning_rule: Literal['included_in_output', 'separate'] = 'included_in_output'
    reasoning_per_million: str | None = None

    def __post_init__(self):
        if not all(isinstance(v, str) and v.strip() for v in (
            self.provider,self.model,self.version,self.currency,self.effective_date,self.source)):
            raise ValueError('incomplete_price_snapshot')
        try:
            date.fromisoformat(self.effective_date)
        except ValueError as exc:
            raise ValueError('invalid_price_effective_date') from exc
        if self.input_per_million is None or self.output_per_million is None:
            raise ValueError('required_token_price_missing')
        if self.reasoning_rule not in {'included_in_output','separate'}:
            raise ValueError('unsupported_reasoning_rule')
        for name in ('input_per_million','output_per_million','cached_per_million','reasoning_per_million'):
            value = getattr(self,name)
            if value is not None:
                _decimal(value)
        if self.reasoning_rule == 'separate' and self.reasoning_per_million is None:
            raise ValueError('reasoning_price_missing')

    def cost(self, usage):
        cached = usage['cached_tokens']
        # An unavailable cache price cannot be silently assumed to be a discount.
        cache_price = self.cached_per_million or self.input_per_million
        cost = ((usage['input_tokens']-cached)*_decimal(self.input_per_million)
                + cached*_decimal(cache_price)
                + usage['output_tokens']*_decimal(self.output_per_million))
        if self.reasoning_rule == 'separate':
            cost += usage['reasoning_tokens']*_decimal(self.reasoning_per_million)
        return cost / 1_000_000

    def upper_cost(self, bound):
        # Cached input can cost more than ordinary input in a configured price
        # snapshot. Reserve the largest possible input/output categories.
        ip = max(_decimal(self.input_per_million),_decimal(self.cached_per_million or self.input_per_million))
        op = _decimal(self.output_per_million)
        if self.reasoning_rule == 'separate':
            return (bound.input_tokens*ip + bound.output_tokens*op
                    + bound.reasoning_tokens*_decimal(self.reasoning_per_million)) / 1_000_000
        return (bound.input_tokens*ip + bound.output_tokens*op) / 1_000_000


@dataclass(frozen=True)
class RequestBound:
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int = 0

    def __post_init__(self):
        if any(type(n) is not int or n < 0 for n in asdict(self).values()) or self.output_tokens < 1:
            raise ValueError('invalid_request_bound')

    @property
    def total(self):
        return self.input_tokens + self.output_tokens + self.reasoning_tokens


def normalize_usage(raw, schema):
    """Explicit schemas only. Reasoning/cache are subsets for compatible usage.

    No tokenizer estimate is returned as reported usage. Native Anthropic usage
    is intentionally unsupported by the existing OpenAI-compatible adapters.
    """
    if schema != 'openai_compatible' or not isinstance(raw, dict):
        return None
    ip, op = raw.get('prompt_tokens'), raw.get('completion_tokens')
    if any(type(n) is not int or n < 0 for n in (ip,op)):
        return None
    details = raw.get('prompt_tokens_details')
    output_details = raw.get('completion_tokens_details')
    details = {} if details is None else details
    output_details = {} if output_details is None else output_details
    if any(k in raw for k in ('input_tokens','output_tokens','reasoning_tokens','cache_read_input_tokens')):
        return None
    if not isinstance(details, dict) or not isinstance(output_details, dict):
        return None
    cached, reasoning = details.get('cached_tokens',0), output_details.get('reasoning_tokens',0)
    if any(type(n) is not int or n < 0 for n in (cached,reasoning)) or cached > ip or reasoning > op:
        return None
    if 'total_tokens' in raw and (type(raw['total_tokens']) is not int or raw['total_tokens'] != ip+op):
        return None
    return dict(input_tokens=ip,output_tokens=op,cached_tokens=cached,reasoning_tokens=reasoning,total_tokens=ip+op)


class ExperimentBudgetLedger:
    def __init__(self, path, *, experiment_id, max_tokens, max_cost, max_model_calls,
                 timeout_seconds, price: PriceSnapshot):
        self.path = Path(path).resolve()
        self.experiment_id = experiment_id
        if any(type(n) is not int or n < 1 for n in (max_tokens,max_model_calls)) or timeout_seconds <= 0:
            raise ValueError('invalid_experiment_budget')
        if _decimal(max_cost) <= 0:
            raise ValueError('invalid_experiment_budget')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS experiment (
                  id TEXT PRIMARY KEY, config TEXT NOT NULL, deadline REAL NOT NULL, stopped TEXT);
                CREATE TABLE IF NOT EXISTS trial (
                  experiment TEXT, id TEXT, arm TEXT NOT NULL, max_tokens INTEGER NOT NULL,
                  max_calls INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'STARTED',
                  PRIMARY KEY(experiment,id));
                CREATE TABLE IF NOT EXISTS request (
                  experiment TEXT, id TEXT, trial TEXT NOT NULL, bound TEXT NOT NULL,
                  reserved_tokens INTEGER NOT NULL, reserved_cost TEXT NOT NULL,
                  state TEXT NOT NULL, usage TEXT, reported_cost TEXT,
                  PRIMARY KEY(experiment,id));
                CREATE TABLE IF NOT EXISTS event (
                  sequence INTEGER PRIMARY KEY AUTOINCREMENT, experiment TEXT NOT NULL,
                  request TEXT, event TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL);
            ''')
            db.execute('BEGIN IMMEDIATE')
            config = json.dumps(dict(max_tokens=max_tokens,max_cost=str(_decimal(max_cost)),
                max_model_calls=max_model_calls,timeout_seconds=timeout_seconds,price=asdict(price)),sort_keys=True)
            row = db.execute('SELECT config FROM experiment WHERE id=?',(experiment_id,)).fetchone()
            if row and row['config'] != config:
                raise ValueError('experiment_config_changed')
            db.execute('INSERT OR IGNORE INTO experiment VALUES (?,?,?,NULL)',
                (experiment_id,config,time.time()+timeout_seconds))
        self._load()

    @classmethod
    def open(cls,path,experiment_id):
        obj = object.__new__(cls)
        obj.path, obj.experiment_id = Path(path).resolve(), experiment_id
        obj._load()
        return obj

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self.path,timeout=30,isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        try:
            db.execute('BEGIN IMMEDIATE')
            yield db
            if db.in_transaction:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def _load(self):
        with self._connection() as db:
            row = db.execute('SELECT config FROM experiment WHERE id=?',(self.experiment_id,)).fetchone()
            if row is None:
                raise ValueError('experiment_not_found')
            self.config = json.loads(row['config'])
            self.price = PriceSnapshot(**self.config['price'])

    def _event(self,db,event,request=None,**payload):
        db.execute('INSERT INTO event(experiment,request,event,payload,created) VALUES (?,?,?,?,?)',
            (self.experiment_id,request,event,json.dumps(payload,sort_keys=True),time.time()))

    def _rows(self,db,trial=None):
        sql = 'SELECT * FROM request WHERE experiment=?'
        args = [self.experiment_id]
        if trial is not None:
            sql += ' AND trial=?'; args.append(trial)
        return db.execute(sql,args).fetchall()

    @staticmethod
    def _occupied(rows):
        return sum(json.loads(r['usage'])['total_tokens'] if r['state']=='SETTLED' else r['reserved_tokens'] for r in rows)

    @staticmethod
    def _cost(rows):
        return sum((_decimal(r['reported_cost']) if r['state']=='SETTLED' else _decimal(r['reserved_cost']) for r in rows),Decimal(0))

    def _check(self,db):
        row = db.execute('SELECT * FROM experiment WHERE id=?',(self.experiment_id,)).fetchone()
        if row['stopped']:
            raise BudgetExhausted(row['stopped'])
        if time.time() >= row['deadline']:
            self._exhaust(db,'experiment_wall_time_exhausted')

    def _exhaust(self,db,reason,request=None):
        self._event(db,'BUDGET_EXHAUSTED',request,reason=reason)
        if reason.startswith('experiment_'):
            db.execute('UPDATE experiment SET stopped=? WHERE id=?',(reason,self.experiment_id))
        # Persist rejection evidence even though the caller raises.
        db.commit()
        raise BudgetExhausted(reason)

    def start_trial(self,trial_id,*,arm,max_tokens,max_model_calls):
        if arm not in {'OFF','ON'} or min(max_tokens,max_model_calls) < 1:
            raise ValueError('invalid_trial')
        with self._connection() as db:
            self._check(db)
            rows=self._rows(db)
            for reason,denied in (
                ('experiment_calls_exhausted',len(rows)>=self.config['max_model_calls']),
                ('experiment_tokens_exhausted',self._occupied(rows)>=self.config['max_tokens']),
                ('experiment_cost_exhausted',self._cost(rows)>=_decimal(self.config['max_cost']))):
                if denied:
                    self._exhaust(db,reason)
            if any(r['state'] in {'RESERVED','STARTED','UNKNOWN_USAGE'} for r in self._rows(db)):
                self._exhaust(db,'inflight_requires_reconciliation')
            db.execute('INSERT INTO trial(experiment,id,arm,max_tokens,max_calls) VALUES (?,?,?,?,?)',
                (self.experiment_id,trial_id,arm,max_tokens,max_model_calls))
            self._event(db,'TRIAL_STARTED',trial=trial_id,arm=arm)

    def reserve(self,trial_id,request_id,bound: RequestBound,*,trial_token_cap=None,trial_call_cap=None):
        with self._connection() as db:
            if db.execute('SELECT 1 FROM request WHERE experiment=? AND id=?',(self.experiment_id,request_id)).fetchone():
                raise ValueError('duplicate_request_id')
            self._check(db)
            trial = db.execute('SELECT * FROM trial WHERE experiment=? AND id=?',(self.experiment_id,trial_id)).fetchone()
            if trial is None or trial['status'] != 'STARTED':
                raise ValueError('trial_not_started')
            all_rows, rows = self._rows(db),self._rows(db,trial_id)
            for reason,denied in (
                ('experiment_calls_exhausted',len(all_rows)>=self.config['max_model_calls']),
                ('trial_calls_exhausted',len(rows)>=min(trial['max_calls'],trial_call_cap if trial_call_cap is not None else trial['max_calls'])),
                ('experiment_tokens_exhausted',self._occupied(all_rows)+bound.total>self.config['max_tokens']),
                ('trial_tokens_exhausted',self._occupied(rows)+bound.total>min(trial['max_tokens'],trial_token_cap if trial_token_cap is not None else trial['max_tokens'])),
                ('experiment_cost_exhausted',self._cost(all_rows)+self.price.upper_cost(bound)>_decimal(self.config['max_cost']))):
                if denied:
                    self._exhaust(db,reason,request_id)
            db.execute('INSERT INTO request VALUES (?,?,?,?,?,?,?,NULL,NULL)',
                (self.experiment_id,request_id,trial_id,json.dumps(asdict(bound)),bound.total,
                 str(self.price.upper_cost(bound)),'RESERVED'))
            self._event(db,'BUDGET_RESERVED',request_id,trial=trial_id,tokens=bound.total,
                        estimated_cost=str(self.price.upper_cost(bound)))

    def request_started(self,request_id):
        with self._connection() as db:
            self._check(db)
            result = db.execute("UPDATE request SET state='STARTED' WHERE experiment=? AND id=? AND state='RESERVED'",
                (self.experiment_id,request_id))
            if result.rowcount != 1:
                raise ValueError('request_not_reserved_or_already_started')
            self._event(db,'REQUEST_STARTED',request_id)

    def settle(self,request_id,usage):
        fields = {'input_tokens','output_tokens','reasoning_tokens','cached_tokens','total_tokens'}
        valid = (isinstance(usage,dict) and set(usage)==fields
                 and all(type(n) is int and n>=0 for n in usage.values()))
        if valid:
            expected = usage['input_tokens']+usage['output_tokens']
            if self.price.reasoning_rule=='separate':
                expected += usage['reasoning_tokens']
            valid = (usage['cached_tokens']<=usage['input_tokens']
                and usage['total_tokens']==expected
                and (self.price.reasoning_rule=='separate' or usage['reasoning_tokens']<=usage['output_tokens']))
        if not valid:
            self.fail(request_id,failed=False)
            return
        with self._connection() as db:
            row = db.execute('SELECT * FROM request WHERE experiment=? AND id=?',(self.experiment_id,request_id)).fetchone()
            if row is None or row['state']=='RESERVED':
                raise ValueError('request_not_started')
            encoded = json.dumps(usage,sort_keys=True)
            if row['state']=='SETTLED':
                if row['usage'] != encoded:
                    raise ValueError('conflicting_usage_callback')
                return
            bound = RequestBound(**json.loads(row['bound']))
            cost = self.price.cost(usage)
            violated = (usage['input_tokens']>bound.input_tokens or usage['output_tokens']>bound.output_tokens
                        or (self.price.reasoning_rule=='separate' and usage['reasoning_tokens']>bound.reasoning_tokens)
                        or cost>_decimal(row['reserved_cost']))
            self._event(db,'USAGE_REPORTED',request_id,usage=usage,reported_usage_cost=str(cost))
            db.execute("UPDATE request SET state='SETTLED', usage=?, reported_cost=? WHERE experiment=? AND id=?",
                (encoded,str(cost),self.experiment_id,request_id))
            self._event(db,'BUDGET_SETTLED',request_id,tokens=usage['total_tokens'],reported_usage_cost=str(cost))
            if violated:
                db.execute('UPDATE experiment SET stopped=? WHERE id=?',('request_bound_violated',self.experiment_id))
                self._event(db,'BUDGET_EXHAUSTED',request_id,reason='request_bound_violated')
            # Unknown usage reconciliation may clear only its own stop reason.
            elif not any(r['state']=='UNKNOWN_USAGE' for r in self._rows(db)):
                db.execute("UPDATE experiment SET stopped=NULL WHERE id=? AND stopped='unknown_usage'",(self.experiment_id,))

    def fail(self,request_id,*,failed=True):
        with self._connection() as db:
            row = db.execute('SELECT state FROM request WHERE experiment=? AND id=?',(self.experiment_id,request_id)).fetchone()
            if row is None:
                raise ValueError('request_not_found')
            if row['state'] in {'SETTLED','UNKNOWN_USAGE'}:
                return
            if failed:
                self._event(db,'REQUEST_FAILED',request_id)
            db.execute("UPDATE request SET state='UNKNOWN_USAGE' WHERE experiment=? AND id=?",(self.experiment_id,request_id))
            db.execute("UPDATE experiment SET stopped=COALESCE(stopped,'unknown_usage') WHERE id=?",(self.experiment_id,))
            self._event(db,'USAGE_UNKNOWN',request_id,reservation_retained=True)

    def recover_inflight(self):
        # Explicit startup/recovery operation. Never call during active execution.
        with self._connection() as db:
            ids = [r['id'] for r in self._rows(db) if r['state'] in {'RESERVED','STARTED'}]
        for request_id in ids:
            self.fail(request_id)
        return ids

    def check(self):
        with self._connection() as db:
            self._check(db)

    def finish_trial(self,trial_id,status='COMPLETED'):
        with self._connection() as db:
            if any(r['state'] in {'RESERVED','STARTED'} for r in self._rows(db,trial_id)):
                raise ValueError('inflight_requires_reconciliation')
            db.execute('UPDATE trial SET status=? WHERE experiment=? AND id=?',(status,self.experiment_id,trial_id))
            self._event(db,'TRIAL_FINISHED',trial=trial_id,status=status)

    def snapshot(self):
        with self._connection() as db:
            return self._snapshot(db)

    def _snapshot(self,db):
        rows = self._rows(db)
        reported = [r for r in rows if r['state']=='SETTLED']
        arms = {}
        for arm in ('OFF','ON'):
            ids = {r['id'] for r in db.execute('SELECT id FROM trial WHERE experiment=? AND arm=?',(self.experiment_id,arm))}
            selected = [r for r in rows if r['trial'] in ids]
            arms[arm] = dict(request_count=len(selected),occupied_tokens=self._occupied(selected),occupied_cost=str(self._cost(selected)))
        return dict(experiment_id=self.experiment_id,request_count=len(rows),
            reserved_tokens=sum(r['reserved_tokens'] for r in rows if r['state']!='SETTLED'),
            reported_tokens=sum(json.loads(r['usage'])['total_tokens'] for r in reported),
            occupied_tokens=self._occupied(rows),occupied_cost=str(self._cost(rows)),
            estimated_cost=str(sum((_decimal(r['reserved_cost']) for r in rows),Decimal(0))),
            reported_usage_cost=str(sum((_decimal(r['reported_cost']) for r in reported),Decimal(0))),
            billed_cost=None,unknown_usage_count=sum(r['state']=='UNKNOWN_USAGE' for r in rows),
            incomplete_request_ids=[r['id'] for r in rows if r['state']!='SETTLED'],arms=arms,
            price_snapshot=asdict(self.price))

    def events(self):
        with self._connection() as db:
            return [dict(r) for r in db.execute('SELECT * FROM event WHERE experiment=? ORDER BY sequence',(self.experiment_id,))]

    def trial_requests(self,trial_id):
        with self._connection() as db:
            return [dict(id=r['id'],tokens=json.loads(r['usage'])['total_tokens'] if r['state']=='SETTLED'
                else r['reserved_tokens']) for r in self._rows(db,trial_id)]

    def remaining_seconds(self):
        with self._connection() as db:
            self._check(db)
            return max(0.001,db.execute('SELECT deadline FROM experiment WHERE id=?',
                (self.experiment_id,)).fetchone()['deadline']-time.time())

    def configure_schedule(self,schedule,fingerprint):
        with self._connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS schedule (experiment TEXT, id TEXT, entry TEXT, state TEXT, result TEXT, PRIMARY KEY(experiment,id))')
            records=db.execute("SELECT payload FROM event WHERE experiment=? AND event='SCHEDULE_CONFIGURED'",(self.experiment_id,)).fetchall()
            if records:
                if json.loads(records[0]['payload']) != dict(schedule=schedule,fingerprint=fingerprint):
                    raise ValueError('pilot_schedule_or_config_changed')
                return
            for index,entry in enumerate(schedule):
                db.execute('INSERT INTO schedule VALUES (?,?,?,?,NULL)',(self.experiment_id,str(index),json.dumps(entry,sort_keys=True),'PENDING'))
            self._event(db,'SCHEDULE_CONFIGURED',schedule=schedule,fingerprint=fingerprint)

    def scheduled_trials(self):
        with self._connection() as db:
            return [dict(id=r['id'],entry=json.loads(r['entry']),state=r['state'],
                result=json.loads(r['result']) if r['result'] else None) for r in
                db.execute('SELECT * FROM schedule WHERE experiment=? ORDER BY CAST(id AS INTEGER)',(self.experiment_id,))]

    def schedule_started(self,trial_id):
        with self._connection() as db:
            row=db.execute("UPDATE schedule SET state='STARTED' WHERE experiment=? AND id=? AND state='PENDING'",(self.experiment_id,trial_id))
            if row.rowcount!=1:
                raise ValueError('scheduled_trial_not_pending')
            self._event(db,'SCHEDULE_TRIAL_STARTED',trial=trial_id)

    def record_trial_result(self,trial_id,result):
        encoded=json.dumps(result,sort_keys=True)
        with self._connection() as db:
            row=db.execute('SELECT result FROM schedule WHERE experiment=? AND id=?',(self.experiment_id,trial_id)).fetchone()
            if row is None:
                raise ValueError('trial_not_scheduled')
            if row['result']:
                if row['result']!=encoded:
                    raise ValueError('conflicting_trial_result')
                return
            db.execute("UPDATE schedule SET state='COMPLETED',result=? WHERE experiment=? AND id=?",(encoded,self.experiment_id,trial_id))
            self._event(db,'TRIAL_RESULT_RECORDED',trial=trial_id,result=result)

    def skip_pending(self,reason):
        with self._connection() as db:
            db.execute('UPDATE experiment SET stopped=COALESCE(stopped,?) WHERE id=?',(reason,self.experiment_id))
            db.execute("UPDATE schedule SET state='NOT_EXECUTED',result=? WHERE experiment=? AND state='PENDING'",
                (json.dumps(dict(reason=reason)),self.experiment_id))
            self._event(db,'PENDING_TRIALS_NOT_EXECUTED',reason=reason)

    def trial_snapshot(self,trial_id):
        with self._connection() as db:
            rows=self._rows(db,trial_id)
            settled=[r for r in rows if r['state']=='SETTLED']
            return dict(request_count=len(rows),occupied_tokens=self._occupied(rows),
                reported_tokens=sum(json.loads(r['usage'])['total_tokens'] for r in settled),
                prompt_tokens=sum(json.loads(r['usage'])['input_tokens'] for r in settled),
                completion_tokens=sum(json.loads(r['usage'])['output_tokens'] for r in settled),
                reserved_tokens=sum(r['reserved_tokens'] for r in rows if r['state']!='SETTLED'),
                estimated_tokens=None,unknown_usage_count=sum(r['state']=='UNKNOWN_USAGE' for r in rows),
                complete=len(rows)==len(settled),occupied_cost=str(self._cost(rows)),
                reported_usage_cost=str(sum((_decimal(r['reported_cost']) for r in settled),Decimal(0))),
                request_ids=[r['id'] for r in rows])

    def evidence_snapshot(self):
        with self._connection() as db:
            events=[dict(r) for r in db.execute('SELECT * FROM event WHERE experiment=? ORDER BY sequence',(self.experiment_id,))]
            schedule=[dict(id=r['id'],entry=json.loads(r['entry']),state=r['state'],
                result=json.loads(r['result']) if r['result'] else None) for r in
                db.execute('SELECT * FROM schedule WHERE experiment=? ORDER BY CAST(id AS INTEGER)',(self.experiment_id,))]
            return dict(budget=self._snapshot(db),budget_events=events,schedule=schedule,
                budget_event_sequence=events[-1]['sequence'] if events else 0)

    def record_workspace(self,trial_id,path):
        with self._connection() as db:
            self._event(db,'TRIAL_WORKSPACE',trial=trial_id,workspace=str(path))
