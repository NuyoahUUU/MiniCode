"""Numeric comparison helpers shared by the metrics test suite."""

ABSOLUTE_TOLERANCE = 1e-6


def approx_equal(actual, expected):
    """Return whether ``actual`` and ``expected`` agree within tolerance."""
    return abs(actual - expected) <= ABSOLUTE_TOLERANCE
