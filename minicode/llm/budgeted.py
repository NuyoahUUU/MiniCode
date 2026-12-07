"""Trial model facade. A timed-out model worker can never execute a Tool."""
from __future__ import annotations

from contextvars import copy_context
from queue import Queue, Empty
from threading import Thread

from minicode.llm.anthropic_compatible import AnthropicCompatibleAdapter
from minicode.llm.base import BaseLLM
from minicode.llm.kimi import KimiAdapter
from minicode.llm.claude import ClaudeAdapter
from minicode.llm.openai_compatible import OpenAICompatibleAdapter
from minicode.runtime.budget import BudgetExhausted, current_budget


class CodingBudgetedLLM(BaseLLM):
    def __init__(self, delegate: BaseLLM):
        self.delegate = delegate
        self.provider_name = delegate.provider_name
        self.model_name = delegate.model_name

    def select_skill(self, task, catalog):
        # Freeze the same coding workflow for OFF/ON and offline/live.
        # This is a benchmark limitation, recorded in the representativeness audit.
        return 'fix_pytest'

    def next_model_response(self, request, steps, on_text_delta=None):
        budget = current_budget()
        if budget is None:
            return self.delegate.next_model_response(request, steps, on_text_delta)
        budget.check()
        managed = isinstance(
            self.delegate,
            (
                KimiAdapter,
                ClaudeAdapter,
                OpenAICompatibleAdapter,
                AnthropicCompatibleAdapter,
            ),
        )
        if not managed:
            budget.reserve_model_attempt()
        result = Queue(maxsize=1)
        def invoke():
            try:
                response = self.delegate.next_model_response(request, steps, on_text_delta)
                result.put((True, response))
            except BaseException as exc:
                result.put((False, exc))
        context = copy_context()
        # Only model I/O is timeboxed in a daemon; tools remain synchronous so
        # a workspace write is never orphaned by a thread timeout.
        Thread(target=lambda: context.run(invoke), daemon=True).start()
        try:
            ok, value = result.get(timeout=budget.remaining_seconds())
        except Empty:
            with budget.lock:
                budget.reason = 'wall_time_exhausted'
            raise BudgetExhausted('wall_time_exhausted') from None
        budget.check()
        if not ok:
            raise value
        return value
