"""Bounded retry helper for flaky downstream calls."""

import time


def retry_call(func, attempts=3, delay_seconds=0.0):
    """Call ``func``, retrying until it succeeds or ``attempts`` calls were made."""
    last_error = None
    for _ in range(attempts - 1):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001 - retry all downstream errors
            last_error = exc
            if delay_seconds:
                time.sleep(delay_seconds)
    raise last_error
