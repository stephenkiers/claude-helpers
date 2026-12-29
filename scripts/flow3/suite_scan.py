"""
Looks for the ticket's own test files in what a green full suite printed. The merge step calls it: a file the runner
never mentions gives a warning, because the suite may pass without running it. A hint, never a gate: many runners print
no file names at all, and then nothing can be said about any file.
"""

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from scripts.flow3 import checks, testpaths

# As many bytes as heal reads of a check's output; no real check output reaches it.
READ_CAP = 16 * 1024 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9_@./+-]+")
_NAME_CHAR = r"[A-Za-z0-9_@.+-]"
_PATH_BEFORE = re.compile(r"[A-Za-z0-9_@./+-]*$")
# A command a tool echoes before running it. The files it names were asked for, which does not show that they ran.
_ECHO = re.compile(r"^\s*[$>+] ")
# pytest names files in its warnings summary even when it lists no files for the run itself.
_WARNINGS_SUMMARY = re.compile(r"^=+ warnings summary")


@dataclass(frozen=True)
class Scan:
    """`checked` is False when the output cannot show which files ran; then `missing` is empty and `why` says so."""
    checked: bool
    files: Tuple[str, ...]
    missing: Tuple[str, ...] = ()
    why: str = ""

    def line(self) -> str:
        """What the scan found, in one sentence, for the journal and the merge record."""
        if not self.checked:
            return "Could not be checked whether the full suite ran the ticket's test files: %s." % self.why
        if not self.files:
            return "The ticket has no test files to look for in the full suite's output."
        if self.missing:
            return ("The full suite passed, but its output never mentions %d of the ticket's %d test files, so they "
                    "may not have run: %s." % (len(self.missing), len(self.files), ", ".join(self.missing)))
        return "The full suite's output mentions every one of the ticket's %d test files." % len(self.files)

    def data(self) -> Dict[str, Any]:
        return {"checked": self.checked, "files": list(self.files), "missing": list(self.missing), "why": self.why}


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


def _mentioned(path: str, text: str) -> bool:
    """
    True when the text names the file: by its repo path, an absolute path, a path relative to a package folder, or its
    bare name. The same name in another folder does not count.
    """
    p = PurePosixPath(path)
    folder = "" if str(p.parent) == "." else str(p.parent) + "/"
    for m in re.finditer(r"(?<!%s)%s(?![A-Za-z0-9_+-])" % (_NAME_CHAR, re.escape(p.name)), text):
        found = _PATH_BEFORE.search(text, max(0, m.start() - 4096), m.start())
        before = re.sub(r"^(?:\.{1,2}/)+", "", found.group(0) if found else "")
        absolute = before.startswith("/")
        if not before or before == folder or (absolute and before.endswith("/" + folder)):
            return True
        # A path relative to a package folder. Of a folder with characters outside the token pattern, such as `[id]`,
        # only the tail is in `before`, so the text itself is compared too.
        if folder and (folder.endswith("/" + before.lstrip("/")) or text.endswith(folder, 0, m.start()) and not absolute
                       and not before.endswith("/" + folder)):
            return True
    return False


def scan(files: Sequence[str], text: str) -> Scan:
    """Which of `files` the output of a green full suite never mentions. Pure."""
    wanted = tuple(sorted(set(files)))
    if not wanted:
        return Scan(True, ())
    lines: List[str] = []
    for line in checks.strip_ansi(text).splitlines():
        if _WARNINGS_SUMMARY.match(line):
            break
        if not _ECHO.match(line):
            lines.append(line)
    if not _lists_files(lines):
        return Scan(False, wanted, why="its output does not list test files")
    body = "\n".join(lines)
    return Scan(True, wanted, tuple(f for f in wanted if not _mentioned(f, body)))


def output_of(run: Any, events: Sequence[Mapping[str, Any]]) -> str:
    """The path of the run's output. A reused pass has none of its own, so its first run's is looked up by tree."""
    if run.output_path or not run.tree:
        return str(run.output_path or "")
    for ev in reversed(events):
        if ev.get("kind") == "check" and ev.get("mode") == run.mode and ev.get("ok") is True \
                and ev.get("tree") == run.tree and ev.get("output"):
            return str(ev["output"])
    return ""


def scan_run(files: Sequence[str], run: Any, events: Sequence[Mapping[str, Any]]) -> Scan:
    """`scan` on the recorded output of a green full run. Missing, empty or truncated output is not judged."""
    wanted = tuple(sorted(set(files)))
    if not wanted:
        return Scan(True, ())
    path = output_of(run, events)
    if not path:
        return Scan(False, wanted, why="no output is recorded for it")
    try:
        with open(path, "rb") as fh:
            data = fh.read(READ_CAP + 1)
    except OSError:
        return Scan(False, wanted, why="its output %s cannot be read" % Path(path).name)
    if len(data) > READ_CAP:
        return Scan(False, wanted, why="its output is too long to read whole")
    if not data.strip():
        return Scan(False, wanted, why="its output is empty")
    return scan(wanted, data.decode("utf-8", errors="replace"))
