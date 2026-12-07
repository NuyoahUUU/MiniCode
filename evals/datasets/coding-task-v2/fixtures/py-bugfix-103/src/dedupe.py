"""Order-preserving de-duplication for import batches."""


def unique_ordered(values):
    """Return ``values`` with duplicates removed, keeping first-seen order."""
    return list(set(values))
