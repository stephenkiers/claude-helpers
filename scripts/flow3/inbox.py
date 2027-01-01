"""
The inbox (PLAN.md section 10): every flow's state, cost and elapsed time, and everything that is
waiting for the human, grouped as questions, merge gates and stops. Each section is sorted by the Needs You
score (`scripts/flow3/score.py`), highest first, with the shared tie-breakers.

`collect` gathers plain data (what `inbox --json` prints); `render` turns it into text.

Read-only notes: `flow_entry`, `build_row` and `item_for` only read a flow; they never write.
`is_running` (and so `flow_row` and `collect`) creates `.run.lock` in each flow it probes.
`collect` walks the flows through `FlowDir.all`, which creates directories under the flow home.

Who calls what: `collect` uses `flow_entry` (which runs `build_row` then `item_for`). Tower
(`scripts/tower/reader.py`) uses `build_row` and `item_for` separately. Both use `unreadable_row` for a
bad flow. Their inputs
differ on purpose: `alive` is supplied by the caller (`collect` and `flow_row` probe every flow with
`is_running`; Tower probes only running flows, F25), and Tower reads events tolerantly (`reader._events`
skips a bad line) while `collect` uses the strict `FlowDir.events`. Tower keeps its own directory walk,
read-only liveness probe and tolerant event reader.
"""

import re
from datetime import datetime, timezone
from typing import Any, Callable, Container, Dict, List, Mapping, Optional, Sequence, Tuple

from scripts.flow3 import (agents, budget_raise, dead_driver, hold, human_steps, mainsweep, paths, put_away, questions,
                           recheck, record, reply_state, score, shutdown, signoff, state, stop_actions, stop_card,
                           stop_copy, tickets)
from scripts.flow3.split_status import finished_split
from scripts.flow3.types import HUMAN_ANSWER
from scripts.flow3.state import FlowDir
from scripts.workflow.fsutil import LockHeld, nonblocking_flock

DRIVER = "python3 -m scripts.flow3"
_HEAD_RE = re.compile(r"[0-9a-f]{7,64}")  # used with fullmatch: a trailing newline does not pass


def is_running(flow: FlowDir) -> bool:
    """True when a live process holds the flow's run lock (the engine takes it while driving)."""
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            return False
    except LockHeld:
        return True
    except OSError:
        return False


def is_busy(flow: FlowDir, status: Optional[str] = None) -> bool:
    """True when the flow is executing: its status is running, or a live process holds its run lock.

    Safe for read-only callers: it never creates the lock file.
    """
    status = status or flow.flow_state().status
    return status == "running" or ((flow.path / ".run.lock").exists() and is_running(flow))


parse_ts = record.parse_ts


def unreadable_row(name: str, repo: str, exc: BaseException, source: Optional[str] = None) -> Dict[str, Any]:
    """The row for a flow that could not be read: the error on one line, at most 300 characters.

    This is the only unreadable-row shape: {name, repo, status: 'unreadable', error}. A caller that knows
    what failed to read passes `source`; the row then also has `unreadable` (exception class and source)
    and `issue` (from the flow's name, 0 when it has none).
    """
    msg = " ".join(("%s: %s" % (type(exc).__name__, exc)).split()) or type(exc).__name__
    row: Dict[str, Any] = {"name": name, "repo": repo, "status": "unreadable", "error": msg[:300]}
    if source is not None:
        match = re.match(r"^(\d+)-", name)
        row.update(issue=int(match.group(1)) if match else 0,
                   unreadable="%s reading %s" % (type(exc).__name__, source))
    return row


def fmt_secs(secs: float) -> str:
    """A short duration: 45s, 12m, 3h05m."""
    total = int(max(0, secs))
    if total < 90:
        return "%ds" % total
    if total < 3600:
        return "%dm" % (total // 60)
    return "%dh%02dm" % (total // 3600, (total % 3600) // 60)


def last_ts(events: List[Dict[str, Any]], kind: str) -> str:
    """The ts of the last event of that kind that has a ts; '' when there is none."""
    for row in reversed(events):
        if row.get("kind") == kind and row.get("ts"):
            return str(row["ts"])
    return ""


def last_human_answer(events: Sequence[Mapping[str, Any]], at: str) -> str:
    """The ts of the latest human_answer event at or before `at`; '' when there is none or `at` does not parse.
    Times are compared parsed, not as strings."""
    limit = score.parse_moment(at)
    if limit is None:
        return ""
    best = ""
    best_at = None
    for row in events:
        if row.get("kind") != HUMAN_ANSWER:
            continue
        when = score.parse_moment(row.get("ts"))
        if when is None or when > limit:
            continue
        if best_at is None or when >= best_at:
            best, best_at = str(row.get("ts")), when
    return best


def blocked_view(raw: Any, released: Any = None) -> Optional[Dict[str, Any]]:
    """The stop's blocked record with only the known string and list fields kept, or None when absent.
    `released` is the stop's released list: the view's `released` is true when every blocked file is already in
    it, so the release is not offered again (the CLI stop screen hides it the same way; #915)."""
    if not isinstance(raw, dict):
        return None
    out: Dict[str, Any] = {}
    for key in ("needs", "what", "said", "log", "log_tail"):
        if isinstance(raw.get(key), str):
            out[key] = raw[key]
    files = raw.get("files")
    out["files"] = [f for f in files if isinstance(f, str)] if isinstance(files, list) else []
    done = {f for f in released if isinstance(f, str)} if isinstance(released, list) else set()
    out["released"] = bool(out["files"]) and set(out["files"]) <= done
    return out


def last_refusal(tried: Any) -> Optional[str]:
    """The latest 'resume refused' note on a stop's tried list, or None: why the last resume was refused."""
    if not isinstance(tried, list):
        return None
    refusals = [t for t in tried if isinstance(t, str) and t.startswith(record.REFUSAL_PREFIX)]
    return refusals[-1] if refusals else None


def split_into(doc: Dict[str, Any], st: Any) -> List[int]:
    """The tickets a flow was split into (its `split` stop), in filing order; [] for any other flow."""
    if not finished_split(st.status, st.stop.cls if st.stop is not None else None):
        return []
    plan = (doc.get("data") or {}).get("plan")
    filed = ((plan or {}).get("split") or {}).get("filed") if isinstance(plan, dict) else None
    return [int(r["number"]) for r in filed or [] if isinstance(r, dict) and isinstance(r.get("number"), int)]


def build_row(flow: FlowDir, events: List[Dict[str, Any]],
              alive: Callable[[FlowDir, str], bool]) -> Dict[str, Any]:
    """One flow's summary row, built from an events list already read by the caller.

    Reads state.json once. Never reads events.jsonl, so `events` is the only source of cost and
    activity. `alive` is called once with the flow and its status.
    """
    doc = flow.load()
    st = state.flow_state_of(doc)
    created = parse_ts(doc.get("created"))
    last = parse_ts(events[-1].get("ts")) if events else None
    elapsed = (last - created).total_seconds() if created and last else 0.0
    soft = None
    for row in events:
        if row.get("kind") == "budget_soft":
            soft = row
    out: Dict[str, Any] = {
        "unsigned": len(signoff.open_in(doc)),
        "split_into": split_into(doc, st),
        "name": flow.name, "repo": str(doc.get("repo") or ""), "issue": int(doc.get("issue") or 0),
        "title": str(doc.get("title") or ""), "stage": st.stage, "status": st.status,
        "review_round": st.review_round, "sendbacks": st.sendbacks,
        "cost_usd": round(state.cost_of(events), 4), "elapsed_secs": round(elapsed, 1),
        "created": str(doc.get("created") or ""),
        "last_activity": str(events[-1].get("ts")) if events else "",
        "alive": alive(flow, st.status),
        "over_soft_budget": bool(doc.get("budget_soft_noted")) or soft is not None,
        "soft_usd": soft.get("soft_usd") if soft else None,
    }
    try:
        if human_steps.load(flow).steps_only:  # a steps-only finish: no build, no pull request
            out["steps_only"] = True
    except human_steps.StepError:
        pass  # the row stays; item_for and the steps view name the corrupt record
    return out


def steps_view(flow: FlowDir) -> Optional[Dict[str, Any]]:
    """The flow's human-steps view, or None when it has none. A corrupt human steps record gives
    {"error": <one line naming that record>}, never an exception: one bad record must not hide the flow or be
    reported as a bad state.json."""
    try:
        return human_steps.view(flow)
    except human_steps.StepError as exc:
        return {"error": "the human steps record is corrupt: " + " ".join(str(exc).split())[:300]}


def item_for(flow: FlowDir, row: Dict[str, Any], events: List[Dict[str, Any]],
             now: Optional[datetime] = None) -> Optional[Tuple[str, Dict[str, Any]]]:
    """The inbox item for a flow waiting on the human, as (kind, dict); None for any other status.

    kind is 'human_steps' (a waiting_human flow parked on its steps, or whose steps panel waits), 'questions'
    (waiting_human), 'merge_gates' (merge_gate) or 'stops' (stopped, or a `running` flow
    whose driver died: see `dead_driver`; `now`, default the current time, dates that rule's grace period).
    A merge gate carries the shipped head (None unless it looks like a commit sha) and its steps view, which is
    None when it has no steps. A stop carries
    its blocked record and the worktree's uncommitted files, read with git.
    Every kind carries `put_away_info` (the dict from `put_away.summary`). Questions and human steps items also
    carry `followups` and `waited_on_by`, as merge gates do.
    Read-only: never writes under the flow home.
    """
    base = {"flow": row["name"], "repo": row["repo"], "issue": row["issue"], "title": row["title"],
            "stage": row["stage"]}
    if row["status"] == "waiting_human":
        try:
            book = human_steps.load(flow)
        except human_steps.StepError:
            return ("human_steps", _steps_item(flow, row, events, base))  # shown with the record's error, not hidden
        if book.parked is not None or book.proposal is not None:
            return ("human_steps", _steps_item(flow, row, events, base))
        batch = questions.open_batch(flow)
        item: Dict[str, Any] = dict(base)
        item.update(put_away_info=put_away.summary(flow), followups=signoff.public_rows(flow),
                    waited_on_by=waited_on_by(row))
        if batch is None:
            # No batch: the arrival is a guess, so no quick-return bonus (last_answer '').
            item.update(since=last_ts(events, "park") or row["last_activity"], cards=[], markdown="",
                        note="parked, but no open question batch is recorded", last_answer="", answered_at="")
        else:
            cards = [c for c in batch.get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]
            if cards:  # a reply on file that did not release the flow says why (#984)
                note = reply_state.unreleased_reason(
                    str(batch.get("created") or ""), [str(c.get("id") or "") for c in cards],
                    reply_state.replies_on_file(flow.path)) or ""
            else:
                note = "every question is answered; the flow continues when the answer is sent"
            arrived = str(batch.get("created") or "")
            item.update(since=arrived or row["last_activity"], cards=cards,
                        markdown=questions.render_md(batch), note=note,
                        last_answer=last_human_answer(events, arrived) if arrived else "",
                        answered_at=str(batch.get("answered_at") or ""))
        return ("questions", item)
    if row["status"] == "merge_gate":
        item = dict(base)
        head = flow.data("ship").get("head")
        gate_at = last_ts(events, "merge_gate")
        item.update(since=gate_at or row["last_activity"],
                    last_answer=last_human_answer(events, gate_at) if gate_at else "",
                    created=row["created"],
                    see="%s gate %d" % (DRIVER, row["issue"]),
                    head=head if isinstance(head, str) and _HEAD_RE.fullmatch(head) else None,
                    steps=steps_view(flow), followups=signoff.public_rows(flow), waited_on_by=waited_on_by(row),
                    put_away_info=put_away.summary(flow))
        return ("merge_gates", item)
    if row["status"] == "stopped":
        stop = record.read_stop(flow) or {}
        followups = signoff.public_rows(flow)
        if stop.get("cls") == "split" and not followups:
            # Finished on purpose: its sub-tickets carry the work. It has no merge gate, so it shows only while issues
            # it found wait for a yes (#1290).
            return None
        item = dict(base)
        stop_event_at = last_ts(events, "stop")
        stopped_at = stop_event_at or row["last_activity"]
        wt = stop.get("worktree")
        if not (isinstance(wt, str) and wt):
            wt = flow.get("worktree")
        wt = wt if isinstance(wt, str) and wt else None
        stopped_ts = parse_ts(stopped_at)
        # commits_since: commits after the stop's recorded head (time fallback), None when unknown (#1395).
        commits = record.commits_since_stop(flow, stop, stopped_ts)
        stale = commits > 0 if commits is not None else record.head_moved_since(flow, stopped_ts)
        item.update(since=stopped_at, stale=stale, commits_since=commits,
                    blocked=blocked_view(stop.get("blocked"), stop.get("released")), worktree=wt,
                    dirty=record.uncommitted(wt or ""),
                    git_in_progress=record.git_in_progress(flow), last_refusal=last_refusal(stop.get("tried")),
                    cls=str(stop.get("cls") or ""),
                    reason=str(stop.get("reason") or ""), evidence=stop.get("evidence"),
                    resume_command=str(stop.get("resume_command") or ""),
                    last_answer=last_human_answer(events, stop_event_at) if stop_event_at else "")
        item["dirty_protected"] = record.protected_dirty(flow, item["dirty"])
        if item["cls"] == "not_fit":
            # The check's view: looks-like, reason, suggestion and the copy prompt (built in code, see record.not_fit_view).
            item["suitability"] = record.not_fit_view(flow) or {}
        item["copy"] = stop_copy.describe_stop(stop)  # plain wording (#1396), the same as Tower's
        headline = stop_actions.headline_for(stop)
        if headline:
            item["copy"]["headline"] = headline
        item["actions"] = stop_actions.actions_for(item["cls"], item["reason"], stop,
                                                   raised_usd=budget_raise.raised_usd(flow))
        item["card"] = stop_card.view(stop)  # the stop's own card, None for the fixed wording (#1420)
        item["followups"], item["waited_on_by"] = followups, waited_on_by(row)
        if item["cls"] == "split":
            item["copy"] = stop_copy.split_unsigned(len(followups))
            # Its sub-tickets carry the work, so there is nothing to resume: the way forward is answering the list.
            item["actions"] = [dict(x, recommended=False) for x in item["actions"] if x["kind"] != "resume"]
        item["made_at"] = str(stop.get("head") or "")  # the commit the stop, and any action it proposes, was made at
        item["recheck"] = recheck_view(recheck.current(flow, stop_event_at))  # #1398
        item["flow_dir"] = str(flow.path)
        item["put_away_info"] = put_away.summary(flow)
        item["steps"] = steps_view(flow)  # the steps panel shows on a stopped card too; None when it has no steps
        # The run lock is only probed when a recheck marked itself, so a plain read takes no lock.
        if recheck.running_marked(flow) and is_busy(flow, "stopped"):
            item["recheck_running"] = True
        return ("stops", item)
    if row["status"] == "running":
        return _dead_driver_item(flow, row, events, base, now or datetime.now(timezone.utc))
    return None


def waited_on_by(row: Mapping[str, Any]) -> Optional[List[int]]:
    """The queued tickets that wait on this one (tickets.waiting_on); None when the registry could not be read."""
    try:
        return list(tickets.waiting_on(str(row["repo"]), int(row["issue"])))
    except Exception:
        return None


def _unsigned_lines(item: Mapping[str, Any]) -> List[str]:
    """The issues waiting for a yes on one inbox item, and the command that answers them."""
    rows = item.get("followups") or []
    if not rows:
        return []
    out = ["    issues waiting for your yes (%d):" % len(rows)]
    out += ["      %s %s (recommended: %s)" % (r["id"], r["title"], r["recommended"]) for r in rows]
    return out + ["    see and answer them: %s signoff %s" % (DRIVER, item["issue"])]


def _waiting_lines(item: Mapping[str, Any]) -> List[str]:
    """The warning for a stop that other tickets wait on."""
    waiting = item.get("waited_on_by")
    text = ("Could not check which tickets wait on this one." if waiting is None
            else tickets.waiting_text(int(item["issue"]), waiting))
    return ["    " + text] if text else []


def recheck_view(rec: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """What a stop card shows of a `flow3 recheck` run against this stop; None when there is none (#1398)."""
    if not rec:
        return None
    return {"at": str(rec.get("at") or ""), "ok": bool(rec.get("ok")), "summary": recheck.summary(rec),
            "first_errors": [str(e) for e in rec.get("first_errors") or []], "tree": str(rec.get("tree") or ""), "changed": bool(rec.get("changed")),
            "output": str(rec.get("output") or ""), "command": str(rec.get("command") or "")}


def _steps_item(flow: FlowDir, row: Dict[str, Any], events: List[Dict[str, Any]],
                base: Dict[str, Any]) -> Dict[str, Any]:
    """The inbox item for a flow waiting on the human's steps: the steps view (steps, panel question and the open
    gate) and the time it was parked, and `ready`: nothing is left for the person, so the flow can be resumed.
    It also carries `put_away_info`, `followups` and `waited_on_by`. The view never holds a pasted result."""
    item: Dict[str, Any] = dict(base)
    try:
        book = human_steps.load(flow)
        gate, ready = book.parked or "", human_steps.resumable(flow) and questions.open_batch(flow) is None
    except human_steps.StepError:
        gate, ready = "", False  # a corrupt record blocks every gate, so the flow is never ready
    item.update(since=last_ts(events, "park") or row["last_activity"], steps=steps_view(flow) or {},
                gate=gate, cards=[], markdown="", note="", last_answer="", answered_at="", ready=ready,
                put_away_info=put_away.summary(flow), followups=signoff.public_rows(flow),
                waited_on_by=waited_on_by(row))
    return item


def _dead_driver_item(flow: FlowDir, row: Dict[str, Any], events: List[Dict[str, Any]], base: Dict[str, Any],
                      now: datetime) -> Optional[Tuple[str, Dict[str, Any]]]:
    """A `running` flow with no live driver, past the grace period, as a stop item (cls 'driver-died'); else None.
    A flow with no events is dated by its creation time, so a new flow whose driver is still starting is not shown."""
    last = events[-1] if events else {}
    if not dead_driver.died(row["status"], bool(row["alive"]), row["last_activity"] or row["created"], now):
        return None
    from scripts.flow3.engine import resume_command  # here, so importing the inbox does not load the engine

    tail = dead_driver.log_tail(flow.path)
    log = flow.path / dead_driver.LOG_NAME
    wt = flow.get("worktree")
    wt = wt if isinstance(wt, str) and wt else None
    item = dict(base)
    item.update(since=row["last_activity"] or row["created"], stale=False, commits_since=None, blocked=None,
                worktree=wt,
                dirty=record.uncommitted(wt or ""), git_in_progress=record.git_in_progress(flow),
                last_refusal=None, cls="driver-died", reason=dead_driver.describe(last, tail),
                evidence=str(log) if log.is_file() else None, resume_command=resume_command(flow), log_tail=tail,
                last_answer="")
    item["dirty_protected"] = record.protected_dirty(flow, item["dirty"])
    item["copy"] = stop_copy.describe(stop_copy.DRIVER_DIED)
    item["actions"] = stop_actions.actions_for(stop_copy.DRIVER_DIED)
    item["card"] = None  # no stop was recorded, so nothing wrote one
    item["made_at"] = ""  # no stop was recorded, so there is no commit to compare with
    item["recheck"] = None
    item["followups"], item["waited_on_by"] = signoff.public_rows(flow), waited_on_by(row)
    item["flow_dir"] = str(flow.path)
    item["put_away_info"] = put_away.summary(flow)
    return ("stops", item)


def flow_entry(flow: FlowDir, events: List[Dict[str, Any]], alive: Callable[[FlowDir, str], bool],
               now: Optional[datetime] = None) -> Tuple[Dict[str, Any], Optional[Tuple[str, Dict[str, Any]]]]:
    """One flow's row and its inbox item, as (row, item). item is None or (kind, dict).

    flow_entry itself writes nothing. Whether the whole call is read-only depends on the `alive` probe
    passed in: viewers such as Tower must pass a probe that creates no files. `collect` and `flow_row`
    deliberately pass `is_running`, which creates `.run.lock`. Errors are not caught here; the caller
    decides what to do with a bad flow. Tower probes only running flows on purpose (F25).
    """
    row = build_row(flow, events, alive)
    return row, item_for(flow, row, events, now)


def not_restarted(repo: str, issue: int) -> Optional[str]:
    """Why a flow parked by a shutdown is not being resumed, else None.

    The reason of a skipped entry; or, for a pending entry of a starting record whose flow has no live driver but
    still has agent records live, how to clear them. Creates no files; an error while checking agents gives None.
    """
    skipped = shutdown.skip_reason(repo, issue)
    if skipped is not None:
        return skipped
    try:
        rec = shutdown.load()
        if rec is None or rec.phase != "starting":
            return None
        entry = next((e for e in rec.entries if (e.repo, e.issue) == (repo, issue)), None)
        if entry is None or entry.status != "pending":
            return None
        flow_path = paths.flow_home() / repo / entry.flow
        adir = flow_path / "agents"
        # Agents first: the run lock is probed only for a flow that has some.
        if not agents.live(adir) or shutdown.driver_live(flow_path):
            return None
        return agents.leftover_note(adir) or None
    except Exception:
        return None


def _held_by(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The holds that cover this row's issue, as dicts, plus the wait for Tower after a shutdown; [] for a finished
    flow, and on any error (a hold must never break a status line). Also sets the row's `shutdown_skip` when the
    flow was not restarted."""
    if row.get("status") == "done":
        return []
    try:
        repo, issue = str(row["repo"]), int(row["issue"])
        skipped = not_restarted(repo, issue)
        if skipped is not None:
            row["shutdown_skip"] = skipped
        out =[h.to_dict() for h in hold.holds_for(repo, issue) if h.scope != hold.SHUTDOWN_SCOPE]
        cover = hold.shutdown_cover(repo, issue)  # a drain, or the wait to be restarted
        if cover is not None:
            out.append(cover[1])
        return out
    except Exception:
        return []


def _awaiting_restart(row: Mapping[str, Any]) -> bool:
    """True when the flow's shutdown hold is the wait to be restarted, not a drain. False on any error."""
    try:
        cover = hold.shutdown_cover(str(row["repo"]), int(row["issue"]))
    except Exception:
        return False
    return cover is not None and cover[0] == "waiting"


def flow_row(flow: FlowDir, events: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """One flow's summary: stage, status, cost, elapsed, whether it is over its soft budget, and `held_by`."""
    rows = flow.events() if events is None else events
    row = build_row(flow, rows, lambda f, _status: is_running(f))
    row["held_by"] = _held_by(row)
    return row


def _failed_read(flow: FlowDir, events: List[Dict[str, Any]]) -> str:
    """What `flow_entry` could not read, for a flow it just raised on: state.json or the item's records."""
    try:
        build_row(flow, events, lambda _f, _status: False)
    except Exception:
        return "state.json"
    return "its question, stop or ship records"


_SECTION_KIND = {"questions": "question", "merge_gates": "merge_gate", "stops": "stop", "human_steps": "human_steps"}


def _waiting_secs(item: Mapping[str, Any], moment: datetime) -> float:
    since = score.parse_moment(item.get("since"))
    return (moment - since).total_seconds() if since is not None else 0.0


def collect(repo: Optional[str], now: Optional[datetime] = None, *,
            skip_repos: Container[str] = frozenset()) -> Dict[str, Any]:
    """Everything the inbox shows, as plain data. `repo` None means every repo.

    A flow whose repo is in `skip_repos` is left out of the flows, the sections and the day's cost; the result's
    `hidden_repos` names the skipped repos that have flows. Each item carries `score` and `score_parts` (the
    ticket's effective priority from the repo's ticket registry), and each section is sorted by `score.order_key`.
    """
    moment = now or datetime.now(timezone.utc)
    effective: Dict[str, Dict[int, int]] = {}
    hidden: set = set()
    today = moment.astimezone(timezone.utc).date().isoformat()
    flows: List[Dict[str, Any]] = []
    waiting_q: List[Dict[str, Any]] = []
    gates: List[Dict[str, Any]] = []
    stops: List[Dict[str, Any]] = []
    steps_waiting: List[Dict[str, Any]] = []
    alerts: List[Dict[str, Any]] = []
    groups = {"questions": waiting_q, "merge_gates": gates, "stops": stops, "human_steps": steps_waiting}
    today_cost = 0.0
    today_flows = 0
    for flow in FlowDir.all(repo):
        repo_name = flow.path.parent.name
        if repo_name in skip_repos:
            hidden.add(repo_name)
            continue
        events: Optional[List[Dict[str, Any]]] = None
        try:
            events = flow.events()
            row, item = flow_entry(flow, events, lambda f, _s: is_running(f), moment)
        except Exception as exc:  # one torn or corrupt flow must not hide the others
            source = "events.jsonl" if events is None else _failed_read(flow, events)
            flows.append(unreadable_row(flow.name, flow.path.parent.name, exc, source))
            continue
        row["held_by"] = _held_by(row)
        flows.append(row)
        if row["status"] != "done":
            for ev in record.followup_alerts(events):
                alerts.append({"flow": row["name"], "repo": row["repo"], "issue": row["issue"],
                               "finding": ev.get("finding"), "followup": ev.get("issue"),
                               "severity": ev.get("severity"), "title": ev.get("title"), "how": ev.get("how"),
                               "ts": ev.get("ts")})
        # A stop parked by the shutdown, or waiting to be restarted, is not stranded: nothing for the human to do.
        parked = (item is not None and item[0] == "stops" and item[1].get("cls") == "held"
                  and "shutdown_skip" not in row and bool(row["held_by"])
                  and all(h.get("scope") == "shutdown" for h in row["held_by"]))  # a placed hold still shows
        if item is not None and not parked:
            if repo_name not in effective:
                effective[repo_name] = dict(tickets.effective_priorities(tickets.load(repo_name)))
            priority = effective[repo_name].get(int(item[1].get("issue") or 0), tickets.PRIORITY_DEFAULT)
            parts = score.score_item(item[1], _SECTION_KIND[item[0]], priority, moment)
            item[1]["score"] = parts.total
            item[1]["score_parts"] = parts.as_dict()
            groups[item[0]].append(item[1])
        spent = 0.0
        for ev in events:
            if ev.get("kind") == "call" and str(ev.get("ts") or "").startswith(today):
                try:
                    spent += float(ev.get("cost_usd") or 0.0)
                except (TypeError, ValueError):
                    continue
        today_cost += spent
        if spent > 0:
            today_flows += 1
    for section, group in groups.items():
        kind = _SECTION_KIND[section]
        group.sort(key=lambda r: score.order_key(
            int(r["score"]), kind, len(r.get("cards") or []) if kind == "question" else 0, _waiting_secs(r, moment)))
    return {"generated": moment.isoformat(), "repo": repo, "flows": flows, "questions": waiting_q,
            "merge_gates": gates, "stops": stops, "human_steps": steps_waiting, "alerts": alerts,
            "main_red": mainsweep.red_lines(repo),
            "hidden_repos": sorted(hidden),
            "today": {"date": today, "cost_usd": round(today_cost, 4), "flows": today_flows}}


_WHEN_LABEL = {"before_build": "before the build", "before_merge": "before the merge"}


def _held_label(held: Mapping[str, Any], waiting: bool) -> str:
    scope = held.get("scope")
    if scope == "repo":
        return "held (repo)"
    if scope == "shutdown":
        return "waiting for Tower (restart)" if waiting else "held (shutdown)"
    return "held (%s #%s)" % (scope, held.get("target"))


def _parked_while_draining(row: Mapping[str, Any]) -> bool:
    """True when the draining shutdown has recorded this flow to be resumed."""
    try:
        rec = shutdown.load()
    except shutdown.ShutdownError:
        return False
    return rec is not None and rec.phase == "draining" and any(
        (e.repo, e.issue) == (row.get("repo"), row.get("issue")) and e.status in ("pending", "sent")
        for e in rec.entries)


def shutdown_banner() -> List[str]:
    """The inbox's shutdown lines: while draining, or starting with unresolved entries; [] otherwise. Each skipped
    flow is listed with its reason."""
    try:
        rec = shutdown.load()
    except shutdown.ShutdownError as exc:
        return ["SHUTDOWN: %s. No flow can start." % exc]
    if rec is None:
        return []
    unresolved = [e for e in rec.entries if e.status != "resumed"]
    if rec.phase != "draining" and not unresolved:
        return []
    waiting = sum(1 for e in unresolved if e.status != "skipped")
    if rec.phase == "draining":
        lines = ["SHUTDOWN: draining since %s; nothing new starts. %d flow(s) parked. "
                 "Nothing starts until `flow3 startup` (after the restart) or `flow3 shutdown --cancel`; "
                 "starting Tower live alone does not end the shutdown." % (rec.created, waiting)]
    elif not waiting:
        lines = ["SHUTDOWN: finished; %d flow(s) not resumed. Dismiss with `flow3 shutdown --cancel`."
                 % len(unresolved)]
    else:
        lines = ["SHUTDOWN: starting up; %d flow(s) waiting for Tower." % waiting]
    lines += ["  %s #%d not restarted: %s" % (e.repo, e.issue, e.reason) for e in unresolved if e.status == "skipped"]
    return lines


def _flow_line(row: Dict[str, Any]) -> str:
    if row["status"] == "unreadable":
        return "  %-40s UNREADABLE: %s (skipped; the other flows are shown normally)" % (
            "%s/%s" % (row["repo"], row["name"]), row["unreadable"])
    status = row["status"]
    held = (row.get("held_by") or [None])[0]
    if status == "running":
        if not row["alive"]:
            status = "running (no live process: resume it)"
        if held and not _awaiting_restart(row):  # a flow waiting to restart is not about to hold
            status += " (will hold after this step)"
    elif held:
        status = _held_label(held, _awaiting_restart(row) and row.get("shutdown_skip") is None)
    line = "  %-40s %-10s %-26s $%.2f  %s" % ("%s/%s" % (row["repo"], row["name"]), row["stage"], status, row["cost_usd"],
                                             fmt_secs(row["elapsed_secs"]))
    if row.get("shutdown_skip") is not None:
        line += "\n    not restarted: %s" % row["shutdown_skip"]
    elif status != "running" and _parked_while_draining(row):
        line += "\n    parked for the restart: waiting for Tower once the shutdown ends"
    if row.get("unsigned"):
        line += "\n    %d issue(s) wait for your yes: %s signoff %s" % (row["unsigned"], DRIVER, row["issue"])
    if row["over_soft_budget"]:
        soft = row.get("soft_usd")
        line += "\n    over its soft budget%s (the flow keeps going)" % (" of $%.2f" % float(soft) if soft else "")
    return line


def status_table(data: Dict[str, Any]) -> str:
    """The flow list and the day's total (what `status` prints), after any alerts for high or critical review
    findings filed as follow-up issues (#1117), which come first."""
    lines: List[str] = []
    alerts = data.get("alerts") or []
    if alerts:
        lines.append("ALERTS: HIGH/CRITICAL FINDINGS FILED AS FOLLOW-UPS (%d)" % len(alerts))
        lines += [record.alert_line(a["issue"], a["flow"], dict(a, issue=a.get("followup"))) for a in alerts]
        lines.append("")
    lines.append("FLOWS")
    lines += [_flow_line(r) for r in data["flows"]] or ["  (none)"]
    today = data["today"]
    lines.append("")
    lines.append("Today (%s UTC): $%.2f across %d flow(s)" % (today["date"], today["cost_usd"], today["flows"]))
    return "\n".join(lines)


def _card_lines(headline: Any, card: Mapping[str, Any], actions: Sequence[Mapping[str, Any]]) -> List[str]:
    """A stop's own card as text: what is wrong, why, what to decide, and the recommended action (#1420)."""
    pick = next((a["label"] for a in actions if a.get("recommended")), "")
    out = ["    %s" % headline, "    Why: %s %s" % (card["why_blocked"], card["why_matters"]),
           "    Decide: %s" % card["decision"],
           "    Recommended: %s. %s" % (pick, card["recommended_why"])]
    if card.get("suggestion"):
        out.append("    The model suggests (not applied):")
        out += ["      %s" % line for line in card["suggestion"].splitlines()]
    return out


def render(data: Dict[str, Any], *, by_default_filter: bool = False) -> str:
    """The inbox as text. `by_default_filter`: the skipped repos were left out by Tower's Default filter."""
    banner = shutdown_banner()  # `status` prints its own line, so the banner is not part of `status_table`
    out: List[str] = (banner + [""] if banner else []) + [status_table(data), ""]
    red = data.get("main_red") or []
    if red:  # a red regression sweep of the default branch (#792): loud, above everything else
        out += ["DEFAULT BRANCH RED (%d)" % len(red)] + ["  " + line for line in red] + [""]
    qs, gates, stops = data["questions"], data["merge_gates"], data["stops"]
    steps_waiting = data.get("human_steps") or []
    hidden = data.get("hidden_repos") or []
    why = "Not in Tower's Default filter, not listed" if by_default_filter else "Hidden in Tower, not listed"
    hidden_line = ("%s: %s. Use --repo NAME to see one." % (why, ", ".join(hidden))) if hidden else ""
    if not (qs or gates or stops or steps_waiting):
        out.append("Nothing is waiting for you.")
        if hidden_line:
            out += ["", hidden_line]
        return "\n".join(out) + "\n"
    out.append("QUESTIONS (%d)" % len(qs))
    for q in qs:
        out += ["", "=== #%s %s (waiting since %s, score %s) ===" % (q["issue"], q["title"], q["since"][:19],
                                                                   q.get("score", 0)), ""]
        if q["markdown"]:
            out.append(q["markdown"].rstrip())
        if q["note"]:
            out.append("(%s)" % q["note"])
        out.append("")
        out.append("Answer with: %s answer %d   (your words on stdin, or `<card id>: <option id>` lines)"
                   % (DRIVER, q["issue"]))
    if not qs:
        out.append("  (none)")
    out += ["", "YOUR STEPS (%d)" % len(steps_waiting)]
    for s in steps_waiting:
        view = s.get("steps") or {}
        out.append("  #%s %s (waiting since %s, score %s)" % (s["issue"], s["title"], s["since"][:19],
                                                              s.get("score", 0)))
        out.append("    %d of %d done" % (int(view.get("done") or 0), int(view.get("total") or 0)))
        for step in view.get("steps") or []:
            if step.get("status") == "open":
                out.append("    [ ] %s (%s)" % (step.get("text"), _WHEN_LABEL.get(step.get("when"), step.get("when"))))
                out.append("        done: %s step done %s %s   (paste the result on stdin)"
                           % (DRIVER, s["issue"], step.get("id")))
        if view.get("proposal") is not None:
            out.append("    confirm what to build: %s step confirm %s --build build|steps_only|dont_build"
                       % (DRIVER, s["issue"]))
    if not steps_waiting:
        out.append("  (none)")
    out += ["", "MERGE GATES (%d)" % len(gates)]
    if gates:
        out.append("  Each gate screen shows which checks passed on this code.")
    for g in gates:
        out.append("  #%s %s (waiting since %s, score %s)" % (g["issue"], g["title"], g["since"][:19],
                                                              g.get("score", 0)))
        out.append("    see the gate screen: %s" % g["see"])
        out.append("    then: %s merge %d --merge | --send-back NOTES | --stop" % (DRIVER, g["issue"]))
        out += _unsigned_lines(g)
    if not gates:
        out.append("  (none)")
    out += ["", "STOPS (%d)" % len(stops)]
    for s in stops:
        out.append("  #%s %s (stopped %s, score %s)" % (s["issue"], s["title"], s["since"][:19], s.get("score", 0)))
        copy = s.get("copy") or {}
        card = s.get("card")
        if card:
            out += _card_lines(copy.get("headline"), card, s.get("actions") or [])
        elif copy.get("headline"):
            out.append("    %s. %s" % (copy["headline"], copy.get("recommended", "")))
            if s["cls"] == "check" and copy.get("what_happened"):
                out.append("    %s" % copy["what_happened"])
        failing = copy.get("failing")
        if failing and failing.get("names"):
            line = "    failing tests: %s" % "; ".join(failing["names"])
            more = int(failing.get("more") or 0)
            if more > 0:
                line += (" and at least %d more" if failing.get("at_least") else " and %d more") % more
            out.append(line)
        out.append("    class: %s" % s["cls"])
        if s["cls"] == "not_fit":
            # Not a resume: the choices are run anyway, remove, or edit the ticket and run again.
            out += ["    " + line if line else "" for line in record.not_fit_lines(s.get("suitability"), int(s["issue"]), DRIVER)]
        else:
            out.append("    why:   %s" % s["reason"])
        out.append("    evidence: %s" % (s["evidence"] or "none recorded"))
        tail = s.get("log_tail") or []
        if tail:
            out.append("    driver.log (last %d line(s)):" % min(len(tail), 8))
            out += ["      %s" % line for line in tail[-8:]]
        if s.get("stale"):
            out.append("    note: %s" % record.STALE_NOTE)
        out += _unsigned_lines(s) + _waiting_lines(s)
        if s["cls"] not in ("not_fit", "split"):
            out.append("    resume: %s" % s["resume_command"])
    if not stops:
        out.append("  (none)")
    if hidden_line:
        out += ["", hidden_line]
    return "\n".join(out) + "\n"
