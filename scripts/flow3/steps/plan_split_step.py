"""
The plan stage's split offer (#944): when a valid plan has more units than `plan.split_over_units`, the plan
synthesis proposes a split into linked tickets and the human chooses split or continue.

On split the tickets are composed (each with the parent flow's own answers and directions carried in), checked once
for readiness by a fresh session that sees only the ticket text, and filed in order (each with `Depends on:` lines
for the tickets it follows), linked as sub-issues of the original, and the original flow stops with a `split` stop
naming them (finished: Tower shows no card and no alert for it); the human runs the new tickets from Tower. A gap the
check finds is asked once, as a card, and its answer is folded into the affected body. A split record that cannot be
saved stops the flow as `human` instead, so a resume tries it again. On continue the flow goes on as one ticket. A
proposal that is still invalid after one repair call is not shown: the flow goes on as one ticket and the journal says
why.

State lives in the plan data under `d["split"]` and is saved after every change, so every point is safe to
re-enter: a ticket's intent is saved before it is filed, and a re-entered intent with no number first looks for
an open issue with exactly that title, so no ticket is filed twice. The composed bodies, the readiness result and
the gap answers are saved before the first filing, so a resume neither re-checks, re-asks nor changes a body. The
rules themselves are pure functions in scripts/flow3/plan_split.py; this module only does the calls, the card,
the composition and the filing.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, NoReturn, Optional, Sequence, Tuple, cast

from scripts.flow3 import (epic_rulings, heal, human_steps, paths, plan_split, prompts, principles, record, schemas,
                           signoff, split_record)
from scripts.flow3.context import Ctx
from scripts.flow3.provider import ProviderError
from scripts.flow3.steps import common
from scripts.flow3.types import Answer, CallSpec, FlowStop, StageResult

__all__ = ["check", "take_answer", "take_ready_answers", "file_and_stop"]

ROLE = "plan_split"
READY_ROLE = "plan_split_ready"
READ_ONLY = ("Read", "Grep", "Glob")
# How many open issues are searched for a ticket whose filing was interrupted before its number was saved.
OPEN_SEARCH = 200
# The gap card's extra option: the ticket is filed with no answer to that question.
FILE_AS_IS = "file-as-is"
# The card that asks which new ticket gets the parent's open before-the-merge human steps.
HUMAN_CARD = "split-human-steps"
HUMAN_SECTION = "## Human steps"
RESULTS_DIR = "human_step_results"

Save =Callable[[Dict[str, Any]], None]
Settle = Callable[[Ctx, Dict[str, Any], List[Dict[str, Any]], str, str, Optional[str]],
                  Optional[Dict[str, Answer]]]


def _state(d: Dict[str, Any]) -> Dict[str, Any]:
    """The split record in the plan data, created empty when missing."""
    st = d.get("split")
    if not isinstance(st, dict):
        st = {}
        d["split"] = st
    return st


def _plan(d: Dict[str, Any]) -> Dict[str, Any]:
    """The current plan the synthesis wrote."""
    plan = (d.get("syn") or {}).get("plan")
    return plan if isinstance(plan, dict) else {}


def _ask_model(ctx: Ctx, d: Dict[str, Any], prompt: str, label: str) -> Optional[Dict[str, Any]]:
    """One split call resuming the synthesis session. None when it returns no usable output (a run-level stop,
    such as a limit or the budget, is raised as it is)."""
    spec = CallSpec(role=ROLE, prompt=prompt, schema=schemas.BY_ROLE[ROLE], cwd=ctx.worktree, tools=READ_ONLY,
                    allowed_tools=READ_ONLY, resume_session=d.get("session"), label=label)
    try:
        result = heal.call(ctx, spec)
    except FlowStop as stop:
        if stop.cls != "runner" or stop.resumable:
            raise
        return None
    return result.output if result.ok and isinstance(result.output, dict) else None


def _propose(ctx: Ctx, d: Dict[str, Any], plan: Dict[str, Any], limit: int) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Ask for a split, and once more with the errors when the first is invalid. (proposal, []) or (None, errors)."""
    units = [u for u in plan.get("units") or [] if isinstance(u, dict)]
    errors: List[str] = []
    for label in ("split", "split-repair"):
        prompt = prompts.render("plan_split", count=str(len(units)), limit=str(limit),
                                units=json.dumps(units, indent=2, sort_keys=True),
                                test_spec=json.dumps(plan.get("test_spec") or [], indent=2, sort_keys=True),
                                errors="\n".join("- " + e for e in errors) or "(none: this is the first proposal)")
        out = _ask_model(ctx, d, prompt, label)
        errors = ["the split call returned no usable output"] if out is None else plan_split.validate_split(plan, out, limit)
        if out is not None and not errors:
            for t in out.get("tickets") or []:
                if isinstance(t, dict):
                    # The schema allows no `tests` list; it is stored as the empty list, so a saved proposal is
                    # never mistaken for one made before test assignment (_stale) and asked again.
                    t.setdefault("tests", [])
            return out, []
    return None, errors


def _stale(proposal: Any) -> bool:
    """True when a saved proposal has a ticket with no `tests` list (made before test specs were assigned)."""
    if not isinstance(proposal, dict):
        return False
    return any(isinstance(t, dict) and not isinstance(t.get("tests"), list) for t in proposal.get("tickets") or [])


# -- composing the tickets --------------------------------------------------------------------

def _carried(ctx: Ctx, d: Dict[str, Any]) -> Tuple[List[split_record.InheritedRuling], List[str]]:
    """
    What a split child carries from its own parent's record, so a child split again passes it on: the parent's
    rulings (its gap answers only for this ticket, marked 'parent-gap') and directions when the saved answers were
    kept; the edited section as a direction when it was used instead. Empty when this ticket is not a split child.
    """
    inh_raw = d.get("inherited")
    inh: Dict[str, Any] = inh_raw if isinstance(inh_raw, dict) else {}
    parent = inh.get("parent")
    if parent is None:
        return [], []
    if inh.get("choice") != "saved":
        text = str(d.get("inherited_text") or "").strip()
        return [], ([text] if text else [])
    rec = split_record.read(ctx.repo, int(parent))
    if rec is None:
        return [], []
    mine = next((k for k, c in enumerate(rec["children"]) if c["number"] == ctx.issue), None)
    rows: List[split_record.InheritedRuling] = []
    for r in rec["rulings"]:
        if r.get("source") == "gap":
            if plan_split.gap_ticket(str(r.get("question_id") or "")) != mine:
                continue
            r = cast(split_record.InheritedRuling, dict(r, source="parent-gap"))
        rows.append(r)
    dirs = [str(x).strip() for x in rec["directions"] if str(x).strip()]
    words = str(inh.get("words") or "").strip()
    if words:
        dirs.insert(0, words)
    return rows, dirs


def _directions(ctx: Ctx, st: Dict[str, Any], carried: Sequence[str] = ()) -> List[str]:
    """The directions carried from the parent record (if any), the human's directions on the parent flow, then the
    words they gave with the split choice."""
    texts = [str(x.get("text") or "").strip() for x in ctx.flow.get("directions") or [] if isinstance(x, dict)]
    texts = [t for t in [*carried, *texts] if t]
    words = str(st.get("words") or "").strip()
    if words:
        texts.append(words)
    return texts


def _ready_state(st: Dict[str, Any]) -> Dict[str, Any]:
    """The saved readiness result, or empty when there is none."""
    ready = st.get("ready")
    return ready if isinstance(ready, dict) else {}


def _rulings_of(raw: Any) -> List[split_record.InheritedRuling]:
    """The saved ruling rows, skipping anything that is not a row."""
    return [cast(split_record.InheritedRuling, r) for r in raw or [] if isinstance(r, dict)]


def _gap_rulings(st: Dict[str, Any]) -> List[split_record.InheritedRuling]:
    """The gap answers folded in so far (source 'gap')."""
    return _rulings_of(_ready_state(st).get("answers"))


def _ticket_of(ruling: split_record.InheritedRuling) -> Optional[int]:
    """The ticket index a gap answer belongs to (plan_split.gap_ticket)."""
    return plan_split.gap_ticket(str(ruling.get("question_id") or ""))


def _cut_end(text: str, limit: int) -> str:
    """The text within `limit`. A longer text is cut at the end, and the cut says so."""
    if len(text) <= limit:
        return text
    note = "Shortened to fit GitHub: left out the end of the text.\n"
    return text[: max(0, limit - len(note) - 1)] + "\n" + note


def _fit_lines(section: str, room: int) -> str:
    """The section's first whole lines that fit in `room` characters; a cut says so."""
    if len(section) <= room:
        return section
    note = "(more steps were left out to fit GitHub)"
    kept: List[str] = []
    used = len(note) + 1
    for line in section.split("\n"):
        if used + len(line) + 1 > room:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept + [note])


def _cut(text: str) -> str:
    """
    The body within GitHub's limit. The '## Human steps' section is kept: the rest is cut to leave it room, and a
    section too long to fit on its own loses its last lines (and says so) before any step is lost from the front.
    """
    if len(text) <= plan_split.MAX_BODY:
        return text
    rest, section = human_steps.split_body(text)
    if section.strip():
        lead = "\n\n" + HUMAN_SECTION + "\n"
        room = plan_split.MAX_BODY - len(lead) - 16
        section = _fit_lines(section.strip("\n"), max(room, 0))
        tail = lead + section + "\n"
        head = _cut_end(rest, plan_split.MAX_BODY - len(tail) - 8).rstrip()
        # A cut inside a code fence or comment would hide the heading, so it is closed first.
        for closer in ("", "\n```", "\n~~~", "\n````", "\n-->"):
            body = head + closer + tail
            if len(body) <= plan_split.MAX_BODY and human_steps.split_body(body)[1].strip():
                return body
        body = tail.lstrip("\n")  # the steps alone, when no cut of the rest keeps the heading visible
        if len(body) <= plan_split.MAX_BODY and human_steps.split_body(body)[1].strip():
            return body
    return _cut_end(text, plan_split.MAX_BODY)


def _without_results(ctx: Ctx, text: str) -> str:
    """The text with every pasted human-step result in it replaced: one never goes into an issue."""
    book = common.guard(human_steps.load, ctx.flow)
    stored = [str(s.result) for s in book.steps if s.result] + [str(e["result"]) for e in book.inherited]
    # Each result and its sanitised form (what sanitize_body leaves of '@' and closing keywords), longest first.
    forms = set(stored) | {common.sanitize_body(r) for r in stored}
    for result in sorted(forms, key=len, reverse=True):
        words = result.split()
        if len(" ".join(words)) >= human_steps.MIN_LEAK_CHARS:  # the same rule as human_steps.private_hits
            # A line break may be followed by the '> ' prefix that plan_split.defuse adds.
            pattern = r"\s+(?:>\s*)*".join(re.escape(w) for w in words)
            text = re.sub(pattern, "(result kept on this machine)", text)
    return text


def _compose(ctx: Ctx, d: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[split_record.InheritedRuling]]:
    """
    The tickets' text, with the parent's human answers, the directions and the gap answers carried in. A gap answer
    goes only into the ticket it was asked about. Returns (tickets, the rows carried).
    """
    st = _state(d)
    plan = _plan(d)
    split = st.get("proposal") or {}
    own = plan_split.inherited_from_log(principles.read_decisions(ctx.repo), ctx.flow.name, ctx.issue)
    carried, carried_dirs = _carried(ctx, d)
    # This flow's own rows win over the carried ones for the same question.
    own_keys = {(str(r.get("question_id")), str(r.get("question"))) for r in own}
    rows = [r for r in carried if (str(r.get("question_id")), str(r.get("question"))) not in own_keys] + own
    gaps = _gap_rulings(st)
    directions = _directions(ctx, st, carried_dirs)
    tickets = plan_split.ticket_bodies(ctx.issue, plan, split, decisions=rows, directions=directions)
    for i in range(len(tickets)):
        mine = [g for g in gaps if _ticket_of(g) == i]
        if mine:
            tickets[i] = plan_split.ticket_bodies(ctx.issue, plan, split, decisions=list(rows) + mine,
                                                  directions=directions)[i]
    chosen = _chosen_child(d, tickets)
    if chosen is not None:
        tickets[chosen]["body"] = _with_steps(tickets[chosen]["body"], _open_before_merge(ctx))
    for ticket in tickets:
        ticket["title"] = _without_results(ctx, ticket["title"])
        # Before and after the rewrites: the rewrites can change a result's form (a '@' or a dependency line).
        body = _without_results(ctx, ticket["body"])
        body = _without_results(ctx, plan_split.defuse(common.sanitize_body(body)))
        ticket["body"] = _cut(body)
    return tickets, list(rows) + gaps


# -- human steps carried into a child ---------------------------------------------------------

def _open_before_merge(ctx: Ctx) -> List[human_steps.Step]:
    """The parent's open steps that gate the merge. A record that cannot be read stops the flow as blocked."""
    book = common.guard(human_steps.load, ctx.flow)
    return [s for s in book.steps if s.status == "open" and s.when == "before_merge"]


def _parent_results(ctx: Ctx) -> List[Dict[str, Any]]:
    """The parent's completed steps with their pasted results, and the results it inherited itself (each keeping
    the parent it came from). Local only: never written to an issue."""
    book = common.guard(human_steps.load, ctx.flow)
    own = [{"step": s.id, "text": s.text, "result": str(s.result)} for s in book.steps
           if s.status == "done" and s.result]
    return own + [dict(e) for e in book.inherited]


def _one_line(text: str) -> str:
    """Text on one line, so a step cannot start a new checklist item or heading."""
    return " ".join(str(text).split())


def _with_steps(body: str, steps: Sequence[human_steps.Step]) -> str:
    """The body with the steps added to its '## Human steps' section (created when missing). Existing lines stay."""
    if not steps:
        return body
    rest, section = human_steps.split_body(body)
    lines = [section.rstrip()] if section.strip() else []
    for s in steps:
        lines.append("- [ ] %s (before the merge)" % _one_line(s.text))
        if s.asks:
            lines.append("  Bring back: %s" % _one_line(s.asks))
    return rest.rstrip() + "\n\n" + HUMAN_SECTION + "\n" + "\n".join(lines) + "\n"


def _chosen_child(d: Dict[str, Any], tickets: Sequence[Dict[str, Any]]) -> Optional[int]:
    """
    The index of the ticket the open before-the-merge steps go to, or None when none was chosen. The choice is kept
    with the ticket's title, so a proposal that has changed since is refused instead of sending the steps to
    another ticket (or dropping them).
    """
    st = _state(d)
    chosen = st.get("human_child")
    if chosen is None:
        return None
    title = st.get("human_child_title")
    if not isinstance(chosen, int) or not 0 <= chosen < len(tickets) or (
            title is not None and str(tickets[chosen].get("title") or "").strip() != title):
        raise FlowStop("human", "the new ticket chosen for the open human steps no longer matches the split. "
                       "Resume to be asked which ticket gets them.", tried=["compared the choice with the split"],
                       resumable=True)
    return chosen


def _forget_child(st: Dict[str, Any]) -> None:
    """Drop the chosen child, so the card asking for it is shown again. Always returns None."""
    st.pop("human_child", None)
    st.pop("human_child_title", None)
    st.pop("bodies", None)


def _drop_proposal(st: Dict[str, Any]) -> None:
    """Drop the saved split proposal, and the child chosen from it: a choice never outlives its proposal."""
    st.pop("proposal", None)
    _forget_child(st)


def _check_child(ctx: Ctx, d: Dict[str, Any], save: Save) -> None:
    """A child chosen from a split that has changed since is forgotten and the journal says so: the card is shown again."""
    st = _state(d)
    tickets = [t for t in (st.get("proposal") or {}).get("tickets") or [] if isinstance(t, dict)]
    try:
        _chosen_child(d, tickets)
    except FlowStop:
        _forget_child(st)
        save(d)
        record.journal(ctx.flow, "Plan: the ticket chosen for the open human steps no longer matches the split, so "
                                 "you are asked again which ticket gets them.")


def _child_card(ctx: Ctx, d: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The must-ask card asking which new ticket gets the open before-the-merge steps. None when there are none,
    or when the child is already chosen."""
    st = _state(d)
    if st.get("human_child") is not None:
        return None
    tickets = [t for t in (st.get("proposal") or {}).get("tickets") or [] if isinstance(t, dict)]
    steps = _open_before_merge(ctx)
    if not tickets or not steps:
        return None
    options = [{"id": "child-%d" % i, "label": "Ticket %d: %s" % (i + 1, str(t.get("title") or "").strip()),
                "consequence": "The steps are added to this ticket's checklist under '## Human steps'."}
               for i, t in enumerate(tickets)]
    return {
        "id": HUMAN_CARD,
        "question": "Which new ticket gets the %d human step%s still open on this ticket?"
                    % (len(steps), "" if len(steps) == 1 else "s"),
        "context": "\n".join("- %s" % _one_line(s.text) for s in steps),
        "options": options, "recommended": options[0]["id"], "kind": "behaviour", "reversible": True,
        "themes": ["plan-split"], "must_ask": True,
    }


def take_child_answer(ctx: Ctx, d: Dict[str, Any], answers: Dict[str, Answer], save: Save) -> None:
    """Keep which child the open human steps go to. Nothing is kept when the card was not answered."""
    a = answers.get(HUMAN_CARD)
    if a is None or not a.option_id.startswith("child-"):
        return
    try:
        index = int(a.option_id[len("child-"):])
    except ValueError:
        return
    tickets = [t for t in (_state(d).get("proposal") or {}).get("tickets") or [] if isinstance(t, dict)]
    if not 0 <= index < len(tickets):
        return
    _state(d)["human_child"] = index
    _state(d)["human_child_title"] = str(tickets[index].get("title") or "").strip()
    save(d)
    record.journal(ctx.flow, "Plan: the open human steps go to ticket %d of the split." % (index + 1))


def _results_dir(repo: str) -> Path:
    """flow home / human_step_results / <repo key>, created on demand. The key is the repo name, made file-safe."""
    key = re.sub(r"[^A-Za-z0-9._-]", "_", repo or "")
    if key in ("", ".", ".."):
        raise FlowStop("environment", "no repo name to keep human-step results under")
    path = paths.flow_home() / RESULTS_DIR / key
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in (path.parent, path):  # the files inside are 0600; so are the folders, even ones made earlier
        try:
            os.chmod(str(folder), 0o700)
        except OSError:
            pass
    return path


def purge_results(repo: str, number: int) -> bool:
    """Delete the results file saved for child #number (its parent's pasted results). True when one was removed.
    Called once the child has merged: the child keeps its own copy in its record, so the file is no longer needed.
    Never raises."""
    key = re.sub(r"[^A-Za-z0-9._-]", "_", repo or "")
    if key in ("", ".", ".."):
        return False
    path = paths.flow_home() / RESULTS_DIR / key / ("%d.json" % number)
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _write_results(ctx: Ctx, number: int, results: List[Dict[str, Any]]) -> None:
    """The parent's results for one child, saved locally with mode 0600. Overwritten each time, so it is re-entrant."""
    path = _results_dir(ctx.repo) / ("%d.json" % number)
    tmp = path.with_name(path.name + ".tmp")
    data = json.dumps({"parent": ctx.issue, "results": results}, indent=2, sort_keys=True) + "\n"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(data)
        os.chmod(str(tmp), 0o600)
        os.replace(str(tmp), str(path))
    except OSError as exc:
        raise FlowStop("environment", "could not save the human-step results for #%d locally: %s"
                       % (number, type(exc).__name__))


def _store_bodies(ctx: Ctx, d: Dict[str, Any], save: Save) -> None:
    """Save the composed bodies, the rows carried and the directions, so filing uses exactly this text."""
    st = _state(d)
    tickets, rulings = _compose(ctx, d)
    st["bodies"] = tickets
    st["rulings"] = rulings
    st["directions"] = _directions(ctx, st, _carried(ctx, d)[1])
    save(d)


# -- readiness --------------------------------------------------------------------------------

def _ready_prompt(tickets: List[Dict[str, Any]]) -> str:
    """The readiness prompt: the rules in prompts/flow3/plan_split_ready.md, with the composed titles and bodies."""
    blocks = ["## Ticket %d (index %d): %s\n\n%s" % (i + 1, i, ticket["title"], ticket["body"])
              for i, ticket in enumerate(tickets)]
    return prompts.render("plan_split_ready", tickets="\n\n".join(blocks))


def _ready_output(ctx: Ctx, prompt: str) -> Optional[Dict[str, Any]]:
    """One fresh-session readiness call. None when it returns no usable output; a resumable stop propagates."""
    spec = CallSpec(role=READY_ROLE, prompt=prompt, schema=schemas.BY_ROLE[READY_ROLE], cwd=ctx.worktree,
                    tools=READ_ONLY, allowed_tools=READ_ONLY, resume_session=None, label="split-ready")
    try:
        result = heal.call(ctx, spec)
    except FlowStop as stop:
        if stop.resumable:
            raise
        return None
    return result.output if result.ok and isinstance(result.output, dict) else None


def _gaps_of(out: Dict[str, Any], count: int) -> Optional[List[Tuple[int, Dict[str, Any]]]]:
    """(ticket index, question) for each gap, or None when the output is unusable (a bad shape or an index out of range)."""
    raw = out.get("gaps")
    if not isinstance(raw, list):
        return None
    gaps: List[Tuple[int, Dict[str, Any]]] = []
    for g in raw:
        if not isinstance(g, dict):
            return None
        ticket, question = g.get("ticket"), g.get("question")
        if not isinstance(ticket, int) or isinstance(ticket, bool) or not 0 <= ticket < count:
            return None
        if not isinstance(question, dict) or not str(question.get("question") or "").strip():
            return None
        gaps.append((ticket, question))
    return gaps


def _gap_cards(tickets: List[Dict[str, Any]], gaps: List[Tuple[int, Dict[str, Any]]]
               ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The must_ask cards for the gaps, and the metadata each answer is stored with (id, question, kind, options)."""
    cards: List[Dict[str, Any]] = []
    meta: List[Dict[str, Any]] = []
    count: Dict[int, int] = {}
    for ticket, q in gaps:
        count[ticket] = count.get(ticket, 0) + 1
        qid = "split-ready-%d-%d" % (ticket, count[ticket])
        # Each option keeps its impact, risk and affects, so the human decides with them (the card is built from these).
        options = [dict(o, id=str(o.get("id") or ""), label=str(o.get("label") or ""),
                        consequence=str(o.get("consequence") or ""))
                   for o in q.get("options") or [] if isinstance(o, dict)]
        card_options = options + [{"id": FILE_AS_IS, "label": "File this ticket as it is",
                                   "consequence": "The ticket is filed without an answer to this question."}]
        question = str(q.get("question") or "")
        context = ("Ticket: %s\n\n%s" % (tickets[ticket]["title"], str(q.get("context") or ""))).strip()
        cards.append(dict(q, id=qid, question=question, context=context, options=card_options, must_ask=True))
        meta.append({"id": qid, "question": question, "kind": str(q.get("kind") or ""),
                     "options": [{"id": o["id"], "label": o["label"]} for o in options]})
    return cards, meta


def _readiness(ctx: Ctx, d: Dict[str, Any], settle: Settle, save: Save) -> Optional[StageResult]:
    """
    Check the composed tickets once, in a fresh session, before the first is filed. A gap becomes a card the human
    answers once. Returns needs_human while the cards wait; None when the check is done (passed, found gaps and
    answered, or failed). Runs only when nothing has been filed and the check is not done yet.
    """
    st = _state(d)
    ready = _ready_state(st)
    if any(isinstance(r, dict) and r.get("number") for r in st.get("filed") or []) or ready.get("done"):
        return None
    tickets, _ = _compose(ctx, d)
    out = _ready_output(ctx, _ready_prompt(tickets))
    gaps = _gaps_of(out, len(tickets)) if out is not None else None
    if gaps is None:
        st["ready"] = {"done": True, "checked": False, "answers": []}
        save(d)
        record.journal(ctx.flow, "Plan: the split tickets were not checked for readiness (the check gave no usable "
                                 "answer), so they are filed as they are.")
        return None
    if not gaps:
        st["ready"] = {"done": True, "checked": True, "answers": []}
        save(d)
        record.journal(ctx.flow, "Plan: the split tickets were checked for readiness, and none needs an answer first.")
        return None
    cards, meta = _gap_cards(tickets, gaps)
    st["ready"] = {"done": False, "checked": True, "answers": [], "gaps": meta}
    d["phase"] = "split_ready"
    save(d)
    cards_before = d.get("human_cards")
    answers = settle(ctx, d, cards, "split_ready", "plan_synthesis", d.get("session"))
    if answers is None:
        # The gap cards are not questions about the plan, so they do not count as the plan's cards.
        d["human_cards"] = int(cards_before or 0)
        save(d)
        return StageResult("needs_human")
    take_ready_answers(ctx, d, answers, save)
    return None


def take_ready_answers(ctx: Ctx, d: Dict[str, Any], answers: Dict[str, Answer], save: Save) -> None:
    """
    Keep the human's answers to the gap cards as rulings (source 'gap'), so the bodies carry them, and mark the
    readiness check done. 'File as it is' keeps no ruling. The split choice is not changed.
    """
    st = _state(d)
    ready = dict(_ready_state(st))
    meta = {str(m.get("id")): m for m in ready.get("gaps") or [] if isinstance(m, dict)}
    kept: List[split_record.InheritedRuling] = list(ready.get("answers") or [])
    for qid, a in answers.items():
        m = meta.get(str(qid))
        if m is None or a.option_id == FILE_AS_IS:
            continue
        label = next((o["label"] for o in m.get("options") or [] if o.get("id") == a.option_id), "")
        kept.append({
            "parent": ctx.issue, "question_id": str(qid), "stage": "plan", "kind": str(m.get("kind") or ""),
            "question": str(m.get("question") or ""), "options": list(m.get("options") or []),
            "option_id": a.option_id, "answer_text": label or a.text.strip() or a.option_id,
            # A grouped approval's reason is text the system wrote, not the human's words.
            "reason": "" if a.in_group else a.reason.strip(), "source": "gap",
        })
    ready.update({"done": True, "checked": True, "answers": kept})
    st["ready"] = ready
    save(d)


def _ready_and_file(ctx: Ctx, d: Dict[str, Any], settle: Settle, save: Save) -> Optional[StageResult]:
    """The readiness check, then the bodies (composed once, after the check), then the filing, which stops the flow."""
    stop = _readiness(ctx, d, settle, save)
    if stop is not None:
        return stop
    if "bodies" not in _state(d):
        _check_child(ctx, d, save)
        # Open human steps need a child chosen before the bodies are saved; a choice that was not given on the
        # split card is asked here, on its own card.
        human = _child_card(ctx, d)
        if human is not None:
            answers = settle(ctx, d, [human], "split", "plan_synthesis", d.get("session"))
            if answers is None:
                save(d)
                return StageResult("needs_human")
            take_child_answer(ctx, d, answers, save)
            if _state(d).get("human_child") is None:
                return StageResult("needs_human")
        _store_bodies(ctx, d, save)
    file_and_stop(ctx, d, save)
    return None


# -- the choice -------------------------------------------------------------------------------

def check(ctx: Ctx, d: Dict[str, Any], settle: Settle, save: Save) -> Optional[StageResult]:
    """
    Called by the plan stage after the plan passes validation and before the confirm card. None means the flow
    goes on as one ticket; StageResult("needs_human") means a card is waiting (the split card, or a readiness gap).
    A split the human chose is checked and filed and the flow stops (file_and_stop raises FlowStop). A split chosen
    earlier is filed even when the limit has since changed; a saved proposal without test assignments is dropped and
    proposed again unless filing has started.
    """
    st = _state(d)
    if st.get("choice") == "split" and (st.get("filed") or not _stale(st.get("proposal"))):
        stop = _ready_and_file(ctx, d, settle, save)
        if stop is not None:
            return stop
    limit = int(ctx.cfg.plan_split_over_units or 0)
    plan = _plan(d)
    if limit <= 0 or not plan_split.oversize(plan, limit) or st.get("choice") == "continue":
        if st.get("choice") == "split" and not st.get("filed"):
            units = [u for u in plan.get("units") or [] if isinstance(u, dict)]
            record.journal(ctx.flow, "Plan: the split you chose is not filed: plan.split_over_units is now %d and the plan "
                                     "has %d units, so the flow goes on as one ticket." % (limit, len(units)))
        return None
    if _stale(st.get("proposal")) and not st.get("filed"):
        _drop_proposal(st)
        st.pop("choice", None)
        save(d)
    if not isinstance(st.get("proposal"), dict):
        proposal, errors = _propose(ctx, d, plan, limit)
        if proposal is None:
            st.update({"choice": "continue",
                       "why": "the synthesis could not propose a valid split: %s" % "; ".join(errors)})
            save(d)
            record.journal(ctx.flow, "Plan: the plan has more units than plan.split_over_units (%d), but the "
                                     "synthesis could not propose a valid split (%s), so the flow goes on as one "
                                     "ticket." % (limit, "; ".join(errors)))
            return None
        _forget_child(st)  # a choice made on an earlier proposal never carries over to a new one
        st["proposal"] = proposal
        save(d)
    d["phase"] = "split"
    cards_before = d.get("human_cards")
    cards = [plan_split.split_question(plan, st["proposal"], limit)]
    human = _child_card(ctx, d)
    if human is not None:
        cards.append(human)
    answers = settle(ctx, d, cards, "split", "plan_synthesis", d.get("session"))
    if answers is None:
        # The split card is not a question about the plan, so it does not stand in for the confirm card.
        d["human_cards"] = int(cards_before or 0)
        save(d)
        return StageResult("needs_human")
    take_answer(ctx, d, answers, save)
    take_child_answer(ctx, d, answers, save)
    if _state(d).get("choice") == "split":
        return _ready_and_file(ctx, d, settle, save)
    return None


def take_answer(ctx: Ctx, d: Dict[str, Any], answers: Dict[str, Answer], save: Save) -> bool:
    """
    Record the human's split choice: `split` splits, keeping any words beside it as directions for the children;
    `continue` goes on as one ticket, keeping the words in the record and the journal. True when the answer names
    neither (a plan of the person's own, agreed to on a follow-up card): nothing is decided, the proposal is dropped,
    and the caller must revise the plan with the answer.
    """
    st = _state(d)
    a = answers.get(plan_split.SPLIT_ID)
    if a is not None and a.option_id not in ("split", "continue"):
        _drop_proposal(st)
        st.pop("choice", None)
        save(d)
        record.journal(ctx.flow, "Plan: nothing was split. The plan is revised with your words: %s" % a.text)
        return True
    # A grouped approval's reason is the system's text, so only the human's own reason is kept.
    reason = "" if a is None or a.in_group else (a.reason.strip() or a.words.strip())
    if a is not None and a.option_id == "split" and a.source != "human" and signoff.enabled(ctx.cfg):
        # Splitting files issues, and flow3 files nothing without the person's own yes (#1290).
        st["choice"] = "continue"
        st["why"] = "the split was not your own answer, and nothing is filed without your yes"
        save(d)
        record.journal(ctx.flow, "Plan: the plan goes on as one ticket: %s." % st["why"])
        return False
    if a is not None and a.option_id == "split":
        st["choice"] = "split"
        if reason:
            st["words"] = reason
        save(d)
        record.journal(ctx.flow, "Plan: you chose to split the plan into linked tickets.")
        return False
    st["choice"] = "continue"
    if reason:
        st["words"] = reason
    save(d)
    record.journal(ctx.flow, "Plan: the plan goes on as one ticket%s." % (" (you said: %s)" % reason if reason else ""))
    return False


def _stop_reason(issue: int, filed: List[Dict[str, Any]], checked: bool = True, record_error: str = "") -> str:
    """The stop's reason, naming every filed ticket, any that could not be linked, whether the tickets were
    checked for readiness, and whether the split record could not be saved."""
    nums = ", ".join("#%d" % int(r["number"]) for r in filed)
    reason = "the plan was split into %s (sub-issues of #%d); run them from Tower." % (nums, issue)
    if not record_error:
        reason += " This flow is finished and needs nothing from you."
    unlinked = ["#%d (%s)" % (int(r["number"]), r["link_error"]) for r in filed if r.get("link_error")]
    if unlinked:
        reason += " Not linked as sub-issues: %s." % "; ".join(unlinked)
    if not checked:
        reason += " The tickets were not checked for readiness."
    if record_error:
        reason += " The split record was not saved (%s); it is tried again when this flow is resumed." % record_error
    return reason


def _find_open(ctx: Ctx, title: str) -> Optional[int]:
    """The number of an open issue with exactly this title, if one exists."""
    for item in ctx.provider.list_open(OPEN_SEARCH):
        if item.kind == "issue" and item.title.strip() == title.strip():
            return item.number
    return None


def _write_record(ctx: Ctx, st: Dict[str, Any], filed: List[Dict[str, Any]], tickets: List[Dict[str, Any]]) -> str:
    """
    Save the split record and back-fill the epic rulings it carries. Returns "" on success, or the failure in words.
    Filing is never undone by a failure here.
    """
    # The group the new children resolve to (epic_rulings.group_of), so writer and readers agree for nested splits.
    group_id = epic_rulings.split_group_id(ctx.repo, ctx.issue)
    rulings = _rulings_of(st.get("rulings"))
    rec: split_record.SplitRecord = {
        "parent": ctx.issue, "parent_flow": ctx.flow.name, "group_id": group_id,
        "children": [{"number": int(r["number"]), "title": str(r.get("title") or ""),
                      "depends_on": r.get("depends_on")} for r in filed],
        "decided_text": {str(int(r["number"])): str(t.get("decided") or "") for r, t in zip(filed, tickets)},
        "rulings": rulings, "directions": [str(x) for x in st.get("directions") or []],
    }
    try:
        split_record.write(ctx.repo, rec)
        # A gap answer is about one ticket, so it is not a ruling for the whole group.
        added = epic_rulings.backfill(ctx.repo, group_id, ctx.flow.name, ctx.issue,
                                      [r for r in rulings if r.get("source") != "gap"])
    except (OSError, TypeError, ValueError) as exc:
        return " ".join(str(exc).split())[:300] or type(exc).__name__
    record.journal(ctx.flow, "Plan: %d inherited rulings added to the epic group %s." % (added, group_id))
    return ""


def file_and_stop(ctx: Ctx, d: Dict[str, Any], save: Save) -> NoReturn:
    """
    File the split tickets in order, link each as a sub-issue of the original, save the split record, and stop the
    flow with a `split` stop naming them. Re-entrant: a ticket with a number is never filed again, and a ticket whose
    intent was saved but whose number was not is first looked for among the open issues by its exact title. The
    bodies filed are the saved ones; when none are saved yet they are composed, with the carried answers, and saved
    before the first filing. A filing failure stops the flow as `environment`, so a resume continues from the first
    unfiled ticket; a link failure is recorded once and named in the stop reason; a failed record write stops the flow
    as `human`, is named too, and is tried again on resume.
    """
    st = _state(d)
    if not st.get("done") and not isinstance(st.get("bodies"), list):
        _store_bodies(ctx, d, save)
    tickets = st.get("bodies") or []
    ready = _ready_state(st)
    checked = ready.get("checked") is not False
    filed: List[Dict[str, Any]] = st.setdefault("filed", [])
    if not st.get("done"):
        results = _parent_results(ctx)
        for k, ticket in enumerate(tickets):
            fresh = k >= len(filed)
            if fresh:
                filed.append({"intent": "file", "title": ticket["title"]})
                save(d)
            rec = filed[k]
            if not rec.get("number"):
                done_so_far = ["filed #%d (ticket %d)" % (int(r["number"]), i + 1)
                               for i, r in enumerate(filed[:k]) if r.get("number")]
                # A pasted result never goes into an issue: a ticket that would carry one is not filed.
                hits = human_steps.private_hits(ctx.flow, "\n".join([ticket["title"], ticket["body"]]))
                if hits:
                    fix = "Remove it and resume."
                    if not any(r.get("number") for r in filed):
                        st.pop("bodies", None)
                        st["filed"] = []
                        fix = "Resume to write the tickets again without it."
                    save(d)
                    raise FlowStop("human", "ticket %d of %d was not filed: its text holds a pasted human-step result "
                                   "(step %s). %s" % (k + 1, len(tickets), ", ".join(hits), fix), tried=done_so_far)
                try:
                    # An intent saved by an earlier run with no number may have been filed before that run ended.
                    number = None if fresh else _find_open(ctx, str(rec.get("title") or ticket["title"]))
                    if number is None:
                        deps = [int(filed[a]["number"]) for a in ticket["after"]]
                        number = ctx.provider.create_issue(ticket["title"], ticket["body"], depends_on=deps)
                except ProviderError as exc:
                    save(d)
                    raise FlowStop("environment", "could not file split ticket %d of %d: %s"
                                   % (k + 1, len(tickets), exc), tried=done_so_far)
                rec["number"] = int(number)
                save(d)
            if results:
                _write_results(ctx, int(rec["number"]), results)
            rec["depends_on"] = [int(filed[a]["number"]) for a in ticket["after"]]
            save(d)
            if not rec.get("linked") and not rec.get("link_error"):
                try:
                    ctx.provider.add_sub_issue(ctx.issue, int(rec["number"]))
                    rec["linked"] = True
                except ProviderError as exc:
                    rec["link_error"] = str(exc)[:300]
                save(d)
        record_error = _write_record(ctx, st, filed, tickets)
        if record_error:
            st["record_error"] = record_error
            save(d)
            record.journal(ctx.flow, "Plan: the split record could not be saved (%s). The tickets are filed; the record "
                                     "is tried again when the flow is resumed." % record_error)
            raise FlowStop("human", _stop_reason(ctx.issue, filed, checked, record_error))
        st.pop("record_error", None)
        st["done"] = True
        save(d)
        record.journal(ctx.flow, "Plan: split into %s, filed as sub-issues of #%d:\n%s" % (
            ", ".join("#%d" % int(r["number"]) for r in filed), ctx.issue,
            "\n".join("- #%d %s" % (int(r["number"]), r["title"]) for r in filed)))
    raise FlowStop("split", _stop_reason(ctx.issue, filed, checked))
