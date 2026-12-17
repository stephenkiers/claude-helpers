"""A flow's queue score inputs, for the check queue and the model-slot queue (#1131).

`inputs_for(flow)` builds the `score.QueueScore` snapshot a waiter writes into its queue record: the
ticket's fresh effective (inherited) priority from the Tower registry, plus the boosts its last answered
card carried (`score.carried_parts`), frozen at the answer. The picker adds only the wait term
(`score.queue_wait_bonus`) at the moment of the pick.

Fairness is per process, which is per ticket: every queued check or model call of one ticket carries the
ticket's score, and a ticket's parallel calls are not capped against each other here.

A carried quick_return means the ticket's last answered card arrived within a minute of the human's
previous answer (scaled down to 0 at 10 minutes): the ticket keeps that +30 while it runs, until its next
card arrives.

A torn last line in the events log is skipped. Never raises: any other unreadable events log, a missing
questions.json or a corrupt registry fall back to carried zeros
and the FLOW3_PRIORITY environment value (30 when unset or unreadable).

Must not import scripts.flow3.questions, runner or scripts.workflow.check_queue: questions imports runner,
and runner imports this module.
"""
import json
import os
from pathlib import Path
from typing import Any, Callable, List, Optional

from scripts.flow3 import score, tickets
from scripts.workflow.fsutil import read_json_object


def _env_priority() -> int:
    try:
        return int(tickets.read_priority(os.environ.get("FLOW3_PRIORITY")))
    except Exception:
        return score.UNSCORED_PRIORITY


def fresh_priority(repo: Optional[str], issue: Optional[int]) -> int:
    """The ticket's effective priority read fresh from the registry; the FLOW3_PRIORITY value (or 30) when
    there is no repo and issue, no registry row, or any error. Never raises."""
    try:
        if isinstance(repo, str) and repo and isinstance(issue, int) and not isinstance(issue, bool):
            found = tickets.effective_priorities(tickets.load(repo)).get(issue)
            if found is not None:
                return int(found)
    except Exception:
        pass
    return _env_priority()


def _unscored() -> score.QueueScore:
    return score.QueueScore(None, None, fresh_priority(None, None), 0, 0, 0, 0)


def _without_torn_last_line(flow: object) -> List[Any]:
    """The rows of the flow's events.jsonl without its last line, for a log whose only bad line is that one
    (a write in progress or a killed driver). Raises OSError or ValueError otherwise."""
    text = (Path(getattr(flow, "path")) / "events.jsonl").read_text(errors="replace")
    lines = [line for line in text.splitlines() if line.strip()]
    return [json.loads(line) for line in lines[:-1]]


def inputs_for(flow: object) -> score.QueueScore:
    """The flow's QueueScore snapshot; an unscored record (no repo, no issue, env priority) when the flow is
    None or has no repo or issue. Never raises."""
    try:
        if flow is None:
            return _unscored()
        getter = getattr(flow, "get", None)
        if not callable(getter):
            return _unscored()
        repo = getter("repo")
        raw_issue = getter("issue")
        if not isinstance(repo, str) or not repo or raw_issue is None or isinstance(raw_issue, bool):
            return _unscored()
        issue = int(raw_issue)
    except Exception:
        return _unscored()
    parts = score.ScoreParts(0, 0, 0, 0, 0)
    try:
        events_of = getattr(flow, "events", None)
        try:
            events = events_of() if callable(events_of) else []
        except ValueError:
            events = _without_torn_last_line(flow)
        question_created: Optional[str] = None
        try:
            batch = read_json_object(Path(getattr(flow, "path")) / "questions.json")
            created = batch.get("created") if batch else None
            question_created = created if isinstance(created, str) else None
        except Exception:
            question_created = None
        parts = score.carried_parts(events if isinstance(events, list) else [], question_created)
    except Exception:
        parts = score.ScoreParts(0, 0, 0, 0, 0)
    return score.QueueScore(repo, issue, fresh_priority(repo, issue), parts.age, parts.quick_return,
                            parts.kind, parts.broken_merge)


def refresher(record: score.QueueScore) -> Callable[[], int]:
    """A closure that re-reads the record's ticket priority (see fresh_priority)."""
    def refresh() -> int:
        return fresh_priority(record.repo, record.issue)
    return refresh
