"""User service trimmed down for the CI fixture."""


def display_label(user):
    """Return the label shown in operator dashboards."""
    return f"{user['id']} ({user['role']})"
