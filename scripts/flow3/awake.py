"""Hold the Mac awake while flow3 is working, and measure the sleep that happens anyway.

Idle sleep cuts model calls off mid-request ("connection lost while your computer was asleep") and the run
sits until the machine wakes. `caffeinate -w <pid>` releases the hold by itself when this process exits.
It does not stop a lid-close sleep on battery. `CLAUDE_CAFFEINATE=0` turns it off.
"""

import os
import shutil
import subprocess
import sys
import time
from typing import Optional

# The commands that run model calls or checks. `wait`, `status` and the other read-only ones hold nothing.
HOLDING_COMMANDS = frozenset({"run", "start", "resume", "answer", "reply", "release", "merge", "drive", "main-check",
                              "recheck", "read-note"})

SLEPT_FLOOR_SECS = 2.0  # smaller gaps between the two clocks are clock adjustments, not sleep
_last_event_clock = (time.time(), time.monotonic())


def slept_ms(wall_secs: float, awake_secs: float) -> int:
    """Sleep inside a span: the monotonic clock stops while the Mac sleeps and the wall clock does not."""
    gap = wall_secs - awake_secs
    return int(gap * 1000) if gap >= SLEPT_FLOOR_SECS else 0


def slept_since_last_event() -> int:
    """Milliseconds this machine slept since this process last asked (or since it started)."""
    global _last_event_clock
    wall, mono = time.time(), time.monotonic()
    last_wall, last_mono = _last_event_clock
    _last_event_clock = (wall, mono)
    return slept_ms(wall - last_wall, mono - last_mono)


def hold() -> "Optional[subprocess.Popen[bytes]]":
    """Start the hold for this process; None when turned off, not on a Mac, or caffeinate is unavailable."""
    if os.environ.get("CLAUDE_CAFFEINATE") == "0":
        return None
    binary = os.environ.get("CLAUDE_CAFFEINATE_BIN")
    if not binary:
        binary = shutil.which("caffeinate") if sys.platform == "darwin" else None
    if not binary:
        return None
    try:
        return subprocess.Popen([binary, "-i", "-s", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        print("flow3: could not keep the Mac awake: %s" % error, file=sys.stderr)
        return None
