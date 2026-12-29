"""
The shared watcher file (watch.json under flow_home()). Every FlowDir.event records one entry here, keyed
"<repo>/<flow name>", so a watcher can see that a flow is alive without reading its events.

Writes are atomic and hold an exclusive flock on watch.json.lock. A failure to write never reaches the flow.
"""

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from scripts.flow3 import human_steps, inbox, questions, record
from scripts.flow3.paths import flow_home, watch_file
from scripts.flow3.state import FlowDir
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock, read_json_object

__all__ = ["touch", "read_entry", "verdict", "wait_flow", "heartbeat", "render", "mark_launched", "LAUNCH_FILE",
           "LAUNCH_GRACE_SECS"]

# touch() gives up on the watch lock after this many seconds, so a driver event never blocks long on it.
LOCK_WAIT_SECS = 1.0  # caps how long a driver event can block on watch.json
LOCK_RETRY_SECS = 0.02

# Entries older than this are dropped on the next touch, so watch.json does not grow with every flow ever run.
WATCH_PRUNE_SECS = 30 * 86400  # 30 days; a finished flow keeps its entry until then, since wait needs 'moved'

# wait_flow gives up after this long and prints 'running'. Kept under the 600000 ms Bash tool timeout that
# commands/flow3.md uses for the wait loop, so the call returns before the tool kills it.
WAIT_TIMEOUT_SECS = 540.0
# A verdict is ignored until the watch entry moves or this many seconds pass, so a stale stopped or waiting
# state from before a resume is not reported as the answer.
WAIT_GRACE_SECS = 30.0
WAIT_POLL_SECS = 5.0  # seconds between polls while waiting

# Written by the detach launcher (`{"pid", "ts"}`) so verdict can see a driver that is starting but has not
# yet taken the run lock. Each launch overwrites it; verdict never deletes it, and it is trusted only while
# its ts is recent (see LAUNCH_GRACE_SECS).
LAUNCH_FILE = ".launch.json"
# The time a detached driver may take to grab .run.lock. The launch file is trusted only this long after its
# ts. This is a trade-off. A longer window tolerates a slow cold start (slow imports, installs, a busy machine),
# which would otherwise read as 'died' and invite a double launch. A shorter window bounds how long a reused
# pid can hide a dead driver. There is a short gap after spawn, before mark_launched writes the file, in which
# neither the lock nor the file is visible; wait_flow's grace covers it.
LAUNCH_GRACE_SECS = 300.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_map(path: Path) -> Dict[str, Any]:
    """The watcher document, or {} when missing or corrupt."""
    doc = read_json_object(path)
    return doc if doc is not None else {}


def _dump(doc: Dict[str, Any]) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def _say(line: str) -> None:
    """One line on stderr. A detached driver's stderr lands in its driver.log. Never raises."""
    try:
        print(line, file=sys.stderr)
    except Exception:
        pass


def _load_for_write(path: Path) -> Dict[str, Any]:
    """
    The map to add to. A read error (OSError) is raised, so touch drops this update and leaves the file in
    place. A file that is not a JSON object is corrupt, and so is one whose bytes are not valid UTF-8; both
    are moved aside, under a timestamped name so an earlier .corrupt file is never overwritten.
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return {}
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        doc = None
    if isinstance(doc, dict):
        return doc
    aside = path.with_name("watch.json.corrupt.%d" % time.time_ns())
    path.replace(aside)
    _say("flow3: watch.json was corrupt; moved it to %s and started a new one" % aside.name)
    return {}


def _pruned(doc: Dict[str, Any], keep: str) -> Dict[str, Any]:
    """Drop entries other than keep whose ts is older than WATCH_PRUNE_SECS."""
    now = datetime.now(timezone.utc)
    out: Dict[str, Any] = {}
    for key, value in doc.items():
        ts = _parse_ts(value.get("ts")) if isinstance(value, dict) else None
        if key != keep and ts is not None and (now - ts).total_seconds() > WATCH_PRUNE_SECS:
            continue
        out[key] = value
    return out


def touch(repo: str, name: str, issue: int, kind: str, stage: str, status: str) -> None:
    """
    Record that the flow repo/name just produced an event. Never raises.

    Updates are best-effort: a dropped touch is made up by the next event, and wait_flow falls back on grace.
    A dropped touch prints one stderr line saying why.
    """
    key = "%s/%s" % (repo, name)
    reason = ""
    try:
        lock_path = flow_home() / "watch.json.lock"
        deadline = time.monotonic() + LOCK_WAIT_SECS
        while True:
            try:
                with nonblocking_flock(lock_path):
                    path = watch_file()
                    doc = _pruned(_load_for_write(path), key)
                    doc[key] = {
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
                    reason = "watch lock held for more than %.1fs" % LOCK_WAIT_SECS
                    break
                time.sleep(LOCK_RETRY_SECS)
    except Exception as exc:  # noqa: BLE001 - a watch failure never reaches the flow
        reason = "%s: %s" % (type(exc).__name__, exc)
    _say("flow3: watch.json update dropped for %s (%s)" % (key, reason))


def read_entry(repo: str, name: str) -> Optional[Dict[str, Any]]:
    """The watcher entry for repo/name, or None when absent, or when the file is missing or corrupt."""
    entry = _read_map(watch_file()).get("%s/%s" % (repo, name))
    return entry if isinstance(entry, dict) else None


# -- waiting on one flow ---------------------------------------------------------------------

def _open_cards(flow: FlowDir) -> List[Dict[str, Any]]:
    batch = questions.open_batch(flow)
    return [c for c in (batch or {}).get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]


def _steps_wait_line(flow: FlowDir) -> Optional[str]:
    """'waiting on you: ...' for a flow parked on its human steps, or whose steps panel waits for an answer;
    None otherwise. A corrupt steps record gives None (the flow reads as not waiting)."""
    try:
        book = human_steps.load(flow)
        if book.proposal is not None:
            return "waiting on you: confirm the steps"
        if book.parked is not None:
            left = human_steps.blocking(book.steps, book.parked, steps_only=book.steps_only)  # type: ignore[arg-type]
            return "waiting on you: %d steps left" % len(left)
    except human_steps.StepError:
        return None
    return None


def _repo_name(flow: FlowDir) -> str:
    return str(flow.get("repo") or "")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # EPERM: the process exists but belongs to another user, so it is alive
    except OSError:
        return False
    return True


def launch_pending(flow: FlowDir) -> bool:
    """True when a detached driver was launched within LAUNCH_GRACE_SECS and its process is still alive, so it may not have taken the lock yet."""
    doc = read_json_object(flow.path / LAUNCH_FILE) or {}
    pid, ts = doc.get("pid"), doc.get("ts")
    # A JSON true is an int in Python, and pid 1 is alive, so bools are rejected explicitly.
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not isinstance(ts, (int, float)):
        return False
    if not 0 <= time.time() - ts <= LAUNCH_GRACE_SECS:
        return False
    return _pid_alive(pid)


# Kept for tests/test_flow3_watch.py, which calls the private name. New callers use launch_pending.
_launch_pending = launch_pending


def mark_launched(flow: FlowDir, pid: int) -> None:
    """
    Record a just-launched detached driver as {pid, ts} in LAUNCH_FILE. Never raises.

    A failed write is not fatal: a driver that is starting, with no lock and no launch file, can read as
    'died' until it takes the lock. wait then falls back on the run lock and its grace period alone.
    """
    try:
        atomic_write_text(flow.path / LAUNCH_FILE, json.dumps({"pid": pid, "ts": time.time()}))
    except OSError as exc:
        _say("flow3: could not record the launch in %s (%s); wait will use the run lock and its grace period alone"
             % (LAUNCH_FILE, exc))


def verdict(flow: FlowDir) -> str:
    """'' while a live process holds the run lock, or a freshly launched detached driver is still about to
    take it (see `launch_pending`); else what the flow needs: stopped, waiting, merge-gate, done or died."""
    if inbox.is_running(flow):
        return ""
    if launch_pending(flow):
        return ""
    status = flow.flow_state().status
    if inbox.is_running(flow):  # the driver may have taken the lock while the status was being read
        return ""
    if status == "stopped":
        return "stopped"
    if status == "merge_gate":
        return "merge-gate"
    if status == "done":
        return "done"
    if status == "waiting_human":
        return "waiting" if (_open_cards(flow) or _steps_wait_line(flow) is not None) else "died"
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
    repo, issue = _repo_name(flow), flow.get("issue")
    if what == "waiting":
        steps_line = _steps_wait_line(flow)
        if steps_line is not None:
            return "%s\nSee the steps: %s step list %s --repo %s\n" % (steps_line, inbox.DRIVER, issue, repo)
        batch = questions.open_batch(flow)
        body = questions.render_md(batch) if batch else ""
        return "%s\nAnswer with: %s answer %s --repo %s   (your words on stdin)\n" % (
            body, inbox.DRIVER, issue, repo)
    if what == "merge-gate":
        return ("%s: ready to merge. The gate shows which checks passed on this code. Run `%s gate %s --repo %s`, then `%s merge %s --repo %s --merge|--send-back NOTES|--stop`.\n"
                % (flow.name, inbox.DRIVER, issue, repo, inbox.DRIVER, issue, repo))
    if what == "done":
        return "%s: merged and done.\n" % flow.name
    if what == "died":
        state = flow.flow_state()
        if state.status == "waiting_human":
            head = ("%s: your answers are saved but no driver picked them up (stage %s, status %s)"
                    % (flow.name, state.stage, state.status))
        else:
            head = ("%s: the driver is gone (last stage %s, status %s) and the flow did not finish"
                    % (flow.name, state.stage, state.status))
        return ("%s. Resume with `%s resume %s %s --detach`. Log: %s\n"
                % (head, inbox.DRIVER, repo, issue, flow.path / "driver.log"))
    return heartbeat(flow) + "\n"
