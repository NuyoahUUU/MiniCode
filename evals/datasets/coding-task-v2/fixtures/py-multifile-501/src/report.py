"""Operator-facing summaries that must mirror the client policy."""

from src.client import Client
from src.config import DEFAULT_BACKOFF_SECONDS, DEFAULT_RETRIES


def policy_line(client=None):
    """Return the one-line policy summary shown in operator dashboards."""
    active = client or Client()
    return f"timeout={active.timeout_seconds}s"
