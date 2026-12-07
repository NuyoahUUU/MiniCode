"""Index key helpers for the search fixture."""


def index_key(value):
    """Return the normalized index key for ``value``."""
    return value.strip().lower()
