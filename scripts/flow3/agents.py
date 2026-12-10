"""Registry of agent processes that a flow has running.

Each agent starts its own session, so its process group id equals its pid. A record is one JSON file,
<agents_dir>/<pid>.json. A record counts as live only while its process group exists and the process
still has the start time that was recorded; this guards against a reused pid. Nothing here raises
on I/O trouble, except where noted: problems are printed to stderr or reported in the return value.
"""
import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class AgentRecord:
    pid: int
    pgid: int
    role: str
    label: str
    started: str


def _record_path(agents_dir: Path, pid: int) -> Path:
    return agents_dir / ("%d.json" % pid)


def _lstart(pid: int) -> str:
    """The process start time as ps reports it, or '' when ps fails."""
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    return out.stdout.strip()


def _alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except OSError:
        return False
    return True


def record(agents_dir: Path, pid: int, role: str, label: str) -> AgentRecord:
    """Record a newly started agent. Never raises; an OSError is printed to stderr."""
    rec = AgentRecord(pid=pid, pgid=pid, role=role, label=label, started=_lstart(pid))
    try:
        agents_dir.mkdir(parents=True, exist_ok=True)
        target = _record_path(agents_dir, pid)
        tmp = agents_dir / (".%d.json.tmp" % pid)
        tmp.write_text(json.dumps({
            "pid": rec.pid, "pgid": rec.pgid, "role": rec.role,
            "label": rec.label, "started": rec.started,
        }))
        os.replace(tmp, target)
    except OSError as e:
        print("flow3: could not record agent %d (%s): %s" % (pid, role, e), file=sys.stderr)
    return rec


def forget(agents_dir: Path, pid: int) -> None:
    """Remove an agent's record. A missing file is ignored; never raises."""
    try:
        _record_path(agents_dir, pid).unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        print("flow3: could not forget agent %d: %s" % (pid, e), file=sys.stderr)


def _read(path: Path) -> Optional[AgentRecord]:
    try:
        data = json.loads(path.read_text())
        return AgentRecord(
            pid=int(data["pid"]), pgid=int(data["pgid"]), role=str(data["role"]),
            label=str(data["label"]), started=str(data["started"]),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _drop(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def live(agents_dir: Path) -> List[AgentRecord]:
    """Records whose process group still exists with the recorded start time. Stale records are deleted."""
    if not agents_dir.is_dir():
        return []
    found: List[AgentRecord] = []
    for path in sorted(agents_dir.glob("*.json")):
        rec = _read(path)
        if rec is None:
            _drop(path)
            continue
        if not _alive(rec.pgid):
            _drop(path)
            continue
        if not rec.started or _lstart(rec.pid) != rec.started:
            _drop(path)
            continue
        found.append(rec)
    return found


def stop_all(agents_dir: Path, grace: float = 5.0) -> Tuple[List[AgentRecord], List[str]]:
    """Stop every live agent: SIGTERM its group, SIGKILL after the grace period if still alive.

    Returns (stopped, failures). A failure names the pid and role of an agent that could not be stopped;
    its record is kept so the agent stays visible.
    """
    stopped: List[AgentRecord] = []
    failures: List[str] = []
    for rec in live(agents_dir):
        try:
            os.killpg(rec.pgid, signal.SIGTERM)
        except ProcessLookupError:
            forget(agents_dir, rec.pid)
            stopped.append(rec)
            continue
        except PermissionError:
            failures.append("agent %d (%s) could not be signalled" % (rec.pid, rec.role))
            continue
        except OSError as e:
            failures.append("agent %d (%s) could not be stopped: %s" % (rec.pid, rec.role, e))
            continue

        end = time.time() + grace
        while _alive(rec.pgid) and time.time() < end:
            time.sleep(0.05)
        if _alive(rec.pgid):
            try:
                os.killpg(rec.pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError as e:
                failures.append("agent %d (%s) could not be killed: %s" % (rec.pid, rec.role, e))
                continue

        end = time.time() + 1.0
        while _alive(rec.pgid) and time.time() < end:
            time.sleep(0.05)
        if _alive(rec.pgid):
            failures.append("agent %d (%s) is still running after SIGKILL" % (rec.pid, rec.role))
            continue
        forget(agents_dir, rec.pid)
        stopped.append(rec)
    return stopped, failures
