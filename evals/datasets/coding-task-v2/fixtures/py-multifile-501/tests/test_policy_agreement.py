from src.client import Client
from src.config import (
    DEFAULT_BACKOFF_SECONDS,
    DEFAULT_RETRIES,
    DEFAULT_TIMEOUT_SECONDS,
)
from src.report import policy_line


def test_client_uses_configured_timeout():
    assert Client().timeout_seconds == DEFAULT_TIMEOUT_SECONDS


def test_client_uses_configured_retries():
    assert Client().retries == DEFAULT_RETRIES


def test_client_describe_includes_backoff():
    assert Client().describe() == (
        f"timeout={DEFAULT_TIMEOUT_SECONDS}s "
        f"retries={DEFAULT_RETRIES} "
        f"backoff={DEFAULT_BACKOFF_SECONDS}s"
    )


def test_policy_line_reports_timeout_retries_and_backoff():
    assert policy_line() == (
        f"timeout={DEFAULT_TIMEOUT_SECONDS}s "
        f"retries={DEFAULT_RETRIES} "
        f"backoff={DEFAULT_BACKOFF_SECONDS}s"
    )
