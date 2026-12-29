"""
The one rule for putting a flow away (abandoning it), and the summary a person sees before confirming.

`refusal` says whether a flow may be put away; `summary` reads what would be lost; `lines` and the two
`needs_*` rules turn that summary into what to show and what to ask. Nothing here moves a flow. The caller
checks `.run.lock` itself: `refusal` does not, because it only reads state.

A part of the summary that cannot be read is named in `unknown` and left empty, so the caller can say it
could not be read instead of saying there is nothing.
"""

import hashlib
import json
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional

from scripts.flow3 import agents, dead_driver, human_steps, questions
from scripts.flow3.state import FlowDir

__all__ = ["CHANGED_TEXT", "refusal", "summary", "needs_yes", "needs_step_choice", "lines"]

_ACCEPTED = ("stopped", "waiting_human", "merge_gate")
CHANGED_TEXT = "This ticket changed since you looked; review it again."

_UNREADABLE = (human_steps.StepError, OSError, ValueError, TypeError, KeyError)


def refusal(flow: FlowDir, *, launching: bool, now: datetime) -> str:
    """'' when the flow may be put away, else one plain sentence saying why not.

    Does not check .run.lock; the caller must. A `running` flow is put away only when its driver is dead
    (see dead_driver.died with no live driver); otherwise it may still be working.
    """
    if launching:
        return "A driver is starting for this ticket, so it cannot be put away yet. Try again in a moment."
    status = flow.flow_state().status
    if status in _ACCEPTED:
        return ""
    if status == "running":
        try:
            events = flow.events()
            last_event_ts = str(events[-1].get("ts") or "") if events else str(flow.get("created") or "")
        except (OSError, ValueError, TypeError, AttributeError):
            return "Its driver may still be working, so it cannot be put away. Try again in a few minutes."
        if dead_driver.died(status, False, last_event_ts, now):
            return ""
        return "Its driver may still be working, so it cannot be put away. Try again in a few minutes."
    return "This flow is %s, so it cannot be put away." % status


def summary(flow: FlowDir) -> Dict[str, Any]:
    """What putting the flow away would touch, as a JSON-safe dict. Each part is read on its own; a part that
    cannot be read goes in `unknown` and its list stays empty."""
    status = flow.flow_state().status
    unknown: List[str] = []

    pr: Optional[int] = None
    try:
        pr = int(flow.get("pr") or flow.data("ship").get("pr") or 0) or None
    except _UNREADABLE:
        unknown.append("pr")

    questions_out: List[Dict[str, str]] = []
    try:
        batch = questions.open_batch(flow)
        cards = (batch or {}).get("cards") or []
        questions_out = [{"id": str(c.get("id") or ""), "text": str(c.get("decision") or c.get("question") or "")}
                         for c in cards if isinstance(c, dict) and c.get("status") == "open"]
    except _UNREADABLE:
        unknown.append("questions")

    steps_out: List[Dict[str, str]] = []
    panel_waiting = False
    try:
        book = human_steps.load(flow)
        steps_out = [{"id": s.id, "text": s.text} for s in book.steps if s.status == "open"]
        panel_waiting = book.proposal is not None
    except _UNREADABLE:
        unknown.append("steps")
        panel_waiting = False

    agents_out: List[Dict[str, Any]] = []
    try:
        verified, unverified = agents.scan(flow.path / "agents")
        agents_out = [{"role": r.role, "pid": int(r.pid), "verified": True} for r in verified]
        agents_out += [{"role": r.role, "pid": int(r.pid), "verified": False} for r in unverified]
    except _UNREADABLE:
        unknown.append("agents")

    # The text is part of the basis: a question can be reworded under the same id.
    open_questions = sorted([q["id"], q["text"]] for q in questions_out)
    open_step_ids = sorted(s["id"] for s in steps_out)
    basis = {
        "status": status,
        "questions": open_questions,
        "pr": pr,
        "steps": open_step_ids,
        "panel_waiting": panel_waiting,
        "unknown": sorted(unknown),
    }
    token = hashlib.sha256(json.dumps(basis, sort_keys=True).encode("utf-8")).hexdigest()[:12]

    return {
        "status": status,
        "questions": questions_out,
        "pr": pr,
        "steps": steps_out,
        "panel_waiting": panel_waiting,
        "agents": agents_out,
        "unknown": unknown,
        "merged_hint": status == "merge_gate" or (pr is not None and status == "running"),
        "token": token,
    }


def needs_yes(info: Mapping[str, Any]) -> bool:
    """True when putting the flow away needs a confirmation: it is not `stopped`, or an agent may be stopped."""
    return info["status"] != "stopped" or bool(info["agents"])


def needs_step_choice(info: Mapping[str, Any]) -> bool:
    """True when the person must choose what to do with open steps: the flow is not `stopped` and there are
    open steps, a panel is waiting, or the steps could not be read."""
    return info["status"] != "stopped" and (bool(info["steps"]) or bool(info["panel_waiting"])
                                            or "steps" in info["unknown"])


def lines(info: Mapping[str, Any]) -> List[str]:
    """Plain text lines describing what putting the flow away would leave or stop."""
    out: List[str] = []
    # Question and step text come from the issue or model output; every string is cleaned before printing.
    for q in info["questions"]:
        out.append("Open question: %s" % human_steps.plain(q["text"] or q["id"]))
    if info["pr"] is not None:
        out.append("Pull request #%d stays open" % int(info["pr"]))
    for s in info["steps"]:
        out.append("Open step: %s" % human_steps.plain(s["text"] or s["id"]))
    for a in info["agents"]:
        if a["verified"]:
            out.append("Agent %s (pid %d) is running and will be stopped"
                       % (human_steps.plain(a["role"]), int(a["pid"])))
    for part in info["unknown"]:
        out.append("%s could not be read, so there may be more" % part)
    return out
