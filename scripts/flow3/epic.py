"""
The epic layer (docs/v3/EPIC.md): a fleet run as one piece of work.

Four parts, all plain code except one small model call:

- the rulings ledger: every answer the human gives in a fleet, and every rule they state up front;
- the matcher: one model call that says whether a ruling already decides a new question;
- the sweep: after a new ruling, re-check the open cards of the fleet's other parked tickets;
- the board: one list of everything the fleet needs from the human, grouped by theme, with a
  `wait` that blocks until something new is on it.

Nothing here merges, edits a worktree, or answers a card from anything but a ruling.
"""

import fcntl
import json
import os
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from scripts.flow3 import fleet, inbox, prompts, questions, record, schemas
from scripts.flow3.context import Ctx
from scripts.flow3.state import FlowDir
from scripts.flow3.types import Answer, CallSpec, FlowStop
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock, read_json_object

DRIVER = inbox.DRIVER
# Kinds an earlier answer never settles: the human sees the card, with the earlier answer beside it.
NEVER_REUSED = ("risk", "purpose")
MODES = ("apply", "suggest", "off")
WAIT_POLL_SECS = 5.0
WAIT_TIMEOUT_SECS = 1800.0

BuildCtx = Callable[[FlowDir], Ctx]
Launch = Callable[[List[str], Path], int]
# What the matcher concluded for one question: an answer to apply, or a note for the card, or neither.
Verdict = Tuple[Optional[Answer], Optional[Dict[str, Any]]]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# -- which fleet -----------------------------------------------------------------------------

def fleet_of(repo: str, issue: int) -> Optional[Dict[str, Any]]:
    """The newest fleet in this repo that lists the issue, or None."""
    found: Optional[Dict[str, Any]] = None
    for doc in fleet.list_fleets(repo):
        if any(int(t.get("issue") or 0) == issue for t in doc.get("tickets") or [] if isinstance(t, dict)):
            if found is None or str(doc.get("created") or "") >= str(found.get("created") or ""):
                found = doc
    return found


def default_fleet(repo: Optional[str]) -> Optional[Dict[str, Any]]:
    """The newest fleet with unfinished tickets, else the newest fleet, else None."""
    docs = sorted(fleet.list_fleets(repo), key=lambda d: str(d.get("created") or ""), reverse=True)
    for doc in docs:
        if any(s != "done" for s in fleet.classify(doc).values()):
            return doc
    return docs[0] if docs else None


def epic_dir(repo: str, fleet_id: str) -> Path:
    path = fleet.fleets_dir(repo) / ("%s.epic" % fleet_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


# -- the rulings ledger ----------------------------------------------------------------------

def _rulings_path(repo: str, fleet_id: str) -> Path:
    return epic_dir(repo, fleet_id) / "rulings.jsonl"


def read_rulings(repo: str, fleet_id: str) -> List[Dict[str, Any]]:
    """Every ruling row, oldest first. A line that is not a JSON object is skipped."""
    try:
        text = _rulings_path(repo, fleet_id).read_text(encoding="utf-8")
    except OSError:
        return []
    rows: List[Dict[str, Any]] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def active_rulings(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rulings still in force: not replaced by a later row."""
    replaced = {str(r.get("supersedes")) for r in rows if r.get("supersedes")}
    return [r for r in rows if str(r.get("id")) not in replaced]


def add_ruling(repo: str, fleet_id: str, row: Dict[str, Any]) -> str:
    """Append one ruling under a lock and return its id (R1, R2, ...)."""
    path = _rulings_path(repo, fleet_id)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        count = len(read_rulings(repo, fleet_id))
        rid = "R%d" % (count + 1)
        full = dict(row)
        full.update(id=rid, ts=_now())
        os.write(fd, (json.dumps(full, sort_keys=True) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    return rid


def state_rule(doc: Dict[str, Any], text: str) -> str:
    """A rule the human states for the whole fleet (`fleet rule`, `fleet start --rule`)."""
    words = text.strip()
    if not words:
        raise fleet.FleetError("a rule needs some words")
    return add_ruling(str(doc["repo"]), str(doc["id"]), {
        "source": "stated", "flow": "", "issue": 0, "question_id": "", "kind": "", "themes": [],
        "question": "", "options": [], "answer": "", "answer_text": words, "reason": "", "supersedes": "",
    })


def _own_ruling(rows: List[Dict[str, Any]], flow_name: str, question_id: str) -> Optional[Dict[str, Any]]:
    for row in reversed(active_rulings(rows)):
        if row.get("flow") == flow_name and row.get("question_id") == question_id:
            return row
    return None


def note_answer(ctx: Ctx, card: Dict[str, Any], answer: Answer) -> Optional[str]:
    """Record a human answer as a ruling when the ticket is in a fleet. Returns the ruling id."""
    doc = fleet_of(ctx.repo, ctx.issue)
    if doc is None or answer.source != "human":
        return None
    repo, fid = str(doc["repo"]), str(doc["id"])
    old = _own_ruling(read_rulings(repo, fid), ctx.flow.name, answer.question_id)
    return add_ruling(repo, fid, {
        "source": "answer", "flow": ctx.flow.name, "issue": ctx.issue, "question_id": answer.question_id,
        "kind": str(card.get("kind") or ""), "themes": list(card.get("themes") or []),
        "question": str(card.get("decision") or ""),
        "options": [{"id": o.get("id"), "label": o.get("label")} for o in card.get("options") or []
                    if isinstance(o, dict)],
        "answer": answer.option_id, "answer_text": answer.text, "reason": answer.reason,
        "supersedes": str(old.get("id")) if old else "",
    })


def note_overrule(flow: FlowDir, question_id: str, option_id: str, reason: str) -> Optional[str]:
    """
    An overrule of an answer the human gave replaces that answer's ruling. An overrule of an answer
    the matcher applied changes that ticket only: the ruling it used was right for the ticket it
    came from, so it stays.
    """
    repo, issue = str(flow.get("repo") or ""), int(flow.get("issue") or 0)
    doc = fleet_of(repo, issue)
    if doc is None:
        return None
    fid = str(doc["id"])
    old = _own_ruling(read_rulings(repo, fid), flow.name, question_id)
    if old is None:
        return None
    label = next((str(o.get("label") or "") for o in old.get("options") or []
                  if isinstance(o, dict) and o.get("id") == option_id), "")
    row = dict(old)
    row.update(answer=option_id, answer_text=label or option_id, reason=reason, supersedes=str(old.get("id")))
    return add_ruling(repo, fid, row)


# -- the matcher -----------------------------------------------------------------------------

def _mode(ctx: Ctx) -> str:
    mode = str(getattr(ctx.cfg, "questions_epic_answers", "apply") or "apply")
    return mode if mode in MODES else "apply"


def _ruling_view(row: Dict[str, Any]) -> Dict[str, Any]:
    if row.get("source") == "stated":
        return {"id": row.get("id"), "stated_rule": row.get("answer_text")}
    return {"id": row.get("id"), "ticket": "#%s" % row.get("issue"), "kind": row.get("kind"),
            "question": row.get("question"), "options": row.get("options"),
            "chosen_option": row.get("answer"), "answer": row.get("answer_text"),
            "their_words": row.get("reason")}


def _view_of_question(q: Dict[str, Any]) -> Dict[str, Any]:
    """A question as a step returned it, in the shape the matcher reads."""
    return {"id": str(q.get("id") or ""), "kind": str(q.get("kind") or ""),
            "question": str(q.get("question") or ""), "context": str(q.get("context") or ""),
            "options": [{"id": str(o.get("id") or ""), "label": str(o.get("label") or ""),
                         "consequence": str(o.get("consequence") or "")}
                        for o in q.get("options") or [] if isinstance(o, dict)]}


def _view_of_card(card: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": str(card.get("id") or ""), "kind": str(card.get("kind") or ""),
            "question": str(card.get("decision") or ""), "context": str(card.get("why") or ""),
            "options": [{"id": str(o.get("id") or ""), "label": str(o.get("label") or ""),
                         "consequence": str(o.get("consequence") or "")}
                        for o in card.get("options") or [] if isinstance(o, dict)]}


def _said(row: Dict[str, Any]) -> str:
    """One ruling in a sentence a person can check."""
    if row.get("source") == "stated":
        return 'your rule %s: "%s"' % (row.get("id"), row.get("answer_text"))
    return 'your answer %s on #%s to "%s": "%s"' % (row.get("id"), row.get("issue"), row.get("question"),
                                                    row.get("answer_text"))


def judge(ctx: Ctx, rulings: List[Dict[str, Any]], view: Dict[str, Any], mode: str) -> Verdict:
    """
    Ask the matcher whether a ruling decides this question. Returns an answer to apply (high confidence,
    mode `apply`, a kind that may be reused), or a note for the card, or neither. A failed call is
    neither: the question simply goes to the human.
    """
    if mode == "off" or not rulings:
        return None, None
    qid = str(view.get("id") or "")
    prompt = prompts.render("epic_matcher",
                            rulings=json.dumps([_ruling_view(r) for r in rulings], indent=2, sort_keys=True),
                            question=json.dumps(view, indent=2, sort_keys=True))
    spec = CallSpec(role="epic_matcher", prompt=prompt, schema=schemas.EPIC_MATCHER, cwd=ctx.repo_root,
                    tools=(), label=qid)
    try:
        out = questions.model_call(ctx, spec).output or {}
    except FlowStop as stop:
        record.journal(ctx.flow, "Could not check question %s against the fleet's earlier answers (%s); "
                                 "it is left for you." % (qid, stop.reason))
        return None, None
    confidence = str(out.get("confidence") or "none")
    ruling = next((r for r in rulings if str(r.get("id")) == str(out.get("ruling_id") or "")), None)
    if ruling is None or confidence not in ("high", "low"):
        return None, None
    option = next((o for o in view.get("options") or [] if o.get("id") == str(out.get("option_id") or "")), None)
    why = str(out.get("reason") or "").strip()
    kind = str(view.get("kind") or "")
    reusable = kind not in NEVER_REUSED and str(ruling.get("kind") or "") not in NEVER_REUSED
    if mode == "apply" and confidence == "high" and option is not None and reusable:
        reason = "Taken from %s. %s" % (_said(ruling), why)
        return Answer(qid, str(option["id"]), str(option.get("label") or ""), "epic",
                      reason=reason.strip(), ruling_id=str(ruling.get("id"))), None
    return None, {
        "ruling_id": str(ruling.get("id")), "issue": ruling.get("issue") or 0,
        "source": str(ruling.get("source") or ""), "question": str(ruling.get("question") or ""),
        "answer_text": str(ruling.get("answer_text") or ""),
        "option_id": str(option["id"]) if option is not None else "", "confidence": confidence, "reason": why,
    }


def consult(ctx: Ctx, q: Dict[str, Any]) -> Tuple[Optional[Answer], Optional[Dict[str, Any]], int]:
    """
    For the resolver, before a question becomes a card: the verdict, and the ledger version it was
    checked against (0 when the ticket is in no fleet or reuse is off).
    """
    mode = _mode(ctx)
    if mode == "off":
        return None, None, 0
    doc = fleet_of(ctx.repo, ctx.issue)
    if doc is None:
        return None, None, 0
    rows = read_rulings(str(doc["repo"]), str(doc["id"]))
    if not rows:
        return None, None, 0
    answer, note = judge(ctx, active_rulings(rows), _view_of_question(q), mode)
    return answer, note, len(rows)


# -- the sweep -------------------------------------------------------------------------------

def _open_cards(flow: FlowDir) -> List[Dict[str, Any]]:
    batch = questions.open_batch(flow)
    return [c for c in (batch or {}).get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]


def _parked_on_questions(flow: Optional[FlowDir]) -> bool:
    return flow is not None and flow.flow_state().status == "waiting_human" and not inbox.is_running(flow)


def unchecked(doc: Dict[str, Any]) -> List[int]:
    """Issues whose open cards have not been checked against the newest ruling."""
    repo = str(doc["repo"])
    version = len(read_rulings(repo, str(doc["id"])))
    out: List[int] = []
    if not version:
        return out
    for t in doc.get("tickets") or []:
        issue = int(t["issue"])
        flow = FlowDir.find(repo, issue)
        if flow is not None and _parked_on_questions(flow) and any(
                int(c.get("epic_checked") or 0) < version for c in _open_cards(flow)):
            out.append(issue)
    return out


def sweep(doc: Dict[str, Any], build_ctx: BuildCtx, launch: Launch) -> List[str]:
    """
    Re-check every parked ticket's open cards against the rulings they have not seen. A card that a
    ruling decides is answered; a ticket whose last card was answered this way is sent on. Returns
    one line per thing done, for the fleet log. One ticket's failure never stops the others.
    """
    repo, fid = str(doc["repo"]), str(doc["id"])
    rows = read_rulings(repo, fid)
    version = len(rows)
    lines: List[str] = []
    if not version:
        return lines
    active = active_rulings(rows)
    for issue in unchecked(doc):
        flow = FlowDir.find(repo, issue)
        if flow is None:
            continue
        try:
            ctx = build_ctx(flow)
            mode = _mode(ctx)
            results: Dict[str, Verdict] = {}
            for card in _open_cards(flow):
                if int(card.get("epic_checked") or 0) >= version:
                    continue
                cid = str(card.get("id") or "")
                others = [r for r in active if not (r.get("flow") == flow.name and r.get("question_id") == cid)]
                results[cid] = judge(ctx, others, _view_of_card(card), mode)
            done = questions.apply_epic(ctx, results, version)
            for cid in done["answered"]:
                lines.append("#%d %s answered from an earlier answer" % (issue, cid))
            if done["complete"] and done["answered"] and _parked_on_questions(flow):
                launch(["drive", repo, str(issue), "answered"], flow.path / "driver.log")
                lines.append("#%d every question is answered; sent on" % issue)
        except Exception as exc:  # one ticket's trouble is logged and the rest are still swept
            lines.append("#%d sweep failed: %s: %s" % (issue, type(exc).__name__, exc))
            try:
                questions.mark_epic_checked(flow, version)  # checked once per ledger version, pass or fail
            except OSError:
                pass
    return lines


def stalled_answered(doc: Dict[str, Any], grace_secs: float, now: Optional[float] = None) -> List[FlowDir]:
    """Parked tickets whose batch is fully answered but that no driver has picked up for `grace_secs`."""
    moment = time.time() if now is None else now
    out: List[FlowDir] = []
    for t in doc.get("tickets") or []:
        flow = FlowDir.find(str(doc["repo"]), int(t["issue"]))
        if flow is None or not _parked_on_questions(flow):
            continue
        batch = questions.open_batch(flow)
        if batch is None or not batch.get("cards") or _open_cards(flow):
            continue
        try:
            age = moment - (flow.path / "questions.json").stat().st_mtime
        except OSError:
            continue
        if age >= grace_secs:
            out.append(flow)
    return out


# -- the supervisor's pulse ------------------------------------------------------------------

def supervisor_alive(doc: Dict[str, Any]) -> bool:
    try:
        with nonblocking_flock(fleet.fleets_dir(str(doc["repo"])) / ("%s.lock" % doc["id"])):
            return False
    except LockHeld:
        return True
    except OSError:
        return False


def ensure_supervisor(doc: Dict[str, Any], force: bool = False, launch: Optional[Launch] = None) -> bool:
    """
    Start the fleet's supervisor when it is not running and there is work it could move. `force` is
    for a human resume or merge: the ticket is about to change state, so the supervisor is started
    anyway and told to stay a little while. Returns True when one was launched.
    """
    states = fleet.classify(doc)
    if all(s == "done" for s in states.values()) or supervisor_alive(doc):
        return False
    movable = any(s in ("active", "ready", "parked", "waiting") for s in states.values())
    if not (force or movable or fleet.heal_pending(doc)):
        return False
    args = ["fleet", "supervise", str(doc["id"])] + (["--kick"] if force else [])
    (launch or fleet.launch_detached)(args, fleet.fleets_dir(str(doc["repo"])) / ("%s.log" % doc["id"]))
    return True


def kick(repo: str, issue: int, force: bool = False) -> None:
    """After the human acts on a ticket: make sure its fleet's supervisor is there. Never raises."""
    try:
        doc = fleet_of(repo, issue)
        if doc is not None:
            ensure_supervisor(doc, force=force)
    except Exception:  # a convenience; the human's own command has already done its work
        return


# -- the board -------------------------------------------------------------------------------

def _shown_path(doc: Dict[str, Any]) -> Path:
    return epic_dir(str(doc["repo"]), str(doc["id"])) / "shown.json"


def read_shown(doc: Dict[str, Any]) -> List[str]:
    data = read_json_object(_shown_path(doc)) or {}
    return [str(k) for k in data.get("keys") or []]


def mark_shown(doc: Dict[str, Any], keys: List[str]) -> None:
    atomic_write_text(_shown_path(doc), json.dumps({"keys": sorted(keys), "ts": _now()}, indent=2) + "\n")


def _group_by_theme(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each card goes to its most common tag among the open cards; no tag is `other`."""
    counts: Counter = Counter()
    for item in items:
        for tag in {str(t).strip().lower() for t in item["card"].get("themes") or [] if str(t).strip()}:
            counts[tag] += 1
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        tags = [str(t).strip().lower() for t in item["card"].get("themes") or [] if str(t).strip()]
        best = "other"
        if tags:
            best = sorted(tags, key=lambda t: (-counts[t], tags.index(t)))[0]
        groups.setdefault(best, []).append(item)
    ordered = sorted(groups.items(), key=lambda kv: (kv[0] == "other", -len(kv[1]), kv[0]))
    return [{"theme": name, "items": members} for name, members in ordered]


def board(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Everything the fleet needs from the human, and where every ticket is, as plain data."""
    repo, fid = str(doc["repo"]), str(doc["id"])
    states = fleet.classify(doc)
    shown = set(read_shown(doc))
    q_items: List[Dict[str, Any]] = []
    gates: List[Dict[str, Any]] = []
    stops: List[Dict[str, Any]] = []
    reused: List[Dict[str, Any]] = []
    tickets: List[Dict[str, Any]] = []
    resuming: List[int] = []  # every card answered; the driver is about to pick the ticket up
    for t in doc.get("tickets") or []:
        issue = int(t["issue"])
        state = states[issue]
        flow = FlowDir.find(repo, issue)
        row = inbox.flow_row(flow) if flow is not None else None
        title = str(row["title"]) if row else ""
        note = ""
        if flow is None:
            if state == "stopped":
                key = "s:%d:never-started" % issue
                stops.append({"key": key, "new": key not in shown, "issue": issue, "title": "", "cls": "launch",
                              "reason": "launched %d times and never started" % fleet.MAX_LAUNCHES,
                              "resume_command": "", "healing": False,
                              "log": str(fleet.fleets_dir(repo) / ("%s-%d.log" % (fid, issue)))})
        else:
            assert row is not None
            for d in record.read_decisions(flow):
                raw_ans, raw_card = d.get("answer"), d.get("card")
                ans: Dict[str, Any] = raw_ans if isinstance(raw_ans, dict) else {}
                if ans.get("source") == "epic":
                    card: Dict[str, Any] = raw_card if isinstance(raw_card, dict) else {}
                    reused.append({"issue": issue, "question_id": str(d.get("question_id") or ""),
                                   "decision": str(card.get("decision") or ""), "answer": str(ans.get("text") or ""),
                                   "ruling_id": str(ans.get("ruling_id") or ""), "reason": str(ans.get("reason") or ""),
                                   "options": [str(o.get("id")) for o in card.get("options") or []
                                               if isinstance(o, dict)]})
            status = str(row["status"])
            if status == "waiting_human":
                batch = questions.open_batch(flow) or {}
                cards = _open_cards(flow)
                for card in cards:
                    key = "q:%d:%s:%s" % (issue, card.get("id"), batch.get("created") or "")
                    q_items.append({"key": key, "new": key not in shown, "issue": issue, "title": title,
                                    "card": card})
                note = "%d question(s) open" % len(cards) if cards else "answered; continuing"
                if not cards:
                    resuming.append(issue)
            elif status == "merge_gate":
                key = "g:%d:%s" % (issue, row["sendbacks"])
                gates.append({"key": key, "new": key not in shown, "issue": issue, "title": title})
                note = "ready for your merge decision"
            elif status == "stopped" and state == "stopped":
                stop = record.read_stop(flow) or {}
                cls = str(stop.get("cls") or "")
                healing = fleet.will_heal(doc, issue, cls)
                key = "s:%d:%s:%s" % (issue, cls, row["last_activity"])
                stops.append({"key": key, "new": key not in shown and not healing, "issue": issue, "title": title,
                              "cls": cls, "reason": str(stop.get("reason") or ""), "healing": healing,
                              "resume_command": str(stop.get("resume_command") or ""), "log": ""})
                note = "stopped (%s)%s" % (cls, "; the fleet will retry it" if healing else "")
        tickets.append({"issue": issue, "state": state, "title": title, "after": [int(a) for a in t.get("after") or []],
                        "stage": row["stage"] if row else "", "status": row["status"] if row else "not started",
                        "cost_usd": row["cost_usd"] if row else 0.0,
                        "elapsed_secs": row["elapsed_secs"] if row else 0.0, "note": note})
    themes = _group_by_theme(q_items)
    # A stop the fleet will retry by itself is not yet something for the human.
    keys = [i["key"] for i in q_items] + [g["key"] for g in gates] + [s["key"] for s in stops if not s["healing"]]
    alive = supervisor_alive(doc)
    settling = unchecked(doc)
    moving = [t["issue"] for t in tickets if t["state"] in ("active", "ready", "waiting")]
    moving += [s["issue"] for s in stops if s["healing"]] + resuming
    return {"fleet": fid, "repo": repo, "generated": _now(), "themes": themes, "merge_gates": gates,
            "stops": stops, "reused": reused, "tickets": tickets, "keys": keys,
            "new": [k for k in keys if k not in shown], "supervisor_alive": alive, "settling": settling,
            "moving": sorted(set(moving + settling)),
            "finished": bool(tickets) and all(t["state"] == "done" for t in tickets),
            "rulings": active_rulings(read_rulings(repo, fid))}


def verdict(data: Dict[str, Any]) -> str:
    """What `board --wait` would say right now, or "" while it should keep waiting."""
    if data["new"]:
        return "changed"
    if data["finished"]:
        return "finished"
    if not data["moving"]:
        return "blocked-on-you"
    return ""


def _reply_template(data: Dict[str, Any]) -> List[str]:
    issues: List[int] = []
    for group in data["themes"]:
        for item in group["items"]:
            if item["issue"] not in issues:
                issues.append(item["issue"])
    lines = ["To answer, send one block per ticket, in your own words or as `<card id>: <option id>` lines:", "",
             "    %s reply --repo %s <<'EOF'" % (DRIVER, data["repo"])]
    lines += ["    #%d: ..." % n for n in issues]
    lines += ["    EOF", ""]
    return lines


def render(data: Dict[str, Any]) -> str:
    """The board as text: questions by theme, merge gates, stops, reused answers, one line per ticket."""
    n_q = sum(len(g["items"]) for g in data["themes"])
    gates, stops, tickets = data["merge_gates"], data["stops"], data["tickets"]
    by_state = Counter(t["state"] for t in tickets)
    out: List[str] = [
        "EPIC BOARD  fleet %s  repo %s" % (data["fleet"], data["repo"]),
        "Needs you: %d question(s) in %d theme(s), %d merge gate(s), %d stop(s).  Tickets: %s."
        % (n_q, len(data["themes"]), len(gates), len([s for s in stops if not s["healing"]]),
           ", ".join("%d %s" % (by_state[s], s) for s in
                     ("active", "parked", "ready", "waiting", "stopped", "blocked", "done") if by_state[s]) or "none"),
    ]
    if not data["supervisor_alive"] and not data["finished"]:
        out.append("(No supervisor is running for this fleet right now.)")
    if data["settling"]:
        out.append("(Checking your latest answer against the open questions of %s.)"
                   % ", ".join("#%d" % n for n in data["settling"]))
    out.append("")
    out.append("QUESTIONS (%d)" % n_q)
    if not n_q:
        out.append("  (none)")
    for group in data["themes"]:
        items = group["items"]
        issues = sorted({i["issue"] for i in items})
        out += ["", "=== Theme: %s (%d question%s, %s) ===" % (
            group["theme"], len(items), "" if len(items) == 1 else "s", ", ".join("#%d" % n for n in issues))]
        if len(items) > 1:
            out.append("Answer one and the fleet checks whether your answer settles the others.")
        out.append("")
        for item in items:
            if item["new"]:
                out.append("(new)")
            out += questions.render_card(item["card"])
    if n_q:
        out += _reply_template(data)
    out += ["", "MERGE GATES (%d)" % len(gates)]
    for g in gates:
        out.append("  #%d %s%s" % (g["issue"], g["title"], "  (new)" if g["new"] else ""))
        out.append("    see it: %s gate %d --repo %s" % (DRIVER, g["issue"], data["repo"]))
        out.append("    then:   %s merge %d --repo %s --merge | --send-back NOTES | --stop"
                   % (DRIVER, g["issue"], data["repo"]))
    if not gates:
        out.append("  (none)")
    out += ["", "STOPS (%d)" % len(stops)]
    for s in stops:
        out.append("  #%d %s%s" % (s["issue"], s["title"], "  (new)" if s["new"] else ""))
        out.append("    class: %s" % s["cls"])
        out.append("    why:   %s" % s["reason"])
        if s["healing"]:
            out.append("    the fleet will resume this one by itself after a short wait")
        elif s["resume_command"]:
            out.append("    details: %s stop-screen %d --repo %s" % (DRIVER, s["issue"], data["repo"]))
            out.append("    resume:  %s" % s["resume_command"])
        else:
            out.append("    log: %s" % s["log"])
    if not stops:
        out.append("  (none)")
    if data["reused"]:
        out += ["", "ANSWERED FROM YOUR EARLIER ANSWERS (%d)" % len(data["reused"])]
        for r in data["reused"]:
            out.append("  #%d [%s] %s -> %s (ruling %s)" % (r["issue"], r["question_id"], r["decision"], r["answer"],
                                                         r["ruling_id"]))
            out.append("    %s" % r["reason"])
            out.append("    wrong? %s overrule %d %s <%s> --repo %s --reason WHY"
                       % (DRIVER, r["issue"], r["question_id"], "|".join(r["options"]) or "option", data["repo"]))
    if data["rulings"]:
        out += ["", "RULINGS IN FORCE (%d)" % len(data["rulings"])]
        out += ["  %s" % ruling_line(r) for r in data["rulings"]]
    out += ["", "TICKETS"]
    for t in tickets:
        after = "  after %s" % ", ".join("#%d" % a for a in t["after"]) if t["after"] else ""
        out.append("  #%-6d %-8s %-10s $%.2f  %-6s %s%s%s" % (
            t["issue"], t["state"], t["stage"] or "-", t["cost_usd"], inbox.fmt_secs(t["elapsed_secs"]),
            t["title"], after, "  [%s]" % t["note"] if t["note"] else ""))
    return "\n".join(out) + "\n"


def ruling_line(row: Dict[str, Any]) -> str:
    if row.get("source") == "stated":
        return "%s  stated rule: %s" % (row.get("id"), row.get("answer_text"))
    return "%s  #%s %s -> %s" % (row.get("id"), row.get("issue"), row.get("question"), row.get("answer_text"))


def wait(fleet_id: str, timeout: float = WAIT_TIMEOUT_SECS, sleep: Callable[[float], None] = time.sleep,
         poll: Optional[float] = None) -> Tuple[str, Dict[str, Any]]:
    """
    Block until the board has something it has not shown, the fleet is finished, or nothing can move
    without the human. Returns (changed | finished | blocked-on-you | unchanged, the board). Each pass
    also restarts a dead supervisor. No model is involved.
    """
    start = time.time()
    step = poll if poll is not None else WAIT_POLL_SECS
    while True:
        doc = fleet.load_fleet(fleet_id)
        ensure_supervisor(doc)
        data = board(doc)
        what = verdict(data)
        if not what and time.time() - start >= timeout:
            what = "unchanged"
        if what:
            return what, data
        sleep(step)
