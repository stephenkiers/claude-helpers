"""
`flow3 read-note ISSUE`: read what a person typed on a stop card into one of the card's own actions (#1398).

The words are read by the same reader as a typed answer (questions.read_free_text), against the actions the stop
offers. The result is a proposal only: nothing here resumes, raises, rechecks or puts away a flow. A person confirms
it, and the confirmed action is an ordinary command. When no action fits, or the words cannot be read (no model
call is allowed, or it failed), they are saved with `voice.say`, so the next step to start gets them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from scripts.flow3 import context, inbox, questions, record, runner, stop_actions, voice
from scripts.flow3.state import FlowDir
from scripts.flow3.types import Answer, FlowStop
from scripts.workflow.fsutil import LockHeld, nonblocking_flock

Reader = Callable[[FlowDir, Dict[str, Any], Answer], questions.FreeTextReading]

_AMOUNT_RE = re.compile(r"\$\s*(\d+(?:\.\d+)?)|\b(\d+(?:\.\d+)?)\s*(?:usd|dollars)\b", re.IGNORECASE)


class NoteRefused(Exception):
    """The flow has no stop to read the words against: printed as one line, exit 1. Nothing was saved."""


class NoteBusy(Exception):
    """Another process holds the flow's run lock. Nothing was saved."""


def _stop_item(flow: FlowDir, alive: Callable[[FlowDir], bool]) -> Dict[str, Any]:
    _, item = inbox.flow_entry(flow, flow.events(), lambda f, _status: alive(f))
    if item is None or item[0] != "stops":
        raise NoteRefused("%s has no stop waiting on you" % flow.name)
    return item[1]


def stop_card(item: Mapping[str, Any]) -> Dict[str, Any]:
    """The stop as a question card for the reader: its known actions are the options. With a card of its own, the
    words are judged against the decision the person was shown."""
    copy, own = item.get("copy") or {}, item.get("card") or {}
    known = [a for a in item.get("actions") or [] if not a.get("unknown")]
    return {"id": "stop-%s" % (item.get("cls") or "unknown"), "kind": "stop",
            "decision": own.get("decision") or "This ticket stopped: %s. How should it go on?" % (
                copy.get("headline") or item.get("cls")),
            "why": " ".join(t for t in (own.get("why_blocked") or copy.get("what_happened"), item.get("reason")) if t),
            "options": [{"id": a["kind"], "label": a["label"], "consequence": a["effect"]} for a in known]}


def _amount(text: str) -> Optional[float]:
    """The one amount of money the words name; None when they name none or several."""
    found = {float(a or b) for a, b in _AMOUNT_RE.findall(text)}
    value = found.pop() if len(found) == 1 else None
    return value if value is not None and stop_actions.valid_usd(value) else None


def propose(actions: List[Dict[str, Any]], reading: questions.FreeTextReading, text: str) -> Optional[Dict[str, Any]]:
    """The action the reading names, from the stop's own list; None when it is unclear or names none.

    A clear instruction that is no action of its own, or that comes with a plain resume, becomes a resume with the
    person's own words as its note, never the model's version of them."""
    if not reading["clear"]:
        return None
    known = {a["kind"]: a for a in actions if not a.get("unknown")}
    kind = reading["option_id"]
    if "resume_note" in known and (not kind or (kind == "resume" and reading["directions"])):
        kind = "resume_note"
    if kind not in known:
        return None
    # The confirm button says what the action is from the table: a stop's own label could name another one.
    out = dict(known[kind], label=stop_actions.KINDS[kind][0])
    if kind == "resume_note":
        out["note"] = text
    if kind == "raise_budget":
        out["usd"] = _amount(text) or out.get("usd")  # only fills in the form the person confirms
    return out


def _read(flow: FlowDir, card: Dict[str, Any], answer: Answer) -> questions.FreeTextReading:
    def became(reading: questions.FreeTextReading) -> str:
        return "followup" if reading["clear"] else "context_only"
    return questions.read_free_text(context.build(flow), str(flow.flow_state().stage or ""), card, answer,
                                    outcome=became)


def run(flow: FlowDir, text: str, reader: Optional[Reader] = None,
        from_suggestion: bool = False) -> Dict[str, Any]:
    """{action, heard, saved, why}: the proposed action, or None with the words saved as a direction.

    `why` says in plain words why there is no proposal. Raises NoteRefused when the flow has no stop on its card, and
    NoteBusy when the flow is being driven; the words are not saved then. Any failure to read them saves them.

    `from_suggestion` marks words that started as the model's suggestion on the card. Those only become a direction
    when the person confirms a proposal, so words that name no action are not saved as one."""
    item = _stop_item(flow, inbox.is_running)
    heard, why, action = "", "", None
    if flow.flow_state().status != "stopped":
        # A dead driver's flow is still marked running: a model call here would make it look alive again.
        why = "This ticket's driver died, so your words were not read."
    elif runner.limit_wait_remaining(Path(str(flow.load().get("repo_root") or "."))) > 0:
        why = "The model usage limit is reached, so your words were not read."
    else:
        try:
            with nonblocking_flock(flow.path / ".run.lock"):
                if flow.flow_state().status != "stopped":  # it was resumed, and ended, before the lock was taken
                    raise NoteRefused("%s is no longer stopped" % flow.name)
                item = _stop_item(flow, lambda _flow: False)  # this process holds the lock the probe would test
                card = stop_card(item)
                answer = Answer(question_id=card["id"], option_id="", text=text, source="human",
                                verbatim_path=record.save_human(flow, text, kind="stop-note"))
                try:
                    reading = (reader or _read)(flow, card, answer)
                    heard = reading["heard"]
                    action = propose(item["actions"], reading, text)
                    why = "" if action else "Your words do not clearly name one of this card's actions."
                except FlowStop as stop:
                    why = "Your words could not be read (%s)." % stop.reason
                except Exception as exc:  # the person's words matter more than why the reader broke
                    why = "Your words could not be read (%s: %s)." % (type(exc).__name__, exc)
        except LockHeld:
            raise NoteBusy("another process is already running %s" % flow.name) from None
    saved = action is None and not from_suggestion
    if saved:
        voice.say(flow, text, source="say")
    elif action is None:
        why += " Nothing was saved, because the text started from the model's suggestion. Say what you want done, " \
               "for example \"resume with this\", and confirm it."
    return {"action": action, "heard": heard, "saved": saved, "why": why}
