"""Tower per-repo orchestrator: consume commands, admit and launch tickets, record the timeline.

One orchestrator per repo, enforced by an flock on ``$TOWER_HOME/<repo>/orchestrator.lock`` (taken by
``acquire``/``run_forever``, never by ``tick``). Every flow3 call goes through the injected gateway
(``scripts.tower.flow3cli.Gateway``); the orchestrator never merges on its own, only a ``merge`` command
does. flow3 state is only ever read.

Command lifecycle (see ``commands``): each command is claimed (renamed into commands-running/) before
it is acted on, then finished with a status (ok, error, dry_run; expired and rejected never run). A
command left running by a crash is finished as an interrupted error on the next ``acquire``; it is
never replayed. Commands that call flow3 get ``receipts/<command id>.json``.

Liveness: while it holds the lock the orchestrator keeps ``<repo>/orchestrator.json``
(``pid``, ``running``, ``last_tick``, ``last_error``, ``last_tick_ms``, ``last_read_ms``, ``poll_secs``).
``liveness(repo)`` reads it; the API refuses commands for a repo with no live orchestrator.

Timings: ``run_forever`` appends one ``tick`` record per tick (even a tick that raises) to
``<repo>/timings.jsonl`` via ``timings.record``. A direct ``tick`` call writes no timing record.

Launches: a dry-run launch leaves the ticket queued. A failed launch is retried with backoff and the
ticket becomes ``launch_failed`` after ``tickets.MAX_LAUNCH_ATTEMPTS``; a launched ticket that shows
no flow within ``LAUNCH_GRACE_SECS`` counts as a failed attempt. The grace check, backoff and requeue
apply only to Tower-sourced rows (``source == "tower"``). The tickets live in flow3's registry,
``$FLOW3_HOME/<repo>/tickets.json`` (``scripts.flow3.tickets``).

Requirements: a queued ticket starts only when every issue it ``requires`` is met, meaning its flow is
``done`` or its issue's work is merged into the base branch (a closed issue without merged work stays blocked
unless ``deps.strict_closed`` is false). Merge checks for closed-unmerged or unverified requirements run at most
every few minutes, not on every pass. Issue states come from one batched lookup per tick (``issue_states``, by
default the repo's flow3 provider), asked only for requirements of live tickets that no done flow already
meets, epic issues, and the issues of flows waiting on the human (``WAITING_STATUSES``, so Needs you can set
a closed issue's card aside, #1394), and not at all when there are none. A failed lookup is logged and leaves those requirements unmet
(fail closed). The result is saved to ``$TOWER_HOME/<repo>/issue_states.json`` for the server, which never
calls GitHub itself (``saved_issue_states``).

Epics: a row with ``kind: "epic"`` is never launched. Each tick it goes ``queued`` -> ``ready_to_close``
once it has requirements and each is met or its issue is closed, merged or not (back again if one is neither), and ``done`` once its own issue is
seen closed. Only the ``close_epic`` command closes the issue (``close_issue``, by default the repo's
provider); Tower never closes one on its own.

Heals: each tick ``heals.run`` resumes ``limit`` and ``merge-contended`` stops after their cool-off, sends
on answered-but-parked flows, and starts epic sweeps (see ``scripts.tower.heals``). A heal takes a launch
slot. A heal failure is logged and never fails the tick.

Shutdown: the flow3 shutdown record (``scripts.flow3.shutdown``) is read every tick. While it is draining or
unreadable, nothing is launched, healed or resumed. While it is ``starting``, this repo's entries are settled
against their flows and the parked ones are resumed (``--auto``), sharing the free slots with new tickets in one
priority order. A pause holds back new tickets only, not these restarts. A resume that does not start within
``LAUNCH_GRACE_SECS`` is marked skipped. A dry run marks nothing.

Public API:
  Orchestrator(repo, repo_root, gateway, cfg, issue_states, close_issue)
    acquire() / release()            acquire raises store.LockBusy (one-line message) when held
    tick(now) -> {"consumed", "errors", "expired", "rejected", "launched", "dry_run_launches",
                  "done", "launch_errors"}
    run_forever(poll_secs=5, max_ticks=None)
  liveness(repo) -> {"alive", "last_tick", "last_error"}, plus "dry_run": True for a running dry run
  saved_issue_states(repo) -> {issue: "open" | "closed"}
  control_problem(repo) -> None, or one line saying why launches and automatic resumes are held (control.json is unreadable)

A bad control.json is never overwritten. Until it is repaired it holds launches, Tower's automatic resumes and
its sending-on of answered or steps-completed flows for that repo, as a pause does. Running flows carry on.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional, TypedDict, Union

from scripts.flow3 import agents, hold, questions, shutdown, stop_actions
from scripts.flow3.state import FlowDir
from scripts.flow3.tickets import occupies_slot
from scripts.workflow import check_queue

from . import addplan, commands, heals, precedents, reader, splitstart, tickets, timeline, timings
from .paths import repo_dir
from .store import LockBusy, UnreadableJson, atomic_write_json, locked, read_json, read_json_strict
from .util import exc_line, one_line, parse_iso

DEFAULT_MAX_RUNNING = 2
LAUNCH_GRACE_SECS = 300
# In live mode, record any flow dir that has no registry row every this many ticks (about 1 min at a
# 5 s poll). A flow started while the registry lock was held gets no row at creation; this recovers it.
BACKFILL_EVERY_TICKS = 12
GATEWAY_KINDS = ("resume", "release_resume", "commit_resume", "commit_release_resume", "reply", "answer_option", "merge",
                 "abandon", "signoff", "recheck", "resume_note", "raise_budget", "read_note", "say_note")
# Refused for a split parent: each of these resumes the flow.
RESUME_KINDS = ("resume", "release_resume", "commit_resume", "commit_release_resume", "resume_note")
# Flow statuses that may wait on the human; their issues' states are looked up each tick (#1394).
WAITING_STATUSES = ("stopped", "waiting_human", "merge_gate")
# How long a closed-unmerged or unverified requirement waits before its merge check runs again (#1197). A merged
# one is not checked again at all.
MERGE_RECHECK_MINUTES = 5
log = logging.getLogger("tower")


def _one_line(exc: BaseException) -> str:
    return exc_line(exc)


def _free_name(path: Path) -> Path:
    """``path`` if nothing exists there, else the first ``<path>.N`` (N from 1) that is free."""
    if not path.exists():
        return path
    n = 1
    while path.with_name("%s.%d" % (path.name, n)).exists():
        n += 1
    return path.with_name("%s.%d" % (path.name, n))


def lane_of_repo_key(repo_key: Optional[str], key: Any) -> Optional[str]:
    """The lane whose queue key is ``key`` for the repo key ``repo_key``, or None when ``key`` is not one of them."""
    if repo_key is None or not isinstance(key, str):
        return None
    return next((lane for lane in check_queue.LANES if check_queue.lane_key(repo_key, lane) == key), None)


def _proposal(stdout: Any) -> Optional[dict[str, Any]]:
    """`flow3 read-note`'s JSON as the receipt's proposal; None when it is not one, or names an unknown action."""
    try:
        got = json.loads(str(stdout or ""))
    except ValueError:
        return None
    if not isinstance(got, dict):
        return None
    action = got.get("action")
    if action is not None and not (isinstance(action, dict) and action.get("kind") in stop_actions.KINDS):
        return None
    return {"action": action, "heard": str(got.get("heard") or ""), "saved": got.get("saved") is True,
            "why": str(got.get("why") or "")}


def _gateway_error(res: Any) -> Optional[str]:
    """A one-line error for a gateway result with a non-zero, non-None exit, else None."""
    if not isinstance(res, dict):
        return None
    code = res.get("exit")
    if code is None or code == 0:
        return None
    detail = " ".join(str(res.get("stderr") or "").split())
    if res.get("timed_out"):
        return ("timeout: flow3 did not finish in time; it may still be working, so check the flow "
                "before sending this again")
    msg = "flow3 exited %s" % (code,)
    return "%s: %s" % (msg, detail[:2000]) if detail else msg


def _close_outcome(out: dict[str, Any]) -> dict[str, Any]:
    """``flow3 abandon --close-issue`` exits 0 when only the close failed; Tower must not show that as plain
    success."""
    raw = out.get("gateway")
    text = str(raw.get("stdout") or "") if isinstance(raw, dict) else ""
    for line in text.splitlines():
        if line.startswith("Issue #") and "could not be closed" in line:
            return dict(out, ok=False, error="The flow was put away, but %s" % line)
    return out


def _answer_text(answer: Any) -> str:
    """A display string for a card's answer (the receipt's ``answer`` is always a string)."""
    if answer is None:
        return ""
    if isinstance(answer, str):
        return answer
    if isinstance(answer, dict):
        for key in ("text", "option_id"):
            value = answer.get(key)
            if isinstance(value, str) and value:
                return value
        return ""
    return str(answer)


def _status_path(repo: str) -> Path:
    return repo_dir(repo) / "orchestrator.json"


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


def liveness(repo: str) -> dict[str, Any]:
    """{"alive", "last_tick", "last_error"} for ``repo``'s orchestrator, from orchestrator.json, plus
    ``"dry_run": True`` when the running orchestrator is a dry run.

    Alive means the file says running and its pid still exists. Never raises for a missing or
    corrupt file (that reads as not alive).
    """
    try:
        data = read_json(_status_path(repo), {})
    except OSError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    last_tick = data.get("last_tick")
    last_error = data.get("last_error")
    alive = bool(data.get("running")) and _pid_alive(data.get("pid"))
    out: dict[str, Any] = {"alive": alive,
                           "last_tick": last_tick if isinstance(last_tick, str) else None,
                           "last_error": last_error if isinstance(last_error, str) else None}
    if alive and data.get("dry_run") is True:
        out["dry_run"] = True
    return out


def control_problem_line(exc: UnreadableJson) -> str:
    """The one line saying why launches and automatic resumes are held, built from a bad control.json's error.
    Shared by control_problem, the `up` output and the start endpoint, so their text is identical."""
    return one_line("Cannot start new tickets: Tower cannot tell whether this repo is paused. %s "
                    "(moving it aside unpauses the repo)" % exc, 1000)


def control_problem(repo: str) -> Optional[str]:
    """None when the repo's control.json is missing or a valid object; else one line saying why launches and
    automatic resumes are held."""
    try:
        read_json_strict(repo_dir(repo) / "control.json", {}, dict)
    except UnreadableJson as exc:
        return control_problem_line(exc)
    return None


def _issue_states_path(repo: str) -> Path:
    return repo_dir(repo) / "issue_states.json"


def saved_issue_states(repo: str) -> dict[int, str]:
    """The issue states the orchestrator's last lookup saved: {issue: "open" | "closed"}.

    Empty for a missing or damaged file, or after a failed lookup. Never raises for a bad file.
    """
    try:
        doc = read_json(_issue_states_path(repo), {})
    except (OSError, ValueError):
        return {}
    raw = doc.get("states") if isinstance(doc, dict) else None
    out: dict[int, str] = {}
    for key, value in (raw.items() if isinstance(raw, dict) else ()):
        if str(key).isdigit() and value in ("open", "closed"):
            out[int(key)] = value
    return out


def _default_issue_states(repo_root: str) -> Callable[[list[int]], dict[int, str]]:
    """A lookup through the repo's flow3 provider (its flow.yaml picks local or GitHub)."""

    def lookup(numbers: list[int]) -> dict[int, str]:
        from scripts.flow3 import provider, repoconfig  # lazy: only a tick with requirements pays for it

        root = Path(repo_root)
        return provider.for_repo(root, repoconfig.load(root)).issue_states(numbers)

    return lookup


def saved_merge_evidence(repo: str) -> tuple[frozenset[int], dict[int, str], bool]:
    """The merge evidence the last lookup saved: (merged issues, {issue: reason a check failed}, strict).

    Defaults to (empty, {}, True) for a missing or damaged file. Never raises for a bad file.
    """
    default: tuple[frozenset[int], dict[int, str], bool] = (frozenset(), {}, True)
    try:
        doc = read_json(_issue_states_path(repo), {})
    except (OSError, ValueError):
        return default
    if not isinstance(doc, dict):
        return default
    raw_merged = doc.get("merged")
    merged = frozenset(n for n in (raw_merged if isinstance(raw_merged, list) else [])
                       if isinstance(n, int) and not isinstance(n, bool))
    raw_unverified = doc.get("unverified")
    unverified = {int(k): str(v) for k, v in (raw_unverified.items() if isinstance(raw_unverified, dict) else ())
                  if str(k).isdigit()}
    raw_strict = doc.get("strict")
    strict = raw_strict if isinstance(raw_strict, bool) else True
    return merged, unverified, strict


def _default_merge_evidence(repo_root: str) -> Callable[[list[int]], dict[str, Any]]:
    """Merge evidence for issues through the repo's flow3 provider and base branch (lazy imports)."""

    def check(numbers: list[int]) -> dict[str, Any]:
        from scripts.flow3 import merge_evidence, provider, repoconfig  # lazy: only a tick with closed requirements

        root = Path(repo_root)
        cfg = repoconfig.load(root)
        found = merge_evidence.merge_evidence(provider.for_repo(root, cfg), root, cfg.base, numbers)
        return {"merged": found["merged"], "unverified": found["unverified"]}

    return check


class _Lookup(TypedDict):
    states: dict[int, str]
    merged: frozenset[int]
    unverified: dict[int, str]
    strict: bool


def _default_close_issue(repo_root: str) -> Callable[[int], None]:
    """Close an issue through the repo's flow3 provider."""

    def close(number: int) -> None:
        from scripts.flow3 import provider, repoconfig  # lazy, as _default_issue_states

        root = Path(repo_root)
        provider.for_repo(root, repoconfig.load(root)).close_issue(number)

    return close


def _launch_held(repo: str, issue: int) -> bool:
    """True when a hold covers the ticket, or the hold store cannot be read (fail closed)."""
    try:
        return bool(hold.holds_for(repo, issue))
    except Exception:
        return True


def _agents_left(repo: str, issue: int) -> bool:
    """True when the flow still has agents running (or that cannot be told): resuming it would run beside them."""
    try:
        flow = FlowDir.find(repo, issue)
        return flow is not None and bool(agents.live(flow.path / "agents"))
    except Exception:
        return True


def _ran_since(flow: FlowDir, at: datetime) -> bool:
    """True when the flow's engine has moved it since ``at``. A driver start alone does not count: a refused
    resume records one too."""
    try:
        events = flow.events()
    except (OSError, ValueError):  # a torn last line: the next tick reads it again
        return False
    for event in events:
        if event.get("kind") in ("transition", "stage_start", "held"):
            when = parse_iso(event.get("ts"))
            if when is not None and when >= at:
                return True
    return False


def _git_head(worktree: Optional[str]) -> Optional[str]:
    if not worktree:
        return None
    try:
        proc = subprocess.run(["git", "-C", worktree, "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    head = proc.stdout.strip()
    return head if proc.returncode == 0 and head else None


class Orchestrator:
    def __init__(self, repo: str, repo_root: Union[str, Path], gateway: Any,
                 cfg: Optional[dict[str, Any]] = None,
                 issue_states: Optional[Callable[[list[int]], dict[int, str]]] = None,
                 close_issue: Optional[Callable[[int], None]] = None,
                 merge_evidence: Optional[Callable[[list[int]], dict[str, Any]]] = None,
                 strict_closed: Optional[bool] = None) -> None:
        self.dir = repo_dir(repo)  # validates the name; no I/O
        self.repo = repo
        self.repo_root = str(repo_root)
        self.gateway = gateway
        self.cfg: dict[str, Any] = dict(cfg or {})
        self.issue_states = issue_states if issue_states is not None else _default_issue_states(self.repo_root)
        self.close_issue = close_issue if close_issue is not None else _default_close_issue(self.repo_root)
        self.merge_evidence = merge_evidence if merge_evidence is not None else _default_merge_evidence(self.repo_root)
        self._strict_override = strict_closed  # for tests; None reads flow.yaml
        # Closed-unmerged and unverified merge checks: when each was last run, and its last unverified reason.
        # Not saved: a restart re-checks once (#1197).
        self._merge_checked: dict[int, datetime] = {}
        self._merge_reason: dict[int, str] = {}
        self._lock: Optional[contextlib.ExitStack] = None
        self._flows: list[dict[str, Any]] = []
        self.last_read_ms: Optional[float] = None
        self.last_flow_count: Optional[int] = None
        self._ticks_run = 0  # ticks run by run_forever on this instance (drives BACKFILL_EVERY_TICKS)
        # issue -> (failed restart attempts, when to try again); in memory, so a restarted Tower tries afresh
        # issue -> (shutdown record id, failed attempts, retry not before); a count of another record is ignored
        self._restart_failures: dict[int, tuple[str, int, datetime]] = {}
        # The last bad control.json line logged, so a file that stays bad is logged once, not every tick.
        self._logged_control_problem: Optional[str] = None

    # ---- the one-per-repo lock ----------------------------------------------------------------------
    def acquire(self) -> None:
        """Hold an exclusive non-blocking flock on <repo>/orchestrator.lock until release().

        Raises ``LockBusy`` with a one-line message when another orchestrator holds it. On success,
        commands left running by a crash are finished as interrupted and orchestrator.json says running.
        """
        if self._lock is not None:
            return
        stack = contextlib.ExitStack()
        try:
            stack.enter_context(locked(self.dir / "orchestrator.lock", blocking=False))
        except LockBusy:
            stack.close()
            raise LockBusy("another orchestrator is already running for repo %s" % self.repo) from None
        self._lock = stack
        for cid in commands.recover_running(self.repo):
            log.warning("tower: %s: command %s was interrupted by a restart; not retried", self.repo, cid)
        if getattr(self.gateway, "dry_run", False) is True:
            log.info("tower: %s: dry run, ticket registry migration skipped until a --live start", self.repo)
        else:
            try:
                self._migrate_registry()
            except Exception as exc:
                log.warning("tower: %s: ticket registry migration failed: %s", self.repo, _one_line(exc))
        self.last_read_ms = None
        self.last_flow_count = None
        self._write_status(running=True, pid=os.getpid(), last_error=None, last_tick_ms=None,
                           last_read_ms=None, poll_secs=None, dry_run=self._dry(),
                           last_tick=datetime.now(timezone.utc).isoformat())  # live from the start, before a tick

    def _migrate_registry(self) -> None:
        """Import the pre-#675 ``$TOWER_HOME/<repo>/tickets.json`` and any unrecorded flows.

        Runs at every live start (``acquire`` skips it in dry run, so a dry run writes nothing under
        ``$FLOW3_HOME``); ``tickets.backfill`` is idempotent. When the legacy path and the registry
        are the same file (``TOWER_HOME`` and ``FLOW3_HOME`` point at one directory) nothing is
        imported or renamed. The legacy file is renamed only after a successful import of a readable
        list, so a corrupt legacy file is never renamed (flows are still backfilled). The rename never
        overwrites an earlier ``tickets.json.migrated``: it takes the first free ``.migrated.N`` name.
        """
        legacy = repo_dir(self.repo) / "tickets.json"
        try:
            same = legacy.resolve() == tickets.registry_path(self.repo).resolve()
        except OSError:
            same = False
        existed = False
        rows: list[Any] = []
        if same:
            log.warning("tower: %s: legacy tickets.json is the live registry; nothing to import", self.repo)
        else:
            try:
                data = json.loads(legacy.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as exc:
                log.warning("tower: %s: legacy tickets.json is unreadable, not imported: %s", self.repo,
                            _one_line(exc))
            else:
                if isinstance(data, list):
                    rows, existed = list(data), True
                else:
                    log.warning("tower: %s: legacy tickets.json is not a JSON list, not imported", self.repo)
        result = tickets.backfill(self.repo, rows)
        if existed:
            target = _free_name(legacy.with_name("tickets.json.migrated"))
            try:
                os.rename(legacy, target)
            except OSError as exc:
                log.warning("tower: %s: legacy tickets.json was imported but not renamed to %s: %s",
                            self.repo, target.name, _one_line(exc))
        for key, what in (("skipped", "legacy tickets not imported (a Tower row already existed)"),
                          ("merged", "legacy tickets merged onto rows flow3 had recorded"),
                          ("invalid", "legacy rows with a bad shape skipped, at positions"),
                          ("failed", "unreadable flow dirs not backfilled")):
            items = result.get(key) or []
            if items:
                shown = ", ".join("#%s" % i if key in ("skipped", "merged") else str(i) for i in items)
                log.warning("tower: %s: %s: %s", self.repo, what, shown)

    def release(self) -> None:
        if self._lock is not None:
            with contextlib.suppress(OSError):
                self._write_status(running=False)
            self._lock.close()
            self._lock = None

    def _write_status(self, **changes: Any) -> None:
        try:
            current = read_json(_status_path(self.repo), {})
        except OSError:
            current = {}
        doc = dict(current) if isinstance(current, dict) else {}
        doc.update(changes)
        atomic_write_json(_status_path(self.repo), doc)

    # ---- control.json -------------------------------------------------------------------------------
    def _control(self) -> dict[str, Any]:
        return read_json_strict(self.dir / "control.json", {}, dict)  # UnreadableJson propagates: never overwritten

    def _write_control(self, paused: bool) -> None:
        current = self._control()
        want = dict(current)
        want.update(paused=bool(paused), repo_root=self.repo_root)
        if want != current or not (self.dir / "control.json").exists():
            atomic_write_json(self.dir / "control.json", want)

    # ---- flows --------------------------------------------------------------------------------------
    def _flow_for(self, issue: int, refresh: bool = False) -> Optional[dict[str, Any]]:
        """The newest readable flow row for ``issue``, from this tick's snapshot (or a fresh one)."""
        flows = reader.snapshot(self.repo)["flows"] if refresh else self._flows
        rows = [f for f in flows if f.get("issue") == issue and f.get("status") != "unreadable"]
        if not rows:
            return None if refresh else self._flow_for(issue, refresh=True)
        return max(rows, key=lambda f: (str(f.get("created") or ""), str(f.get("name") or "")))

    def _flow_path(self, issue: int, refresh: bool = False) -> Optional[Path]:
        """The directory of the issue's newest flow; None when it has none, or its name is not a plain one."""
        flow = self._flow_for(issue, refresh=refresh)
        name = str(flow.get("name") or "") if flow is not None else ""
        if not name or "/" in name or name in (".", ".."):
            return None
        return reader._home() / self.repo / name

    def _questions(self, issue: int, refresh: bool = False) -> list[dict[str, Any]]:
        """The cards of the issue's questions.json (read-only); [] when there is none."""
        path = self._flow_path(issue, refresh=refresh)
        if path is None:
            return []
        try:
            batch = read_json(path / "questions.json", None)
        except OSError:
            return []
        if not isinstance(batch, dict):
            return []
        return [c for c in batch.get("cards") or [] if isinstance(c, dict)]

    # ---- commands -----------------------------------------------------------------------------------
    def _gw(self, call: Callable[..., Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
        res = call(*args, **kwargs)
        err = _gateway_error(res)
        return {"ok": err is None, "error": err, "gateway": _jsonable(res)}

    def _receipt(self, cid: str, kind: str, issue: int, out: dict[str, Any],
                 cards: Optional[list[dict[str, Any]]] = None, output: str = "",
                 entries: Optional[list[dict[str, str]]] = None,
                 proposal: Optional[dict[str, Any]] = None) -> None:
        raw = out.get("gateway")
        gw: dict[str, Any] = raw if isinstance(raw, dict) else {}
        status, detail = commands.status_of_result(out)
        atomic_write_json(self.dir / "receipts" / ("%s.json" % cid),
                          {"command": cid, "kind": kind, "issue": issue, "status": status,
                           "ok": bool(out.get("ok")), "error": detail if status == "error" else None,
                           "dry_run": bool(gw.get("dry_run")), "cards": cards or [],
                           **({"output": output} if output else {}),
                           **({"entries": entries} if entries else {}),
                           **({"proposal": proposal} if proposal else {})})
        out["receipt"] = cid

    def _resume_note(self, issue: int, text: str, priority: int) -> dict[str, Any]:
        """Resume with a note (#1398): `flow3 say` the note, then resume. A held ticket, and a resume flow3 would
        refuse (busy, uncommitted files, a git operation, an unchanged tree), are refused before the note is saved,
        so a refused resume leaves no direction behind; a failed say does not resume."""
        if _launch_held(self.repo, issue):
            return {"ok": False, "error": "#%d is held; release it before resuming" % issue}
        checked = self._gw(self.gateway.resume_check, self.repo, issue)
        if not checked.get("ok"):
            return {"ok": False, "error": "the note was not saved, because the flow cannot be resumed now: %s"
                    % checked.get("error"), "gateway": checked.get("gateway")}
        said = self._gw(self.gateway.say, self.repo, issue, text)
        if not said.get("ok"):
            return {"ok": False, "error": "the note was not saved, so the flow was not resumed: %s" % said.get("error"),
                    "gateway": said.get("gateway")}
        out = self._gw(self.gateway.resume, self.repo, issue, priority=priority)
        out["say"] = said.get("gateway")
        return out

    def _read_note(self, cid: str, issue: int, text: str, from_suggestion: bool = False) -> dict[str, Any]:
        """Read words typed on a stop card (#1398). The receipt carries flow3's proposal, which the page shows with a
        confirm button; no action is run here. When flow3 cannot read them (busy, timed out, no stop), they are saved
        with `flow3 say`, so they are not lost. Words that started as the card's suggestion are the exception (#1420):
        those are never saved without a confirmed action."""
        flag = {"from_suggestion": True} if from_suggestion else {}
        out = self._gw(self.gateway.read_note, self.repo, issue, text, **flag)
        proposal: Optional[dict[str, Any]] = None
        if out.get("ok") and not (out.get("gateway") or {}).get("dry_run"):
            proposal = _proposal((out.get("gateway") or {}).get("stdout"))
        if proposal is None and not (out.get("gateway") or {}).get("dry_run"):
            why = str(out.get("error") or "flow3 gave no reading")
            if from_suggestion:
                proposal = {"action": None, "heard": "", "saved": False,
                            "why": "Your words were not read (%s). Nothing was saved, because the text started from "
                                   "the model's suggestion." % why}
                self._receipt(cid, "read_note", issue, out, proposal=proposal)
                return out
            out = self._gw(self.gateway.say, self.repo, issue, text)
            if out.get("ok"):
                proposal = {"action": None, "heard": "", "saved": True, "why": "Your words were not read (%s)." % why}
            else:
                out["error"] = "your words were not read (%s) and not saved: %s" % (why, out.get("error"))
        self._receipt(cid, "read_note", issue, out, proposal=proposal)
        return out

    def _reply(self, cid: str, issue: int, text: str, priority: int) -> dict[str, Any]:
        before = [c for c in self._questions(issue) if c.get("status") == "open"]
        try:
            out = self._gw(self.gateway.reply, self.repo, issue, text, priority=priority)
        except Exception as exc:  # the receipt is still written, so the human sees what happened
            out = {"ok": False, "error": _one_line(exc)}
        current = self._questions(issue, refresh=True)
        after = {str(c.get("id")): c for c in current}
        cards = []
        for c in before:
            now = after.get(str(c.get("id")), {})
            answered = now.get("status") == "answered"
            question = c.get("decision") or c.get("question") or ""
            cards.append({"card": c.get("id"), "question": question, "before": "open",
                          "after": "answered" if answered else "open",
                          "answer": _answer_text(now.get("answer")) if answered else ""})
        self._receipt(cid, "reply", issue, out, cards, entries=self._reply_entries(issue, before, current))
        return out

    def _reply_entries(self, issue: int, before: list[dict[str, Any]],
                       after: list[dict[str, Any]]) -> list[dict[str, str]]:
        """How each card's answer was taken (questions.reply_entries). [] when it cannot be worked out: the receipt
        is written either way."""
        path = self._flow_path(issue)
        if path is None:
            return []
        try:
            return questions.reply_entries(FlowDir(path), before, after)
        except Exception as exc:
            log.warning("could not say how the reply to #%s was taken: %s", issue, _one_line(exc))
            return []

    def _check_merge(self, p: dict[str, Any]) -> None:
        """Refuse a merge decision that no longer matches the flow it was made for.

        Both `flow` and `head` in the payload are optional. `flow` is the flow dir name
        the decision was made for; if it is given and the issue's current flow has a
        different name, the merge is refused. `head` is the commit the human looked at
        (flow3's ship.head). A missing head skips the commit check. When present, head
        matches when the worktree HEAD starts with it (validate requires at least 7 hex
        chars). The check proves the branch had not moved before the decision was
        handled. It does not prove the merged commit equals it, since base may be merged in.

        Every refusal raises a ValueError ending in 'decide again', except a missing flow
        ('no flow found for #N') and an unreadable worktree ('cannot read the head commit ...').
        A refused merge never reaches gateway.merge.
        """
        issue = p["issue"]
        flow = self._flow_for(issue, refresh=True)
        if flow is None:
            raise ValueError("no flow found for #%s" % issue)
        want = p.get("flow")
        if want and flow.get("name") != want:
            raise ValueError("the flow for #%s is now %s, not %s; decide again" % (issue, flow.get("name"), want))
        if flow.get("status") != "merge_gate":
            raise ValueError("#%s is not at its merge gate (now %s/%s); decide again"
                             % (issue, flow.get("stage"), flow.get("status")))
        head = p.get("head")
        if head and p["action"] == "merge":
            actual = _git_head(reader.worktree_path(flow))
            if actual is None:
                raise ValueError("cannot read the head commit of #%s's worktree to check it" % issue)
            if not actual.startswith(head):
                raise ValueError("#%s's branch moved to %s since the decision (was %s); decide again"
                                 % (issue, actual[:12], head[:12]))

    def _dry(self) -> bool:
        return bool(getattr(self.gateway, "dry_run", False))

    def _close_epic(self, issue: int) -> dict[str, Any]:
        """Close a ready epic's issue and mark its row done; only on the human's command. A dry run records only."""
        row = next((t for t in tickets.load(self.repo) if t["issue"] == issue), None)
        if row is None or row.get("kind") != "epic" or row.get("state") != "ready_to_close":
            return {"ok": False, "error": "#%d is not an epic that is ready to close" % issue}
        if self._dry():
            return {"ok": True, "error": None, "gateway": {"dry_run": True}}
        try:
            self.close_issue(issue)
        except Exception as exc:  # the row stays ready_to_close
            return {"ok": False, "error": _one_line(exc)}
        tickets.set_state(self.repo, issue, "done")
        return {"ok": True, "error": None}

    def _update_epics(self, rows: list[dict[str, Any]], flows: list[dict[str, Any]],
                      states: dict[int, str], *, merged: frozenset[int] = frozenset(),
                      unverified: Optional[dict[int, str]] = None, strict: bool = True) -> list[int]:
        """Move epic rows between queued, ready_to_close and done. Returns the epics now done.

        An epic is ready when each requirement is met or its issue is closed, merged or not: a sub-issue closed as
        won't-do is finished work for the epic, though a ticket that requires it still waits (the launch step's
        rule, tickets.requirement_status). A requirement whose state could not be looked up counts as unmet.
        """
        done: list[int] = []
        for tk in rows:
            state = tk.get("state")
            if tk.get("kind") != "epic" or state in ("done", "removed"):
                continue
            issue = tk["issue"]
            if states.get(issue) == "closed":
                tickets.set_state(self.repo, issue, "done")
                done.append(issue)
                continue
            links = tickets.requirement_status(tk.get("requires") or [], flows, states, rows=rows,
                                               merged=merged, unverified=unverified, strict=strict)
            ready = bool(links) and all(link["met"] or states.get(link["issue"]) == "closed" for link in links)
            if state == "queued" and ready:
                tickets.set_state(self.repo, issue, "ready_to_close")
            elif state == "ready_to_close" and not ready:
                tickets.set_state(self.repo, issue, "queued")
        return done

    def _check_move(self, p: dict[str, Any]) -> dict[str, Any]:
        """Move one waiting check through ``check_queue.move`` (the queue owns the edit). A dry run records only."""
        if self._dry():
            return {"ok": True, "error": None, "gateway": {"dry_run": True}}
        root = Path(self.repo_root)
        lane = lane_of_repo_key(check_queue.queue_key(root), p["key"])
        if lane is None:
            return {"ok": False, "error": "that check is not in this repo's queue"}
        try:
            res = check_queue.move(p["key"], p["ticket"], p["enqueued"], p["to"],
                                   fallback_limit=check_queue.resolve_lane_limit(root, lane).value)
        except ValueError as exc:
            return {"ok": False, "error": _one_line(exc)}
        if not res.ok:
            return {"ok": False, "error": check_queue.MOVE_REASONS.get(res.reason, res.reason)}
        return {"ok": True, "error": None, "position": res.position, "crossed_band": res.crossed_band}

    def _check_limit(self, p: dict[str, Any]) -> dict[str, Any]:
        """Set the per-repo check limit when nothing above it would shadow the file. A dry run records only."""
        if self._dry():
            return {"ok": True, "error": None, "gateway": {"dry_run": True}}
        root = Path(self.repo_root)
        state = check_queue.limit_state(root)
        if not state.editable:
            return {"ok": False, "error": "the limit is read-only here: %s" % state.reason}
        try:
            check_queue.write_repo_limit(root, p["value"])
        except ValueError as exc:
            return {"ok": False, "error": _one_line(exc)}
        return {"ok": True, "error": None, "value": p["value"]}

    def _make_rule(self, cid: str, p: dict[str, Any]) -> dict[str, Any]:
        """Add a stated rule to an epic group's ledger through flow3, with a receipt.

        Refused (with a receipt) when the issue is not in that epic's group, or the text is blank.
        """
        issue, epic, text = p["issue"], p["epic"], str(p["text"]).strip()
        try:
            group = heals.group_of(self.repo, issue)
            if not text:
                out: dict[str, Any] = {"ok": False, "error": "a rule needs some words"}
            elif group is not None and group.get("split"):
                out = {"ok": False, "error": "#%d is in a split group, which cannot take a rule" % issue}
            elif group is None or group.get("epic") != epic:
                out = {"ok": False, "error": "#%d is not in epic #%d's group" % (issue, epic)}
            else:
                out = self._gw(self.gateway.epic_rule, self.repo, epic, text)
        except Exception as exc:  # the receipt is still written, so the human sees what happened
            out = {"ok": False, "error": _one_line(exc)}
        self._receipt(cid, "make_rule", issue, out)
        return out

    def _start_split(self, cid: str, issue: int) -> dict[str, Any]:
        """Turn a finished split parent into an epic over its parts, queueing the open ones. Writes a receipt.

        ``queued`` lists only the parts whose row is now a queued Tower row. A part already running, done or
        failed to launch keeps its state and is not queued again, so it is left out of ``queued``. Closed parts
        are not queued either; they are in ``skipped``.
        """
        try:
            plan = splitstart.plan(self.repo, issue, addplan.provider_for(self.repo))
            if plan["error"]:
                out: dict[str, Any] = {"ok": False, "error": plan["error"]}
            else:
                tickets.convert_split(self.repo, plan["parent"], plan["title"], plan["parts"],
                                      children=plan["children"])
                now_rows = {r.get("issue"): r for r in tickets.load(self.repo)}
                queued = [p["issue"] for p in plan["parts"]
                          if (now_rows.get(p["issue"]) or {}).get("state") == "queued"
                          and (now_rows.get(p["issue"]) or {}).get("source") == "tower"]
                out = {"ok": True, "error": None, "queued": queued, "skipped": plan["skipped"]}
        except Exception as exc:  # the receipt is still written, so the human sees what happened
            out = {"ok": False, "error": _one_line(exc)}
        self._receipt(cid, "start_split", issue, out)
        return out

    def _hold_command(self, cid: str, kind: str, p: dict[str, Any]) -> dict[str, Any]:
        """Place or lift a hold through the gateway, with a receipt. A failure is recorded, never raised."""
        scope, target = p["scope"], p.get("target")
        try:
            if kind == "hold":
                out = self._gw(self.gateway.hold, self.repo, scope, target, p.get("reason") or "",
                               say=p.get("say"))
            else:
                out = self._gw(self.gateway.release, self.repo, scope, target)
        except Exception as exc:  # the receipt is still written, so the human sees what happened
            out = {"ok": False, "error": _one_line(exc)}
        gw = out.get("gateway")
        printed = str(gw.get("stdout") or "") if isinstance(gw, dict) else ""
        # The end of what the CLI printed says what resumed, what is still held and which messages failed.
        self._receipt(cid, kind, target or 0, out, output="\n".join(printed.strip().splitlines()[-10:])[-1000:])
        return out

    def _not_fit_command(self, cid: str, kind: str, p: dict[str, Any]) -> dict[str, Any]:
        """Run anyway or remove a not_fit flow through flow3, with a receipt. flow3 does the refusing.

        A refusal from flow3 (a stale hash, a flow that is not stopped as not_fit) is a non-zero exit, so it
        is recorded as an error receipt, never raised.
        """
        issue = p["issue"]
        try:
            if kind == "run_anyway":
                prio = tickets.priority_of(self.repo, issue)
                out = self._gw(self.gateway.run_anyway, self.repo, issue, p["text_sha"], priority=prio)
            else:
                out = self._gw(self.gateway.remove_not_fit, self.repo, issue)
        except Exception as exc:  # the receipt is still written, so the human sees what happened
            out = {"ok": False, "error": _one_line(exc)}
        self._receipt(cid, kind, issue, out)
        return out

    def _step_command(self, cid: str, kind: str, p: dict[str, Any]) -> dict[str, Any]:
        """Mark, drop, reopen or confirm a human step through flow3, with a receipt. flow3 does the refusing.

        A pasted result goes to flow3 on stdin only. The receipt and the command result keep neither the
        result nor stdin: _jsonable keeps only argv, exit, stdout, stderr, dry_run and timed_out.
        """
        issue = p["issue"]
        if p["repo"] != self.repo:
            out: dict[str, Any] = {"ok": False, "error": "that step command is for another repo"}
        else:
            try:
                if kind == "step_done":
                    out = self._gw(self.gateway.step_done, self.repo, issue, p["step"], p.get("result"))
                elif kind == "step_drop":
                    out = self._gw(self.gateway.step_drop, self.repo, issue, p["step"], p["reason"],
                                   outcome=p.get("outcome"))
                elif kind == "step_reopen":
                    out = self._gw(self.gateway.step_reopen, self.repo, issue, p["step"])
                else:
                    out = self._gw(self.gateway.step_confirm, self.repo, issue, p["keep"], p["build"])
            except Exception as exc:  # the receipt is still written, so the human sees what happened
                out = {"ok": False, "error": _one_line(exc)}
        self._receipt(cid, kind, issue, out)
        return out

    def _handle(self, cmd: dict[str, Any]) -> dict[str, Any]:
        kind, p, cid = cmd.get("kind"), cmd.get("payload") or {}, str(cmd.get("id"))
        commands.validate(kind, p)
        repo = self.repo
        if kind == "add":
            requires = p["requires"] if "requires" in p else p.get("depends_on")  # a pre-#783 payload
            tickets.add(repo, p["issue"], p["title"], p.get("priority"),
                        requires or [], related=p.get("related") or [],
                        requires_source=p.get("requires_source"), kind=p.get("kind"))
        elif kind == "set_priority":
            tickets.set_priority(repo, p["issue"], p["priority"])
        elif kind == "set_requires":
            tickets.set_requires(repo, p["issue"], p["requires"])
        elif kind == "close_epic":
            return self._close_epic(p["issue"])
        elif kind == "start_split":
            return self._start_split(cid, p["issue"])
        elif kind == "requeue":
            tickets.requeue(repo, p["issue"])
        elif kind == "pause":
            self._write_control(bool(p["paused"]))
        elif kind == "retire_precedent":
            precedents.set_retired(repo, p["decision_key"], bool(p["retired"]))
        elif kind == "check_move":
            return self._check_move(p)
        elif kind == "check_limit":
            return self._check_limit(p)
        elif kind == "make_rule":
            return self._make_rule(cid, p)
        elif kind in ("hold", "release"):
            return self._hold_command(cid, kind, p)
        elif kind in ("run_anyway", "remove_not_fit"):
            return self._not_fit_command(cid, kind, p)
        elif kind in commands.STEP_KINDS:
            return self._step_command(cid, kind, p)
        elif kind in GATEWAY_KINDS:
            issue = p["issue"]
            if kind in RESUME_KINDS and tickets.issue_flow_status(repo, issue) == "split":
                out = {"ok": False, "error": "#%d was split; press Start on its card in Tower" % issue}
                self._receipt(cid, str(kind), issue, out)
                return out
            prio = tickets.priority_of(repo, issue)
            if kind == "reply":
                return self._reply(cid, issue, p["text"], prio)
            try:
                if kind == "read_note":
                    return self._read_note(cid, issue, p["text"], p.get("from_suggestion") is True)
                if kind == "resume":
                    out = self._gw(self.gateway.resume, repo, issue, priority=prio)
                elif kind == "abandon":
                    # Put away (#1394): flow3 refuses a live driver, a changed flow and an unconfirmed one
                    close = {"close_issue": True} if p.get("close_issue") is True else {}
                    out = self._gw(self.gateway.abandon, repo, issue, yes=p.get("yes") is True,
                                   expect=p.get("expect") or "", drop_steps=p.get("drop_steps") is True, **close)
                    if close and out.get("ok"):
                        out = _close_outcome(out)
                elif kind == "signoff":  # #1290: answers the issues flow3 wants to file; the flow is not resumed
                    out = self._gw(self.gateway.signoff, repo, issue, p["followups"])
                elif kind == "recheck":  # #1398: flow3 refuses a held or unstopped flow, as resume does
                    out = self._gw(self.gateway.recheck, repo, issue)
                elif kind == "resume_note":
                    out = self._resume_note(issue, p["text"], prio)
                elif kind == "raise_budget":  # validate() refused it unless a person confirmed the amount
                    out = self._gw(self.gateway.raise_budget, repo, issue, float(p["usd"]))
                elif kind == "say_note":
                    out = self._gw(self.gateway.say, repo, issue, p["text"])
                elif kind == "commit_resume":
                    out = self._gw(self.gateway.commit_resume, repo, issue, priority=prio)
                elif kind == "release_resume":
                    out = self._gw(self.gateway.release_resume, repo, issue, priority=prio)
                elif kind == "commit_release_resume":
                    out = self._gw(self.gateway.commit_release_resume, repo, issue, priority=prio)
                elif kind == "answer_option":
                    out = self._gw(self.gateway.answer_option, repo, issue, p["card"], p["option"], priority=prio)
                else:
                    self._check_merge(p)
                    # flow3 checks the approved head again under the merge lock; the check above can go stale.
                    expect = {"expect_head": p["head"]} if p["action"] == "merge" and p.get("head") else {}
                    if p.get("followups"):
                        expect["followups"] = p["followups"]
                    out = self._gw(self.gateway.merge, repo, issue, p["action"], p.get("notes") or "",
                                   priority=prio, **expect)
            except Exception as exc:
                out = {"ok": False, "error": _one_line(exc)}
            self._receipt(cid, str(kind), issue, out)
            return out
        else:  # validate() refuses unknown kinds; kept for safety
            raise ValueError("unknown command kind: %r" % (kind,))
        return {"ok": True, "error": None}

    def _consume(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {"consumed": [], "errors": [], "expired": [], "rejected": []}
        while True:
            cmd = commands.claim_one(self.repo)
            if cmd is None:
                return out
            cid = str(cmd.get("id"))
            if cmd.get("status") in ("expired", "rejected"):
                out[str(cmd["status"])].append(cid)
                log.warning("tower: %s: command %s %s: %s", self.repo, cid, cmd["status"], cmd.get("detail"))
                continue
            try:
                result = self._handle(cmd)
            except Exception as exc:
                result = {"ok": False, "error": _one_line(exc)}
            try:
                commands.complete(self.repo, cid, result)
            except Exception as exc:
                log.error("tower: %s: could not finish command %s: %s", self.repo, cid, _one_line(exc))
                continue
            out["consumed"].append(cid)
            if not result.get("ok"):
                out["errors"].append(cid)

    # ---- the loop -----------------------------------------------------------------------------------
    def _max_running(self) -> int:
        try:
            return int(self.cfg.get("max_running", DEFAULT_MAX_RUNNING))
        except (TypeError, ValueError):
            return DEFAULT_MAX_RUNNING

    def _strict_closed(self) -> bool:
        """``deps.strict_closed`` from flow.yaml (default True). The constructor's override wins; any error reads
        as True, so a closed issue must still prove its work is merged (fail closed)."""
        if self._strict_override is not None:
            return bool(self._strict_override)
        try:
            from scripts.flow3 import repoconfig  # lazy, as _default_issue_states

            return bool(repoconfig.load(Path(self.repo_root)).deps_strict_closed)
        except Exception:
            return True

    def _lookup_states(self, rows: list[dict[str, Any]], flows: list[dict[str, Any]],
                       now: datetime) -> _Lookup:
        """One batched issue-state lookup for the requirements of live tickets no done flow meets, the epics,
        the issue each dependency stop waits on (heals.py resumes it once that is closed), the issue of every flow
        that waits on the human (stopped, waiting or at the merge gate), and the issue of every ticket in
        launch_failed, so Needs you can set finished work aside without a GitHub call of its own (#1394). A failed
        launch whose issue is closed is finished work, not a launch to requeue. Then (when strict) merge evidence
        for the requirements found closed.

        Also asks for each unfinished split parent (a flow with a non-empty ``split_into``, whose registry
        row is not done): its own issue and its parts. A parent whose saved state is ``closed`` is asked
        about alone, its parts left out; it stays asked about, so a reopened parent is seen, and its parts are
        asked about again on the next tick. Parts wanted for another reason (a live row's requires) are asked
        about as before. A missing or unreadable saved file counts as nothing known.

        No call when there are none. A raised state lookup is logged and returns cached result briefly (back
        off, do not demote). A raised merge lookup marks the closed requirements unverified, except those the
        saved doc already lists as merged and that have not been reopened. The result, or the error, is saved for
        the server when it differs from what is saved.
        """
        done_flow = {f.get("issue") for f in flows if f.get("status") == "done"}
        done_rows = {r.get("issue") for r in rows if r.get("state") == "done"}
        epics = {r.get("issue") for r in rows if r.get("kind") == "epic"}
        try:
            saved_doc = read_json(_issue_states_path(self.repo), {})
            saved = saved_doc.get("states") if isinstance(saved_doc, dict) else None
            saved = saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            saved = {}
        closed_saved = {int(k) for k, v in saved.items() if str(k).isdigit() and v == "closed"}
        wanted: set[int] = set()
        requirements: set[int] = set()
        for tk in rows:
            if tk.get("state") in ("done", "removed"):
                continue
            reqs = [n for n in tk.get("requires") or [] if isinstance(n, int) and not isinstance(n, bool)]
            wanted.update(n for n in reqs if n not in done_flow)
            requirements.update(reqs)
            if tk.get("kind") == "epic" or tk.get("state") == "launch_failed":
                wanted.add(tk["issue"])  # an epic closed elsewhere is done; a failed launch closed elsewhere is too
        for f in flows:
            kids = f.get("split_into")
            parent = f.get("issue")
            if not isinstance(kids, list) or not kids or not isinstance(parent, int) or parent in done_rows:
                continue
            targets = [parent] if parent in closed_saved else [parent, *kids]
            for n in targets:
                if isinstance(n, int) and not isinstance(n, bool) and n not in done_flow:
                    wanted.add(n)
        # A split parent's flow stays stopped for good, so once its row is done it is not asked about again.
        wanted.update(f["issue"] for f in flows if f.get("status") in WAITING_STATUSES
                      and isinstance(f.get("issue"), int) and not isinstance(f.get("issue"), bool)
                      and not (f.get("split_into") and f["issue"] in done_rows))
        wanted.update(f["waiting_on"] for f in flows if f.get("status") == "stopped"
                      and isinstance(f.get("waiting_on"), int))
        states: dict[int, str] = {}
        error: Optional[str] = None
        if wanted:
            try:
                got = self.issue_states(sorted(wanted))
                states = {int(k): str(v) for k, v in (got or {}).items()
                          if int(k) in wanted and v in ("open", "closed")}
            except Exception as exc:  # fail closed: reuse cached result briefly (back off, don't demote)
                error = _one_line(exc)
                log.warning("tower: %s: issue state lookup failed; reusing cached result: %s", self.repo, error)
                # Reuse the previous successful result to avoid demoting ready epics
                try:
                    current = read_json(_issue_states_path(self.repo), {})
                    if isinstance(current, dict) and "states" in current:
                        cached = current.get("states") or {}
                        states = {int(k): v for k, v in cached.items()
                                  if int(k) in wanted and v in ("open", "closed")}
                except (OSError, ValueError):
                    pass  # no cached result; states stays empty (fail closed)
        try:
            current = read_json(_issue_states_path(self.repo), {})
        except (OSError, ValueError):
            current = {}
        previous_merged, _, _ = saved_merge_evidence(self.repo)
        # The setting only matters for a closed requirement, and reading it starts git, so it is read only then.
        strict = self._strict_closed() if any(states.get(n) == "closed" for n in requirements) \
            else self._strict_override is not False
        # A saved merge is carried forward only while the issue is not looked up as open: a reopened requirement
        # (incomplete fix or revert) is no longer met, in Tower or in the worktree step (#1197).
        merged: set[int] = {n for n in previous_merged if states.get(n) != "open"}
        unverified: dict[int, str] = {}
        # Forget checks for issues that are no longer closed or no longer required.
        for n in list(self._merge_checked):
            if states.get(n) != "closed" or n not in requirements or n in merged:
                self._merge_checked.pop(n, None)
                self._merge_reason.pop(n, None)
        if strict:
            need = {n for n in requirements
                    if states.get(n) == "closed" and n not in done_flow and n not in done_rows
                    and n not in epics and n not in merged}
            # A closed-unmerged or unverified issue is checked again only after a cool-off of a few minutes (#1197).
            cool = timedelta(minutes=MERGE_RECHECK_MINUTES)
            need = {n for n in need if n not in self._merge_checked or now - self._merge_checked[n] >= cool}
            # Carry the last unverified reason forward for the issues not checked on this pass.
            for n in requirements:
                if n in need or n in merged or states.get(n) != "closed":
                    continue
                if n in self._merge_reason:
                    unverified.setdefault(n, self._merge_reason[n])
            if need:
                try:
                    got_ev = self.merge_evidence(sorted(need)) or {}
                    merged.update(int(n) for n in got_ev.get("merged") or []
                                  if isinstance(n, int) and not isinstance(n, bool))
                    unverified.update({int(k): str(v) for k, v in (got_ev.get("unverified") or {}).items()
                                       if int(k) in need and int(k) not in merged})
                except Exception as exc:  # a failed check is unverified, never merged or closed-unmerged
                    reason = _one_line(exc)
                    log.warning("tower: %s: merge evidence lookup failed: %s", self.repo, reason)
                    unverified.update({n: reason for n in need if n not in merged})
                for n in need:
                    self._merge_checked[n] = now
                    if n in unverified:
                        self._merge_reason[n] = unverified[n]
                    else:
                        self._merge_reason.pop(n, None)
                for n in list(unverified):
                    if n in merged:
                        unverified.pop(n)
        merged_sorted = sorted(merged)
        doc = {"states": {str(k): v for k, v in sorted(states.items())}, "error": error,
               "merged": merged_sorted, "unverified": {str(k): v for k, v in sorted(unverified.items())},
               "strict": strict}
        if not isinstance(current, dict) or {k: current.get(k) for k in doc} != doc:
            try:
                atomic_write_json(_issue_states_path(self.repo),
                                  dict(doc, checked=now.astimezone(timezone.utc).isoformat()))
            except OSError as exc:
                log.warning("tower: %s: could not save issue states: %s", self.repo, _one_line(exc))
        return {"states": states, "merged": frozenset(merged), "unverified": unverified, "strict": strict}

    # ---- restarts after a shutdown ------------------------------------------------------------------
    def _with_driver(self, row: dict[str, Any]) -> dict[str, Any]:
        """The flow row, marked alive when it is running and a just-launched driver has no run lock yet."""
        name = str(row.get("name") or "")
        if row.get("status") != "running" or row.get("alive", True) is not False:
            return row
        if not name or "/" in name or name in (".", ".."):
            return row
        return dict(row, alive=True) if shutdown.driver_live(reader._home() / self.repo / name) else row

    def _settle_entry(self, entry: shutdown.Entry, now: datetime) -> tuple[str, str, bool]:
        """What one recorded flow is now: (entry status, skip reason, driver live)."""
        flow = FlowDir.find(self.repo, entry.issue)
        if flow is None:
            if entry.status == "skipped":
                return entry.status, entry.reason, False
            return "skipped", "its flow no longer exists", False
        state = flow.flow_state()
        if state.status == "done":
            return "resumed", "", False
        held = state.status == "stopped" and state.stop is not None and state.stop.cls == "held"
        live = shutdown.driver_live(flow.path)
        if live and not held:
            return "resumed", "", True
        moved_on = not held and state.status != "running"  # it has reached another stop or wait
        if entry.status == "sent":
            if live:
                return "sent", "", True
            if moved_on:
                return "resumed", "", False
            at = parse_iso(entry.sent_at)
            ran = at is not None and _ran_since(flow, at)
            if _launch_held(self.repo, entry.issue) or (held and ran):
                return "pending", "", False  # parked again: no slot, and sent again once uncovered
            if ran:
                return "resumed", "", False
            if at is not None and (now - at).total_seconds() <= LAUNCH_GRACE_SECS:
                return "sent", "", False
            return "skipped", "resume did not start", False
        if entry.status == "pending" and not live and moved_on:
            what = state.status
            if state.status == "stopped" and state.stop is not None:
                what = "stopped (%s)" % state.stop.cls
            return "skipped", "it has moved on and is now %s" % what, False
        return entry.status, entry.reason, live

    def _restart_failure(self, issue: int, record_id: str) -> Optional[tuple[int, datetime]]:
        """(failed attempts, retry not before) of this issue under this shutdown record, or None."""
        failed = self._restart_failures.get(issue)
        return None if failed is None or failed[0] != record_id else (failed[1], failed[2])

    def _settle_shutdown(self, record: shutdown.Record, now: datetime) -> tuple[list[int], int]:
        """Bring this repo's recorded flows up to date (phase ``starting``). A dry run writes nothing.

        Returns the issues that may be resumed now (pending, no live driver, not held) and the number of
        sent resumes still waiting for their driver.
        """
        restarts: list[int] = []
        waiting = 0
        for entry in record.entries:
            if entry.repo != self.repo:
                continue
            if entry.status == "resumed":
                self._restart_failures.pop(entry.issue, None)  # resumed by hand, say: its failures are over
                continue
            try:
                if not self._dry() and FlowDir.find(self.repo, entry.issue) is None:
                    shutdown.forget(self.repo, entry.issue)  # there is no flow left to report on
                    self._restart_failures.pop(entry.issue, None)
                    continue
                status, reason, live = self._settle_entry(entry, now)
                if status != entry.status and not self._dry():
                    shutdown.mark(self.repo, entry.issue, status, reason, now=now)
            except Exception as exc:  # one broken flow must not stop the others; its entry is left as it is
                log.warning("tower: %s: could not check parked flow #%d: %s", self.repo, entry.issue,
                            _one_line(exc))
                if entry.status == "sent":
                    waiting += 1
                continue
            if status != "pending":
                self._restart_failures.pop(entry.issue, None)
            if status == "sent":
                waiting += 1
            elif status == "pending" and not live and not _launch_held(self.repo, entry.issue):
                failed = self._restart_failure(entry.issue, record.id)
                if failed is not None and now < failed[1]:
                    continue  # backing off: it takes no slot
                if _agents_left(self.repo, entry.issue):
                    log.warning("tower: %s: #%d is not resumed while its old agents run; see `flow3 startup`",
                                self.repo, entry.issue)
                    continue
                restarts.append(entry.issue)
        return restarts, waiting

    def _restart(self, issue: int, priority: int, now: datetime, record_id: str) -> None:
        """Resume one parked flow and record the outcome on its entry. A dry run records nothing."""
        if _launch_held(self.repo, issue) or _agents_left(self.repo, issue):
            return  # held, a shutdown began, or old agents showed up since the pick: it stays pending
        res: Any = None
        err: Optional[str]
        try:
            res = self.gateway.resume(self.repo, issue, priority=priority, auto=True)  # not a human answer
            err = _gateway_error(res)
        except Exception as exc:
            err = _one_line(exc)
        if self._dry() or (isinstance(res, dict) and res.get("dry_run")):
            return
        if err is not None:
            log.warning("tower: %s: restart of #%d failed: %s", self.repo, issue, err)
            if _launch_held(self.repo, issue):
                return  # refused because it is held now: it stays pending, and this counts as no attempt
            if "resume refused" not in err:  # anything but the flow's own refusal (a busy flow, say) may pass
                attempts = (self._restart_failure(issue, record_id) or (0, now))[0] + 1
                if attempts < tickets.MAX_LAUNCH_ATTEMPTS:
                    delay = min(tickets.BACKOFF_BASE_SECS * 2 ** (attempts - 1), tickets.BACKOFF_MAX_SECS)
                    self._restart_failures[issue] = (record_id, attempts, now + timedelta(seconds=delay))
                    return
        self._restart_failures.pop(issue, None)
        try:
            if err is None:
                shutdown.mark(self.repo, issue, "sent", now=now)
            else:
                shutdown.mark(self.repo, issue, "skipped", err, now=now)
        except Exception as exc:  # the next tick settles the entry from the flow itself
            log.warning("tower: %s: could not record the restart of #%d: %s", self.repo, issue, _one_line(exc))

    def tick(self, now: datetime) -> dict[str, Any]:
        """One pass: timeline, commands, done tickets, launches. See the module docstring."""
        self.last_read_ms = None
        self.last_flow_count = None
        read_total = 0.0

        t0 = timings.clock()
        snap = reader.snapshot(self.repo)
        read_total += timings.clock() - t0
        flows = [f for f in snap.get("flows") or [] if isinstance(f, dict)]
        self.last_flow_count = len([f for f in flows if f.get("status") != "unreadable"])
        self._flows = flows
        timeline.observe(self.repo, [f for f in flows if f.get("status") != "unreadable"], now)

        try:
            self._write_control(bool(self._control().get("paused", False)))
        except UnreadableJson as exc:
            text = _one_line(exc)
            if text != self._logged_control_problem:  # once per distinct problem, not every tick
                self._logged_control_problem = text
                log.warning("tower: %s: control.json not rewritten: %s", self.repo, text)
        else:
            self._logged_control_problem = None
        consumed = self._consume()

        # Commands may have changed nothing on disk in flow3, but re-read so done/launch see fresh state.
        t1 = timings.clock()
        fresh = reader.snapshot(self.repo)
        second = fresh.get("flows") or []
        read_total += timings.clock() - t1
        self.last_read_ms = timings.elapsed_ms(0.0, read_total)  # set only after both reads finish, summed
        flows = [f for f in second
                 if isinstance(f, dict) and f.get("status") != "unreadable"]
        self._flows = flows
        by_issue: dict[int, list[dict[str, Any]]] = {}
        for f in flows:
            if isinstance(f.get("issue"), int):
                by_issue.setdefault(f["issue"], []).append(f)

        done: list[int] = []
        launch_errors: list[dict[str, Any]] = []
        for tk in tickets.load(self.repo):
            if tk.get("state") in ("done", "removed") or tk.get("kind") == "epic":
                continue  # an epic finishes when its issue closes (_update_epics), not with a flow
            if any(f.get("status") == "done" for f in by_issue.get(tk["issue"], [])):
                tickets.set_state(self.repo, tk["issue"], "done")
                done.append(tk["issue"])
            elif tk.get("state") == "launched" and tickets.source_of(tk) == "tower" and tk["issue"] not in by_issue:
                at = parse_iso(tk.get("launched_at"))
                if at is not None and (now - at).total_seconds() > LAUNCH_GRACE_SECS:
                    late = "no flow appeared within %ds of the launch" % LAUNCH_GRACE_SECS
                    tickets.launch_failed(self.repo, tk["issue"], late, now)
                    launch_errors.append({"issue": tk["issue"], "error": late})

        launched: list[int] = []
        dry: list[int] = []
        rows = tickets.load(self.repo)
        look = self._lookup_states(rows, flows, now)
        states = look["states"]
        merged, unverified, strict = look["merged"], look["unverified"], look["strict"]
        # Re-read after the lookup (it may take up to its timeout): another writer may have launched or
        # removed a ticket, or added a requirement the lookup was not asked about (unknown, so unmet).
        rows = tickets.load(self.repo)
        done += self._update_epics(rows, flows, states, merged=merged, unverified=unverified,
                                   strict=strict)  # not a launch, so a pause does not hold it
        try:
            paused = bool(self._control().get("paused", False))
        except UnreadableJson:
            paused = True  # an unknown pause fails closed, as an unreadable shutdown record does
        # Exclude epics from unseen: they're never launched like normal tickets, only moved to ready/done by _update_epics
        unseen = sum(1 for tk in rows if tk.get("state") == "launched" and tickets.source_of(tk) == "tower"
                     and tk["issue"] not in by_issue and tk.get("kind") != "epic")
        # A shutdown that is draining, or whose record cannot be read, stops everything (fail closed).
        record: Optional[shutdown.Record] = None
        stopping = False
        try:
            record = shutdown.load()
        except shutdown.ShutdownError as exc:
            log.warning("tower: %s: %s", self.repo, _one_line(exc))
            stopping = True
        else:
            # A cancelled shutdown begun again keeps its record id, so draining or no record drops the counts.
            if record is None or record.phase == "draining":
                self._restart_failures.clear()
        if record is not None and record.phase == "draining":
            stopping = True
        restarts: list[int] = []
        waiting = 0  # resumes already sent whose driver has not taken over: each holds a slot
        if record is not None and record.phase == "starting":
            restarts, waiting = self._settle_shutdown(record, now)
            # Settling may have seen drivers take over since the last read: count slots from what is true now.
            flows = [f for f in reader.snapshot(self.repo).get("flows") or []
                     if isinstance(f, dict) and f.get("status") != "unreadable"]
        flows = [self._with_driver(f) for f in flows]
        healed = 0
        closed = frozenset(n for n, st in states.items() if st == "closed")
        try:  # runs while paused too: it then sends nothing but still writes heals.json
            running = sum(1 for f in flows if occupies_slot(f))
            healed = heals.run(self.repo, fresh, rows, self.gateway, now, paused or stopping,
                               self._max_running() - running - unseen - waiting, closed)
        except Exception as exc:  # a heal failure never fails the tick
            log.warning("tower: %s: heal pass failed: %s", self.repo, _one_line(exc))
        # A pause holds new tickets back, not the flows a shutdown parked.
        if not stopping and (not paused or restarts):
            # Held tickets are left out before the slot cap, so they cannot starve the ones behind them.
            held = frozenset(tk["issue"] for tk in rows
                             if tk.get("state") == "queued" and _launch_held(self.repo, tk["issue"]))
            pick = tickets.next_to_launch(rows, flows,
                                          max(0, self._max_running() - unseen - healed - waiting), now=now,
                                          closed=closed, exclude=held, restarts=restarts,
                                          launch_new=not paused, merged=merged, unverified=unverified,
                                          strict=strict)
            effective = tickets.effective_priorities(rows)
            for issue in pick.get("resume", []):  # only ever non-empty with a starting record
                assert record is not None
                self._restart(issue, effective.get(issue, tickets.PRIORITY_DEFAULT), now, record.id)
            for tk in pick["launch"]:
                res: Any = None
                err: Optional[str]
                if _launch_held(self.repo, tk["issue"]):
                    continue  # a held ticket is never launched; it stays queued, not launched or failed
                try:
                    res = self.gateway.run_detached(self.repo_root, tk["issue"], tk.get("title") or "",
                                                    effective[tk["issue"]], repo=self.repo)
                    err = _gateway_error(res)
                except Exception as exc:
                    err = _one_line(exc)
                if err is not None:  # retried with backoff, then launch_failed
                    tickets.launch_failed(self.repo, tk["issue"], err, now)
                    launch_errors.append({"issue": tk["issue"], "error": err})
                    continue
                if isinstance(res, dict) and res.get("dry_run"):
                    dry.append(tk["issue"])  # nothing ran: the ticket stays queued
                    continue
                tickets.mark_launched(self.repo, tk["issue"], now)
                launched.append(tk["issue"])

        if self._lock is not None:
            self._write_status(last_tick=now.astimezone(timezone.utc).isoformat())
        return {"consumed": consumed["consumed"], "errors": consumed["errors"],
                "expired": consumed["expired"], "rejected": consumed["rejected"], "launched": launched,
                "dry_run_launches": dry, "done": done, "launch_errors": launch_errors}

    def _periodic_backfill(self) -> None:
        """Record a backfill row for each flow dir with no registry row (live mode only). Never raises
        for a busy, corrupt or unwritable registry: it is logged and the next pass retries."""
        if getattr(self.gateway, "dry_run", False) is True:
            return
        try:
            tickets.backfill(self.repo)
        except Exception as exc:  # a failed backfill must never fail the tick
            log.warning("tower: %s: ticket registry backfill skipped: %s", self.repo, _one_line(exc))

    def run_forever(self, poll_secs: float = 5, max_ticks: Optional[int] = None,
                    stop: Optional[threading.Event] = None) -> None:
        """acquire(), then tick repeatedly (sleeping poll_secs between); release on return.

        A tick that raises is logged and recorded as ``last_error`` in orchestrator.json; the loop
        goes on. ``KeyboardInterrupt`` and ``SystemExit`` still end it.
        """
        self.acquire()
        try:
            n = 0
            while (max_ticks is None or n < max_ticks) and not (stop is not None and stop.is_set()):
                start = timings.clock()
                try:
                    self.tick(datetime.now(timezone.utc))
                except Exception as exc:
                    msg = _one_line(exc)
                    log.exception("tower: %s: tick failed", self.repo)
                    with contextlib.suppress(Exception):
                        self._write_status(last_error=one_line(msg),
                                           last_error_at=datetime.now(timezone.utc).isoformat())
                finally:
                    ms = timings.elapsed_ms(start, timings.clock())
                    timings.record(self.repo, timings.KIND_TICK, ms, self.last_flow_count,
                                   read_ms=self.last_read_ms)
                    with contextlib.suppress(Exception):
                        self._write_status(last_tick_ms=ms, last_read_ms=self.last_read_ms,
                                           poll_secs=poll_secs)
                n += 1
                self._ticks_run += 1
                if self._ticks_run % BACKFILL_EVERY_TICKS == 0:
                    self._periodic_backfill()
                if max_ticks is not None and n >= max_ticks:
                    break
                if stop is not None:
                    stop.wait(poll_secs)
                else:
                    time.sleep(poll_secs)
        finally:
            self.release()


def _jsonable(res: Any) -> Any:
    """A gateway result trimmed to JSON-safe fields for the command result."""
    if not isinstance(res, dict):
        return None
    keep = ("argv", "exit", "stdout", "stderr", "dry_run", "timed_out")
    return {k: res[k] for k in keep if k in res}


__all__ = ["Orchestrator", "DEFAULT_MAX_RUNNING", "LAUNCH_GRACE_SECS", "control_problem", "liveness",
           "saved_issue_states", "saved_merge_evidence"]
