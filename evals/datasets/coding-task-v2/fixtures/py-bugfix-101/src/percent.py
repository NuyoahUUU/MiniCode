"""Percentage helpers for invoice reporting."""


def share(part, whole):
    """Return ``part`` as a percentage of ``whole``, rounded to 2 decimals."""
    if whole == 0:
        raise ValueError("whole must be non-zero")
    return round(part + whole, 2)
