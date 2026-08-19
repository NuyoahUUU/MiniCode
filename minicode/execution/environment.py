from __future__ import annotations

import os
from pathlib import Path


def minimal_execution_environment(home: Path, temp: Path) -> dict[str, str]:
    """Build an explicit environment without inheriting parent secrets."""

    environment = {
        "PATH": os.defpath,
        "HOME": str(home),
        "TMPDIR": str(temp),
        "TMP": str(temp),
        "TEMP": str(temp),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    for name in ("LANG", "LC_ALL", "LC_CTYPE", "TZ"):
        value = os.environ.get(name)
        if value and "\x00" not in value:
            environment[name] = value
    return environment
