"""Tower's bounded self-healing, run once per orchestrator tick (docs/tower/USING.md "Self-healing").

For every registry ticket:

- Stop heal: a flow stopped with class ``limit`` is resumed once its stop is 15 minutes old, or, when the stop
  records a later reset time (``resets_at``), ``RESET_SLACK_SECS`` after that (``resume_due_at``); one stopped
  with ``merge-contended`` once it is 2 minutes old. A stop waiting for its time is ``pending``. Each stop is resumed at most once, and each ticket at
  most ``MAX_PER_CLASS`` times per class. One stopped with ``dependency`` is resumed once the issue its reason names
  is closed; until then it is shown as waiting and nothing is counted. A resume made by hand is not counted and does not reset the
  count. A send is recorded only when the gateway reports success (exit 0, not a dry run).
- Answered heal: a flow parked on questions whose batch has cards and none open, with no driver running,
  is sent on (``gateway.drive_answered``) once the later of the batch's ``answered_at`` (else the
  questions.json mtime) and the last send is ``ANSWERED_GRACE_SECS`` old, at most ``MAX_ANSWERED`` times per
  batch. ``ANSWERED_GRACE_SECS`` after the last of those it is listed ``stalled``.
- Checklist refresh: flows waiting on steps or at a merge gate have their issue re-read (``gateway.step_sync``)
  at most every ``STEP_SYNC_SECS``, three per run, held ones included and not counted as slots. Steps are only added.
  A read that reports a failure or times out ends the refreshes for that run.
- Steps resume: a parked flow the inbox marks ``ready`` is sent on (``gateway.drive_answered``) with the same
  checks as the answered heal, at most ``MAX_ANSWERED`` times while it stays parked; then it is listed ``stalled``.
- Epic sweep: for each epic group whose ledger exists and has parked cards not checked against its newest
  ruling, ``gateway.epic_sweep`` starts one detached sweep (throttled per epic). Tower makes no model call.

Eligible tickets: a registry row that is not done, removed or an epic, on the issue's newest flow.
Paused: nothing is sent and nothing is listed pending. Heals and launches share ``max_running``: the
caller passes the room left and takes the number sent off its launch slots.

State, written every tick: ``$TOWER_HOME/<repo>/heals.json``
  {"updated", "resumes": {issue: {cls: [stop stamps]}}, "answered": {issue: {batch created: {count, last}}},
   "pending": [issue], "pending_stops": {issue: stop stamp}, "exhausted": {issue: cls}, "stalled": [issue],
   "failed": {issue: {stamp, count}}, "inflight": {issue: ISO of the send}, "sweeps": {epic: {last, version}}}
A malformed field is dropped on load (counts start again rather than healing stopping for good).
A stop whose resume failed is shown (never ``pending``) while it is still retried, at most ``MAX_FAILED`` times
per stop; then it is ``exhausted``. Right before a resume the flow is re-read: a stop that a human resumed or
that changed since the snapshot is not sent. A send whose flow has not yet left the parked or stopped state
holds its slot for ``INFLIGHT_SECS`` (the detached driver has not taken over yet).
Tower never writes flow state here.

Public API:
  group_of(repo, issue) -> the issue's epic group doc, or None
  resume_due_at(cls, stop_mtime, resets_at) -> when a stop's first resume is due (epoch seconds)
  run(repo, snap, rows, gateway, now, paused, room, closed) -> number of heals sent (each takes a slot)
  overlay(repo, snap, now) -> the snapshot as Needs you should see it (never raises)
"""
from __future__ import annotations

import fcntl
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from scripts.flow3 import epic_matcher, epic_rulings, hold, inbox, record, score, stop_copy
from scripts.flow3.state import FlowDir
from scripts.flow3.types import epoch_or_none

from . import reader, tickets
from .paths import repo_dir
from .store import UnreadableJson, atomic_write_json, read_json, read_json_strict
from .util import exc_line, parse_iso

COOLOFF_SECS = {"limit": 900, "merge-contended": 120, "dependency": 60}
# Stop classes Tower never resumes on its own. COOLOFF_SECS must never contain `held`: a held flow waits for
# `flow3 release`, and only a human's command may start it.
NEVER_HEALED = ("held", "human", "not_fit")
MAX_PER_CLASS = 2
RESET_SLACK_SECS = 60  # a limit stop with a known reset time is resumed this long after it
RESET_HORIZON_SECS = 7 * 24 * 3600  # a reset time further than this after the stop is treated as unknown
ANSWERED_GRACE_SECS = 60
MAX_ANSWERED = 2
MAX_FAILED = 3  # failed resumes of one stop before Tower gives it to the human for good
INFLIGHT_SECS = 30  # a send holds its slot this long while its flow still reads stopped or parked
FRESH_SECS = 120  # Needs you hides a pending stop only while heals.json is this fresh
SWEEP_EVERY_SECS = 30  # one sweep per epic per this, unless the ledger has a new ruling
STEP_SYNC_SECS = 120  # a flow waiting on steps (or at its merge gate) is re-read this often
STEP_SYNC_MAX = 3  # checklist refreshes per run, longest waiting first; held flows do not count as slots
STEP_SYNC_BACKOFF_MAX = 4  # a flow whose steps did not change between reads waits 2**n * STEP_SYNC_SECS, n up to this
EXHAUSTED_NOTE = "Tower retried and will not again."
STALLED_REASON = ("answered but not resumed: every question is answered and Tower sent the flow on "
                  "%d times; nothing picked it up" % MAX_ANSWERED)
STEPS_STALLED_REASON = ("steps done but not resumed: nothing is left for you to do and Tower sent the flow on "
                        "%d times; nothing picked it up" % MAX_ANSWERED)

log = logging.getLogger("tower")


def _path(repo: str) -> Path:
    return repo_dir(repo) / "heals.json"


def _load(repo: str) -> dict[str, Any]:
    try:
        doc = read_json(_path(repo), {})
    except (OSError, ValueError):
        doc = {}
    if not isinstance(doc, dict):
        log.warning("tower: %s: heals.json is corrupt, treating as empty", repo)
        return {}
    return doc


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _clean(doc: dict[str, Any]) -> dict[str, Any]:
    """The kept state with every malformed part dropped, so one bad field never stops healing for good."""
    out: dict[str, Any] = {}
    out["resumes"] = {str(issue): {str(c): [x for x in v if isinstance(x, str)]
                                   for c, v in by_cls.items() if isinstance(v, list)}
                      for issue, by_cls in _dict(doc.get("resumes")).items() if isinstance(by_cls, dict)}
    out["answered"] = {str(issue): {str(k): {"count": _int(e.get("count")) or 0, "last": str(e.get("last") or "")}
                                    for k, e in by_batch.items() if isinstance(e, dict)}
                       for issue, by_batch in _dict(doc.get("answered")).items() if isinstance(by_batch, dict)}
    out["failed"] = {str(k): {"stamp": str(v.get("stamp") or ""), "count": _int(v.get("count")) or 0}
                     for k, v in _dict(doc.get("failed")).items() if isinstance(v, dict)}
    out["inflight"] = {str(k): v for k, v in _dict(doc.get("inflight")).items() if isinstance(v, str)}
    out["sweeps"] = {str(k): v for k, v in _dict(doc.get("sweeps")).items() if isinstance(v, dict)}
    out["step_synced"] = {str(k): v for k, v in _dict(doc.get("step_synced")).items() if isinstance(v, str)}
    out["step_backoff"] = {str(k): {"sig": str(v.get("sig") or ""), "n": min(_int(v.get("n")) or 0, STEP_SYNC_BACKOFF_MAX)}
                           for k, v in _dict(doc.get("step_backoff")).items() if isinstance(v, dict)}
    out["steps_resumed"] = {str(k): {"count": _int(v.get("count")) or 0, "last": str(v.get("last") or "")}
                            for k, v in _dict(doc.get("steps_resumed")).items() if isinstance(v, dict)}
    return out


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _secs_since(stamp: Any, now: datetime) -> Optional[float]:
    dt = parse_iso(stamp)
    return (now - dt).total_seconds() if dt is not None else None


def _sent(res: Any) -> bool:
    """True when the gateway really ran the command and it succeeded."""
    return isinstance(res, dict) and not res.get("dry_run") and res.get("exit") == 0


def group_of(repo: str, issue: int) -> Optional[dict[str, Any]]:
    """The epic group the issue is in (``epic_rulings.group_of``), or None."""
    return epic_rulings.group_of(repo, issue)


# ---- eligibility --------------------------------------------------------------------------------------

def _newest(flows: list[dict[str, Any]]) -> dict[int, str]:
    """issue -> the name of its newest readable flow."""
    best: dict[int, tuple[str, str]] = {}
    for f in flows:
        issue = f.get("issue")
        if not isinstance(issue, int) or f.get("status") == "unreadable":
            continue
        key = (str(f.get("created") or ""), str(f.get("name") or ""))
        if issue not in best or key > best[issue]:
            best[issue] = key
    return {issue: key[1] for issue, key in best.items()}


def _eligible(rows: list[dict[str, Any]], flows: list[dict[str, Any]]) -> Callable[[dict[str, Any]], bool]:
    live = {r["issue"] for r in rows if isinstance(r.get("issue"), int)
            and r.get("state") not in ("done", "removed") and r.get("kind") != "epic"}
    newest = _newest(flows)

    def ok(item: dict[str, Any]) -> bool:
        issue = item.get("issue")
        return isinstance(issue, int) and issue in live and newest.get(issue) == item.get("flow")
    return ok


def _flow_path(repo: str, item: dict[str, Any]) -> Optional[Path]:
    name = str(item.get("flow") or "")
    if not name or "/" in name or name in (".", ".."):
        return None
    return reader._home() / repo / name


def _mtime(path: Optional[Path]) -> Optional[float]:
    if path is None:
        return None
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _driver_running(flow: Path) -> bool:
    """True when a live process holds the flow's run lock. Opens it read-only and never creates it.

    Probed only right before a send, so the brief shared lock rarely meets a reply or answer (F25).
    """
    try:
        fd = os.open(str(flow / ".run.lock"), os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def _held(repo: str, issue: int) -> bool:
    """True when a hold covers the issue. Fails closed: an unreadable hold store counts as held."""
    try:
        return bool(hold.holds_for(repo, issue))
    except Exception:
        return True


def _still_stopped(path: Path, cls: str, since: str) -> bool:
    """The flow still holds the same stop (status, class and newest stop event unchanged) and no driver runs.

    The snapshot is read before the tick's issue-state lookup, which can take a while: a human may have
    resumed the flow, or it may have stopped again, since. A resume is sent only on the stop it was judged on,
    so it is never recorded under an older stop's stamp (which would let the new stop be resumed again).
    """
    try:
        flow = FlowDir(path)
        stop = record.read_stop(flow) or {}
        last = inbox.last_ts(flow.events(), "stop")
        return (flow.flow_state().status == "stopped" and str(stop.get("cls") or "") == cls
                and (not last or last == since) and not _driver_running(path))
    except Exception:  # unreadable now: not sent this tick, and shown if it stays that way
        return False


def resume_due_at(cls: str, stop_mtime: float, resets_at: Optional[float]) -> float:
    """When a stop's first resume is due (epoch seconds). A ``limit`` stop whose reset time is later than the
    cool-off, and no more than ``RESET_HORIZON_SECS`` after the stop, is due ``RESET_SLACK_SECS`` after the reset;
    every other stop (an unknown, past or implausible reset time included) is due when its cool-off ends."""
    due = stop_mtime + COOLOFF_SECS[cls]
    if cls == "limit" and resets_at is not None and due < resets_at <= stop_mtime + RESET_HORIZON_SECS:
        return resets_at + RESET_SLACK_SECS
    return due


def _resets_at(item: dict[str, Any], path: Path) -> Optional[float]:
    """The stop's recorded reset time: the inbox item's ``resets_at`` if it carries one, else stop.json's."""
    if item.get("resets_at") is not None:
        return epoch_or_none(item.get("resets_at"))
    try:
        stop = read_json(path / "stop.json", {})
    except (OSError, ValueError):
        return None
    return epoch_or_none(stop.get("resets_at")) if isinstance(stop, dict) else None


def _stamp(item: dict[str, Any]) -> str:
    """One stop's identity: its flow and the time of its stop event."""
    return "%s@%s" % (item.get("flow") or "", item.get("since") or "")


# ---- the pass -----------------------------------------------------------------------------------------

def _heal_stops(repo: str, doc: dict[str, Any], stops: list[dict[str, Any]], ok: Callable[[dict[str, Any]], bool],
                gateway: Any, prio: Callable[[int], int], now: datetime, paused: bool, room: int,
                closed: frozenset[int]) -> int:
    sent = 0
    resumes = doc.setdefault("resumes", {})
    failed: dict[str, dict[str, Any]] = doc.setdefault("failed", {})
    pending: list[int] = []
    pending_stops: dict[str, str] = {}
    exhausted: dict[str, str] = {}
    kept_failed: dict[str, dict[str, Any]] = {}
    for item in stops:
        cls, issue = str(item.get("cls") or ""), item.get("issue")
        if cls not in COOLOFF_SECS or not ok(item):
            continue
        assert isinstance(issue, int)
        if _held(repo, issue):
            continue
        if cls == "dependency" and stop_copy.waiting_on(item.get("reason")) not in closed:
            continue  # still waiting on the other ticket
        done = resumes.get(str(issue), {}).get(cls) or []
        stamp = _stamp(item)
        if stamp in done:
            continue  # resumed once already; if it did not take, the human sees it
        if len(done) >= MAX_PER_CLASS:
            exhausted[str(issue)] = cls
            continue
        fail = failed.get(str(issue)) or {}
        fails = int(fail.get("count") or 0) if fail.get("stamp") == stamp else 0
        if fails:
            kept_failed[str(issue)] = {"stamp": stamp, "count": fails}
        if fails >= MAX_FAILED:
            exhausted[str(issue)] = cls  # every try failed: the human takes it from here
            continue
        # Cool off after failed resume before retrying
        if fails > 0:
            last_try = parse_iso(fail.get("last_try"))
            if last_try is not None and (now - last_try).total_seconds() < COOLOFF_SECS[cls]:
                # Failed resume still cooling off: will mark pending if still cooling
                if not any(i == issue for i in pending):
                    pending.append(issue)
                    pending_stops[str(issue)] = stamp
                continue
        if paused:
            continue
        path = _flow_path(repo, item)
        mtime = _mtime(path / "stop.json") if path is not None else None
        # Mark pending only if cooling off (will be sent after cooloff) or if we're about to send it. A limit
        # stop cools off until its reset time when that is known and later (resume_due_at).
        due = resume_due_at(cls, mtime, _resets_at(item, path) if cls == "limit" else None) \
            if path is not None and mtime is not None else None
        in_cooloff = due is not None and now.timestamp() < due
        if in_cooloff and not fails:
            pending.append(issue)
            pending_stops[str(issue)] = stamp
        if path is None or mtime is None or in_cooloff or sent >= room:
            continue
        if not _still_stopped(path, cls, str(item.get("since") or "")):
            continue  # changed since the snapshot; the next tick judges it afresh
        if _held(repo, issue):
            continue  # a hold placed since the snapshot
        # Will try to send: mark pending now if not already marked
        if not fails and issue not in pending:
            pending.append(issue)
            pending_stops[str(issue)] = stamp
        try:
            res = gateway.resume(repo, issue, priority=prio(issue), auto=True)  # not a human answer (#1130)
        except Exception as exc:
            log.warning("tower: %s: resume of #%d failed: %s", repo, issue, exc_line(exc))
            res = None
        if _sent(res):
            resumes.setdefault(str(issue), {}).setdefault(cls, []).append(stamp)
            doc.setdefault("inflight", {})[str(issue)] = _iso(now)
            kept_failed.pop(str(issue), None)
            if issue in pending:
                pending.remove(issue)
                pending_stops.pop(str(issue), None)
            sent += 1
        elif not (isinstance(res, dict) and res.get("dry_run")):
            # Failed resume: record and cool off (don't retry next tick immediately)
            kept_failed[str(issue)] = {"stamp": stamp, "count": fails + 1, "last_try": _iso(now)}
            if issue in pending:
                pending.remove(issue)
                pending_stops.pop(str(issue), None)
    doc["pending"] = pending
    doc["pending_stops"] = pending_stops
    doc["exhausted"] = exhausted
    doc["failed"] = kept_failed
    return sent


def _answered_batch(path: Path) -> Optional[dict[str, Any]]:
    try:
        batch = read_json(path / "questions.json", None)
    except (OSError, ValueError):
        return None
    if not isinstance(batch, dict):
        return None
    cards = [c for c in batch.get("cards") or [] if isinstance(c, dict)]
    if not cards or any(c.get("status") == "open" for c in cards):
        return None
    return batch


def _note_failed(failed: dict[str, dict[str, Any]], key: str, now: datetime) -> None:
    """Count one failed send under `key`, up to MAX_FAILED (the one place a failed send is recorded)."""
    entry = failed.get(key) or {}
    fails = int(entry.get("count") or 0)
    if fails < MAX_FAILED:
        failed[key] = {"stamp": _iso(now), "count": fails + 1}


def _grace_over(since: Optional[float], last: Optional[datetime], now: datetime) -> bool:
    """True when ANSWERED_GRACE_SECS have passed since the later of `since` (epoch seconds) and the last send. The
    first-attempt grace of every send-on heal: a person's own command gets this long to carry the flow on first."""
    if last is not None:
        since = max(since or 0.0, last.timestamp())
    return since is not None and now.timestamp() - since >= ANSWERED_GRACE_SECS


def _heal_answered(repo: str, doc: dict[str, Any], waiting: list[dict[str, Any]], ok: Callable[[dict[str, Any]], bool],
                   gateway: Any, prio: Callable[[int], int], now: datetime, paused: bool, room: int,
                   stalled: list[int]) -> int:
    """Send on the flows parked on a fully answered batch. A flow that did not move after MAX_ANSWERED sends is
    added to `stalled`, which `run` owns and stores."""
    sent = 0
    answered = doc.setdefault("answered", {})
    failed: dict[str, dict[str, Any]] = doc.setdefault("failed", {})
    for item in waiting:
        issue = item.get("issue")
        path = _flow_path(repo, item)
        if path is None or not ok(item):
            continue
        assert isinstance(issue, int)
        if _held(repo, issue):
            continue
        batch = _answered_batch(path)
        if batch is None:
            continue
        key = str(batch.get("created") or "")
        entry = answered.get(str(issue), {}).get(key) or {}
        count = int(entry.get("count") or 0)
        start = parse_iso(batch.get("answered_at"))
        since = start.timestamp() if start is not None else _mtime(path / "questions.json")
        if not _grace_over(since, parse_iso(entry.get("last")), now):
            continue
        if count >= MAX_ANSWERED:
            stalled.append(issue)
            continue
        if paused or sent >= room or _driver_running(path):
            continue
        if _held(repo, issue):
            continue  # a hold placed since the snapshot
        res: Any = None
        try:
            res = gateway.drive_answered(repo, issue, priority=prio(issue))
        except Exception as exc:  # tried again next tick
            log.warning("tower: %s: sending #%d on failed: %s", repo, issue, exc_line(exc))
            _note_failed(failed, "answered_%s_%s" % (issue, key), now)
            continue
        if _sent(res):
            answered.setdefault(str(issue), {})[key] = {"count": count + 1, "last": _iso(now)}
            doc.setdefault("inflight", {})[str(issue)] = _iso(now)
            # Clear failure tracking on success
            fail_key = "answered_%s_%s" % (issue, key)
            failed.pop(fail_key, None)
            # Save after each send to isolate per-item errors
            try:
                atomic_write_json(_path(repo), doc)
            except Exception as exc:
                log.warning("tower: %s: could not persist heals after sending #%d on: %s", repo, issue, exc_line(exc))
            sent += 1
        elif not (isinstance(res, dict) and res.get("dry_run")):
            # Record failed send (not dry run and not sent)
            exit_code = res.get("exit") if isinstance(res, dict) else "unknown"
            stderr = res.get("stderr") if isinstance(res, dict) else ""
            msg = "exit %s" % exit_code
            if stderr:
                msg += ": " + " ".join(str(stderr).split()[:20])  # limit stderr output
            log.warning("tower: %s: sending #%d on failed: %s", repo, issue, msg)
            _note_failed(failed, "answered_%s_%s" % (issue, key), now)
    doc["failed"] = failed
    return sent


def _refresh_steps(repo: str, doc: dict[str, Any], cands: list[dict[str, Any]], ok: Callable[[dict[str, Any]], bool],
                   gateway: Any, now: datetime, paused: bool, sigs: Optional[dict[int, str]] = None) -> set[int]:
    """Re-read the issues of flows waiting on steps or at a merge gate, so ticked boxes and added steps show.

    Only adds steps (``gateway.step_sync``); it never completes or removes one. Each issue is re-read at most once
    per ``STEP_SYNC_SECS``, at most ``STEP_SYNC_MAX`` per run, longest waiting first. A failed read is retried after
    the same interval. `sigs` is each issue's steps signature as the snapshot read it: while it stays the same
    across reads the interval doubles (up to ``STEP_SYNC_BACKOFF_MAX`` times), and a change resets it, so a flow
    that waits for days costs few launches. Entries for flows that moved on are dropped. Returns the issues
    successfully re-read this run. Nothing is read while paused.
    """
    live: dict[int, dict[str, Any]] = {}
    for item in cands:
        issue = item.get("issue")
        if isinstance(issue, int) and issue not in live and ok(item):
            live[issue] = item
    keep = {str(i) for i in live}
    synced: dict[str, str] = doc.setdefault("step_synced", {})
    backoff: dict[str, dict[str, Any]] = doc.setdefault("step_backoff", {})
    for book in (synced, backoff):
        for key in [k for k in book if k not in keep]:
            book.pop(key, None)
    refreshed: set[int] = set()
    if paused:
        return refreshed
    due: list[tuple[float, int]] = []
    for issue in live:
        last = parse_iso(synced.get(str(issue)))
        sig = (sigs or {}).get(issue, "")
        entry = backoff.get(str(issue)) or {}
        if entry.get("sig") != sig:
            entry = {"sig": sig, "n": 0, "fresh": True}  # steps changed since the last read: base interval, and the
            # read that follows is not a repeat of an unchanged one
            backoff[str(issue)] = entry
        wait = STEP_SYNC_SECS * 2 ** min(int(entry.get("n") or 0), STEP_SYNC_BACKOFF_MAX)
        if last is None or not 0 <= (now - last).total_seconds() < wait:
            due.append((last.timestamp() if last is not None else 0.0, issue))
    due.sort()
    for _, issue in due[:STEP_SYNC_MAX]:
        was_read = str(issue) in synced
        synced[str(issue)] = _iso(now)
        entry = backoff.setdefault(str(issue), {"sig": (sigs or {}).get(issue, ""), "n": 0})
        fresh = bool(entry.pop("fresh", False))
        if was_read and not fresh:  # read again with the same signature as last time: wait longer next time
            entry["n"] = min(int(entry.get("n") or 0) + 1, STEP_SYNC_BACKOFF_MAX)
        try:
            res = gateway.step_sync(repo, issue)
        except Exception as exc:  # noted, retried after the same interval
            log.warning("tower: %s: step refresh of #%d failed: %s", repo, issue, exc_line(exc))
            res = None
        if _sent(res):
            refreshed.add(issue)
        else:
            entry["n"] = 0  # a failed read says nothing about the steps: retried at the base interval
            # A failed or timed-out read: the issue host may be down, so the rest wait for a later tick. A call that
            # raised (res is None) says nothing about the host, and a dry run is not a failure.
            if isinstance(res, dict) and not res.get("dry_run"):
                break
    return refreshed


def _resume_steps(repo: str, doc: dict[str, Any], items: list[dict[str, Any]], ok: Callable[[dict[str, Any]], bool],
                  gateway: Any, prio: Callable[[int], int], now: datetime, paused: bool, room: int,
                  refreshed: set[int], stalled: list[int]) -> int:
    """Send on a parked flow the inbox marks ``ready`` (nothing left for the person), like ``_heal_answered``: the
    same first-attempt grace (measured from the flow record's last change, which a step done by hand touches, so
    the person's own command gets first go), the same running-driver and hold checks, at most ``MAX_ANSWERED``
    tries, failed ones included, while it stays parked; then it is added to `stalled`."""
    sent = 0
    resumed: dict[str, dict[str, Any]] = doc.setdefault("steps_resumed", {})
    live = {str(item.get("issue")) for item in items if isinstance(item.get("issue"), int)}
    for key in [k for k in resumed if k not in live]:
        resumed.pop(key, None)
    for item in items:
        issue = item.get("issue")
        path = _flow_path(repo, item)
        if path is None or not isinstance(issue, int) or not ok(item) or not item.get("ready"):
            continue
        entry = resumed.get(str(issue)) or {}
        count = int(entry.get("count") or 0)
        if not _grace_over(_mtime(path / "state.json"), parse_iso(entry.get("last")), now):
            continue
        if count >= MAX_ANSWERED:
            stalled.append(issue)
            continue
        if issue in refreshed:
            continue  # a checklist just re-read may have new steps: judged next tick
        if paused or sent >= room or _held(repo, issue) or _driver_running(path):
            continue
        res: Any = None
        try:
            res = gateway.drive_answered(repo, issue, priority=prio(issue))
        except Exception as exc:  # tried again after the grace period
            log.warning("tower: %s: resuming #%d after steps failed: %s", repo, issue, exc_line(exc))
        if isinstance(res, dict) and res.get("dry_run"):
            continue
        resumed[str(issue)] = {"count": count + 1, "last": _iso(now)}
        if _sent(res):
            doc.setdefault("inflight", {})[str(issue)] = _iso(now)
            sent += 1
    return sent


def _sweep_epics(repo: str, doc: dict[str, Any], gateway: Any, now: datetime) -> None:
    sweeps = doc.setdefault("sweeps", {})
    for epic in sorted(set(epic_rulings.groups(repo).values())):
        try:
            group = epic_rulings.group_doc(repo, epic)
            if group is None:
                continue
            ledger = epic_rulings.epic_dir_path(repo, str(group["id"])) / "rulings.jsonl"
            if not ledger.is_file():
                continue
            version = epic_rulings.ledger_version(epic_rulings.read_rulings(repo, str(group["id"])))
            last = sweeps.get(str(epic)) or {}
            age = _secs_since(last.get("last"), now)
            # Check throttle first; only do read-only probe after throttle passes
            if last.get("version") == version and age is not None and 0 <= age < SWEEP_EVERY_SECS:
                continue
            # Read-only probe after throttle to avoid taking run lock unnecessarily every tick
            if not epic_matcher.unchecked(group):
                continue
            res = gateway.epic_sweep(repo, epic)
            if _sent(res):
                sweeps[str(epic)] = {"last": _iso(now), "version": version}
        except Exception as exc:  # one epic's trouble never stops the others
            log.warning("tower: %s: epic #%d sweep skipped: %s", repo, epic, exc_line(exc))


def run(repo: str, snap: dict[str, Any], rows: list[dict[str, Any]], gateway: Any, now: datetime,
        paused: bool, room: int, closed: frozenset[int] = frozenset()) -> int:
    """One heal pass over a fresh reader snapshot. Returns how many heals were sent (each takes a slot).
    ``closed``: the issues known to be closed, which lets the dependency stops waiting on them go on.

    Writes heals.json every call. The caller catches and logs whatever this raises.
    """
    doc = _clean(_load(repo))
    flows = [f for f in snap.get("flows") or [] if isinstance(f, dict)]
    ok = _eligible(rows, flows)
    effective = tickets.effective_priorities(rows)

    def prio(issue: int) -> int:
        v = effective.get(issue)
        return tickets.PRIORITY_DEFAULT if v is None else v

    busy = _inflight(doc, flows, now)
    room = max(0, room - busy)
    stops = [s for s in snap.get("stops") or [] if isinstance(s, dict)]
    waiting = [q for q in snap.get("questions") or [] if isinstance(q, dict)]
    steps_items = [h for h in snap.get("human_steps") or [] if isinstance(h, dict)]
    merge_cands = [{"issue": f.get("issue"), "flow": f.get("name")} for f in flows if f.get("status") == "merge_gate"]
    sigs = {f["issue"]: "%s/%s/%s" % (f.get("steps_total"), f.get("steps_done"), f.get("steps_open"))
            for f in flows if isinstance(f.get("issue"), int)}
    refreshed = _refresh_steps(repo, doc, steps_items + merge_cands, ok, gateway, now, paused, sigs)  # no slot
    stalled: list[int] = []  # the one list of stalled flows: both send-on heals add to it, and it is stored once
    sent = _heal_stops(repo, doc, stops, ok, gateway, prio, now, paused, room, closed)
    sent += _heal_answered(repo, doc, waiting, ok, gateway, prio, now, paused, room - sent, stalled)
    sent += _resume_steps(repo, doc, steps_items, ok, gateway, prio, now, paused, room - sent, refreshed, stalled)
    doc["stalled"] = stalled
    if not paused:
        _sweep_epics(repo, doc, gateway, now)
    doc["updated"] = _iso(now)
    atomic_write_json(_path(repo), doc)
    return sent + busy


def _inflight(doc: dict[str, Any], flows: list[dict[str, Any]], now: datetime) -> int:
    """Earlier sends whose driver has not taken over yet (newest flow still stopped or parked), for under
    INFLIGHT_SECS. Each still holds a slot: the flow is not counted as running, so without this the next
    tick could launch into it. Entries past the window, or whose flow moved on, are dropped."""
    status: dict[str, tuple[str, str]] = {}
    for f in flows:
        issue = f.get("issue")
        if isinstance(issue, int):
            key = (str(f.get("created") or ""), str(f.get("status") or ""))
            if str(issue) not in status or key > status[str(issue)]:
                status[str(issue)] = key
    kept: dict[str, str] = {}
    for issue, at in (doc.get("inflight") or {}).items():
        age = _secs_since(at, now)
        if age is not None and 0 <= age < INFLIGHT_SECS and status.get(issue, ("", ""))[1] in ("stopped",
                                                                                              "waiting_human"):
            kept[issue] = at
    doc["inflight"] = kept
    return len(kept)


# ---- Needs you ----------------------------------------------------------------------------------------

def _paused(repo: str) -> bool:
    try:
        control = read_json_strict(repo_dir(repo) / "control.json", {}, dict)
    except UnreadableJson:
        return True  # an unreadable pause record fails closed: nothing is hidden
    except ValueError:  # a bad repo name
        return False
    return bool(control.get("paused"))


def overlay(repo: str, snap: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The snapshot as Needs you should see it, given heals.json. Never raises; on trouble, ``snap`` as is.

    A pending stop is hidden while heals.json is fresh and the repo is not paused (so a stop is never lost
    when no orchestrator runs), except a broken merge (``score.is_broken_merge``), which always shows at once.
    An exhausted stop's reason says Tower will not retry. A stalled ticket's question entry becomes a stop entry
    saying it was answered but not resumed; it ages from the answer (``answered_at``), not from the question,
    and gets no quick-return bonus.
    """
    try:
        doc = _load(repo)
        if not doc:
            return snap
        age = _secs_since(doc.get("updated"), now)
        hide = {int(n) for n in doc.get("pending") or [] if isinstance(n, int)} \
            if age is not None and age <= FRESH_SECS and not _paused(repo) else set()
        stamps = doc.get("pending_stops")
        exhausted = doc.get("exhausted") or {}
        stalled = {n for n in doc.get("stalled") or [] if isinstance(n, int)}
        stops: list[dict[str, Any]] = []
        for item in snap.get("stops") or []:
            issue = item.get("issue")
            if issue in hide and (not isinstance(stamps, dict) or stamps.get(str(issue)) == _stamp(item)) \
                    and not score.is_broken_merge("stop", item.get("stage"), item.get("cls")):
                continue  # only the stop Tower judged pending: a newer stop or another flow's shows
            if isinstance(exhausted, dict) and exhausted.get(str(issue)) == item.get("cls"):
                item = dict(item, reason=("%s %s" % (item.get("reason") or "", EXHAUSTED_NOTE)).strip())
            stops.append(item)
        questions: list[dict[str, Any]] = []
        for item in snap.get("questions") or []:
            if item.get("issue") in stalled:
                entry = dict(item, cls="answered", reason=STALLED_REASON, cards=[], last_answer="")
                answered_at = item.get("answered_at")
                if isinstance(answered_at, str) and answered_at:
                    entry["since"] = answered_at
                    if "waiting_secs" in item:
                        moment = score.parse_moment(answered_at)
                        entry["waiting_secs"] = max(0.0, (now - moment).total_seconds()) if moment else 0.0
                stops.append(entry)
            else:
                questions.append(item)
        waiting_steps: list[dict[str, Any]] = []
        for item in snap.get("human_steps") or []:
            if item.get("issue") in stalled and item.get("ready"):
                stops.append(dict(item, cls="answered", reason=STEPS_STALLED_REASON))
            else:
                waiting_steps.append(item)
        stops.sort(key=lambda r: str(r.get("since") or ""))
        out = dict(snap, stops=stops, questions=questions)
        if "human_steps" in snap:
            out["human_steps"] = waiting_steps
        return out
    except Exception as exc:  # Needs you must still render
        log.warning("tower: %s: heals overlay skipped: %s", repo, exc_line(exc))
        return snap
