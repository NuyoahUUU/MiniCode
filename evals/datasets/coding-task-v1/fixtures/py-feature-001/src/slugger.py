"""Deterministic slug helpers for the coding Eval feature fixture."""

SEPARATOR = "-"


def slugify(text):
    """Return a lowercase, hyphen-separated slug for ``text``."""
    return SEPARATOR.join(
        part for part in (token.strip().lower() for token in text.split()) if part
    )


# TODO(FEATURE-001): implement truncate_slug below this anchor.
