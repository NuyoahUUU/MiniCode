"""HTTP client wiring that reads the shared configuration defaults."""

from src.config import DEFAULT_RETRIES, DEFAULT_TIMEOUT_SECONDS


class Client:
    """Minimal client carrying the configured retry and timeout policy."""

    def __init__(self, timeout_seconds=None, retries=None):
        self.timeout_seconds = (
            DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        )
        self.retries = DEFAULT_RETRIES if retries is None else retries

    def describe(self):
        return f"timeout={self.timeout_seconds}s retries={self.retries}"
