"""
The epic board (docs/v3/EPIC.md): everything a fleet needs from the human, grouped by theme, with a
`wait` that blocks until something new is on it, and the supervisor pulse that keeps a fleet moving
while someone is waiting on it. Built on the ledger in epic_rulings and the matcher in epic_matcher.
"""

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from scripts.flow3 import fleet, inbox, panel_decided, questions, record
from scripts.flow3.epic_matcher import Launch, _open_cards, unchecked
from scripts.flow3.epic_rulings import _now, active_rulings, epic_dir, fleet_of, read_rulings, ruling_line
from scripts.flow3.state import FlowDir
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock, read_json_object

# The board's `wait` polls every 5 seconds, the same as the supervisor's pass (fleet.POLL_SECS).
WAIT_POLL_SECS = 5.0
# A session's `wait` returns at least every 30 minutes, so the agent loop can report `unchanged` and go on.
WAIT_TIMEOUT_SECS = 1800.0
DRIVER = inbox.DRIVER
# `wait` relaunches a dead supervisor at most this often: its loop must not relaunch a dying one every poll.
SUPERVISOR_BACKOFF_SECS = 30.0
# Consecutive unforced launches after which the board says the supervisor keeps dying.
SUPERVISOR_DYING_AFTER = 3
# A supervisor that ran this long before the next unforced launch was healthy: the count starts again.
SUPERVISOR_HEALTHY_SECS = 600.0


# -- the supervisor's pulse ------------------------------------------------------------------

def supervisor_alive(doc: Dict[str, Any]) -> bool:
    """The fleet lock decides: held by a running supervisor, free otherwise (a stale pid file proves nothing)."""
    try:
        with nonblocking_flock(fleet.fleets_dir(str(doc["repo"])) / ("%s.lock" % doc["id"])):
            return False
    except LockHeld:
        return True
    except OSError:
        return False


def _supervisor_path(doc: Dict[str, Any]) -> Path:
    return epic_dir(str(doc["repo"]), str(doc["id"])) / "supervisor.json"


def ensure_supervisor(doc: Dict[str, Any], force: bool = False, launch: Optional[Launch] = None) -> bool:
    """
    Start the fleet's supervisor when it is not running and there is work it could move. `force` is
    for a human resume or merge: the ticket is about to change state, so the supervisor is started
    anyway and told to stay a little while. Returns True when one was launched.

    Each launch is recorded in supervisor.json. `relaunches` counts the consecutive unforced launches; a forced
    one, or one made SUPERVISOR_HEALTHY_SECS after the last, resets it. A single command always launches; only
    the `wait` loop holds back (see `_launched_recently`).
    """
    states = fleet.classify(doc)
    if all(s == "done" for s in states.values()) or supervisor_alive(doc):
        return False
    unreadable = {i for i, s in states.items() if s == "unreadable"}
    behind = _behind_unreadable(_dependencies(doc.get("tickets") or []), unreadable)
    movable = any(s in ("active", "ready", "parked") or (s == "waiting" and i not in behind)
                  for i, s in states.items())
    if not (force or movable or fleet.heal_pending(doc)):
        return False
    previous = read_json_object(_supervisor_path(doc)) or {}
    now = time.time()
    last = previous.get("last_launch")
    count = int(previous.get("relaunches") or 0)
    if last is None or now - float(last) >= SUPERVISOR_HEALTHY_SECS:
        count = 0
    args = ["fleet", "supervise", str(doc["id"])] + (["--kick"] if force else [])
    (launch or fleet.launch_detached)(args, fleet.fleets_dir(str(doc["repo"])) / ("%s.log" % doc["id"]))
    relaunches = 0 if force else count + 1
    atomic_write_text(_supervisor_path(doc), json.dumps({"last_launch": now, "relaunches": relaunches}) + "\n")
    return True


def _launched_recently(doc: Dict[str, Any]) -> bool:
    """True when a supervisor was launched for this fleet less than SUPERVISOR_BACKOFF_SECS ago."""
    last = (read_json_object(_supervisor_path(doc)) or {}).get("last_launch")
    try:
        return last is not None and time.time() - float(last) < SUPERVISOR_BACKOFF_SECS
    except (TypeError, ValueError):
        return False


def kick(repo: str, issue: int, force: bool = False) -> None:
    """After the human acts on a ticket: make sure its fleet's supervisor is there. Never raises."""
    try:
        doc = fleet_of(repo, issue)
        if doc is not None:
            ensure_supervisor(doc, force=force)
    except Exception:  # a convenience; the human's own command has already done its work
        return


# -- the shown-state ------------------------------------------------------------------------

def _shown_path(doc: Dict[str, Any]) -> Path:
    return epic_dir(str(doc["repo"]), str(doc["id"])) / "shown.json"


def read_shown(doc: Dict[str, Any]) -> List[str]:
    data = read_json_object(_shown_path(doc)) or {}
    return [str(k) for k in data.get("keys") or []]


def mark_shown(doc: Dict[str, Any], keys: List[str]) -> None:
    atomic_write_text(_shown_path(doc), json.dumps({"keys": sorted(keys), "ts": _now()}, indent=2) + "\n")


# -- the board -------------------------------------------------------------------------------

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


# The keys the board's items are shown under and remembered by (shown.json). Each is built only here.

def _key_never_started(issue: int) -> str:
    return "s:%d:never-started" % issue


def _key_question(issue: int, card_id: Any, created: Any) -> str:
    return "q:%d:%s:%s" % (issue, card_id, created)


def _key_gate(issue: int, sendbacks: Any) -> str:
    return "g:%d:%s" % (issue, sendbacks)


def _key_stop(issue: int, cls: str, last_activity: Any) -> str:
    return "s:%d:%s:%s" % (issue, cls, last_activity)


def _reused_from(flow: FlowDir, issue: int) -> List[Dict[str, Any]]:
    """The answers in this ticket that were taken from an earlier answer in the fleet."""
    out: List[Dict[str, Any]] = []
    for d in record.read_decisions(flow):
        raw_ans, raw_card = d.get("answer"), d.get("card")
        ans: Dict[str, Any] = raw_ans if isinstance(raw_ans, dict) else {}
        if ans.get("source") == "epic":
            card: Dict[str, Any] = raw_card if isinstance(raw_card, dict) else {}
            out.append({"issue": issue, "question_id": str(d.get("question_id") or ""),
                        "decision": str(card.get("decision") or ""), "answer": str(ans.get("text") or ""),
                        "ruling_id": str(ans.get("ruling_id") or ""), "reason": str(ans.get("reason") or ""),
                        "options": [str(o.get("id")) for o in card.get("options") or []
                                    if isinstance(o, dict)]})
    return out


def _panel_decided(flow: FlowDir, issue: int, repo: str) -> List[Dict[str, Any]]:
    """The panel's standing answers in this ticket (consensus source, overrules excluded; see panel_decided). A
    decision log that cannot be read adds one row carrying only a `note`, so the board says so instead of listing
    overruled answers as standing."""
    rows, note = panel_decided.decided(flow, repo)
    out: List[Dict[str, Any]] = [
        {"issue": issue, "question_id": r.question_id, "decision": r.decision, "answer": r.option_id or "option",
         "voters": list(r.voters), "reason": r.reason, "options": list(r.other_options)} for r in rows]
    if note:
        out.append({"issue": issue, "note": note})
    return out


def _question_items(issue: int, title: str, cards: List[Dict[str, Any]], created: Any,
                    shown: Set[str]) -> List[Dict[str, Any]]:
    """One item per open card of a ticket waiting on questions."""
    out: List[Dict[str, Any]] = []
    for card in cards:
        key = _key_question(issue, card.get("id"), created or "")
        out.append({"key": key, "new": key not in shown, "issue": issue, "title": title, "card": card})
    return out


def _gate_item(issue: int, title: str, sendbacks: Any, shown: Set[str]) -> Dict[str, Any]:
    key = _key_gate(issue, sendbacks)
    return {"key": key, "new": key not in shown, "issue": issue, "title": title}


def _stop_item(doc: Dict[str, Any], issue: int, title: str, row: Dict[str, Any], flow: FlowDir,
               shown: Set[str]) -> Dict[str, Any]:
    stop = record.read_stop(flow) or {}
    cls = str(stop.get("cls") or "")
    healing = fleet.will_heal(doc, issue, cls)
    key = _key_stop(issue, cls, row["last_activity"])
    reason = str(stop.get("reason") or "")
    retried = fleet.heal_count(doc, issue, cls)
    if retried >= fleet.MAX_AUTO_RESUMES and cls in fleet.AUTO_RESUME:
        reason = ("%s (the fleet restarted this ticket %d times after a %s stop and will not again)"
                  % (reason, retried, cls)).strip()
    return {"key": key, "new": key not in shown and not healing, "issue": issue, "title": title,
            "cls": cls, "reason": reason, "healing": healing,
            "resume_command": str(stop.get("resume_command") or ""), "log": ""}


def _answered_heals(doc: Dict[str, Any], issue: int, batch: Dict[str, Any]) -> int:
    """How many times the supervisor has sent this ticket on after its batch was answered (see _send_on_answered)."""
    key = "%d:answered:%s" % (issue, batch.get("created") or "")
    return int((doc.get("healed") or {}).get(key) or 0)


def _answered_stuck_item(doc: Dict[str, Any], issue: int, title: str, row: Dict[str, Any],
                         shown: Set[str]) -> Dict[str, Any]:
    """A parked ticket whose questions were all answered and that the fleet will not send on again."""
    key = _key_stop(issue, "stalled", row["last_activity"])
    return {"key": key, "new": key not in shown, "issue": issue, "title": title, "cls": "stalled",
            "reason": "answered but not resumed", "healing": False,
            "resume_command": "%s drive %s %d answered" % (DRIVER, str(doc["repo"]), issue), "log": ""}


def _checked_cards(flow: FlowDir) -> List[Dict[str, Any]]:
    """The flow's open question cards, each checked to be readable here. A bad card raises, so the ticket is
    shown as unreadable instead of failing the whole board when the cards are grouped and rendered."""
    cards = _open_cards(flow)
    for card in cards:
        themes = card.get("themes")
        if themes is not None and not isinstance(themes, list):
            raise ValueError("question %r has themes that are not a list" % (card.get("id"),))
        questions.render_card(card)  # raises when a field the card needs is missing or malformed
    return cards


def _board_ticket(doc: Dict[str, Any], t: Dict[str, Any], states: Dict[int, str], shown: Set[str]
                  ) -> Tuple[Dict[str, Any], Dict[str, List[Any]]]:
    """One ticket's share of the board: its ticket row, and its items in a local dict. The caller adds the items
    to the board only when this returns, so a ticket that fails partway adds nothing before it is shown unreadable."""
    out: Dict[str, List[Any]] = {"q_items": [], "gates": [], "stops": [], "reused": [], "panel_decided": [],
                                 "resuming": []}
    repo, fid = str(doc["repo"]), str(doc["id"])
    issue = int(t["issue"])
    state = states[issue]
    flow = FlowDir.find(repo, issue)
    row = inbox.flow_row(flow) if flow is not None else None
    title = str(row["title"]) if row else ""
    note = ""
    if flow is None:
        if state == "stopped":
            key = _key_never_started(issue)
            out["stops"].append({"key": key, "new": key not in shown, "issue": issue, "title": "", "cls": "launch",
                                 "reason": "launched %d times and never started" % fleet.MAX_LAUNCHES,
                                 "resume_command": "", "healing": False,
                                 "log": str(fleet.fleets_dir(repo) / ("%s-%d.log" % (fid, issue)))})
    else:
        if row is None:
            raise ValueError("the flow for #%d could not be read" % issue)
        out["reused"].extend(_reused_from(flow, issue))
        out["panel_decided"].extend(_panel_decided(flow, issue, repo))
        status = str(row["status"])
        if status == "waiting_human":
            batch = questions.open_batch(flow) or {}
            cards = _checked_cards(flow)
            out["q_items"].extend(_question_items(issue, title, cards, batch.get("created"), shown))
            batch_cards = [c for c in batch.get("cards") or [] if isinstance(c, dict)]
            if cards:
                note = "%d question(s) open" % len(cards)
            elif not batch_cards:
                # No question was ever in this batch, so nothing was answered and there is nothing for
                # the fleet to send on: it is not the "answered but not resumed" stop.
                note = "waiting, with no questions on file"
            elif _answered_heals(doc, issue, batch) < fleet.MAX_ANSWERED_HEALS:
                note = "answered; continuing"
                out["resuming"].append(issue)  # every card answered and the fleet still sends it on
            else:
                note = "answered but not resumed"
                out["stops"].append(_answered_stuck_item(doc, issue, title, row, shown))
        elif status == "merge_gate":
            out["gates"].append(_gate_item(issue, title, row["sendbacks"], shown))
            note = "ready for your merge decision"
        elif status == "stopped" and state == "stopped":
            stop_item = _stop_item(doc, issue, title, row, flow, shown)
            out["stops"].append(stop_item)
            note = "stopped (%s)%s" % (stop_item["cls"],
                                       "; the fleet will retry it" if stop_item["healing"] else "")
    return ({"issue": issue, "state": state, "title": title, "after": [int(a) for a in t.get("after") or []],
             "stage": row["stage"] if row else "", "status": row["status"] if row else "not started",
             "cost_usd": row["cost_usd"] if row else 0.0,
             "elapsed_secs": row["elapsed_secs"] if row else 0.0, "note": note}, out)


def _is_unreadable(t: Dict[str, Any]) -> bool:
    """True for a ticket the board could not read: from its row status, or from classify's state."""
    return t.get("status") == "unreadable" or t.get("state") == "unreadable"


def _after_of(t: Dict[str, Any]) -> List[int]:
    """The issues a ticket runs after; a value that is not a number is skipped."""
    out: List[int] = []
    for a in t.get("after") or []:
        try:
            out.append(int(a))
        except (TypeError, ValueError):
            continue
    return out


def _dependencies(tickets: List[Dict[str, Any]]) -> Dict[int, List[int]]:
    """Each ticket's `after` list, keyed by issue."""
    out: Dict[int, List[int]] = {}
    for t in tickets:
        try:
            issue = int(t["issue"])
        except (KeyError, TypeError, ValueError):
            continue
        out[issue] = _after_of(t)
    return out


def _behind_unreadable(after: Dict[int, List[int]], unreadable: Set[int]) -> Set[int]:
    """The tickets that run after an unreadable one, directly or through a chain of `after`. Such a ticket
    cannot start, so it is not moving: the board says blocked-on-you instead of waiting for ever."""
    behind: Set[int] = set()
    changed = True
    while changed:
        changed = False
        for issue, deps in after.items():
            if issue in unreadable or issue in behind:
                continue
            if any(d in unreadable or d in behind for d in deps):
                behind.add(issue)
                changed = True
    return behind


def _unreadable_row(t: Dict[str, Any], state: str, exc: Exception, repo: str) -> Dict[str, Any]:
    """The ticket row for a flow the board could not read; the board carries on with the next ticket.

    It starts from inbox.unreadable_row (name, repo, status 'unreadable', error), the shape #749 uses.
    `note` repeats the error so the renderer shows it on the ticket's line.
    """
    issue = int(t["issue"])
    try:
        flow = FlowDir.find(repo, issue)
    except Exception:
        flow = None
    name = flow.name if flow is not None else str(issue)  # the flow directory is named <issue>-<slug>
    row = inbox.unreadable_row(name, repo, exc)
    return {**row, "issue": issue, "state": state, "title": "", "after": [int(a) for a in t.get("after") or []],
            "stage": "", "cost_usd": 0.0, "elapsed_secs": 0.0, "note": row["error"]}


def board(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Everything the fleet needs from the human, and where every ticket is, as plain data."""
    repo, fid = str(doc["repo"]), str(doc["id"])
    states = fleet.classify(doc)
    shown = set(read_shown(doc))
    out: Dict[str, List[Any]] = {"q_items": [], "gates": [], "stops": [], "reused": [], "panel_decided": [], "resuming": []}
    tickets: List[Dict[str, Any]] = []
    for t in doc.get("tickets") or []:
        try:
            row, local = _board_ticket(doc, t, states, shown)
        except Exception as exc:  # one bad flow, whatever its shape, does not take down the board
            # Nothing the failed ticket added is kept: only its unreadable row is shown.
            tickets.append(_unreadable_row(t, states.get(int(t["issue"]), ""), exc, repo))
            continue
        tickets.append(row)
        for key, items in local.items():
            out[key].extend(items)
    # A ticket waiting behind an unreadable one cannot start: it is blocked, not waiting (see _behind_unreadable).
    unreadable_issues = {int(t["issue"]) for t in tickets if _is_unreadable(t)}
    behind = _behind_unreadable({int(t["issue"]): t["after"] for t in tickets}, unreadable_issues)
    for t in tickets:
        if t["issue"] in behind and t["state"] == "waiting":
            t["state"] = "blocked"
    q_items, gates, stops = out["q_items"], out["gates"], out["stops"]
    reused, panel_rows, resuming = out["reused"], out["panel_decided"], out["resuming"]
    all_rulings = read_rulings(repo, fid)
    in_force = {str(r.get("id")) for r in active_rulings(all_rulings)}
    origin = {str(r.get("id")): r for r in all_rulings if r.get("source") == "answer"}
    for r in reused:
        src = origin.get(r["ruling_id"])
        r["superseded"] = r["ruling_id"] not in in_force
        r["origin"] = ({"issue": int(src.get("issue") or 0), "question_id": str(src.get("question_id") or "")}
                       if src else None)
    themes = _group_by_theme(q_items)
    # A stop the fleet will retry by itself is not yet something for the human.
    keys = [i["key"] for i in q_items] + [g["key"] for g in gates] + [s["key"] for s in stops if not s["healing"]]
    alive = supervisor_alive(doc)
    try:
        settling = unchecked(doc)
    except Exception:  # a wrong-typed flow must not take down the board (epic_matcher is outside this change)
        settling = []
    moving = [t["issue"] for t in tickets if t["state"] in ("active", "ready", "waiting")]
    moving += [s["issue"] for s in stops if s["healing"]] + resuming
    record_path = read_json_object(_supervisor_path(doc)) or {}
    dying = int(record_path.get("relaunches") or 0) >= SUPERVISOR_DYING_AFTER and not alive
    epic_error = doc.get("epic_error") or None
    return {"fleet": fid, "repo": repo, "generated": _now(), "themes": themes, "merge_gates": gates,
            "stops": stops, "reused": reused, "panel_decided": panel_rows, "tickets": tickets, "keys": keys,
            "new": [k for k in keys if k not in shown], "supervisor_alive": alive, "settling": settling,
            "supervisor_dying": dying, "epic_error": epic_error,
            "moving": sorted(set(moving + settling)),
            "finished": bool(tickets) and all(t["state"] == "done" and not _is_unreadable(t) for t in tickets),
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


def _render_themes(data: Dict[str, Any]) -> List[str]:
    """The QUESTIONS section: each theme's cards, then the reply template."""
    n_q = sum(len(g["items"]) for g in data["themes"])
    out: List[str] = ["", "QUESTIONS (%d)" % n_q]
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
    return out


def _render_gates(data: Dict[str, Any]) -> List[str]:
    gates = data["merge_gates"]
    out: List[str] = ["", "MERGE GATES (%d)" % len(gates)]
    for g in gates:
        out.append("  #%d %s%s" % (g["issue"], g["title"], "  (new)" if g["new"] else ""))
        out.append("    see it: %s gate %d --repo %s" % (DRIVER, g["issue"], data["repo"]))
        out.append("    then:   %s merge %d --repo %s --merge | --send-back NOTES | --stop"
                   % (DRIVER, g["issue"], data["repo"]))
    if not gates:
        out.append("  (none)")
    return out


def _render_stops(data: Dict[str, Any]) -> List[str]:
    stops = data["stops"]
    out: List[str] = ["", "STOPS (%d)" % len(stops)]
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
    return out


def _render_reused(data: Dict[str, Any]) -> List[str]:
    if not data["reused"]:
        return []
    out: List[str] = ["", "ANSWERED FROM YOUR EARLIER ANSWERS (%d)" % len(data["reused"])]
    for r in data["reused"]:
        out.append("  #%d [%s] %s -> %s (ruling %s)" % (r["issue"], r["question_id"], r["decision"], r["answer"],
                                                     r["ruling_id"]))
        out.append("    %s" % r["reason"])
        if r.get("superseded"):
            out.append("    based on a superseded ruling: you have since overruled the answer it came from")
        elif r.get("origin"):
            out.append("    to stop later tickets using ruling %s, overrule it at #%d [%s]"
                       % (r["ruling_id"], r["origin"]["issue"], r["origin"]["question_id"]))
        out.append("    wrong? %s overrule %d %s <%s> --repo %s --reason WHY"
                   % (DRIVER, r["issue"], r["question_id"], "|".join(r["options"]) or "option", data["repo"]))
    return out


def _render_panel_decided(data: Dict[str, Any]) -> List[str]:
    rows = data.get("panel_decided") or []
    if not rows:
        return []
    answers = [p for p in rows if not p.get("note")]
    out: List[str] = ["", "DECIDED BY THE PANEL (%d)" % len(answers)]
    for p in rows:
        if p.get("note"):
            out.append("  #%d note: %s" % (p["issue"], p["note"]))
            continue
        out.append("  #%d [%s] %s -> %s (the panel: %s)" % (p["issue"], p["question_id"], p["decision"],
                                                            p["answer"], ", ".join(p.get("voters") or [])))
        out.append("    %s" % p["reason"])
        out.append("    wrong? %s overrule %d %s <%s> --repo %s --reason WHY"
                   % (DRIVER, p["issue"], p["question_id"], "|".join(p["options"]) or "option", data["repo"]))
    return out


def _render_rulings(data: Dict[str, Any]) -> List[str]:
    if not data["rulings"]:
        return []
    out: List[str] = ["", "RULINGS IN FORCE (%d)" % len(data["rulings"])]
    out += ["  %s" % ruling_line(r) for r in data["rulings"]]
    return out


def _render_tickets(data: Dict[str, Any]) -> List[str]:
    out: List[str] = ["", "TICKETS"]
    for t in data["tickets"]:
        after = "  after %s" % ", ".join("#%d" % a for a in t["after"]) if t["after"] else ""
        if _is_unreadable(t):
            # Same wording as fleet status; no stage, cost or elapsed time for a flow that could not be read.
            out.append("  #%-6d unreadable: %s%s" % (t["issue"], t.get("error") or t.get("note") or "no detail", after))
            continue
        out.append("  #%-6d %-8s %-10s $%.2f  %-6s %s%s%s" % (
            t["issue"], t["state"], t["stage"] or "-", t["cost_usd"], inbox.fmt_secs(t["elapsed_secs"]),
            t["title"], after, "  [%s]" % t["note"] if t["note"] else ""))
    return out


def render(data: Dict[str, Any]) -> str:
    """The board as text: questions by theme, merge gates, stops, reused answers, one line per ticket."""
    n_q = sum(len(g["items"]) for g in data["themes"])
    stops, tickets = data["stops"], data["tickets"]
    # An unreadable ticket is counted once, as 'unreadable', and not under the state classify gave it.
    by_state = Counter("unreadable" if _is_unreadable(t) else t["state"] for t in tickets)
    out: List[str] = [
        "EPIC BOARD  fleet %s  repo %s" % (data["fleet"], data["repo"]),
        "Needs you: %d question(s) in %d theme(s), %d merge gate(s), %d stop(s).  Tickets: %s."
        % (n_q, len(data["themes"]), len(data["merge_gates"]), len([s for s in stops if not s["healing"]]),
           ", ".join("%d %s" % (by_state[s], s) for s in
                     ("active", "parked", "ready", "waiting", "stopped", "blocked", "unreadable", "done")
                     if by_state[s]) or "none"),
    ]
    top: List[str] = []  # right under the title line
    if data.get("supervisor_dying"):
        top.append("Supervisor keeps dying; see %s.log" % data["fleet"])
    if data.get("epic_error"):
        err = data["epic_error"]
        top.append("Epic layer failing: %s (x%d)" % (err.get("message"), int(err.get("count") or 0)))
    out[1:1] = top
    if not data["supervisor_alive"] and not data["finished"]:
        out.append("(No supervisor is running for this fleet right now.)")
    if data["settling"]:
        out.append("(Checking your latest answer against the open questions of %s.)"
                   % ", ".join("#%d" % n for n in data["settling"]))
    out += _render_themes(data)
    out += _render_gates(data)
    out += _render_stops(data)
    out += _render_reused(data)
    out += _render_panel_decided(data)
    out += _render_rulings(data)
    out += _render_tickets(data)
    return "\n".join(out) + "\n"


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
        if not _launched_recently(doc):
            ensure_supervisor(doc)
        data = board(doc)
        what = verdict(data)
        if not what and time.time() - start >= timeout:
            what = "unchanged"
        if what:
            return what, data
        sleep(step)
