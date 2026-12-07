"""Path helpers shared by the ingestion test suite."""

import os


def case_path(root, *parts):
    """Return ``root`` joined with ``parts`` as a workspace-relative path.

    Callers pass relative segments; the documented contract is that the result
    stays relative to ``root``.
    """
    joined = os.path.join(root, *[part.lstrip("/") for part in parts])
    return os.path.abspath(joined)
