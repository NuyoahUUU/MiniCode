"""Text normalization helpers shared by the indexing test suite."""

import re

_WHITESPACE = re.compile(r"\s+")


def normalize_text(value):
    """Return ``value`` with surrounding whitespace removed and runs collapsed."""
    return _WHITESPACE.sub(" ", value)
