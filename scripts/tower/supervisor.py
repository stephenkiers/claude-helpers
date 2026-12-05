"""Start and stop per-repo orchestrators inside the running ``up`` process.

``up`` registers the orchestrators it starts; the web API's ``/api/orchestrator`` then starts or stops one
more at a time. Stopping ends the repo's loop (its lock is released, so it reads as not running); flows
already launched are separate processes and keep running. Never raises for a normal refusal: ``start`` and
``stop`` raise ``SupervisorError`` with a one-line message.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable, Optional

from .orchestrator import Orchestrator, liveness
from .store import LockBusy
from .util import one_line


class SupervisorError(Exception):
    pass


class Supervisor:
    def __init__(self, gateway: Any, poll_secs: float = 5.0,
                 on_error: Optional[Callable[[str], None]] = None) -> None:
        self.gateway = gateway
        self.poll_secs = poll_secs
        self._on_error = on_error
        self._lock = threading.Lock()
        self._running: dict[str, tuple[Orchestrator, threading.Thread, threading.Event]] = {}

    def register(self, orch: Orchestrator, thread: threading.Thread, stop: threading.Event) -> None:
        with self._lock:
            self._running[orch.repo] = (orch, thread, stop)

    def _live(self, repo: str) -> bool:
        entry = self._running.get(repo)
        return entry is not None and entry[1].is_alive()

    def start(self, repo: str, repo_root: str) -> None:
        root = Path(repo_root).expanduser()
        if not root.is_dir():
            raise SupervisorError("%s is not a directory" % repo_root)
        with self._lock:
            if self._live(repo):
                raise SupervisorError("the orchestrator for %s is already running" % repo)
            orch = Orchestrator(repo, str(root), self.gateway, {})
            try:
                orch.acquire()
            except LockBusy as exc:
                raise SupervisorError(str(exc) or "another orchestrator holds %s" % repo) from None
            stop = threading.Event()

            def work() -> None:
                try:
                    orch.run_forever(self.poll_secs, None, stop)
                except BaseException as exc:  # one repo's failure must not take the process down
                    if self._on_error is not None:
                        self._on_error("%s: %s" % (repo, one_line(exc)))

            thread = threading.Thread(target=work, daemon=True)
            self._running[repo] = (orch, thread, stop)
            thread.start()

    def stop(self, repo: str, timeout: float = 15.0) -> None:
        with self._lock:
            entry = self._running.get(repo)
        if entry is None or not entry[1].is_alive():
            if liveness(repo)["alive"]:
                raise SupervisorError("the orchestrator for %s was started outside this Tower process" % repo)
            return
        entry[2].set()
        entry[1].join(timeout)
        if entry[1].is_alive():
            raise SupervisorError("the orchestrator for %s did not stop within %ds" % (repo, int(timeout)))
