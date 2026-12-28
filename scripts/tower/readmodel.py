"""Tower's per-ticket read model: the lifecycle, stage, needs-you kind, holds, blocking and priority reason
that the ticket rows show. One repo at a time.

``ticket_read_model(rows, flows, waiting)`` is pure. ``rows`` are one repo's linked ticket rows (``requires`` as
dicts with ``issue`` and ``met``), ``flows`` its flow rows, and ``waiting`` the ``issue -> kind`` map from
``needs.waiting_issues``. The result is keyed by issue; rows without an int issue are skipped.
"""
from __future__ import annotations

from typing import Any, Literal, Mapping, Optional, TypedDict

from scripts.flow3.tickets import plain_requires, priority_origins, read_priority


TicketState = Literal["not_started", "running", "done", "ready_to_close"]
NeedsYouKind = Literal["decision", "problem", "merge", "information", "your_steps"]


class PriorityReason(TypedDict):
    own: int
    effective: int
    inherited_from: list[int]  # issues of the live tickets whose own priority raised this one; empty when none did


class EpicLink(TypedDict):
    issue: int
    title: str
    siblings: list[int]


class TicketReadModel(TypedDict):
    registry_state: Optional[str]
    ticket_state: Optional[TicketState]
    stage: Optional[str]
    needs_you: bool
    needs_you_kind: Optional[NeedsYouKind]
    held: bool
    blocked: bool
    blocking: bool  # always bool(blocks)
    blocks: list[int]  # sorted: the unfinished tickets (never epics) that wait on this one
    priority_reason: PriorityReason
    epic_links: list[EpicLink]
    waits_on_steps: list[int]  # unmet requirements that are parked on the human's steps


# What a waiting item of the human's kind becomes on the ticket row.
_NEEDS_YOU_KIND: dict[str, NeedsYouKind] = {"merge_gate": "merge", "question": "decision", "stop": "problem",
                                            "human_steps": "your_steps"}
_STARTED = ("running", "done", "ready_to_close")


def _is_issue(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _links(row: dict[str, Any]) -> list[tuple[int, bool]]:
    """(requirement issue, met) for each requirement of a row. Plain ints carry no ``met``, so they are unmet."""
    entries = row.get("requires", row.get("depends_on")) or []
    out: list[tuple[int, bool]] = []
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict):
            if _is_issue(entry.get("issue")):
                out.append((entry["issue"], bool(entry.get("met"))))
        elif _is_issue(entry):
            out.append((entry, False))
    return out


def _newest(flows: list[dict[str, Any]]) -> dict[str, Any]:
    return max(flows, key=lambda f: (str(f.get("created") or ""), str(f.get("name") or "")))


def ticket_read_model(rows: list[dict[str, Any]], flows: list[dict[str, Any]],
                      waiting: Mapping[int, str]) -> dict[int, TicketReadModel]:
    by_issue: dict[int, dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, dict) and _is_issue(row.get("issue")):
            by_issue[row["issue"]] = row
    valid = list(by_issue.values())

    flows_of: dict[int, list[dict[str, Any]]] = {}
    for flow in flows:
        if isinstance(flow, dict) and _is_issue(flow.get("issue")):
            flows_of.setdefault(flow["issue"], []).append(flow)

    def own_state(issue: int, row: dict[str, Any]) -> Optional[TicketState]:
        state = row.get("state")
        fl = flows_of.get(issue, [])
        if state == "removed":
            return None
        if state == "done":
            return "done"
        if state == "ready_to_close":
            return "ready_to_close"
        if any(f.get("status") == "done" for f in fl) and state != "queued":
            return "done"
        if state == "launched":
            return "running"
        if any(f.get("status") not in ("done", "unreadable") for f in fl):
            return "running"
        return "not_started"

    def state_of(issue: int, visiting: frozenset[int]) -> Optional[TicketState]:
        row = by_issue.get(issue)
        if row is None:
            return None
        if issue in visiting:  # a cycle of epics ends here
            return "not_started"
        if row.get("kind") == "epic" and row.get("state") not in ("removed", "done", "ready_to_close"):
            # Epic rule: running once a member has started or finished, or one of its requirement links is met.
            inner = visiting | {issue}
            for dep, met in _links(row):
                if met or state_of(dep, inner) in _STARTED:
                    return "running"
            return "not_started"
        return own_state(issue, row)

    ticket_state = {issue: state_of(issue, frozenset()) for issue in by_issue}

    def stage_of(issue: int) -> Optional[str]:
        fl = flows_of.get(issue, [])
        if ticket_state[issue] == "done":
            pool = [f for f in fl if f.get("status") == "done"]
        else:
            pool = [f for f in fl if f.get("status") not in ("done", "unreadable")]
        if not pool:
            return None
        return _newest(pool).get("stage") or None

    def kind_of(issue: int, row: dict[str, Any]) -> Optional[NeedsYouKind]:
        if issue in waiting:
            return _NEEDS_YOU_KIND.get(waiting[issue])
        if row.get("kind") == "epic" and row.get("state") == "ready_to_close":
            return "information"
        # A failed launch stays failed until a human requeues it, so it needs them, unless a flow is live or already finished.
        live = any(f.get("status") not in ("done", "unreadable") for f in flows_of.get(issue, []))
        if row.get("state") == "launch_failed" and not live and ticket_state[issue] != "done":
            return "problem"
        return None

    blocked = {
        issue: ticket_state[issue] not in (None, "done") and row.get("kind") != "epic"
        and any(not met for _, met in _links(row))
        for issue, row in by_issue.items()
    }

    def blocks_of(issue: int) -> list[int]:
        # blocking means top level only: a ticket that is itself blocked is reported only as blocked.
        if ticket_state[issue] in (None, "done") or blocked[issue]:
            return []
        return sorted(
            other for other, row in by_issue.items()
            if other != issue and row.get("kind") != "epic" and ticket_state[other] not in (None, "done")
            and any(dep == issue and not met for dep, met in _links(row)))

    origins = priority_origins(plain_requires(valid))

    epics = sorted((r for r in valid if r.get("kind") == "epic" and r.get("state") not in ("removed", "done")),
                   key=lambda r: r["issue"])

    def epic_links_of(issue: int) -> list[EpicLink]:
        out: list[EpicLink] = []
        for epic in epics:
            members = sorted({dep for dep, _ in _links(epic)})
            if issue in members:
                out.append(EpicLink(issue=epic["issue"], title=epic.get("title") or "",
                                    siblings=[m for m in members if m != issue]))
        return out

    result: dict[int, TicketReadModel] = {}
    for issue, row in by_issue.items():
        own = int(read_priority(row.get("priority")))
        effective, inherited = origins.get(issue, (own, []))
        is_held = any(isinstance(h, dict) and h.get("scope") != "shutdown" for h in row.get("held_by") or [])
        kind = kind_of(issue, row)
        blocks = blocks_of(issue)
        result[issue] = TicketReadModel(
            registry_state=row.get("state"),
            ticket_state=ticket_state[issue],
            stage=stage_of(issue),
            needs_you=kind is not None,
            needs_you_kind=kind,
            held=is_held,
            blocked=blocked[issue],
            blocking=bool(blocks),
            blocks=blocks,
            priority_reason=PriorityReason(own=own, effective=int(effective), inherited_from=list(inherited)),
            epic_links=epic_links_of(issue),
            waits_on_steps=sorted({dep for dep, met in _links(row) if not met and waiting.get(dep) == "human_steps"}),
        )
    return result
