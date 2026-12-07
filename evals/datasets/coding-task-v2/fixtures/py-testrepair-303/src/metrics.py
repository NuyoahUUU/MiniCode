"""Sampling helpers used by the metrics fixtures."""


def sample_mean(values):
    """Return the arithmetic mean of ``values``."""
    return sum(values) / len(values)
