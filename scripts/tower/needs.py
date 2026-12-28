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
Every entry's ``kind`` is one of decision, merge, problem, information; its ``status`` is one of the five above.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable, Optional

from scripts.flow3 import score
from scripts.flow3.tickets import plain_requires

from .readmodel import NeedsYouKind
from .tickets import PRIORITY_DEFAULT, effective_priorities, epic_labels, read_priority
from .util import parse_iso

# status -> (needs-you kind, score kind). Looked up with [], so an unknown status raises KeyError.
_STATUS: dict[str, tuple[NeedsYouKind, str]] = {
    "merge_gate": ("merge", "merge_gate"),
    "waiting_human": ("decision", "question"),
    "stopped": ("problem", "stop"),
    "launch_failed": ("problem", "stop"),
    "ready_to_close": ("information", "stop"),
}
# Within one ticket the most actionable item wins: (snapshot key, status).
_SOURCE = (("merge_gates", "merge_gate"), ("questions", "waiting_human"), ("stops", "stopped"))


_parse = parse_iso


def _waiting(since: Any, now: datetime) -> float:
    dt = _parse(since)
    return max(0.0, (now - dt).total_seconds()) if dt else 0.0


def _sort_key(e: dict[str, Any]) -> tuple[int, int, int, int, float]:
    return score.order_key(e["score"], _STATUS[e["status"]][1], len(e["cards"]), e["waiting_secs"])


def waiting_items(snap: dict[str, Any], rows: Iterable[dict[str, Any]] = ()) -> \
        list[tuple[str, dict[str, Any], Optional[dict[str, Any]]]]:
    """The items of one repo that wait on the human: (status, item, row or None), one per issue.

    ``snap`` is one repo snapshot; ``rows`` are the repo's ticket rows. Within one ticket the most actionable status
    wins (merge gate, then waiting human, then stopped), and the merge gates come newest flow first. A ticket row
    with no flow item of its own may add ``ready_to_close`` (an epic whose requirements are met) or
    ``launch_failed`` (a launch that failed with no live or finished flow); for those the row is the third element.
    """
    out: list[tuple[str, dict[str, Any], Optional[dict[str, Any]]]] = []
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
            out.append((status, item, row))
    for trow in rows:
        if not isinstance(trow, dict):
            continue
        issue = trow.get("issue")
        if not isinstance(issue, int) or isinstance(issue, bool) or issue in seen:
            continue
        state = trow.get("state")
        if trow.get("kind") == "epic" and state == "ready_to_close":
            status = "ready_to_close"
            item: dict[str, Any] = {"issue": issue, "title": trow.get("title"), "flow": None, "stage": None,
                                    "since": None, "reason": "every requirement is met"}
        elif state == "launch_failed" and all(f.get("status") == "unreadable" for f in flows
                                              if f.get("issue") == issue):
            status = "launch_failed"
            item = {"issue": issue, "title": trow.get("title"), "flow": None, "stage": None,
                    "since": trow.get("next_attempt_at"), "reason": trow.get("last_error") or "the launch failed",
                    "cls": "launch_failed"}
        else:
            continue
        seen.add(issue)
        out.append((status, item, trow))
    return out


def waiting_issues(snap: dict[str, Any], rows: Iterable[dict[str, Any]] = ()) -> dict[int, NeedsYouKind]:
    """Issue -> needs-you kind (decision, merge, problem or information) for each waiting item of one repo."""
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
    for repo, snap in snapshots.items():
        if (repos_view.get(repo) or {}).get("shown") is False:
            continue  # a hidden repo is never shown or counted, stops and priority 100 included
        rows = [t for t in tickets.get(repo, []) if isinstance(t, dict)]
        prio_by_issue = {t.get("issue"): read_priority(t.get("priority")) for t in rows}
        effective = effective_priorities(plain_requires(rows))  # type: ignore[arg-type]
        epic_by_issue = epic_labels(tickets.get(repo, []))
        best: dict[Any, dict[str, Any]] = {}
        for status, item, row in waiting_items(snap, rows):
            kind, score_kind = _STATUS[status]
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
            }
            if status == "merge_gate":
                best[issue]["head"] = item.get("head")
            if skipped is not None:
                best[issue]["shutdown_skip"] = skipped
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
    return out
