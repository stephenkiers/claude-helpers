"""
Starting a flow3 command in the background: `drive --detach`, `run --detach`, and the driver the epic
sweep launches for a ticket whose last question it answered.
"""

import subprocess
import sys
from pathlib import Path
from typing import List

CHECKOUT_ROOT = Path(__file__).resolve().parent.parent.parent


def launch_detached(args: List[str], log_path: Path) -> int:
    """Start `python3 -m scripts.flow3 <args>` in its own session, output appended to log_path."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(log_path), "ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "scripts.flow3"] + args, cwd=str(CHECKOUT_ROOT),
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    return proc.pid
