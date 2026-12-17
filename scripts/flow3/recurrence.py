"""
Recurrence counter on a follow-up issue (#1210). The text rules and the I/O around them.

When a review finding is not fixed in its PR and an open issue already tracks it, flow3 files nothing new. Without
more, the issue would not show that the finding keeps coming up. So the matched issue's body carries a counter: one
visible line (`Raised N times: ...`) and one machine comment (`<!-- flow3-seen {...} -->`) holding the flows that
raised it again. The issue's first raiser counts as one; each different flow that raises it again adds one, a flow
never twice. At RECURRENCE_ALERT times the caller raises an alert, since a counter alone is easy to miss.

`bump` holds an exclusive flock on `<config home>/<owner>.<name>.recurrence.lock` for the whole read, edit and
read-back, so two flows bumping one issue at once do not lose a count. Every failure raises (RecurrenceError,
ProviderError or NotImplementedError); the caller journals it and goes on, since a bump never stops a flow.
"""
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from scripts.flow3 import low_tracker_issue
from scripts.flow3.provider import Provider
from scripts.workflow import repo_identity

__all__ = ["Bumped", "RECURRENCE_ALERT", "RecurrenceError", "bump", "bump_body", "count_in"]

RECURRENCE_ALERT = 3
# How many raising flows the body names; the counter keeps counting past it.
MAX_LISTED = 20

_TAG = "flow3-seen"
_SEEN_RE = re.compile(r"\n*<!-- " + _TAG + r" (\{.*?\}) -->[ \t]*(?:\r?\n|$)")
_LINE_RE = re.compile(r"^Raised \d+ times:.*(?:\r?\n|$)", re.MULTILINE)


class RecurrenceError(Exception):
    """The issue could not be bumped for a reason other than a provider failure."""


@dataclass(frozen=True)
class Bumped:
    number: int
    count: int  # raisings now, the first one included
    changed: bool  # False when this flow was already counted


def _read(body: str) -> Tuple[List[str], int]:
    """(flows already listed, extra raisings counted past the list) from the body's machine comment."""
    m = _SEEN_RE.search(str(body or ""))
    if not m:
        return [], 0
    try:
        doc = json.loads(m.group(1))
        flows = [str(x) for x in doc.get("flows") or []]
        extra = int(doc.get("extra") or 0)
    except (ValueError, TypeError, AttributeError):
        return [], 0
    return flows, max(extra, 0)


def count_in(body: str) -> int:
    """How many times the body says the finding was raised: 1 when it carries no counter."""
    flows, extra = _read(body)
    return 1 + len(flows) + extra


def _strip(body: str) -> str:
    out = _SEEN_RE.sub("\n", str(body or ""))
    return _LINE_RE.sub("", out).rstrip("\n")


def bump_body(body: str, flow: str, pr: Optional[int] = None) -> Tuple[str, int]:
    """
    (new body, count). The body with the counter raised for `flow`, or unchanged when that flow is already listed.
    The counter is written at the end of the body, after any follow-up marker, as a line and a machine comment.
    """
    flows, extra = _read(body)
    name = " ".join(str(flow).split())
    if not name or name in flows:
        return str(body or ""), 1 + len(flows) + extra
    if len(flows) >= MAX_LISTED:
        extra += 1
    else:
        flows.append(name)
    count = 1 + len(flows) + extra
    where = ", ".join(flows[-5:])
    line = "Raised %d times: first by the flow that filed it, then by %s%s." % (
        count, where, ", PR #%d" % pr if pr is not None else "")
    machine = "<!-- %s %s -->" % (_TAG, json.dumps({"flows": flows, "extra": extra}, sort_keys=True)
                                  .replace("--", "\\u002d\\u002d").replace(">", "\\u003e"))
    return "%s\n\n%s\n%s\n" % (_strip(body), line, machine), count


def _lock_path(repo_root: Path) -> Path:
    key = repo_identity.repo_key(Path(repo_root), strict=True)
    if not key:
        raise RecurrenceError("the repo has no origin, so it has no recurrence lock")
    return repo_identity.config_home() / ("%s.recurrence.lock" % key)


def bump(provider: Provider, repo_root: Path, number: int, flow: str, pr: Optional[int] = None) -> Bumped:
    """Raise the recurrence counter of issue `number` for `flow`; a flow already counted changes nothing."""
    with low_tracker_issue._locked(_lock_path(repo_root)):
        for _ in range(2):
            issue = provider.get_issue(number)
            if issue.state != "open":
                return Bumped(number=number, count=count_in(issue.body), changed=False)
            new, count = bump_body(issue.body, flow, pr)
            if new == issue.body:
                return Bumped(number=number, count=count, changed=False)
            if len(new) > 60000:
                raise RecurrenceError("issue #%d would be too long with a counter" % number)
            provider.edit_issue_body(number, new)
            if count_in(provider.get_issue(number).body) == count:
                return Bumped(number=number, count=count, changed=True)
    raise RecurrenceError("issue #%d did not show its counter when read back, twice" % number)
