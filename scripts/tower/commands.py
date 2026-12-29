"""Command queue between the Tower API and the per-repo orchestrator, with a full lifecycle.

A command file moves through these directories under ``$TOWER_HOME/<repo>/``, keeping its
``<ts>-<id>.json`` name:

  commands/            pending: submitted, not yet claimed
  commands-running/    claimed by the orchestrator (renamed in before anything is acted on)
  commands-done/       finished, with ``status`` ok | error | dry_run | expired and ``result``
  commands-rejected/   unreadable or invalid on claim (``status`` rejected); never acted on

The claim is a rename, so a command is acted on at most once: a crash after the claim leaves the file
in commands-running/, and ``recover_running`` finishes it as an error ("interrupted") instead of
replaying it. A pending command older than its ``ttl_secs`` (default 600 s, None = never) is finished
as ``expired`` when claimed, and reported as expired by ``status``/``recent`` before that.

Public API:
  KINDS, MERGE_ACTIONS, STATUSES, DEFAULT_TTL_SECS
  validate(kind, payload)                 raise ValueError for an unknown kind or a bad payload
  submit(repo, kind, payload, ttl_secs=DEFAULT_TTL_SECS) -> id
  pending(repo) -> list[dict]             readable queued commands, in submit order
  claim_one(repo, now_ns=None) -> dict | None
                                          claim the oldest queued command; see its docstring
  finish(repo, id, status, detail=None, receipt_id=None, result=None)
  recover_running(repo) -> list[id]       finish every left-over running command as interrupted
  complete(repo, id, result)              finish a pending or running command from a result dict
  status(repo, id) -> record | None       the API record (see ``record``)
  recent(repo, n=20) -> list[record]      newest first, across every directory
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional, TypeGuard

from scripts.flow3 import human_steps, signoff, stop_actions

from . import tickets
from .paths import repo_dir
from .store import atomic_write_json, read_json
from .util import iso_from_ns, one_line

MERGE_ACTIONS = ("merge", "send_back", "finish_sonnet", "finish_hand", "update", "stop")
STATUSES = ("pending", "running", "ok", "error", "dry_run", "expired", "rejected")
DEFAULT_TTL_SECS = 600

# Issue number bounds: 1 to 2^31-1 (2147483647)
MIN_ISSUE = 1
MAX_ISSUE = 2147483647

# kind -> required payload keys
KINDS: dict[str, tuple[str, ...]] = {
    "reply": ("issue", "text"),
    "answer_option": ("issue", "card", "option"),
    "merge": ("issue", "action"),
    "resume": ("issue",),
    "release_resume": ("issue",),
    "commit_resume": ("issue",),
    "commit_release_resume": ("issue",),
    "abandon": ("issue",),
    "signoff": ("issue", "followups"),
    "recheck": ("issue",),
    "resume_note": ("issue", "text"),
    "raise_budget": ("issue", "usd", "confirmed"),
    "read_note": ("issue", "text"),
    "say_note": ("issue", "text"),
    "add": ("issue", "title"),
    "set_priority": ("issue", "priority"),
    "set_requires": ("issue", "requires"),
    "pause": ("paused",),
    "retire_precedent": ("decision_key", "retired"),
    "requeue": ("issue",),
    "close_epic": ("issue",),
    "start_split": ("issue",),
    "check_move": ("key", "ticket", "enqueued", "to"),
    "check_limit": ("value",),
    "make_rule": ("issue", "epic", "text"),
    "hold": ("scope",),
    "release": ("scope",),
    "run_anyway": ("issue", "text_sha"),
    "remove_not_fit": ("issue",),
    "step_done": ("repo", "issue", "step"),
    "step_drop": ("repo", "issue", "step", "reason"),
    "step_reopen": ("repo", "issue", "step"),
    "step_confirm": ("repo", "issue", "keep", "build"),
}

STEP_KINDS = ("step_done", "step_drop", "step_reopen", "step_confirm")
STEP_OUTCOMES = ("finished", "not_happening")
STEP_BUILDS = ("build", "steps_only", "dont_build")
STEP_KEEP_MAX = 50
_STEP_ID_RE = human_steps.STEP_ID_RE
# Words a person typed on a card. Only resume_note resumes; read_note proposes and say_note saves (#1398).
NOTE_KINDS = ("resume_note", "read_note", "say_note")
REQUIRE_SOURCES = ("github-link", "body", "sub-issue", "task-list")
CHECK_MOVES = ("front", "up", "down")
CHECK_LIMIT_MAX = 8
RULE_TEXT_MAX = 2000

_ID_RE = re.compile(r"^[0-9a-f]{1,32}$")
_QUEUE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TICKET_RE = re.compile(r"^\d{1,20}\.json$")
_NAME_RE = re.compile(r"^(\d{1,20})-([0-9a-f]{1,32})\.json$")
# ids and names are matched with fullmatch(): a `$` with match() also accepts a trailing newline.
# flow3's reply splitter treats a line starting with `#<n>:` as the start of another ticket's answer.
_FRAME_RE = re.compile(r"^#\d+:")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_RULE_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # a rule may span lines
_HOLD_SCOPES = ("ticket", "epic", "repo")
_STEP_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # step text keeps tab, newline and CR, as the CLI does
_HOLD_CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")  # a hold reason or say line may span lines
HOLD_TEXT_MAX = 2000
FOLLOWUPS_MAX = 500
_FOLLOWUP_RE = re.compile(r"^f\d{1,6}$")  # a sign-off item's id
_HEAD_RE = re.compile(r"^[0-9a-f]{7,64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")  # a suitability text hash: sha256 hex, lowercase
_TOKEN_RE = re.compile(r"^[0-9a-f]{12}$")  # a put-away confirmation token: 12 lowercase hex characters
_last_ts = [0]
_ts_lock = threading.Lock()

PENDING, RUNNING, DONE, REJECTED = "commands", "commands-running", "commands-done", "commands-rejected"


def _is_int(v: Any) -> TypeGuard[int]:
    return isinstance(v, int) and not isinstance(v, bool)


def _plain_string(kind: str, key: str, value: Any) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError("%s: %s must be a non-empty string" % (kind, key))
    if _CONTROL_RE.search(value):
        raise ValueError("%s: %s must not contain newlines or control characters" % (kind, key))


def validate(kind: Any, payload: Any) -> None:
    """Raise ValueError unless ``kind`` is known and ``payload`` has its required, well-formed fields."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError("unknown command kind: %r" % (kind,))
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    for key in KINDS[kind]:
        if key not in payload:
            raise ValueError("%s: missing field %r" % (kind, key))
    if "issue" in KINDS[kind] and not _is_int(payload["issue"]):
        raise ValueError("%s: issue must be an integer" % kind)
    if kind == "reply":
        text = payload["text"]
        if not isinstance(text, str):
            raise ValueError("reply: text must be a string")
        if any(_FRAME_RE.match(line) for line in text.splitlines()):
            raise ValueError("reply: a line may not start with '#<number>:' (that would address another ticket)")
    if kind == "answer_option":
        for key in ("card", "option"):
            _plain_string("answer_option", key, payload[key])
    if kind == "merge":
        action = payload["action"]
        if action not in MERGE_ACTIONS:
            raise ValueError("merge: action must be one of %s" % ", ".join(MERGE_ACTIONS))
        notes = payload.get("notes", "")
        if not isinstance(notes, str):
            raise ValueError("merge: notes must be a string")
        if action == "send_back" and not notes.strip():
            raise ValueError("merge: send_back needs notes saying what to change")
        flow = payload.get("flow")
        if flow is not None and (not isinstance(flow, str) or not flow or "/" in flow):
            raise ValueError("merge: flow must be a flow directory name")
        head = payload.get("head")
        if head is not None and (not isinstance(head, str) or not _HEAD_RE.fullmatch(head)):
            raise ValueError("merge: head must be a hex commit sha")
        if payload.get("followups") is not None:
            if action != "merge":
                raise ValueError("merge: followups go only with the action merge")
            _validate_followups(kind, payload["followups"])
    if kind == "signoff":
        _validate_followups(kind, payload["followups"])
    if kind == "add":
        if not isinstance(payload["title"], str) or not payload["title"]:
            raise ValueError("add: title must be a non-empty string")
        # A missing or null priority means "not given". A word from a payload queued before #1129 is
        # read as its number, and the payload carries the int from here on.
        if payload.get("priority") is not None:
            try:
                payload["priority"] = tickets.parse_priority(payload["priority"])
            except ValueError as exc:
                raise ValueError("add: %s" % exc) from None
        # A pending payload written before #783 carries depends_on, read as requires.
        for key in ("requires", "related", "depends_on"):
            links = payload.get(key, [])
            if not isinstance(links, list) or not all(_is_int(d) for d in links):
                raise ValueError("add: %s must be a list of integers" % key)
            if not all(MIN_ISSUE <= d <= MAX_ISSUE for d in links):
                raise ValueError("add: %s must be issue numbers from %d to %d" % (key, MIN_ISSUE, MAX_ISSUE))
        origins = payload.get("requires_source", {})
        if not isinstance(origins, dict) or not all(
                isinstance(k, str) and k.isdigit() and v in REQUIRE_SOURCES for k, v in origins.items()):
            raise ValueError("add: requires_source must map issue numbers to %s" % ", ".join(REQUIRE_SOURCES))
        if payload.get("kind") not in (None, "epic"):
            raise ValueError("add: kind must be epic")
        # A pending payload written before #637 may carry a free-text epic label; it is ignored.
        epic = payload.get("epic")
        if epic is not None and not isinstance(epic, str):
            raise ValueError("add: epic must be a string")
    if kind == "set_priority":
        try:
            payload["priority"] = tickets.parse_priority(payload["priority"])
        except ValueError as exc:
            raise ValueError("set_priority: %s" % exc) from None
    if kind == "set_requires":
        requires = payload["requires"]
        if not isinstance(requires, list) or not all(_is_int(d) for d in requires):
            raise ValueError("set_requires: requires must be a list of integers")
        if not all(MIN_ISSUE <= d <= MAX_ISSUE for d in requires):
            raise ValueError("set_requires: requires must be issue numbers from %d to %d" % (MIN_ISSUE, MAX_ISSUE))
    if kind == "check_move":
        if not isinstance(payload["key"], str) or not _QUEUE_KEY_RE.fullmatch(payload["key"]):
            raise ValueError("check_move: key must be a queue key")
        if not isinstance(payload["ticket"], str) or not _TICKET_RE.fullmatch(payload["ticket"]):
            raise ValueError("check_move: ticket must be a ticket file name like 0000000012.json")
        enq = payload["enqueued"]
        if isinstance(enq, bool) or not isinstance(enq, (int, float)):
            raise ValueError("check_move: enqueued must be a number")
        if payload["to"] not in CHECK_MOVES:
            raise ValueError("check_move: to must be one of %s" % ", ".join(CHECK_MOVES))
    if kind == "check_limit":
        value = payload["value"]
        if not _is_int(value) or not 0 <= value <= CHECK_LIMIT_MAX:
            raise ValueError("check_limit: value must be an integer from 0 to %d" % CHECK_LIMIT_MAX)
    if kind == "make_rule":
        if not _is_int(payload["epic"]):
            raise ValueError("make_rule: epic must be an integer")
        text = payload["text"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("make_rule: text must be a non-blank string")
        if len(text) > RULE_TEXT_MAX or _RULE_CONTROL_RE.search(text):
            raise ValueError("make_rule: text must be at most %d characters with no control characters"
                             % RULE_TEXT_MAX)
    if kind == "raise_budget":
        if payload["confirmed"] is not True:
            raise ValueError("raise_budget: a person must confirm the new limit")
        if not stop_actions.valid_usd(payload["usd"]):
            raise ValueError("raise_budget: usd must be an amount above 0 and at most %d" % int(stop_actions.MAX_USD))
    if kind in NOTE_KINDS:
        text = payload["text"]
        if not isinstance(text, str) or not text.strip():
            raise ValueError("%s: text must be a non-blank string" % kind)
        if len(text) > HOLD_TEXT_MAX or _HOLD_CONTROL_RE.search(text):
            raise ValueError("%s: text must be at most %d characters with no control characters other "
                             "than newline" % (kind, HOLD_TEXT_MAX))
    if kind == "read_note" and not isinstance(payload.get("from_suggestion", False), bool):
        raise ValueError("read_note: from_suggestion must be true or false")
    if kind in ("hold", "release"):
        _validate_scope(kind, payload)
    if kind == "hold":
        for key in ("reason", "say"):
            text = payload.get(key)
            if text is None:
                continue
            if not isinstance(text, str) or len(text) > HOLD_TEXT_MAX or _HOLD_CONTROL_RE.search(text):
                raise ValueError("hold: %s must be at most %d characters with no control characters other "
                                 "than newline" % (key, HOLD_TEXT_MAX))
    if kind == "run_anyway":
        sha = payload["text_sha"]
        if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
            raise ValueError("run_anyway: text_sha must be 64 lowercase hex characters")
    if kind == "abandon":
        for key in ("yes", "drop_steps", "close_issue"):
            if key in payload and not isinstance(payload[key], bool):
                raise ValueError("abandon: %s must be a boolean" % key)
        if "expect" in payload and (not isinstance(payload["expect"], str)
                                    or not _TOKEN_RE.fullmatch(payload["expect"])):
            raise ValueError("abandon: expect must be 12 lowercase hex characters")
    if kind == "pause" and not isinstance(payload["paused"], bool):
        raise ValueError("pause: paused must be a boolean")
    if kind == "retire_precedent":
        if not isinstance(payload["decision_key"], str) or not payload["decision_key"]:
            raise ValueError("retire_precedent: decision_key must be a non-empty string")
        if not isinstance(payload["retired"], bool):
            raise ValueError("retire_precedent: retired must be a boolean")
    if kind in STEP_KINDS:
        _validate_step(kind, payload)


def _step_text(kind: str, key: str, value: Any, limit: int) -> None:
    """A pasted or typed step text: a non-blank string, at most ``limit`` characters, no secret shape.

    The error never repeats the text (it may be a secret); it only names the shape found.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("%s: %s must be a non-blank string" % (kind, key))
    if len(value) > limit:
        raise ValueError("%s: %s is longer than %d characters, so it was not accepted" % (kind, key, limit))
    if _STEP_CONTROL_RE.search(value):
        raise ValueError("%s: %s must not contain control characters other than tab, newline and carriage return"
                         % (kind, key))
    shape = human_steps.secret_shape(value)
    if shape:
        raise ValueError("%s: %s looks like %s, so it was not accepted; do not paste secrets"
                         % (kind, key, shape))


def _validate_step(kind: str, payload: dict[str, Any]) -> None:
    """The four human-step commands: a repo name, an issue, a step id and their own fields."""
    try:
        repo_dir(payload["repo"])
    except (TypeError, ValueError):
        raise ValueError("%s: repo must be a repo name" % kind) from None
    if kind != "step_confirm":
        step = payload["step"]
        if not isinstance(step, str) or not _STEP_ID_RE.fullmatch(step):
            raise ValueError("%s: step must be a step id" % kind)
    if kind == "step_done" and payload.get("result") is not None:
        _step_text(kind, "result", payload["result"], human_steps.MAX_RESULT)
    if kind == "step_drop":
        _step_text(kind, "reason", payload["reason"], HOLD_TEXT_MAX)
        outcome = payload.get("outcome")
        if outcome is not None and outcome not in STEP_OUTCOMES:
            raise ValueError("step_drop: outcome must be one of %s" % ", ".join(STEP_OUTCOMES))
    if kind == "step_confirm":
        keep = payload["keep"]
        if not isinstance(keep, list) or len(keep) > STEP_KEEP_MAX or not all(
                isinstance(s, str) and _STEP_ID_RE.fullmatch(s) for s in keep):
            raise ValueError("step_confirm: keep must be a list of step ids")
        if payload["build"] not in STEP_BUILDS:
            raise ValueError("step_confirm: build must be one of %s" % ", ".join(STEP_BUILDS))


def _validate_followups(kind: str, value: Any) -> None:
    """followups: a non-empty map of sign-off item id (f1) to now, blocked, later or leave."""
    if not isinstance(value, dict) or not value or len(value) > FOLLOWUPS_MAX:
        raise ValueError("%s: followups must map 1 to %d ids to a choice" % (kind, FOLLOWUPS_MAX))
    for key, choice in value.items():
        if not isinstance(key, str) or not _FOLLOWUP_RE.fullmatch(key):
            raise ValueError("%s: a followups id must be f and digits, like f1" % kind)
        if not isinstance(choice, str) or choice not in signoff.CHOICES:
            raise ValueError("%s: the choice for %s must be one of %s" % (kind, key, ", ".join(signoff.CHOICES)))


def _validate_scope(kind: str, payload: dict[str, Any]) -> None:
    """hold/release: scope is ticket, epic or repo; target is an issue for ticket and epic, absent for repo."""
    scope = payload["scope"]
    if scope not in _HOLD_SCOPES:
        raise ValueError("%s: scope must be one of %s" % (kind, ", ".join(_HOLD_SCOPES)))
    target = payload.get("target")
    if scope == "repo":
        if target is not None:
            raise ValueError("%s: a repo scope takes no target" % kind)
        return
    if not _is_int(target) or not MIN_ISSUE <= target <= MAX_ISSUE:
        raise ValueError("%s: target must be an issue number from %d to %d for scope %s"
                         % (kind, MIN_ISSUE, MAX_ISSUE, scope))


def _write_private(path: Path, row: dict[str, Any]) -> None:
    """Write ``row`` readable only by the user (mode 0600): a dot-named temp file made 0600, then a rename.

    The temp file is created fresh (any left over from a killed run is removed first, so its old mode and content
    never carry over). ``recover_running`` sweeps what a killed process left behind.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(row, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


STALE_TEMP_SECS = 120.0


def sweep_temps(repo: str, now: Optional[float] = None) -> list[str]:
    """Remove dot-named ``*.json.tmp`` files older than STALE_TEMP_SECS from the command folders: a killed
    _write_private leaves one, and it may hold a pasted result. Returns the names removed."""
    out: list[str] = []
    when = time.time() if now is None else now
    for which in (PENDING, RUNNING, DONE, REJECTED):
        directory = _dir(repo, which)
        try:
            names = os.listdir(directory)
        except FileNotFoundError:
            continue
        for name in names:
            if not (name.startswith(".") and name.endswith(".json.tmp")):
                continue
            path = directory / name
            try:
                if when - path.stat().st_mtime > STALE_TEMP_SECS:
                    path.unlink()
                    out.append(name)
            except OSError:
                continue
    return out


def _write_row(path: Path, row: dict[str, Any]) -> None:
    """Write a command file. Human-step commands may carry a pasted result, so they are written private."""
    if row.get("kind") in STEP_KINDS:
        _write_private(path, row)
    else:
        atomic_write_json(path, row)


def _scrub(row: dict[str, Any]) -> dict[str, Any]:
    """A finished, expired or rejected step_done drops its pasted result. Returns a copy with it removed."""
    body = row.get("payload")
    if row.get("kind") == "step_done" and isinstance(body, dict) and "result" in body:
        return dict(row, payload={k: v for k, v in body.items() if k != "result"})
    return row


def _next_ts() -> int:
    """Strictly increasing nanosecond timestamp within this process."""
    with _ts_lock:
        ts = max(time.time_ns(), _last_ts[0] + 1)
        _last_ts[0] = ts
        return ts


def _dir(repo: str, which: str) -> Path:
    return repo_dir(repo) / which


def _commands_dir(repo: str) -> Path:
    return _dir(repo, PENDING)


def _done_dir(repo: str) -> Path:
    return _dir(repo, DONE)


def submit(repo: str, kind: str, payload: dict[str, Any], ttl_secs: Optional[float] = DEFAULT_TTL_SECS) -> str:
    """Validate and queue a command; return its id. Raises ValueError and writes nothing if refused.

    ``ttl_secs`` is how long the command may wait unclaimed before it expires (None: never).
    The file is written with ``atomic_write_json`` (a dot-named temp file, then a rename).
    """
    repo_dir(repo)  # refuse a bad repo name before anything else
    validate(kind, payload)
    if ttl_secs is not None and (not isinstance(ttl_secs, (int, float)) or isinstance(ttl_secs, bool)
                                 or ttl_secs <= 0):
        raise ValueError("ttl_secs must be a positive number or None")
    cid = uuid.uuid4().hex[:16]
    ts = _next_ts()
    row = {"id": cid, "kind": kind, "payload": payload, "ts": ts, "ttl_secs": ttl_secs}
    _write_row(_commands_dir(repo) / ("%020d-%s.json" % (ts, cid)), row)
    return cid


def _final_files(directory: Path) -> list[Path]:
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        return []
    return [directory / n for n in sorted(names) if n.endswith(".json") and not n.startswith(".")]


def _read_row(path: Path) -> Optional[dict[str, Any]]:
    try:
        row = read_json(path)
    except OSError:
        return None
    return row if isinstance(row, dict) else None


def pending(repo: str) -> list[dict[str, Any]]:
    """Return readable queued commands in submit order; temp, non-final and unreadable files are skipped."""
    out: list[dict[str, Any]] = []
    for path in _final_files(_commands_dir(repo)):
        row = _read_row(path)
        if row is not None and "id" in row and "kind" in row:
            out.append(row)
    return out


def _expired(row: dict[str, Any], now_ns: int) -> bool:
    ttl = row.get("ttl_secs", DEFAULT_TTL_SECS)
    ts = row.get("ts")
    if not isinstance(ts, int) or isinstance(ts, bool) or not isinstance(ttl, (int, float)):
        return False
    return now_ns - ts > ttl * 1e9


def _move(src: Path, dest_dir: Path, row: dict[str, Any]) -> None:
    if dest_dir.name in (DONE, REJECTED):  # finished, expired or rejected: the pasted result is not kept
        row = _scrub(row)
    _write_row(dest_dir / src.name, row)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(src)


def _id_from_name(name: str) -> str:
    m = _NAME_RE.fullmatch(name)
    return m.group(2) if m else ""


def claim_one(repo: str, now_ns: Optional[int] = None) -> Optional[dict[str, Any]]:
    """Claim the oldest queued command and return it, or None when the queue is empty.

    The file is renamed into commands-running/ first. The returned row carries ``status``:
      "running"   the caller must act on it, then call ``finish`` (or ``complete``)
      "rejected"  unreadable, a bad id or an invalid payload: moved to commands-rejected/, never acted on
      "expired"   older than its ttl: finished as expired in commands-done/, never acted on
    A file another process claimed first is skipped.
    """
    now = time.time_ns() if now_ns is None else now_ns
    rdir = _dir(repo, RUNNING)
    for src in _final_files(_commands_dir(repo)):
        rdir.mkdir(parents=True, exist_ok=True)
        claimed = rdir / src.name
        try:
            os.rename(src, claimed)
        except FileNotFoundError:
            continue  # someone else claimed it
        row = _read_row(claimed)
        problem = ""
        if row is None:
            problem = "unreadable command file"
        elif not isinstance(row.get("id"), str) or not _ID_RE.fullmatch(row["id"]) or row["id"] != _id_from_name(src.name):
            problem = "command id does not match its file name"
        else:
            try:
                validate(row.get("kind"), row.get("payload"))
            except ValueError as exc:
                problem = one_line(exc)
        if problem:
            rec = dict(row or {}, id=_id_from_name(src.name) or (row or {}).get("id"), status="rejected",
                       detail=problem, done_ts=time.time_ns(), receipt_id=None,
                       result={"ok": False, "error": problem})
            _move(claimed, _dir(repo, REJECTED), rec)
            return rec
        assert row is not None
        if _expired(row, now):
            detail = "expired: no orchestrator claimed it within %ss" % row.get("ttl_secs", DEFAULT_TTL_SECS)
            rec = dict(row, status="expired", detail=detail, done_ts=time.time_ns(), receipt_id=None,
                       result={"ok": False, "error": detail})
            _move(claimed, _done_dir(repo), rec)
            return rec
        return dict(row, status="running")
    return None


def finish(repo: str, id: str, status: str, detail: Optional[str] = None, receipt_id: Optional[str] = None,
           result: Optional[dict[str, Any]] = None) -> None:
    """Finish command ``id`` (running or still pending) into commands-done/. Safe to repeat.

    ValueError for a bad id, a status that is not a finished status, or an unknown command.
    """
    if not _ID_RE.fullmatch(id):
        raise ValueError("invalid command id: %r" % (id,))
    if status not in ("ok", "error", "dry_run", "expired"):
        raise ValueError("invalid finished status: %r" % (status,))
    suffix = "-%s.json" % id
    src = None
    for which in (RUNNING, PENDING):
        src = next((p for p in _final_files(_dir(repo, which)) if p.name.endswith(suffix)), None)
        if src is not None:
            break
    if src is None:
        if any(p.name.endswith(suffix) for p in _final_files(_done_dir(repo))):
            return  # already finished
        raise ValueError("no such command: %s" % id)
    row = _read_row(src)
    if row is None:
        raise ValueError("corrupt command file: %s" % src.name)
    row.pop("status", None)
    row.update(status=status, detail=detail, receipt_id=receipt_id, done_ts=time.time_ns(),
               result=result if result is not None else {"ok": status in ("ok", "dry_run"), "error": detail})
    _move(src, _done_dir(repo), row)


def status_of_result(result: dict[str, Any]) -> tuple[str, Optional[str]]:
    """(status, detail) for an orchestrator result dict: dry_run, ok or error."""
    if result.get("ok"):
        gw = result.get("gateway")
        if isinstance(gw, dict) and gw.get("dry_run"):
            return "dry_run", "dry run: flow3 was not called"
        return "ok", None
    err = result.get("error")
    return "error", one_line(err) if err else "error"


def complete(repo: str, id: str, result: dict[str, Any]) -> None:
    """Finish command ``id`` from an orchestrator result dict (status from ``status_of_result``)."""
    status, detail = status_of_result(result)
    receipt = result.get("receipt")
    finish(repo, id, status, detail, receipt if isinstance(receipt, str) else None, result)


def recover_running(repo: str) -> list[str]:
    """Finish every command left in commands-running/ (a crash mid-command) as an error. Never replays."""
    out: list[str] = []
    sweep_temps(repo)
    for path in _final_files(_dir(repo, RUNNING)):
        cid = _id_from_name(path.name)
        row = _read_row(path)
        if not cid or row is None:
            rec = dict(row or {}, id=cid, status="rejected", detail="unreadable command file",
                       done_ts=time.time_ns(), receipt_id=None, result={"ok": False, "error": "unreadable"})
            _move(path, _dir(repo, REJECTED), rec)
            continue
        finish(repo, cid, "error", "interrupted: the orchestrator stopped while this command ran; not retried")
        out.append(cid)
    return out


def record(row: dict[str, Any], where: str, now_ns: Optional[int] = None) -> dict[str, Any]:
    """The API shape of one command: id, kind, status, detail, submitted_at, finished_at, receipt_id, issue, action.

    ``issue`` and ``action`` (merge only) come from the payload, so the page can tell which ticket is in flight.
    """
    now = time.time_ns() if now_ns is None else now_ns
    detail = row.get("detail")
    status = row.get("status")
    receipt = row.get("receipt_id")
    if where == PENDING:
        status, detail = "pending", None
        if _expired(row, now):
            status, detail = "expired", "expired: no orchestrator claimed it in time"
    elif where == RUNNING:
        status, detail = "running", None
    elif status not in STATUSES:  # a done row written before the lifecycle existed
        raw = row.get("result")
        res: dict[str, Any] = raw if isinstance(raw, dict) else {}
        status = "ok" if res.get("ok") else "error"
        detail = None if res.get("ok") else res.get("error")
        receipt = res.get("receipt")
    body = row.get("payload")
    payload: dict[str, Any] = body if isinstance(body, dict) else {}
    issue, action = payload.get("issue"), payload.get("action")
    return {
        "issue": issue if _is_int(issue) else None,
        "action": action if row.get("kind") == "merge" and action in MERGE_ACTIONS else None,
        "id": str(row.get("id") or ""),
        "kind": str(row.get("kind") or "unknown"),
        "status": status,
        "detail": one_line(detail) if detail else None,
        "submitted_at": iso_from_ns(row.get("ts")),
        "finished_at": iso_from_ns(row.get("done_ts")) if where in (DONE, REJECTED) else None,
        "receipt_id": receipt if isinstance(receipt, str) and receipt else None,
    }


def _named(repo: str, path: Path, where: str) -> dict[str, Any]:
    row = _read_row(path) or {}
    if not row.get("id"):
        row["id"] = _id_from_name(path.name)
    if where == REJECTED:
        row["status"] = "rejected"
    return record(row, where)


def status(repo: str, id: str) -> Optional[dict[str, Any]]:
    """The record for command ``id``, or None when it is unknown (or the id is malformed)."""
    if not isinstance(id, str) or not _ID_RE.fullmatch(id):
        return None
    suffix = "-%s.json" % id
    for where in (DONE, REJECTED, RUNNING, PENDING):
        for path in _final_files(_dir(repo, where)):
            if path.name.endswith(suffix):
                return _named(repo, path, where)
    return None


def recent(repo: str, n: int = 20) -> list[dict[str, Any]]:
    """Up to ``n`` command records, newest submitted first, from every directory."""
    paths: list[tuple[str, Path, str]] = []
    for where in (PENDING, RUNNING, DONE, REJECTED):
        paths.extend((p.name, p, where) for p in _final_files(_dir(repo, where)))
    paths.sort(key=lambda t: t[0], reverse=True)
    return [_named(repo, p, where) for _name, p, where in paths[:max(0, n)]]
