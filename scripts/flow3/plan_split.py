"""
When a plan is too large for one ticket, and whether a proposed split of it into linked tickets holds (#944).

The rule: a plan with more units than the repo's `plan.split_over_units` (default 5; 0 turns it off) is offered a
split into linked tickets, and the human chooses split or continue. A proposed split (schemas.PLAN_SPLIT) is
accepted only when every plan unit lands in exactly one ticket, no ticket is itself over the limit, tickets only
come after earlier tickets, and a unit's dependency sits in its own ticket or one its ticket comes after.

Everything here is pure: no I/O, no model call, no provider. steps/plan_split_step.py does the
rest: it asks the plan synthesis for the split, shows the card, files the tickets and stops the original flow.
"""

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from scripts.flow3.split_record import InheritedRuling

__all__ = ["SPLIT_ID", "MAX_BODY", "DECIDED_HEADING", "oversize", "validate_split", "split_question", "defuse",
           "quote", "inherited_from_log", "ticket_bodies", "decided_section", "gap_ticket", "GAP_PREFIX",
           "INHERIT_EDIT_ID", "DEPENDENCY_LINE", "TASK_LINE"]

# What counts as a dependency line in a ticket body: one of the phrases Requires, Blocked by, Depends on or Needs
# at line start (after an optional bullet, checkbox or emphasis), with #N directly after the phrase. So prose such
# as 'Needs a decision on #5' is not a dependency. tower/addplan reads bodies with these; defuse quotes by them.
DEPENDENCY_LINE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\[[ xX]\]\s+)?[*_]*(?:requires|blocked\s+by|depends\s+on|needs)\b"
                             r"[*_]*\s*:?[*_]*\s*(#\d{1,10}.*)$", re.IGNORECASE)
TASK_LINE = re.compile(r"^\s*[-*+]\s+\[[ xX]\]\s+#(\d{1,10})\b")

SPLIT_ID = "plan-split"
MAX_BODY = 60000  # GitHub's issue body limit, with room kept for the cut note
DECIDED_HEADING = "## Already decided (do not ask again)"
CONFIRM_ID = "plan-confirm"  # the plan's control choice; kept only when the human wrote free words or a reason
CONFIRM_QUESTION = "Change you asked for before work started"
INHERIT_EDIT_ID = "plan-inherit-edit"  # the child's choice between its edited and its saved decided list
GAP_PREFIX = "split-ready-"  # the readiness gap cards: split-ready-<ticket index>-<n>
WORK_NOTE = "(from the parent plan; background to check against current code)"


def gap_ticket(question_id: str) -> Optional[int]:
    """The ticket index a readiness gap card belongs to, read from its id 'split-ready-<ticket>-<n>'; None otherwise."""
    parts = str(question_id or "").split("-")
    if len(parts) == 4 and parts[:2] == ["split", "ready"] and parts[2].isdigit():
        return int(parts[2])
    return None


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
            errors.append("ticket %d and ticket %d have the same title: %s"
                          % (seen_titles[key] + 1, i + 1, str(ticket.get("title")).strip()))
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
    split_outcome = ("The tickets carry your earlier answers. You may get one round of questions about gaps; then they "
                     "are filed, linked in order, and this flow stops.")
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


def defuse(text: str) -> str:
    """Prefix '> ' to every line that a dependency reader would match, so model- or human-written text in a child
    body cannot declare a dependency. Matched lines are: DEPENDENCY_LINE (read by tower's
    addplan.body_requirements), TASK_LINE (read by addplan.task_list_refs), and provider.DEPENDS (read by
    provider.dependency_numbers). DEPENDS is a subset of DEPENDENCY_LINE; it is named so the guarantee holds if
    either changes. Other lines are returned unchanged. Idempotent: a prefixed line starts with '>' and matches
    none of them."""
    from scripts.flow3 import provider  # lazy: keeps this module's import graph small

    lines: List[str] = []
    # splitlines, as the readers do: a lone CR or U+2028 also starts a new line for them.
    for line in str(text).splitlines():
        hit = DEPENDENCY_LINE.match(line) or TASK_LINE.match(line) or provider.DEPENDS.match(line)
        lines.append("> " + line if hit else line)
    return "\n".join(lines)


def quote(text: str) -> str:
    """Every line of the text prefixed with '> '. Empty text stays empty."""
    if not str(text).strip():
        return ""
    return "\n".join("> " + line for line in str(text).splitlines())


def _dict_list(value: Any) -> List[Dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _inline(text: Any) -> str:
    """The text on one line: runs of whitespace, newlines included, become single spaces."""
    return " ".join(str(text if text is not None else "").split())


def inherited_from_log(rows: Sequence[Mapping[str, Any]], flow_name: str, parent: int) -> List[InheritedRuling]:
    """The parent flow's answers a split child inherits, read from the decision log rows (oldest first).

    Kept: rows of this flow whose source is 'human' or 'epic:<R>'. Left out: the plan-split card and the split-ready
    gap cards, and panel, principle, driver and recommended answers (every other source). The plan-confirm control
    choice is kept only when the human wrote free words or a reason. A row the human overruled is replaced: any row
    of the same (flow, id) before an overrule is dropped, so the overruling row's answer stands. The latest row per
    (id, question) is kept. Each kept row becomes an InheritedRuling, its answer_text the option label (or the free text)."""
    mine = [(i, r) for i, r in enumerate(rows) if isinstance(r, Mapping) and r.get("flow") == flow_name]
    # Keyed by (id, question): question ids are reused for different questions (#1217).
    last_overrule: Dict[Tuple[str, str], int] = {}
    for i, r in mine:
        if r.get("overruled") and r.get("id"):
            last_overrule[(str(r.get("id")), str(r.get("question") or ""))] = i
    picked: List[Tuple[int, InheritedRuling]] = []
    for i, r in mine:
        qid = str(r.get("id") or "")
        source = str(r.get("source") or "")
        raw_question = str(r.get("question") or "")
        # The child's own edited-section choice is about this ticket's text, not a decision to pass on.
        if not qid or qid == SPLIT_ID or qid == INHERIT_EDIT_ID or qid.startswith(GAP_PREFIX):
            continue
        key = (qid, raw_question)
        if key in last_overrule and i < last_overrule[key]:
            continue
        if not (source == "human" or source.startswith("epic:")):
            continue
        options = [{"id": str(o.get("id") or ""), "label": str(o.get("label") or "")} for o in _dict_list(r.get("options"))]
        option_ids = {o["id"] for o in options}
        answer = str(r.get("answer") or "")
        answer_text = str(r.get("answer_text") or "")
        # A grouped approval's reason is text the system wrote, not the human's words.
        reason = "" if r.get("answered_in_group") else str(r.get("reason") or "").strip()
        label = next((o["label"] for o in options if answer and o["id"] == answer), "")
        question = raw_question
        if qid == CONFIRM_ID:
            free = bool(answer_text.strip()) and answer_text not in option_ids and answer_text != label
            if not (free or reason):
                continue
            question = CONFIRM_QUESTION
        ruling: InheritedRuling = {
            "parent": int(parent), "question_id": qid, "stage": str(r.get("stage") or ""),
            "kind": str(r.get("kind") or ""), "question": question, "options": options, "option_id": answer,
            "answer_text": label or answer_text or answer, "reason": reason, "source": source,
        }
        picked.append((i, ruling))
    latest: Dict[Tuple[str, str], int] = {}
    for pos, (_, ruling) in enumerate(picked):
        latest[(ruling["question_id"], ruling["question"])] = pos
    return [ruling for pos, (_, ruling) in enumerate(picked)
            if latest[(ruling["question_id"], ruling["question"])] == pos]


def decided_section(body: str) -> Optional[str]:
    """The text between DECIDED_HEADING and the next '## ' heading (surrounding blank lines removed), or None when
    the body has no such heading."""
    lines = str(body).split("\n")
    start = next((i for i, line in enumerate(lines) if line.strip() == DECIDED_HEADING), None)
    if start is None:
        return None
    end = next((j for j in range(start + 1, len(lines)) if lines[j].startswith("## ")), len(lines))
    return "\n".join(lines[start + 1:end]).strip("\n")


def _decision_line(issue: int, row: Mapping[str, Any]) -> str:
    question = _inline(row.get("question")) or str(row.get("question_id") or "")
    option_id = str(row.get("option_id") or "")
    label = ""
    if option_id:
        label = next((_inline(o.get("label")) for o in _dict_list(row.get("options"))
                      if str(o.get("id") or "") == option_id), "")
    answer = label or _inline(row.get("answer_text")) or _inline(option_id) or "(no answer recorded)"
    return "- Question: %s Answer: %s. Decided by you on #%d when it was split." % (question, answer, issue)


def _note(left: List[str]) -> str:
    return "Shortened to fit GitHub: left out %s.\n" % "; ".join(left) if left else ""


def _fit(build: Any, sanitize: Any) -> str:
    """The body for the first cut stage that fits MAX_BODY with its note. Stages, in order: decision reasons, the
    other-interfaces list, step text. Then, if still too long, the end of the text is cut. Deterministic."""
    body = ""
    left: List[str] = []
    for stage in range(4):
        text, left = build(stage)
        # defuse runs last: sanitize can delete a closing keyword and so bring a dependency line to the start of a line.
        # defuse drops the trailing newline, so the note goes on its own line after the 'Split from #N.' line.
        body = defuse(sanitize(text)).rstrip("\n")
        note = _note(left)
        joined = body + "\n" + note if note else body
        if len(joined) <= MAX_BODY:
            return joined
    left = left + ["the end of the text, beyond what GitHub accepts"]
    note = _note(left)
    return body[: MAX_BODY - len(note) - 1] + "\n" + note


def ticket_bodies(issue: int, plan: Mapping[str, Any], split: Mapping[str, Any],
                  decisions: Sequence[InheritedRuling] = (), directions: Sequence[str] = ()) -> List[Dict[str, Any]]:
    """The text of each proposed ticket, in order: {"title", "body", "after": [indexes], "tests": [ids], "decided"}.
    Plain text, not filed. Sections, in order: the summary; DECIDED_HEADING (each decision, then its quoted reason,
    then the directions quoted, or '(none)'); Work; Tests; Interfaces; the sibling tickets; Goal and non-goals; then
    'Split from #N.'. Every model- or human-written line goes through defuse, so the body declares no dependency
    except the 'Depends on:' lines the provider adds for `after` (which this text never includes)."""
    from scripts.flow3.sanitize import sanitize_body  # a leaf module: the step runtime is not needed for the pure parts

    by_id = {str(u.get("id")): u for u in _units(plan)}
    titles = _unit_titles(plan)
    acc_text = {str(a.get("id")): _inline(a.get("text") or a.get("id")) for a in _dict_list(plan.get("acceptance_criteria"))}
    specs = {str(t.get("id")): t for t in _dict_list(plan.get("test_spec"))}
    interfaces = _dict_list(plan.get("interfaces"))
    edits = _dict_list(plan.get("existing_test_edits"))
    untestable = _inline(plan.get("untestable_reason"))
    goal = str(plan.get("goal") or "").strip()
    non_goals = _str_list(plan.get("non_goals"))
    tickets = _tickets(split)
    rulings = [d for d in decisions if isinstance(d, Mapping)]
    dirs = [str(d).strip() for d in directions if str(d).strip()]
    out: List[Dict[str, Any]] = []
    for i, ticket in enumerate(tickets):
        units = [by_id.get(u, {"id": u, "title": u}) for u in _str_list(ticket.get("units"))]
        files = {f for u in units for f in _str_list(u.get("files"))}
        before = _earlier(tickets, i)

        def build(stage: int, ticket: Mapping[str, Any] = ticket, units: List[Dict[str, Any]] = units,
                  files: Set[str] = files, before: Set[int] = before) -> Tuple[str, List[str]]:
            left: List[str] = []
            # Already decided: reasons are the first thing cut (stage 1 and later).
            dl: List[str] = []
            dropped_reasons = False
            for row in rulings:
                dl.append(_decision_line(issue, row))
                reason = str(row.get("reason") or "").strip()
                if reason:
                    if stage >= 1:
                        dropped_reasons = True
                    else:
                        dl.append(quote(defuse(reason)))
            if dropped_reasons:
                left.append("decision reasons")
            dl += [quote(defuse(d)) for d in dirs]
            decided_text = defuse("\n".join(dl)) if dl else "(none)"
            # Work: each unit's title and files, its steps (cut at stage 3) and the acceptance criteria it names.
            wl: List[str] = []
            dropped_steps = False
            for u in units:
                fl = _str_list(u.get("files"))
                wl.append("- %s%s" % (_inline(u.get("title") or u.get("id")),
                                      (" (files: %s)" % ", ".join(fl)) if fl else ""))
                for s in _str_list(u.get("steps")):
                    if stage >= 3:
                        dropped_steps = True
                    else:
                        wl.append("  - Step: %s" % _inline(s))
                for aid in _str_list(u.get("acceptance")):
                    wl.append("  - Acceptance: %s" % acc_text.get(aid, _inline(aid)))
            if dropped_steps:
                left.append("step text")
            work_text = defuse("\n".join(wl)) or "(no units)"
            # Tests: this ticket's own specs only, then the unit files' existing-test edits and any untestable reason.
            tl: List[str] = []
            if isinstance(ticket.get("tests"), list):
                tids = _str_list(ticket.get("tests"))
                for tid in tids:
                    spec = specs.get(tid)
                    if spec is None:
                        tl.append("- %s" % tid)
                    else:
                        tl.append("- %s: %s (%s)" % (tid, _inline(spec.get("behaviour")), _inline(spec.get("test_file"))))
                if not tids:
                    tl.append("No test specs are assigned to this ticket.")
            else:
                tl.append("test specs were not assigned for this ticket")
            for e in edits:
                f = str(e.get("file") or "")
                if f and f in files:
                    tl.append("- Existing test to change: %s: %s" % (_inline(f), _inline(e.get("why"))))
            if untestable:
                tl.append("Untestable: %s" % untestable)
            tests_text = defuse("\n".join(tl))
            # Interfaces: those whose file is one of this ticket's unit files, then the rest (cut at stage 2).
            own: List[str] = []
            other: List[str] = []
            for it in interfaces:
                f = str(it.get("file") or "")
                line = "- %s: %s%s" % (_inline(it.get("name")), _inline(it.get("signature")),
                                       (" (%s)" % _inline(f)) if f else "")
                (own if f and f in files else other).append(line)
            il = own or ["(none of this ticket's units define or use a planned interface)"]
            if other:
                if stage >= 2:
                    left.append("other interfaces in the parent plan")
                else:
                    il += ["Other interfaces in the parent plan:"] + other
            iface_text = defuse("\n".join(il))
            # Out of scope: each sibling, its title, its unit titles and where it falls against this ticket.
            ol: List[str] = []
            for j, sib in enumerate(tickets):
                if j == i:
                    continue
                if j in before:
                    rel = "comes before this one"
                elif i in _earlier(tickets, j):
                    rel = "comes after this one"
                else:
                    rel = "independent of this one"
                names = ", ".join(titles.get(str(u), str(u)) for u in _str_list(sib.get("units")))
                ol.append("- Ticket %d: %s (%s): %s" % (j + 1, _inline(sib.get("title")), rel, names))
            out_text = defuse("\n".join(ol)) or "(none)"
            # Goal and non-goals.
            gl = [goal or "(no goal stated)", ""]
            if non_goals:
                gl += ["Non-goals:"] + ["- " + _inline(n) for n in non_goals]
            else:
                gl.append("Non-goals: (none)")
            goal_text = defuse("\n".join(gl))
            summary = defuse(str(ticket.get("summary") or "").strip())
            parts = [summary] if summary else []
            parts += [
                DECIDED_HEADING + "\n\n" + decided_text,
                "## Work\n\n" + WORK_NOTE + "\n\n" + work_text,
                "## Tests\n\n" + WORK_NOTE + "\n\n" + tests_text,
                "## Interfaces\n\n" + WORK_NOTE + "\n\n" + iface_text,
                "## Out of scope here (sibling tickets)\n\n" + out_text,
                "## Goal\n\n" + goal_text,
                "Split from #%d." % issue,
            ]
            return "\n\n".join(parts) + "\n", left

        body = _fit(build, sanitize_body)
        out.append({
            "title": str(ticket.get("title") or ""), "body": body,
            "after": [a for a in _after(ticket) if _is_index(a)],
            "tests": _str_list(ticket.get("tests")) if isinstance(ticket.get("tests"), list) else [],
            "decided": decided_section(body) or "",
        })
    return out
