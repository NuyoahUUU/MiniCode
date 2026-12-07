import pytest

from src.retry import retry_call


def test_retry_call_returns_first_success_without_extra_calls():
    calls = []

    def flaky():
        calls.append(1)
        return "ok"

    assert retry_call(flaky, attempts=3) == "ok"
    assert len(calls) == 1


def test_retry_call_reraises_after_exhausting_attempts():
    calls = []

    def always_fails():
        calls.append(1)
        raise RuntimeError("downstream unavailable")

    with pytest.raises(RuntimeError):
        retry_call(always_fails, attempts=2)
    assert len(calls) == 2


def test_retry_call_retries_until_success():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 2:
            raise RuntimeError("transient")
        return "recovered"

    assert retry_call(flaky, attempts=3) == "recovered"
    assert len(calls) == 2
