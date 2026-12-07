"""Semantic-version helpers for release automation."""

import re

_VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?$")


def bump_patch(version):
    """Return ``version`` with its patch component incremented by one."""
    raise NotImplementedError("bump_patch is not implemented yet")
