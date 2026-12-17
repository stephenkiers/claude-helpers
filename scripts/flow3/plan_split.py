"""
When a plan is too large for one ticket, and whether a proposed split of it into linked tickets holds (#944).

The rule: a plan with more units than the repo's `plan.split_over_units` (default 5; 0 turns it off) is offered a
split into linked tickets, and the human chooses split or continue. A proposed split (schemas.PLAN_SPLIT) is
accepted only when every plan unit lands in exactly one ticket, no ticket is itself over the limit, tickets only
come after earlier tickets, and a unit's dependency sits in its own ticket or one its ticket comes after.

Everything here is pure: no I/O, no model call, no provider. steps/plan_split_step.py does the
rest: it asks the plan synthesis for the split, shows the card, files the tickets and stops the original flow.
"""

from typing import Any, Dict, List, Mapping, Optional, Set

__all__ = ["SPLIT_ID", "oversize", "validate_split", "split_question", "ticket_bodies"]

SPLIT_ID = "plan-split"


def _units(plan: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The plan's units that are dicts, as validate_plan in steps/plan.py counts them."""
    raw = plan.get("units")
    return [u for u in raw if isinstance(u, dict)] if isinstance(raw, list) else []


def _tickets(split: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw = split.get("tickets")
    return [t for t in raw if isinstance(t, dict)] if isinstance(raw, list) else []


def _str_list(value: Any) -> List[str]:
    return [str(v) for v in value] if isinstance(value, list) else []


def _after(ticket: Mapping[str, Any]) -> List[Any]:
    raw = ticket.get("after")
    return list(raw) if isinstance(raw, list) else []


def _is_index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def oversize(plan: Mapping[str, Any], limit: int) -> bool:
    """True when the limit is on (above 0) and the plan has more units than it."""
    return limit > 0 and len(_units(plan)) > limit


def _earlier(tickets: List[Dict[str, Any]], index: int) -> Set[int]:
    """Indexes of the tickets `index` comes after, directly or through other tickets (valid references only)."""
    seen: Set[int] = set()
    stack = [a for a in _after(tickets[index]) if _is_index(a) and 0 <= a < index]
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(a for a in _after(tickets[cur]) if _is_index(a) and 0 <= a < cur)
    return seen


def _test_ids(plan: Mapping[str, Any]) -> List[str]:
    """The ids of the plan's test specs, in order."""
    raw = plan.get("test_spec")
    if not isinstance(raw, list):
        return []
    return [str(t.get("id")) for t in raw if isinstance(t, dict) and t.get("id")]


def _test_errors(plan: Mapping[str, Any], tickets: List[Dict[str, Any]]) -> List[str]:
    """Each plan test spec id is in exactly one ticket's `tests`; no unknown ids; no two tickets share a title."""
    errors: List[str] = []
    known = _test_ids(plan)
    known_set = set(known)
    owner: Dict[str, int] = {}
    for i, ticket in enumerate(tickets):
        n = i + 1
        for tid in _str_list(ticket.get("tests")):
            if tid not in known_set:
                errors.append("ticket %d names test spec %s, which is not in the plan" % (n, tid))
            elif tid in owner:
                errors.append("test spec %s is in more than one ticket (%d and %d)" % (tid, owner[tid] + 1, n))
            else:
                owner[tid] = i
    for tid in known:
        if tid not in owner:
            errors.append("test spec %s is not in any ticket" % tid)
    seen_titles: Dict[str, int] = {}
    for i, ticket in enumerate(tickets):
        key = str(ticket.get("title") or "").strip().casefold()
        if not key:
            continue
        if key in seen_titles:
            errors.append("ticket %d and ticket %d have the same title" % (seen_titles[key] + 1, i + 1))
        else:
            seen_titles[key] = i
    return errors


def validate_split(plan: Mapping[str, Any], split: Mapping[str, Any], limit: int) -> List[str]:
    """Plain-sentence errors, empty when the proposed split is acceptable. Tickets are numbered from 1."""
    errors: List[str] = []
    tickets = _tickets(split)
    if len(tickets) < 2:
        errors.append("a split needs at least two tickets, and this one has %d" % len(tickets))
    units = _units(plan)
    plan_ids = [str(u.get("id")) for u in units]
    known = set(plan_ids)
    owner: Dict[str, int] = {}
    for i, ticket in enumerate(tickets):
        n = i + 1
        if not str(ticket.get("title") or "").strip():
            errors.append("ticket %d has no title" % n)
        ids = _str_list(ticket.get("units"))
        if not ids:
            errors.append("ticket %d has no units" % n)
        if limit > 0 and len(ids) > limit:
            errors.append("ticket %d has %d units, more than the limit of %d" % (n, len(ids), limit))
        for uid in ids:
            if uid not in known:
                errors.append("ticket %d names unit %s, which is not in the plan" % (n, uid))
            elif uid in owner:
                errors.append("unit %s is in more than one ticket (%d and %d)" % (uid, owner[uid] + 1, n))
            else:
                owner[uid] = i
        for ref in _after(ticket):
            if not _is_index(ref) or not 0 <= ref < i:
                errors.append("ticket %d comes after %r, which is not an earlier ticket in the list" % (n, ref))
    for uid in plan_ids:
        if uid not in owner:
            errors.append("unit %s is not in any ticket" % uid)
    errors.extend(_test_errors(plan, tickets))
    for u in units:
        uid = str(u.get("id"))
        here: Optional[int] = owner.get(uid)
        if here is None:
            continue
        for dep in _str_list(u.get("after")):
            there = owner.get(dep)
            if there is None or there == here or there in _earlier(tickets, here):
                continue
            errors.append("unit %s (ticket %d) depends on unit %s (ticket %d), but ticket %d does not come after "
                          "ticket %d" % (uid, here + 1, dep, there + 1, here + 1, there + 1))
    return errors


def _unit_titles(plan: Mapping[str, Any]) -> Dict[str, str]:
    return {str(u.get("id")): str(u.get("title") or u.get("id")) for u in _units(plan)}


def _after_numbers(ticket: Mapping[str, Any]) -> List[str]:
    return [str(a + 1) for a in _after(ticket) if _is_index(a)]


def split_question(plan: Mapping[str, Any], split: Mapping[str, Any], limit: int) -> Dict[str, Any]:
    """The card that asks the human to split the oversized plan into linked tickets or continue as one."""
    tickets = _tickets(split)
    count, k = len(_units(plan)), len(tickets)
    titles = _unit_titles(plan)
    lines: List[str] = []
    for i, ticket in enumerate(tickets):
        line = "%d. %s: %s" % (i + 1, ticket.get("title") or "",
                               ", ".join(titles.get(uid, uid) for uid in _str_list(ticket.get("units"))))
        after = _after_numbers(ticket)
        if after:
            line += "; after %s" % ", ".join(after)
        lines.append(line)
    why = str(split.get("why") or "").strip()
    if why:
        lines.append(why)
    split_outcome = "The tickets are filed, linked in order, and this flow stops; each is then planned and run on its own."
    return {
        "id": SPLIT_ID,
        "question": "This plan has %d units, more than the %d this repo allows in one ticket. Split it into %d "
                    "linked tickets, or continue as one?" % (count, limit, k),
        "context": "\n".join(lines),
        "options": [
            {"id": "split", "label": "Split into %d tickets" % k, "consequence": split_outcome},
            {"id": "continue", "label": "Continue as one ticket",
             "consequence": "The work starts from this plan as it stands; larger tickets have taken more review "
                            "rounds and cost more."},
        ],
        "recommended": "split", "kind": "behaviour", "reversible": False,
        "expert_views": [{"expert": "The plan size rule", "favours": "split",
                          "why": "plan.split_over_units is %d and this plan has %d units." % (limit, count)}],
        "outcome": split_outcome,
        "themes": ["plan-split"], "must_ask": True,
    }


def ticket_bodies(issue: int, plan: Mapping[str, Any], split: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The text of each proposed ticket, in order: {"title", "body", "after": [indexes], "tests": [ids]}. Plain text,
    not filed. A ticket with no `tests` list (a proposal saved before tests were assigned) says so in its Tests section."""
    by_id = {str(u.get("id")): u for u in _units(plan)}
    out: List[Dict[str, Any]] = []
    for ticket in _tickets(split):
        work: List[str] = []
        for uid in _str_list(ticket.get("units")):
            unit = by_id.get(uid, {})
            files = ", ".join(str(f) for f in unit.get("files") or [])
            work.append("- %s%s" % (unit.get("title") or uid, " (%s)" % files if files else ""))
        if isinstance(ticket.get("tests"), list):
            tests = _str_list(ticket.get("tests"))
            tests_text = "\n".join("- %s" % t for t in tests) if tests else "No test specs are assigned to this ticket."
        else:
            tests = []
            tests_text = "test specs were not assigned for this ticket"
        parts = [str(ticket.get("summary") or "").strip(), "Split from #%d." % issue,
                 "## Work\n\n" + "\n".join(work), "## Tests\n\n" + tests_text,
                 "## Goal\n\n" + str(plan.get("goal") or "")]
        out.append({"title": str(ticket.get("title") or ""), "body": "\n\n".join(p for p in parts if p) + "\n",
                    "after": [a for a in _after(ticket) if _is_index(a)], "tests": tests})
    return out
