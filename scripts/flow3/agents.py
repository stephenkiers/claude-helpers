"""Registry of agent processes that a flow has running.

Each agent starts its own session, so its process group id equals its pid. A record is one JSON file,
<agents_dir>/<pid>.json. A `pending-*.json` file in the same directory is a placeholder written by checks.run
before its command starts (see is_placeholder); it is never read as a record and never signalled. A record counts
as live only while its process group exists and the process still has the start time that was recorded; this guards
against a reused pid. Nothing here raises on I/O trouble, except where noted: problems are printed to stderr or
reported in the return value.
"""
import calendar
import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

# The `started` text written by this code: ps output under TZ=UTC and LC_ALL=C. A record without this marker
# was written by an earlier version in local time, so its mismatch proves nothing about a reused pid.
STARTED_FMT = "utc-c"


@dataclass(frozen=True)
class AgentRecord:
    pid: int
    pgid: int
    role: str
    label: str
    started: str


PLACEHOLDER_PREFIX = "pending-"


def is_placeholder(path: Path) -> bool:
    """True for a placeholder file (`pending-<owner pid>-<hex>.json`, or its `.tmp` while being written). Every reader
    of the registry skips these: they hold no pid to check or signal."""
    return path.name.startswith(PLACEHOLDER_PREFIX)


def _record_path(agents_dir: Path, pid: int) -> Path:
    return agents_dir / ("%d.json" % pid)


def _ps_lstart(pid: int) -> str:
    """The process start time from `ps`, or '' when ps fails.

    LC_ALL and TZ are pinned so the text is the same whichever environment records or checks it. Records written
    before this pin hold local-time text and have no `started_fmt` marker. On a mismatch they are kept as
    unverified, never dropped as a reused pid (see _scan), so an agent left over across the upgrade is not lost.
    """
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
    try:
        out = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True, text=True, timeout=10, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if out.returncode != 0:
        return ""
    return out.stdout.strip()


_PROC_PIDTBSDINFO = 3
_BSDINFO_SIZE = 136
_BSDINFO_START_OFFSET = 120  # pbi_start_tvsec, a uint64, in struct proc_bsdinfo
_LIBPROC: Any = None  # the loaded libproc, False once it cannot be used


def _libproc_lstart(pid: int) -> str:
    """The start time read in-process through macOS libproc, in the text `ps -o lstart=` prints under TZ=UTC.

    '' on any other platform or any failure, so the caller falls back to `ps`. The `ps` text is the one stored in
    records, so this must match it exactly (`%a %b %e %H:%M:%S %Y`, day space-padded).
    """
    global _LIBPROC
    if _LIBPROC is False or sys.platform != "darwin":
        return ""
    try:
        if _LIBPROC is None:
            import ctypes
            import ctypes.util
            name = ctypes.util.find_library("proc")
            _LIBPROC = ctypes.CDLL(name, use_errno=True) if name else False
            if _LIBPROC is False:
                return ""
        import ctypes
        import struct
        buf = ctypes.create_string_buffer(_BSDINFO_SIZE)
        got = _LIBPROC.proc_pidinfo(ctypes.c_int(pid), ctypes.c_int(_PROC_PIDTBSDINFO), ctypes.c_uint64(0),
                                    buf, ctypes.c_int(_BSDINFO_SIZE))
        if got != _BSDINFO_SIZE:
            return ""
        (sec,) = struct.unpack_from("<Q", buf.raw, _BSDINFO_START_OFFSET)
        if sec <= 0:
            return ""
        return time.strftime("%a %b %e %H:%M:%S %Y", time.gmtime(sec))
    except Exception:  # noqa: BLE001
        _LIBPROC = False
        return ""


def _lstart(pid: int) -> str:
    """The process start time as ps reports it, or '' when it cannot be read (no `ps` subprocess on macOS)."""
    return _libproc_lstart(pid) or _ps_lstart(pid)


def _alive(pgid: int) -> bool:
    """True when the group exists. EPERM means it exists but is not ours to signal, so it counts as alive."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _members_live(pgid: int) -> bool:
    """True when the group exists and has at least one member that is not a zombie.

    A killed agent whose parent has not reaped it stays a zombie, and a zombie still holds its group id,
    so _alive would report it running. Zombies have exited, so they do not count. When ps fails, the
    group is treated as live.
    """
    if not _alive(pgid):
        return False
    env = {**os.environ, "LC_ALL": "C"}
    try:
        out = subprocess.run(
            ["ps", "-A", "-o", "pgid=,stat="],
            capture_output=True, text=True, timeout=10, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if out.returncode != 0:
        return True
    states = []
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == str(pgid):
            states.append(parts[1])
    return any(not s.startswith("Z") for s in states)


def _leader_gone(pid: int) -> bool:
    """True only when no process with this pid exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


_BOOT_CACHE: Optional[Tuple[str, str]] = None


def _boot() -> Tuple[str, str]:
    """The running boot's id, read once per process (a boot id cannot change while the process lives); only a
    known id is kept, so an unknown result is looked up again next time."""
    global _BOOT_CACHE
    if _BOOT_CACHE is None:
        found = _read_boot()
        if not found[0]:
            return found
        _BOOT_CACHE = found
    return _BOOT_CACHE


def _read_boot() -> Tuple[str, str]:
    """(boot id, format name) of the running boot, or ('', '') when unknown. A group cannot survive a reboot, so a
    record from another boot is stale.

    macOS: kern.bootsessionuuid, which is fixed for a boot and does not depend on the timezone or the wall clock.
    If that is unavailable, the epoch `sec` field of kern.boottime (pinned to TZ=UTC; the trailing date is local
    time and is never used). Linux: /proc boot_id. The format name is stored with each record (`boot_fmt`), so a
    record is compared only with an id of the same format."""
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC"}
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True,
                                 timeout=10, env=env)
            uuid = out.stdout.strip() if out.returncode == 0 else ""
            if uuid:
                return uuid, "darwin-bootsession"
            out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True,
                                 timeout=10, env=env)
            if out.returncode != 0:
                return "", ""
            m = re.search(r"sec\s*=\s*(\d+)", out.stdout)
            if m:
                return "sec=" + m.group(1), "darwin-boottime-sec"
            return "", ""
        if sys.platform.startswith("linux"):
            return Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "linux-boot_id"
    except (OSError, subprocess.SubprocessError):
        return "", ""
    return "", ""


def record(agents_dir: Path, pid: int, role: str, label: str, *, timeout_secs: Optional[int] = None) -> AgentRecord:
    """Record a newly started agent. Never raises; an OSError is printed to stderr. The JSON also carries
    `started_fmt` (the UTC/C-locale start text), `boot` and `boot_fmt` (see _boot), `started_at` (epoch when this
    is called) and `timeout_secs`; AgentRecord does not."""
    rec = AgentRecord(pid=pid, pgid=pid, role=role, label=label, started=_lstart(pid))
    try:
        agents_dir.mkdir(parents=True, exist_ok=True)
        target = _record_path(agents_dir, pid)
        tmp = agents_dir / (".%d.json.tmp" % pid)
        boot, boot_fmt = _boot()
        tmp.write_text(json.dumps({
            "pid": rec.pid, "pgid": rec.pgid, "role": rec.role,
            "label": rec.label, "started": rec.started,
            "started_fmt": STARTED_FMT, "boot": boot, "boot_fmt": boot_fmt,
            "started_at": time.time(), "timeout_secs": timeout_secs,
        }))
        os.replace(tmp, target)
    except OSError as e:
        print("flow3: could not record agent %d (%s): %s" % (pid, role, e), file=sys.stderr)
    return rec


def has_record(agents_dir: Path, pid: int) -> bool:
    """True when a record file for pid exists. Never raises."""
    try:
        return _record_path(agents_dir, pid).is_file()
    except OSError:
        return False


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


def _raw(path: Path) -> Dict[str, Any]:
    """The record's JSON object as written, for the fields AgentRecord does not carry; {} when unreadable."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_raw(agents_dir: Path) -> List[Tuple[Path, Optional[Dict[str, Any]]]]:
    """One entry per record in agents_dir: (path, parsed JSON object), or (path, None) when the file cannot be
    read or parsed, is not a JSON object, or is a half-written `.<pid>.json.tmp`. Placeholders are skipped. Never deletes; never raises;
    a missing directory gives []."""
    out: List[Tuple[Path, Optional[Dict[str, Any]]]] = []
    try:
        if not agents_dir.is_dir():
            return out
        paths = sorted(agents_dir.glob("*.json")) + sorted(agents_dir.glob(".*.json.tmp"))
    except OSError:
        return out
    for path in paths:
        if is_placeholder(path):
            continue
        if path.name.startswith(".") and path.name.endswith(".json.tmp"):
            out.append((path, None))
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            out.append((path, None))
            continue
        out.append((path, data if isinstance(data, dict) else None))
    return out


def strict_identity_problem(raw: Mapping[str, Any]) -> Optional[str]:
    """None only when the record's leader is verifiably the same process: its current start time is non-empty and
    equals the recorded one (both in STARTED_FMT), and the recorded and current boot ids are both non-empty, equal
    and in the same format. Otherwise a short reason. Never raises; never deletes."""
    try:
        pid = raw.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool):
            return "record has no integer pid"
        if raw.get("started_fmt") != STARTED_FMT:
            return "start time was recorded in an older format"
        started = str(raw.get("started") or "")
        if not started:
            return "record has no start time"
        now = _lstart(pid)
        if not now:
            return "leader exited, start time cannot be re-checked"
        if now != started:
            return "leader's start time differs from the recorded one (pid reused?)"
        boot = str(raw.get("boot") or "")
        if not boot:
            return "record has no boot id"
        current_boot, current_fmt = _boot()
        if not current_boot:
            return "current boot id is unknown"
        if boot != current_boot:
            return "record is from another boot"
        if str(raw.get("boot_fmt") or "") != current_fmt:
            return "boot id was recorded in a different format"
        return None
    except Exception:  # noqa: BLE001 - the contract is never to raise
        return "record could not be checked"


def _scan(agents_dir: Path, *, drop: bool = True) -> Tuple[List[AgentRecord], List[AgentRecord]]:
    """Split the live records into (verified, unverified).

    With `drop=False` nothing is deleted: a record that would be dropped is only left out of the result.
    A record is dropped when its group is gone, when its boot differs from this boot (both ids known, and both
    written in the same `boot_fmt`: the group cannot have survived a reboot), or when its pid was reused: ps gave
    a different, non-empty start time AND the record carries the UTC/C-locale marker, so the text is comparable.
    A record without the marker was written in local time by an earlier version; a mismatch there is kept as
    unverified, not dropped. A boot mismatch on a record without `boot_fmt` (or with a different format) is also
    kept as unverified: the ids cannot be compared, so the group is not proven gone.
    A live group whose identity cannot be confirmed (ps failed, the record has no start time, or an old record
    does not match) is unverified. A live group whose leader has exited is verified only when the record's boot
    equals this boot (both non-empty): otherwise its pgid might have been reused, so it is unverified too.
    """
    if not agents_dir.is_dir():
        return [], []
    verified: List[AgentRecord] = []
    unverified: List[AgentRecord] = []
    current_boot, current_fmt = _boot()
    for path in sorted(agents_dir.glob("*.json")):
        if is_placeholder(path):
            continue
        rec = _read(path)
        if rec is None:
            if drop:
                _drop(path)
            continue
        if not _alive(rec.pgid):
            if drop:
                _drop(path)
            continue
        raw = _raw(path)
        stored_boot = str(raw.get("boot") or "")
        stored_fmt = str(raw.get("boot_fmt") or "")
        if stored_boot and current_boot and stored_boot != current_boot:
            if stored_fmt and stored_fmt == current_fmt:
                if drop:
                    _drop(path)
            else:
                unverified.append(rec)
            continue
        if not rec.started:
            unverified.append(rec)
            continue
        now = _lstart(rec.pid)
        if now == rec.started:
            verified.append(rec)
        elif now == "":
            if _leader_gone(rec.pid) and stored_boot and stored_boot == current_boot:
                verified.append(rec)
            else:
                unverified.append(rec)
        elif raw.get("started_fmt") == STARTED_FMT:
            if drop:
                _drop(path)
        else:
            unverified.append(rec)
    return verified, unverified


def live(agents_dir: Path) -> List[AgentRecord]:
    """Records whose process group still exists, verified or not. Records of reused pids are deleted."""
    verified, unverified = _scan(agents_dir)
    return verified + unverified


def scan(agents_dir: Path, *, drop: bool = True) -> Tuple[List[AgentRecord], List[AgentRecord]]:
    """The live records as (verified, unverified): only a verified group is known to be that agent's (see _scan).
    `drop=False` is for read-only callers: stale and unreadable records stay on disk."""
    return _scan(agents_dir, drop=drop)


def unreadable_records(agents_dir: Path) -> List[Path]:
    """The `*.json` records that are present but cannot be read as a record. Half-written `.tmp` files are not
    records. Never deletes; never raises."""
    return [path for path, _ in read_raw(agents_dir)
            if not path.name.endswith(".tmp") and path.exists() and _read(path) is None]


def unverified_note(agents_dir: Path, rec: AgentRecord) -> str:
    """What to tell the human about a live group that cannot be confirmed to be the recorded agent."""
    return ("could not verify agent %s (pid %d, group %d); its group is still running, so it was not signalled. "
            "Check it with `ps -g %d`; if it is not a flow3 agent, delete %s"
            % (rec.role, rec.pid, rec.pgid, rec.pgid, _record_path(agents_dir, rec.pid)))


def leftover_note(agents_dir: Path, *, drop: bool = True) -> str:
    """'' when no agent is live. Else each live process group, its record and how to stop it by hand. Signals
    nothing. `drop=False` leaves every record on disk."""
    verified, unverified = _scan(agents_dir, drop=drop)
    notes = ["agent %s (pid %d, group %d) is still running; stop it by hand with `kill -- -%d` (record %s)"
             % (rec.role, rec.pid, rec.pgid, rec.pgid, _record_path(agents_dir, rec.pid)) for rec in verified]
    notes += [unverified_note(agents_dir, rec) for rec in unverified]
    return "; ".join(notes)


def started_at(pid: int) -> Optional[float]:
    """The process's start time as an epoch, or None when it cannot be read."""
    try:
        return float(calendar.timegm(time.strptime(_lstart(pid), "%a %b %d %H:%M:%S %Y")))
    except ValueError:
        return None


def stop_all(agents_dir: Path, grace: float = 5.0, *,
             verify: Optional[Callable[[Path], Optional[str]]] = None) -> Tuple[List[AgentRecord], List[str]]:
    """Stop every live agent: SIGTERM its group, SIGKILL after the grace period if still alive.

    Returns (stopped, failures). A failure names the pid and role of an agent that could not be stopped;
    its record is kept so the agent stays visible. When `verify` is given, it is called with the record path
    right before each SIGTERM and again right before each SIGKILL; a non-None result means no signal is sent
    and the reason is added to the failures.
    """
    stopped: List[AgentRecord] = []
    failures: List[str] = []
    verified, unverified = _scan(agents_dir)
    for rec in unverified:
        failures.append(unverified_note(agents_dir, rec))
    for rec in verified:
        path = _record_path(agents_dir, rec.pid)
        if verify is not None:
            problem = verify(path)
            if problem is not None:
                failures.append("agent %s (pid %d, group %d) not signalled: %s; kept"
                                % (rec.role, rec.pid, rec.pgid, problem))
                continue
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
        while _members_live(rec.pgid) and time.time() < end:
            time.sleep(0.05)
        if _members_live(rec.pgid):
            if verify is not None:
                problem = verify(path)
                if problem is not None:
                    failures.append("agent %s (pid %d, group %d) still running after SIGTERM and not signalled "
                                    "again: %s; kept" % (rec.role, rec.pid, rec.pgid, problem))
                    continue
            try:
                os.killpg(rec.pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError as e:
                failures.append("agent %d (%s) could not be killed: %s" % (rec.pid, rec.role, e))
                continue

        end = time.time() + 1.0
        while _members_live(rec.pgid) and time.time() < end:
            time.sleep(0.05)
        if _members_live(rec.pgid):
            failures.append("agent %d (%s) is still running after SIGKILL" % (rec.pid, rec.role))
            continue
        forget(agents_dir, rec.pid)
        stopped.append(rec)
    return stopped, failures
