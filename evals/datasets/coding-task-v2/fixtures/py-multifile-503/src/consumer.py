"""Audit event consumer that must accept every emitted event name."""

from src.events import AUDIT_FAILED, AUDIT_STARTED

KNOWN_EVENTS = (AUDIT_STARTED,)


def accepts(event_name):
    """Return whether ``event_name`` is a known audit event."""
    return event_name in KNOWN_EVENTS
