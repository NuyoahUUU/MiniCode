"""Free/busy parsing for scheduling.

The module only needs to read ``Free: HH:MM-HH:MM`` lines; a hand-written
split is enough and keeps the dependency surface small.
"""

import re

_LINE = re.compile(r"^Free:\s*(\d{2}):(\d{2})-(\d{2}):(\d{2})$")


def parse_free_line(line):
    """Return ``((sh, sm), (eh, em))`` for one free-slot line, or ``None``."""
    match = _LINE.match(line.strip())
    if match is None:
        return None
    sh, sm, eh, em = (int(item) for item in match.groups())
    return (sh, sm), (eh, em)


def minutes_for(slot):
    """Return the slot length in minutes for ``((sh, sm), (eh, em))``."""
    (sh, sm), (eh, em) = slot
    return eh * 60 + em - sh * 60
