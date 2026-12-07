"""Export size accounting; must agree with the ingestion formatter."""

from src.units import BYTES_PER_KIB


def describe_export(byte_count):
    """Return a human-readable export size."""
    return f"{byte_count // BYTES_PER_KIB} KiB"
