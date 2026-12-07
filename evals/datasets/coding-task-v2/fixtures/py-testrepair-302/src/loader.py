"""Fixture case loader used by the ingestion pipeline."""


def describe_case(name):
    """Return a stable description for one ingestion case."""
    return f"case:{name.strip().lower()}"
