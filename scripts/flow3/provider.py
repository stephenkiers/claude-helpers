"""
Issue, pull request, and merge operations behind one interface. `LocalProvider` keeps its data inside
the bare remote that `origin` points at (for tests and sandbox runs); `GithubProvider` shells out to `gh`.

Layout under the bare remote: flow3/issues/<n>.md (first line `# <title>`, then the body; a line
`Depends on: #4, #5`; dependency lines are 'Depends on' or 'Blocked by' followed only by issue
references; a line that starts that way but says more is not a dependency, and the worktree stage warns about
it), flow3/issues/<n>.closed when closed, flow3/prs/<n>.json, and flow3/issues/<n>.comments.json
(optional: a JSON list of objects with author, association, created, body; association defaults to
owner; read oldest first by created).
flow3/issues/<n>.blockedby.json (optional: a JSON list of issue numbers, the native blocked-by links).
flow3/issues/<n>.subissues.json (optional: a JSON list of issue numbers, the issue's sub-issues).
flow3/issues/<n>.closer.json (optional: the IssueClosure of a closed issue, written once; a stale record is moved
aside to flow3/issues/<n>.closer.<stamp>.stale.json).
"""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple, get_args

from scripts.flow3 import deps, gitops, low_tracker, scratch
from scripts.flow3.followup_match import Candidate, parse_marker
from scripts.flow3.repoconfig import RepoConfig, repo_name
from scripts.workflow.fsutil import atomic_write_text, read_json_object


class ProviderError(Exception):
    """A provider operation failed."""


class IssueNotFound(ProviderError):
    """The provider confirmed that the issue does not exist. Any other ProviderError is a failed read."""


class BaseMoved(ProviderError):
    """The merge was refused because base moved (or the branch no longer applies to it)."""


# GitHub author associations that mark a commenter as part of the project. "member" is included
# only when the repo's flow.yaml sets comments.trust_org_members (see scripts/flow3/comments.py).
TRUSTED_ASSOCIATIONS = ("owner", "collaborator")


@dataclass(frozen=True)
class IssueComment:
    """One comment left on an issue. `association` is lower case; GitHub gives an empty string when it has
    none; the local provider defaults a MISSING key to "owner" (its files are written by tests) and keeps
    an explicit empty string as empty (not a member)."""
    author: str
    association: str
    created: str
    body: str

    @property
    def from_member(self) -> bool:
        return self.association in TRUSTED_ASSOCIATIONS


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    state: str
    depends_on: Tuple[int, ...]
    # Oldest first. Comments are kept apart from the body: the body is the ticket, comments are what
    # people said about it afterwards.
    comments: Tuple[IssueComment, ...] = ()
    # Body lines that look like dependency lines but are not whole ones; they are not dependencies (see dependency_near_misses).
    near_misses: Tuple[str, ...] = ()


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    branch: str
    base: str
    state: str  # "open" | "merged" | "closed"


# The result of close_pr.
CloseOutcome = Literal["closed", "already_closed", "merged"]
# What closed an issue: a pull request ('pr'), a commit ('commit'), or nothing that can be identified ('unknown').
ClosureKind = Literal["pr", "commit", "unknown"]
_CLOSURE_KINDS = get_args(ClosureKind)
_HEX_SHA = re.compile(r"[0-9a-f]{7,64}")


def _is_int(value: Any) -> bool:
    return type(value) is int


@dataclass(frozen=True)
class IssueClosure:
    """The closer of one closed issue. `pr` is set for kind 'pr'; `sha` for kind 'commit' (with `via_pr`
    when the commit came in through a pull request); all three are None for kind 'unknown'."""
    issue: int
    kind: ClosureKind
    pr: Optional[int] = None
    sha: Optional[str] = None
    via_pr: Optional[int] = None

    def __post_init__(self) -> None:
        if not _is_int(self.issue) or self.issue < 1:
            raise ValueError("issue closure: issue must be a positive int, got %r" % (self.issue,))
        if self.kind not in _CLOSURE_KINDS:
            raise ValueError("issue closure: kind must be one of %s, got %r" % (_CLOSURE_KINDS, self.kind))
        if self.via_pr is not None and (not _is_int(self.via_pr) or self.via_pr < 1):
            raise ValueError("issue closure: via_pr must be a positive int, got %r" % (self.via_pr,))
        if self.kind == "pr":
            if self.pr is None or not _is_int(self.pr) or self.pr < 1:
                raise ValueError("issue closure: a 'pr' closure needs a positive pr")
            if self.sha is not None or self.via_pr is not None:
                raise ValueError("issue closure: a 'pr' closure takes no sha or via_pr")
        elif self.kind == "commit":
            if not isinstance(self.sha, str) or not _HEX_SHA.fullmatch(self.sha):
                raise ValueError("issue closure: a 'commit' closure needs a hex sha of 7 to 64 digits")
            if self.pr is not None:
                raise ValueError("issue closure: a 'commit' closure takes no pr")
        else:
            if self.pr is not None or self.sha is not None or self.via_pr is not None:
                raise ValueError("issue closure: an 'unknown' closure has no pr, sha or via_pr")

    def to_json(self) -> Dict[str, Any]:
        return {"version": 1, "issue": self.issue, "kind": self.kind, "pr": self.pr, "sha": self.sha,
                "via_pr": self.via_pr}

    @classmethod
    def from_json(cls, obj: Any) -> "IssueClosure":
        """Read a closure written by to_json. ValueError on anything malformed."""
        if not isinstance(obj, dict) or obj.get("version") != 1 or type(obj.get("version")) is not int:
            raise ValueError("issue closure: expected an object with version 1")
        issue, kind, pr, sha, via_pr = (obj.get(k) for k in ("issue", "kind", "pr", "sha", "via_pr"))
        if not _is_int(issue):
            raise ValueError("issue closure: issue must be an int")
        if not isinstance(kind, str):
            raise ValueError("issue closure: kind must be a string")
        if pr is not None and not _is_int(pr):
            raise ValueError("issue closure: pr must be null or an int")
        if via_pr is not None and not _is_int(via_pr):
            raise ValueError("issue closure: via_pr must be null or an int")
        if sha is not None and not isinstance(sha, str):
            raise ValueError("issue closure: sha must be null or a string")
        return cls(issue=issue, kind=kind, pr=pr, sha=sha, via_pr=via_pr)  # type: ignore[arg-type]


@dataclass(frozen=True)
class OpenItem:
    number: int
    title: str
    kind: Literal["issue", "pr"]


# A dependency line: 'Depends on' or 'Blocked by' (any case, colon optional), then nothing but issue references
# separated by commas, 'and' or '&', with an optional final period. Applied per line; see dependency_numbers.
DEPENDS = re.compile(r"^[ \t]*(?:depends[ \t]+on|blocked[ \t]+by)\b[ \t]*:?[ \t]*(#\d+(?:[ \t]*(?:(?:,|and|&)[ \t]*)?#\d+)*)[ \t]*\.?[ \t]*$",
                     re.IGNORECASE)
_DEPENDS = _DEPENDS_LINE = DEPENDS  # kept as aliases
# A line that starts with the keyword; group 1 is what follows the optional colon. Used to warn about near misses
# to DEPENDS. Looser about whitespace than DEPENDS (\s, so a non-breaking space is still noticed).
_KEYWORD_LINE = re.compile(r"^\s*(?:depends\s+on|blocked\s+by)\b\s*:?\s*(.*)$", re.IGNORECASE)


def dependency_numbers(body: str) -> Tuple[int, ...]:
    """The issue numbers named by whole dependency lines (DEPENDS) in an issue body, in order, without repeats.
    Lines inside code fences are skipped.

    This does not gate anything: deps.body_requirements is the one reader that does. This is only the strict
    whole-line check behind the near-miss warning and its tests."""
    found: List[int] = []
    for line in deps.lines_outside_fences(body):
        match = DEPENDS.fullmatch(line)
        if match:
            found += [int(n) for n in re.findall(r"#(\d+)", match.group(1))]
    return tuple(dict.fromkeys(found))


def dependency_near_misses(body: str) -> Tuple[str, ...]:
    """Lines outside fences that start with 'Depends on' or 'Blocked by' and name an issue, but are not a whole
    dependency line (see dependency_numbers). They are returned, stripped and in order, so the caller can warn that
    the line should be tidied; whether a line gates is decided by deps.body_requirements. A keyword with nothing
    after it, whose references start the next non-blank line, is returned joined with that line."""
    out: List[str] = []
    lines = deps.lines_outside_fences(body)
    for index, line in enumerate(lines):
        keyword = _KEYWORD_LINE.match(line)
        if not keyword or DEPENDS.fullmatch(line):
            continue
        if re.search(r"#\d+", line):
            out.append(line.strip())
        elif not keyword.group(1):
            following = next((later.strip() for later in lines[index + 1:] if later.strip()), "")
            if re.match(r"#\d+", following):
                out.append("%s %s" % (line.strip(), following))
    return tuple(out)


def _unread_near_misses(body: str) -> Tuple[str, ...]:
    """The near misses that `deps.body_requirements` (the one reader behind Issue.depends_on) does not read
    either, so a warning that a line was not read is true."""
    return tuple(line for line in dependency_near_misses(body) if not deps.body_requirements(line))


class Provider:
    name = ""

    def get_issue(self, number: int) -> Issue:
        """Get an issue by number. Returns the issue with its comments; only the plan stage reads them."""
        raise NotImplementedError

    def find_pr(self, branch: str) -> Optional[PullRequest]:
        raise NotImplementedError

    def open_pr(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        raise NotImplementedError

    def pr_state(self, number: int) -> str:
        raise NotImplementedError

    def create_issue(self, title: str, body: str, depends_on: Sequence[int] = ()) -> int:
        """File a new issue and return its number. Called for a follow-up a human chose to file, or one the review
        routing files on its own (scripts/flow3/steps/review_route.py)."""
        raise NotImplementedError

    def merge_pr(self, number: int, head_sha: str, title: str) -> None:
        raise NotImplementedError

    def merged_pr(self, number: int) -> Optional[str]:
        """The merge commit sha of the highest-numbered merged PR that closes the issue, or None when there is
        authoritatively none. Raises ProviderError when the lookup fails."""
        raise NotImplementedError

    def list_open(self, limit: int) -> List[OpenItem]:
        """Open issues, then open pull requests, at most `limit` of each. Titles only."""
        raise NotImplementedError

    def issue_states(self, numbers: Sequence[int]) -> Dict[int, str]:
        """{number: "open" | "closed"} for the given issue numbers, in one lookup. Numbers it cannot find
        are omitted. Raises ProviderError when the lookup itself fails."""
        raise NotImplementedError

    def list_followups(self, limit: int) -> List[Candidate]:
        """Up to `limit` open issues whose body carries a flow3 follow-up marker, with number, title and body.
        Raises ProviderError when the lookup fails."""
        raise NotImplementedError

    def list_recent_issues(self, limit: int) -> List[Candidate]:
        """The newest `limit` issues, open and closed, newest first, with bodies. It never uses the search index,
        which lags behind a new issue. Raises ProviderError when anything cannot be read: a caller uses this to
        decide whether an issue was already filed, so a partial answer must not look like "not filed"."""
        raise NotImplementedError

    def find_tracker(self) -> Optional[Candidate]:
        """The open issue whose body carries the low-severity tracker tag (scripts/flow3/low_tracker.py), the lowest
        number when several do; None when there is none. Raises ProviderError when the lookup fails."""
        raise NotImplementedError

    def edit_issue_body(self, number: int, body: str) -> None:
        """Replace the issue's body, keeping its title. Raises ProviderError when it fails."""
        raise NotImplementedError

    def sub_issues(self, number: int) -> list[int]:
        """The numbers of this issue's sub-issues in the same repository."""
        raise NotImplementedError

    def close_issue(self, number: int) -> None:
        """Close the issue."""
        raise NotImplementedError

    def add_sub_issue(self, parent: int, child: int) -> None:
        """Link `child` as a sub-issue of `parent` (same repository). Raises ProviderError when it fails."""
        raise NotImplementedError

    def blocked_by(self, number: int) -> List[int]:
        """The issue's native blocked-by links (same repo only). Raises ProviderError when the lookup fails."""
        raise NotImplementedError

    def issue_closures(self, numbers: Sequence[int]) -> Dict[int, Optional[IssueClosure]]:
        """One lookup for the given issues. A value of None means the issue is open; a closed issue always maps
        to an IssueClosure (kind 'unknown' when the closer cannot be identified). A number it cannot find is
        left out. Raises ProviderError when the lookup fails; a failure is never an empty result."""
        raise NotImplementedError

    def record_closure(self, closure: IssueClosure) -> bool:
        """Record the closer of a closed issue. A closer is written once and never overwritten.
        Returns True when this call wrote it, False when one was already there. Meant for an issue that is
        already closed: a record written while the issue is open is moved aside by a later close_issue on Local."""
        raise NotImplementedError

    def close_pr(self, number: int) -> CloseOutcome:
        """Close the pull request. It never closes a merged PR: 'merged' is returned for one. 'closed' means the
        PR is closed now; GitHub may return 'closed' for a PR that was already closed. 'already_closed' is
        returned when the PR was closed before this call and the provider can tell."""
        raise NotImplementedError


_CLOSES = re.compile(r"\bCloses\s+#(\d+)", re.IGNORECASE)


def _origin_dir(repo_root: Path) -> Path:
    url = gitops.git(["remote", "get-url", "origin"], repo_root, check=False)
    if not url:
        raise ProviderError("the repo has no origin remote")
    if url.startswith("file://"):
        url = url[len("file://"):]
    path = Path(url)
    if not path.is_absolute():
        path = repo_root / path
    if not path.is_dir():
        raise ProviderError("origin is not a local directory: %s" % url)
    return path.resolve()


class LocalProvider(Provider):
    name = "local"

    def __init__(self, origin: Path, repo: str) -> None:
        self.origin = origin
        self.repo = repo
        self.data = origin / "flow3"
        (self.data / "issues").mkdir(parents=True, exist_ok=True)
        (self.data / "prs").mkdir(parents=True, exist_ok=True)

    # -- issues ------------------------------------------------------------------------------
    def _issue_file(self, number: int) -> Path:
        return self.data / "issues" / ("%d.md" % number)

    def get_issue(self, number: int) -> Issue:
        path = self._issue_file(number)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise IssueNotFound("issue #%d not found" % number)
        except OSError as exc:
            raise ProviderError("issue #%d could not be read: %s" % (number, exc))
        first, _, rest = text.partition("\n")
        title = first[1:].strip() if first.startswith("#") else first.strip()
        closed = (self.data / "issues" / ("%d.closed" % number)).exists()
        return Issue(number=number, title=title, body=rest.strip("\n"),
                     state="closed" if closed else "open", depends_on=tuple(deps.body_requirements(rest)),
                     comments=self._comments(number), near_misses=_unread_near_misses(rest))

    def _comments(self, number: int) -> Tuple[IssueComment, ...]:
        """Comments from the optional `<number>.comments.json`: a list of author/association/created/body."""
        path = self.data / "issues" / ("%d.comments.json" % number)
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ()
        except (OSError, ValueError) as exc:
            raise ProviderError("issue #%d: its comments file is not readable JSON: %s" % (number, exc)) from exc
        if rows is None:
            return ()
        if not isinstance(rows, list):
            raise ProviderError("issue #%d: issue comments: got %s, not a list" % (number, type(rows).__name__))
        comments = [IssueComment(author=str(r.get("author") or "unknown"),
                                 association=str(r.get("association", "owner") or "").lower(),
                                 created=str(r.get("created") or ""), body=str(r.get("body") or ""))
                    for r in rows if isinstance(r, dict) and str(r.get("body") or "").strip()]
        # Sort oldest first by created, with undated rows keeping their file position
        # Sort key: (created or nearest-dated-row-before, index) where nearest-dated-row-before is "" at the start
        indexed = list(enumerate(comments))
        # First, build a map of nearest dated row before each row
        nearest_dated: List[str] = []
        last_created = ""
        for idx, comment in indexed:
            if comment.created:
                last_created = comment.created
            nearest_dated.append(last_created)

        def sort_key(item: Tuple[int, IssueComment]) -> Tuple[str, int]:
            idx = item[0]
            return (nearest_dated[idx], idx)

        sorted_indexed = sorted(indexed, key=sort_key)
        return tuple(c for _, c in sorted_indexed)

    def create_issue(self, title: str, body: str, depends_on: Sequence[int] = ()) -> int:
        with self._lock("issues"):
            nums = [int(p.stem) for p in (self.data / "issues").glob("*.md") if p.stem.isdigit()]
            number = max(nums) + 1 if nums else 1
            lines = ["# " + title.strip(), ""]
            if depends_on:
                lines += ["Depends on: " + ", ".join("#%d" % d for d in depends_on), ""]
            lines.append(body)
            atomic_write_text(self._issue_file(number), "\n".join(lines) + "\n")
        return number

    def issue_states(self, numbers: Sequence[int]) -> Dict[int, str]:
        """Closed when `<n>.closed` exists beside `<n>.md`, open otherwise; a number with no issue file is omitted."""
        out: Dict[int, str] = {}
        for n in dict.fromkeys(int(x) for x in numbers):
            if n > 0 and self._issue_file(n).is_file():
                out[n] = "closed" if (self.data / "issues" / ("%d.closed" % n)).exists() else "open"
        return out

    def blocked_by(self, number: int) -> List[int]:
        """From the optional `<number>.blockedby.json` (a JSON list of ints); [] without the file."""
        path = self.data / "issues" / ("%d.blockedby.json" % number)
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ProviderError("issue #%d: its blocked-by file is not readable JSON: %s" % (number, exc)) from exc
        if not isinstance(rows, list) or not all(type(n) is int for n in rows):
            raise ProviderError("issue #%d: its blocked-by file is not a list of numbers" % number)
        return list(rows)

    def sub_issues(self, number: int) -> List[int]:
        """From the optional `<number>.subissues.json` (a JSON list of ints); [] without the file."""
        path = self.data / "issues" / ("%d.subissues.json" % number)
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            raise ProviderError("issue #%d: its sub-issues file is not readable JSON: %s" % (number, exc)) from exc
        if not isinstance(rows, list) or not all(type(n) is int for n in rows):
            raise ProviderError("issue #%d: its sub-issues file is not a list of numbers" % number)
        return list(rows)

    def add_sub_issue(self, parent: int, child: int) -> None:
        """Append `child` to `<parent>.subissues.json` (created when missing; a child already there is not added twice)."""
        with self._lock("issues"):
            rows = self.sub_issues(parent)
            if child not in rows:
                path = self.data / "issues" / ("%d.subissues.json" % parent)
                atomic_write_text(path, json.dumps(rows + [int(child)]) + "\n")

    def close_issue(self, number: int) -> None:
        """Write `<number>.closed`. A closer left from an earlier close is moved aside first, so this close reads
        as an unknown closer and not as the earlier close's pull request."""
        if not (self.data / "issues" / ("%d.md" % number)).is_file():
            raise ProviderError("issue #%d not found" % number)
        with self._lock("closers"):
            if not self._closed_file(number).exists():
                try:
                    self._archive_closer(number)
                except OSError as exc:
                    raise ProviderError("issue #%d: could not move its closer file aside: %s" % (number, exc)) from exc
            try:
                self._closed_file(number).write_text("", encoding="utf-8")
            except OSError as exc:
                raise ProviderError("issue #%d: could not write its closed marker: %s" % (number, exc)) from exc

    # -- closers -----------------------------------------------------------------------------
    def _closer_file(self, number: int) -> Path:
        return self.data / "issues" / ("%d.closer.json" % number)

    def _closed_file(self, number: int) -> Path:
        return self.data / "issues" / ("%d.closed" % number)

    def _read_closer(self, number: int) -> Optional[IssueClosure]:
        path = self._closer_file(number)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            raise ProviderError("issue #%d: its closer file %s is not readable: %s" % (number, path, exc)) from exc
        try:
            closure = IssueClosure.from_json(json.loads(text))
        except ValueError as exc:
            raise ProviderError("issue #%d: its closer file %s is not a valid closure: %s" % (number, path, exc)) from exc
        if closure.issue != number:
            raise ProviderError("issue #%d: its closer file %s records issue #%d" % (number, path, closure.issue))
        return closure

    def issue_closures(self, numbers: Sequence[int]) -> Dict[int, Optional[IssueClosure]]:
        """None for an open issue; the recorded closure (or 'unknown') for a closed one; numbers with no issue file
        are left out. A corrupt closer file on a closed issue raises ProviderError."""
        out: Dict[int, Optional[IssueClosure]] = {}
        for n in dict.fromkeys(int(x) for x in numbers):
            if n <= 0 or not self._issue_file(n).is_file():
                continue
            if not self._closed_file(n).exists():
                out[n] = None
                continue
            closure = self._read_closer(n)
            out[n] = closure if closure is not None else IssueClosure(issue=n, kind="unknown")
        return out

    def _archive_closer(self, number: int) -> None:
        """Move the closer file aside to `<n>.closer.<stamp>.stale.json`. The caller holds the 'closers' lock."""
        path = self._closer_file(number)
        if not path.exists():
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        os.rename(str(path), str(path.parent / ("%d.closer.%s.stale.json" % (number, stamp))))

    def _write_closer(self, closure: IssueClosure) -> bool:
        """Write the closer atomically (temp file, then os.link, which never overwrites). The caller holds the
        'closers' lock; this method does not take it, because _Lock is not reentrant."""
        number = closure.issue
        path = self._closer_file(number)
        try:
            if path.exists():
                if self._closed_file(number).exists():
                    return False
                try:
                    existing: Optional[IssueClosure] = self._read_closer(number)
                except ProviderError:
                    existing = None  # a stale or corrupt record is moved aside below
                if existing == closure:
                    return False
                self._archive_closer(number)
            fd, tmp = tempfile.mkstemp(prefix=".closer-", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(closure.to_json(), indent=1) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                try:
                    os.link(tmp, str(path))
                except FileExistsError:
                    return False
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        except OSError as exc:
            raise ProviderError("issue #%d: could not write its closer file: %s" % (number, exc)) from exc
        return True

    def record_closure(self, closure: IssueClosure) -> bool:
        """Record the closer of a closed issue; True when this call wrote it. Never overwrites a record.
        Meant for an issue that is already closed: on Local, a record written while the issue is open is
        moved aside by a later close_issue, so record the closer after the close."""
        if not self._issue_file(closure.issue).is_file():
            raise ProviderError("issue #%d not found" % closure.issue)
        with self._lock("closers"):
            return self._write_closer(closure)

    def list_followups(self, limit: int) -> List[Candidate]:
        """Open issue files whose body carries a follow-up marker, newest first, at most `limit`. An issue file
        that cannot be read is skipped. `limit <= 0` returns an empty list."""
        out: List[Candidate] = []
        if limit <= 0:
            return out
        issues_dir = self.data / "issues"
        for n in sorted((int(p.stem) for p in issues_dir.glob("*.md") if p.stem.isdigit()), reverse=True):
            if (issues_dir / ("%d.closed" % n)).exists():
                continue
            try:
                first, _, rest = self._issue_file(n).read_text(encoding="utf-8").partition("\n")
            except OSError:
                continue
            if parse_marker(rest) is None:
                continue
            title = first[1:].strip() if first.startswith("#") else first.strip()
            out.append(Candidate(number=n, title=title, body=rest.strip("\n")))
            if len(out) >= limit:
                break
        return out

    def list_recent_issues(self, limit: int) -> List[Candidate]:
        """The newest `limit` issue files, open and closed."""
        issues_dir = self.data / "issues"
        out: List[Candidate] = []
        for n in sorted((int(p.stem) for p in issues_dir.glob("*.md") if p.stem.isdigit()), reverse=True)[:max(limit, 0)]:
            try:
                first, _, rest = self._issue_file(n).read_text(encoding="utf-8").partition("\n")
            except (OSError, UnicodeDecodeError) as exc:
                raise ProviderError("issue #%d could not be read: %s" % (n, exc)) from exc
            title = first[1:].strip() if first.startswith("#") else first.strip()
            out.append(Candidate(number=n, title=title, body=rest.strip("\n")))
        return out

    def find_tracker(self) -> Optional[Candidate]:
        """The lowest-numbered open issue file whose body is a tracker; an unreadable file is skipped."""
        issues_dir = self.data / "issues"
        for n in sorted(int(p.stem) for p in issues_dir.glob("*.md") if p.stem.isdigit()):
            if (issues_dir / ("%d.closed" % n)).exists():
                continue
            try:
                first, _, rest = self._issue_file(n).read_text(encoding="utf-8").partition("\n")
            except OSError:
                continue
            if low_tracker.is_tracker(rest):
                title = first[1:].strip() if first.startswith("#") else first.strip()
                return Candidate(number=n, title=title, body=rest.strip("\n"))
        return None

    def edit_issue_body(self, number: int, body: str) -> None:
        """Rewrite `<number>.md` as its first (title) line, a blank line, then the body."""
        with self._lock("issues"):
            path = self._issue_file(number)
            try:
                first = path.read_text(encoding="utf-8").partition("\n")[0]
            except OSError:
                raise ProviderError("issue #%d not found" % number)
            atomic_write_text(path, first + "\n\n" + body.strip("\n") + "\n")

    # -- pull requests -----------------------------------------------------------------------
    def list_open(self, limit: int) -> List[OpenItem]:
        """Up to `limit` open issues, then up to `limit` open pull requests, newest first.

        An issue file that cannot be read is skipped. `limit <= 0` returns an empty list.
        """
        if limit <= 0:
            return []
        out: List[OpenItem] = []
        issues_dir = self.data / "issues"
        nums = sorted((int(p.stem) for p in issues_dir.glob("*.md") if p.stem.isdigit()), reverse=True)
        for n in nums:
            if (issues_dir / ("%d.closed" % n)).exists():
                continue
            try:
                first = self._issue_file(n).read_text(encoding="utf-8").partition("\n")[0]
            except OSError:
                continue
            title = first[1:].strip() if first.startswith("#") else first.strip()
            out.append(OpenItem(number=n, title=title, kind="issue"))
            if len(out) >= limit:
                break
        prs: List[OpenItem] = []
        for n in sorted((int(p.stem) for p in (self.data / "prs").glob("*.json") if p.stem.isdigit()),
                        reverse=True):
            rec = read_json_object(self._pr_file(n))
            if rec and rec.get("state") == "open":
                prs.append(OpenItem(number=n, title=str(rec.get("title") or ""), kind="pr"))
                if len(prs) >= limit:
                    break
        return out + prs

    def _lock(self, name: str) -> "_Lock":
        return _Lock(self.data / ("." + name + ".lock"))

    def _pr_file(self, number: int) -> Path:
        return self.data / "prs" / ("%d.json" % number)

    def _read_pr(self, number: int) -> Dict[str, Any]:
        rec = read_json_object(self._pr_file(number))
        if rec is None:
            raise ProviderError("PR #%d not found" % number)
        return rec

    @staticmethod
    def _as_pr(rec: Dict[str, Any]) -> PullRequest:
        return PullRequest(number=int(rec["number"]), url=str(rec["url"]), branch=str(rec["branch"]),
                           base=str(rec["base"]), state=str(rec["state"]))

    def _branch_tip(self, branch: str) -> str:
        return gitops.git(["rev-parse", "--verify", "--quiet", "refs/heads/" + branch], self.origin,
                          check=False)

    def open_pr(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        if not self._branch_tip(branch):
            raise ProviderError("branch %r is not on the remote; push it first" % branch)
        with self._lock("prs"):
            nums = [int(p.stem) for p in (self.data / "prs").glob("*.json") if p.stem.isdigit()]
            number = max(nums) + 1 if nums else 1
            rec = {"number": number, "url": "local://%s/pr/%d" % (self.repo, number), "branch": branch,
                   "base": base, "title": title, "body": body, "state": "open"}
            atomic_write_text(self._pr_file(number), json.dumps(rec, indent=1) + "\n")
        return self._as_pr(rec)

    def find_pr(self, branch: str) -> Optional[PullRequest]:
        found: Optional[Dict[str, Any]] = None
        for path in sorted((self.data / "prs").glob("*.json"), key=lambda p: int(p.stem)):
            rec = read_json_object(path)
            if rec and rec.get("branch") == branch and rec.get("state") in ("open", "merged"):
                found = rec
        return self._as_pr(found) if found else None

    def _save_pr(self, rec: Dict[str, Any]) -> None:
        """Write a PR record. The caller holds the 'prs' lock (or is the only writer)."""
        try:
            atomic_write_text(self._pr_file(int(rec["number"])), json.dumps(rec, indent=1) + "\n")
        except OSError as exc:
            raise ProviderError("PR #%s: could not write its record: %s" % (rec.get("number"), exc)) from exc

    def pr_state(self, number: int) -> str:
        """The PR's state. A landed branch (or a merge commit recorded before the push that is now on base)
        is marked merged. On a merged PR whose issue closing is still pending, the first attempt raises
        ProviderError, while a retry prints one line to stderr and still returns 'merged'.

        This does not take the per-PR lock, because close_pr calls it while holding that lock."""
        rec = self._read_pr(number)
        if rec["state"] == "open" and (self._landed(str(rec["branch"]), str(rec["base"]))
                                       or self._merge_commit_landed(rec)):
            # the repo's own merge command pushed the branch's commits to base, or merge_pr pushed and then
            # stopped before recording it: that is a merge
            self._mark_merged(rec)
        elif rec["state"] == "merged" and rec.get("closes_pending"):
            # an earlier merge recorded the PR as merged but failed before closing every issue; this retries it.
            # The PR is merged either way, so a failure here is reported and the state is still 'merged'.
            try:
                self._finish_closes(rec)
            except (ProviderError, OSError) as exc:
                print("flow3: PR #%d is merged; closing its issues is still pending: %s" % (number, exc),
                      file=sys.stderr)
        return str(rec["state"])

    def _landed(self, branch: str, base: str) -> bool:
        tip, base_tip = self._branch_tip(branch), self._branch_tip(base)
        if not tip or not base_tip:
            return False
        done = subprocess.run(["git", "merge-base", "--is-ancestor", tip, base_tip], cwd=str(self.origin),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return done.returncode == 0

    def _merge_commit_landed(self, rec: Dict[str, Any]) -> bool:
        """True when the record's temporary `merge_commit` is a commit on base: merge_pr pushed it and died
        before recording the merge. A commit that was never pushed is not on base, so the PR stays open."""
        sha = rec.get("merge_commit")
        if not isinstance(sha, str) or not sha:
            return False
        base_tip = self._branch_tip(str(rec["base"]))
        if not base_tip:
            return False
        done = subprocess.run(["git", "merge-base", "--is-ancestor", sha, base_tip], cwd=str(self.origin),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return done.returncode == 0

    def close_pr(self, number: int) -> CloseOutcome:
        """Close a PR unless it is already merged or closed. It never closes a merged PR.

        Holds the per-PR lock ('merge-<n>') for its whole body, so a merge_pr of the same PR is either finished
        first (this returns 'merged') or waits until this call has closed the PR (the merge then refuses).
        pr_state runs first so a landed branch counts as merged (and is marked so). The re-read under the
        'prs' lock keeps a record already written as merged from being overwritten.
        """
        with self._lock("merge-%d" % number):
            state = self.pr_state(number)
            if state == "merged":
                return "merged"
            if state == "closed":
                return "already_closed"
            with self._lock("prs"):
                rec = self._read_pr(number)
                if rec["state"] == "merged":
                    return "merged"
                if rec["state"] == "closed":
                    return "already_closed"
                rec["state"] = "closed"
                self._save_pr(rec)
                return "closed"

    def _mark_merged(self, rec: Dict[str, Any]) -> None:
        """Record the PR as merged and close its issues. The record is re-read under 'prs' rather than written
        from the caller's copy, so a state written meanwhile is kept; the caller's dict is refreshed in place.
        Raises ProviderError when the merge is recorded but closing the issues failed (see _finish_closes)."""
        num = int(rec["number"])
        try:
            with self._lock("prs"):
                cur = self._read_pr(num)
                if cur["state"] == "open":
                    cur["state"] = "merged"
                    # kept for merged_pr: merge_commit is temporary, and a branch the repo's own command landed has none
                    cur["merge_sha"] = (str(cur["merge_commit"]) if self._merge_commit_landed(cur)
                                        else self._branch_tip(str(cur["branch"])))
                    cur["closes_pending"] = True
                    self._save_pr(cur)
                rec.clear()
                rec.update(cur)
        except (ProviderError, OSError) as exc:
            raise ProviderError("PR #%d: its commits are already on %s, but recording the merge failed: %s. "
                                "Do not merge again; fix the cause and re-run, and the merge is recorded."
                                % (num, rec.get("base"), exc)) from exc
        if rec["state"] == "merged" and rec.get("closes_pending"):
            self._finish_closes(rec)

    def _finish_closes(self, rec: Dict[str, Any]) -> None:
        """Record a 'pr' closer and the .closed marker for each existing issue the PR's body closes.

        Progress is kept per issue in the temporary `closes_done` key, and every step re-reads the PR record
        under 'closers' (taken before 'prs', always). Stops when `closes_pending` is gone. An issue that is
        already closed (a `.closed` file exists) is skipped: it was closed before this PR, so this PR is not
        its closer. A reopened issue is not closed again by a retry. Any failed write raises ProviderError;
        `closes_pending` stays set, so the next pr_state call retries. The message says the PR is merged."""
        num = int(rec["number"])
        nums = list(dict.fromkeys(int(n) for n in _CLOSES.findall(str(rec.get("body", "")))))
        try:
            for n in nums:
                if not self._issue_file(n).exists():
                    continue
                with self._lock("closers"):
                    cur = self._read_pr(num)
                    if not cur.get("closes_pending"):
                        rec.clear()
                        rec.update(cur)
                        return
                    if n in (cur.get("closes_done") or []):
                        continue
                    if self._closed_file(n).exists():
                        # Closed before this merge: not this PR's closer, but recorded as done so a later
                        # retry does not close it again after a reopen.
                        with self._lock("prs"):
                            cur = self._read_pr(num)
                            cur["closes_done"] = list(dict.fromkeys(list(cur.get("closes_done") or []) + [n]))
                            self._save_pr(cur)
                        continue
                    self._write_closer(IssueClosure(issue=n, kind="pr", pr=num))
                    try:
                        atomic_write_text(self._closed_file(n), "")
                    except OSError as exc:
                        raise ProviderError("issue #%d: could not write its closed marker: %s" % (n, exc)) from exc
                    with self._lock("prs"):
                        cur = self._read_pr(num)
                        cur["closes_done"] = list(dict.fromkeys(list(cur.get("closes_done") or []) + [n]))
                        self._save_pr(cur)
            with self._lock("prs"):
                cur = self._read_pr(num)
                for key in ("closes_pending", "closes_done", "merge_commit"):
                    cur.pop(key, None)
                self._save_pr(cur)
                rec.clear()
                rec.update(cur)
        except (ProviderError, OSError) as exc:
            raise ProviderError("PR #%d is merged, but closing its issues failed: %s. Do not merge again; fix "
                                "the cause and re-run, and the closing is retried." % (num, exc)) from exc

    def merged_pr(self, number: int) -> Optional[str]:
        """Scan the PR records for merged ones whose body closes the issue; the highest-numbered wins."""
        best: Optional[Dict[str, Any]] = None
        for path in sorted((self.data / "prs").glob("*.json"), key=lambda p: int(p.stem) if p.stem.isdigit() else 0):
            if not path.stem.isdigit():
                continue
            rec = read_json_object(path)
            if not rec or rec.get("state") != "merged":
                continue
            if number in [int(n) for n in _CLOSES.findall(str(rec.get("body") or ""))]:
                best = rec
        if best is None:
            return None
        sha = best.get("merge_sha")
        if not sha:
            raise ProviderError("PR #%d was merged before merge shas were recorded" % int(best["number"]))
        return str(sha)

    def merge_pr(self, number: int, head_sha: str, title: str) -> None:
        """Squash-merge the PR into its base and record it. Holds the per-PR lock ('merge-<n>') from the state
        read through _mark_merged, so close_pr cannot interleave. The 'prs' lock is not held during the clone or
        push. The squash commit is saved as `merge_commit` before the push, so a merge that stops after the push
        is still seen as merged by pr_state. Raises ProviderError when the merge landed but closing its issues
        failed; the message says the PR is merged."""
        with self._lock("merge-%d" % number):
            rec = self._read_pr(number)
            if rec["state"] != "open":
                raise ProviderError("PR #%d is %s, not open" % (number, rec["state"]))
            branch, base = str(rec["branch"]), str(rec["base"])
            tip = self._branch_tip(branch)
            if tip != head_sha:
                raise ProviderError("head moved: remote %s is at %s, expected %s"
                                    % (branch, tip[:10] or "(missing)", head_sha[:10]))
            with scratch.scratch_dir("flow3-merge-", sweep_first=False) as tmp:
                clone = tmp / "clone"
                gitops.git(["clone", "--quiet", str(self.origin), str(clone)], tmp)
                gitops.git(["config", "user.name", "flow3"], clone)
                gitops.git(["config", "user.email", "flow3@example.invalid"], clone)
                gitops.git(["checkout", "--quiet", "-B", base, "origin/" + base], clone)
                try:
                    gitops.git(["merge", "--squash", "origin/" + branch], clone)
                except gitops.GitError as exc:
                    raise BaseMoved("the branch no longer applies cleanly to %s: %s" % (base, exc))
                try:
                    gitops.git(["commit", "-q", "-m", title], clone)
                except gitops.GitError as exc:
                    raise ProviderError("nothing to merge from %s: %s" % (branch, exc))
                sha = gitops.git(["rev-parse", "HEAD"], clone).strip()
                try:
                    with self._lock("prs"):
                        cur = self._read_pr(number)
                        cur["merge_commit"] = sha
                        self._save_pr(cur)
                except OSError as exc:
                    raise ProviderError("PR #%d: could not record its merge commit: %s" % (number, exc)) from exc
                try:
                    gitops.git(["push", "--quiet", "origin", "%s:%s" % (base, base)], clone)
                except gitops.GitError as exc:
                    raise BaseMoved("push to %s was rejected, base moved: %s" % (base, exc))
                gitops.git(["push", "--quiet", "origin", "--delete", branch], clone, check=False)
            self._mark_merged(rec)


# -- GitHub ----------------------------------------------------------------------------------

_GH_URL = re.compile(r"^(?:https?://[^/]+/|ssh://[^/]+/|[\w.-]+@[^:/]+:|git://[^/]+/)"
                     r"(?P<owner>[\w.-]+)/(?P<name>[\w.-]+?)(?:\.git)?/?$")
_BASE_MOVED = re.compile(r"head branch was modified|base branch was modified|match-head-commit|"
                         r"not mergeable|merge conflict|out of date|behind", re.IGNORECASE)
_PR_NUMBER = re.compile(r"/pull/(\d+)")
_GH_TIMEOUT_SECS = 120
_GH_STATES_TIMEOUT_SECS = 20  # issue_states runs inside every Tower tick; a hang must not stall it long


def parse_remote_url(url: str) -> str:
    """`owner/name` from an https, ssh:// or scp-style remote url. Raises ProviderError otherwise."""
    match = _GH_URL.match(url.strip())
    if not match:
        raise ProviderError("cannot read owner/name from the origin url: %r" % url)
    return "%s/%s" % (match.group("owner"), match.group("name"))


class GithubProvider(Provider):
    """The GitHub provider: every call is one `gh` run with `-R owner/name` and JSON output."""

    name = "github"

    def __init__(self, slug: str, gh_bin: Optional[str] = None, base: Optional[str] = None) -> None:
        self.slug = slug
        self.base = base or None
        self.gh_bin = gh_bin or os.environ.get("FLOW3_GH_BIN") or "gh"
        # The timeout of get_issue. Start lowers it for its own reads; every other caller keeps _GH_TIMEOUT_SECS.
        self.read_timeout_secs: float = _GH_TIMEOUT_SECS

    def _gh(self, args: List[str], timeout: Optional[float] = None) -> str:
        argv = [self.gh_bin] + args + ["-R", self.slug]
        try:
            proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=_GH_TIMEOUT_SECS if timeout is None else timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError("gh %s could not run: %s" % (" ".join(args[:2]), exc))
        if proc.returncode != 0:
            raise ProviderError("gh %s failed (exit %d): %s" % (
                " ".join(args[:2]), proc.returncode, proc.stderr.decode("utf-8", "replace").strip()))
        return proc.stdout.decode("utf-8", "replace")

    def _json(self, args: List[str], timeout: Optional[float] = None) -> Any:
        text = self._gh(args, timeout)
        try:
            return json.loads(text)
        except ValueError:
            raise ProviderError("gh %s returned something that is not JSON" % " ".join(args[:2]))

    def _gh_raw(self, args: List[str], timeout: float) -> "subprocess.CompletedProcess[bytes]":
        """Run a raw gh command with an explicit timeout. ProviderError when it cannot run; the caller judges
        the exit status, because `gh api graphql` exits non-zero beside usable partial data."""
        try:
            return subprocess.run([self.gh_bin] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError("gh %s could not run: %s" % (" ".join(args[:2]), exc))

    @staticmethod
    def _as_pr(rec: Dict[str, Any]) -> PullRequest:
        return PullRequest(number=int(rec["number"]), url=str(rec.get("url") or ""),
                           branch=str(rec.get("headRefName") or ""), base=str(rec.get("baseRefName") or ""),
                           state=str(rec.get("state") or "").lower())

    def get_issue(self, number: int) -> Issue:
        try:
            rec = self._json(["issue", "view", str(number), "--json", "number,title,body,state,comments"],
                             timeout=self.read_timeout_secs)
        except ProviderError as exc:
            # Only GitHub saying this number does not exist; any other failure is a failed read.
            missing = r"could not resolve to an (?:issue or pull request|issue) with the number of %d\b" % number
            if re.search(missing, str(exc), re.IGNORECASE):
                raise IssueNotFound("issue #%d not found" % number) from exc
            raise
        if not isinstance(rec, dict):
            raise ProviderError("issue #%d: unexpected gh output" % number)
        body = str(rec.get("body") or "")
        return Issue(number=int(rec.get("number") or number), title=str(rec.get("title") or ""), body=body,
                     state=str(rec.get("state") or "").lower(), depends_on=tuple(deps.body_requirements(body)),
                     comments=self._as_comments(rec.get("comments")),
                     near_misses=_unread_near_misses(body))

    def blocked_by(self, number: int) -> List[int]:
        """GitHub's issue dependencies. A blocker in another repository is left out."""
        return self._linked_issues(number, "dependencies/blocked_by", "blocked_by")

    def sub_issues(self, number: int) -> List[int]:
        """GitHub's sub-issues. One in another repository is left out."""
        return self._linked_issues(number, "sub_issues", "sub_issues")

    def close_issue(self, number: int) -> None:
        argv = [self.gh_bin, "issue", "close", str(number), "-R", self.slug]
        try:
            proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=_GH_STATES_TIMEOUT_SECS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError("gh issue close could not run: %s" % exc)
        if proc.returncode != 0:
            raise ProviderError("gh issue close failed (exit %d): %s" % (
                proc.returncode, proc.stderr.decode("utf-8", "replace").strip()[:300]))

    def edit_issue_body(self, number: int, body: str) -> None:
        """`gh issue edit <n> --body-file -` with the body on stdin, never as an argument."""
        argv = [self.gh_bin, "issue", "edit", str(number), "--body-file", "-", "-R", self.slug]
        try:
            proc = subprocess.run(argv, input=body.encode("utf-8"), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=_GH_STATES_TIMEOUT_SECS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError("gh issue edit could not run: %s" % exc)
        if proc.returncode != 0:
            raise ProviderError("gh issue edit failed (exit %d): %s" % (
                proc.returncode, proc.stderr.decode("utf-8", "replace").strip()[:300]))

    def _api(self, args: List[str], what: str) -> str:
        """Run `gh api <args>` (no `-R`: `gh api` takes none) the way close_issue runs gh; stdout, or ProviderError."""
        try:
            proc = subprocess.run([self.gh_bin, "api"] + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=_GH_STATES_TIMEOUT_SECS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError("gh api %s could not run: %s" % (what, exc))
        if proc.returncode != 0:
            raise ProviderError("gh api %s failed (exit %d): %s" % (
                what, proc.returncode, proc.stderr.decode("utf-8", "replace").strip()[:300]))
        return proc.stdout.decode("utf-8", "replace")

    def add_sub_issue(self, parent: int, child: int) -> None:
        """Look up the child's id, then POST it to the parent's sub_issues list."""
        raw = self._api(["repos/%s/issues/%d" % (self.slug, child), "--jq", ".id"], "issue id").strip()
        if not raw.isdigit():
            raise ProviderError("gh api issue id: issue #%d returned no numeric id" % child)
        self._api(["-X", "POST", "repos/%s/issues/%d/sub_issues" % (self.slug, parent),
                   "-F", "sub_issue_id=%s" % raw], "sub_issues")

    def _linked_issues(self, number: int, endpoint: str, what: str) -> List[int]:
        """The same-repo issue numbers an issue's list endpoint returns. `gh api` takes no `-R`."""
        argv = [self.gh_bin, "api", "repos/%s/issues/%d/%s" % (self.slug, number, endpoint), "--paginate"]
        try:
            proc = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=_GH_STATES_TIMEOUT_SECS)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderError("gh api %s could not run: %s" % (what, exc))
        if proc.returncode != 0:
            raise ProviderError("gh api %s failed (exit %d): %s" % (
                what, proc.returncode, proc.stderr.decode("utf-8", "replace").strip()[:300]))
        try:
            rows = json.loads(proc.stdout.decode("utf-8", "replace"))
        except ValueError:
            rows = None
        if not isinstance(rows, list):
            raise ProviderError("gh api %s returned something that is not a JSON list" % what)
        mine = "/repos/" + self.slug.lower()
        return [r["number"] for r in rows if isinstance(r, dict) and type(r.get("number")) is int
                and str(r.get("repository_url") or mine).lower().endswith(mine)]

    def issue_states(self, numbers: Sequence[int]) -> Dict[int, str]:
        """One `gh api graphql` call for all numbers (an issue or a pull request by that number; a merged or
        closed pull request reads as closed). A number GitHub does not know is omitted. No call for no numbers.

        `gh api` takes no `-R`, so the owner and name go in as query variables. GitHub answers a missing
        number with an error beside partial data; that data is still used. ProviderError when gh cannot run,
        or exits non-zero without usable data. Issue numbers outside 1..2147483647 are ignored.
        """
        nums = [n for n in dict.fromkeys(int(x) for x in numbers) if 1 <= n <= 2147483647]
        if not nums:
            return {}
        owner, _, name = self.slug.partition("/")
        fields = " ".join("i%d: issueOrPullRequest(number: %d) { ... on Issue { state } ... on PullRequest { state } }"
                          % (n, n) for n in nums)
        query = "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { %s } }" % fields
        proc = self._gh_raw(["api", "graphql", "-f", "query=" + query, "-f", "owner=" + owner,
                               "-f", "name=" + name], _GH_STATES_TIMEOUT_SECS)  # -f: raw strings
        try:
            doc = json.loads(proc.stdout.decode("utf-8", "replace"))
        except ValueError:
            doc = None
        repo = (doc.get("data") or {}).get("repository") if isinstance(doc, dict) else None
        if not isinstance(repo, dict):
            raise ProviderError("gh api graphql failed (exit %d): %s" % (
                proc.returncode, proc.stderr.decode("utf-8", "replace").strip()[:300]))
        out: Dict[int, str] = {}
        for n in nums:
            node = repo.get("i%d" % n)
            state = str(node.get("state") or "").lower() if isinstance(node, dict) else ""
            if state == "open":
                out[n] = "open"
            elif state in ("closed", "merged"):
                out[n] = "closed"
        return out

    def merged_pr(self, number: int) -> Optional[str]:
        """One `gh api graphql` call. For a pull request number: its own merge commit sha when it is merged, else None.
        For an issue: the merge commit sha of the highest-numbered merged pull request of this repository that
        closes it, or None (pull requests from another repository are ignored). When the configured base is
        known, the pull requests merged into that base are preferred; only when none of them landed there is
        the highest-numbered merged one of this repository used. ProviderError when gh cannot run,
        exits without usable data, or the number is missing from the reply (#1197)."""
        owner, _, name = self.slug.partition("/")
        query = ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
                 "issueOrPullRequest(number: %d) { __typename "
                 "... on PullRequest { merged mergeCommit { oid } } "
                 "... on Issue { closedByPullRequestsReferences(first: 20, includeClosedPrs: true) { nodes { number "
                 "merged baseRefName mergeCommit { oid } repository { nameWithOwner } } } } } } }" % number)
        proc = self._gh_raw(["api", "graphql", "-f", "query=" + query, "-f", "owner=" + owner,
                             "-f", "name=" + name], _GH_STATES_TIMEOUT_SECS)  # -f: raw strings
        try:
            doc = json.loads(proc.stdout.decode("utf-8", "replace"))
        except ValueError:
            doc = None
        repo = (doc.get("data") or {}).get("repository") if isinstance(doc, dict) else None
        node = repo.get("issueOrPullRequest") if isinstance(repo, dict) else None
        if not isinstance(node, dict):
            raise ProviderError("gh api graphql for #%d failed (exit %d): %s" % (
                number, proc.returncode, proc.stderr.decode("utf-8", "replace").strip()[:300]))
        if node.get("__typename") == "PullRequest":
            if node.get("merged") is not True:
                return None
            commit = node.get("mergeCommit")
            oid = commit.get("oid") if isinstance(commit, dict) else None
            if not oid:
                raise ProviderError("PR #%d is merged but GitHub gave no merge commit" % number)
            return str(oid)
        refs = node.get("closedByPullRequestsReferences")
        nodes = refs.get("nodes") if isinstance(refs, dict) else None
        if not isinstance(nodes, list):
            raise ProviderError("gh api graphql for issue #%d: unexpected reply" % number)
        same_repo = self.slug.lower()
        merged = [n for n in nodes if isinstance(n, dict) and n.get("merged") is True
                  and type(n.get("number")) is int
                  and isinstance(n.get("repository"), dict)
                  and str(n["repository"].get("nameWithOwner") or "").lower() == same_repo]
        if self.base:
            on_base = [n for n in merged if str(n.get("baseRefName") or "") == self.base]
            if on_base:
                merged = on_base
        if not merged:
            return None
        best = max(merged, key=lambda n: n["number"])
        commit = best.get("mergeCommit")
        oid = commit.get("oid") if isinstance(commit, dict) else None
        if not oid:
            raise ProviderError("PR #%d is merged but GitHub gave no merge commit" % best["number"])
        return str(oid)

    def issue_closures(self, numbers: Sequence[int]) -> Dict[int, Optional[IssueClosure]]:
        """One `gh api graphql` call for all numbers: the closer of each closed issue, from its last ClosedEvent.
        None for an open issue; a number GitHub does not know as an issue is omitted; no call for no numbers.

        A closer that is not a pull request or a commit, or a missing one, gives kind 'unknown'. Owner and name
        go in as query variables. ProviderError when gh cannot run, the JSON is invalid, the repository is
        missing, or a graphql error other than NOT_FOUND is reported.
        """
        nums = [n for n in dict.fromkeys(int(x) for x in numbers) if 1 <= n <= 2147483647]
        if not nums:
            return {}
        owner, _, name = self.slug.partition("/")
        fields = " ".join(
            "i%d: issue(number: %d) { state timelineItems(itemTypes: [CLOSED_EVENT], last: 1) { nodes { "
            "... on ClosedEvent { closer { __typename ... on PullRequest { number repository { nameWithOwner } } "
            "... on Commit { oid repository { nameWithOwner } associatedPullRequests(first: 1) { nodes { number "
            "repository { nameWithOwner } } } } } } } } }" % (n, n) for n in nums)
        query = ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { nameWithOwner %s } }"
                 % fields)
        proc = self._gh_raw(["api", "graphql", "-f", "query=" + query, "-f", "owner=" + owner,
                             "-f", "name=" + name], _GH_STATES_TIMEOUT_SECS)  # -f: raw strings
        stderr = proc.stderr.decode("utf-8", "replace").strip()[:300]
        try:
            doc = json.loads(proc.stdout.decode("utf-8", "replace"))
        except ValueError:
            raise ProviderError("gh api graphql returned something that is not JSON: %s" % stderr)
        if not isinstance(doc, dict):
            raise ProviderError("gh api graphql returned something that is not a JSON object: %s" % stderr)
        repo = (doc.get("data") or {}).get("repository") if isinstance(doc.get("data"), dict) else None
        if not isinstance(repo, dict):
            raise ProviderError("gh api graphql failed (exit %d): %s" % (proc.returncode, stderr))
        errors = doc.get("errors")
        if isinstance(errors, list) and any(
                not (isinstance(e, dict) and e.get("type") == "NOT_FOUND") for e in errors):
            raise ProviderError("gh api graphql reported an error: %s" % stderr)
        # The repository's current name: GitHub reports the new one after a rename or transfer, while the slug
        # comes from the origin url and may still be the old one.
        current = repo.get("nameWithOwner")
        here = current if isinstance(current, str) and current else self.slug
        out: Dict[int, Optional[IssueClosure]] = {}
        for n in nums:
            node = repo.get("i%d" % n)
            if not isinstance(node, dict):
                continue
            state = node.get("state")
            if state == "OPEN":
                out[n] = None
            elif state == "CLOSED":
                out[n] = self._closure_from_node(n, node, here)
            else:
                raise ProviderError("issue #%d: GitHub reported state %r, not OPEN or CLOSED" % (n, state))
        return out

    @staticmethod
    def _foreign(obj: Dict[str, Any], here: str) -> bool:
        """True when a PR, commit or associated PR names another repository than `here` (the queried repository's
        current nameWithOwner, compared case-insensitively). Only a present, different nameWithOwner counts; a
        node without one is treated as this repository."""
        repo = obj.get("repository")
        name = repo.get("nameWithOwner") if isinstance(repo, dict) else None
        return isinstance(name, str) and name.lower() != here.lower()

    def _closure_from_node(self, n: int, node: Dict[str, Any], here: str) -> IssueClosure:
        """The closer of the last ClosedEvent in a graphql issue node; kind 'unknown' when it cannot be read,
        or when the closer is a pull request or commit in another repository than `here` (its number would name
        an unrelated item here)."""
        unknown = IssueClosure(issue=n, kind="unknown")
        timeline = node.get("timelineItems")
        nodes = timeline.get("nodes") if isinstance(timeline, dict) else None
        if not isinstance(nodes, list) or not nodes:
            return unknown
        last = nodes[-1]
        closer = last.get("closer") if isinstance(last, dict) else None
        if not isinstance(closer, dict):
            return unknown
        kind = closer.get("__typename")
        try:
            if kind == "PullRequest" and type(closer.get("number")) is int:
                if self._foreign(closer, here):
                    return unknown
                return IssueClosure(issue=n, kind="pr", pr=closer["number"])
            if kind == "Commit" and isinstance(closer.get("oid"), str):
                if self._foreign(closer, here):
                    return unknown
                assoc = closer.get("associatedPullRequests")
                pr_nodes = assoc.get("nodes") if isinstance(assoc, dict) else None
                via: Optional[int] = None
                if isinstance(pr_nodes, list) and pr_nodes and isinstance(pr_nodes[0], dict) \
                        and type(pr_nodes[0].get("number")) is int and not self._foreign(pr_nodes[0], here):
                    via = pr_nodes[0]["number"]
                return IssueClosure(issue=n, kind="commit", sha=closer["oid"].lower(), via_pr=via)
        except ValueError:
            pass
        return unknown

    def record_closure(self, closure: IssueClosure) -> bool:
        """GitHub's timeline is the record of who closed an issue, so nothing is written here. Always False,
        and no gh call is made."""
        return False

    def close_pr(self, number: int) -> CloseOutcome:
        """Close a pull request with `gh pr close`. gh is believed to exit 0 for a pull request that is already
        closed, so 'closed' means closed now, not necessarily closed by this call. When gh fails, the state is
        re-read: 'closed' gives 'already_closed', 'merged' gives 'merged', and anything else, including a failed
        re-check, re-raises the original error. The warning text gh prints is not parsed."""
        try:
            self._gh(["pr", "close", str(number)])
            return "closed"
        except ProviderError as exc:
            try:
                state = self.pr_state(number)
            except ProviderError as recheck:
                raise exc from recheck
            if state == "closed":
                return "already_closed"
            if state == "merged":
                return "merged"
            raise exc

    def create_issue(self, title: str, body: str, depends_on: Sequence[int] = ()) -> int:
        text = body
        if depends_on:
            text = "Depends on: " + ", ".join("#%d" % d for d in depends_on) + "\n\n" + body
        url = self._gh(["issue", "create", "--title", title.strip(), "--body", text]).strip().splitlines()[-1:]
        tail = url[0].rstrip("/").rsplit("/", 1)[-1] if url else ""
        if not tail.isdigit():
            raise ProviderError("gh issue create did not return an issue URL")
        return int(tail)

    @staticmethod
    def _as_comments(rows: Any) -> Tuple[IssueComment, ...]:
        """
        gh's `comments` field, oldest first; hidden (minimized) and empty comments are left out.
        rows is None (key absent or null) means no comments; a present value that is not a list raises ProviderError.
        """
        if rows is None:
            return ()
        if not isinstance(rows, list):
            raise ProviderError("issue comments: gh returned %s, not a list" % type(rows).__name__)
        out: List[IssueComment] = []
        for row in rows:
            if not isinstance(row, dict) or row.get("isMinimized"):
                continue
            text = str(row.get("body") or "")
            if not text.strip():
                continue
            who = row.get("author")
            login = who.get("login") if isinstance(who, dict) else None
            out.append(IssueComment(author=str(login or "unknown"),
                                    association=str(row.get("authorAssociation") or "").lower(),
                                    created=str(row.get("createdAt") or ""), body=text))
        return tuple(sorted(out, key=lambda c: c.created))

    def find_pr(self, branch: str) -> Optional[PullRequest]:
        rows = self._json(["pr", "list", "--head", branch, "--state", "all", "--limit", "20", "--json",
                           "number,url,headRefName,baseRefName,state"])
        prs = [self._as_pr(r) for r in rows if isinstance(r, dict) and r.get("headRefName") == branch]
        for wanted in ("open", "merged"):
            hits = sorted((p for p in prs if p.state == wanted), key=lambda p: p.number)
            if hits:
                return hits[-1]
        return None

    def open_pr(self, branch: str, base: str, title: str, body: str) -> PullRequest:
        fd, tmp = tempfile.mkstemp(prefix="flow3-pr-", suffix=".md")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(body)
            out = self._gh(["pr", "create", "--head", branch, "--base", base, "--title", title,
                            "--body-file", tmp])
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        match = _PR_NUMBER.search(out)
        if not match:
            raise ProviderError("gh pr create did not print a pull request url: %r" % out.strip()[:200])
        url = match.group(0)
        found = re.search(r"\S*" + re.escape(url), out)
        return PullRequest(number=int(match.group(1)), url=found.group(0) if found else url,
                           branch=branch, base=base, state="open")

    def pr_state(self, number: int) -> str:
        rec = self._json(["pr", "view", str(number), "--json", "state"])
        if not isinstance(rec, dict) or not rec.get("state"):
            raise ProviderError("PR #%d: unexpected gh output" % number)
        return str(rec["state"]).lower()

    def merge_pr(self, number: int, head_sha: str, title: str) -> None:
        try:
            self._gh(["pr", "merge", str(number), "--squash", "--match-head-commit", head_sha,
                      "--subject", title])
        except ProviderError as exc:
            if _BASE_MOVED.search(str(exc)):
                raise BaseMoved(str(exc))
            raise

    def list_followups(self, limit: int) -> List[Candidate]:
        """One `gh issue list` search for open issues whose body names the follow-up marker; rows whose body
        holds no readable marker, or no positive integer `number`, are skipped. `limit <= 0` calls nothing."""
        if limit <= 0:
            return []
        rows = self._json(["issue", "list", "--state", "open", "--search", "flow3-followup in:body",
                           "--json", "number,title,body", "--limit", str(limit)])
        if not isinstance(rows, list):
            raise ProviderError("gh issue list: unexpected gh output")
        out: List[Candidate] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            number = row.get("number")
            if type(number) is not int or number <= 0:
                continue
            body = str(row.get("body") or "")
            if parse_marker(body) is not None:
                out.append(Candidate(number=number, title=str(row.get("title") or ""), body=body))
        return out

    def list_recent_issues(self, limit: int) -> List[Candidate]:
        """One `gh issue list` for issues in any state, newest first; a malformed row raises."""
        if limit <= 0:
            return []
        rows = self._json(["issue", "list", "--state", "all", "--json", "number,title,body", "--limit", str(limit)])
        if not isinstance(rows, list):
            raise ProviderError("gh issue list: unexpected gh output")
        out: List[Candidate] = []
        for row in rows:
            if not isinstance(row, dict) or type(row.get("number")) is not int:
                raise ProviderError("gh issue list: unexpected gh output")
            out.append(Candidate(number=row["number"], title=str(row.get("title") or ""), body=str(row.get("body") or "")))
        return sorted(out, key=lambda c: -c.number)

    def find_tracker(self) -> Optional[Candidate]:
        """One `gh issue list` search for open issues whose body names the tracker tag; the lowest-numbered row
        whose body really carries the tag, or None."""
        rows = self._json(["issue", "list", "--state", "open", "--search", "%s in:body" % low_tracker.TRACKER_TAG,
                           "--json", "number,title,body", "--limit", "20"])
        if not isinstance(rows, list):
            raise ProviderError("gh issue list: unexpected gh output")
        found = [Candidate(number=row["number"], title=str(row.get("title") or ""), body=str(row.get("body") or ""))
                 for row in rows if isinstance(row, dict) and type(row.get("number")) is int and row["number"] > 0
                 and low_tracker.is_tracker(str(row.get("body") or ""))]
        return min(found, key=lambda c: c.number) if found else None

    def list_open(self, limit: int) -> List[OpenItem]:
        """Up to `limit` open issues, then up to `limit` open pull requests, from `gh ... list`.

        A row that is not an object or has no positive integer `number` is skipped silently. The two
        lists are read in turn and returned together: if either `gh` call fails, the whole call raises
        ProviderError and nothing is returned, so the caller records one degraded reason. `limit <= 0`
        returns an empty list without calling gh.
        """
        if limit <= 0:
            return []
        out: List[OpenItem] = []
        for noun, kind in (("issue", "issue"), ("pr", "pr")):
            rows = self._json([noun, "list", "--state", "open", "--limit", str(limit), "--json",
                               "number,title"])
            if not isinstance(rows, list):
                raise ProviderError("gh %s list: unexpected gh output" % noun)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                try:
                    number = int(row.get("number"))  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    continue
                if number <= 0:
                    continue
                out.append(OpenItem(number=number, title=str(row.get("title") or ""),
                                    kind="issue" if kind == "issue" else "pr"))
        return out


class _Lock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.fh: Any = None

    def __enter__(self) -> "_Lock":
        try:
            self.fh = open(str(self.path), "a")
        except OSError as exc:
            raise ProviderError("could not open lock file %s: %s" % (self.path, exc)) from exc
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: Any) -> None:
        self.fh.close()


def local_for(repo_root: Path) -> LocalProvider:
    return LocalProvider(_origin_dir(repo_root), repo_name(repo_root))


def for_repo(repo_root: Path, cfg: RepoConfig) -> Provider:
    if cfg.provider == "local":
        return local_for(repo_root)
    if cfg.provider == "github":
        url = gitops.git(["remote", "get-url", "origin"], repo_root, check=False)
        if not url:
            raise ProviderError("the repo has no origin remote")
        return GithubProvider(parse_remote_url(url), base=cfg.base)
    raise ProviderError("unknown provider %r" % cfg.provider)


def main(argv: Optional[List[str]] = None) -> int:
    """CLI for sandbox scripts: merge-local and new-issue. Exit 0 ok, 3 BaseMoved, 1 other errors."""
    ap = argparse.ArgumentParser(prog="python3 -m scripts.flow3.provider")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("merge-local")
    m.add_argument("--repo-root", required=True)
    m.add_argument("--pr", type=int, required=True)
    m.add_argument("--head", required=True)
    m.add_argument("--title", required=True)
    n = sub.add_parser("new-issue")
    n.add_argument("--repo-root", required=True)
    n.add_argument("--title", required=True)
    n.add_argument("--body", required=True)
    n.add_argument("--depends", default="")
    args = ap.parse_args(argv)
    try:
        prov = local_for(Path(args.repo_root))
        if args.cmd == "merge-local":
            prov.merge_pr(args.pr, args.head, args.title)
        else:
            deps = [int(x) for x in args.depends.replace("#", "").split(",") if x.strip()]
            print(prov.create_issue(args.title, args.body, deps))
        return 0
    except BaseMoved as exc:
        print("base moved: %s" % exc, file=sys.stderr)
        return 3
    except (ProviderError, gitops.GitError, ValueError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
