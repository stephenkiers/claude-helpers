"""Atomic JSON files, flock-guarded JSON lines and a small file-lock helper.

Public API:
  atomic_write_json(path, data, indent=None)
                                  temp file in the same directory + os.replace
  atomic_write_bytes(path, data)  the same, for bytes as they are
  read_json(path, default=None)   parsed JSON, or default when the file is missing or corrupt
  read_json_strict(path, default, kind)
                                  parsed JSON, default when missing; raises UnreadableJson when
                                  unreadable, invalid or not an instance of ``kind``
  UnreadableJson                  raised by read_json_strict; names the file, never its content
  append_jsonl(path, row)         one line appended under an flock
  append_jsonl_bounded(path, row, keep, high_water)
                                  append under the same flock, then trim in place to the newest
                                  ``keep`` lines once the file holds more than ``high_water``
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
from typing import Any, Iterator, Optional, Union

log = logging.getLogger("tower")

PathLike = Union[str, "os.PathLike[str]"]


class LockBusy(Exception):
    """The lock is held by someone else (non-blocking acquire only)."""


class UnreadableJson(Exception):
    """A JSON file exists but cannot be read, is not valid JSON, or has the wrong shape.

    The message names the file and its path (the path last, so server errors cut at 300 characters
    keep the useful part). It never includes file content or the raw cause.
    """

    def __init__(self, path: PathLike):
        self.path = Path(path)
        super().__init__(
            "%s cannot be read or is not valid. Repair it or move it aside, then try again: %s"
            % (Path(path).name, path)
        )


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


def atomic_write_json(path: PathLike, data: Any, *, indent: Optional[int] = None) -> None:
    """Write ``data`` as JSON to ``path`` with ``atomic_write_bytes``. One line, unless ``indent`` is given."""
    atomic_write_bytes(path, json.dumps(data, indent=indent).encode("utf-8"))  # bad data fails before any file is made


def atomic_write_bytes(path: PathLike, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically (temp file, then ``os.replace``).

    Creates parent directories. On any failure the exception propagates, the old file is untouched and no
    temp file is left behind.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".%s." % p.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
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


def read_json_strict(path: PathLike, default: Any, kind: type) -> Any:
    """Return the parsed JSON in ``path`` if it is an instance of ``kind``.

    Returns ``default`` only when the file does not exist. Any other OS error, bad JSON, bad UTF-8,
    or a value that is not an instance of ``kind`` (so ``null`` too) raises ``UnreadableJson``.
    Use this before any read-change-write, so a broken file is never overwritten. ``read_json`` is
    for display only.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:  # ValueError covers bad JSON and bad UTF-8
        raise UnreadableJson(path) from exc
    if not isinstance(value, kind):
        raise UnreadableJson(path)
    return value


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


def _pwrite_all(fd: int, data: bytes, offset: int) -> None:
    view = memoryview(data)
    pos = offset
    while view:
        n = os.pwrite(fd, view, pos)
        view = view[n:]
        pos += n


def _read_range(fd: int, start: int, end: int) -> bytes:
    chunks = []
    pos = start
    while pos < end:
        chunk = os.pread(fd, min(_CHUNK, end - pos), pos)
        if not chunk:
            break
        chunks.append(chunk)
        pos += len(chunk)
    return b"".join(chunks)


def _count_newlines(fd: int, start: int, end: int) -> int:
    total = 0
    pos = start
    while pos < end:
        chunk = os.pread(fd, min(_CHUNK, end - pos), pos)
        if not chunk:
            break
        total += chunk.count(b"\n")
        pos += len(chunk)
    return total


# Per-process advisory cache of line counts, keyed by path: {path: (st_ino, size, line_count)}.
# Only trusted while the inode matches and the file has not shrunk; otherwise a full count is done.
# It is per process: another process trimming the same file can make it drift, so a trim may
# happen a little early or late. Data is never lost, because a trim always keeps the newest lines.
_LINE_COUNTS: dict[str, tuple[int, int, int]] = {}
_CHUNK = 1 << 16


def append_jsonl_bounded(path: PathLike, row: Any, keep: int, high_water: int) -> None:
    """Append ``row`` under the same flock as ``append_jsonl``, then bound the file.

    If the file then holds more than ``high_water`` lines, it is trimmed to its newest ``keep``
    non-blank lines, in their original order. Line counts are cached per path and only the bytes
    appended since the last call are counted, so a normal append does not re-read the file.

    The trim is best-effort and never truncates first: the kept bytes are written over offset 0
    with ``os.pwrite``, then the file is cut to their length and fsynced. A failed write leaves
    the old data in place rather than an empty file.

    Readers that take the shared flock (``read_jsonl`` does) never see the pwrite/ftruncate seam,
    because the trim runs under the exclusive lock.

    The line count in ``_LINE_COUNTS`` is a per-process advisory cache. Another process trimming
    the same file can make it drift, so a trim may happen a little early or late. Data is never
    lost, because the trim always keeps the newest ``keep`` lines.

    The trim is done on the same inode, not a temp file plus ``os.replace``: appenders lock the
    inode, so after a replace a concurrent appender would hold the lock on the old inode and its
    row would be lost.

    Raises ``ValueError`` if ``keep < 1`` or ``high_water < keep``.
    """
    if keep < 1:
        raise ValueError("keep must be >= 1, got %r" % (keep,))
    if high_water < keep:
        raise ValueError("high_water (%r) must be >= keep (%r)" % (high_water, keep))
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    key = str(p)
    line = (json.dumps(row) + "\n").encode("utf-8")
    fd = os.open(key, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        cached = _LINE_COUNTS.get(key)  # read under the lock; trusted only if inode and size agree
        try:
            os.lseek(fd, 0, os.SEEK_END)
            _write_all(fd, line)
            st = os.fstat(fd)
            size, ino = st.st_size, st.st_ino
            if cached is not None and cached[0] == ino and cached[1] <= size:
                # Only the bytes since the cached size (including the row just appended) are counted.
                count = cached[2] + _count_newlines(fd, cached[1], size)
            else:
                count = _count_newlines(fd, 0, size)
            if count > high_water:
                lines = [ln for ln in _read_range(fd, 0, size).splitlines(keepends=True) if ln.strip()]
                kept = lines[-keep:]
                data = b"".join(kept)
                _pwrite_all(fd, data, 0)  # old data stays intact until the new bytes are down
                os.ftruncate(fd, len(data))
                os.fsync(fd)
                size, count = len(data), len(kept)
            _LINE_COUNTS[key] = (ino, size, count)
        except BaseException:
            _LINE_COUNTS.pop(key, None)  # cache is unknown after a failed write or trim
            raise
    finally:
        os.close(fd)  # closing releases the flock


def read_jsonl(path: PathLike) -> tuple[list[Any], list[int]]:
    """Return ``(rows, bad_line_numbers)`` for a JSON-lines file.

    Blank lines are skipped silently; a line that is not valid JSON is skipped and its 1-based
    line number reported. A missing file gives ``([], [])``. The read holds a shared flock for its
    whole duration, so it never sees a trim in progress from ``append_jsonl_bounded``.
    """
    rows: list[Any] = []
    bad: list[int] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)  # released when the file is closed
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
