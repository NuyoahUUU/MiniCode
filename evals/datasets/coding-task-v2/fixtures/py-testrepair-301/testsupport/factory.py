"""Shared record factory used by the service test suite."""


def make_user(user_id, role="user"):
    """Return a user record with the documented default role."""
    return {"id": user_id, "role": role, "active": True}
