"""Transport-scoped resource admission. Context is copied with model I/O workers."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
from uuid import uuid4

from minicode.runtime.experiment_budget import RequestBound, normalize_usage

_CURRENT = ContextVar('model_resource_budget',default=None)
_ATTEMPT = ContextVar('model_resource_attempt',default=None)


class ModelResourceBudget:
    def __init__(self,ledger,trial_id,*,request_input_bound,max_output_tokens,
                 bound_source,bound_verified=False,usage_schema='openai_compatible',
                 max_payload_bytes=256000,force_temperature=0):
        if min(request_input_bound,max_output_tokens,max_payload_bytes)<1 or not bound_source:
            raise ValueError('invalid_request_bound')
        self.tool_timeout_seconds = 30
        self.ledger,self.trial_id = ledger,trial_id
        self.request_input_bound,self.max_output_tokens = request_input_bound,max_output_tokens
        self.bound_source,self.bound_verified = bound_source,bound_verified
        self.usage_schema,self.max_payload_bytes = usage_schema,max_payload_bytes
        self.force_temperature = force_temperature

    def check(self):
        self.ledger.check()

    def start(self,payload,provider=None,model=None):
        if not self.bound_verified:
            raise ValueError('request_bound_unverified')
        if self.usage_schema!='openai_compatible' or self.ledger.price.reasoning_rule!='included_in_output':
            raise ValueError('provider_usage_contract_unsupported')
        if ((provider is not None and provider!=self.ledger.price.provider)
                or (model is not None and model!=self.ledger.price.model)
                or payload.get('model')!=self.ledger.price.model):
            raise ValueError('provider_price_identity_mismatch')
        output = payload.get('max_tokens')
        if type(output) is not int or output<1:
            raise ValueError('request_output_limit_missing')
        # A verified provider-specific upper bound is required. Payload size is
        # an extra rejection guard, NEVER a reported or certified token count.
        payload['max_tokens']=min(output,self.max_output_tokens)
        if self.force_temperature is not None:
            payload['temperature']=self.force_temperature
        if len(json.dumps(payload,ensure_ascii=False).encode())>self.max_payload_bytes:
            raise ValueError('request_payload_bound_exceeded')
        bound=RequestBound(self.request_input_bound,payload['max_tokens'])
        request_id='model-request-'+uuid4().hex
        from minicode.runtime.budget import current_budget
        trial = current_budget()
        try:
            self.ledger.reserve(self.trial_id,request_id,bound,
                trial_token_cap=trial.max_tokens if trial is not None else None,
                trial_call_cap=trial.max_model_calls if trial is not None else None)
        except Exception as exc:
            from minicode.runtime.budget import BudgetExhausted
            if isinstance(exc,BudgetExhausted) and trial is not None:
                with trial.lock:
                    trial.reason=exc.reason
            raise
        self.ledger.request_started(request_id)
        return request_id

    def observe_usage(self,raw,*,complete=False):
        attempt=_ATTEMPT.get()
        if attempt is not None:
            usage=normalize_usage(raw,self.usage_schema)
            if complete:
                attempt['complete']=True
            # Streaming reports are cumulative snapshots; settle exactly once
            # after a complete response. Any malformed snapshot is fail-closed.
            if usage is None:
                attempt['malformed']=True
            else:
                previous=attempt['usage']
                if previous and any(usage[k]<previous[k] for k in ('input_tokens','output_tokens')):
                    attempt['malformed']=True
                attempt['usage']=usage


@contextmanager
def model_resource_scope(resource):
    token=_CURRENT.set(resource)
    try:
        yield resource
    finally:
        _CURRENT.reset(token)


def current_resources():
    return _CURRENT.get()


def observe_model_usage(usage,*,complete=False):
    resource=_CURRENT.get()
    if resource is not None:
        resource.observe_usage(usage,complete=complete)


@contextmanager
def resource_attempt(payload,provider=None,model=None):
    resource=_CURRENT.get()
    if resource is None:
        yield
        return
    request_id=resource.start(payload,provider,model)
    attempt=dict(id=request_id,usage=None,malformed=False,complete=False,failed=False)
    token=_ATTEMPT.set(attempt)
    try:
        yield
    except BaseException:
        # Even if an error body contained usage, incomplete streaming or
        # parsing errors are not sufficient evidence to release reservation.
        if attempt['complete'] and not attempt['malformed'] and attempt['usage'] is not None:
            resource.ledger.settle(request_id,attempt['usage'])
        else:
            resource.ledger.fail(request_id)
        raise
    else:
        if attempt['failed']:
            resource.ledger.fail(request_id)
        else:
            resource.ledger.settle(request_id,None if attempt['malformed'] else attempt['usage'])
        resource.check()
    finally:
        _ATTEMPT.reset(token)


def mark_model_failure():
    attempt=_ATTEMPT.get()
    if attempt is not None:
        attempt['failed']=True
