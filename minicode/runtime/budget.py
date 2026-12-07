"""Run-scoped admission budget. Attempts are charged BEFORE transport, never refunded."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Callable


class BudgetExhausted(RuntimeError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class TrialBudget:
    def __init__(self, *, max_model_calls: int, max_wall_time_seconds: float,
                 max_output_bytes: int = 20000, max_tokens: int | None = None,
                 clock: Callable[[], float] = time.monotonic):
        if max_model_calls < 1 or max_wall_time_seconds <= 0 or max_output_bytes < 256:
            raise ValueError('invalid trial budget')
        if max_tokens is not None and max_tokens < 1:
            raise ValueError('invalid token budget')
        self.max_model_calls = max_model_calls
        self.max_wall_time_seconds = max_wall_time_seconds
        self.max_output_bytes = max_output_bytes
        self.max_tokens = max_tokens
        self.clock = clock
        self.started = clock()
        self.deadline = self.started + max_wall_time_seconds
        self.calls = 0
        self.reason: str | None = None
        self.prompt_tokens = self.completion_tokens = 0
        self.usage_reports = 0
        self.lock = Lock()

    def _check(self):
        from minicode.runtime.model_resources import current_resources
        resources = current_resources()
        if resources is not None:
            try:
                resources.check()
            except BudgetExhausted as exc:
                self.reason = exc.reason
                raise
        if self.reason:
            raise BudgetExhausted(self.reason)
        if self.clock() >= self.deadline:
            self.reason = 'wall_time_exhausted'
            raise BudgetExhausted(self.reason)

    def check(self):
        with self.lock:
            self._check()

    def remaining_seconds(self) -> float:
        with self.lock:
            self._check()
            from minicode.runtime.model_resources import current_resources
            resources = current_resources()
            remaining = max(0.001, self.deadline - self.clock())
            return min(remaining, resources.ledger.remaining_seconds()) if resources is not None else remaining

    def reserve_model_attempt(self):
        with self.lock:
            self._check()
            if self.calls >= self.max_model_calls:
                self.reason = 'max_model_calls_exhausted'
                raise BudgetExhausted(self.reason)
            if self.max_tokens is not None:
                # Usage alone cannot guarantee a hard token limit: an errored
                # attempt may already have consumed tokens without a report.
                # Refuse that mode until provider-specific preflight exists.
                from minicode.runtime.model_resources import current_resources
                if current_resources() is None:
                    raise ValueError('hard_token_budget_not_supported')
            self.calls += 1

    def record_usage(self, usage):
        with self.lock:
            if not isinstance(usage, dict):
                return
            prompt, completion = usage.get('prompt_tokens'), usage.get('completion_tokens')
            if type(prompt) is int and type(completion) is int and min(prompt, completion) >= 0:
                self.prompt_tokens += prompt
                self.completion_tokens += completion
                self.usage_reports += 1

    def snapshot(self):
        from minicode.runtime.model_resources import current_resources
        resource = current_resources()
        extra = {"experiment_budget": resource.ledger.snapshot()} if resource is not None else {}
        usage = resource.ledger.trial_snapshot(resource.trial_id) if resource is not None else None
        with self.lock:
            return {
                **extra,
                'max_model_calls': self.max_model_calls,
                'max_wall_time_seconds': self.max_wall_time_seconds,
                'max_output_bytes': self.max_output_bytes,
                'model_call_count': self.calls,
                'terminal_reason': self.reason,
                'budget_exhausted': bool(self.reason and self.reason.endswith('_exhausted')),
                'token_usage': ({'prompt_tokens': usage['prompt_tokens'], 'completion_tokens': usage['completion_tokens'],
                                'total_tokens': usage['reported_tokens'], 'complete': usage['complete'],
                                'reserved_tokens': usage['reserved_tokens'], 'estimated_tokens': None,
                                'unknown_usage_count': usage['unknown_usage_count']} if usage is not None else {'prompt_tokens': self.prompt_tokens,
                                'completion_tokens': self.completion_tokens,
                                'total_tokens': self.prompt_tokens + self.completion_tokens,
                                'complete': self.calls == self.usage_reports}),
            }


_CURRENT: ContextVar[TrialBudget | None] = ContextVar('trial_budget', default=None)


def current_budget() -> TrialBudget | None:
    return _CURRENT.get()


@contextmanager
def budget_scope(budget: TrialBudget):
    token = _CURRENT.set(budget)
    try:
        yield budget
    finally:
        _CURRENT.reset(token)


def attempt_timeout(timeout: float) -> float:
    budget = current_budget()
    if budget is None:
        return timeout
    budget.reserve_model_attempt()
    return min(timeout, budget.remaining_seconds())


def record_response(data):
    from minicode.runtime.model_resources import observe_model_usage
    observe_model_usage(data.get('usage') if isinstance(data, dict) else None,complete=True)
    budget = current_budget()
    if budget is not None:
        budget.record_usage(data.get('usage') if isinstance(data, dict) else None)
        budget.check()
    return data


def budget_json(budget: TrialBudget) -> str:
    return json.dumps(budget.snapshot(), sort_keys=True)
