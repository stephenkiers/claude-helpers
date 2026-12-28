"""
The one resolver for file entries in a Flow v3 plan, fix and edit list.

A plan entry is written by a person or a model, so it can carry backticks, a leading './', a note in
parentheses after a space ("docs/adr (ADR-NNNN file holding the amendment)"), several paths separated by
commas, or a short name for a tracked file. `resolve_entry` turns one stored entry into repo-relative
paths against a fixed tree (the stage's start_head). `entry_error` and `shape_error` are the strict checks
used when a plan is validated: they accept only what a resolver would read unambiguously.

Every piece is cleaned in one place (`_clean`): backticks and whitespace go, backslashes become '/', the path
is normalised (no '//', no '/./', a directory keeps its trailing '/'). A leading './' anchors the piece at the
repo root: a slash-less name written './NAME' is the root file NAME, never a short name for a tracked file.
"""

import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple, Union

from scripts.flow3 import gitops


@dataclass(frozen=True)
class Resolved:
    raw: str
    paths: Tuple[str, ...]  # never empty; a directory ends with '/'; no backticks or leading './'
    rewritten: bool  # True when the paths differ from the raw entry as written


@dataclass(frozen=True)
class Unresolved:
    raw: str
    part: str
    reason: str  # 'names no path', 'is outside the repo', 'is not a path', 'matches no file', 'matches several files: ...'


_GLOB_CHARS = ("*", "?", "[")


def tracked_files(wt: Path, rev: str = "HEAD") -> List[str]:
    """Every file tracked at rev, as repo-relative paths (`git ls-tree -r`, NUL-separated)."""
    out = gitops.git(["ls-tree", "-r", "--name-only", "-z", rev], wt)
    return [item for item in out.split("\0") if item]


def has_glob(s: str) -> bool:
    """True when the path guard would read this entry as a pattern."""
    return any(ch in s for ch in _GLOB_CHARS)


def _split_anchor(s: str) -> Tuple[str, bool]:
    """
    The text of one piece with whitespace, surrounding backticks and a leading './' removed. Backslashes become
    '/'. The second value is True when the piece was written with a leading './' (anchored at the repo root).
    """
    s = s.strip()
    if len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        s = s[1:-1].strip()
    s = s.replace("\\", "/")
    if s.startswith("./"):
        return s[2:], True
    return s, False


def _canon(text: str) -> str:
    """
    Normalise path text (backslashes already '/'): posixpath.normpath, a directory keeps its trailing '/'. Text
    that is absolute or has a '..' part is returned as written, so the caller reports it. '' names no path.
    """
    if not text.strip():
        return ""
    if text.startswith("/") or ".." in text.split("/"):
        return text
    n = posixpath.normpath(text)
    if n == ".":
        return ""
    if text.endswith("/") and not n.endswith("/"):
        n += "/"
    return n


def _clean(s: str) -> str:
    """The canonical repo path of one piece (see _canon); '' when it names no path."""
    text, _ = _split_anchor(s)
    return _canon(text)


def canonical(raw: str) -> str:
    """The canonical repo-relative form of a stored path: the form git reports, with a leading './' removed."""
    return _clean(raw)


def _tracked_form(c: str, tracked: Sequence[str]) -> bool:
    """True when the canonical path c is a tracked file, a tracked directory (with or without '/') or a glob matching one."""
    if c in tracked:
        return True
    d = c.rstrip("/")
    if d and any(t.startswith(d + "/") for t in tracked):
        return True
    return has_glob(c) and any(gitops.match_any(t, [c]) for t in tracked)


def _literal(s: str, tracked: Sequence[str]) -> Optional[str]:
    """The entry as a tracked path, a tracked directory (with '/'), or a glob that matches a tracked path."""
    c = _clean(s)
    if not c:
        return None
    if c in tracked:
        return c
    d = c.rstrip("/")
    if d and any(t.startswith(d + "/") for t in tracked):
        return d + "/"
    if has_glob(c) and any(gitops.match_any(t, [c]) for t in tracked):
        return c
    return None


def _strip_notes(raw: str) -> str:
    """
    Remove every parenthesised group, nested groups included, whose '(' has whitespace before it. A '(' that is
    never closed removes nothing: the rest of the text is kept as written, so it fails as not a path.
    """
    out: List[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "(" and i > 0 and raw[i - 1].isspace():
            depth = 0
            j = i
            closed = False
            while j < n:
                if raw[j] == "(":
                    depth += 1
                elif raw[j] == ")":
                    depth -= 1
                    if depth == 0:
                        closed = True
                        break
                j += 1
            if not closed:
                out.append(raw[i:])
                break
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _pieces(raw: str) -> List[str]:
    """Strip notes, then split on commas outside parentheses. The pieces keep their backticks and './'."""
    text = _strip_notes(raw)
    pieces: List[str] = []
    buf: List[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            pieces.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    pieces.append("".join(buf))
    return pieces


def split_entry(raw: str) -> List[str]:
    """
    Pure. Strip notes (a parenthesised group after whitespace), split on commas outside parentheses, then
    clean each piece (backticks, leading './', normalised) and drop empty ones. 'app/(auth)' keeps its parentheses.
    """
    return [c for c in (_clean(p) for p in _pieces(raw)) if c]


def _piece(p: str, tracked: Sequence[str], existing: bool) -> Union[List[Tuple[str, str]], Unresolved]:
    """
    Resolve one piece to (path, stored form) pairs, or say why it does not resolve. The stored form is the path
    as fix progress keeps it: a root-anchored slash-less new name is kept as './NAME', so resolving it again does
    not read it as a short name.
    """
    text, anchored = _split_anchor(p)
    if not text:
        return Unresolved(p, p, "names no path")
    if text.startswith("/") or ".." in text.split("/"):
        return Unresolved(p, p, "is outside the repo")
    c = _canon(text)
    if not c:
        return Unresolved(p, p, "names no path")
    if any(ch.isspace() for ch in c) or "," in c or "`" in c:
        return Unresolved(p, p, "is not a path")
    hit = _literal(c, tracked)
    if hit:
        return [(hit, hit)]
    if has_glob(c):
        return [(c, c)] if not existing else Unresolved(p, p, "matches no file")
    if "/" not in c and not anchored:
        hits = [t for t in tracked if t.endswith("/" + c)]
        if len(hits) == 1:
            return [(hits[0], hits[0])]
        if hits:
            return Unresolved(p, p, "matches several files: " + ", ".join(hits[:5]))
    if existing:
        return Unresolved(p, p, "matches no file")
    stored = "./" + c if anchored and "/" not in c else c
    return [(c, stored)]


def _entry(raw: str, tracked: Sequence[str], existing: bool) -> Union[Tuple[Resolved, Tuple[str, ...]], Unresolved]:
    """One entry as (Resolved, stored paths), or Unresolved. The literal entry is tried first, then piece by piece."""
    hit = _literal(raw, tracked)
    if hit:
        return Resolved(raw, (hit,), (hit,) != (raw,)), (hit,)

    text, _ = _split_anchor(raw)
    if not any(ch.isspace() or ch in ",(" for ch in text):
        results: List[Any] = [_piece(raw, tracked, existing)]
    else:
        pieces = [p for p in _pieces(raw) if _split_anchor(p)[0]]
        if not pieces:
            return Unresolved(raw, raw, "names no path")
        results = [_piece(p, tracked, existing) for p in pieces]

    canon: List[str] = []
    stored: List[str] = []
    for r in results:
        if isinstance(r, Unresolved):
            return Unresolved(raw, r.part, r.reason)
        for c, s in r:
            if c not in canon:
                canon.append(c)
                stored.append(s)
    if not canon:
        return Unresolved(raw, raw, "names no path")
    paths = tuple(canon)
    return Resolved(raw, paths, paths != (raw,)), tuple(stored)


def resolve_entry(raw: str, tracked: Sequence[str], existing: bool = False) -> Union[Resolved, Unresolved]:
    """
    Resolve one stored entry. The literal entry is tried first; otherwise notes, commas and backticks are
    handled piece by piece. The result never has empty paths.
    """
    got = _entry(raw, tracked, existing)
    return got if isinstance(got, Unresolved) else got[0]


def resolve_all(raws: Sequence[Any], tracked: Sequence[str],
                existing: bool = False) -> Tuple[List[str], List[Resolved], List[Unresolved]]:
    """
    Resolve every entry. Returns (all paths de-duplicated in order, the Resolved items that were rewritten,
    every Unresolved). Blank entries are skipped; each entry is converted to str first.
    """
    paths: List[str] = []
    rewritten: List[Resolved] = []
    unresolved: List[Unresolved] = []
    for raw in raws:
        s = str(raw)
        if not s.strip():
            continue
        got = _entry(s, tracked, existing)
        if isinstance(got, Unresolved):
            unresolved.append(got)
            continue
        r = got[0]
        for p in r.paths:
            if p not in paths:
                paths.append(p)
        if r.rewritten:
            rewritten.append(r)
    return paths, rewritten, unresolved


def resolve_all_stored(raws: Sequence[Any], tracked: Sequence[str],
                       existing: bool = False) -> Tuple[List[str], List[Unresolved]]:
    """
    As resolve_all, but each path is in the form fix progress stores: a root-level file written with './' keeps
    its './' ('./NAME'), so resolving the stored entry again does not redirect it to a nested file of the same
    name. Paths are de-duplicated by their canonical form, in order. Returns (stored paths, every Unresolved).
    """
    paths: List[str] = []
    seen: set = set()
    unresolved: List[Unresolved] = []
    for raw in raws:
        s = str(raw)
        if not s.strip():
            continue
        got = _entry(s, tracked, existing)
        if isinstance(got, Unresolved):
            unresolved.append(got)
            continue
        resolved, stored = got
        for c, st in zip(resolved.paths, stored):
            if c not in seen:
                seen.add(c)
                paths.append(st)
    return paths, unresolved


def _shape_reason(raw: str, spaces: bool = True) -> Optional[str]:
    """
    The reasons shared by entry_error and shape_error, checked on the entry as written (backslashes read as '/').
    `spaces=False` leaves out the space check, for entry_error's first pass, before a tracked name is accepted.
    """
    if not raw.strip():
        return "is empty"
    text = raw.strip().replace("\\", "/")
    if text.startswith("/") or ".." in text.split("/"):
        return "is outside the repo"
    if "`" in raw:
        return "has backticks"
    if "," in raw:
        return "names more than one path"
    if spaces and any(ch.isspace() for ch in raw):
        return "is not a path (it has a note or spaces)"
    return None


def entry_error(raw: str, tracked: Sequence[str], existing: bool = False) -> Optional[str]:
    """
    The strict plan-validation check for one entry. None when it is acceptable: a tracked file, a tracked
    directory (with or without '/'), a glob matching a tracked path, or a plausible new path or new-file glob.
    Backslashes, repeated and '/./' separators are read as the path they name (`src//new.py` is `src/new.py`).
    A bare name that a tracked file of that name shares is a short name and is rejected, unless it is written
    './NAME', which is the root file NAME.
    """
    if raw in tracked:
        return None
    reason = _shape_reason(raw, spaces=False)
    if reason:
        return reason
    c = _clean(raw)
    if not c:
        return "names no path"
    if _tracked_form(c, tracked):
        return None
    reason = _shape_reason(raw)
    if reason:
        return reason
    anchored = _split_anchor(raw)[1]
    if "/" not in c and not anchored:
        hits = [t for t in tracked if t.endswith("/" + c)]
        if hits:
            return ("is a short name for %s: write the full path, or ./%s for a new file at the repo root"
                    % (", ".join(hits[:3]), c))
    if existing and not any(gitops.match_any(t, [c]) for t in tracked):
        return "matches no file"
    return None


def _shape_is_glob(s: str) -> bool:
    """
    True when a new-file name is a glob: '*' or '?' anywhere, or '[' in the file name (last segment). A bracketed
    directory such as 'app/[id]/page.test.tsx' is an ordinary single path, so '[' in a directory does not count.
    """
    if "*" in s or "?" in s:
        return True
    return "[" in s.replace("\\", "/").rsplit("/", 1)[-1]


def shape_error(raw: str, tracked: Sequence[str]) -> Optional[str]:
    """
    The check for a single new-file name (test_spec test_file): None when it is tracked or one plain path. A glob
    or a directory is not one file, so an untracked value that is a glob or ends with '/' is rejected.
    """
    if raw in tracked:
        return None
    if _shape_is_glob(raw):
        return "is a glob: name one test file"
    if raw.strip().endswith("/"):
        return "is a directory: name one test file"
    return _shape_reason(raw)


def dead_entries(allowed: Sequence[str], paths: Sequence[str]) -> List[str]:
    """The allowed entries that match none of the paths."""
    return [e for e in allowed if not any(gitops.match_any(p, [e]) for p in paths)]
