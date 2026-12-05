"""Command queue between the Tower API and the per-repo orchestrator.

Public API:
  KINDS, PRIORITIES, MERGE_ACTIONS   the accepted command kinds, priorities and merge actions
  validate(kind, payload)            raise ValueError for an unknown kind or a bad payload
  submit(repo, kind, payload) -> id  validate, then write commands/<ts>-<id>.json (temp + rename)
  pending(repo) -> list[dict]        final command files in submit order
  complete(repo, id, result)         move a command to commands-done/ with its result (idempotent)
"""
from __future__ import annotations

import contextlib
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .paths import repo_dir
from .store import atomic_write_json, read_json

PRIORITIES = ("urgent", "high", "normal", "low")
MERGE_ACTIONS = ("merge", "send_back", "stop")

# kind -> required payload keys
KINDS: dict[str, tuple[str, ...]] = {
    "reply": ("issue", "text"),
    "answer_option": ("issue", "card", "option"),
    "merge": ("issue", "action"),
    "resume": ("issue",),
    "add": ("issue", "title"),
    "set_priority": ("issue", "priority"),
    "pause": ("paused",),
    "retire_precedent": ("decision_key", "retired"),
}

_ID_RE = re.compile(r"^[0-9a-f]{1,32}$")
_last_ts = [0]
_ts_lock = threading.Lock()


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate(kind: Any, payload: Any) -> None:
    """Raise ValueError unless ``kind`` is known and ``payload`` has its required fields."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("unknown command kind: %r" % (kind,))
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    for key in KINDS[kind]:
        if key not in payload:
            raise ValueError("%s: missing field %r" % (kind, key))
    if "issue" in KINDS[kind] and not _is_int(payload["issue"]):
        raise ValueError("%s: issue must be an integer" % kind)
    if kind == "reply" and not isinstance(payload["text"], str):
        raise ValueError("reply: text must be a string")
    if kind == "answer_option":
        for key in ("card", "option"):
            if not isinstance(payload[key], str) or not payload[key]:
                raise ValueError("answer_option: %s must be a non-empty string" % key)
    if kind == "merge":
        if payload["action"] not in MERGE_ACTIONS:
            raise ValueError("merge: action must be one of %s" % ", ".join(MERGE_ACTIONS))
        if not isinstance(payload.get("notes", ""), str):
            raise ValueError("merge: notes must be a string")
    if kind == "add":
        if not isinstance(payload["title"], str) or not payload["title"]:
            raise ValueError("add: title must be a non-empty string")
        if "priority" in payload and payload["priority"] not in PRIORITIES:
            raise ValueError("add: priority must be one of %s" % ", ".join(PRIORITIES))
        deps = payload.get("depends_on", [])
        if not isinstance(deps, list) or not all(_is_int(d) for d in deps):
            raise ValueError("add: depends_on must be a list of integers")
        epic = payload.get("epic")
        if epic is not None and not isinstance(epic, str):
            raise ValueError("add: epic must be a string")
    if kind == "set_priority" and payload["priority"] not in PRIORITIES:
        raise ValueError("set_priority: priority must be one of %s" % ", ".join(PRIORITIES))
    if kind == "pause" and not isinstance(payload["paused"], bool):
        raise ValueError("pause: paused must be a boolean")
    if kind == "retire_precedent":
        if not isinstance(payload["decision_key"], str) or not payload["decision_key"]:
            raise ValueError("retire_precedent: decision_key must be a non-empty string")
        if not isinstance(payload["retired"], bool):
            raise ValueError("retire_precedent: retired must be a boolean")


def _next_ts() -> int:
    """Strictly increasing nanosecond timestamp within this process."""
    with _ts_lock:
        ts = max(time.time_ns(), _last_ts[0] + 1)
        _last_ts[0] = ts
        return ts


def _stamp(ts: int) -> str:
    return "%020d" % ts


def _commands_dir(repo: str) -> Path:
    return repo_dir(repo) / "commands"


def _done_dir(repo: str) -> Path:
    return repo_dir(repo) / "commands-done"


def submit(repo: str, kind: str, payload: dict[str, Any]) -> str:
    """Validate and queue a command; return its id. Raises ValueError and writes nothing if refused."""
    repo_dir(repo)  # refuse a bad repo name before anything else
    validate(kind, payload)
    cid = uuid.uuid4().hex[:16]
    ts = _next_ts()
    name = "%s-%s.json" % (_stamp(ts), cid)
    cdir = _commands_dir(repo)
    cdir.mkdir(parents=True, exist_ok=True)
    final = cdir / name
    tmp = cdir / (".%s.tmp" % name)
    row = {"id": cid, "kind": kind, "payload": payload, "ts": ts}
    try:
        atomic_write_json(tmp, row)  # its own temp is a dot-name too; the rename below is the commit
        os.replace(tmp, final)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return cid


def _final_files(directory: Path) -> list[Path]:
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    return [directory / n for n in sorted(names) if n.endswith(".json") and not n.startswith(".")]


def pending(repo: str) -> list[dict[str, Any]]:
    """Return queued commands in submit order; temp and non-final files are ignored."""
    out: list[dict[str, Any]] = []
    for path in _final_files(_commands_dir(repo)):
        try:
            row = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and "id" in row and "kind" in row:
            out.append(row)
    return out


def complete(repo: str, id: str, result: dict[str, Any]) -> None:
    """Move command ``id`` to commands-done/ with ``result`` and ``done_ts``. Safe to repeat."""
    if not _ID_RE.match(id):
        raise ValueError("invalid command id: %r" % (id,))
    suffix = "-%s.json" % id
    cdir, ddir = _commands_dir(repo), _done_dir(repo)
    src = next((p for p in _final_files(cdir) if p.name.endswith(suffix)), None)
    if src is None:
        if any(p.name.endswith(suffix) for p in _final_files(ddir)):
            return  # already completed
        raise ValueError("no such command: %s" % id)
    row = read_json(src)
    if not isinstance(row, dict):
        raise ValueError("corrupt command file: %s" % src.name)
    row["result"] = result
    row["done_ts"] = time.time_ns()
    atomic_write_json(ddir / src.name, row)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(src)
