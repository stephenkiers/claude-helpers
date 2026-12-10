"""
The fleet (PLAN.md section 10): run several tickets at once, at most `max` actively running.

A fleet is a small JSON file plus one detached supervisor process. The supervisor launches
`run`/`resume` children (each its own `flow3` process holding its flow's run lock). It never decides a
merge and never edits a worktree. A ticket that parks for the human is not "running", so it frees its
slot while the others continue.

Each pass it also does the epic layer's bounded heals (docs/v3/EPIC.md): it re-checks parked tickets'
open questions against the answers the human has already given in this fleet, restarts a ticket whose
questions are all answered but that no driver picked up, and resumes a ticket once after a stop that a
second try usually clears. It answers a question only from one of the human's own rulings.

Spec syntax: `12,13,14` (independent) and `12>13>14` (13 starts only once 12 is done), mixed freely
with commas: `12>13,14`.
"""

import errno
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple

from scripts.flow3 import context, inbox, questions, record
from scripts.flow3.paths import flow_home, repo_dir
from scripts.flow3.state import FlowDir
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock

if TYPE_CHECKING:
    from scripts.flow3.context import Ctx

# Seconds between supervisor passes. FLOW3_FLEET_POLL overrides it (a test seam; not for production).
POLL_SECS = 5.0
MAX_LAUNCHES = 3
# Stop classes the supervisor resumes by itself, once per stop, and how long it waits first.
# FLOW3_FLEET_COOLOFF overrides the wait (a test seam).
AUTO_RESUME: Dict[str, float] = {"limit": 900.0, "merge-contended": 120.0}
# The supervisor resumes one ticket at most this many times for one stop class. After that the stop is the
# human's: the same thing has gone wrong three times and another try is unlikely to clear it.
MAX_AUTO_RESUMES = 2
# A parked ticket with every question answered and no driver for this long is sent on, at most twice a
# batch. FLOW3_FLEET_GRACE overrides it (a test seam).
ANSWERED_GRACE_SECS = 60.0
MAX_ANSWERED_HEALS = 2
# After a failed epic pass, the epic pass is skipped for this many supervisor passes. 6 passes of POLL_SECS
# is about 30 seconds.
EPIC_BACKOFF_PASSES = 6
# Matcher model calls one supervisor pass may make in the fleet's epic sweep; the rest wait for the next pass.
SWEEP_CALLS_PER_PASS = 8
# Epic-pass passes still to skip, per fleet id (this process only).
_EPIC_SKIP: Dict[str, int] = {}
# (fleet id, issue, error) of each unreadable-flow line already printed by _last_activity (this process only).
_UNREADABLE_LOGGED: Set[Tuple[str, int, str]] = set()
# A starting supervisor may find the fleet lock held for an instant by a probe (epic_board.supervisor_alive
# takes it when no pid file is readable). It retries the lock this many times, this far apart, before it gives up.
LOCK_RETRIES = 5
LOCK_RETRY_SECS = 0.05
CHECKOUT_ROOT = Path(__file__).resolve().parent.parent.parent


class FleetError(Exception):
    """A bad fleet spec, a missing fleet, or a refused start."""


@dataclass
class Ticket:
    issue: int
    after: List[int] = field(default_factory=list)


def parse_specs(text: str) -> List[Ticket]:
    """`12,13>14` -> tickets 12, 13, and 14 (after 13). Raises FleetError on a bad or cyclic spec."""
    order: List[int] = []
    after: Dict[int, List[int]] = {}
    for group in [g.strip() for g in text.replace(" ", "").split(",")]:
        if not group:
            raise FleetError("empty ticket in %r" % text)
        prev: Optional[int] = None
        for part in group.split(">"):
            part = part.lstrip("#")
            if not part.isdigit() or int(part) < 1:
                raise FleetError("%r is not an issue number (in %r)" % (part, text))
            num = int(part)
            if num not in after:
                after[num] = []
                order.append(num)
            if prev is not None:
                if prev == num:
                    raise FleetError("#%d cannot wait for itself" % num)
                if prev not in after[num]:
                    after[num].append(prev)
            prev = num
    # a cycle shows as a ticket that can never become ready
    ready: List[int] = []
    left = list(order)
    while left:
        step = [n for n in left if all(a in ready for a in after[n])]
        if not step:
            raise FleetError("the ordering has a cycle among %s" % ", ".join("#%d" % n for n in left))
        ready += step
        left = [n for n in left if n not in step]
    return [Ticket(n, list(after[n])) for n in order]


# -- the fleet file --------------------------------------------------------------------------

def _poll() -> float:
    raw = os.environ.get("FLOW3_FLEET_POLL")
    try:
        return float(raw) if raw else POLL_SECS
    except ValueError:
        return POLL_SECS


def _secs(env: str, default: float) -> float:
    raw = os.environ.get(env)
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def fleets_dir(repo: str) -> Path:
    path = repo_dir(repo) / "fleets"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _fleet_path(repo: str, fleet_id: str) -> Path:
    return fleets_dir(repo) / ("%s.json" % fleet_id)


def pid_path(repo: str, fleet_id: str) -> Path:
    """The file a running supervisor keeps its pid in while it holds the fleet lock."""
    return fleets_dir(repo) / ("%s.pid" % fleet_id)


def load_fleet(fleet_id: str) -> Dict[str, Any]:
    """Find a fleet by id across every repo. Raises FleetError when there is none."""
    for rdir in sorted(p for p in flow_home().iterdir() if p.is_dir()):
        path = rdir / "fleets" / ("%s.json" % fleet_id)
        if path.is_file():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                raise FleetError("fleet file %s is not valid JSON" % path)
            if isinstance(doc, dict):
                return doc
    raise FleetError("no fleet %r" % fleet_id)


def list_fleets(repo: Optional[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    rdirs = [repo_dir(repo)] if repo else sorted(p for p in flow_home().iterdir() if p.is_dir())
    for rdir in rdirs:
        for path in sorted((rdir / "fleets").glob("*.json")) if (rdir / "fleets").is_dir() else []:
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if isinstance(doc, dict):
                out.append(doc)
    return out


def _save(doc: Dict[str, Any]) -> None:
    atomic_write_text(_fleet_path(str(doc["repo"]), str(doc["id"])), json.dumps(doc, indent=2, sort_keys=True) + "\n")


def _save_merged(doc: Dict[str, Any], keys: List[str]) -> None:
    """
    Save only the named top-level keys: re-read the fleet file, copy those keys from the in-memory doc onto
    the fresh copy (dict values merge key by key), and drop a key the in-memory doc does not have. The
    in-memory doc is then updated from the result, so another writer's keys are not clobbered.
    """
    fresh = load_fleet(str(doc["id"]))
    for key in keys:
        if key not in doc:
            fresh.pop(key, None)
        elif isinstance(doc[key], dict) and isinstance(fresh.get(key), dict):
            fresh[key].update(doc[key])
        else:
            fresh[key] = doc[key]
    _save(fresh)
    doc.clear()
    doc.update(fresh)


# -- launching -------------------------------------------------------------------------------

def launch_detached(args: List[str], log_path: Path) -> int:
    """Start `python3 -m scripts.flow3 <args>` in its own session, output appended to log_path."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(log_path), "ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "scripts.flow3"] + args, cwd=str(CHECKOUT_ROOT),
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    return proc.pid


def _pid_alive(pid: int) -> bool:
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)  # reaps our own finished child
        if done == pid:
            return False
    except ChildProcessError:
        pass
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except OSError as exc:
        return exc.errno == errno.EPERM
    return True


def start(repo: str, repo_root: Path, tickets: List[Ticket], max_parallel: int,
          launch: Optional[Callable[[List[str], Path], int]] = None,
          rules: Optional[List[str]] = None) -> str:
    """Write the fleet file, record the rules stated up front, and start its supervisor. Returns the fleet id."""
    if max_parallel < 1:
        raise FleetError("--max must be at least 1")
    fleet_id = "%s-%s" % (datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:4])
    doc: Dict[str, Any] = {
        "id": fleet_id, "repo": repo, "repo_root": str(repo_root), "max": max_parallel,
        "created": datetime.now(timezone.utc).isoformat(),
        "tickets": [{"issue": t.issue, "after": t.after} for t in tickets], "launched": {},
    }
    from scripts.flow3 import epic  # function-local: epic imports fleet, so a top-level import is a cycle (D9)
    for text in rules or []:
        epic.check_rule_text(text)  # refuses a blank rule before anything is written or launched
    _save(doc)
    for text in rules or []:
        epic.state_rule(doc, text)
    (launch or launch_detached)(["fleet", "supervise", fleet_id], fleets_dir(repo) / ("%s.log" % fleet_id))
    return fleet_id


# -- supervising -----------------------------------------------------------------------------

def _flow_for(doc: Dict[str, Any], issue: int) -> Optional[FlowDir]:
    return FlowDir.find(str(doc["repo"]), issue)


def _status_of(doc: Dict[str, Any], issue: int) -> str:
    flow = _flow_for(doc, issue)
    return flow.flow_state().status if flow else "not_started"


def _base_state(doc: Dict[str, Any], issue: int, launched: Dict[int, int]) -> str:
    """One ticket's state before the dependency pass in `classify`."""
    flow = _flow_for(doc, issue)
    if flow is None:
        return "active" if issue in launched and _pid_alive(launched[issue]) else "fresh"
    status = flow.flow_state().status
    alive = inbox.is_running(flow) or (issue in launched and _pid_alive(launched[issue]))
    if status == "done":
        return "done"
    if status in ("waiting_human", "merge_gate"):
        return "active" if alive else "parked"
    if status == "stopped":
        return "active" if alive else "stopped"
    return "active" if alive else "fresh"  # running status, no live process: needs (re)launch


def classify(doc: Dict[str, Any]) -> Dict[int, str]:
    """
    Each ticket's fleet state: done, active (a process is driving it), parked (waiting for the human or at
    the merge gate), stopped, blocked (behind a stopped ticket), waiting (behind an unfinished one),
    ready (can launch now).
    """
    launched = {int(k): int(v) for k, v in (doc.get("launched") or {}).items()}
    base: Dict[int, str] = {}
    for t in doc["tickets"]:
        issue = int(t["issue"])
        try:
            base[issue] = _base_state(doc, issue, launched)
        except Exception:
            base[issue] = "unreadable"  # one unreadable flow does not stop the others (D29)
    deps = {int(t["issue"]): [int(x) for x in t["after"]] for t in doc["tickets"]}
    attempts = doc.get("attempts") or {}
    for issue, st in list(base.items()):
        if st == "fresh" and int(attempts.get(str(issue)) or 0) >= MAX_LAUNCHES:
            base[issue] = "stopped"  # launched repeatedly and never got going: a human looks at its log
    out = dict(base)
    changed = True
    while changed:
        changed = False
        for issue, st in list(out.items()):
            if st != "fresh":
                continue
            ds = [out.get(d, "done") for d in deps[issue]]
            if any(d in ("stopped", "blocked") for d in ds):
                out[issue] = "blocked"
                changed = True
            elif any(d != "done" for d in ds):
                out[issue] = "waiting"
                changed = True
    return {issue: ("ready" if st == "fresh" else st) for issue, st in out.items()}


def _default_ctx(flow: FlowDir) -> "Ctx":
    return context.build(flow)


def _stop_cls(doc: Dict[str, Any], issue: int) -> str:
    """The stop class of the ticket's stop.json; '' when there is none or it cannot be read (never healable)."""
    try:
        flow = _flow_for(doc, issue)
        if flow is None:
            return ""
        stop = record.read_stop(flow) or {}
        return str(stop.get("cls") or "")
    except Exception:
        return ""


def _last_activity(doc: Dict[str, Any], issue: int) -> Optional[str]:
    """The ticket's last event time: the stamp the board uses for its stop key. None when the flow cannot
    be read (logged once per call, and the supervisor skips the ticket)."""
    flow: Optional[FlowDir] = None
    try:
        flow = _flow_for(doc, issue)
        if flow is None:
            return ""
        for ev in reversed(flow.events()):
            if ev.get("ts"):
                return str(ev["ts"])
        return ""
    except Exception as exc:  # one bad flow must not end the supervisor
        name = flow.name if flow is not None else str(issue)
        err = inbox.unreadable_row(name, str(doc["repo"]), exc)["error"]
        # Printed once per fleet, ticket and error: the supervisor asks again every pass, and the log would fill.
        key = (str(doc["id"]), issue, err)
        if key not in _UNREADABLE_LOGGED:
            _UNREADABLE_LOGGED.add(key)
            print("#%d unreadable: %s" % (issue, err), flush=True)
        return None


def _heal_key(issue: int, cls: str, stamp: str) -> str:
    """The `healed` key for one stop: per class per ticket, and per stop when a stamp is given."""
    if stamp:
        return "%d:%s:%s" % (issue, cls, stamp)
    return "%d:%s" % (issue, cls)


def heal_count(doc: Dict[str, Any], issue: int, cls: str) -> int:
    """How many times the supervisor has resumed this ticket after a stop of this class."""
    base = "%d:%s" % (issue, cls)
    return sum(1 for key in (doc.get("healed") or {}) if key == base or str(key).startswith(base + ":"))


def will_heal(doc: Dict[str, Any], issue: int, cls: str, stamp: str = "") -> bool:
    """
    True when the supervisor will resume this stopped ticket by itself: once per class per stop, and at
    most MAX_AUTO_RESUMES times per class per ticket. With no stamp, the ticket's current stop (its
    last_activity) is used.
    """
    if cls not in AUTO_RESUME or heal_count(doc, issue, cls) >= MAX_AUTO_RESUMES:
        return False
    if not stamp:
        looked = _last_activity(doc, issue)
        if looked is None:  # the flow cannot be read: never resume it blind
            return False
        stamp = looked
    return _heal_key(issue, cls, stamp) not in (doc.get("healed") or {})


def heal_pending(doc: Dict[str, Any]) -> bool:
    """True when some stopped ticket is one the supervisor will resume by itself."""
    for issue, st in classify(doc).items():
        if st != "stopped":
            continue
        cls = _stop_cls(doc, issue)
        if cls not in AUTO_RESUME:
            continue
        stamp = _last_activity(doc, issue)
        if stamp is None:  # unreadable: skipped, and the supervisor carries on
            continue
        if will_heal(doc, issue, cls, stamp):
            return True
    return False


def _auto_resume(doc: Dict[str, Any], room: int, launched: Dict[str, int],
                 do_launch: Callable[[List[str], Path], int]) -> int:
    """Resume stopped tickets whose stop class a second try usually clears, after the cool-off. Returns
    how many were launched."""
    started = 0
    repo = str(doc["repo"])
    for issue, st in classify(doc).items():
        if started >= room:
            break
        flow = _flow_for(doc, issue)
        if st != "stopped" or flow is None:
            continue
        cls = _stop_cls(doc, issue)
        stamp = _last_activity(doc, issue)
        if stamp is None:  # unreadable: skipped, not resumed
            continue
        if not will_heal(doc, issue, cls, stamp):
            continue
        try:
            age = time.time() - (flow.path / "stop.json").stat().st_mtime
        except OSError:
            continue
        if age < _secs("FLOW3_FLEET_COOLOFF", AUTO_RESUME[cls]):
            continue
        try:
            pid = do_launch(["resume", repo, str(issue)],
                            fleets_dir(repo) / ("%s-%d.log" % (doc["id"], issue)))
        except OSError as exc:
            # The heal is not recorded, so the next pass may try this stop again.
            print("#%d resume after a %s stop did not start: %s" % (issue, cls, exc), flush=True)
            continue
        launched[str(issue)] = pid
        doc.setdefault("healed", {})[_heal_key(issue, cls, stamp)] = datetime.now(timezone.utc).isoformat()
        doc["launched"] = launched
        _save_merged(doc, ["healed", "launched"])
        print("#%d resumed after a %s stop (%d of at most %d for this ticket)"
              % (issue, cls, heal_count(doc, issue, cls), MAX_AUTO_RESUMES), flush=True)
        started += 1
    return started


def _send_on_answered(doc: Dict[str, Any], do_launch: Callable[[List[str], Path], int]) -> None:
    """A parked ticket whose questions are all answered but that no driver picked up is sent on."""
    repo = str(doc["repo"])
    from scripts.flow3 import epic  # function-local: see start()
    for flow in epic.stalled_answered(doc, _secs("FLOW3_FLEET_GRACE", ANSWERED_GRACE_SECS)):
        issue = int(flow.get("issue") or 0)
        try:
            batch = questions.open_batch(flow) or {}
            key = "%d:answered:%s" % (issue, batch.get("created") or "")
            healed = doc.setdefault("healed", {})
            count = int(healed.get(key) or 0)
            if count >= MAX_ANSWERED_HEALS:
                continue
            do_launch(["drive", repo, str(issue), "answered"], flow.path / "driver.log")
            healed[key] = count + 1  # recorded only once the launch works (D16)
            _save_merged(doc, ["healed"])
            os.utime(str(flow.path / "questions.json"))  # the grace period starts again
            print("#%d every question was answered and nothing picked it up; sent on" % issue, flush=True)
        except Exception as exc:  # one ticket's trouble is logged; the other tickets are still sent on (D17)
            print("#%d answered-heal failed: %s: %s" % (issue, type(exc).__name__, exc), flush=True)


def _epic_pass(doc: Dict[str, Any], build_ctx: Callable[[FlowDir], "Ctx"],
               do_launch: Callable[[List[str], Path], int]) -> None:
    """
    The epic layer's work for one pass. A failure here is logged and never stops the supervisor. A message is
    printed only the first time it is seen in a row; after a failure the epic pass is skipped for
    EPIC_BACKOFF_PASSES passes; the first clean pass clears the recorded failure.
    """
    fid = str(doc["id"])
    if _EPIC_SKIP.get(fid, 0) > 0:
        _EPIC_SKIP[fid] -= 1
        return
    try:
        from scripts.flow3 import epic  # function-local: see start()
        for line in epic.sweep(doc, build_ctx, do_launch, max_calls=SWEEP_CALLS_PER_PASS):
            print(line, flush=True)
        _send_on_answered(doc, do_launch)
    except Exception as exc:  # the launches below must still happen
        message = "epic pass failed: %s: %s" % (type(exc).__name__, exc)
        _EPIC_SKIP[fid] = EPIC_BACKOFF_PASSES
        previous = doc.get("epic_error") or {}
        if previous.get("message") == message:
            count = int(previous.get("count") or 0) + 1
        else:
            count = 1
            print(message, flush=True)
        doc["epic_error"] = {"message": message, "count": count,
                             "ts": datetime.now(timezone.utc).isoformat()}
        try:
            _save_merged(doc, ["healed", "epic_error"])
        except (OSError, FleetError) as save_exc:  # the failure path must not stop the supervisor (D18)
            print("epic error could not be saved: %s: %s" % (type(save_exc).__name__, save_exc), flush=True)
        return
    if "epic_error" in doc:
        del doc["epic_error"]
        _save_merged(doc, ["healed", "epic_error"])


def supervise(fleet_id: str, launch: Optional[Callable[[List[str], Path], int]] = None,
              sleep: Callable[[float], None] = time.sleep,
              build_ctx: Optional[Callable[[FlowDir], "Ctx"]] = None, linger: float = 0.0) -> int:
    """
    Run the fleet until every ticket has been launched and has finished its time as a running process,
    or nothing can move without the human. Returns 0. A second supervisor for the same fleet exits 0.
    `linger` keeps it alive that many seconds whatever the states say: a human who has just resumed a
    ticket by hand started this supervisor before the ticket took its run lock.
    """
    doc = load_fleet(fleet_id)
    repo = str(doc["repo"])
    do_launch = launch or launch_detached
    lock = fleets_dir(repo) / ("%s.lock" % fleet_id)
    for attempt in range(LOCK_RETRIES):
        try:
            with nonblocking_flock(lock):
                atomic_write_text(pid_path(repo, fleet_id), "%d\n" % os.getpid())
                try:
                    return _supervise_locked(doc, do_launch, sleep, build_ctx or _default_ctx, linger)
                finally:
                    try:
                        pid_path(repo, fleet_id).unlink()
                    except OSError:
                        pass
        except LockHeld:
            if attempt + 1 < LOCK_RETRIES:
                sleep(LOCK_RETRY_SECS)
    print("fleet %s already has a supervisor" % fleet_id)
    return 0


def _supervise_locked(doc: Dict[str, Any], do_launch: Callable[[List[str], Path], int],
                      sleep: Callable[[float], None], build_ctx: Callable[[FlowDir], "Ctx"],
                      linger: float = 0.0) -> int:
    repo = str(doc["repo"])
    root = str(doc["repo_root"])
    cap = int(doc["max"])
    began = time.time()
    launched: Dict[str, int] = {str(k): int(v) for k, v in (doc.get("launched") or {}).items()}
    while True:
        doc["launched"] = launched
        states = classify(doc)
        active = [i for i, s in states.items() if s == "active"]
        room = cap - len(active)
        room -= _auto_resume(doc, max(0, room), launched, do_launch)
        states = classify(doc)
        ready = [t for t in doc["tickets"] if states[int(t["issue"])] == "ready"]
        for t in ready[:max(0, room)]:
            issue = int(t["issue"])
            flow = _flow_for(doc, issue)
            if flow is None:
                args = ["run", str(issue), "--repo-root", root, "--repo", repo]
            else:
                args = ["resume", repo, str(issue)]
            attempts = doc.setdefault("attempts", {})
            attempts[str(issue)] = int(attempts.get(str(issue)) or 0) + 1
            launched[str(issue)] = do_launch(args, fleets_dir(repo) / ("%s-%d.log" % (doc["id"], issue)))
            doc["launched"] = launched
            _save(doc)
        # The epic pass runs every pass, after this pass's launches, and before the exit decision below.
        _epic_pass(doc, build_ctx, do_launch)
        states = classify(doc)
        # Stay while anything can still move: a process is driving, a ticket can launch, a ticket waits for
        # the human (parked), or one waits on those. Stopped and blocked tickets need a human restart,
        # unless the stop is one this supervisor resumes by itself.
        if (any(s in ("active", "ready", "parked", "waiting") for s in states.values()) or heal_pending(doc)
                or time.time() - began < linger):
            sleep(_poll())
            continue
        return 0


# -- status ----------------------------------------------------------------------------------

def status_text(doc: Dict[str, Any]) -> str:
    states = classify(doc)
    lines = ["FLEET %s  repo %s  max %s" % (doc["id"], doc["repo"], doc["max"])]
    for t in doc["tickets"]:
        issue = int(t["issue"])
        wait = "  after %s" % ", ".join("#%d" % a for a in t["after"]) if t["after"] else ""
        flow: Optional[FlowDir] = None
        extra = ""
        try:
            flow = _flow_for(doc, issue)
            if flow is not None:
                row = inbox.flow_row(flow)
                extra = "  stage %s, flow %s, $%.2f" % (row["stage"], row["status"], row["cost_usd"])
        except Exception as exc:  # one unreadable flow is listed as such; the other tickets still show
            name = flow.name if flow is not None else str(issue)
            err = inbox.unreadable_row(name, str(doc["repo"]), exc)["error"]
            lines.append("  #%-6d unreadable: %s%s" % (issue, err, wait))
            continue
        lines.append("  #%-6d %-9s%s%s" % (issue, states[issue], wait, extra))
        if states[issue] == "stopped" and flow is None:
            lines.append("          never started; see the fleet log next to the fleet file")
    return "\n".join(lines) + "\n"
