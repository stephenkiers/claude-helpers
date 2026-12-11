"""
The low-severity tracker issue's text (#981). Pure: no I/O, no provider.

A low-severity review finding outside the ticket it was found in is not put to the human as a card. It becomes one
checklist line on a single standing tracker issue per repo, which the human clears on low-hanging-fruit days. The
tracker's body is a short paragraph, a tag comment (`<!-- flow3-low-tracker -->`) that marks the issue as the
tracker, and a checklist. Each line ends with a machine comment holding the finding key
(`followup_match.finding_key`, a hash of the finding's file and normalised title), so the same finding raised again,
in any flow, adds nothing, whether its line is ticked or not.

The I/O around it (finding the tracker, the per-repo lock, editing the body) is in scripts/flow3/low_tracker_issue.py.
"""
import re
from typing import Iterable, Optional, Set

__all__ = [
    "MAX_BODY",
    "TRACKER_TAG",
    "TRACKER_TITLE",
    "add_entries",
    "entry_line",
    "fits",
    "is_tracker",
    "keys_in",
    "new_body",
]

TRACKER_TAG = "flow3-low-tracker"
TRACKER_TITLE = "Low-severity review follow-ups"
# GitHub refuses an issue body over 65,536 characters; keep a margin.
MAX_BODY = 60000

_TAG_COMMENT = "<!-- %s -->" % TRACKER_TAG
_ENTRY_TAG = "flow3-low"
# The entry comment closes its line; `\s*$` also allows a trailing `\r` from a body edited on the web.
_ENTRY_RE = re.compile(r"<!-- " + _ENTRY_TAG + r" (\S+) -->\s*$", re.MULTILINE)
_CHECK_RE = re.compile(r"^\s*[-*] \[[ xX]\] ")


def new_body() -> str:
    """The body of a new tracker: what it is, the tag comment, then an empty checklist."""
    return ("Low-severity findings that flow3 reviews found outside the ticket they were reviewing. Each line names "
            "the file, the flow and the pull request that raised it. Tick or delete a line when it is done; one pull "
            "request can clear several.\n\n%s\n" % _TAG_COMMENT)


def is_tracker(body: str) -> bool:
    """True when the body carries the tracker's tag comment."""
    return _TAG_COMMENT in str(body or "")


def _one_line(text: object) -> str:
    return " ".join(str(text if text is not None else "").split())


def _visible(text: object) -> str:
    # An HTML comment opener in a title would hide the rest of the line, entry comment included.
    return _one_line(text).replace("<!--", "&lt;!--")


def _comment_safe(text: str) -> str:
    # The same escapes followup_match.render_marker uses, so the text cannot close the comment early.
    return _one_line(text).replace("--", "\\u002d\\u002d").replace(">", "\\u003e")


def entry_line(key: str, title: str, file: str, line: Optional[object], flow: str, pr: Optional[int]) -> str:
    """`- [ ] <title> (<file>[:line]; flow <flow>[, PR #n]) <!-- flow3-low <key> -->`, always one line."""
    where = _visible(file) or "no file named"
    if line not in (None, ""):
        where += ":%s" % _visible(line)
    where += "; flow %s" % _visible(flow)
    if pr is not None:
        where += ", PR #%d" % pr
    return "- [ ] %s (%s) <!-- %s %s -->" % (_visible(title), where, _ENTRY_TAG, _comment_safe(key))


def keys_in(body: str) -> Set[str]:
    """Every key in an entry comment of the body, on a ticked line or not."""
    return set(_ENTRY_RE.findall(str(body or "")))


def add_entries(body: str, lines: Iterable[str]) -> str:
    """
    The body with every line whose key is not yet in it appended after the last checklist line (or at the end when
    there is none). A line with no entry comment, or one repeating a key already added, is left out. Returns the
    body unchanged when nothing is new.
    """
    have = keys_in(body)
    new = []
    for ln in lines:
        keys = keys_in(ln)
        if len(keys) != 1 or keys & have:
            continue
        have |= keys
        new.append(_one_line(ln))
    if not new:
        return body
    rows = str(body or "").splitlines()
    last = max((i for i, r in enumerate(rows) if _CHECK_RE.match(r)), default=None)
    if last is None:
        text = str(body or "").rstrip("\n")
        return (text + "\n\n" if text else "") + "\n".join(new) + "\n"
    out = rows[:last + 1] + new + rows[last + 1:]
    return "\n".join(out) + "\n"


def fits(body: str) -> bool:
    """True when the body is short enough to save on the issue."""
    return len(body) <= MAX_BODY
