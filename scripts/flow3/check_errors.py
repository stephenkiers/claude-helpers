"""
The first error lines of a red check's output, for a stop that names what failed when no test did.

A compiler, type checker or linter that fails names no failed test, so `heal.failing_text` has nothing
to say. These pure functions pick the lines that report an error, so the human reads the error itself.
"""

import re
from typing import List

from scripts.flow3.checks import strip_ansi

_MAX_CHARS = 160

# Lines that report one error. Matched against the stripped line.
_ERROR_LINES = (
    # mypy, gcc/clang and friends: path:line[:col]: error ...
    re.compile(r"^\S+:\d+(?::\d+)?: (?:fatal )?error\b"),
    # ruff (concise) and other linters: path:line:col: CODE message
    re.compile(r"^\S+:\d+:\d+: [A-Z]+\d+\b"),
    # tsc: file(line,col): error TS1234, and its pretty form file:line:col - error TS1234
    re.compile(r"^\S+\(\d+,\d+\): error\b"),
    re.compile(r"^\S+:\d+:\d+ - error\b"),
    # error: / Error: / ERROR: and rustc's error[E0425]:
    re.compile(r"^(?:error|Error|ERROR)(?:\[\w+\])?:"),
    # Python's last traceback line: SomethingError: message (also SyntaxError, ModuleNotFoundError)
    re.compile(r"^[A-Za-z_][\w.]*(?:Error|Exception)(?::|$)"),
)

# A linter's code header that reports one error only when its location line follows (ruff's full format).
_CODE_HEADER = re.compile(r"^[A-Z]+\d+ ")
_LOCATION = re.compile(r"^--> \S+:\d+")

# A count or summary, not an error. Used only when no error line is found.
_SUMMARY_LINES = (
    re.compile(r"^Found \d+ errors?\b"),
    re.compile(r"^\d+ errors? generated\b"),
    re.compile(r"^error: (?:could not compile|aborting due to)\b"),
    re.compile(r"^error: Recipe .* failed\b"),
    re.compile(r"^make(?:\[\d+\])?: \*\*\*.*Error \d+"),
    re.compile(r"^(?:##\[error\]|Error: )Process completed\b"),
)


def _summary(line: str) -> bool:
    return any(p.match(line) for p in _SUMMARY_LINES)


def _error(line: str) -> bool:
    return any(p.match(line) for p in _ERROR_LINES)


def error_lines(output: str, limit: int = 3) -> List[str]:
    """
    Up to `limit` lines of `output` that report an error, in output order, without duplicates, each
    stripped and cut to 160 characters. A header followed by its ` --> path:line` line (rustc, ruff)
    is one line. Count and summary lines (`Found 3 errors`) are returned only when nothing else matched.
    An output with neither returns [].
    """
    lines = [line.strip() for line in strip_ansi(output).splitlines()]
    errors: List[str] = []
    summaries: List[str] = []
    for i, line in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        located = bool(_LOCATION.match(nxt))
        if _summary(line):
            bucket = summaries
        elif _error(line) or (located and _CODE_HEADER.match(line)):
            bucket = errors
        else:
            continue
        text = (line + " " + nxt if located else line)[:_MAX_CHARS]
        if text not in bucket:
            bucket.append(text)
        if len(errors) >= limit:
            break
    return (errors or summaries)[:limit]


def first_errors(output: str, limit: int = 3) -> str:
    """`First errors: <a>; <b>; <c>.` for the output's first error lines, or "" when it has none."""
    found = error_lines(output, limit)
    return "First errors: %s." % "; ".join(found) if found else ""
