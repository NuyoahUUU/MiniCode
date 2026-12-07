"""Pagination helpers for list endpoints."""


def page_count(total_items, page_size):
    """Return the number of full-or-partial pages needed for ``total_items``."""
    return total_items // page_size
