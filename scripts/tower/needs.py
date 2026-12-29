"""Tower needs-you ordering: one entry per ticket that is waiting on the human, sorted.

Order: the score (``scripts/flow3/score.py``), highest first; then merge gates before other kinds, then
stops (and failed launches and ready epics, which rank with stops) after questions, then fewer open cards first,
then longer waiting first. The score is the ticket's effective (inherited) priority plus age plus quick return
plus kind plus broken merge, in whole numbers. Each entry carries ``score`` and ``score_parts``; ``priority`` stays
the ticket's stored priority. A repo hidden in the view (``shown: false``) is left out entirely: nothing from it is
shown or counted.
Each entry's ``epic`` names the epic tickets requiring it.
With ``with_entries=True`` the result also has ``entries``: every waiting ticket, sorted, sharing the
dict objects of ``top`` (the snapshot sends all of them as rows; ``top``/``rest`` keep their cap).
Merge-gate entries also carry ``head`` (the flow's recorded ship head, or None); other kinds have no ``head`` key.

``waiting_items(snap, rows)`` is the one definition of what waits on the human in a repo: one
(status, item, row) per issue, in visit order. ``queue`` is built on it, and ``waiting_issues(snap, rows)``
maps each waiting issue to its needs-you kind for the ticket rows.

Statuses, with the needs-you kind each entry gets and the score kind it is scored as (``_STATUS``):
- ``merge_gate``: kind ``merge``, score kind ``merge_gate``
- ``waiting_human``: kind ``decision``, score kind ``question``
- ``stopped``: kind ``problem``, score kind ``stop``
- ``launch_failed``: kind ``problem``, score kind ``stop``
- ``ready_to_close``: kind ``information``, score kind ``stop``
- ``human_steps``: kind ``your_steps``, score kind ``human_steps``
Every entry's ``kind`` is one of decision, merge, problem, information, your_steps; its ``status`` is one of
the six above.

Not every parked item waits on the human (#1394). ``group_of`` sorts each into ``needs`` (it does),
``finished`` (its issue is closed in the saved issue states, ``snap["issue_states"]``, or it is a merge stop
saying the pull request is already merged) or ``waiting`` (a ``dependency`` stop: it waits on the ticket named
in ``waiting_on``, not on the human; #1397). Only ``needs`` items are
waiting items, so the ticket read model and the counts leave the others out. With ``with_entries=True`` the
queue also returns them, sorted oldest first, as ``finished`` and ``waiting`` lists of entries that carry
``group``, ``group_why`` and ``put_away`` (whether ``flow3 abandon`` can put the flow away, what it would
drop, and if not, why and the command to copy). An issue whose state is unknown stays in ``needs``.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable, Literal, Optional

from scripts.flow3 import score, stop_copy
from scripts.flow3.tickets import plain_requires

from .tickets import PRIORITY_DEFAULT, effective_priorities, epic_labels, read_priority
from .util import parse_iso

# The needs-you kinds: the one closed vocabulary (readmodel.py and the web client read it from here).
NeedsYouKind = Literal["decision", "problem", "merge", "information", "your_steps"]
# status -> (needs-you kind, score kind). Looked up with [], so an unknown status raises KeyError.
_STATUS: dict[str, tuple[NeedsYouKind, str]] = {
    "merge_gate": ("merge", "merge_gate"),
    "waiting_human": ("decision", "question"),
    "stopped": ("problem", "stop"),
    "launch_failed": ("problem", "stop"),
    "ready_to_close": ("information", "stop"),
    "human_steps": ("your_steps", "human_steps"),
}
# Within one ticket the most actionable item wins: (snapshot key, status).
_SOURCE = (("merge_gates", "merge_gate"), ("questions", "waiting_human"), ("stops", "stopped"),
           ("human_steps", "human_steps"))
# status -> the item's source kind, as group_of and put_away name it.
_ITEM_KIND = {"merge_gate": "merge_gate", "waiting_human": "question", "stopped": "stop",
              "human_steps": "human_steps"}
# Statuses whose entry carries the steps view (the merge gate and a stop too, when their flow has steps).
_STEPS_STATUSES = ("merge_gate", "human_steps", "stopped")


_parse = parse_iso

GROUPS = ("needs", "finished", "waiting")
_ALREADY_MERGED = re.compile(r"\balready merged\b", re.IGNORECASE)


def finished_why(kind: str, item: dict[str, Any], snap: dict[str, Any]) -> Optional[str]:
    """Why an item's work is already finished, or None. Uses only saved state; never asks GitHub."""
    states = snap.get("issue_states") or {}
    issue = item.get("issue")
    if isinstance(issue, int) and isinstance(states, dict) and states.get(issue) == "closed":
        return "Its issue is closed."
    if kind == "stop" and item.get("cls") == "merge" and _ALREADY_MERGED.search(str(item.get("reason") or "")):
        return "Its pull request is already merged."
    return None


def group_of(kind: str, item: dict[str, Any], snap: dict[str, Any]) -> tuple[str, str]:
    """(group, why) for one parked item: ``needs`` (why is ""), ``finished`` or ``waiting``."""
    why = finished_why(kind, item, snap)
    if why is not None:
        return "finished", why
    if kind == "stop" and item.get("cls") == "dependency":  # #1397: it waits on another ticket, not on you
        other = stop_copy.waiting_on(str(item.get("reason") or ""))
        if other is not None:
            return "waiting", "Waits on #%d, which is not merged yet. Resume it once #%d is merged." % (other, other)
        return "waiting", "Waits on another ticket that is not merged yet."
    return "needs", ""


def put_away(kind: str, item: dict[str, Any], repo: str) -> dict[str, Any]:
    """What Tower's Put away (``flow3 abandon``) shows and does for one parked item.

    Putting away is the same as running ``abandon``, for every kind of parked flow. Before a flow that was not
    stopped is put away, its open questions, open pull request and open steps are shown (``drops``, the item's
    ``put_away_info``) and confirmation is required. ``can`` is False only when ``drops`` is missing for a kind
    other than a plain stop, so nothing is confirmed blind; ``command`` is then the abandon command to copy.
    ``merged_command`` is the ``merged-elsewhere`` command for every kind except a plain stop, else "".
    """
    issue = item.get("issue")
    info = item.get("put_away_info")
    drops = info if isinstance(info, dict) else None
    abandon = "python3 -m scripts.flow3 abandon %s --repo %s" % (issue, repo)
    merged = "" if (kind == "stop" and item.get("cls") != "driver-died") else \
        "python3 -m scripts.flow3 merged-elsewhere %s --repo %s" % (issue, repo)
    plain_stop = kind == "stop" and item.get("cls") != "driver-died"
    if drops is None and not plain_stop:
        why = "flow3 did not say what would be dropped, so review it from the command line."
        return {"can": False, "why": why, "command": abandon, "drops": None, "merged_command": merged}
    return {"can": True, "why": "", "command": abandon, "drops": drops, "merged_command": merged}


def _waiting(since: Any, now: datetime) -> float:
    dt = _parse(since)
    return max(0.0, (now - dt).total_seconds()) if dt else 0.0


def _sort_key(e: dict[str, Any]) -> tuple[int, int, int, int, float]:
    return score.order_key(e["score"], _STATUS[e["status"]][1], len(e["cards"]), e["waiting_secs"])


def waiting_items(snap: dict[str, Any], rows: Iterable[dict[str, Any]] = ()) -> \
        list[tuple[str, dict[str, Any], Optional[dict[str, Any]]]]:
    """The items of one repo that wait on the human: (status, item, row or None), one per issue.

    ``snap`` is one repo snapshot; ``rows`` are the repo's ticket rows. Within one ticket the most actionable status
    wins (merge gate, then waiting human, then stopped, then human steps), and the merge gates come newest flow
    first. A ticket row with no flow item of its own may add ``ready_to_close`` (an epic whose requirements are
    met) or ``launch_failed`` (a launch that failed with no live or finished flow); for those the row is the third
    element. Items of another group (``group_of``) are left out.
    """
    return [(status, item, row) for status, item, row, group, _why in parked_items(snap, rows) if group == "needs"]


def parked_items(snap: dict[str, Any], rows: Iterable[dict[str, Any]] = ()) -> \
        list[tuple[str, dict[str, Any], Optional[dict[str, Any]], str, str]]:
    """Every parked item of one repo, one per issue: (status, item, row or None, group, why)."""
    out: list[tuple[str, dict[str, Any], Optional[dict[str, Any]], str, str]] = []
    seen: set[Any] = set()
    # A flow stopped as held is parked by a human, not waiting on one: that stop is not Needs You. The one
    # exception is a held stop that no hold covers any more, which needs a resume. Everything else a held flow
    # waits on (questions, merge gate, other stops) stays, carrying `held_by`. A flow not restarted after a
    # shutdown stays listed with its reason (`shutdown_skip`), held or not.
    flows = [f for f in snap.get("flows") or [] if isinstance(f, dict)]
    flow_rows = {f.get("name"): f for f in flows}
    for key, status in _SOURCE:
        items = snap.get(key) or []
        if status == "merge_gate":  # newest flow first: the same (created, flow) key as Orchestrator._flow_for
            items = sorted(items, key=lambda i: (str(i.get("created") or ""), str(i.get("flow") or "")),
                           reverse=True)
        for item in items:
            issue = item.get("issue")
            if issue in seen:
                continue
            row = flow_rows.get(item.get("flow")) if item.get("flow") is not None else None
            held_by = (row or {}).get("held_by") or []
            skipped = (row or {}).get("shutdown_skip")
            if item.get("cls") == "held" and (row is None or held_by) and skipped is None:
                continue
            seen.add(issue)
            group, why = group_of(_ITEM_KIND[status], item, snap)
            out.append((status, item, row, group, why))
    for trow in rows:
        if not isinstance(trow, dict):
            continue
        issue = trow.get("issue")
        if not isinstance(issue, int) or isinstance(issue, bool) or issue in seen:
            continue
        state = trow.get("state")
        if trow.get("kind") == "epic" and state == "ready_to_close":
            status = "ready_to_close"
            item = {"issue": issue, "title": trow.get("title"), "flow": None, "stage": None,
                    "since": None, "reason": "every requirement is met"}
        elif state == "launch_failed" and all(f.get("status") == "unreadable" for f in flows
                                              if f.get("issue") == issue) \
                and (snap.get("issue_states") or {}).get(issue) != "closed":
            # A failed launch whose issue is closed (done by hand) is finished work, not a launch to requeue.
            status = "launch_failed"
            item = {"issue": issue, "title": trow.get("title"), "flow": None, "stage": None,
                    "since": trow.get("next_attempt_at"), "reason": trow.get("last_error") or "the launch failed",
                    "cls": "launch_failed"}
        else:
            continue
        seen.add(issue)
        # A row has no flow to put away or set aside: it always waits on the human.
        out.append((status, item, trow, "needs", ""))
    return out


def waiting_issues(snap: dict[str, Any], rows: Iterable[dict[str, Any]] = ()) -> dict[int, NeedsYouKind]:
    """Issue -> needs-you kind (decision, merge, problem, information or your_steps) for each waiting item of one repo."""
    out: dict[int, NeedsYouKind] = {}
    for status, item, _row in waiting_items(snap, rows):
        issue = item.get("issue")
        if isinstance(issue, int):
            out[issue] = _STATUS[status][0]
    return out


def queue(snapshots: dict[str, dict[str, Any]], tickets: dict[str, list[dict[str, Any]]],
          view: dict[str, Any], now: datetime, top: int = 3, *,
          with_entries: bool = False) -> dict[str, Any]:
    repos_view = (view or {}).get("repos") or {}
    entries: list[dict[str, Any]] = []
    others: dict[str, list[dict[str, Any]]] = {"finished": [], "waiting": []}
    for repo, snap in snapshots.items():
        if (repos_view.get(repo) or {}).get("shown") is False:
            continue  # a hidden repo is never shown or counted, stops and priority 100 included
        rows = [t for t in tickets.get(repo, []) if isinstance(t, dict)]
        prio_by_issue = {t.get("issue"): read_priority(t.get("priority")) for t in rows}
        effective = effective_priorities(plain_requires(rows))  # type: ignore[arg-type]
        epic_by_issue = epic_labels(tickets.get(repo, []))
        best: dict[Any, dict[str, Any]] = {}
        for status, item, row, group, why in parked_items(snap, rows):
            kind, score_kind = _STATUS[status]
            stopped = status == "stopped"
            issue: Any = item.get("issue")
            held_by = (row or {}).get("held_by") or []
            skipped = (row or {}).get("shutdown_skip")
            priority = prio_by_issue.get(issue, PRIORITY_DEFAULT)
            parts = score.score_item(item, score_kind, effective.get(issue, PRIORITY_DEFAULT), now)
            cards = [c for c in item.get("cards") or [] if c.get("status", "open") == "open"] \
                if status == "waiting_human" else []
            best[issue] = {
                "repo": repo, "issue": issue, "kind": kind, "status": status, "priority": priority, "cards": cards,
                "waiting_secs": _waiting(item.get("since"), now), "title": item.get("title"),
                "flow": item.get("flow"), "stage": item.get("stage"), "since": item.get("since"),
                "reason": item.get("reason"), "epic": epic_by_issue.get(issue),
                "cls": item.get("cls"), "evidence": item.get("evidence"),
                "blocked": item.get("blocked"), "worktree": item.get("worktree"),
                "dirty": item.get("dirty") or [],
                "dirty_protected": item.get("dirty_protected") or [],
                "git_in_progress": item.get("git_in_progress") or "",
                "last_refusal": item.get("last_refusal") or "",
                "held_by": held_by,
                "score": parts.total, "score_parts": parts.as_dict(),
                "last_answer": item.get("last_answer") or "",
                # The check's view on a "not for flow3" stop; None for any other item (see record.not_fit_view).
                "suitability": item.get("suitability") or None,
                # A stop whose branch moved since it stopped (#1395); not the board's age-based `stale`.
                "stale": stopped and bool(item.get("stale")),
                "commits_since": item.get("commits_since")
                if stopped and type(item.get("commits_since")) is int else None,
                # Plain wording for a stop card (#1396), computed by flow3 at read time.
                "copy": item.get("copy") if stopped else None,
                # The actions this stop offers, from flow3's closed table, and the commit they were proposed at (#1398).
                "actions": (item.get("actions") or []) if stopped else None,
                # The stop's own card, checked by flow3 on every read; None shows the fixed wording (#1420).
                "card": item.get("card") if stopped else None,
                "made_at": (item.get("made_at") or "") if stopped else None,
                # Ways forward (#1398): the last recheck of this stop, and the flow's folder for its logs.
                "recheck": item.get("recheck") if stopped else None,
                "flow_dir": item.get("flow_dir") if stopped else None,
                # Issues flow3 wants to file that wait for a yes, and the queued tickets that wait on this one (None:
                # the registry could not be read) (#1290). `waiting_on` below is the other direction.
                "followups": item.get("followups") or [],
                # Every flow item carries its dependants (put away warns about them); a ticket row has none.
                "waited_on_by": item.get("waited_on_by") if status in _ITEM_KIND else [],
                "recheck_running": stopped and bool(item.get("recheck_running")),
            }
            if status == "merge_gate":
                best[issue]["head"] = item.get("head")
            if status in _STEPS_STATUSES:
                best[issue]["steps"] = item.get("steps")  # the steps view; its since is the park time
            if skipped is not None:
                best[issue]["shutdown_skip"] = skipped
            if group != "needs":
                entry = best.pop(issue)
                entry.update(group=group, group_why=why, put_away=put_away(_ITEM_KIND[status], item, repo))
                if group == "waiting":
                    entry["waiting_on"] = stop_copy.waiting_on(str(item.get("reason") or ""))
                others[group].append(entry)
            else:
                best[issue]["group"] = "needs"
                if status in _ITEM_KIND:  # a ticket row's item has no flow to put away
                    best[issue]["put_away"] = put_away(_ITEM_KIND[status], item, repo)
        entries.extend(best.values())
    entries.sort(key=_sort_key)
    n = max(0, top)
    rest: dict[str, dict[str, int]] = {}
    for e in entries[n:]:
        by_kind = rest.setdefault(e["repo"], {})
        by_kind[e["kind"]] = by_kind.get(e["kind"], 0) + 1
    out: dict[str, Any] = {"top": entries[:n], "rest": rest}
    if with_entries:  # every waiting ticket, sorted; the same dict objects as "top"
        out["entries"] = entries
        for group, items in others.items():  # not waiting on the human: never in top, rest or the counts
            out[group] = sorted(items, key=lambda e: (str(e.get("since") or ""), str(e["repo"]), str(e["issue"])))
    return out
