"""
Tower's split card and the Start plan for a finished split parent.

A finished split parent is a flow stopped with the `split` class (see split_status.finished_split). Its parts come
from the local split record when there is one, else from the flow's `plan.split.filed`. `plan` reads GitHub and
never writes; the `start_split` command queues what `plan` returns.
"""

from __future__ import annotations

from typing import Any, Optional, TypedDict

from scripts.flow3 import split_record, split_status
from scripts.flow3.state import FlowDir
from scripts.flow3.tickets import SplitPartInput

from . import addplan, reader, tickets


class StartPlan(TypedDict):
    parent: int
    title: str
    parts: list[SplitPartInput]
    children: list[int]
    skipped: list[int]
    error: Optional[str]


def split_flow(repo: str, parent: int) -> Optional[FlowDir]:
    """The newest finished-split flow dir of ``parent`` (by created, then name), or None. Unreadable dirs are skipped."""
    best: Optional[tuple[str, str, FlowDir]] = None
    for fd in reader._flow_dirs(repo):
        try:
            doc = fd.load()
            if doc.get("issue") != parent:
                continue
            state = fd.flow_state()
            stop_cls = state.stop.cls if state.stop is not None else None
            if not split_status.finished_split(state.status, stop_cls):
                continue
        except Exception:
            continue
        created = doc.get("created")
        key = (created if isinstance(created, str) else "", fd.name)
        if best is None or key > (best[0], best[1]):
            best = (key[0], key[1], fd)
    return best[2] if best is not None else None


def parts_of(repo: str, parent: int) -> Optional[list[split_record.SplitChild]]:
    """The parts of a finished split parent, or None when it has no finished split flow.

    The split record is used when it has children; else the flow's `plan.split.filed` (legacy parents).
    """
    flow = split_flow(repo, parent)
    if flow is None:
        return None
    rec = split_record.read(repo, parent)
    if rec is not None and rec["children"]:
        return list(rec["children"])
    return reader._split_children(reader._split_plan(flow))  # type: ignore[return-value]


def _error_plan(parent: int, title: str, children: list[int], error: str) -> StartPlan:
    return {"parent": parent, "title": title, "parts": [], "children": children, "skipped": [], "error": error}


def _state(issue: Any) -> str:
    """'open', 'closed' (closed or merged) or 'unknown'."""
    state = str(getattr(issue, "state", "") or "").lower()
    if state == "open":
        return "open"
    if state in ("closed", "merged"):
        return "closed"
    return "unknown"


def plan(repo: str, parent: int, provider: Any) -> StartPlan:
    """What pressing Start on ``parent``'s split card would queue. Reads only; never writes."""
    if tickets.issue_flow_status(repo, parent) != "split":
        return _error_plan(parent, "", [], "#%d is not a finished split, so it cannot be started." % parent)
    parts = parts_of(repo, parent)
    if not parts:
        return _error_plan(parent, "", [], "#%d has no recorded split parts to start." % parent)
    if provider is None:
        return _error_plan(parent, "", [p["number"] for p in parts],
                           "No issue provider is configured for this repo, so #%d cannot be started." % parent)
    children = [p["number"] for p in parts]
    row = next((t for t in tickets.load(repo) if t.get("issue") == parent), None)
    if row is not None and row.get("state") == "done":
        return _error_plan(parent, "", children, "#%d is already done, so it cannot be started." % parent)
    try:
        pissue = provider.get_issue(parent)
    except Exception:
        return _error_plan(parent, "", children, "Could not read #%d from GitHub, so it cannot be started." % parent)
    pstate = _state(pissue)
    title = str(getattr(pissue, "title", "") or "") or "Issue %d" % parent
    if pstate == "closed":
        return _error_plan(parent, title, children, "#%d is closed, so it cannot be started." % parent)
    if pstate != "open":
        return _error_plan(parent, title, children, "#%d has an unknown state on GitHub, so it cannot be started." % parent)

    opened: list[tuple[int, Any, Optional[list[int]]]] = []
    skipped: list[int] = []
    for part in parts:
        number = part["number"]
        try:
            issue = provider.get_issue(number)
        except Exception:
            return _error_plan(parent, title, children, "Could not read part #%d from GitHub, so #%d cannot be started." % (number, parent))
        state = _state(issue)
        if state == "closed":
            skipped.append(number)
        elif state == "open":
            opened.append((number, issue, part.get("depends_on")))
        else:
            return _error_plan(parent, title, children, "Part #%d has an unknown state on GitHub, so #%d cannot be started." % (number, parent))

    out: list[SplitPartInput] = []
    for number, issue, depends_on in opened:
        requires: dict[int, None] = {}
        for dep in list(depends_on or []) + addplan.body_requirements(str(getattr(issue, "body", "") or "")):
            if dep != number:
                requires[dep] = None
        if depends_on is None:
            try:
                for dep in provider.blocked_by(number):
                    if dep != number:
                        requires[int(dep)] = None
            except Exception:
                return _error_plan(parent, title, children, "Could not read the blocked-by links of part #%d, so #%d cannot be started." % (number, parent))
        out.append({"issue": number, "title": title, "requires": list(requires)})
    return {"parent": parent, "title": title, "parts": out, "children": children, "skipped": skipped, "error": None}
