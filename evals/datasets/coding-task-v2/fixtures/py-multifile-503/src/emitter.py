"""Audit event emitter."""

from src.events import AUDIT_FINISHED, AUDIT_STARTED


def started_event(run_id):
    """Return the payload emitted when an audit run starts."""
    return {"name": AUDIT_STARTED, "run_id": run_id}


def finished_event(run_id):
    """Return the payload emitted when an audit run finishes."""
    return {"name": AUDIT_FINISHED, "run_id": run_id}
