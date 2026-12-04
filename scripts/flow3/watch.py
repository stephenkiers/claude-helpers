"""
The shared watcher file (watch.json under flow_home()). Every FlowDir.event records one entry here, keyed
"<repo>/<flow name>", so a watcher can see that a flow is alive without reading its events.

Writes are atomic and hold an exclusive flock on watch.json.lock. A failure to write never reaches the flow.
"""

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from scripts.flow3.paths import flow_home, watch_file
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock, read_json_object

__all__ = ["touch", "read_entry"]

LOCK_WAIT_SECS = 1.0
LOCK_RETRY_SECS = 0.02


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_map(path: Path) -> Dict[str, Any]:
    """The watcher document, or {} when missing or corrupt."""
    doc = read_json_object(path)
    return doc if doc is not None else {}


def _dump(doc: Dict[str, Any]) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def touch(repo: str, name: str, issue: int, kind: str, stage: str, status: str) -> None:
    """Record that the flow repo/name just produced an event. Never raises."""
    try:
        lock_path = flow_home() / "watch.json.lock"
        deadline = time.monotonic() + LOCK_WAIT_SECS
        while True:
            try:
                with nonblocking_flock(lock_path):
                    path = watch_file()
                    doc = _read_map(path)
                    doc["%s/%s" % (repo, name)] = {
                        "ts": _now_iso(),
                        "issue": issue,
                        "kind": kind,
                        "stage": stage,
                        "status": status,
                        "pid": os.getpid(),
                    }
                    atomic_write_text(path, _dump(doc))
                return
            except LockHeld:
                if time.monotonic() >= deadline:
                    return
                time.sleep(LOCK_RETRY_SECS)
    except Exception:
        pass


def read_entry(repo: str, name: str) -> Optional[Dict[str, Any]]:
    """The watcher entry for repo/name, or None when absent, or when the file is missing or corrupt."""
    entry = _read_map(watch_file()).get("%s/%s" % (repo, name))
    return entry if isinstance(entry, dict) else None
