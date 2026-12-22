"""Whether this Mac is on its charger, as ``pmset -g batt`` says. Reading it changes nothing."""

from __future__ import annotations

import re
import shutil
import subprocess
from typing import NamedTuple

LOW = 20  # on battery at this percentage, an overnight run finishes its step and waits


class Power(NamedTuple):
    plugged: bool
    percent: int | None = None  # how full the battery is, if there is one

    @property
    def low(self) -> bool:
        return not self.plugged and self.percent is not None and self.percent <= LOW


def read(said: str) -> Power:
    """What pmset printed. A Mac without a battery, or an unknown answer, counts as plugged in."""
    drawn = re.search(r"drawing from '([^']+)'", said)
    percent = re.search(r"(\d+)%", said)
    return Power(not drawn or drawn[1] == "AC Power", int(percent[1]) if percent else None)


def source() -> Power:
    program = shutil.which("pmset")
    if program is None:  # not a Mac
        return Power(True)
    try:
        found = subprocess.run(
            [program, "-g", "batt"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return Power(True)
    return read(found.stdout)
