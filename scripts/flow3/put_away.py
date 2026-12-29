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
import shlex
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from scripts.flow3 import agents, dead_driver, human_steps, questions
from scripts.flow3.state import FlowDir

__all__ = ["CHANGED_TEXT", "refusal", "summary", "needs_yes", "needs_step_choice", "lines", "blocking_agents"]

_ACCEPTED = ("stopped", "waiting_human", "merge_gate")
CHANGED_TEXT = "This ticket changed since you looked; review it again."

_UNREADABLE = (human_steps.StepError, OSError, ValueError, TypeError, KeyError)


def _activity(flow: FlowDir) -> List[str]:
    """The timestamps that date the last activity of a `running` flow, read tolerantly: a half-written line must not
    keep a dead flow from ever being put away. The last readable event's `ts` (else `created`), and also the file's
    mtime when the last line is malformed, so a line being written right now still reads as activity. OSError other
    than a missing file is raised."""
    path = flow.path / "events.jsonl"
    last_ts = ""
    torn = False
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        data = b""
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line.decode("utf-8"))
        except ValueError:
            row = None
        torn = not isinstance(row, dict)
        if isinstance(row, dict):
            last_ts = str(row.get("ts") or "")
    out = [last_ts or str(flow.get("created") or "")]
    if torn:
        out.append(datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat())
    return out


def _still_working(flow: FlowDir) -> str:
    from scripts.flow3.inbox import DRIVER  # lazy: inbox imports this module
    return ("Its driver may still be working, so it cannot be put away. Try again in a few minutes, or pause it with "
            "`%s hold %s --repo %s` and run abandon once it has stopped."
            % (DRIVER, flow.get("issue"), shlex.quote(str(flow.get("repo")))))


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
            stamps = _activity(flow)
        except (OSError, ValueError, TypeError, AttributeError):
            return _still_working(flow)
        if all(dead_driver.died(status, False, ts, now) for ts in stamps):
            return ""
        return _still_working(flow)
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
        # Read-only: the inbox and Tower call this, so no record is deleted here.
        verified, unverified = agents.scan(flow.path / "agents", drop=False)
        agents_out = [{"role": r.role, "pid": int(r.pid), "verified": True} for r in verified]
        agents_out += [{"role": r.role, "pid": int(r.pid), "verified": False} for r in unverified]
        if agents.unreadable_records(flow.path / "agents"):
            unknown.append("agents")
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


def blocking_agents(info: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """The agents that refuse a put away instead of being stopped: unverified ones and merge commands."""
    from scripts.flow3.engine import MERGE_COMMAND_ROLES  # lazy: the inbox imports this module, not the engine
    return [a for a in info["agents"] if not a["verified"] or a["role"] in MERGE_COMMAND_ROLES]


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
    if info["panel_waiting"]:
        out.append("A list of steps is waiting for your answer; it will be discarded")
    blocking = blocking_agents(info)
    for a in info["agents"]:
        role, pid = human_steps.plain(a["role"]), int(a["pid"])
        if a in blocking:
            out.append("Agent %s (pid %d%s) is still running; this flow cannot be put away until it ends"
                       % (role, pid, "" if a["verified"] else ", not verified"))
        else:
            out.append("Agent %s (pid %d) is running and will be stopped" % (role, pid))
    for part in info["unknown"]:
        out.append("%s could not be read, so there may be more" % part)
    return out
