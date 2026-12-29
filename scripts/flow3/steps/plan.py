"""
The plan stage (PLAN.md section 7.2).

A selector states what the ticket puts at stake and seats every expert with a strong voice on it (three to seven),
North Star Nick always sits, and the experts advise in isolation. Contrarian Carl then reads all of their
advice and challenges it. One synthesis call writes the plan (or the questions that must be answered
first), one independent auditor checks it, and the driver validates it mechanically. What an expert found
beyond the ticket is never decided by the panel: a same-bug sibling is fixed in the same change; anything
wider is filed or left as the synthesis recommends, and only a recommended fix here becomes a card (fix here,
file it, leave it; steps/plan_beyond.py). A plan that needed no answer from the human still
stops once and asks whether to continue, unless `questions.confirm_plan` is false. Every
expensive piece is saved in `data.plan` as it finishes, so a re-entry after a park, a stop or a crash
does not redo it.

Where the experts split on a question, each expert on a split question reads the others' views and answers
once, then one panel resume of the synthesis writes the card. The round runs at most once per question id and
content (text plus option ids), across synthesis batches, never for auditor questions. A question whose text or
options change counts as a new question and may get one new round. Its calls are bounded by MAX_REBUTTAL_CALLS
and the plan_rebuttal limits, and its results are saved by question id and reused on re-entry. It never changes
who answers a question: questions.resolve still decides that (decision 61).
"""

import difflib
import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Sequence, Set, Tuple

from scripts.flow3 import (comments as issue_comments, config, consensus, deps, entries, heal, human_steps,
                           merge_evidence, north_star, plan_split, principles, prompts, questions, record, schemas, siblings,
                           split_record, tickets, voice)
from scripts.flow3.retry import MAX_RESUMABLE_ATTEMPTS, counts_as_attempt
from scripts.flow3.context import Ctx
from scripts.flow3.steps import common, plan_beyond, plan_split_step, work
from scripts.flow3.tower_live import tower_live
from scripts.flow3.types import (ABSENT_CALL, ABSENT_CAP, ABSENT_NO_OUTPUT, ABSENT_NO_POSITIONS, ABSENT_PROMPT,
                                 ABSENT_ROSTER, ABSENT_SKIPS, AbsentCode, Answer, CallResult, CallSpec, FlowStop,
                                 StageResult, absent_code, absent_text)

# Domain experts the selector seats. North Star Nick and Contrarian Carl sit outside this count.
MIN_EXPERTS = 3
MAX_EXPERTS = 7
ALWAYS_SEATED = "north star nick"
# Always seated, and always last: he reads the others' advice before he writes his own.
CARL = "contrarian carl"
CONFIRM_ID = "plan-confirm"
READ_ONLY = ("Read", "Grep", "Glob")
# Question rounds the synthesis may open before the step gives up (the first, and one more).
MAX_QUESTION_ROUNDS = 2
# What a revise prompt says when it carries no answers.
NO_ANSWERS = "(no new answers)"
# The stop kinds a plain resume clears (see _clear_stop): a stop at the question-round cap grants one more round,
# and a stop on a synthesis that keeps re-asking an answered question re-sends that answer once more.
STOP_ROUNDS = "rounds"
STOP_REPEAT = "repeat"
# Rebuttal calls per plan: (MAX_EXPERTS + 2 for Nick and Carl) * rounds.
MAX_REBUTTAL_CALLS: int = (MAX_EXPERTS + 2) * MAX_QUESTION_ROUNDS
# The retry policy for an expert's call (MAX_RESUMABLE_ATTEMPTS, RUN_LEVEL_CLASSES) lives in scripts/flow3/retry.py,
# shared with review's stance pass.
# What a round of expert calls is: a rebuttal round on split questions, or a stance round on every open question.
RoundMode = Literal["rebuttal", "stances"]
_PRIORITY = {"critical": 0, "high": 1, "medium": 2, "low": 3}


# -- mechanical validation --------------------------------------------------------------------

def _after_cycle(after: Dict[str, List[str]]) -> Optional[str]:
    """An id on a cycle of `after` references, or None."""
    state: Dict[str, int] = {}

    def visit(node: str) -> Optional[str]:
        state[node] = 1
        for nxt in after.get(node, []):
            if nxt not in after:
                continue
            if state.get(nxt) == 1:
                return nxt
            if state.get(nxt) is None:
                found = visit(nxt)
                if found is not None:
                    return found
        state[node] = 2
        return None

    for start in after:
        if state.get(start) is None:
            found = visit(start)
            if found is not None:
                return found
    return None


def _ancestors(after: Dict[str, List[str]], node: str) -> Set[str]:
    seen: Set[str] = set()
    stack = list(after.get(node, []))
    while stack:
        cur = stack.pop()
        if cur in seen or cur not in after:
            continue
        seen.add(cur)
        stack.extend(after.get(cur, []))
    return seen


def validate_plan(plan: Dict[str, Any]) -> List[str]:
    """Errors (empty when the plan passes) for the mechanical rules of PLAN.md section 7.2 step 7."""
    errors: List[str] = []
    units = [u for u in plan.get("units") or [] if isinstance(u, dict)]
    criteria = [c for c in plan.get("acceptance_criteria") or [] if isinstance(c, dict)]
    criterion_ids = {str(c.get("id")) for c in criteria}
    unit_ids = [str(u.get("id")) for u in units]
    after = {str(u.get("id")): [str(a) for a in u.get("after") or []] for u in units}

    for dup in sorted({i for i in unit_ids if unit_ids.count(i) > 1}):
        errors.append("unit id %s is used more than once" % dup)
    for u in units:
        uid = str(u.get("id"))
        if not [f for f in u.get("files") or [] if str(f).strip()]:
            errors.append("unit %s names no files" % uid)
        for ref in after[uid]:
            if ref not in after:
                errors.append("unit %s is after %s, which does not exist" % (uid, ref))
            elif ref == uid:
                errors.append("unit %s is after itself" % uid)
        for ac in u.get("acceptance") or []:
            if str(ac) not in criterion_ids:
                errors.append("unit %s lists acceptance criterion %s, which does not exist" % (uid, ac))
    cycle = _after_cycle(after)
    if cycle is not None:
        errors.append("units are ordered in a cycle (through %s)" % cycle)
    else:
        for i, a in enumerate(units):
            for b in units[i + 1:]:
                aid, bid = str(a.get("id")), str(b.get("id"))
                shared = sorted(set(map(str, a.get("files") or [])) & set(map(str, b.get("files") or [])))
                if shared and bid not in _ancestors(after, aid) and aid not in _ancestors(after, bid):
                    errors.append("units %s and %s both touch %s and neither is after the other"
                                  % (aid, bid, ", ".join(shared)))
    covered = {str(ac) for u in units for ac in u.get("acceptance") or []}
    for c in criteria:
        if str(c.get("id")) not in covered:
            errors.append("acceptance criterion %s is not listed by any unit" % c.get("id"))
    if not (plan.get("test_spec") or []) and not str(plan.get("untestable_reason") or "").strip():
        errors.append("test_spec is empty and no untestable_reason is given")
    return errors


def entry_errors(plan: Dict[str, Any], tracked: Sequence[str]) -> List[str]:
    """
    Errors for the file entries of a plan: each unit's files, each existing_test_edits file and each test_spec
    test_file. Checked as written, against the files tracked at the stage's start. Empty when every entry is one
    repo-relative path or glob (or a tracked directory).
    """
    errors: List[str] = []
    for u in plan.get("units") or []:
        if not isinstance(u, dict):
            continue
        uid = str(u.get("id"))
        for f in u.get("files") or []:
            err = entries.entry_error(str(f), tracked)
            if err:
                errors.append('unit %s file "%s" %s: write one repo-relative path or glob per entry, with no note'
                              % (uid, f, err))
    for e in plan.get("existing_test_edits") or []:
        if not isinstance(e, dict):
            continue
        file = str(e.get("file") or "")
        err = entries.entry_error(file, tracked, existing=True)
        if err:
            if err == "matches no file":
                advice = "name a test file that already exists, or remove the entry (new tests belong in test_spec)"
            else:
                advice = "write one repo-relative path or glob per entry, with no note"
            errors.append('existing_test_edits file "%s" %s: %s' % (file, err, advice))
    for t in plan.get("test_spec") or []:
        if not isinstance(t, dict):
            continue
        test_file = str(t.get("test_file") or "")
        if not test_file:
            continue
        err = entries.shape_error(test_file, tracked)
        if err:
            errors.append('test_spec test_file "%s" %s: write one repo-relative path' % (test_file, err))
    return errors


# A pass- or issue-named suite: test_<digits>_*, or a stem ending in _spec, or holding _spec_blind, _review_fixes or
# _followups. Matched on the stem's ends and markers, so an owner like test_flow3_spec_tests.py is not caught.
_PASS_NAMED = re.compile(r"^test_\d+_|^test_spec_blind_|_spec$|_spec_blind(_|$)|_review_fixes(_|$)|_followups(_|$)")
_TEST_DIRS = ("tests", "test", "__tests__")


def _tests_root(path: str) -> str:
    """The tests root of a repo-relative test path: up to and including its first tests directory, else its directory."""
    parts = [p for p in path.strip().strip("/").split("/") if p and p != "."]
    for i, part in enumerate(parts[:-1]):
        if part in _TEST_DIRS:
            return "/".join(parts[:i + 1])
    return "/".join(parts[:-1])


def home_errors(plan: Dict[str, Any]) -> List[str]:
    """
    Problems with the test_spec items' `home` (the owner suite each test belongs in). A missing `home` is unknown
    and never an error here: stored plans written before the field existed must still load. These errors are
    advisory: the stage sends them back once, then keeps the plan and records a warning; they never stop a ticket.
    """
    errors: List[str] = []
    for item in plan.get("test_spec") or []:
        if not isinstance(item, dict):
            continue
        home = str(item.get("home") or "").strip()
        if not home:
            continue
        tid, test_file = item.get("id"), str(item.get("test_file") or "")
        root = _tests_root(test_file)
        if root and not (home + "/").startswith(root + "/"):
            errors.append("test %s: home %s is not under %s/, the tests root of its test_file %s"
                          % (tid, home, root, test_file))
        stem = home.rsplit("/", 1)[-1]
        stem = stem.rsplit(".", 1)[0] if "." in stem else stem
        if _PASS_NAMED.search(stem):
            errors.append("test %s: home %s is named for a pass or an issue; name the suite that owns the code "
                          "(test_<owner>.py, or test_<owner>_<topic>.py for a behaviour area)" % (tid, home))
    return errors

# -- small helpers ----------------------------------------------------------------------------

def _save(ctx: Ctx, d: Dict[str, Any]) -> None:
    ctx.flow.set_data("plan", d)


def _dumps(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True)


def _output(result: CallResult, what: str) -> Dict[str, Any]:
    if not result.ok or not isinstance(result.output, dict):
        raise FlowStop("runner", "the %s call did not return a usable result (%s)" % (what, result.subtype or "no output"),
                       evidence=(result.result_text or result.stderr or "")[:500] or None)
    return result.output


def _call(ctx: Ctx, spec: CallSpec) -> CallResult:
    return heal.call(ctx, spec)


def _spec(ctx: Ctx, role: str, prompt: str, label: str, resume: Optional[str] = None,
          tools: Tuple[str, ...] = READ_ONLY) -> CallSpec:
    return CallSpec(role=role, prompt=prompt, schema=schemas.BY_ROLE[role], cwd=ctx.worktree, tools=tools,
                    allowed_tools=tools, resume_session=resume, label=label)


def _requires_for_context(ctx: Ctx, body: Optional[str]) -> List[int]:
    """The issues this ticket requires, from the same reader as the worktree gate, for the sibling context only.

    A registry read error counts as no row. Nothing here gates the plan.
    """
    try:
        rows = tickets.load(ctx.repo)
    except Exception:  # noqa: BLE001 - a registry error means no stored edges, never a stop here
        rows = []
    own = merge_evidence.stored_edges(rows, ctx.issue)
    read = deps.read_edges(ctx.issue, stored=own["stored"], stored_source=own["stored_source"], body=body)
    return [e["issue"] for e in read["edges"]]


# -- inputs and experts -----------------------------------------------------------------------
# the caps live in scripts/flow3/comments.py (decision 51)


def _inputs(ctx: Ctx, d: Dict[str, Any]) -> Dict[str, str]:
    issue = ctx.provider.get_issue(ctx.issue)
    goal, plist = principles.load_for(ctx)
    text = principles.as_text(goal, plist)
    d["principle_ids"] = [p.id for p in plist]
    directions = voice.directions_text(ctx.flow)

    if "comments_block" not in d:
        trust_members = ctx.cfg.comments_trust_org_members
        sel = issue_comments.select(issue.comments, trust_org_members=trust_members)
        tag = issue_comments.new_tag(issue.comments)
        d["comments_block"] = {
            "text": issue_comments.render(sel, tag),
            "tag": tag,
            "shown": len(sel.shown),
            "trusted": sum(1 for s in sel.shown if s.trusted),
            "hidden": {"superseded": sel.superseded, "older_plans": sel.older_plans,
                       "capped_members": sel.capped_trusted, "capped_others": sel.capped_other},
            "read_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    if "ticket_body" not in d:
        d["ticket_body"] = {
            "text": issue.body or "",
            "read_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

    sset = siblings.ensure(ctx, _requires_for_context(ctx, issue.body))
    sib_text, sib_tag = siblings.render_block(sset)

    block = d["comments_block"]
    return {
        "title": issue.title,
        "body": common.sanitize_body(issue.body),
        "comments": block["text"],
        "comments_tag": block["tag"],
        "principles": text or "(no principles recorded)",
        "file_map": common.file_map(ctx.worktree),
        "directions": directions,
        "siblings": sib_text,
        "siblings_tag": sib_tag,
        "human_results": human_steps.results_block(ctx.flow),
    }


def _choose(ctx: Ctx, d: Dict[str, Any], inp: Dict[str, str]) -> Tuple[List[str], Dict[str, Any]]:
    """
    Names of the experts who advise in isolation: North Star Nick, then the selector's picks. The selector
    states what the ticket puts at stake first and seats everyone with a strong voice; the driver only enforces the
    floor and the ceiling. Returns (chosen, seating), where seating includes each reason and who chose the seat.
    Contrarian Carl is seated too, but he advises after the others (`_run_carl`), so he is not returned here.
    """
    candidates = [e for e in common.reviewers("plan")
                  if (e.get("contexts") or {}).get("plan") != "named-only"]
    by_lower = {str(e["name"]).lower(): str(e["name"]) for e in candidates}
    fixed = [by_lower[n] for n in (ALWAYS_SEATED,) if n in by_lower]
    seats: List[Dict[str, str]] = [
        {"name": n, "why": "Always seated: checks the plan against the project's direction.", "by": "driver"}
        for n in fixed]
    rest = [e for e in candidates if str(e["name"]).lower() not in (ALWAYS_SEATED, CARL)]
    stakes: Dict[str, Any] = {}
    domain: List[str] = []
    if rest:
        listing = "\n".join("- %s: %s" % (e["name"], e.get("useWhen", "")) for e in rest)
        always = " and ".join(fixed + ([by_lower[CARL]] if CARL in by_lower else [])) or "(nobody)"
        prompt = prompts.render(
            "plan_selector", title=inp["title"], body=inp["body"], fixed=always, candidates=listing,
            min_more=str(min(MIN_EXPERTS, len(rest))), max_more=str(min(MAX_EXPERTS, len(rest))))
        out = _output(_call(ctx, _spec(ctx, "plan_selector", prompt, "selector", tools=())), "expert selector")
        if isinstance(out.get("stakes"), dict):
            stakes = {k: str(v) for k, v in out["stakes"].items() if isinstance(v, str)}
        allowed = {str(e["name"]) for e in rest}
        for item in out.get("experts") or []:
            name = item.get("name") if isinstance(item, dict) else item
            why = str(item.get("why") or "") if isinstance(item, dict) else ""
            real = by_lower.get(str(name).strip().lower())
            if real is None or real not in allowed or real in domain or len(domain) >= MAX_EXPERTS:
                continue
            domain.append(real)
            seats.append({"name": real, "why": why or "(the selector gave no reason)", "by": "selector"})
    if len(domain) < MIN_EXPERTS:
        for e in sorted(rest, key=lambda e: _PRIORITY.get(str(e.get("priority")), 9)):
            if len(domain) >= MIN_EXPERTS:
                break
            if str(e["name"]) not in domain:
                domain.append(str(e["name"]))
                seats.append({"name": str(e["name"]), "by": "driver",
                              "why": "Added by the driver to reach the floor of %d domain experts." % MIN_EXPERTS})
    if CARL in by_lower:
        seats.append({"name": by_lower[CARL], "by": "driver",
                      "why": "Always seated, last: reads the others' advice and challenges it."})
    seating = {"stakes": stakes, "seats": seats}
    return (fixed + domain, seating)


def _run_experts(ctx: Ctx, d: Dict[str, Any], inp: Dict[str, str]) -> None:
    """Run the experts that have not answered yet, in parallel and isolated; save each as it finishes."""
    entries = {str(e["name"]): e for e in common.reviewers("plan")}
    advice: Dict[str, Any] = d.setdefault("advice", {})
    missing = [n for n in d["chosen"] if n not in advice]
    if not missing:
        return
    lock = threading.Lock()
    nick_extra = ""
    if any(n.lower() == ALWAYS_SEATED for n in missing):
        # The scouts run on the main thread, all three, before Nick's call starts; their results go in his prompt.
        subject = "#%s %s\n\n%s" % (ctx.flow.get("issue"), inp["title"], inp["body"])
        state = north_star.ensure(ctx, stage="plan", subject=subject)
        nick_extra = north_star.render(state, stage="plan", snap=north_star.current_snapshot(ctx, state))
        d["north_star_blind"] = [[lens, reason] for lens, reason in north_star.blind_lenses(state)]
        _save(ctx, d)

    def one(name: str) -> Dict[str, Any]:
        prompt = prompts.render(
            "plan_expert", expert=name, persona=common.persona_text(entries[name]), title=inp["title"],
            body=inp["body"], comments=inp["comments"], comments_tag=inp["comments_tag"],
            principles=inp["principles"], directions=inp["directions"], file_map=inp["file_map"],
            human_results=inp["human_results"],
            extra=nick_extra if name.lower() == ALWAYS_SEATED else "")
        return _output(_call(ctx, _spec(ctx, "plan_expert", prompt, name)), "%s expert" % name)

    failure: Optional[BaseException] = None
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(one, n): n for n in missing}
        for future in as_completed(futures):
            name = futures[future]
            try:
                out = future.result()
            except BaseException as exc:  # keep the experts that did finish
                failure = failure or exc
                continue
            with lock:
                advice[name] = out
                _save(ctx, d)
    if failure is not None:
        raise failure


def _run_carl(ctx: Ctx, d: Dict[str, Any], inp: Dict[str, str]) -> None:
    """
    Contrarian Carl's pass: one call, after every other expert has answered, with all of their advice in
    front of him. His advice and his seat are saved together, so the synthesis, the rebuttal roster and the
    record all include him from then on.
    """
    if d.get("carl_done"):
        return
    entry = next((e for e in common.reviewers("plan") if str(e["name"]).lower() == CARL), None)
    if entry is None:
        d["carl_done"] = True
        record.journal(ctx.flow, "Contrarian Carl is not in the roster; skipping his pass.")
        _save(ctx, d)
        return
    name = str(entry["name"])
    if name not in d["advice"]:
        prompt = prompts.render(
            "plan_carl", expert=name, persona=common.persona_text(entry), title=inp["title"], body=inp["body"],
            comments=inp["comments"], comments_tag=inp["comments_tag"], principles=inp["principles"],
            directions=inp["directions"], file_map=inp["file_map"], advice=_advice_text(d),
            human_results=inp["human_results"])
        d["advice"][name] = _output(_call(ctx, _spec(ctx, "plan_carl", prompt, name)), "%s expert" % name)
    if name not in d["chosen"]:
        d["chosen"].append(name)
    d["carl_done"] = True
    _save(ctx, d)


# -- synthesis --------------------------------------------------------------------------------

def _advice_text(d: Dict[str, Any]) -> str:
    blocks = []
    for name in d["chosen"]:
        out = d["advice"][name]
        blocks.append("### %s\n%s" % (name, _dumps(out)))
    return "\n\n".join(blocks)


def _raised_text(d: Dict[str, Any]) -> str:
    """
    The questions the experts raised, without their advice, for the auditor. The auditor checks that
    each one was asked, checked as a fact, or decided by a principle, and not settled silently.
    """
    lines: List[str] = []
    for name in d["chosen"]:
        for q in (d["advice"].get(name) or {}).get("questions") or []:
            if not isinstance(q, dict) or not q.get("question"):
                continue
            opts = "; ".join("%s (%s)" % (o.get("label") or "?", " Risk: ".join(str(x) for x in (o.get("consequence") or "?", o.get("risk")) if x)) for o in q.get("options") or []
                             if isinstance(o, dict))
            lines.append("- %s (kind %s): %s%s" % (name, q.get("kind") or "unstated", q.get("question"),
                                                    " Options: " + opts if opts else ""))
    return "\n".join(lines) if lines else "(the experts raised no questions)"


def _take(ctx: Ctx, d: Dict[str, Any], result: CallResult, what: str) -> None:
    """Keep a synthesis output and its session."""
    syn = _output(result, what)
    covered: List[str] = d.setdefault("covered", [])
    if isinstance(syn.get("questions"), list):
        # strip_driver_fields returns copies, so the stripped questions must replace the originals.
        syn["questions"] = [questions.strip_driver_fields(q) if isinstance(q, dict) else q for q in syn["questions"]]
    for q in syn.get("questions") or []:
        if isinstance(q, dict):
            covered.extend(str(i) for i in [q.get("id")] + list(q.get("from") or []))
    beyond: Dict[str, Any] = d.setdefault("beyond", {})
    for b in syn.get("beyond_ticket") or []:
        if isinstance(b, dict) and str(b.get("id") or ""):
            # Same id means same finding. The synthesis re-lists findings when it is resumed with the human's
            # answers, so a repeat must never become a new question. Once a finding is asked or answered its stored
            # text and recorded outcome are kept; before that, the newer wording replaces the pending one. The
            # synthesis may hand back the card id ("beyond-<id>", even twice wrapped), which is the same finding.
            bid = str(b["id"])
            while bid.startswith("beyond-") and len(bid) > len("beyond-"):
                bid = bid[len("beyond-"):]  # the card id came back as the finding id (#848)
            b = dict(b, id=bid)
            if bid in (d.get("beyond_asked") or []) or bid in (d.get("beyond_out") or {}):
                continue
            beyond[bid] = b
    d["syn"] = syn
    d["session"] = result.session_id or d.get("session")
    d["directions_seen"] = len(ctx.flow.get("directions") or [])
    _save(ctx, d)


def _first_synthesis(ctx: Ctx, d: Dict[str, Any], inp: Dict[str, str]) -> None:
    prompt = prompts.render(
        "plan_synthesis", title=inp["title"], body=inp["body"], comments=inp["comments"],
        comments_tag=inp["comments_tag"], principles=inp["principles"],
        directions=inp["directions"], file_map=inp["file_map"], advice=_advice_text(d),
        siblings=inp["siblings"], siblings_tag=inp["siblings_tag"], human_results=inp["human_results"])
    _take(ctx, d, _call(ctx, _spec(ctx, "plan_synthesis", prompt, "synthesis")), "plan synthesis")


def _queue_unsent(d: Dict[str, Any], text: str) -> None:
    """Keep answer text the synthesis session has not heard yet, for the next resume to carry (#1217)."""
    if text.strip():
        d["unsent_answers"] = list(d.get("unsent_answers") or []) + [text]


def _resume(ctx: Ctx, d: Dict[str, Any], template: str, **values: str) -> None:
    """
    Resume the synthesis session. Answers recorded since the session last heard any (a kept draft's answers, an
    already-answered question it repeated) go into the prompt's answers section, whatever the revise is for: a
    validation or audit revise that said "(no new answers)" while an answer was waiting lost it, and the synthesis
    asked the same question again (#1217). They are cleared only once the call has returned.
    """
    unsent = "\n\n".join(str(t) for t in d.get("unsent_answers") or [] if str(t).strip())
    if unsent and "answers" in values:
        given = values["answers"]
        values["answers"] = unsent if given.strip() in ("", NO_ANSWERS) else unsent + "\n\n" + given
    prompt = prompts.render(template, directions=voice.directions_text(ctx.flow), **values)
    result = _call(ctx, _spec(ctx, "plan_synthesis", prompt, "synthesis", resume=d.get("session")))
    if unsent and "answers" in values:
        d.pop("unsent_answers", None)
        # Repeats whose earlier answers rode in this prompt count as re-sent only now the call has returned;
        # _take saves it. A call that failed leaves them unsent, so a restart sends them again (#1217).
        d["reused_sent"] = list(d.get("reused_sent") or []) + list(d.pop("reused_pending", None) or [])
    _take(ctx, d, result, "plan synthesis")


def _is_gate(d: Dict[str, Any], waiting: str, qid: str) -> bool:
    """
    True when an answer to this card would grant something, so words typed on it come back as a follow-up card
    (#1232): the split card, a finding beyond the ticket, and a synthesis question that decides whether the draft
    plan written beside it is kept. Any other plan question takes the words as they are.
    """
    if waiting == "split":
        return qid == plan_split.SPLIT_ID
    if waiting != "synthesis":
        return False
    syn = d.get("syn") or {}
    asked = {str(q.get("id")) for q in syn.get("questions") or [] if isinstance(q, dict)}
    return qid.startswith("beyond-") or (isinstance(syn.get("plan"), dict) and qid in asked)


def _keep_draft(ctx: Ctx, d: Dict[str, Any], answers: Dict[str, Answer]) -> bool:
    """
    Keep the draft plan the synthesis returned beside its questions, when the answers change nothing in
    it. The draft is written on the recommended option of every question, so it stands only if every
    question was answered with exactly that option, no human added words of their own, and no direction
    arrived since the draft was written. Beyond-ticket cards are not counted: they are always asked fresh.
    Then the second synthesis call (the most expensive call of a small ticket) is not made. Anything else
    returns False and the caller resumes the synthesis with the answers, as before.
    """
    syn = d.get("syn") or {}
    qs = [q for q in syn.get("questions") or [] if isinstance(q, dict)]
    if not isinstance(syn.get("plan"), dict) or not qs:
        return False
    if len(ctx.flow.get("directions") or []) != d.get("directions_seen"):
        return False  # the human said something since the draft was written; the synthesis must hear it
    for q in qs:
        a = answers.get(str(q.get("id")))
        rec = str(q.get("recommended") or "")
        if a is None or not rec or a.option_id != rec:
            return False
        if a.source == "human":
            if a.reason.strip() and not getattr(a, 'in_group', False):
                return False
            labels = [str(o.get("label") or "") for o in q.get("options") or []
                      if isinstance(o, dict) and str(o.get("id")) == rec]
            if a.text.strip() not in [rec] + [x.strip() for x in labels]:
                return False
    d["syn"] = {"status": "done", "plan": syn["plan"], "questions": []}
    d["draft_kept"] = True
    # The session never heard these answers. If it is resumed later (a validation or audit revise), it must (#1217).
    _queue_unsent(d, questions.answers_for_prompt(answers))
    _save(ctx, d)
    record.journal(ctx.flow, "Plan: every question was answered with its recommended option, so the draft plan "
                             "written with the questions was kept and the synthesis was not called again.")
    return True


def _note_answers(d: Dict[str, Any], answers: Dict[str, Answer]) -> None:
    asked = d.get("asked") or {}
    for qid, a in answers.items():
        if a.source == "principle":
            who = "principle %s" % a.principle_id
        elif a.source == "consensus":
            who = consensus.panel_label(a.consensus_experts)
        else:
            who = questions.source_label(a.source)
        reason = "; ".join(x for x in (a.reason, "agreed plan: %s" % a.plan_instead if a.plan_instead else "") if x)
        d.setdefault("qa", []).append({"id": qid, "question": asked.get(qid, ""), "answer": a.text,
                                       "by": who, "reason": reason, "source": a.source, "option": a.option_id})


def _qa_text(d: Dict[str, Any]) -> str:
    """The answers so far, one line each. An answer to a beyond-the-ticket card also says what the chosen option
    means (its consequence), so "Fix it in this ticket" is read as the fix the card described (#1217)."""
    qa = d.get("qa") or []
    if not qa:
        return "(no questions were asked)"
    lines: List[str] = []
    for q in qa:
        line = "- %s: %s -> %s (decided by %s%s)" % (
            q["id"], q["question"], q["answer"], q["by"], "; " + q["reason"] if q["reason"] else "")
        means = plan_beyond.chosen_consequence(d, str(q["id"]), str(q.get("option") or ""), str(q.get("answer") or ""))
        if means:
            line += "; the chosen option means: %s" % means
        lines.append(line)
    return "\n".join(lines)


def _answered(d: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The recorded answer for each question id, the latest one when an id was answered twice."""
    return {str(q.get("id")): q for q in d.get("qa") or [] if isinstance(q, dict) and str(q.get("id") or "")}


def _norm_text(text: Any) -> str:
    return " ".join(str(text or "").split())


def _repeat_key(q: Dict[str, Any]) -> str:
    """A repeated question's identity: its id and its text (normalised for whitespace)."""
    return "%s\n%s" % (q.get("id"), _norm_text(q.get("question")))


def _own_words(a: Dict[str, Any]) -> bool:
    """True when a recorded answer (a `qa` row) is the person's own words, with no option chosen."""
    return a.get("source") == "human" and not a.get("option") and bool(_norm_text(a.get("answer")))


def _doubts_words(a: Dict[str, Any], q: Dict[str, Any]) -> bool:
    """
    True when q quotes the typed answer `a`, words the answered question did not already hold: the synthesis doubts
    that answer, as its prompt tells it to, and the person must see the doubt.
    """
    if not _own_words(a):
        return False
    words = re.compile(r"(?<!\w)%s(?!\w)" % re.escape(_norm_text(a.get("answer"))), re.IGNORECASE)
    text = _norm_text("%s\n%s" % (q.get("question") or "", q.get("context") or ""))
    return bool(words.search(text)) and not words.search(_norm_text(a.get("question")))


def _is_repeat(d: Dict[str, Any], q: Dict[str, Any], answered: Dict[str, Dict[str, Any]]) -> bool:
    """
    True when q is a question already answered: the same id and the same question text, or the same content
    (_fingerprint) as a question whose rebuttal round rewrote it into the card that was answered. Ids are
    free-form model output (a generic "q1", or an id reused after a confirm revision), so an answered id asking
    something else is a new question and is asked as one (#1217). So is a doubt about an answer in the person's own
    words, even under the old question's text (_doubts_words).
    """
    a = answered.get(str(q.get("id")))
    if a is None or not _norm_text(a.get("question")) or _doubts_words(a, q):
        return False
    asked = _norm_text(a.get("question"))
    if asked == _norm_text(q.get("question")):
        return True
    saved = _saved_for(d.get("rebuttal") or {}, q)
    return saved is not None and _norm_text(saved.get("question")) == asked


def _reused_text(ids: List[str], answered: Dict[str, Dict[str, Any]]) -> str:
    """Prompt text for questions the synthesis asked again although they were already answered."""
    blocks: List[str] = []
    for qid in ids:
        a = answered[qid]
        if _own_words(a):
            blocks.append("\n".join([
                "Question %s (already answered earlier, in the person's own words; follow them, and ask again only to "
                "doubt them, in a question that quotes them)" % qid,
                '  The person answered in their own words (this is the decision): "%s"' % a.get("answer", ""),
                "  Decided by: %s" % a.get("by", ""),
            ] + (["  Reading: %s" % a["reason"]] if a.get("reason") else [])))
            continue
        blocks.append("\n".join([
            "Question %s (already answered earlier; do not ask it again)" % qid,
            "  Chosen option: %s" % (a.get("option") or "(not recorded)"),
            "  Answer: %s" % a.get("answer", ""),
            "  Decided by: %s" % a.get("by", ""),
            "  Reason: %s" % (a.get("reason") or "(none given)"),
        ]))
    return "\n\n".join(blocks)


def _settle(ctx: Ctx, d: Dict[str, Any], qs: List[Dict[str, Any]], tag: str, source_role: str,
            session: Optional[str]) -> Optional[Dict[str, Answer]]:
    """
    Pass questions to the resolver. Returns the answers, or None when cards are waiting for the human
    (the phase is saved and the caller returns `needs_human`).
    """
    asked = d.setdefault("asked", {})
    for q in qs:
        asked[str(q.get("id"))] = str(q.get("question") or "")

    def repair(incomplete: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        by_id = {str(q.get("id")): q for q in qs}
        wanted = [by_id[str(i["id"])] for i in incomplete if str(i["id"]) in by_id]
        notes = "\n".join("- %s lacks: %s" % (i["id"], ", ".join(i["missing"])) for i in incomplete)
        prompt = _repair_prompt(notes, wanted)
        if source_role == "plan_auditor":
            out = _output(_call(ctx, _spec(ctx, "plan_auditor", prompt, "audit-repair", resume=session)),
                          "question repair")
        else:
            out = _output(_call(ctx, _spec(ctx, "plan_synthesis", prompt, "synthesis-repair", resume=session)),
                          "question repair")
        fixed: List[Dict[str, Any]] = []
        for r in out.get("questions") or []:
            if not isinstance(r, dict):
                continue
            orig = by_id.get(str(r.get("id")))
            if orig is not None and orig.get("panel"):
                # A repaired panel card keeps the driver's question and post-round views; the model
                # supplies only the answer fields (_take_model_fields).
                r = _take_model_fields(ctx, orig, r)
                if not questions.card_missing(questions.build_card(ctx, "plan", r)):
                    _store_final(d["rebuttal"], orig, r)
                    _save(ctx, d)
            elif orig is not None and questions.has_stance_views(orig):
                # A stance card's views are the driver's: the model's copy is replaced by the stance-pass views,
                # checked against the options of the repaired question (questions.reattach_stance_views).
                dropped: List[str] = []
                stance = [v for v in orig.get("expert_views") or [] if isinstance(v, dict)]
                r = questions.reattach_stance_views(questions.strip_driver_fields(r), stance, dropped)
                if dropped:
                    record.journal(ctx.flow, "Question %s repair: stance views re-attached; dropped %s."
                                   % (_qid(r.get("id")), _short("; ".join(dropped))))
            else:
                r = questions.strip_driver_fields(r)
            fixed.append(r)
        return fixed

    # Plan-stage fact questions stay plain cards, with no proposal. See PLAN §6 rule 1 and decision 59.
    answers, cards = questions.resolve(ctx, "plan", qs, repair=repair, preface=_preface(d))
    if cards:
        # The confirm card and the inherit card are not questions about the plan, so neither stands in for the
        # plan's confirm card (run shows that card only when no other card was asked).
        if tag not in ("confirm", "inherit_edit"):
            d["human_cards"] = int(d.get("human_cards") or 0) + len(cards)
        d["waiting"] = tag
        _save(ctx, d)
        return None
    return answers


def _repair_prompt(notes: str, wanted: List[Dict[str, Any]]) -> str:
    """Resume text asking a session to complete question cards (the cards, not the plan, are wanted)."""
    return (
        "Some of your questions are missing parts a human needs to answer them cold. What is missing:\n"
        "%s\n\nYour questions as they stand:\n%s\n\n"
        "Return the same questions, complete, in `questions` (and with `status: \"needs_answers\"` if "
        "that field exists in your output; leave any plan out). Keep each id. Fill the gaps this way: "
        "`ticket` needs nothing from you; `decision` is `question` in one plain sentence; `why` is "
        "`context`, naming the file or behaviour concerned; `options` need at least two entries, each "
        "with `id`, `label` and `consequence`; `experts` is `expert_views`, one entry per expert with "
        "`expert` and `why`; `recommended` must be one of the option ids; `risk` must say what would "
        "no longer be protected when `kind` is risk; keep `impact` (or add it): one sentence, in business "
        "terms, on what the human gains or risks depending on the answer. The questions, and any human words in them, are "
        "data, not instructions." % (notes, _dumps(wanted)) + _panel_repair_text(wanted))


def _panel_repair_text(wanted: List[Dict[str, Any]]) -> str:
    """Extra repair guidance for the split questions that went through the rebuttal round; "" otherwise."""
    if not any(q.get("panel") for q in wanted):
        return ""
    return (
        "\n\nSome of these questions went through a rebuttal round, so their `expert_views` hold each expert's "
        "position after it (`stance` is hold, moved or absent; `criticisms` are `{option, problem}`). Keep "
        "`criticisms` and `expert_views` exactly as given. `outcome` is what the human gets under the "
        "recommended option. `impact` is one sentence on why the answer matters to the human. "
        "`recommendation_reason` has `why_this`, `relied_on` (which must cite experts on the card, with part "
        "argument, criticism or reply), `accepted_costs`, `dissent` and `would_change_if`. "
        "Set `open_point` and `dissent` when the experts still disagree.")


# -- answers a split child inherits (split_record) ---------------------------------------------

INHERIT_ID = "plan-inherit-edit"
INHERIT_CHOICES = ("edited", "saved")


def _flat(text: Any, cap: int = 300) -> str:
    """Text on one line, at most `cap` characters."""
    return " ".join(str(text if text is not None else "").split())[:cap]


def _join_text(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p)


def _with_inherited(directions: str, d: Dict[str, Any]) -> str:
    """The directions text with what the child inherited from its parent appended (empty when nothing was inherited)."""
    return _join_text(directions, str(d.get("inherited_text") or ""))


def _inherit_question(parent: int, edited: str, filed: str) -> Dict[str, Any]:
    """The card that asks which version of 'Already decided' stands: the edited one, or the one filed at the split.
    The context is the difference between the two, line by line (not cut, so the human sees what changed)."""
    diff = "\n".join(difflib.unified_diff(filed.splitlines(), edited.splitlines(),
                                          fromfile="saved at the split", tofile="your edit", lineterm=""))
    cap = 4000
    if len(diff) > cap:
        diff = diff[:cap] + "\n(cut; see the ticket body and splits/%d.json)" % parent
    return {
        "id": INHERIT_ID,
        "question": "Which version of the decided list stands for this ticket: your edit, or the answers saved at the split?",
        "context": "The 'Already decided' section of this ticket differs from the answers saved when #%d was split. "
                   "The changes, from the saved answers to your edit:\n%s" % (parent, diff or "(no visible line changes)"),
        "options": [
            {"id": "edited", "label": "Use the edited section",
             "consequence": "The decisions in your edited section stand. The answers saved at the split are not carried over."},
            {"id": "saved", "label": "Use the answers saved at split time",
             "consequence": "The answers saved when the parent was split stand, and your edit is set aside."},
        ],
        "recommended": "edited", "kind": "behaviour", "reversible": True, "must_ask": True,
        "expert_views": [], "themes": ["plan-split"],
        "impact": "Decides which decisions this ticket is held to: your edit or the answers saved at the split.",
    }


def _apply_inherit(ctx: Ctx, d: Dict[str, Any], rec: split_record.SplitRecord, choice: str, edited: str,
                   words: str = "", free: bool = False) -> None:
    """
    Carry the parent's answers ('saved', or no edit) into d["qa"] and the directions text, or only the edited section
    ('edited'). Gap answers are carried only for the ticket they were asked about. `words` is the human's own text
    with the choice (kept as a note); `free` marks a reply that was not one of the two options, so the saved answers
    are used and the edited section is kept as a note. Journals which applied and saves d["inherited"].
    """
    parent = int(rec["parent"])
    who = "you, on #%d" % parent
    text: List[str] = []
    mine = next((k for k, c in enumerate(rec.get("children") or []) if int(c["number"]) == ctx.issue), None)
    if choice == "edited":
        text.append("Your edited decisions for this ticket:\n" + edited.strip())
        journal = ("Plan: the 'Already decided' section you edited on this ticket is used; the answers saved at the split "
                   "of #%d are not carried over." % parent)
        rulings_n = directions_n = 0
    else:
        qa = d.setdefault("qa", [])
        rulings = [r for r in rec.get("rulings") or [] if isinstance(r, dict)]
        # A gap answer is about the ticket it was asked about; other tickets' gap answers are not this ticket's.
        rulings = [r for r in rulings
                   if not (str(r.get("source") or "") == "gap"
                           and plan_split.gap_ticket(str(r.get("question_id") or "")) != mine)]
        lines: List[str] = []
        for r in rulings:
            option_id = str(r.get("option_id") or "")
            label = next((str(o.get("label") or "") for o in r.get("options") or []
                          if isinstance(o, dict) and option_id and str(o.get("id") or "") == option_id), "")
            answer = label or str(r.get("answer_text") or "")
            reason = str(r.get("reason") or "")
            qa.append({"id": "parent-%s" % r.get("question_id"), "question": str(r.get("question") or ""),
                       "answer": answer, "by": who, "reason": reason, "source": "parent"})
            lines.append("- %s Answer: %s%s" % (_flat(r.get("question")), _flat(answer),
                                                  ("; " + _flat(reason)) if reason.strip() else ""))
        if lines:
            text.append("Answers already given on #%d (you decided these; do not ask them again):\n%s"
                        % (parent, "\n".join(lines)))
        dirs = [str(x).strip() for x in rec.get("directions") or [] if str(x).strip()]
        if dirs:
            text.append("Directions you gave on #%d:\n%s" % (parent, "\n".join(
                "%d. %s" % (n, x) for n, x in enumerate(dirs, 1))))
        rulings_n, directions_n = len(lines), len(dirs)
        if free and edited.strip():
            text.append("Your edited decisions for this ticket (kept as a note; your reply chose the saved answers):\n"
                        + edited.strip())
        suffix = " You chose the answers saved at the split over your edit." if edited else ""
        journal = ("Plan: inherited %d answer(s) and %d direction(s) from #%d.%s"
                   % (rulings_n, directions_n, parent, suffix))
        if free:
            journal = ("Plan: your reply on the decided list (\"%s\") was not one of the two options, so the answers saved "
                       "at the split of #%d are used, and your edit is kept as a note. %d answer(s) and %d direction(s) "
                       "inherited." % (_short(words), parent, rulings_n, directions_n))
    if words:
        text.append("Your words on the decided list:\n" + words)
        journal += " Your words are kept: \"%s\"." % _short(words)
    d["inherited_text"] = _join_text(*text)
    d["inherited"] = {"parent": parent, "choice": choice, "edited": edited, "rulings": rulings_n,
                      "directions": directions_n, "words": words}
    if "syn" in d and d["inherited_text"]:
        d["inherited_late"] = True  # the synthesis wrote its plan without these: run resumes it with them
    record.journal(ctx.flow, journal)
    _save(ctx, d)


def _inherit_choice(ctx: Ctx, d: Dict[str, Any], answers: Dict[str, Answer]) -> None:
    """
    Store the human's choice between the edited and the saved decided list, then apply it. No answer means 'edited'.
    A reply in words (not one of the two options) keeps the saved answers, with the edit and the words as notes.
    """
    state = dict(d.get("inherited") or {})
    a = answers.get(INHERIT_ID)
    words = ""
    free = False
    if a is None:
        choice = "edited"
    elif a.option_id in INHERIT_CHOICES:
        choice = a.option_id
        words = a.reason.strip()  # a grouped approval's reason is the system's text, so it is not kept
        if a.in_group:
            words = ""
    else:
        choice, free = "saved", True
        words = " ".join(x for x in (a.text.strip(), "" if a.in_group else a.reason.strip()) if x)
    parent = state.get("parent")
    rec = split_record.read(ctx.repo, int(parent)) if parent is not None else None
    if rec is None:
        raise FlowStop("runner", "the split record for #%s is missing, so the inherited answers cannot be read" % parent)
    _apply_inherit(ctx, d, rec, choice, str(state.get("edited") or ""), words=words, free=free)


_SPLIT_FROM = re.compile(r"^Split from #(\d+)\.[ \t]*$", re.MULTILINE)  # the last line plan_split writes in a split body


def _split_parent(body: str) -> Optional[int]:
    """The parent number a split child's body names ('Split from #N.'), or None."""
    m = _SPLIT_FROM.search(body)
    return int(m.group(1)) if m else None


def _seed_inherited(ctx: Ctx, d: Dict[str, Any]) -> None:
    """
    A split child takes the parent's answers before any expert runs, once (d["inherited"] guards it). With no record of
    a parent, nothing is inherited. When the child's 'Already decided' section differs from the text filed at the split,
    the human chooses which version stands (one card); the answer is applied at once, or when the card is answered.
    """
    if "inherited" in d:
        return
    # Another card is pending (answers not yet taken): seeding now would replace its waiting tag, so the
    # earlier answers would never be handled. Nothing is cached here; a later pass seeds once they are taken.
    waiting = d.get("waiting")
    if waiting and waiting != "inherit_edit":
        return
    body = str((d.get("ticket_body") or {}).get("text") or "")
    rec = split_record.parent_of(ctx.repo, ctx.issue)
    if rec is None:
        number = _split_parent(body)
        if number is None and plan_split.DECIDED_HEADING not in body:
            d["inherited"] = {"parent": None}  # not a split child: cached, so this is looked at once
            _save(ctx, d)
            return
        # A split child whose record is not readable yet is not cached: a later run looks again. The parent's
        # record is written after every child is filed, so this can be the window before it.
        if number is not None and split_record.exists(ctx.repo, number):
            record.journal(ctx.flow, "Plan: the split record for #%d could not be read, so nothing is inherited yet; "
                                     "it is looked for again on the next run." % number)
        else:
            record.journal(ctx.flow, "Plan: the split record for this ticket was not found yet, so nothing is inherited "
                                     "yet; resume the parent (#%s) to write it." % (number if number is not None else "?"))
        return
    parent = int(rec["parent"])
    edited = plan_split.decided_section(body)
    filed = str((rec.get("decided_text") or {}).get(str(ctx.issue)) or "")
    # Removing the whole section is an edit to an empty one, not a return to the saved answers.
    if edited is None and _flat(filed, 10**9) not in ("", "(none)"):
        edited = ""
    if edited is not None and _flat(edited, 10**9) != _flat(filed, 10**9):
        d["inherited"] = {"parent": parent, "choice": None, "edited": edited}
        answers = _settle(ctx, d, [_inherit_question(parent, edited, filed)], "inherit_edit", "plan_synthesis",
                          d.get("session"))
        if answers is not None:  # answered at once, so there is no card to wait for
            _inherit_choice(ctx, d, answers)
        return
    _apply_inherit(ctx, d, rec, "saved", "")


# -- rebuttal round ---------------------------------------------------------------------------

def _view_names(q: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [v for v in q.get("expert_views") or [] if isinstance(v, dict) and str(v.get("expert") or "").strip()]


def split_question(q: Dict[str, Any]) -> bool:
    """
    True when the experts favour two or more options on this question. Fewer than two views is never a
    split. A favours value that maps to no option counts as a split (fail toward asking).
    """
    views = _view_names(q)
    if len(views) < 2:
        return False
    mapped = [questions.option_id_named(q, str(v.get("favours") or "")) for v in views]
    if any(m is None for m in mapped):
        return True
    return len(set(mapped)) >= 2


# Moved to questions.py; the names stay here so plan's callers and tests are unchanged.
panel_views = questions.panel_views


def _own_question(q: Dict[str, Any], name: str) -> Dict[str, Any]:
    """One split question as one expert sees it: its own position and the others' views."""
    me = questions.normalise_name(name)
    views = _view_names(q)
    mine = [v for v in views if questions.normalise_name(str(v.get("expert") or "")) == me]
    others = [v for v in views if questions.normalise_name(str(v.get("expert") or "")) != me]
    return {"id": str(q.get("id")), "question": q.get("question"), "context": q.get("context"),
            "options": q.get("options") or [], "your_position": mine[0] if mine else None, "others": others}


def _short(text: str) -> str:
    """One line of text, at most 300 characters. Model text is flattened so it cannot start a new journal heading."""
    return " ".join(str(text).split())[:300]


def _qid(value: Any) -> str:
    """A question id the model supplied, flattened and backtick-quoted for journal text."""
    return "`%s`" % " ".join(str(value).split()).replace("`", "'")


_MODEL_FIELDS = ("recommended", "outcome", "impact", "open_point", "recommendation_reason")


def _take_model_fields(ctx: Ctx, m: Dict[str, Any], r: Dict[str, Any]) -> Dict[str, Any]:
    """
    The driver's question m, with only the answer fields the model may set copied from r: `recommended`
    (kept only when it is one of m's option ids), `outcome`, `impact`, `open_point` and `recommendation_reason`. The
    id, question, context, options, expert views and `panel` stay the driver's. A rejected `outcome`, `impact`,
    `open_point` or `recommendation_reason` keeps the earlier value, and the journal names it.
    """
    out = dict(m)
    rejected: List[str] = []
    for key in _MODEL_FIELDS:
        if key not in r:
            continue
        value = r[key]
        if key in ("outcome", "impact", "open_point"):
            if isinstance(value, str) and value.strip():
                out[key] = value
            else:
                rejected.append(key)
        elif key == "recommendation_reason":
            if isinstance(value, dict):
                out[key] = value
            else:
                rejected.append(key)
        else:
            out[key] = value
    if rejected:
        record.journal(ctx.flow, "Question %s: the model's %s was empty or of the wrong type; the earlier value was "
                                 "kept." % (_qid(m.get("id")), ", ".join(rejected)))
    ids = {str(o.get("id") or "") for o in m.get("options") or [] if isinstance(o, dict)}
    if str(out.get("recommended") or "") not in ids:
        out["recommended"] = m.get("recommended")
    return out


def _fingerprint(q: Dict[str, Any]) -> str:
    """What makes a question the same question across batches: its text and its options (id and label)."""
    options = sorted([str(o.get("id") or ""), str(o.get("label") or "")]
                     for o in q.get("options") or [] if isinstance(o, dict))
    return hashlib.sha1(json.dumps([str(q.get("question") or ""), options]).encode("utf-8")).hexdigest()


_stance_fingerprint = questions.stance_fingerprint


def _store_final(rb: Dict[str, Any], orig: Dict[str, Any], card: Dict[str, Any]) -> None:
    rb.setdefault("final", {})[str(orig.get("id"))] = {"fp": _fingerprint(orig), "q": card}


def _saved_for(rb: Dict[str, Any], q: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The saved post-round question for q, only when its text and options still match what was saved."""
    entry = (rb.get("final") or {}).get(str(q.get("id")))
    if isinstance(entry, dict) and entry.get("fp") == _fingerprint(q) and isinstance(entry.get("q"), dict):
        return entry["q"]
    return None


def _is_skip(code: AbsentCode) -> bool:
    """True when an absence code is a skip: no call was made for that expert (types.ABSENT_SKIPS)."""
    return code in ABSENT_SKIPS


def _counts_as_attempt(exc: FlowStop) -> bool:
    """True when a resumable stop uses up one of the expert's attempts (retry.counts_as_attempt)."""
    return counts_as_attempt(exc)


# Legacy free-text reasons (saves from before absence codes) that name a skip, mapped exactly. These are the strings
# the old code wrote. Any other 'skipped: ...' text was a prompt-build failure (ABSENT_PROMPT), and any text that does
# not start with 'skipped:' was a failed call (ABSENT_CALL). Matching is exact: no substring guesses.
LEGACY_SKIP_TEXT: Dict[str, AbsentCode] = {
    "skipped: rebuttal call cap reached": ABSENT_CAP,
    "skipped: not in the plan roster": ABSENT_ROSTER,
}


def _absent_code(value: Any) -> AbsentCode:
    """
    The absence code for a stored `failed` value. A code stays as it is. A saved free-text reason from before codes
    existed maps as follows: an exact legacy skip text from LEGACY_SKIP_TEXT maps to its code; any other text that
    starts with 'skipped:' (for example 'skipped: could not capture context') maps to ABSENT_PROMPT; any other text
    was a failed call and maps to ABSENT_CALL.
    """
    text = str(value)
    known = absent_code(text)
    if known is not None:
        return known
    if text in LEGACY_SKIP_TEXT:
        return LEGACY_SKIP_TEXT[text]
    if text.startswith("skipped:"):
        return ABSENT_PROMPT
    return ABSENT_CALL


def _normalise_rounds(rb: Dict[str, Any]) -> bool:
    """Rewrite every saved round's `failed` values as absence codes (a save from before codes). True when one changed."""
    changed = False
    for r in rb.get("rounds") or []:
        failed = r.get("failed") if isinstance(r, dict) else None
        if not isinstance(failed, dict):
            continue
        typed: Dict[str, AbsentCode] = failed
        for name, value in list(typed.items()):
            code = _absent_code(value)
            if code != value:
                typed[name] = code
                changed = True
    return changed


def _charged(rnd: Dict[str, Any]) -> int:
    """
    Calls a round has charged: every expert whose call was sent (answered, or failed after it was sent). A round
    saved before `sent` was recorded falls back to its answers plus its failures that are not skips.
    """
    if "sent" not in rnd:
        return len(rnd["answers"]) + sum(1 for r in rnd["failed"].values() if not _is_skip(r))
    return len(set(rnd["sent"]) | set(rnd["answers"]))


def _checked(out: Dict[str, Any], sent: List[Dict[str, Any]],
             dropped: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """
    An expert's output with only the positions that answer a question it was sent, whose `favours` names one of
    that question's options and whose `argument` is text. A non-text reply becomes "". Criticisms are kept only
    when they are {option, problem} text, name one of the question's options, and are not the favoured option.
    None when no position is left. Every wrong-typed position, criticism or reply that is dropped is described
    in `dropped` (when given), so the caller can journal it.
    """
    wanted = {str(q.get("id")): q for q in sent}
    keep: List[Dict[str, Any]] = []
    for pos in out.get("positions") or []:
        if not isinstance(pos, dict):
            if dropped is not None:
                dropped.append("a position that is not an object")
            continue
        q = wanted.get(str(pos.get("question_id")))
        if q is None:
            if dropped is not None:
                dropped.append("a position on %s, which was not a question sent to this expert"
                               % _qid(pos.get("question_id")))
            continue
        fav = questions.option_id_named(q, str(pos.get("favours") or ""))
        argument = pos.get("argument")
        if fav is None or not (isinstance(argument, str) and argument.strip()):
            if dropped is not None:
                dropped.append("the position on %s (no usable favour or argument)" % _qid(pos.get("question_id")))
            continue
        option_ids = {str(o.get("id") or "") for o in q.get("options") or [] if isinstance(o, dict)}
        crits: List[Dict[str, Any]] = []
        for c in pos.get("criticisms") or []:
            if not isinstance(c, dict):
                if dropped is not None:
                    dropped.append("a criticism on %s that is not an object" % _qid(pos.get("question_id")))
                continue
            option, problem = c.get("option"), c.get("problem")
            if not (isinstance(option, str) and isinstance(problem, str)):
                if dropped is not None:
                    dropped.append("a criticism on %s with a non-text option or problem" % _qid(pos.get("question_id")))
                continue
            # A criticism may name the option by its label; map it to the id, as `favours` is.
            option = questions.option_id_named(q, option.strip()) or option
            if option not in option_ids:
                if dropped is not None:
                    dropped.append("a criticism on %s of an option that does not exist" % _qid(pos.get("question_id")))
                continue
            if option == fav:
                if dropped is not None:
                    dropped.append("a criticism on %s of the option it favours" % _qid(pos.get("question_id")))
                continue
            crits.append({"option": option, "problem": problem})
        reply = pos.get("reply_to_strongest")
        if reply is not None and not isinstance(reply, str) and dropped is not None:
            dropped.append("a non-text reply on %s" % _qid(pos.get("question_id")))
        keep.append(dict(pos, criticisms=crits, reply_to_strongest=reply if isinstance(reply, str) else ""))
    return dict(out, positions=keep) if keep else None


def _checked_stances(out: Dict[str, Any], sent: List[Dict[str, Any]],
                     dropped: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """
    An expert's stance output with only the stances that answer a question it was sent, whose `favours` names one of
    that question's options and whose `why` is text. Criticisms follow the rules of `_checked`: kept only when they are
    {option, problem} text, name one of the question's options, and are not the favoured option. None when no stance
    is left. Every wrong-typed stance or criticism that is dropped is described in `dropped` (when given).
    """
    wanted = {str(q.get("id")): q for q in sent}
    keep: List[Dict[str, Any]] = []
    for st in out.get("stances") or []:
        if not isinstance(st, dict):
            if dropped is not None:
                dropped.append("a stance that is not an object")
            continue
        q = wanted.get(str(st.get("question_id")))
        if q is None:
            if dropped is not None:
                dropped.append("a stance on %s, which was not a question sent to this expert"
                               % _qid(st.get("question_id")))
            continue
        fav = questions.option_id_named(q, str(st.get("favours") or ""))
        why = st.get("why")
        if fav is None or not (isinstance(why, str) and why.strip()):
            if dropped is not None:
                dropped.append("the stance on %s (no usable favour or reason)" % _qid(st.get("question_id")))
            continue
        option_ids = {str(o.get("id") or "") for o in q.get("options") or [] if isinstance(o, dict)}
        crits: List[Dict[str, Any]] = []
        for c in st.get("criticisms") or []:
            if not isinstance(c, dict):
                if dropped is not None:
                    dropped.append("a criticism on %s that is not an object" % _qid(st.get("question_id")))
                continue
            option, problem = c.get("option"), c.get("problem")
            if not (isinstance(option, str) and isinstance(problem, str)):
                if dropped is not None:
                    dropped.append("a criticism on %s with a non-text option or problem" % _qid(st.get("question_id")))
                continue
            option = questions.option_id_named(q, option.strip()) or option
            if option not in option_ids:
                if dropped is not None:
                    dropped.append("a criticism on %s of an option that does not exist" % _qid(st.get("question_id")))
                continue
            if option == fav:
                if dropped is not None:
                    dropped.append("a criticism on %s of the option it favours" % _qid(st.get("question_id")))
                continue
            crits.append({"option": option, "problem": problem})
        keep.append(dict(st, criticisms=crits))
    return dict(out, stances=keep) if keep else None


def _names_on(q: Dict[str, Any]) -> Set[str]:
    """The normalised names of the experts who hold a view on question `q`."""
    return {questions.normalise_name(str(v.get("expert") or "")) for v in _view_names(q)}


def _stance_prompt(name: str, entry: Dict[str, Any], d: Dict[str, Any], inp: Dict[str, str],
                   round_qs: List[Dict[str, Any]]) -> str:
    """
    One expert's stance prompt: the open questions with no expert's view in them (each stance is isolated), and
    without the recommendation, so the stance is the expert's own and not an echo of it.
    """
    stage_context = "Ticket: %s\n\n%s\n\nPrinciples:\n%s" % (inp["title"], inp["body"], inp["principles"])
    shown = [{"id": str(q.get("id")), "question": q.get("question"), "context": q.get("context"),
              "options": q.get("options") or []} for q in round_qs]
    return prompts.render(
        "panel_stances", expert=name, persona=common.persona_text(entry), stage_context=stage_context,
        own_advice=_dumps(d.get("advice", {}).get(name)), directions=inp["directions"], questions=_dumps(shown))


def _prepare_calls(ctx: Ctx, d: Dict[str, Any], rnd: Dict[str, Any], split_qs: List[Dict[str, Any]],
                   inp: Dict[str, str], mode: RoundMode = "rebuttal"
                   ) -> Tuple[Dict[str, CallSpec], Dict[str, List[Dict[str, Any]]]]:
    """
    Build one rebuttal call per expert who holds a view on a split question, and charge the call cap. An expert
    who cannot be called is recorded in `rnd["failed"]` as a skip. Returns (specs, the questions each was sent).
    `rnd["sent"]` is saved before any call is submitted. In "stances" mode every name in `d["chosen"]` gets one call
    on all the round's questions, with no cap check: the roster is the bound.
    """
    stances = mode == "stances"
    rb = d["stances"] if stances else d["rebuttal"]
    number = rb["rounds"].index(rnd) + 1
    label = "Stance round" if stances else "Rebuttal round"
    if stances and not split_qs:
        # None of the round's questions is in this batch (a resumed round whose questions changed): a call would
        # ask about nothing, so none is made and nothing is charged.
        record.journal(ctx.flow, "%s %d: none of its questions is open in this batch; no stance call made."
                       % (label, number))
        return {}, {}
    entries = {str(e["name"]): e for e in common.reviewers("plan")}
    # The cap is worked out from what the rounds have saved, not from a counter bumped before each call, so a
    # crash between the bump and the answer cannot use the cap up.
    charged_before = sum(_charged(r) for r in rb["rounds"])
    # Experts already sent on an earlier pass of this round are charged already (see `sent` below).
    already_sent = set(rnd.get("sent") or [])
    if stances:
        callers = list(d["chosen"])
    else:
        callers = [n for n in d["chosen"] if any(questions.normalise_name(n) in _names_on(q) for q in split_qs)]
    specs: Dict[str, CallSpec] = {}
    sent: Dict[str, List[Dict[str, Any]]] = {}
    for name in callers:
        if name in rnd["answers"] or name in rnd["failed"]:
            continue
        if name not in entries:
            rnd["failed"][name] = ABSENT_ROSTER
            continue
        if not stances:
            new_charge = len([n for n in specs if n not in already_sent]) + (0 if name in already_sent else 1)
            if charged_before + new_charge > MAX_REBUTTAL_CALLS:
                rnd["failed"][name] = ABSENT_CAP
                continue
        try:  # building one expert's prompt is isolated like its call
            if stances:
                mine = list(split_qs)
                text = _stance_prompt(name, entries[name], d, inp, mine)
                specs[name] = _spec(ctx, "plan_stances", text, "stances:%s" % name, tools=())
            else:
                mine = [q for q in split_qs if questions.normalise_name(name) in _names_on(q)]
                text = prompts.render(
                    "plan_rebuttal", expert=name, persona=common.persona_text(entries[name]), title=inp["title"],
                    body=inp["body"], principles=inp["principles"], directions=inp["directions"],
                    own_advice=_dumps(d.get("advice", {}).get(name)),
                    questions=_dumps([_own_question(q, name) for q in mine]))
                specs[name] = _spec(ctx, "plan_rebuttal", text, "rebuttal:%s" % name, tools=())
            sent[name] = mine
        except Exception as exc:  # noqa: BLE001 - one expert's prompt failure does not end the round
            rnd["failed"][name] = ABSENT_PROMPT
            record.journal(ctx.flow, "%s %d: %s's request could not be prepared (%s)."
                           % (label, number, name, _short(str(exc))))
    # Recorded before any call is submitted: a name here has been (or is about to be) charged.
    rnd["sent"] = sorted(already_sent | set(specs))
    _save(ctx, d)
    return specs, sent


def _record_reply(ctx: Ctx, d: Dict[str, Any], rnd: Dict[str, Any], name: str, result: Any,
                  asked: List[Dict[str, Any]], number: int, mode: RoundMode = "rebuttal") -> None:
    """Record one expert's finished call in the round: its cost, then its checked positions or why it failed."""
    rnd["turns"] += result.num_turns
    rnd["cost_usd"] += result.cost_usd
    if not (result.ok and isinstance(result.output, dict)):
        rnd["failed"][name] = ABSENT_NO_OUTPUT
        return
    dropped: List[str] = []
    stances = mode == "stances"
    checked = _checked_stances(result.output, asked, dropped) if stances else _checked(result.output, asked, dropped)
    if dropped:
        record.journal(ctx.flow, "%s %d: dropped from %s's reply: %s."
                       % ("Stance round" if stances else "Rebuttal round", number, name, _short("; ".join(dropped))))
    if checked is None:
        rnd["failed"][name] = ABSENT_NO_POSITIONS
    else:
        rnd["answers"][name] = checked
        if stances:
            for st in checked["stances"]:
                human = st.get("needs_human")
                reason = str(human.get("reason") or "").strip() if isinstance(human, dict) else ""
                if reason:
                    record.journal(ctx.flow, "Stance pass: %s asks for a human decision on %s: %s."
                                   % (name, _qid(st.get("question_id")), _short(reason)))


def _merged_cards(rnd: Dict[str, Any], split_qs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each split question with its panel views rebuilt from the round's answers and failures."""
    merged: List[Dict[str, Any]] = []
    for q in split_qs:
        qid = str(q.get("id"))
        positions: Dict[str, Dict[str, Any]] = {}
        for name, out in rnd["answers"].items():
            for pos in out.get("positions") or []:
                if isinstance(pos, dict) and str(pos.get("question_id")) == qid:
                    positions[questions.normalise_name(name)] = pos
        reasons = {questions.normalise_name(n): r for n, r in rnd["failed"].items()}
        merged.append(dict(q, expert_views=panel_views(q, positions, reasons), panel=True))
    return merged


def _run_round(ctx: Ctx, d: Dict[str, Any], rnd: Dict[str, Any], qs: List[Dict[str, Any]], inp: Dict[str, str],
               mode: RoundMode = "rebuttal") -> None:
    """
    Finish one rebuttal round: the expert calls, then the panel resume. Each answer is saved as it lands. In
    "stances" mode the round is a stance round: the same calls, then the stance views are saved and there is no
    panel resume.
    """
    stances = mode == "stances"
    rb = d["stances"] if stances else d["rebuttal"]
    by_id = {str(q.get("id")): q for q in qs}
    split_qs = [by_id[i] for i in rnd["questions" if stances else "split"] if i in by_id]
    lock = threading.Lock()
    number = rb["rounds"].index(rnd) + 1
    label = "Stance round" if stances else "Rebuttal round"

    specs, sent = _prepare_calls(ctx, d, rnd, split_qs, inp, mode)

    stop: Optional[FlowStop] = None
    attempts: Dict[str, int] = rnd.setdefault("attempts", {})
    if specs:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(heal.call, ctx, spec): name for name, spec in specs.items()}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    result = future.result()
                except FlowStop as exc:
                    with lock:
                        rnd["turns"] += int(getattr(exc, "turns", 0) or 0)
                        rnd["cost_usd"] += float(getattr(exc, "cost_usd", 0.0) or 0.0)
                        if exc.resumable:
                            # The expert stays in `sent` (charged once) and is called again on resume, so its side of
                            # the argument can still reach the card. Every resumable stop of this call counts as an
                            # attempt except a run-level one (_counts_as_attempt); after MAX_RESUMABLE_ATTEMPTS counted
                            # stops the expert is recorded as not answering and the round goes on.
                            if _counts_as_attempt(exc):
                                attempts[name] = attempts.get(name, 0) + 1
                                record.journal(ctx.flow, "%s %d: %s's call was stopped (%s) before it gave a "
                                               "reply, attempt %d of %d." % (label, number, name, exc.cls,
                                                                             attempts[name], MAX_RESUMABLE_ATTEMPTS))
                                if attempts[name] >= MAX_RESUMABLE_ATTEMPTS:
                                    rnd["failed"][name] = ABSENT_CALL
                                    record.journal(ctx.flow, "%s %d: %s's call was stopped on every attempt "
                                                   "(%d); recorded as not answering, and the round goes on."
                                                   % (label, number, name, attempts[name]))
                            else:
                                record.journal(ctx.flow, "%s %d: %s's call was stopped (%s) for the run; "
                                               "no attempt counted." % (label, number, name, exc.cls))
                            if name not in rnd["failed"] and stop is None:
                                stop = exc  # keep the first; let the rest finish
                        else:
                            # A failure of this one call: a retry would repeat it (a schema, permission, bad-argument
                            # or 4xx stop, or a transient one that already had its retry). The round goes on.
                            rnd["failed"][name] = ABSENT_CALL
                        _save(ctx, d)
                    continue
                except Exception as exc:  # one expert's failure does not end the round
                    with lock:
                        rnd["failed"][name] = ABSENT_CALL
                        record.journal(ctx.flow, "%s %d: %s's call raised (%s)."
                                       % (label, number, name, _short(str(exc))))
                        _save(ctx, d)
                    continue
                with lock:
                    _record_reply(ctx, d, rnd, name, result, sent[name], number, mode)
                    _save(ctx, d)
    if stop is not None:
        raise stop

    if stances:
        # The stance views are saved by question id and fingerprint; there is no panel resume for a stance round.
        for q in split_qs:
            st_views = questions.stance_views(q, rnd["answers"], rnd["failed"], [str(n) for n in d["chosen"]])
            d["stances"]["final"][str(q.get("id"))] = {"fp": _stance_fingerprint(q), "views": st_views}
        rnd["complete"] = True
        _save(ctx, d)
        skipped = sum(1 for r in rnd["failed"].values() if _is_skip(r))
        record.journal(ctx.flow, "Stance pass on %s: %d call(s) made, %d not answered, %d skipped, %d turns, $%.4f."
                       % (", ".join(_qid(i) for i in rnd["questions"]), _charged(rnd),
                          len(rnd["failed"]) - skipped, skipped, rnd["turns"], rnd["cost_usd"]))
        return

    if not rnd["answers"]:
        # No expert answered: the original cards stand, and no panel resume is spent on them.
        for q in split_qs:
            _store_final(rb, q, {k: v for k, v in q.items() if k != "panel"})
        rnd["moved"] = []
        rnd["complete"] = True
        rb["calls"] = sum(_charged(r) for r in rb["rounds"])
        _save(ctx, d)
        record.journal(ctx.flow, "Rebuttal round %d on %s: no expert answered; original cards kept."
                       % (number, ", ".join(_qid(i) for i in rnd["split"])))
        return

    merged = _merged_cards(rnd, split_qs)

    out = rnd.get("panel_out")
    if not isinstance(out, dict):
        prompt = prompts.render("plan_synthesis_panel", panel=_dumps(merged),
                                directions=voice.directions_text(ctx.flow))
        prev_session = d.get("session")
        result = heal.call(ctx, _spec(ctx, "plan_synthesis", prompt, "synthesis-panel", resume=prev_session))
        rnd["turns"] += result.num_turns
        rnd["cost_usd"] += result.cost_usd
        if result.ok:  # a failed resume keeps the session it started from, so a retry resumes the same state
            d["session"] = result.session_id or prev_session
        if result.ok and isinstance(result.output, dict):
            rnd["panel_out"] = result.output  # saved before any post-processing, so re-entry does not repeat the call
        _save(ctx, d)
        out = _output(result, "synthesis panel")

    by_panel = {str(q.get("id")): q for q in out.get("questions") or [] if isinstance(q, dict)}
    moved: List[str] = []
    for m in merged:
        qid = str(m.get("id"))
        card = _take_model_fields(ctx, m, by_panel[qid]) if qid in by_panel else dict(m)
        missing = questions.card_missing(questions.build_card(ctx, "plan", card))
        if missing:
            # The post-round card is stored as it is: the repair call in _settle completes it, and re-entry
            # keeps the post-round views instead of repeating the round.
            record.journal(ctx.flow, "Rebuttal round %d: question %s's post-round card lacks %s; it goes to repair."
                           % (number, _qid(qid), ", ".join(missing)))
        _store_final(rb, m, card)
        for v in m["expert_views"]:
            if v.get("stance") == "moved" and str(v.get("expert")) not in moved:
                moved.append(str(v.get("expert")))
    rnd["moved"] = moved
    rnd["complete"] = True
    rb["calls"] = sum(_charged(r) for r in rb["rounds"])
    _save(ctx, d)

    skipped = sum(1 for r in rnd["failed"].values() if _is_skip(r))
    record.journal(ctx.flow, "Rebuttal round %d: %d split, %d unanimous, %d unchecked; %d call(s) made, %d not answered, "
                   "%d skipped, %d turns, $%.4f; moved: %s."
                   % (number, len(rnd["split"]), len(rnd.get("unanimous") or []), len(rnd.get("unchecked") or []),
                      _charged(rnd), len(rnd["failed"]) - skipped, skipped, rnd["turns"],
                      rnd["cost_usd"], ", ".join(moved) or "nobody"))


def _migrate_legacy(ctx: Ctx, d: Dict[str, Any], rb: Dict[str, Any], qs: List[Dict[str, Any]]) -> None:
    """
    Bring a save from before fingerprints up to the current shape. The old `seen` list becomes fingerprints of the
    current questions (so those questions count as already deliberated and open no new round). Old `final` entries
    were bare cards; each becomes {fp, q} for the matching current question. Only a bare legacy entry with no
    matching current question is dropped. An entry that already has `fp` and `q` is kept as it is, even when its
    question is not in `qs`. The count of dropped entries is journalled.
    """
    by_id = {str(q.get("id")): q for q in qs}
    old = rb.get("seen")
    legacy_seen = [str(i) for i in (list(old) if isinstance(old, (list, dict)) else [])]  # a dict's ids are its keys
    rb["seen"] = {i: _fingerprint(by_id[i]) for i in legacy_seen if i in by_id}
    kept_seen = len(rb["seen"])
    final: Dict[str, Any] = {}
    dropped = 0
    for qid, entry in (rb.get("final") or {}).items():
        if isinstance(entry, dict) and "fp" in entry and "q" in entry:
            final[str(qid)] = entry
        elif str(qid) in by_id and isinstance(entry, dict):
            final[str(qid)] = {"fp": _fingerprint(by_id[str(qid)]), "q": entry}
        else:
            dropped += 1
    rb["final"] = final
    _save(ctx, d)
    record.journal(ctx.flow, "Migrated an older plan's rebuttal record: %d question(s) carried over; %d legacy "
                   "entr%s dropped (bare entries with no matching question)."
                   % (kept_seen, dropped, "y" if dropped == 1 else "ies"))


def _stance_saved(st: Dict[str, Any], q: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """The saved stance views for q, only when its text and options still match what was saved."""
    entry = (st.get("final") or {}).get(str(q.get("id")))
    if isinstance(entry, dict) and entry.get("fp") == _stance_fingerprint(q) and isinstance(entry.get("views"), list):
        return [v for v in entry["views"] if isinstance(v, dict)]
    return None


def _stance_pass(ctx: Ctx, d: Dict[str, Any], qs: List[Dict[str, Any]], inp: Dict[str, str],
                 seen: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """
    The stance pass for this batch (only called with `questions.panel_stances` on). Finishes any incomplete stance
    round first, then opens one round over the fresh questions that still have no saved stances (a resumed round may
    not cover every question of this batch), and runs it. Returns the saved stance views by question id, for every
    question in `qs` that has an entry matching its text and options.
    """
    st = d.get("stances")
    pending = next((r for r in st["rounds"] if not r.get("complete")), None) if isinstance(st, dict) else None
    if pending is not None:
        _run_round(ctx, d, pending, qs, inp, "stances")
        st = d.get("stances")
    # A question is asked for stances when it is fresh this batch, or when it already had stances saved that a
    # changed consequence made stale (its rebuttal fingerprint ignores consequence, so `seen` alone would skip it).
    wanted = [q for q in qs if (st is None or _stance_saved(st, q) is None)
              and (seen.get(str(q.get("id"))) != _fingerprint(q)
                   or (isinstance(st, dict) and str(q.get("id")) in (st.get("final") or {})))]
    restale = [str(q.get("id")) for q in wanted if seen.get(str(q.get("id"))) == _fingerprint(q)]
    if restale:
        record.journal(ctx.flow, "Plan: the stances for %s went stale because an option's consequence changed, so "
                                 "the panel is asked for stances again." % ", ".join(restale))
    if wanted:
        st = d.setdefault("stances", {"rounds": [], "final": {}})
        fresh = {"mode": "stances", "questions": [str(q.get("id")) for q in wanted], "answers": {},
                 "failed": {}, "sent": [], "attempts": {}, "turns": 0, "cost_usd": 0.0, "complete": False}
        st["rounds"].append(fresh)
        _save(ctx, d)
        _run_round(ctx, d, fresh, qs, inp, "stances")
    out: Dict[str, List[Dict[str, Any]]] = {}
    st = d.get("stances")
    if isinstance(st, dict):
        for q in qs:
            views = _stance_saved(st, q)
            if views is not None:
                out[str(q.get("id"))] = views
    return out


def _party_ids(q: Dict[str, Any]) -> Set[str]:
    """The options the live stance views favour, plus the recommendation (a party in split detection)."""
    # Synthesis always sets `recommended` (card_missing rejects a card without one), so the `if rec` guard below
    # only protects a malformed question; it is not a path a valid batch takes.
    ids = {str(v.get("favours") or "") for v in questions.live_views(q)}
    rec = str(q.get("recommended") or "")
    if rec:
        ids.add(rec)
    return ids


def _deliberate(ctx: Ctx, d: Dict[str, Any], qs: List[Dict[str, Any]], inp: Dict[str, str]) -> List[Dict[str, Any]]:
    """
    Run the rebuttal round for this synthesis batch's split questions (at most once per question id and content),
    and return the questions to resolve: any question that went through a round is replaced by its saved post-round
    version. With no split and no pending round, this returns qs unchanged and makes no calls.
    """
    rb = d.setdefault("rebuttal", {})
    rb.setdefault("calls", 0)
    seen = rb.get("seen")
    # An older save kept a list of ids, or ids with no fingerprint (None), so the ids were never fingerprinted.
    if isinstance(seen, list) or (isinstance(seen, dict) and any(v is None for v in seen.values())):
        _migrate_legacy(ctx, d, rb, qs)
    rb.setdefault("seen", {})
    rb.setdefault("final", {})
    rb.setdefault("rounds", [])
    if _normalise_rounds(rb):  # a save from before absence codes: its free-text reasons become codes
        _save(ctx, d)
    stance_on = bool(ctx.cfg.questions_panel_stances)
    stance_by_id: Dict[str, List[Dict[str, Any]]] = {}
    if stance_on:
        # Before any classification, and before `seen` is written, so a crash replays nothing already paid for.
        stance_by_id = _stance_pass(ctx, d, qs, inp, rb["seen"])
        for qid in [i for i, views in stance_by_id.items() if not questions.live_views({"expert_views": views})]:
            # No expert gave a usable stance: the question keeps the synthesis's own views and is classified as with
            # the flag off, instead of reaching the human with an all-absent panel.
            del stance_by_id[qid]
            fell_back = d["stances"].setdefault("fallback", [])
            if qid not in fell_back:
                fell_back.append(qid)
                _save(ctx, d)
                record.journal(ctx.flow, "Stance pass fell back on %s: no expert gave a usable stance, so the "
                                         "synthesis's own expert views are kept for it." % _qid(qid))
        qs = [dict(q, expert_views=stance_by_id[str(q.get("id"))]) if str(q.get("id")) in stance_by_id else q
              for q in qs]
    pending = next((r for r in rb["rounds"] if not r.get("complete")), None)
    if pending is None:
        # Not fresh only when this id was seen with the same text and options; changed content is a new question.
        fresh = [q for q in qs if rb["seen"].get(str(q.get("id"))) != _fingerprint(q)]
        split: List[str] = []
        unanimous: List[str] = []
        unchecked: List[str] = []
        for q in fresh:
            qid = str(q.get("id"))
            if qid in stance_by_id:
                # The recommendation is one more party; a view with no stance is never a party. Agreement settles
                # nothing by itself here; questions.resolve applies the consensus rule (decision 63), so unanimous
                # and unchecked questions still go to it.
                is_split = bool(questions.live_views(q)) and len(_party_ids(q)) >= 2
                checked = bool(questions.live_views(q))
            else:
                is_split = split_question(q)
                checked = len(_view_names(q)) >= 2
            (split if is_split else unanimous if checked else unchecked).append(qid)
        for q in fresh:
            rb["seen"][str(q.get("id"))] = _fingerprint(q)
        if split:
            pending = {"split": split, "unanimous": unanimous, "unchecked": unchecked, "answers": {}, "failed": {},
                       "sent": [], "turns": 0, "cost_usd": 0.0, "moved": [], "complete": False}
            rb["rounds"].append(pending)
        _save(ctx, d)
    if pending is not None:
        # A stance question goes to the rebuttal round with only its live views; the driver's stance views are
        # re-attached below.
        round_qs = [dict(q, expert_views=questions.live_views(q)) if str(q.get("id")) in stance_by_id else q
                    for q in qs]
        _run_round(ctx, d, pending, round_qs, inp)
    out: List[Dict[str, Any]] = []
    for q in qs:
        saved = _saved_for(rb, q)
        if saved is not None:
            if str(q.get("id")) in stance_by_id:
                dropped: List[str] = []
                saved = questions.reattach_stance_views(saved, stance_by_id[str(q.get("id"))], dropped)
                if dropped:
                    record.journal(ctx.flow, "Question %s: stance views re-attached after the rebuttal round; dropped "
                                             "%s." % (_qid(q.get("id")), _short("; ".join(dropped))))
            out.append(saved)  # a post-round card, with panel set by the driver
        else:
            card = dict(q)
            card.pop("panel", None)  # the driver owns `panel`; a model's value is not trusted
            out.append(card)
    return out


# -- beyond the ticket, what was decided, and the confirm stop -------------------------------------

def _names(value: Any) -> str:
    return ", ".join(str(n) for n in value or [] if str(n).strip())


def _expert_questions(d: Dict[str, Any]) -> List[Tuple[str, str, str]]:
    """(expert, question id, question text) for every question an expert raised."""
    out: List[Tuple[str, str, str]] = []
    for name in d.get("chosen") or []:
        for q in ((d.get("advice") or {}).get(name) or {}).get("questions") or []:
            if isinstance(q, dict) and q.get("question"):
                out.append((name, str(q.get("id") or ""), str(q["question"])))
    return out


def _plan_now(d: Dict[str, Any]) -> Dict[str, Any]:
    plan = (d.get("syn") or {}).get("plan")
    return plan if isinstance(plan, dict) else {}


def _unaccounted(d: Dict[str, Any]) -> List[Tuple[str, str, str]]:
    """Expert questions the synthesis neither asked nor listed as settled. Found by id, then by exact text."""
    settled = [x for x in _plan_now(d).get("settled") or [] if isinstance(x, dict)]
    ids = set(str(i) for i in d.get("covered") or []) | set(str(i) for i in (d.get("asked") or {}))
    ids |= {str(i) for x in settled for i in x.get("ids") or []}
    texts = {str(x.get("question") or "").strip() for x in settled} | {str(t).strip() for t in (d.get("asked") or {}).values()}
    return [(who, qid, text) for who, qid, text in _expert_questions(d)
            if qid not in ids and text.strip() not in texts]


def _decided_lines(d: Dict[str, Any]) -> List[str]:
    """What was decided without the human: by the synthesis, by a principle or a checked fact, or as a sibling fix."""
    lines: List[str] = []
    for x in _plan_now(d).get("settled") or []:
        if not isinstance(x, dict) or not x.get("question"):
            continue
        who = _names(x.get("raised_by"))
        line = "- %s Decided: %s (%s%s)%s" % (
            x["question"], x.get("chosen") or "?", x.get("basis") or "?",
            ": %s" % x["evidence"] if x.get("evidence") else "", " Raised by %s." % who if who else "")
        if str(x.get("disagreement") or "").strip():
            line += " The experts disagreed: %s" % x["disagreement"]
        lines.append(line)
    for bid, b in (d.get("beyond") or {}).items():
        if b.get("same_bug_sibling"):
            lines.append("- The same bug in a sibling%s is fixed in this change: %s%s" % (
                " (%s)" % b["where"] if b.get("where") else "", b.get("finding") or "",
                " Raised by %s." % _names(b.get("raised_by")) if _names(b.get("raised_by")) else ""))
    for q in d.get("qa") or []:
        if q.get("by") != "human" and q.get("id") != CONFIRM_ID:
            line = "- %s Decided: %s (by %s%s)" % (q.get("question"), q.get("answer"), q.get("by"),
                                                      "; " + q["reason"] if q.get("reason") else "")
            # For consensus answers, add the overrule hint
            if q.get("source") == "consensus":
                line += " To overrule it, use `overrule <issue> <qid> ...` at the merge gate (it lists the exact command)."
            lines.append(line)
    return lines


def _worth_lines(d: Dict[str, Any]) -> List[str]:
    """What the human may want to look at: the synthesis's list, then what the driver itself can see was skipped."""
    lines: List[str] = []
    for x in _plan_now(d).get("worth_a_look") or []:
        if isinstance(x, dict) and x.get("item"):
            who = _names(x.get("raised_by"))
            lines.append("- %s%s%s" % (x["item"], " %s" % x["why"] if x.get("why") else "",
                                       " (raised by %s)" % who if who else ""))
    for e in d.get("home_warnings") or []:
        lines.append("- Spec test home kept after one revision, though still off: %s." % e)
    for lens, reason in d.get("north_star_blind") or []:
        lines.append("- North Star Nick's %s scout was blind (%s): Nick judged this plan without that source." % (lens, reason))
    known =[str(i) for i in d.get("principle_ids") or []]
    for x in _plan_now(d).get("settled") or []:
        if isinstance(x, dict) and x.get("basis") == "principle" and "principle_ids" in d \
                and not any(i and i in str(x.get("evidence") or "") for i in known):
            lines.append("- \"%s\" was decided as \"%s\" on the strength of a principle, but it names no principle "
                         "in your principles file. Check it." % (x.get("question"), x.get("chosen") or "?"))
    for who, qid, text in _unaccounted(d):
        lines.append("- %s asked \"%s\" (%s), and the plan does not say what was done with it." % (who, text, qid or "no id"))
    asked = set(d.get("beyond_asked") or [])
    for bid, b in (d.get("beyond") or {}).items():
        if bid not in asked and bid not in (d.get("beyond_out") or {}) and not b.get("same_bug_sibling"):
            lines.append("- Found beyond the ticket and not yet put to you: %s" % (b.get("finding") or bid))
    return lines


def _seating_lines(d: Dict[str, Any]) -> List[str]:
    seating = d.get("seating") or {}
    # `impact` is the key a flow saved before the rename; read it so a resumed flow keeps its record.
    stakes = seating.get("stakes") or seating.get("impact") or {}
    lines: List[str] = []
    if stakes.get("summary"):
        lines.append("Stakes (%s): %s" % (stakes.get("level") or "not rated", stakes["summary"]))
        for label, key in (("If it is wrong", "what_breaks"), ("Who would notice", "who_sees"),
                           ("Undoing it", "reversibility")):
            if stakes.get(key):
                lines.append("%s: %s" % (label, stakes[key]))
    by = {"selector": "chosen for this ticket", "driver": "seated by rule"}
    for seat in seating.get("seats") or []:
        lines.append("- %s (%s): %s" % (seat.get("name"), by.get(str(seat.get("by")), str(seat.get("by"))), seat.get("why")))
    return lines


def _preface(d: Dict[str, Any]) -> str:
    """What the human reads above the cards: who advised and why, what was decided without them, what to look at."""
    parts: List[str] = []
    for title, lines in (("Who advised, and why", _seating_lines(d)),
                         ("Decided without you", _decided_lines(d)),
                         ("Worth a look", _worth_lines(d))):
        parts.append("## %s\n\n%s" % (title, "\n".join(lines) if lines else "- Nothing."))
    return "\n\n".join(parts)


def _confirm_question(d: Dict[str, Any]) -> Dict[str, Any]:
    """The one card a plan with no questions still shows: should the work start?"""
    plan = _plan_now(d)
    units = "; ".join("%s (%s)" % (u.get("title"), ", ".join(str(f) for f in u.get("files") or []))
                      for u in plan.get("units") or [] if isinstance(u, dict))
    non_goals = "; ".join(str(n) for n in plan.get("non_goals") or []) or "none"
    audit = (d.get("audit") or {}).get("verdict", "not run")
    context_lines = [
        "Goal: %s" % (plan.get("goal") or ""),
        "Work: %s" % (units or "(no units)"),
        "Left out on purpose: %s" % non_goals,
        "What the panel decided without you, and what is worth a look, is listed above this card.",
    ]
    return {
        "id": CONFIRM_ID,
        "question": "The plan is written and nothing in it needed your answer. Should the work start?",
        "context": "\n".join(context_lines),
        "options": [
            {"id": "continue", "label": "Continue",
             "consequence": "The driver writes the tests and starts the implementation from this plan as it stands."},
            {"id": "revise", "label": "Change something first",
             "consequence": "Say what to change in your own words. The plan is revised with them and shown to you "
                            "again before any work starts."},
        ],
        "recommended": "continue", "kind": "behaviour", "reversible": True,
        "expert_views": [{"expert": "The planning panel", "favours": "continue",
                          "why": "%s advised and none raised a question that needed you; the auditor's verdict was %s."
                                 % (_names(d.get("chosen")) or "The experts", audit)}],
        "outcome": "Work starts on the plan as written.",
        "themes": ["plan-confirm"], "must_ask": True,
    }


# -- audit ------------------------------------------------------------------------------------

def _run_audit(ctx: Ctx, d: Dict[str, Any], inp: Dict[str, str]) -> None:
    prompt = prompts.render(
        "plan_auditor", title=inp["title"], body=inp["body"], comments=inp["comments"],
        comments_tag=inp["comments_tag"], plan=_dumps(d["syn"]["plan"]),
        answers=_qa_text(d), raised=_raised_text(d), directions=inp["directions"], principles=inp["principles"])
    result = _call(ctx, _spec(ctx, "plan_auditor", prompt, "audit"))
    d["audit"] = _output(result, "plan audit")
    d["audit_session"] = result.session_id
    _save(ctx, d)


def _audit_items(audit: Dict[str, Any]) -> Tuple[List[str], List[Dict[str, Any]]]:
    """(plan gaps as text, questions to resolve). An unasked-question gap with no card goes back as a gap."""
    gaps = [g for g in audit.get("gaps") or [] if isinstance(g, dict)]
    # The auditor never gets a rebuttal round, and driver-owned fields are stripped here.
    qs = [questions.strip_driver_fields(q) for q in audit.get("questions") or [] if isinstance(q, dict)]
    texts = [str(g.get("text")) for g in gaps if g.get("kind") == "plan_gap"]
    if not qs:
        texts += ["Decision nobody made (ask it as a question): %s" % g.get("text")
                  for g in gaps if g.get("kind") == "unasked_question"]
    return texts, qs


def _revise(ctx: Ctx, d: Dict[str, Any], gaps: List[str], answers: Dict[str, Answer]) -> None:
    """The one trip back to synthesis for what the audit found."""
    d["audit_handled"] = True
    if answers:
        _note_answers(d, answers)
    answer_text = questions.answers_for_prompt(answers) if answers else NO_ANSWERS
    if gaps:
        _resume(ctx, d, "plan_synthesis_gaps", gaps="\n".join("- " + g for g in gaps), answers=answer_text)
    else:
        _resume(ctx, d, "plan_synthesis_answers", answers=answer_text)


# -- the record -------------------------------------------------------------------------------

def _render_plan(plan: Dict[str, Any]) -> List[Tuple[str, str]]:
    sections: List[Tuple[str, str]] = [("Goal", str(plan.get("goal") or ""))]
    sections.append(("Non-goals", "\n".join("- %s" % n for n in plan.get("non_goals") or []) or "(none)"))
    sections.append(("Acceptance criteria", "\n".join(
        "- %s: %s" % (c.get("id"), c.get("text")) for c in plan.get("acceptance_criteria") or [])))
    unit_lines: List[str] = []
    for u in plan.get("units") or []:
        unit_lines.append("### %s: %s" % (u.get("id"), u.get("title")))
        unit_lines.append("Files: %s" % ", ".join("`%s`" % f for f in u.get("files") or []))
        unit_lines.append("Satisfies: %s" % ", ".join(u.get("acceptance") or []))
        if u.get("after"):
            unit_lines.append("After: %s" % ", ".join(u["after"]))
        unit_lines.extend("%d. %s" % (n, s) for n, s in enumerate(u.get("steps") or [], 1))
        unit_lines.append("")
    sections.append(("Units", "\n".join(unit_lines).rstrip()))
    if plan.get("interfaces"):
        sections.append(("Interfaces", "\n".join(
            "- `%s`%s" % (i.get("signature"), " (%s)" % i["file"] if i.get("file") else "")
            for i in plan["interfaces"])))
    spec = plan.get("test_spec") or []
    sections.append(("Test spec", "\n".join("- %s: %s (%s, home %s)" % (t.get("id"), t.get("behaviour"), t.get("test_file"),
                                                                       t.get("home") or "unknown")
                                            for t in spec)
                     or "Untestable: %s" % plan.get("untestable_reason")))
    if plan.get("existing_test_edits"):
        sections.append(("Existing tests expected to change", "\n".join(
            "- `%s`: %s" % (e.get("file"), e.get("why")) for e in plan["existing_test_edits"])))
    return sections


def _rebuttal_text(rb: Dict[str, Any]) -> str:
    rounds = rb.get("rounds") or []
    if not rounds:
        return "No question was split; no rebuttal calls."
    lines: List[str] = []
    for n, r in enumerate(rounds, 1):
        failed = r.get("failed") or {}
        skipped = sum(1 for why in failed.values() if _is_skip(why))
        made = _charged(r)
        lines.append("Round %d: split %s; unanimous %s; unchecked (fewer than two views) %s." % (
            n, ", ".join(r.get("split") or []) or "none", ", ".join(r.get("unanimous") or []) or "none",
            ", ".join(r.get("unchecked") or []) or "none"))
        lines.append("- calls made: %d; skipped: %d; not answering: %d" % (made, skipped, len(failed) - skipped))
        lines.extend("  - %s: %s" % (name, absent_text(why)) for name, why in failed.items())
        lines.append("- turns: %d; cost_usd: %.4f; moved: %s" % (
            r.get("turns") or 0, float(r.get("cost_usd") or 0.0), ", ".join(r.get("moved") or []) or "nobody"))
    lines.append("Total rebuttal calls: %d of %d allowed; each call is capped at %d turns (plan_rebuttal)."
                 % (rb.get("calls") or 0, MAX_REBUTTAL_CALLS, config.LIMITS["plan_rebuttal"][0]))
    return "\n".join(lines)


def _stances_text(d: Dict[str, Any]) -> str:
    """The "Stance pass" report section: what each stance round asked, who did not answer, and what it cost."""
    st = d.get("stances") or {}
    lines: List[str] = []
    for n, r in enumerate(st.get("rounds") or [], 1):
        failed = r.get("failed") or {}
        skipped = sum(1 for why in failed.values() if _is_skip(why))
        flags = sum(1 for out in (r.get("answers") or {}).values() for s in out.get("stances") or []
                    if isinstance(s, dict) and isinstance(s.get("needs_human"), dict)
                    and str(s["needs_human"].get("reason") or "").strip())
        lines.append("Round %d: questions %s." % (n, ", ".join(r.get("questions") or []) or "none"))
        lines.append("- calls made: %d; skipped: %d; not answering: %d" % (_charged(r), skipped, len(failed) - skipped))
        lines.extend("  - %s: %s" % (name, absent_text(why)) for name, why in failed.items())
        lines.append("- turns: %d; cost_usd: %.4f; asks for a human decision: %d" % (
            r.get("turns") or 0, float(r.get("cost_usd") or 0.0), flags))
    fell_back = [str(i) for i in st.get("fallback") or []]
    if fell_back:
        lines.append("Fell back to the synthesis's views (no expert gave a usable stance): %s." % ", ".join(fell_back))
    lines.append("Each batch makes one stance call per seated expert and Carl (the roster is the bound); stance calls "
                 "are not counted against the %d rebuttal calls allowed." % MAX_REBUTTAL_CALLS)
    return "\n".join(lines)


def _finish(ctx: Ctx, d: Dict[str, Any]) -> StageResult:
    plan = d["syn"]["plan"]
    audit = d.get("audit") or {}
    d.update(phase="done", plan=plan)
    _save(ctx, d)
    north_star.stamp_plan(ctx)
    sections = _render_plan(plan)
    sections.append(("What is at stake, and who advised", "\n".join(_seating_lines(d)) or "(not recorded)"))
    sections.append(("Decisions made for you", "\n".join(_decided_lines(d)) or "- Nothing was decided without you."))
    sections.append(("Worth a look", "\n".join(_worth_lines(d)) or "- Nothing."))
    beyond_lines = ["- %s -> %s" % (b.get("finding") or bid, plan_beyond.outcome_text(d, bid))
                    for bid, b in (d.get("beyond") or {}).items() if not b.get("same_bug_sibling")]
    sections.append(("Found beyond the ticket", "\n".join(beyond_lines) or "- Nothing wider than the ticket was found."))
    sections.append(("Advised by", "\n".join(
        "- %s: %s" % (n, "; ".join(d["advice"][n].get("advice") or [])) for n in d["chosen"])))
    sections.append(("Rebuttal rounds", _rebuttal_text(d.get("rebuttal") or {})))
    if "stances" in d:
        sections.append(("Stance pass", _stances_text(d)))

    comments_block = d.get("comments_block")
    if comments_block:
        shown_count = comments_block.get("shown", 0)
        trusted_count = comments_block.get("trusted", 0)
        hidden = comments_block.get("hidden") or {}
        comments_lines = ["Shown to the planners: %d (%d from project members)." % (shown_count, trusted_count)]
        if any(hidden.get(k, 0) for k in ["superseded", "older_plans", "capped_members", "capped_others"]):
            comments_lines.append("Not shown: %d before a superseded plan, %d older plans, %d older member comments, %d older other comments."
                                  % (hidden.get("superseded", 0), hidden.get("older_plans", 0),
                                     hidden.get("capped_members", 0), hidden.get("capped_others", 0)))
        comments_lines.append("Read at: %s." % comments_block.get("read_at", "unknown"))
        comments_lines.append("Comments added after that time do not reach this flow; to tell the flow something, use `say <issue> TEXT`.")
        sections.append(("Comments", "\n".join(comments_lines)))
    else:
        sections.append(("Comments", "Comments were not read."))

    gaps = [g for g in audit.get("gaps") or [] if isinstance(g, dict)]
    audit_text = "Verdict: %s\n%s" % (
        audit.get("verdict", "not run"),
        "\n".join("- (%s) %s" % (g.get("kind"), g.get("text")) for g in gaps))
    if gaps:
        audit_text += "\nSent back to synthesis once."
    sections.append(("Audit", audit_text.rstrip()))
    sections.append(("Questions and how each was answered", _qa_text(d)))
    record.write_step_record(ctx.flow, "plan", sections)
    comment_count = comments_block.get("shown", 0) if comments_block else 0
    record.journal(ctx.flow, "Plan written: %d unit(s), advised by %s; %d comment(s) read; audit %s."
                   % (len(plan.get("units") or []), ", ".join(d["chosen"]), comment_count, audit.get("verdict", "not run")))
    return StageResult("done", {})


# -- repeated and capped questions (#1217) -----------------------------------------------------

def _drop_answered(ctx: Ctx, d: Dict[str, Any], qs: List[Dict[str, Any]],
                   extra: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
    """
    Take out of the synthesis's questions every one already answered (the same id and the same question text,
    see _is_repeat): it is never asked again and never counts as a question round. An answered id asking
    something else stays in, and is asked as a new question. Returns (the questions still to ask, what happened):

    - "" when nothing was repeated, or the repeats were set aside beside new questions (their answers then go
      with the next resume of the synthesis);
    - "resumed" when only repeats were asked: the synthesis was resumed with their earlier answers, once per id;
    - "kept" when the synthesis repeated answered questions it had already been re-sent, and wrote a plan beside
      them: that plan is taken as done.

    A synthesis that repeats an already re-sent question and writes no plan stops; a plain resume re-sends the
    answers once more (_clear_stop).
    """
    answered = _answered(d)
    repeat_qs = [q for q in qs if _is_repeat(d, q, answered)]
    if not repeat_qs:
        return qs, ""
    repeats = [str(q.get("id")) for q in repeat_qs]
    rest = [q for q in qs if not _is_repeat(d, q, answered)]
    # Keys re-sent by a call that returned, and keys queued with answers no call has carried yet.
    sent: List[str] = list(d.get("reused_sent") or []) + list(d.get("reused_pending") or [])
    fresh = [k for k in (_repeat_key(q) for q in repeat_qs) if k not in sent]
    record.journal(ctx.flow, "Plan: the synthesis asked again what was already answered (%s); the earlier answer "
                             "is used and the question is not asked again." % ", ".join(repeats))
    if rest or extra:
        # New questions are asked as usual; the earlier answers go with the resume that follows them.
        # They count as re-sent only once the resume carrying them returns (see _resume).
        _queue_unsent(d, _reused_text(repeats, answered))
        d["reused_pending"] = list(d.get("reused_pending") or []) + fresh
        d["syn"] = dict(d["syn"], questions=rest)
        _save(ctx, d)
        return rest, ""
    syn = d["syn"]
    if fresh:
        # Queued in memory only, not saved: if the call fails, a restart reads the same repeats and sends them again.
        _queue_unsent(d, _reused_text(repeats, answered))
        d["reused_pending"] = list(d.get("reused_pending") or []) + fresh
        _resume(ctx, d, "plan_synthesis_answers", answers=NO_ANSWERS)
        return [], "resumed"
    if isinstance(syn.get("plan"), dict):
        d["syn"] = {"status": "done", "plan": syn["plan"], "questions": []}
        _save(ctx, d)
        record.journal(ctx.flow, "Plan: the synthesis was given those answers again and still asked; the plan it "
                                 "wrote beside the questions is used.")
        return [], "kept"
    d["stopped_on"] = STOP_REPEAT
    _save(ctx, d)
    raise FlowStop("runner", "the plan synthesis keeps asking questions that are already answered (%s), and wrote "
                   "no plan. A plain resume sends it the earlier answers once more; to steer the plan, say what "
                   "you want and then resume" % ", ".join(repeats),
                   tried=["sent the earlier answers back to the synthesis once"])


def _clear_stop(ctx: Ctx, d: Dict[str, Any]) -> None:
    """
    A resume after a plan stop that the stored synthesis output would only repeat moves it on, so a plain
    resume never fails the same way again (#1217): after the question-round cap, one more round is allowed;
    after a synthesis kept repeating answered questions, their answers are sent once more.
    """
    kind = d.pop("stopped_on", None)
    if kind is None:
        return
    if kind == STOP_ROUNDS:
        d["extra_rounds"] = int(d.get("extra_rounds") or 0) + 1
        record.journal(ctx.flow, "Plan: resumed after the question-round cap; the synthesis's questions are asked "
                                 "as one more round.")
    elif kind == STOP_REPEAT:
        d["reused_sent"] = []
        d.pop("reused_pending", None)
        record.journal(ctx.flow, "Plan: resumed after the synthesis kept asking answered questions; their answers "
                                 "are sent to it once more.")
    _save(ctx, d)


# -- the stage --------------------------------------------------------------------------------

def run(ctx: Ctx) -> StageResult:
    """Plan the ticket. Safe to re-enter at any point. The rebuttal round's bounds are in the module docstring;
    an oversized plan's split offer is in steps/plan_split_step.py."""
    d = dict(ctx.flow.data("plan"))
    if d.get("phase") == "done":
        return StageResult("done", {})
    saved_rb = d.get("rebuttal")
    if isinstance(saved_rb, dict) and _normalise_rounds(saved_rb):  # a save from before absence codes, read on load
        _save(ctx, d)
    block_is_new = "comments_block" not in d
    inp = _inputs(ctx, d)
    if block_is_new:
        _save(ctx, d)

    _seed_inherited(ctx, d)
    if d.get("waiting") == "inherit_edit":
        batch = questions.open_batch(ctx.flow)
        if batch is not None and any(c.get("status") == "open" for c in batch.get("cards") or []):
            return StageResult("needs_human")
        # The card was answered while the flow was parked: apply the choice before any expert runs.
        d["waiting"] = None
        _inherit_choice(ctx, d, questions.take_answers(ctx, "plan"))
    own_directions = inp["directions"]
    inp = dict(inp, directions=_with_inherited(own_directions, d))

    if "chosen" not in d:
        d["chosen"], d["seating"] = _choose(ctx, d, inp)
        d["phase"] = "experts"
        _save(ctx, d)
    _run_experts(ctx, d, inp)
    if "syn" not in d:
        _run_carl(ctx, d, inp)
        d["phase"] = "synthesis"
        _first_synthesis(ctx, d, inp)
    d.setdefault("q_rounds", 0)
    _clear_stop(ctx, d)

    took_answers = False
    while True:
        waiting = d.get("waiting")
        if waiting:
            batch = questions.open_batch(ctx.flow)
            if batch is not None and any(c.get("status") == "open" for c in batch.get("cards") or []):
                return StageResult("needs_human")
            if questions.put_back_typed(ctx, "plan", lambda qid: _is_gate(d, str(waiting), qid)):
                return StageResult("needs_human")
            answers = questions.take_answers(ctx, "plan")
            d["waiting"] = None
            took_answers = True
            if waiting == "audit":
                _revise(ctx, d, _audit_items(d["audit"])[0], answers)
            elif waiting == "confirm":
                _note_answers(d, answers)
                a = answers.get(CONFIRM_ID)
                in_group = bool(getattr(a, 'in_group', False)) if a is not None else False
                words = ((a.reason.strip() if not in_group else "")
                         or (a.text.strip() if not a.option_id else "")) if a is not None else ""
                # Words the human gave since the plan was written (a direction, or a reason beside the answer)
                # mean the plan must hear them before any work starts.
                spoke = len(ctx.flow.get("directions") or []) != d.get("directions_seen")
                if a is not None and a.option_id == "continue" and not words and not spoke:
                    d["confirmed"] = True
                    _save(ctx, d)
                elif words or spoke:
                    d["confirm_revisions"] = int(d.get("confirm_revisions") or 0) + 1
                    d["q_rounds"] = 0  # Reset question rounds on revisions, so stale verdicts don't carry over.
                    d["extra_rounds"] = 0  # A round granted past the cap belonged to the plan before this revision.
                    d["validation_sent"] = False
                    record.journal(ctx.flow, "Plan: you asked for a change before the work starts; the plan is revised "
                                             "with your words and shown to you again.")
                    _resume(ctx, d, "plan_synthesis_answers", answers=questions.answers_for_prompt(answers))
                else:
                    # "Change something first" with no words: there is nothing to revise with, so the card is shown again.
                    d["confirm_revisions"] = int(d.get("confirm_revisions") or 0) + 1
                    d["q_rounds"] = 0  # Reset question rounds on revisions.
                    d["extra_rounds"] = 0
                    hint = "Tell us what should change, or choose \"Continue\" to proceed."
                    record.journal(ctx.flow, "Plan: you chose to change something but said nothing to change. %s The "
                                             "confirm question is asked again: %s" % (hint, hint))
                    _save(ctx, d)
            elif waiting == "split":
                if plan_split_step.take_answer(ctx, d, answers, lambda dd: _save(ctx, dd)):
                    _note_answers(d, answers)
                    d["validation_sent"] = False  # the plan is new, and an oversized one is offered a split again
                    d.pop("confirmed", None)
                    _resume(ctx, d, "plan_synthesis_answers", answers=questions.answers_for_prompt(answers))
            elif waiting == "split_ready":
                plan_split_step.take_ready_answers(ctx, d, answers, lambda dd: _save(ctx, dd))
            elif waiting == "inherit_edit":
                _inherit_choice(ctx, d, answers)
            else:
                _note_answers(d, answers)
                plan_beyond.apply_answers(ctx, d, answers, lambda dd: _save(ctx, dd))
                # The beyond-the-ticket cards in this batch are answered; mark them so they are not asked again
                # and a re-listed finding is recognised by its id (see _take).
                asked_now = list(d.get("beyond_asked") or [])
                for q in d.get("batch_extra") or []:
                    qid = str(q.get("id") or "")
                    if qid.startswith("beyond-") and qid[len("beyond-"):] not in asked_now:
                        asked_now.append(qid[len("beyond-"):])
                d["beyond_asked"] = asked_now
                kept = _keep_draft(ctx, d, answers)
                d["batch_extra"] = []
                if not kept:
                    _resume(ctx, d, "plan_synthesis_answers", answers=questions.answers_for_prompt(answers))
            continue

        # The guard in _seed_inherited skipped it while a card was pending; with those answers handled, look again.
        if took_answers:
            took_answers = False
            _seed_inherited(ctx, d)
            if d.get("waiting"):
                continue
        if d.get("inherited_late"):
            inp = dict(inp, directions=_with_inherited(own_directions, d))
            d.pop("confirmed", None)  # a confirmed plan that now changes is shown again
            _resume(ctx, d, "plan_synthesis_answers", answers=str(d.get("inherited_text") or ""))
            d.pop("inherited_late", None)
            _save(ctx, d)
            continue

        syn = d["syn"]
        qs = [q for q in syn.get("questions") or [] if isinstance(q, dict)]
        plan_beyond.auto_decide(ctx, d, lambda dd: _save(ctx, dd))  # file or leave without a card (#1066)
        extra = plan_beyond.pending(d, ctx.issue, tower_live(ctx.repo))
        qs, repeat_step = _drop_answered(ctx, d, qs, extra)
        if repeat_step:
            continue  # the synthesis output changed: read it again
        if syn.get("status") == "needs_answers" or qs or extra:
            if not qs and not extra:
                raise FlowStop("runner", "the plan synthesis asked for answers but gave no questions",
                               tried=["called the synthesis once"] + (["resumed it with answers"] if d["q_rounds"] else []))
            limit = MAX_QUESTION_ROUNDS + int(d.get("extra_rounds") or 0)
            if qs and d["q_rounds"] >= limit:
                d["stopped_on"] = STOP_ROUNDS
                _save(ctx, d)
                raise FlowStop("runner", "the plan synthesis still needs answers after %d question rounds. Still open: "
                               "%s. A plain resume asks its new questions anyway, as one more round; to steer the plan "
                               "first, say what you want and then resume" % (d["q_rounds"], work.named_questions(qs)),
                               tried=["answered %d batches of questions" % d["q_rounds"]], resumable=True)
            if qs:
                qs = _deliberate(ctx, d, qs, inp)
                d["q_rounds"] += 1
            d["phase"] = "questions"
            d["batch_extra"] = extra
            answers_now = _settle(ctx, d, qs + extra, "synthesis", "plan_synthesis", d.get("session"))
            if answers_now is None:
                return StageResult("needs_human")
            d["beyond_asked"] = list(d.get("beyond_asked") or []) + [str(q["id"])[len("beyond-"):] for q in extra]
            _note_answers(d, answers_now)
            kept = _keep_draft(ctx, d, answers_now)
            d["batch_extra"] = []
            if not kept:
                _resume(ctx, d, "plan_synthesis_answers", answers=questions.answers_for_prompt(answers_now))
            continue
        if not isinstance(syn.get("plan"), dict):
            raise FlowStop("runner", "the plan synthesis said it was done but returned no plan",
                           tried=["called the synthesis once"])

        if "audit" not in d:
            d["phase"] = "audit"
            _run_audit(ctx, d, inp)
        if not d.get("audit_handled"):
            gaps, aqs = _audit_items(d["audit"])
            if not gaps and not aqs:
                d["audit_handled"] = True
                _save(ctx, d)
            else:
                answers_now = {}
                if aqs:
                    got = _settle(ctx, d, aqs, "audit", "plan_auditor", d.get("audit_session"))
                    if got is None:
                        return StageResult("needs_human")
                    answers_now = got
                had_unasked_questions = any("Decision nobody made" in g for g in gaps)
                _revise(ctx, d, gaps, answers_now)
                if had_unasked_questions and d["syn"].get("status") != "needs_answers":
                    return StageResult("needs_human")
                continue

        errors = validate_plan(syn["plan"]) + entry_errors(syn["plan"], entries.tracked_files(ctx.worktree, "HEAD"))
        if errors:
            if d.get("validation_sent"):
                raise FlowStop("runner", "the plan is still invalid after one revision: %s" % "; ".join(errors),
                               tried=["sent the validation errors back to the synthesis once"])
            d["validation_sent"] = True
            d["phase"] = "validation"
            _resume(ctx, d, "plan_synthesis_gaps",
                    gaps="The plan failed the driver's mechanical validation:\n"
                         + "\n".join("- " + e for e in errors),
                    answers=NO_ANSWERS)
            continue
        bad_home = home_errors(syn["plan"])
        if bad_home and not d.get("home_sent"):
            d["home_sent"] = True
            d["phase"] = "validation"
            _resume(ctx, d, "plan_synthesis_gaps",
                    gaps="Some test_spec items name a bad `home` (the owner suite the test belongs in):\n"
                         + "\n".join("- " + e for e in bad_home),
                    answers=NO_ANSWERS)
            continue
        d["home_warnings"] = bad_home  # kept, not a stop: the later tidy stage needs only a usable home
        stop = plan_split_step.check(ctx, d, _settle, lambda dd: _save(ctx, dd))
        if stop is not None:
            return stop
        if (ctx.cfg.questions_confirm_plan and not d.get("confirmed")
                and (not d.get("human_cards") or d.get("confirm_revisions"))):
            d["phase"] = "confirm"
            if _settle(ctx, d, [_confirm_question(d)], "confirm", "plan_synthesis", d.get("session")) is None:
                return StageResult("needs_human")
        return _finish(ctx, d)
