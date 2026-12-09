"""Per-thread poll counting for the flow3 slot-priority suites.

Not a ``test_`` module: run_all does not collect it. Imported by the slot suites.
"""

from __future__ import annotations

import threading
import time
from typing import List

from scripts.flow3 import runner  # noqa: E402

# Positive-wait bound. It must stay well under runner._WAITER_STALE_SECS (30s),
# because hand-written waiter records are never refreshed and turn into
# 'no blocker' after 30s, which would make positive checks pass for the wrong reason.
LOAD_TOLERANT_SECS = 20.0


class PollCounter:
    """Context manager that counts runner._sleep(_SLOT_POLL_SECS) calls per thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts: dict = {}
        self._orig = None

    def _wrapped(self, secs):
        if secs == runner._SLOT_POLL_SECS:
            ident = threading.get_ident()
            with self._lock:
                self._counts[ident] = self._counts.get(ident, 0) + 1
        return self._orig(secs)

    def __enter__(self) -> "PollCounter":
        self._orig = runner._sleep
        runner._sleep = self._wrapped
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        runner._sleep = self._orig
        self._orig = None

    def count(self, ident) -> int:
        with self._lock:
            return self._counts.get(ident, 0)

    def wait_for(self, ident, n: int, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            if self.count(ident) >= n:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)


def start_taker(got: List) -> threading.Thread:
    """Start a daemon thread that appends runner._take_slot() to ``got``.

    The thread's ident is available as ``th.ident`` once started.
    """

    def _run() -> None:
        got.append(runner._take_slot())

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    return th
