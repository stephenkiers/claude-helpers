"""Atomic JSON files, flock-guarded JSON lines and a small file-lock helper.

Public API:
  atomic_write_json(path, data)   temp file in the same directory + os.replace
  read_json(path, default=None)   parsed JSON, or default when the file is missing or corrupt
  append_jsonl(path, row)         one line appended under an flock
  read_jsonl(path)                (rows, bad_line_numbers); skips blank and bad lines
  locked(path, blocking=True)     context manager holding an exclusive flock on a lock file
  LockBusy                        raised by locked(..., blocking=False) when already held
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Iterator, Union

log = logging.getLogger("tower")

PathLike = Union[str, "os.PathLike[str]"]


class LockBusy(Exception):
    """The lock is held by someone else (non-blocking acquire only)."""


@contextlib.contextmanager
def locked(path: PathLike, blocking: bool = True) -> Iterator[None]:
    """Hold an exclusive ``fcntl.flock`` on ``path`` for the ``with`` block.

    The lock file (and its parent directories) are created if missing and are left in place; the
    lock is released on exit, and by the OS if the process dies. With ``blocking=False`` raise
    ``LockBusy`` at once if another holder has it. Use a dedicated lock path (e.g. ``repo.lock``)
    for repo and orchestrator locks. Not reentrant: a second ``locked`` on the same path from the
    same process opens a new descriptor and so blocks / raises LockBusy.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise LockBusy(str(p)) from exc
        yield
    finally:
        os.close(fd)  # closing releases the flock


def atomic_write_json(path: PathLike, data: Any) -> None:
    """Write ``data`` as JSON to ``path`` atomically (temp file, then ``os.replace``).

    Creates parent directories. On any failure the exception propagates, the old file is
    untouched and no temp file is left behind.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data)  # serialise first so bad data never creates a temp file
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".%s." % p.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, str(p))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def read_json(path: PathLike, default: Any = None) -> Any:
    """Return the parsed JSON in ``path``, or ``default`` if the file does not exist.

    A file that is not valid JSON (or not UTF-8) also gives ``default``, with one warning logged on
    the ``tower`` logger, so one corrupt file never breaks a whole snapshot. Other OS errors (for
    example a permission error) still raise.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        log.warning("tower: unreadable JSON in %s: %s", path, " ".join(str(exc).split())[:200])
        return default


def append_jsonl(path: PathLike, row: Any) -> None:
    """Append ``row`` as one JSON line to ``path`` under an exclusive flock.

    Creates parent directories. Concurrent processes never interleave or lose rows.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(row) + "\n").encode("utf-8")
    fd = os.open(str(p), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        view = memoryview(line)
        while view:
            n = os.write(fd, view)
            view = view[n:]
    finally:
        os.close(fd)


def read_jsonl(path: PathLike) -> tuple[list[Any], list[int]]:
    """Return ``(rows, bad_line_numbers)`` for a JSON-lines file.

    Blank lines are skipped silently; a line that is not valid JSON is skipped and its 1-based
    line number reported. A missing file gives ``([], [])``.
    """
    rows: list[Any] = []
    bad: list[int] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    bad.append(n)
    except FileNotFoundError:
        pass
    return rows, bad
