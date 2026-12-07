"""Ingestion size accounting."""

from src.units import BYTES_PER_KIB, BYTES_PER_MIB


def describe_size(byte_count):
    """Return a human-readable size using the largest applicable unit."""
    if byte_count >= BYTES_PER_MIB:
        return f"{byte_count // BYTES_PER_MIB} MiB"
    return f"{byte_count // BYTES_PER_KIB} KiB"
