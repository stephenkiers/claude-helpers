"""
The epic rulings ledger (docs/tower/USING.md "Epic groups"): which epic group a ticket is in, and every answer
the human gives in that group, plus every rule they state up front. Rows are append-only JSON lines under
the group's epic directory. Nothing here calls a model.
"""

import fcntl
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, TypedDict, Union, cast

from scripts.flow3 import record, tickets
from scripts.flow3.context import Ctx
from scripts.flow3.state import FlowDir
from scripts.flow3.types import Answer

RulingSource = Literal['stated', 'answer']


class StatedRule(TypedDict, total=False):
    id: str
    ts: str
    source: Literal['stated']
    flow: str
    issue: int
    question_id: str
    kind: str
    themes: List[str]
    question: str
    options: List[Dict[str, Any]]
    answer: str
    answer_text: str
    reason: str
    supersedes: str
    batch: str


class AnsweredRuling(TypedDict, total=False):
    id: str
    ts: str
    source: Literal['answer']
    flow: str
    issue: int
    question_id: str
    kind: str
    themes: List[str]
    question: str
    options: List[Dict[str, Any]]
    answer: str
    answer_text: str
    reason: str
    supersedes: str
    batch: str
    free_text: bool  # the human's own words with no option chosen: context only, never applied


Ruling = Union[StatedRule, AnsweredRuling]


class EpicNote(TypedDict, total=False):
    ruling_id: str
    issue: int
    source: str
    question: str
    answer_text: str
    option_id: str
    confidence: Literal['high', 'low']
    reason: str
    free_text: bool


def is_free_text(row: Ruling) -> bool:
    """
    A typed answer with no option chosen: its words are shown on similar cards as context and are never
    applied. A stated rule is never free text (it has no option by design, and is handled apart).
    """
    return row.get("source") != "stated" and (bool(row.get("free_text")) or not row.get("answer"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# -- which epic group -------------------------------------------------------------------------

GROUP_PREFIX = "epic-"


def _live_epic_rows(repo: str) -> List[Dict[str, Any]]:
    """The registry's epic rows that are not done or removed, lowest issue number first."""
    try:
        rows = tickets.load(repo)
    except ValueError:  # a bad repo name has no registry
        return []
    return sorted((r for r in rows if r.get("kind") == "epic" and r.get("state") not in ("done", "removed")),
                  key=lambda r: int(r["issue"]))


def groups(repo: str) -> Dict[int, int]:
    """Each grouped issue -> the epic that owns it: the lowest-numbered live epic ticket requiring it.

    A requirement whose own row is done or removed is left out; one with no row is in.
    """
    try:
        rows = tickets.load(repo)
    except ValueError:
        return {}
    finished = {int(r["issue"]) for r in rows if r.get("state") in ("done", "removed")}
    owner: Dict[int, int] = {}
    for epic in _live_epic_rows(repo):
        for n in tickets.requires_of(epic):
            if isinstance(n, int) and not isinstance(n, bool) and n not in finished:
                owner.setdefault(n, int(epic["issue"]))
    return owner


def group_doc(repo: str, epic: int) -> Optional[Dict[str, Any]]:
    """The group one live epic ticket defines, as {repo, id, epic, tickets}; None if no such epic."""
    if not any(int(r["issue"]) == epic for r in _live_epic_rows(repo)):
        return None
    members = sorted(n for n, owner in groups(repo).items() if owner == epic)
    return {"repo": repo, "id": "%s%d" % (GROUP_PREFIX, epic), "epic": epic,
            "tickets": [{"issue": n} for n in members]}


def group_of(repo: str, issue: int) -> Optional[Dict[str, Any]]:
    """The epic group the issue belongs to (see `groups`), or None when no live epic ticket requires it."""
    epic = groups(repo).get(issue)
    return group_doc(repo, epic) if epic is not None else None


def epic_dir_path(repo: str, group_id: str) -> Path:
    """Where a group's epic files live, never created."""
    return tickets.repo_dir(repo) / "epics" / group_id


def epic_dir(repo: str, group_id: str) -> Path:
    path = epic_dir_path(repo, group_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


# -- the rulings ledger ----------------------------------------------------------------------

def _rulings_path(repo: str, group_id: str) -> Path:
    return epic_dir(repo, group_id) / "rulings.jsonl"


RULING_ID = re.compile(r"^R(\d+)$")  # the one ruling-id shape: R1, R2, ...
RULING_ROW_SOURCES = ("stated", "answer")


def _raw_rows(repo: str, group_id: str) -> List[Optional[Dict[str, Any]]]:
    """One entry per ledger line, oldest first: the JSON object on it, or None when it is not one."""
    try:
        text = _rulings_path(repo, group_id).read_text(encoding="utf-8")
    except OSError:
        return []
    out: List[Optional[Dict[str, Any]]] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        out.append(row if isinstance(row, dict) else None)
    return out


def _well_formed(row: Dict[str, Any]) -> bool:
    """A row the rest of the epic layer can use: an id of the ruling-id shape and a known source."""
    return bool(RULING_ID.match(str(row.get("id") or ""))) and row.get("source") in RULING_ROW_SOURCES


def read_rulings(repo: str, group_id: str) -> List[Ruling]:
    """
    Every ruling row, oldest first. A line that is not a JSON object, or an object without a ruling id
    (R1, R2, ...) and a known source, is skipped, and each skipped line is reported once per call on
    stderr (line number 1-based, file name only).
    """
    name = _rulings_path(repo, group_id).name
    rows: List[Ruling] = []
    for number, row in enumerate(_raw_rows(repo, group_id), 1):
        if row is not None and _well_formed(row):
            rows.append(cast(Ruling, row))
        elif row is None:
            sys.stderr.write("rulings: skipped unreadable line %d in %s\n" % (number, name))
        else:
            sys.stderr.write("rulings: skipped malformed row on line %d in %s\n" % (number, name))
    return rows


def ledger_version(rows: List[Ruling]) -> int:
    """The largest numeric id suffix among all rows (0 for none). On a clean ledger it equals len(rows)."""
    best = 0
    for row in rows:
        match = RULING_ID.match(str(row.get("id") or ""))
        if match:
            best = max(best, int(match.group(1)))
    return best


def active_rulings(rows: List[Ruling]) -> List[Ruling]:
    """The rulings still in force: not replaced by a later row."""
    replaced = {str(r.get("supersedes")) for r in rows if r.get("supersedes")}
    return [r for r in rows if str(r.get("id")) not in replaced]


def add_ruling(repo: str, group_id: str, row: Ruling) -> str:
    """Append one ruling under a lock and return its id (R1, R2, ...)."""
    path = _rulings_path(repo, group_id)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        # Every line that carries an id counts, well formed or not, so an id is never given out twice.
        taken = cast(List[Ruling], [r for r in _raw_rows(repo, group_id) if r is not None])
        rid = "R%d" % (ledger_version(taken) + 1)
        full = dict(row)
        full.update(id=rid, ts=_now())
        size = os.fstat(fd).st_size
        # A torn last line (no newline) would swallow this row: start on a fresh line (D14).
        lead = b"\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""
        os.write(fd, lead + (json.dumps(full, sort_keys=True) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    return rid


class RuleError(ValueError):
    """A stated rule that is refused."""


def check_rule_text(text: str) -> str:
    """The rule's words, stripped. Raises RuleError when there are none. The one place a blank rule is refused."""
    words = text.strip()
    if not words:
        raise RuleError("a rule needs some words")
    return words


def state_rule(doc: Dict[str, Any], text: str) -> str:
    """A rule the human states for the whole epic group (`epic rule`)."""
    words = check_rule_text(text)
    return add_ruling(str(doc["repo"]), str(doc["id"]), cast(StatedRule, {
        "source": "stated", "flow": "", "issue": 0, "question_id": "", "kind": "", "themes": [],
        "question": "", "options": [], "answer": "", "answer_text": words, "reason": "", "supersedes": "",
    }))


def _own_ruling(rows: List[Ruling], flow_name: str, question_id: str,
                batch: Optional[str] = None) -> Optional[Ruling]:
    """The newest active row for this flow and question. With a batch given, the row must carry that batch too."""
    for row in reversed(active_rulings(rows)):
        if row.get("flow") != flow_name or row.get("question_id") != question_id:
            continue
        if batch is not None and str(row.get("batch") or "") != batch:
            continue
        return row
    return None


def note_answer(ctx: Ctx, card: Dict[str, Any], answer: Answer, batch_id: str = "") -> Optional[str]:
    """
    Record a human answer as a ruling when the ticket is in an epic group. Returns the ruling id. It supersedes
    an earlier row only for the same flow, question and batch (`batch_id`, the question batch's
    `stage:created` identity; '' when unknown).
    """
    doc = group_of(ctx.repo, ctx.issue)
    if doc is None or answer.source != "human":
        return None
    repo, gid = str(doc["repo"]), str(doc["id"])
    old = _own_ruling(read_rulings(repo, gid), ctx.flow.name, answer.question_id, batch_id)
    return add_ruling(repo, gid, cast(AnsweredRuling, {
        "source": "answer", "flow": ctx.flow.name, "issue": ctx.issue, "question_id": answer.question_id,
        "kind": str(card.get("kind") or ""), "themes": list(card.get("themes") or []),
        "question": str(card.get("decision") or ""),
        "options": [{"id": o.get("id"), "label": o.get("label")} for o in card.get("options") or []
                    if isinstance(o, dict)],
        "answer": answer.option_id, "answer_text": answer.text,
        # A grouped approval's reason is text the system wrote, not the human's words: the ruling carries none.
        "reason": "" if answer.in_group else answer.reason,
        "supersedes": str(old.get("id")) if old else "", "batch": batch_id,
        # Words with no option chosen: recorded as they were typed, shown as context, never applied.
        "free_text": not answer.option_id,
    }))


def note_overrule(flow: FlowDir, question_id: str, option_id: str, reason: str,
                  batch_id: Optional[str] = None) -> Optional[str]:
    """
    An overrule of an answer the human gave replaces that answer's ruling: the newest still-active row
    for this flow and question is superseded, and the new row copies its batch. It returns None when the
    ticket is in no epic group, and also when the answer was one the matcher applied (there is
    no ruling of the ticket's own to replace). An overrule of a matcher-applied answer changes that
    ticket only: the ruling it used was right for the ticket it came from, so it stays.
    `batch_id` is the batch of the answer being overruled: only that batch's own ruling is superseded.
    """
    repo, issue = str(flow.get("repo") or ""), int(flow.get("issue") or 0)
    doc = group_of(repo, issue)
    if doc is None:
        return None
    gid = str(doc["id"])
    old = _own_ruling(read_rulings(repo, gid), flow.name, question_id, batch_id)
    if old is None:
        return None
    label = next((str(o.get("label") or "") for o in old.get("options") or []
                  if isinstance(o, dict) and o.get("id") == option_id), "")
    row: Dict[str, Any] = dict(old)
    row.update(answer=option_id, answer_text=label or option_id, reason=reason, supersedes=str(old.get("id")),
               batch=str(old.get("batch") or ""), free_text=not option_id)
    return add_ruling(repo, gid, cast(Ruling, row))


def reusers(doc: Dict[str, Any], ruling_id: str) -> List[Dict[str, Any]]:
    """
    The answers in the group's tickets that were taken from ruling `ruling_id` (source `epic`), each as
    {issue, question_id, options}. A ticket whose flow cannot be read is skipped: this only informs.
    D35: Scan every ticket the epic requires, including finished ones.
    """
    out: List[Dict[str, Any]] = []
    repo = str(doc["repo"])
    # Get all issues the epic requires, not just the open ones
    rows = tickets.load(repo)
    epic_number = int(doc.get("epic") or 0)
    epic_row = next((r for r in rows if r.get("issue") == epic_number), None)
    if epic_row is None:
        # Fallback to doc["tickets"] if epic row not found
        issues = [int(t["issue"]) for t in doc.get("tickets") or []]
    else:
        issues = tickets.requires_of(epic_row)

    for issue in issues:
        flow = FlowDir.find(repo, issue)
        if flow is None:
            continue
        try:
            decisions = record.read_decisions(flow)
        except OSError:
            continue
        for d in decisions:
            ans, card = d.get("answer"), d.get("card")
            if isinstance(ans, dict) and ans.get("source") == "epic" and ans.get("ruling_id") == ruling_id:
                opts = [str(o.get("id")) for o in (card.get("options") if isinstance(card, dict) else None) or []
                        if isinstance(o, dict)]
                out.append({"issue": issue, "question_id": str(d.get("question_id") or ""), "options": opts})
    return out
