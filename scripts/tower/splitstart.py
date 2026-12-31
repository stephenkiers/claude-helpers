"""
Tower's split card and the Start plan for a finished split parent.

A finished split parent is a flow stopped with the `split` class (see split_status.finished_split). Its parts come
from the local split record when there is one, else from the flow's `plan.split.filed`. `plan` reads GitHub and
never writes; the `start_split` command queues what `plan` returns.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Mapping, Optional, TypedDict

from scripts.flow3 import split_record, split_status
from scripts.flow3.state import FlowDir
from scripts.flow3.tickets import SplitPartInput

from . import addplan, reader, tickets
from .util import exc_line

log = logging.getLogger("tower")

START_BUDGET_SECS = 60.0  # all the GitHub reads of one Start; past it Start refuses, so a slow GitHub cannot hold the tick
START_READ_TIMEOUT_SECS = 20.0  # each issue read while Start runs (the provider's get_issue timeout)


class StartPlan(TypedDict):
    parent: int
    title: str
    parts: list[SplitPartInput]
    children: list[int]
    skipped: list[int]
    error: Optional[str]


def split_flow_map(repo: str) -> dict[int, FlowDir]:
    """Each parent's newest finished-split flow dir, from one pass over the flow dirs of ``repo``.

    The newest is the one with the latest ``created``, then the greatest name. Unreadable dirs are skipped.
    """
    best: dict[int, tuple[str, str, FlowDir]] = {}
    for fd in reader._flow_dirs(repo):
        try:
            doc = fd.load()
            issue = doc.get("issue")
            if not isinstance(issue, int) or isinstance(issue, bool):
                continue
            state = fd.flow_state()
            stop_cls = state.stop.cls if state.stop is not None else None
            if not split_status.finished_split(state.status, stop_cls):
                continue
        except Exception:
            continue
        created = doc.get("created")
        key = (created if isinstance(created, str) else "", fd.name)
        cur = best.get(issue)
        if cur is None or key > (cur[0], cur[1]):
            best[issue] = (key[0], key[1], fd)
    return {issue: entry[2] for issue, entry in best.items()}


def split_flow(repo: str, parent: int) -> Optional[FlowDir]:
    """The newest finished-split flow dir of ``parent`` (by created, then name), or None. Unreadable dirs are skipped."""
    return split_flow_map(repo).get(parent)


def _parts_from_flow(repo: str, parent: int, flow: FlowDir) -> list[split_record.SplitChild]:
    """The parts of ``parent`` whose finished-split flow dir is ``flow``: the split record when it has children,
    else the flow's `plan.split.filed`."""
    rec = split_record.read(repo, parent)
    if rec is not None and rec["children"]:
        return list(rec["children"])
    return reader._split_children(reader._split_plan(flow))  # type: ignore[return-value]


def parts_of(repo: str, parent: int) -> Optional[list[split_record.SplitChild]]:
    """The parts of a finished split parent, or None when it has no finished split flow.

    The split record is used when it has children; else the flow's `plan.split.filed` (legacy parents).
    """
    flow = split_flow(repo, parent)
    if flow is None:
        return None
    return _parts_from_flow(repo, parent, flow)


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
    """What pressing Start on ``parent``'s split card would queue. Reads only; never writes.

    A failed read refuses Start with its cause, logged and returned. Each read of the provider is bounded: the
    provider's issue read gets START_READ_TIMEOUT_SECS (restored afterwards), and the whole plan refuses once
    START_BUDGET_SECS has passed, before the next read.
    """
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
    deadline = time.monotonic() + START_BUDGET_SECS
    has_timeout = hasattr(provider, "read_timeout_secs")
    saved_timeout = provider.read_timeout_secs if has_timeout else None
    if has_timeout:
        provider.read_timeout_secs = START_READ_TIMEOUT_SECS
    try:
        return _read_plan(repo, parent, parts, children, provider, deadline)
    finally:
        if has_timeout:
            provider.read_timeout_secs = saved_timeout


def _read_plan(repo: str, parent: int, parts: list[split_record.SplitChild], children: list[int], provider: Any,
               deadline: float) -> StartPlan:
    """The GitHub reads of ``plan``: the parent, each part, then the blocked-by links of each open part."""
    def too_slow(title: str) -> StartPlan:
        return _error_plan(parent, title, children,
                           "GitHub was too slow to read #%d, so nothing was queued. Press Start again." % parent)

    if time.monotonic() > deadline:
        return too_slow("")
    try:
        pissue = provider.get_issue(parent)
    except Exception as exc:
        cause = exc_line(exc)
        log.warning("tower: %s: Start for #%d could not read #%d: %s", repo, parent, parent, cause)
        return _error_plan(parent, "", children, "Could not read #%d, so it cannot be started: %s" % (parent, cause))
    pstate = _state(pissue)
    title = str(getattr(pissue, "title", "") or "") or "Issue %d" % parent
    if pstate == "closed":
        return _error_plan(parent, title, children, "#%d is closed, so it cannot be started." % parent)
    if pstate != "open":
        return _error_plan(parent, title, children, "#%d has an unknown state on GitHub, so it cannot be started." % parent)

    opened: list[tuple[int, str, Any, Optional[list[int]]]] = []
    skipped: list[int] = []
    for part in parts:
        number = part["number"]
        if time.monotonic() > deadline:
            return too_slow(title)
        try:
            issue = provider.get_issue(number)
        except Exception as exc:
            cause = exc_line(exc)
            log.warning("tower: %s: Start for #%d could not read part #%d: %s", repo, parent, number, cause)
            return _error_plan(parent, title, children,
                               "Could not read part #%d, so #%d cannot be started: %s" % (number, parent, cause))
        state = _state(issue)
        if state == "closed":
            skipped.append(number)
        elif state == "open":
            part_title = str(getattr(issue, "title", "") or "") or part["title"]
            opened.append((number, part_title, issue, part.get("depends_on")))
        else:
            return _error_plan(parent, title, children, "Part #%d has an unknown state on GitHub, so #%d cannot be started." % (number, parent))

    out: list[SplitPartInput] = []
    for number, part_title, issue, depends_on in opened:
        requires: dict[int, None] = {}
        for dep in list(depends_on or []) + addplan.body_requirements(str(getattr(issue, "body", "") or "")):
            if dep != number:
                requires[dep] = None
        if time.monotonic() > deadline:
            return too_slow(title)
        try:
            links = provider.blocked_by(number)
        except Exception as exc:
            cause = exc_line(exc)
            log.warning("tower: %s: Start for #%d could not read the blocked-by links of part #%d: %s",
                        repo, parent, number, cause)
            return _error_plan(parent, title, children,
                               "Could not read the blocked-by links of part #%d, so #%d cannot be started: %s"
                               % (number, parent, cause))
        for dep in links:
            if dep != number:
                requires[int(dep)] = None
        out.append({"issue": number, "title": part_title, "requires": list(requires)})
    return {"parent": parent, "title": title, "parts": out, "children": children, "skipped": skipped, "error": None}


PART_STATES = ('not_queued', 'waiting', 'queued', 'running', 'needs_you', 'stopped', 'split', 'launch_failed', 'done')


class SplitPart(TypedDict):
    issue: int
    title: str
    state: str
    blocked_by: list[int]


class SplitCard(TypedDict):
    parent: int
    flow: str
    started: bool
    can_start: bool
    closed: bool
    parts: list[SplitPart]
    depends_unknown: bool


def _requires(row: Optional[dict[str, Any]]) -> list[int]:
    """The row's requires as ints (empty when there is no row)."""
    reqs = row.get("requires") if row is not None else None
    return [n for n in (reqs or []) if isinstance(n, int) and not isinstance(n, bool)]


def _newest_flow(fs: list[dict[str, Any]]) -> dict[str, Any]:
    """The newest flow row by created, then name."""
    return max(fs, key=lambda f: (str(f.get("created") or ""), str(f.get("name") or "")))


def _part_state(number: int, row: Optional[dict[str, Any]], rows_flows: list[dict[str, Any]],
                flows: list[dict[str, Any]], states: dict[int, str],
                evidence: Optional[Mapping[str, Any]] = None) -> tuple[str, list[int]]:
    """A part's state and the parts it waits for (blocked_by is non-empty only for 'waiting')."""
    if any(f.get("status") == "done" for f in rows_flows) or (row is not None and row.get("state") == "done") \
            or states.get(number) == "closed":
        return "done", []
    if rows_flows:
        f = _newest_flow(rows_flows)
        if f.get("split_into"):
            return "split", []
        st = f.get("status")
        if st in ("waiting_human", "merge_gate"):
            return "needs_you", []
        if st == "stopped":
            return "stopped", []
        return "running", []
    if row is None or row.get("state") == "removed" or row.get("source") != "tower":
        return "not_queued", []
    st = row.get("state")
    if st == "launch_failed":
        return "launch_failed", []
    if st == "launched":
        return "running", []
    if st == "queued":
        unmet = [int(e["issue"]) for e in tickets.requirement_status(_requires(row), flows, states, **(evidence or {}))
                 if not e["met"]]
        if unmet:
            return "waiting", unmet
        return "queued", []
    if st == "ready_to_close":
        # An epic part waiting for a person to close it: nothing Start does changes it.
        return "needs_you", []
    return "not_queued", []


def card(repo: str, parent: int, rows: list[dict], flows: list[dict], states: dict[int, str]) -> Optional[SplitCard]:
    """The split card for ``parent``, or None. Read-only: ``rows`` are registry rows, ``flows`` flow rows.

    None when there is no finished split flow, or when a flow row for the parent has no ``split_into``
    (that other flow carries the issue).
    """
    fd = split_flow(repo, parent)
    if fd is None:
        return None
    return card_for_flow(repo, parent, fd, rows, flows, states)


def card_for_flow(repo: str, parent: int, fd: FlowDir, rows: list[dict], flows: list[dict],
                  states: dict[int, str], evidence: Optional[Mapping[str, Any]] = None) -> Optional[SplitCard]:
    """``card`` for a parent whose finished-split flow dir ``fd`` is already known (see ``split_flow_map``).

    The server finds every parent's flow dir in one pass and calls this for each, so a snapshot scans the flow
    dirs once per repo rather than twice per parent. ``evidence`` holds the ``rows``, ``merged``, ``unverified`` and
    ``strict`` arguments of ``tickets.requirement_status``, so a part waits here exactly when it waits on the board.
    """
    if any(f.get("issue") == parent and not f.get("split_into") for f in flows):
        return None
    children = _parts_from_flow(repo, parent, fd)

    by_issue: dict[int, dict[str, Any]] = {}
    for r in rows:
        if isinstance(r.get("issue"), int):
            by_issue[r["issue"]] = r
    prow = by_issue.get(parent)
    closed = bool((prow is not None and prow.get("state") == "done") or states.get(parent) == "closed")
    started = bool(prow is not None and prow.get("kind") == "epic" and prow.get("state") != "removed")
    parent_requires = set(_requires(prow))

    parts: list[SplitPart] = []
    for child in children:
        number = child["number"]
        row = by_issue.get(number)
        rows_flows = [f for f in flows if f.get("issue") == number]
        state, blocked = _part_state(number, row, rows_flows, flows, states, evidence)
        parts.append({"issue": number, "title": child["title"], "state": state, "blocked_by": blocked})

    missing = any(c["number"] not in parent_requires for c in children)
    not_queued = any(p["state"] == "not_queued" for p in parts)
    can_start = (not closed) and ((not started) or missing or not_queued)

    return {
        "parent": parent,
        "flow": fd.name,
        "started": started,
        "can_start": can_start,
        "closed": closed,
        "parts": parts,
        "depends_unknown": any(c.get("depends_on") is None for c in children),
    }
