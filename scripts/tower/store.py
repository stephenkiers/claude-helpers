"""Atomic JSON files, flock-guarded JSON lines and a small file-lock helper.

Public API:
  atomic_write_json(path, data)   temp file in the same directory + os.replace
  read_json(path, default=None)   parsed JSON, or default when the file is missing or corrupt
  append_jsonl(path, row)         one line appended under an flock
  append_jsonl_bounded(path, row, keep, high_water)
                                  append under the same flock, then trim in place to the newest
                                  ``keep`` lines once the file holds more than ``high_water``
  read_jsonl(path)              (rows, bad_line_numbers); skips blank and bad lines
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


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        view = view[n:]


def append_jsonl_bounded(path: PathLike, row: Any, keep: int, high_water: int) -> None:
    """Append ``row`` under the same flock as ``append_jsonl``, then bound the file.

    If the file then holds more than ``high_water`` non-blank lines, it is trimmed to its newest
    ``keep`` lines, in their original order. The trim is done in place on the same descriptor:
    read from offset 0, ``os.ftruncate(fd, 0)``, write the kept lines back. It deliberately does
    NOT use a temp file and ``os.replace``: appenders lock the inode, so after a replace a
    concurrent appender would hold the lock on the old inode and its row would be lost. Because
    the trim happens while the lock is held, no concurrent append can land in the middle of it.

    Raises ``ValueError`` if ``keep < 1`` or ``high_water < keep``.
    """
    if keep < 1:
        raise ValueError("keep must be >= 1, got %r" % (keep,))
    if high_water < keep:
        raise ValueError("high_water (%r) must be >= keep (%r)" % (high_water, keep))
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(row) + "\n").encode("utf-8")
    fd = os.open(str(p), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _write_all(fd, line)
        os.lseek(fd, 0, os.SEEK_SET)
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
        lines = [ln for ln in b"".join(chunks).splitlines(keepends=True) if ln.strip()]
        if len(lines) > high_water:
            os.ftruncate(fd, 0)  # O_APPEND: the next write lands at the new end, offset 0
            _write_all(fd, b"".join(lines[-keep:]))
    finally:
        os.close(fd)  # closing releases the flock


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
