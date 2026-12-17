"""
The plan stage's split offer (#944): when a valid plan has more units than `plan.split_over_units`, the plan
synthesis proposes a split into linked tickets and the human chooses split or continue.

On split the tickets are filed in order (each with `Depends on:` lines for the tickets it follows), linked as
sub-issues of the original, and the original flow stops with a human stop naming them; the human runs them from
Tower. On continue the flow goes on as one ticket. A proposal that is still invalid after one repair call is
not shown: the flow goes on as one ticket and the journal says why.

State lives in the plan data under `d["split"]` and is saved after every change, so every point is safe to
re-enter: a ticket's intent is saved before it is filed, and a re-entered intent with no number first looks for
an open issue with exactly that title, so no ticket is filed twice. The rules themselves are pure functions in
scripts/flow3/plan_split.py; this module only does the calls, the card and the filing.
"""

import json
from typing import Any, Callable, Dict, List, NoReturn, Optional, Tuple

from scripts.flow3 import heal, plan_split, prompts, record, schemas
from scripts.flow3.context import Ctx
from scripts.flow3.provider import ProviderError
from scripts.flow3.types import Answer, CallSpec, FlowStop, StageResult

__all__ = ["check", "take_answer", "file_and_stop"]

ROLE = "plan_split"
READ_ONLY = ("Read", "Grep", "Glob")
# How many open issues are searched for a ticket whose filing was interrupted before its number was saved.
OPEN_SEARCH = 200

Save = Callable[[Dict[str, Any]], None]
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
            return out, []
    return None, errors


def _stale(proposal: Any) -> bool:
    """True when a saved proposal has a ticket with no `tests` list (made before test specs were assigned)."""
    if not isinstance(proposal, dict):
        return False
    return any(isinstance(t, dict) and not isinstance(t.get("tests"), list) for t in proposal.get("tickets") or [])


def check(ctx: Ctx, d: Dict[str, Any], settle: Settle, save: Save) -> Optional[StageResult]:
    """
    Called by the plan stage after the plan passes validation and before the confirm card. None means the flow
    goes on as one ticket; StageResult("needs_human") means the split card is waiting. A split the human chose
    is filed and the flow stops (file_and_stop raises FlowStop). A split chosen earlier is filed even when the
    limit has since changed; a saved proposal without test assignments is dropped and proposed again unless
    filing has started.
    """
    st = _state(d)
    if st.get("choice") == "split" and (st.get("filed") or not _stale(st.get("proposal"))):
        file_and_stop(ctx, d, save)
    limit = int(ctx.cfg.plan_split_over_units or 0)
    plan = _plan(d)
    if limit <= 0 or not plan_split.oversize(plan, limit) or st.get("choice") == "continue":
        return None
    if _stale(st.get("proposal")) and not st.get("filed"):
        st.pop("proposal", None)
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
        st["proposal"] = proposal
        save(d)
    d["phase"] = "split"
    cards_before = d.get("human_cards")
    answers = settle(ctx, d, [plan_split.split_question(plan, st["proposal"], limit)], "split", "plan_synthesis",
                     d.get("session"))
    if answers is None:
        # The split card is not a question about the plan, so it does not stand in for the confirm card.
        d["human_cards"] = int(cards_before or 0)
        save(d)
        return StageResult("needs_human")
    take_answer(ctx, d, answers, save)
    if _state(d).get("choice") == "split":
        file_and_stop(ctx, d, save)
    return None


def take_answer(ctx: Ctx, d: Dict[str, Any], answers: Dict[str, Answer], save: Save) -> None:
    """Record the human's split choice: `split` splits; anything else (continue, free text) continues as one
    ticket, keeping the human's words in the record and the journal."""
    st = _state(d)
    a = answers.get(plan_split.SPLIT_ID)
    if a is not None and a.option_id == "split":
        st["choice"] = "split"
        save(d)
        record.journal(ctx.flow, "Plan: you chose to split the plan into linked tickets.")
        return
    words = "" if a is None else (a.reason.strip() or (a.text.strip() if a.option_id != "continue" else ""))
    st["choice"] = "continue"
    if words:
        st["words"] = words
    save(d)
    record.journal(ctx.flow, "Plan: the plan goes on as one ticket%s." % (" (you said: %s)" % words if words else ""))


def _stop_reason(issue: int, filed: List[Dict[str, Any]]) -> str:
    """The human stop's reason, naming every filed ticket and any that could not be linked."""
    nums = ", ".join("#%d" % int(r["number"]) for r in filed)
    reason = ("the plan was split into %s (sub-issues of #%d); run them from Tower. This flow stays stopped."
              % (nums, issue))
    unlinked = ["#%d (%s)" % (int(r["number"]), r["link_error"]) for r in filed if r.get("link_error")]
    if unlinked:
        reason += " Not linked as sub-issues: %s." % "; ".join(unlinked)
    return reason


def _find_open(ctx: Ctx, title: str) -> Optional[int]:
    """The number of an open issue with exactly this title, if one exists."""
    for item in ctx.provider.list_open(OPEN_SEARCH):
        if item.kind == "issue" and item.title.strip() == title.strip():
            return item.number
    return None


def file_and_stop(ctx: Ctx, d: Dict[str, Any], save: Save) -> NoReturn:
    """
    File the split tickets in order, link each as a sub-issue of the original, and stop the flow with a human
    stop naming them. Re-entrant: a ticket with a number is never filed again, and a ticket whose intent was
    saved but whose number was not is first looked for among the open issues by its exact title. A filing
    failure stops the flow as `environment`, so a resume continues from the first unfiled ticket; a link
    failure is recorded once and named in the stop reason.
    """
    st = _state(d)
    tickets = plan_split.ticket_bodies(ctx.issue, _plan(d), st.get("proposal") or {})
    filed: List[Dict[str, Any]] = st.setdefault("filed", [])
    if not st.get("done"):
        for k, ticket in enumerate(tickets):
            fresh = k >= len(filed)
            if fresh:
                filed.append({"intent": "file", "title": ticket["title"]})
                save(d)
            rec = filed[k]
            if not rec.get("number"):
                done_so_far = ["filed #%d (ticket %d)" % (int(r["number"]), i + 1)
                               for i, r in enumerate(filed[:k]) if r.get("number")]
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
            if not rec.get("linked") and not rec.get("link_error"):
                try:
                    ctx.provider.add_sub_issue(ctx.issue, int(rec["number"]))
                    rec["linked"] = True
                except ProviderError as exc:
                    rec["link_error"] = str(exc)[:300]
                save(d)
        st["done"] = True
        save(d)
        record.journal(ctx.flow, "Plan: split into %s, filed as sub-issues of #%d:\n%s" % (
            ", ".join("#%d" % int(r["number"]) for r in filed), ctx.issue,
            "\n".join("- #%d %s" % (int(r["number"]), r["title"]) for r in filed)))
    raise FlowStop("human", _stop_reason(ctx.issue, filed))
