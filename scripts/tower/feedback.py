"""Card feedback (#1395): "This card isn't helping" notes from Needs you, kept on this machine only.

Each note is one JSON line in ``<tower home>/card-feedback.jsonl``: the time, repo, issue, card kind, the
human's one-line text and a snapshot of the card as the page showed it. Nothing here sends anything
anywhere; ``python3 -m scripts.tower feedback`` lists the notes.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any, Dict, List, Optional, Tuple

from .paths import tower_home
from .store import locked

FILE_NAME = "card-feedback.jsonl"
MAX_TEXT = 500  # one line of feedback, not an essay
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")  # left after whitespace is collapsed: NUL, ESC, BEL, DEL
MAX_SNAPSHOT = 64 * 1024  # bytes of card snapshot kept with a note


def feedback_path(home: Optional[Path] = None) -> Path:
    return (home if home is not None else tower_home()) / FILE_NAME


def clean_text(text: Any) -> str:
    """The note as one trimmed line. Raises ValueError when it is not a non-empty string or is too long."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    line = " ".join(text.split())
    if not line:
        raise ValueError("text is empty")
    if _CONTROL_RE.search(line):
        raise ValueError("text has control characters")
    if len(line) > MAX_TEXT:
        raise ValueError("text is longer than %d characters" % MAX_TEXT)
    return line


def append(repo: str, issue: int, kind: str, text: Any, entry: Any, *, home: Optional[Path] = None,
           now: Optional[datetime] = None) -> Dict[str, Any]:
    """Append one note and return it. ``entry`` is the card snapshot (a JSON object), kept as given unless it is
    larger than MAX_SNAPSHOT, when only its size is kept. Raises ValueError on bad input."""
    line = clean_text(text)
    if not isinstance(entry, dict):
        raise ValueError("entry must be a JSON object")
    snapshot: Any = entry
    size = len(json.dumps(entry, sort_keys=True))
    if size > MAX_SNAPSHOT:
        snapshot = {"omitted": "card snapshot too large (%d bytes)" % size}
    note = {"ts": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"), "repo": repo,
            "issue": issue, "kind": kind, "text": line, "entry": snapshot}
    path = feedback_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked(path.with_name(path.name + ".lock")):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(note, sort_keys=True) + "\n")
    return note


def read_all(home: Optional[Path] = None) -> Tuple[List[Dict[str, Any]], int]:
    """Every readable note, oldest first, and how many lines could not be read."""
    path = feedback_path(home)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], 0
    notes: List[Dict[str, Any]] = []
    bad = 0
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            doc = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(doc, dict):
            notes.append(doc)
        else:
            bad += 1
    return notes, bad


def write_list(out: IO[str], home: Optional[Path] = None) -> int:
    """Print every note, one per line: time, repo#issue, kind (and stop class), text. Returns 0."""
    notes, bad = read_all(home)
    if not notes:
        out.write("no card feedback yet (%s)\n" % feedback_path(home))
    for n in notes:
        entry = n.get("entry")
        cls = entry.get("cls") if isinstance(entry, dict) else None
        kind = str(n.get("kind") or "?") + ("/%s" % cls if cls else "")
        out.write("%s  %s#%s  %s  %s\n" % (n.get("ts", "?"), n.get("repo", "?"), n.get("issue", "?"), kind,
                                           n.get("text", "")))
    if bad:
        out.write("(%d unreadable line(s) skipped)\n" % bad)
    return 0
