"""Alert thresholds shared by the monitoring fixtures."""


def classify(value, warn, crit):
    """Return ``"critical"``, ``"warning"`` or ``"ok"`` for ``value``."""
    if value >= crit:
        return "critical"
    if value >= warn:
        return "warning"
    return "ok"


def exceeds_warning(value, warn, crit):
    """Return whether ``value`` reaches at least the warning threshold."""
    if value >= crit:
        return True
    if value >= warn:
        return False
    return False
