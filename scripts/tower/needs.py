"""Tower needs-you ordering: one entry per ticket that is waiting on the human, sorted.

Order: priority (urgent, high, normal, low), then merge gates before other kinds, then questions
before stops (a stop is only a "look at this" and sorts after a question at the same priority),
then fewer open cards first, then longer waiting first. Each entry's ``epic`` names the epic tickets requiring it.
With ``with_entries=True`` the result also has ``entries``: every waiting ticket, sorted, sharing the
dict objects of ``top`` (the snapshot sends all of them as rows; ``top``/``rest`` keep their cap).
Merge-gate entries also carry ``head`` (the flow's recorded ship head, or None); other kinds have no ``head`` key.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .tickets import epic_labels
from .util import parse_iso

PRIORITY_RANK = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
# Within one ticket the most actionable item wins.
_KIND_SOURCE = (("merge_gates", "merge_gate"), ("questions", "question"), ("stops", "stop"))


_parse = parse_iso


def _waiting(since: Any, now: datetime) -> float:
    dt = _parse(since)
    return max(0.0, (now - dt).total_seconds()) if dt else 0.0


def _sort_key(e: dict[str, Any]) -> tuple[int, int, int, int, float]:
    kind = e["kind"]
    return (PRIORITY_RANK.get(e["priority"], 2), 0 if kind == "merge_gate" else 1,
            1 if kind == "stop" else 0, len(e["cards"]), -e["waiting_secs"])


def queue(snapshots: dict[str, dict[str, Any]], tickets: dict[str, list[dict[str, Any]]],
          view: dict[str, Any], now: datetime, top: int = 3, *,
          with_entries: bool = False) -> dict[str, Any]:
    repos_view = (view or {}).get("repos") or {}
    entries: list[dict[str, Any]] = []
    for repo, snap in snapshots.items():
        prio_by_issue = {t.get("issue"): t.get("priority", "normal") for t in tickets.get(repo, [])}
        epic_by_issue = epic_labels(tickets.get(repo, []))
        hidden = (repos_view.get(repo) or {}).get("shown") is False
        best: dict[Any, dict[str, Any]] = {}
        # A flow stopped as held is parked by a human, not waiting on one: that stop is not Needs You. The one
        # exception is a held stop that no hold covers any more, which needs a resume. Everything else a held flow
        # waits on (questions, merge gate, other stops) stays, carrying `held_by`.
        flow_rows = {f.get("name"): f for f in snap.get("flows") or [] if isinstance(f, dict)}
        for key, kind in _KIND_SOURCE:
            items = snap.get(key) or []
            if kind == "merge_gate":  # newest flow first: the same (created, flow) key as Orchestrator._flow_for
                items = sorted(items, key=lambda i: (str(i.get("created") or ""), str(i.get("flow") or "")),
                               reverse=True)
            for item in items:
                issue = item.get("issue")
                if issue in best:
                    continue
                row = flow_rows.get(item.get("flow")) if item.get("flow") is not None else None
                held_by = (row or {}).get("held_by") or []
                if item.get("cls") == "held" and (row is None or held_by):
                    continue
                priority = prio_by_issue.get(issue, "normal")
                # A stop is never hidden: a quietly failed ticket must always reach the human.
                if hidden and priority != "urgent" and kind != "stop":
                    continue
                cards = [c for c in item.get("cards") or [] if c.get("status", "open") == "open"] \
                    if kind == "question" else []
                best[issue] = {
                    "repo": repo, "issue": issue, "kind": kind, "priority": priority, "cards": cards,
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
                }
                if kind == "merge_gate":
                    best[issue]["head"] = item.get("head")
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
