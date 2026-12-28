"""
Find the repo's low-severity tracker issue and add lines to it (#981). The text rules are in low_tracker.py.

The tracker's number is recorded per repo in the config home, beside the sweep record and the check queue's
repo.json: `<config home>/<owner>.<name>.low-tracker.json` (`{"number": N}`). A lookup uses the recorded number when
that issue is still open and still a tracker; otherwise it searches the open issues for the tracker tag; otherwise it
creates the tracker. Either way the number found is recorded.

Two flows of the same repo may add at once, so `add` holds an exclusive flock on
`<config home>/<owner>.<name>.low-tracker.lock` for the whole find → read → add → write → read-back. After writing it
reads the body back and checks every key is there; if not, it does the read-add-write once more, then gives up.
Every failure raises (TrackerError, ProviderError or NotImplementedError); the caller decides what to do.
"""
import fcntl
import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import FrozenSet, Iterator, List, Optional, Set, Tuple

from scripts.flow3 import low_tracker
from scripts.flow3.provider import Provider, ProviderError
from scripts.workflow import repo_identity
from scripts.workflow.fsutil import atomic_write_text, read_json_object

__all__ = ["Added", "TrackerError", "TrackerMissing", "add", "state_path"]


class TrackerError(Exception):
    """The tracker could not be updated for a reason other than a provider failure."""


class TrackerMissing(TrackerError):
    """The repo has no tracker issue and the caller did not allow creating one."""


@dataclass(frozen=True)
class Added:
    number: int
    added: FrozenSet[str]  # keys this call wrote
    present: FrozenSet[str]  # keys that were already on the tracker, ticked or not


def state_path(repo_root: Path) -> Optional[Path]:
    """`<config home>/<owner>.<name>.low-tracker.json`; None when the repo has no origin."""
    key = repo_identity.repo_key(Path(repo_root), strict=True)
    return repo_identity.config_home() / ("%s.low-tracker.json" % key) if key else None


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _record(path: Path, number: int) -> None:
    atomic_write_text(path, json.dumps({"number": number}, sort_keys=True) + "\n")


def _resolve(provider: Provider, path: Path, create: bool) -> Tuple[int, str]:
    """The tracker's number and body: the recorded one, else one found by search, else a new one (TrackerMissing
    when `create` is off)."""
    rec = read_json_object(path) or {}
    number = rec.get("number")
    if type(number) is int and number > 0:
        try:
            issue = provider.get_issue(number)
            if issue.state == "open" and low_tracker.is_tracker(issue.body):
                return number, issue.body
        except ProviderError:
            pass  # gone or unreadable: search instead
    found = provider.find_tracker()
    if found is not None:
        _record(path, found.number)
        return found.number, found.body
    if not create:
        raise TrackerMissing("the repo has no low-severity tracker issue")
    body = low_tracker.new_body()
    number = provider.create_issue(low_tracker.TRACKER_TITLE, body)
    _record(path, number)
    return number, body


def add(provider: Provider, repo_root: Path, lines: List[str], create: bool = True) -> Added:
    """Add the entry lines (low_tracker.entry_line) to the repo's tracker; a key already there is not added again.
    With `create` off a missing tracker raises TrackerMissing and nothing is written (#1290)."""
    path = state_path(repo_root)
    if path is None:
        raise TrackerError("the repo has no origin, so it has no tracker record")
    want: Set[str] = set()
    for ln in lines:
        want |= low_tracker.keys_in(ln)
    with _locked(path.with_name(path.name[:-len(".json")] + ".lock")):
        number, body = _resolve(provider, path, create)
        for attempt in range(2):
            if attempt:
                body = provider.get_issue(number).body
            present = want & low_tracker.keys_in(body)
            new = low_tracker.add_entries(body, lines)
            if new == body:
                return Added(number=number, added=frozenset(), present=frozenset(present))
            if not low_tracker.fits(new):
                raise TrackerError("the tracker #%d would be too long with these lines" % number)
            provider.edit_issue_body(number, new)
            if want <= low_tracker.keys_in(provider.get_issue(number).body):
                return Added(number=number, added=frozenset(want - present), present=frozenset(present))
    raise TrackerError("the tracker #%d did not show the added lines when read back, twice" % number)
