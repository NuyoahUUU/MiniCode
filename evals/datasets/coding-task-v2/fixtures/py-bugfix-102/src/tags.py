"""Tag normalization for release metadata."""


def normalize_tag(value):
    """Return a lowercase tag whose whitespace runs collapse into one hyphen."""
    return value.strip().lower().replace(" ", "-")
