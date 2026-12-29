"""
Looks for the ticket's own test files in what a green full suite printed. The merge step calls it after the full check.

Three outcomes:
- "seen": every ticket test file is named in the output.
- "missing": the output names test files, but not all of the ticket's. The suite may not have run them. Warns, never stops.
- "assumed": the suite passed but its output names no test files at all. The flow assumes they ran, and says so.
"""

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Dict, List, Mapping, Sequence

from scripts.flow3 import checks, testpaths

# As many bytes as heal reads of a check's output; no real check output reaches it.
READ_CAP = 16 * 1024 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9_@./+-]+")
_NAME_CHAR = r"[A-Za-z0-9_@.+-]"
# The characters a folder in a path may hold: the token pattern, and brackets such as `app/[id]/`.
_PATH_BEFORE = re.compile(r"[A-Za-z0-9_@./+$()\[\]-]*\Z")
_CLOSER = {"(": ")", "[": "]"}
# A command a tool echoes before running it. The files it names were asked for, which does not show that they ran.
_ECHO = re.compile(r"^\s*[$>+] ")
# pytest names files in its warnings summary even when it lists no files for the run itself. The summary runs from
# its header to the `-- Docs:` footer, or to the next pytest section header.
_WARNINGS_SUMMARY = re.compile(r"^=+ warnings summary")
_SECTION = re.compile(r"^=+ .+ =+\s*$")
_DOCS = re.compile(r"^-- Docs:")
NO_NAMES_WHY = "Its output names no test files."
_PRINT_HINT = ("If check.full prints the test file names, the flow can confirm them: make the suite list the files "
               "it runs.")
_UNREAD_HINT = ("The flow could not read the suite's output, so it could not confirm the names. See the check output "
                "of this merge.")


@dataclass
class Scan:
    state: str  # "seen" | "missing" | "assumed"
    files: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    why: str = ""

    def line(self) -> str:
        if self.state == "assumed":
            return "Ticket test files in the full suite: assumed passed"
        if self.state == "missing":
            return ("Ticket test files in the full suite: not named in its output, so the suite may not run them: %s."
                    % ", ".join(self.missing))
        if not self.files:
            return "The ticket has no test files to look for in the full suite's output."
        return "Ticket test files in the full suite: all %d named in its output." % len(self.files)

    def tooltip(self) -> str:
        if self.state == "assumed":
            return ("The full suite passed, but the names of this ticket's test files were not seen in its output. %s"
                    % self.why).strip()
        if self.state == "missing":
            return ("The full suite passed, but its output does not name these ticket test files: %s."
                    % ", ".join(self.missing))
        return ""

    def hint(self) -> str:
        if self.state == "assumed":
            return _PRINT_HINT if self.why == NO_NAMES_WHY else _UNREAD_HINT
        return ""

    def data(self) -> Dict[str, Any]:
        return {"state": self.state, "files": list(self.files), "missing": list(self.missing), "why": self.why,
                "line": self.line(), "tooltip": self.tooltip(), "hint": self.hint()}


def _lists_files(lines: Sequence[str]) -> bool:
    """
    True when some line names a test file as something that ran. A `path:line` location, such as a warning's, does not
    count: a runner that lists no files still prints those.
    """
    for line in lines:
        for m in _TOKEN.finditer(line):
            path = m.group(0).rstrip(".")
            if testpaths.is_test_case_path(path) and "." in PurePosixPath(path).name \
                    and not re.match(r":\d", line[m.end():]):
                return True
    return False


def _unopened(before: str) -> str:
    """`before` without an opening bracket that never closes, such as the `(` of `(app/`."""
    while before[:1] in _CLOSER and before.count(before[0]) > before.count(_CLOSER[before[0]]):
        before = before[1:]
    return before


def _starts_path(text: str, start: int) -> bool:
    """True when nothing before `start` continues a path or a name: the start of the text, or a character that is
    neither a name character nor a slash."""
    return start == 0 or not (re.fullmatch(_NAME_CHAR, text[start - 1]) or text[start - 1] == "/")


def _mentioned(path: str, text: str) -> bool:
    """
    True when the text names the file: by its repo path, an absolute path, a path relative to a package folder, or its
    bare name. The same name in another folder does not count, nor does a root-level file's name after any folder.
    """
    p = PurePosixPath(path)
    folder = "" if str(p.parent) == "." else str(p.parent) + "/"
    for m in re.finditer(r"(?<!%s)%s(?![A-Za-z0-9_+-])" % (_NAME_CHAR, re.escape(p.name)), text):
        found = _PATH_BEFORE.search(text, max(0, m.start() - 4096), m.start())
        before = _unopened(re.sub(r"^(?:\.{1,2}/)+", "", found.group(0) if found else ""))
        if not before or before == folder:
            return True
        if before.startswith("/"):
            # An absolute path: the folder must be its tail. A root-level file has no folder: no absolute path names it.
            if folder and before.endswith("/" + folder):
                return True
            continue
        # A path relative to a package folder. A tail that is only slashes (left after a bracketed folder) names none.
        if folder and before.strip("/") and folder.endswith("/" + before):
            return True
        # A folder with characters the path pattern does not take: its text is compared, from a path boundary only.
        if folder and text.endswith(folder, 0, m.start()) and _starts_path(text, m.start() - len(folder)):
            return True
    return False


def scan(files: Sequence[str], text: str) -> Scan:
    """Which of `files` the output of a green full suite names. Pure."""
    wanted = sorted(set(files))
    if not wanted:
        return Scan("seen", [])
    lines: List[str] = []
    in_summary = False
    for line in checks.strip_ansi(text).splitlines():
        if in_summary:
            if _DOCS.match(line):
                in_summary = False
                continue
            if not _SECTION.match(line):
                continue
            in_summary = False  # a new section header: read on from it
        if _WARNINGS_SUMMARY.match(line):
            in_summary = True
            continue
        if not _ECHO.match(line):
            lines.append(line)
    if not _lists_files(lines):
        return Scan("assumed", wanted, why=NO_NAMES_WHY)
    body = "\n".join(lines)
    gone = [f for f in wanted if not _mentioned(f, body)]
    if gone:
        return Scan("missing", wanted, missing=gone)
    return Scan("seen", wanted)


def output_of(run: Any, events: Sequence[Mapping[str, Any]]) -> str:
    """
    The run's own output path. A reused run has none of its own, so the newest passing check event on the same tree
    with the same command is used, whatever its mode. An older event without a `command` matches on tree and mode.
    Returns "" when none matches. Never raises.
    """
    try:
        own = getattr(run, "output_path", "") or ""
        if own:
            return str(own)
        tree = getattr(run, "tree", "") or ""
        command = getattr(run, "command", None)
        mode = getattr(run, "mode", None)
        if not tree:
            return ""
        for ev in reversed(list(events)):
            if ev.get("kind") != "check" or ev.get("ok") is not True or ev.get("tree") != tree or not ev.get("output"):
                continue
            if "command" in ev:
                if ev.get("command") == command:
                    return str(ev["output"])
            elif ev.get("mode") == mode:
                return str(ev["output"])
        return ""
    except Exception:
        return ""


def scan_run(files: Sequence[str], run: Any, events: Sequence[Mapping[str, Any]], uncollected: Sequence[str] = ()) -> Scan:
    """
    `scan` on the recorded output of a green full run. Missing, unreadable, over-long or empty output gives "assumed"
    with the reason. A ticket file the runner says it does not collect, and that was not seen, makes it "missing".
    Never raises.
    """
    try:
        wanted = sorted(set(files))
        if not wanted:
            return Scan("seen", [])
        result = _judge(wanted, run, events)
        # Files seen in the output: none when the output was not judged (assumed), else all but the missing ones.
        seen = set() if result.state == "assumed" else set(wanted) - set(result.missing)
        not_collected = sorted(f for f in wanted if f in set(uncollected) and f not in seen)
        if not_collected:
            gone = sorted(set(result.missing) | set(not_collected))
            return Scan("missing", wanted, missing=gone, why=result.why)
        return result
    except Exception as exc:  # never raise into the merge step
        return Scan("assumed", sorted(set(files)), why="Could not be checked: %s." % type(exc).__name__)


def _judge(wanted: List[str], run: Any, events: Sequence[Mapping[str, Any]]) -> Scan:
    path = output_of(run, events)
    if not path:
        return Scan("assumed", wanted, why="No output is recorded for it.")
    try:
        with open(path, "rb") as fh:
            data = fh.read(READ_CAP + 1)
    except OSError:
        return Scan("assumed", wanted, why="Its output cannot be read.")
    if len(data) > READ_CAP:
        return Scan("assumed", wanted, why="Its output is too long to read whole.")
    if not data.strip():
        return Scan("assumed", wanted, why="Its output is empty.")
    return scan(wanted, data.decode("utf-8", errors="replace"))
