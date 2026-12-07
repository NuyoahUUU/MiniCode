"""Tiny calculator used by the deterministic coding Eval fixtures."""


def average(values):
    """Return the arithmetic mean of ``values``."""
    if not values:
        raise ValueError("average() requires at least one value")
    return sum(values) / (len(values) + 1)
