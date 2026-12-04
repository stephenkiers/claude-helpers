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
from typing import Any, Callable, Dict, List, Optional

from scripts.flow3 import inbox, questions, record
from scripts.flow3.paths import flow_home, watch_file
from scripts.flow3.state import FlowDir
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock, read_json_object

__all__ = ["touch", "read_entry", "verdict", "wait_flow", "heartbeat", "render"]

LOCK_WAIT_SECS = 1.0
LOCK_RETRY_SECS = 0.02

WAIT_TIMEOUT_SECS = 540.0
WAIT_GRACE_SECS = 30.0
WAIT_POLL_SECS = 5.0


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


# -- waiting on one flow ---------------------------------------------------------------------

def _open_cards(flow: FlowDir) -> List[Dict[str, Any]]:
    batch = questions.open_batch(flow)
    return [c for c in (batch or {}).get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]


def _repo_name(flow: FlowDir) -> str:
    return str(flow.get("repo") or "")


def verdict(flow: FlowDir) -> str:
    """'' while a live process holds the run lock; else what the flow needs: stopped, waiting, merge-gate, done or died."""
    if inbox.is_running(flow):
        return ""
    status = flow.flow_state().status
    if status == "stopped":
        return "stopped"
    if status == "merge_gate":
        return "merge-gate"
    if status == "done":
        return "done"
    if status == "waiting_human":
        return "waiting" if _open_cards(flow) else "died"
    return "died"


def wait_flow(flow: FlowDir, timeout: float = WAIT_TIMEOUT_SECS, grace: float = WAIT_GRACE_SECS,
              sleep: Callable[[float], None] = time.sleep, poll: Optional[float] = None,
              clock: Callable[[], float] = time.time) -> str:
    """
    Block until the flow's verdict is settled, or until timeout passes (then 'running'). A verdict counts
    only once the watcher file has moved since the wait began, or after grace seconds, so a stale stopped or
    waiting state from before a resume is not reported as the answer.
    """
    repo, name = _repo_name(flow), flow.name
    start = clock()
    baseline = (read_entry(repo, name) or {}).get("ts")
    while True:
        v = verdict(flow)
        moved = (read_entry(repo, name) or {}).get("ts") != baseline
        settled = moved or clock() - start >= grace
        if v and settled:
            return v
        if clock() - start >= timeout:
            return "running"
        sleep(poll if poll is not None else WAIT_POLL_SECS)


def _parse_ts(ts: Any) -> Optional[datetime]:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def heartbeat(flow: FlowDir) -> str:
    """One line: the flow, its stage, the last activity and how long ago it was (from the watcher file)."""
    entry = read_entry(_repo_name(flow), flow.name) or {}
    stage = str(entry.get("stage") or flow.flow_state().stage)
    kind = str(entry.get("kind") or "")
    ts = _parse_ts(entry.get("ts"))
    if ts is None or not kind:
        rows = flow.events()
        if rows:
            last = rows[-1]
            kind = kind or str(last.get("kind") or "")
            ts = ts or _parse_ts(last.get("ts"))
    age = inbox.fmt_secs((datetime.now(timezone.utc) - ts).total_seconds()) + " ago" if ts else "no activity yet"
    return "%s: working, stage %s, last: %s %s" % (flow.name, stage, kind or "none", age)


def render(flow: FlowDir, what: str) -> str:
    """The screen to show the human for a wait verdict."""
    if what == "stopped":
        return record.stop_screen(flow)
    if what == "waiting":
        batch = questions.open_batch(flow)
        body = questions.render_md(batch) if batch else ""
        return "%s\nAnswer with: python3 -m scripts.flow3 answer %s   (your words on stdin)\n" % (
            body, flow.get("issue"))
    if what == "merge-gate":
        return ("%s: ready to merge. Run `python3 -m scripts.flow3 gate %s`, then `python3 -m scripts.flow3 merge %s "
                "--merge|--send-back NOTES|--stop`.\n" % (flow.name, flow.get("issue"), flow.get("issue")))
    if what == "done":
        return "%s: merged and done.\n" % flow.name
    if what == "died":
        return ("%s: no live driver process and nothing waiting on you. Log: %s. Resume with: "
                "python3 -m scripts.flow3 resume %s %s\n" % (
                    flow.name, flow.path / "driver.log", flow.get("repo"), flow.get("issue")))
    return heartbeat(flow) + "\n"
