"""The per-repo ticket registry that flow3 owns: priority, requirements, related links, kind, state, source.

Persisted at ``$FLOW3_HOME/<repo>/tickets.json`` (a JSON list, written atomically with fsync under an
flock on ``$FLOW3_HOME/<repo>/tickets.lock``). The registry is an index and intent record; the flow
dir's ``state.json`` is the status truth.

``state`` is authoritative only for ``source == "tower"`` queue handling, and every other reader takes
status from the flow dir.

``requires`` lists the issues (same repo) a Tower ticket waits for: it starts only once each is met. A requirement
is met when its flow or registry row is ``done``, or its issue is closed with merged work (merge evidence from
``deps``); with ``deps.strict_closed: false``, any closed issue counts. The verdicts come from ``deps.met``, the
same function the worktree step and the server use. A met requirement stays in the list. ``related`` is a hint for the human and the planner and never affects order; it may form cycles, while
``requires`` may not. ``required_by`` (the reverse of ``requires``) is computed on read and never stored.
``requires_source`` (optional) maps an imported requirement to where it came from (``github-link`` or ``body``).
Rows written before #783 carry ``depends_on``: reads treat it as ``requires`` and the next write converts the
row. For one release, every stored row also carries ``depends_on`` for backward compatibility with old Tower code.
**Stop Tower before updating flow3** to avoid confusion from old Tower code that ignores the new ``kind``
field.

A row with ``kind: "epic"`` is a ticket that requires others and never runs a flow: ``next_to_launch`` skips
it, and the orchestrator moves it between ``queued`` and ``ready_to_close``. ``epic_labels`` names, on read,
the epics requiring each issue. The free-text ``epic`` label of older rows is dropped.

A ``backfill``-sourced ``done`` row carries no merge evidence (for #663).

``next_to_launch`` is pure: the orchestrator feeds it ``load()`` and the flow rows.

Growth: rows are never pruned (``done`` and ``removed`` rows stay), and every write rewrites the whole
file under the lock. That is fine at today's size. Once a repo passes about 1,000 rows, old ``done``
and ``removed`` rows should be compacted; that is not built yet.
"""
from __future__ import annotations

import contextlib
import dataclasses
import datetime
import fcntl
import json
import logging
import os
import time
from pathlib import Path
from typing import (Any, Callable, Iterable, Iterator, Literal, Mapping, NewType, Optional, Sequence, TypedDict,
                    get_args)

from scripts.flow3 import deps
from scripts.flow3.deps import (  # re-exported for Tower, which must not import deps directly (ADR-0027)
    Conflict,
    Edge,
    Verdict,
    Why,
    body_requirements,
    dangling,
    find_cycle,
    lines_outside_fences,
    message_for,
    read_edges,
    task_list_refs,
)
from scripts.flow3.split_status import finished_split
from scripts.workflow.fsutil import atomic_write_text

log = logging.getLogger("flow3")

# A ticket's priority: a whole number from 0 (lowest) to 100 (most urgent), 30 by default (#1129).
# Rows written before #1129 hold one of four words; reads convert them with PRIORITY_WORDS, and the
# words stay accepted as input aliases. Band is the four-step view the model-slot queue uses.
Priority = NewType("Priority", int)
Band = Literal["urgent", "high", "normal", "low"]
State = Literal["queued", "launched", "launch_failed", "done", "removed", "ready_to_close"]
Source = Literal["tower", "flow3", "backfill"]


class RequirementStatus(TypedDict):
    """One requirement entry as returned by requirement_status()."""

    issue: int
    met: bool
    why: deps.Why
    message: str


class Blocked(TypedDict):
    """A queued ticket held back by an unmet requirement whose verdict blocks it."""

    issue: int
    blocker: int
    why: deps.Why
    message: str


class _LaunchPlanBase(TypedDict):
    launch: list["Ticket"]
    blocked: list[Blocked]


class LaunchPlan(_LaunchPlanBase, total=False):
    """What next_to_launch() picked, and what it held back. ``resume`` is present only when restarts were given."""

    resume: list[int]


class SplitPartInput(TypedDict):
    """One open part of a split, as convert_split queues it: its issue, title and requirements."""

    issue: int
    title: str
    requires: list[int]


PRIORITY_MIN = 0
PRIORITY_MAX = 100
PRIORITY_DEFAULT = Priority(30)
PRIORITY_URGENT = Priority(100)
PRIORITY_WORDS: dict[str, int] = {"urgent": 100, "high": 65, "normal": 30, "low": 10}
STATES: tuple[str, ...] = get_args(State)
SOURCES: tuple[str, ...] = get_args(Source)
# The states each source may write through ensure(). flow3 and backfill rows only mirror a flow
# (running or finished); the queue states belong to Tower.
SOURCE_STATES: dict[str, tuple[str, ...]] = {
    "tower": STATES,
    "flow3": ("launched", "done"),
    "backfill": ("launched", "done"),
}
MAX_LAUNCH_ATTEMPTS = 3
BACKOFF_BASE_SECS = 30
BACKOFF_MAX_SECS = 600
# FlowDir.create waits about 250 ms (5 retries x 50 ms) for the registry lock, then warns and goes on
# without a row: a flow must never fail to start because Tower holds the lock. The miss is recovered
# later, because set_priority and backfill record any flow dir that has no row.
CREATE_LOCK_RETRIES = 5
CREATE_LOCK_RETRY_SECS = 0.05
# Mutators wait this long for the registry lock, then raise RegistryBusy. The sections under the lock
# are short, so a live but stuck holder must not hang a Tower tick or a command handler forever.
MUTATOR_LOCK_SECS = 10

Ticket = dict[str, Any]

# (path, st_mtime_ns, st_size) of each registry file already warned about: load() runs on every Tower
# poll, so a damaged file warns once per change to it, not once per poll.
_WARNED: set[tuple[str, int, int]] = set()

# (issue, source) of each damaged-source row already warned about, so source_of() (called per row per
# tick) logs once per damaged row, not once per call. Bounded so a corrupt file cannot grow it forever.
_WARNED_SOURCES: set[tuple[str, str]] = set()
_WARNED_SOURCES_MAX = 256


class RegistryBusy(Exception):
    """The ticket registry lock is held by another process and the bounded wait ran out."""

    def __init__(self, lock_path: Path) -> None:
        super().__init__(f"ticket registry is busy: {lock_path}")


class RegistryCorrupt(ValueError):
    """The ticket registry file is unreadable or not a JSON list, so a mutator refuses to overwrite it.

    It subclasses ValueError on purpose: existing ``except ValueError`` handlers (Tower's command
    receipts among them) report a damaged registry as a one-line failure. Catch RegistryCorrupt first
    to tell a damaged store apart from bad input.
    """

    def __init__(self, path: Path) -> None:
        super().__init__(f"ticket registry {path} is unreadable; refusing to overwrite it")


@dataclasses.dataclass(frozen=True)
class FlowInfo:
    """What the registry needs from one flow dir: its issue, flow status, title and creation time."""

    issue: int
    status: str
    title: str
    created: Optional[str]
    finished_split: bool = False


def home_dir() -> Path:
    """The registry home: $FLOW3_HOME when non-empty, else ~/.claude/flow3. Never created."""
    raw = os.environ.get("FLOW3_HOME")
    return Path(raw) if raw else Path.home() / ".claude" / "flow3"


def repo_dir(repo: str) -> Path:
    """``home_dir() / repo``, never created.

    Raises ValueError for an empty name, a name containing '/', a backslash, a NUL or '..', a dots-only
    name, or a name starting with '-' (the same rule as ``scripts.tower.paths.repo_dir``).
    """
    if (
        not repo
        or any(c in repo for c in ("/", "\\", "\x00"))
        or ".." in repo
        or set(repo) == {"."}
        or repo.startswith("-")
    ):
        raise ValueError(f"invalid repo name: {repo!r}")
    return home_dir() / repo


def registry_path(repo: str) -> Path:
    """The repo's ``tickets.json`` path. Never creates directories. ValueError for a bad repo name."""
    return repo_dir(repo) / "tickets.json"


def _lock_path(repo: str) -> Path:
    return repo_dir(repo) / "tickets.lock"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


@contextlib.contextmanager
def _locked(repo: str, retries: Optional[int]) -> Iterator[None]:
    """Hold an exclusive flock on the repo's tickets.lock. Creates the lock file and repo dir if needed.

    With retries=None, block indefinitely. With an int, retry that many times with
    CREATE_LOCK_RETRY_SECS sleeps between attempts, then raise RegistryBusy. Only a held lock
    (BlockingIOError) is retried; any other OSError from opening or locking propagates as is. The body
    runs outside the retry loop, so an error raised by the caller is never retried.
    """
    lock_path = _lock_path(repo)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        if retries is None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            for attempt in range(retries + 1):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if attempt >= retries:
                        raise RegistryBusy(lock_path) from None
                    time.sleep(CREATE_LOCK_RETRY_SECS)
        yield
    finally:
        os.close(fd)


def _warn_once(path: Path, msg: str, *args: Any) -> None:
    """Log ``msg`` as a warning once per (path, mtime, size) of the registry file."""
    try:
        st = path.stat()
    except OSError:
        log.warning(msg, *args)
        return
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _WARNED:
        return
    _WARNED.add(key)
    log.warning(msg, *args)


def _valid_row(row: Any) -> bool:
    """A registry row is a dict whose ``issue`` is an int (not a bool)."""
    issue = row.get("issue") if isinstance(row, dict) else None
    return isinstance(issue, int) and not isinstance(issue, bool)


def _int_list(value: Any) -> list[int]:
    """``value`` as a list of ints when it is a list of ints (bools excluded), else ``[]``."""
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, int) and not isinstance(v, bool)]


def _normalize(row: Ticket) -> Ticket:
    """The row with ``requires`` and ``related`` set and any pre-#783 ``depends_on`` folded into
    ``requires`` (an existing ``requires`` wins). Mutates and returns ``row``."""
    legacy = row.pop("depends_on", None)
    if "requires" not in row:
        row["requires"] = _int_list(legacy)
    row.setdefault("related", [])
    row.pop("epic", None)  # the pre-#637 free-text label
    row["priority"] = read_priority(row.get("priority"))  # pre-#1129 words become numbers
    return row


def load(repo: str) -> list[Ticket]:
    """Every valid ticket recorded for ``repo`` (including removed), in the order added.

    A missing or corrupt file, or a non-list, gives ``[]``. Rows that are not dicts with an int
    ``issue`` are dropped. Each such problem logs one warning per change to the file. Never creates a
    directory. A row stored with ``depends_on`` (before #783) is returned with it as ``requires``.
    """
    path = registry_path(repo)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        _warn_once(path, "flow3: ticket registry %s is unreadable: %s", path,
                   " ".join(str(exc).split())[:200])
        return []
    if not isinstance(data, list):
        _warn_once(path, "flow3: ticket registry %s is not a JSON list", path)
        return []
    rows = [_normalize(r) for r in data if _valid_row(r)]
    if len(rows) != len(data):
        _warn_once(path, "flow3: ticket registry %s has %d malformed row(s), skipped", path,
                   len(data) - len(rows))
    return rows


def _load_strict(repo: str) -> list[Ticket]:
    """Load for a mutator. A missing file gives []. RegistryCorrupt when unreadable, not a list, or
    holding a row that is not a dict with an int ``issue``. Rows are normalized (``depends_on`` becomes
    ``requires``), so the mutator's write converts old rows."""
    path = registry_path(repo)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise RegistryCorrupt(path) from exc
    if not isinstance(data, list) or not all(_valid_row(r) for r in data):
        raise RegistryCorrupt(path)
    return [_normalize(r) for r in data]


def load_strict(repo: str) -> list[Ticket]:
    """Public strict read of the registry (#1197): a missing file gives [], and RegistryCorrupt (a ValueError)
    when tickets.json cannot be read, is not a list, or holds a malformed row. Unlike ``load``, it never hides a
    damaged file, so a gate that needs the stored requirements can stop instead of passing."""
    return _load_strict(repo)


def _mutator_retries() -> int:
    """The retry count that makes a mutator's lock wait about MUTATOR_LOCK_SECS (see _locked)."""
    return int(MUTATOR_LOCK_SECS / CREATE_LOCK_RETRY_SECS)


def _save(repo: str, rows: list[Ticket]) -> None:
    """Write rows as JSON to tickets.json atomically, fsyncing the file and its directory."""
    # For one release each stored row also carries ``depends_on``, so a Tower still running old code keeps its
    # dependencies. Reads fold it back into ``requires``.
    out = [{**row, "depends_on": list(row.get("requires") or [])} for row in rows]
    atomic_write_text(registry_path(repo), json.dumps(out), fsync=True)


def source_of(row: Ticket) -> Optional[Source]:
    """The row's source. A missing key or None means ``tower`` (rows written before #675). ``flow3`` and
    ``backfill`` are returned as they are. Any other value is damaged: a warning is logged and None is
    returned, and callers that choose work to launch skip such a row."""
    src = row.get("source")
    if src is None:
        return "tower"
    if src in SOURCES:
        return src
    key = (repr(row.get("issue"))[:40], repr(src)[:40])
    if key not in _WARNED_SOURCES and len(_WARNED_SOURCES) < _WARNED_SOURCES_MAX:
        _WARNED_SOURCES.add(key)
        log.warning("flow3: ticket row for issue %s has unknown source %s; it is skipped", key[0], key[1])
    return None


def parse_priority(value: object) -> Priority:
    """Strict parse of new priority input: an int 0-100 (not a bool), a string of decimal digits in
    0-100 (surrounding whitespace ignored), or a word of PRIORITY_WORDS in any case.

    Raises ValueError for anything else (bools, floats, ``"70.5"``, out-of-range numbers, junk).
    """
    number: Optional[int] = None
    if isinstance(value, int) and not isinstance(value, bool):
        number = value
    elif isinstance(value, str):
        text = value.strip()
        if text.isascii() and text.isdigit():
            number = int(text)
        elif text.lower() in PRIORITY_WORDS:
            number = PRIORITY_WORDS[text.lower()]
    if number is None or not PRIORITY_MIN <= number <= PRIORITY_MAX:
        raise ValueError(f"invalid priority {value!r} (use a whole number 0-100, or urgent/high/normal/low)")
    return Priority(number)


def read_priority(value: object) -> Priority:
    """Total read of a stored priority: ``parse_priority(value)`` when that succeeds, else
    PRIORITY_DEFAULT (including None). Never raises."""
    try:
        return parse_priority(value)
    except ValueError:
        return PRIORITY_DEFAULT


def band(p: int) -> Band:
    """The four-step band of a priority: 100 urgent, 65-99 high, 30-64 normal, 0-29 low."""
    if p >= PRIORITY_URGENT:
        return "urgent"
    if p >= 65:
        return "high"
    if p >= 30:
        return "normal"
    return "low"


def _check_state_source(state: str, source: str) -> None:
    if state not in STATES:
        raise ValueError(f"invalid state {state!r} (use one of: {', '.join(STATES)})")
    if source not in SOURCES:
        raise ValueError(f"invalid source {source!r} (use one of: {', '.join(SOURCES)})")
    allowed = SOURCE_STATES[source]
    if state not in allowed:
        raise ValueError(f"state {state!r} is not valid for source {source!r} (use one of: {', '.join(allowed)})")


def _find(rows: list[Ticket], issue: int) -> Ticket:
    for row in rows:
        if row["issue"] == issue:
            return row
    raise KeyError(issue)


def _cycle_path(rows: list[Ticket], issue: int, new_requires: list[int]) -> Optional[list[int]]:
    """The loop that adding ``issue`` requiring ``new_requires`` would close, as ``[issue, ..., issue]``, or None.

    Only a loop through ``issue`` itself counts; an existing loop elsewhere is ignored.
    """
    graph = {r["issue"]: _int_list(r.get("requires")) for r in rows
             if r["issue"] != issue and r.get("state") != "removed"}
    parent: dict[int, int] = {}
    stack: list[tuple[int, int]] = [(d, issue) for d in new_requires]
    while stack:
        node, via = stack.pop()
        if node == issue:
            chain: list[int] = []
            cur = via
            while cur != issue:
                chain.append(cur)
                cur = parent[cur]
            return [issue] + chain[::-1] + [issue]
        if node in parent:
            continue
        parent[node] = via
        stack.extend((n, node) for n in graph.get(node, []))
    return None


def cycle_message(loop: list[int]) -> str:
    """The one refusal wording for a dependency cycle, e.g. 'dependency cycle: #5 -> #6 -> #5'."""
    return 'dependency cycle: ' + ' -> '.join('#%d' % n for n in loop)


def _parse_iso(ts: Any) -> Optional[datetime.datetime]:
    """Parse an ISO-8601 timestamp; a trailing ``Z`` means UTC and a naive time is taken as UTC.

    Returns None for anything that is not a non-empty string in ISO form.
    """
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def _iso(now: datetime.datetime) -> str:
    """Format a datetime as ISO-8601 UTC."""
    return now.astimezone(datetime.timezone.utc).isoformat()


def _new_row(issue: int, title: str, *, state: str, source: str, priority: Optional[int],
             requires: list[int], related: list[int], stamp: str) -> Ticket:
    return {
        "issue": issue,
        "title": title,
        "priority": PRIORITY_DEFAULT if priority is None else priority,
        "requires": requires,
        "related": related,
        "added": stamp,
        "state": state,
        "source": source,
    }


def _backfill_state(status: str) -> str:
    """The registry state for a row recorded from a flow dir with this flow status."""
    return "done" if status == "done" else "launched"


FlowStatusLookup = Callable[[int], Optional[str]]


def _ensure_locked(
    rows: list[Ticket],
    issue: int,
    title: str,
    *,
    repo: str,
    state: str,
    source: str,
    priority: Optional[int] = None,
    kind: Optional[str] = None,
    requires: Optional[list[int]] = None,
    related: Optional[list[int]] = None,
    stamp: str,
    flow_status: Optional[FlowStatusLookup] = None,
    requires_source: Optional[dict[str, str]] = None,
) -> tuple[Ticket, bool]:
    """The upsert rules behind ``ensure``; the caller holds the lock. Mutates rows in place.

    Returns (row, changed). ``flow_status`` maps an issue to its flow dir's status (None when there is
    no flow dir); it is consulted only by rule 2. The rules are documented on ``ensure``.
    """
    deps = list(requires or [])
    links = list(related or [])
    origins = {k: v for k, v in (requires_source or {}).items() if k.isdigit() and int(k) in deps}
    _check_state_source(state, source)
    if priority is not None:
        priority = parse_priority(priority)
    loop = _cycle_path(rows, issue, deps)
    if loop is not None:
        raise ValueError(cycle_message(loop))

    def fresh() -> Ticket:
        row = _new_row(issue, title, state=state, source=source, priority=priority,
                       requires=deps, related=links, stamp=stamp)
        if kind == "epic":
            row["kind"] = kind
        if origins:
            row["requires_source"] = origins
        return row

    idx = next((i for i, r in enumerate(rows) if r["issue"] == issue), None)
    tower_add = source == "tower" and state == "queued"

    # An epic never runs a flow, so an issue with a live flow cannot become one.
    if tower_add and kind == "epic" and flow_status is not None and flow_status(issue) not in (None, "done", "split"):
        raise ValueError(f"issue {issue} has a running flow and cannot be an epic")

    # Rule 1: no row -> append one.
    if idx is None:
        row = fresh()
        rows.append(row)
        return row, True

    existing = rows[idx]
    existing_state = existing.get("state")

    # Rule 2: a Tower add on a live row flow3 or backfill recorded. Decided by the flow dir: a live
    # flow is adopted (Tower's priority, epic, requires and related are written; state, source, title and
    # added are kept, so it never enters the queue); a done flow is refused; no flow dir (abandoned
    # or removed by hand) means the row is stale and a fresh Tower row replaces it.
    if tower_add and existing_state != "removed" and source_of(existing) != "tower":
        status = flow_status(issue) if flow_status is not None else "running"
        if status == "done":
            raise ValueError(f"issue {issue} is already done")
        if kind == "epic" and status == "split":
            if existing_state == "done":
                raise ValueError(f"issue {issue} is already done")
            # A finished split becomes an epic in place: queued as a Tower row, never run as a flow.
            union = _int_list(existing.get("requires"))
            union += [n for n in deps if n not in union]
            loop = _cycle_path(rows, issue, union)
            if loop:
                raise ValueError(cycle_message(loop))
            also = _int_list(existing.get("related"))
            also += [n for n in links if n not in also]
            existing.update(kind=kind, source="tower", state="queued", attempts=0, last_error=None,
                            next_attempt_at=None, launched_at=None, requires=union, related=also)
            if origins:
                existing["requires_source"] = {**origins, **(existing.get("requires_source") or {})}
            if priority is not None:
                existing["priority"] = priority
            if not existing.get("title") and title:
                existing["title"] = title
            return existing, True
        if status is None:
            if priority is None:
                priority = read_priority(existing.get("priority"))
            row = fresh()
            rows[idx] = row
            return row, True
        # A re-add with no priority keeps the stored one (#1129 D8).
        if priority is not None:
            existing["priority"] = priority
        existing.update(requires=deps, related=links)
        existing.pop("requires_source", None)
        if origins:
            existing["requires_source"] = origins
        if not existing.get("title") and title:
            existing["title"] = title
        return existing, True

    # An epic add on a live Tower row marks it an epic and adds the new links; nothing is removed.
    if tower_add and existing_state != "removed" and kind == "epic":
        if existing_state == "done":
            raise ValueError(f"issue {issue} is already done")
        if existing_state == "launched" and (flow_status is None or flow_status(issue) != "split"):
            raise ValueError(f"issue {issue} is already launched")
        union = _int_list(existing.get("requires"))
        union += [n for n in deps if n not in union]
        loop = _cycle_path(rows, issue, union)
        if loop is not None:
            raise ValueError(cycle_message(loop))
        also = _int_list(existing.get("related"))
        also += [n for n in links if n not in also]
        existing.update(kind=kind, requires=union, related=also, state="queued", attempts=0,
                        last_error=None, next_attempt_at=None, launched_at=None)
        if origins:
            existing["requires_source"] = {**origins, **(existing.get("requires_source") or {})}
        if priority is not None:
            existing["priority"] = priority
        if not existing.get("title") and title:
            existing["title"] = title
        return existing, True

    # Rule 3: a Tower add on a live Tower row -> refused.
    if tower_add and existing_state != "removed":
        if existing_state == "launched":
            raise ValueError(f"issue {issue} is already recorded and has launched, so tower requires cannot change it "
                             f"(hold it with: python3 -m scripts.tower hold {issue} --repo {repo})")
        if existing_state == "done":
            raise ValueError(f"issue {issue} is already recorded and done, so tower requires cannot change it")
        raise ValueError(f"issue {issue} is already recorded (replace its whole requirement list with: "
                         f"python3 -m scripts.tower requires {issue} --repo {repo} --on A,B)")

    # Rule 4: a Tower add on a removed row -> a fresh row replaces it.
    if tower_add:
        row = fresh()
        rows[idx] = row
        return row, True

    # Rule 5: launched on a launched row -> no change. A live epic is never launched by a resume.
    if state == "launched" and existing_state == "launched":
        return existing, False
    if state == "launched" and existing_state != "removed" and existing.get("kind") == "epic":
        return existing, False

    # Rule 6: launched on any other row -> reactivate it, keeping its source. A Tower row gets
    # launched_at now, so Tower's grace check can fail it if the flow goes away.
    if state == "launched":
        existing.update(
            state="launched",
            attempts=0,
            last_error=None,
            next_attempt_at=None,
            launched_at=stamp if source_of(existing) == "tower" else None,
        )
        return existing, True

    # Rule 7: any other transition -> set the state, keeping the row's source.
    existing["state"] = state
    return existing, True


def ensure(
    repo: str,
    issue: int,
    title: str,
    *,
    state: str,
    source: str,
    priority: Optional[int | str] = None,
    kind: Optional[str] = None,
    requires: Optional[Iterable[int]] = None,
    related: Optional[Iterable[int]] = None,
    now: Optional[str] = None,
    lock_retries: Optional[int] = None,
    requires_source: Optional[dict[str, str]] = None,
) -> Ticket:
    """Record ``issue`` in the registry, or update its row, under the registry lock. Returns the row.

    ``source`` names the writer and must allow ``state`` (see SOURCE_STATES): ``tower`` may write any
    state; ``flow3`` and ``backfill`` only ``launched`` or ``done``. ``now`` is the ISO stamp for a new
    row's ``added`` (default: now). ``lock_retries`` bounds the lock wait (default: about MUTATOR_LOCK_SECS).
    ``priority`` is parsed with ``parse_priority`` (a number 0-100 or an old word); None means not
    given: a new row gets PRIORITY_DEFAULT and an adopted row keeps its own.

    The first rule that matches wins:

    1. No row: a new row stores every argument.
    2. Tower add (``tower``/``queued``) on a live ``flow3`` or ``backfill`` row: with a live flow dir,
       the row is adopted (requires and related are written, and priority when given; state, source,
       added, a non-empty title and, with no priority given, the stored priority are kept); with no flow dir, a fresh Tower row replaces it; a done flow is
       refused. With ``kind="epic"`` and a finished split (the flow stopped as ``split``), the row is
       converted in place to a queued Tower epic (source ``tower``, attempts and launch fields cleared,
       requires and related unioned, requires_source merged, priority written when given, an empty
       title filled).
    3. Tower add on a live Tower row: refused, unless ``kind`` is ``"epic"``: then the row becomes an
       epic, the new requires and related are added to its own, and it is queued again. A launched
       row is refused too, unless its flow is a finished split (then it goes through the same union).
    4. Tower add on a removed row: a fresh row replaces it.
    5. ``launched`` on a launched row: nothing changes. ``launched`` on a live epic row (any state but
       removed): nothing changes either, and the row is returned unchanged, so a resume cannot turn an
       epic back into a launched row.
    6. ``launched`` on any other row: it becomes launched with attempts, last_error and
       next_attempt_at cleared, its source kept, and ``launched_at`` set to ``now`` for a Tower row.
    7. Anything else: only ``state`` is written; the source is kept.

    Rules 5 to 7 ignore title, priority, kind, requires and related.
    A ``kind="epic"`` add is refused for an issue with a live flow: an epic never runs one. A finished
    split is not live, so it may become an epic.

    The flow status used by rules 2 and 3 is ``issue_flow_status``: over every flow dir of the issue.

    Raises:
        ValueError: a bad state, source, (state, source) pair or priority; a ``requires`` cycle
            (including requiring itself; ``related`` may form cycles); rule 2 on a done flow; rule 3.
        RegistryCorrupt: tickets.json cannot be parsed (a ValueError too).
        RegistryBusy: ``lock_retries`` ran out.
        OSError: the lock or the file could not be opened or written.
    """
    prio = None if priority is None else parse_priority(priority)
    deps = [int(d) for d in requires] if requires is not None else []
    links = [int(d) for d in related] if related is not None else []
    stamp = now if now is not None else _now_iso()

    def flow_status(i: int) -> Optional[str]:
        return issue_flow_status(repo, i)

    with _locked(repo, _mutator_retries() if lock_retries is None else lock_retries):
        rows = _load_strict(repo)
        row, changed = _ensure_locked(
            rows, issue, title, repo=repo, state=state, source=source, priority=prio, kind=kind,
            requires=deps, related=links, stamp=stamp, flow_status=flow_status,
            requires_source=requires_source,
        )
        if changed:
            _save(repo, rows)
    return row


def add(
    repo: str,
    issue: int,
    title: str = "",
    priority: Optional[int | str] = None,
    requires: Iterable[int] = (),
    now: Optional[str] = None,
    related: Iterable[int] = (),
    requires_source: Optional[dict[str, str]] = None,
    kind: Optional[str] = None,
) -> Ticket:
    """Record a new queued Tower ticket and return its row (``ensure`` rules 1 to 4).

    Raises ValueError (one line) for a bad priority, a ``requires`` cycle (including requiring itself),
    an issue already recorded by Tower and not removed, or an issue whose flow is done. Re-adding a
    removed issue replaces it. A row flow3 or backfill recorded is adopted when its flow dir is live
    (Tower's requires and related, and its priority when given, are written onto it; its state and
    source are kept), and replaced by a fresh queued row when no flow dir exists (that row keeps
    the old priority when none is given).
    """
    return ensure(repo, issue, title, state="queued", source="tower", priority=priority,
                  requires=requires, related=related, kind=kind, now=now, requires_source=requires_source)


def _index_of(rows: list[Ticket], issue: int) -> Optional[int]:
    return next((i for i, r in enumerate(rows) if r["issue"] == issue), None)


def convert_split(
    repo: str,
    parent: int,
    title: str,
    parts: Sequence[SplitPartInput],
    *,
    children: Iterable[int],
    now: Optional[str] = None,
) -> Ticket:
    """Convert a finished split into an epic and queue its open parts, in one locked write. Returns the parent row.

    ``parts`` are the open parts to queue (each with its requirements). ``children`` are the numbers of
    every part, closed ones included; all of them go into the parent's requires. A part with no row, a
    removed row, or a non-Tower row whose flow is gone (stale) gets a fresh queued Tower row (a stale row
    keeps its priority); a done row is left alone; any other live row has its requires unioned in and keeps
    its state and source. The parent becomes a Tower epic: a parent already an epic in ``queued`` or
    ``ready_to_close`` keeps its state, except that a ``ready_to_close`` parent whose unioned requires differ
    from its old ones goes back to ``queued`` in the same write (as ``set_requires`` does); any other becomes
    ``queued`` with the launch fields cleared; a missing or removed parent row gets a fresh one. Nothing is
    written when the parent is done, its ``issue_flow_status`` is not ``split``, or a loop runs through the
    parent or a touched part (an existing loop elsewhere in the registry does not refuse).

    Raises ValueError for those cases; RegistryCorrupt, RegistryBusy and OSError as ``ensure`` does.
    """
    kids = list(dict.fromkeys(int(c) for c in children))
    stamp = now if now is not None else _now_iso()
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        before = json.dumps(rows, sort_keys=True)
        pidx = _index_of(rows, parent)
        if pidx is not None and rows[pidx].get("state") == "done":
            raise ValueError(f"issue {parent} is already done")
        if issue_flow_status(repo, parent) != "split":
            raise ValueError(f"issue {parent} was not split")

        touched: list[int] = [parent]
        for part in parts:
            num = int(part["issue"])
            deps = list(dict.fromkeys(_int_list(part["requires"])))
            idx = _index_of(rows, num)
            row = rows[idx] if idx is not None else None
            if row is None or row.get("state") == "removed":
                fresh = _new_row(num, part["title"], state="queued", source="tower", priority=None,
                                 requires=deps, related=[], stamp=stamp)
            elif row.get("state") == "done":
                continue
            elif source_of(row) != "tower" and issue_flow_status(repo, num) is None:
                fresh = _new_row(num, part["title"], state="queued", source="tower",
                                 priority=read_priority(row.get("priority")),
                                 requires=deps, related=[], stamp=stamp)
            else:
                union = _int_list(row.get("requires"))
                union += [d for d in deps if d not in union]
                row["requires"] = union
                touched.append(num)
                continue
            touched.append(num)
            if idx is None:
                rows.append(fresh)
            else:
                rows[idx] = fresh

        if pidx is None or rows[pidx].get("state") == "removed":
            parent_row = _new_row(parent, title, state="queued", source="tower", priority=None,
                                  requires=kids, related=[], stamp=stamp)
            parent_row["kind"] = "epic"
            if pidx is None:
                rows.append(parent_row)
            else:
                rows[pidx] = parent_row
        else:
            prow = rows[pidx]
            old = _int_list(prow.get("requires"))
            union = list(old)
            union += [c for c in kids if c not in union]
            keep = prow.get("kind") == "epic" and prow.get("state") in ("queued", "ready_to_close")
            if prow.get("state") == "ready_to_close" and union != old:
                keep = False  # the requirements changed: the epic must be recomputed before it can close
            prow["requires"] = union
            prow["kind"] = "epic"
            prow["source"] = "tower"
            if not keep:
                prow.update(state="queued", attempts=0, last_error=None, next_attempt_at=None, launched_at=None)
            if not prow.get("title") and title:
                prow["title"] = title

        for num in dict.fromkeys(touched):
            idx = _index_of(rows, num)
            if idx is None:
                continue
            loop = _cycle_path(rows, num, _int_list(rows[idx].get("requires")))
            if loop is not None:
                raise ValueError(cycle_message(loop))
        result = rows[_index_of(rows, parent)]  # type: ignore[index]
        if json.dumps(rows, sort_keys=True) != before:
            _save(repo, rows)
    return result


def _update_or_backfill(repo: str, issue: int, field: str, value: Any) -> Ticket:
    """Set one field on the issue's row; with no row but a flow dir, record a ``backfill`` row carrying it."""
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        try:
            row = _find(rows, issue)
        except KeyError:
            found = _flow_status(repo, issue)
            if found is None:
                raise
            status, title = found
            row, _ = _ensure_locked(rows, issue, title, repo=repo, state=_backfill_state(status),
                                    source="backfill", stamp=_now_iso(), **{field: value})
        else:
            row[field] = value
        _save(repo, rows)
    return row


def set_priority(repo: str, issue: int, priority: int | str) -> Ticket:
    """Change a ticket's priority and return its row.

    If no row exists but a flow dir for the issue does, records a ``backfill`` row (state from the
    flow) carrying this priority. ValueError for a bad priority, KeyError when neither a row nor a flow
    dir exists, RegistryCorrupt when tickets.json cannot be parsed.
    """
    return _update_or_backfill(repo, issue, "priority", parse_priority(priority))


def set_requires(repo: str, issue: int, requires: Iterable[int]) -> Ticket:
    """Replace a Tower ticket's whole requires list and return its row. An empty list clears it.

    The replacement is total: the given numbers (de-duplicated, in order) become the requires list, and
    any ``requires_source`` is removed. An empty list clears it. Allowed only for a row Tower queued, in state
    ``queued``, ``launch_failed`` or ``ready_to_close``. A ``ready_to_close`` row whose list changes goes back
    to ``queued`` in the same write, so a ``close_epic`` queued behind this one is refused until the epic is
    recomputed and every requirement is met. Raises ValueError, leaving the registry unchanged, for:
    an issue with no row or a ``removed`` row ("not recorded"); a row not queued by Tower ("not queued by
    Tower"); a ``done`` row ("already done"); a ``launched`` row ("already launched", since changing it would
    not stop it: hold it with ``tower hold``); or a dependency cycle, including requiring itself.
    RegistryCorrupt when tickets.json cannot be parsed.
    """
    deps = list(dict.fromkeys(int(n) for n in requires))
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        row = next((r for r in rows if r["issue"] == issue), None)
        if row is None or row.get("state") == "removed":
            raise ValueError(f"issue {issue} is not recorded")
        if source_of(row) != "tower":
            raise ValueError(f"issue {issue} was not queued by Tower; its requirements cannot be changed")
        state = row.get("state")
        if state == "done":
            raise ValueError(f"issue {issue} is already done")
        if state == "launched":
            raise ValueError(f"issue {issue} is already launched; changing its requirements would not stop it "
                             f"(hold it with: python3 -m scripts.tower hold {issue} --repo {repo})")
        if state not in ("queued", "launch_failed", "ready_to_close"):
            raise ValueError(f"issue {issue} is {state}; its requirements cannot be changed")
        loop = _cycle_path(rows, issue, deps)
        if loop is not None:
            raise ValueError(cycle_message(loop))
        if state == "ready_to_close" and set(deps) != set(_int_list(row.get("requires"))):
            row["state"] = "queued"
        row["requires"] = deps
        row.pop("requires_source", None)
        _save(repo, rows)
    return row


def _iter_flows(repo: str, failed: Optional[list[str]] = None) -> Iterator[FlowInfo]:
    """Yield one FlowInfo per readable flow dir of ``repo``, in name order. Read-only; never creates.

    Skips names starting with ``_`` and dirs without ``state.json``. A flow dir that cannot be read
    (or has no positive issue number) logs one warning, has its name appended to ``failed``, and is
    skipped.
    """
    from scripts.flow3.state import FlowDir  # lazy: state.py imports this module

    base = repo_dir(repo)
    try:
        children = sorted(base.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return
    for child in children:
        if child.name.startswith("_") or not (child / "state.json").is_file():
            continue
        try:
            flow = FlowDir(child)
            doc = flow.load()
            issue = int(doc.get("issue") or 0)
            state = flow.flow_state()
            status = state.status
            stop_cls = state.stop.cls if state.stop is not None else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("flow3: flow dir %s is unreadable, skipped: %s", child, type(exc).__name__)
            if failed is not None:
                failed.append(child.name)
            continue
        if issue <= 0:
            log.warning("flow3: flow dir %s has no issue number, skipped", child)
            if failed is not None:
                failed.append(child.name)
            continue
        created = doc.get("created")
        yield FlowInfo(issue, str(status), str(doc.get("title") or ""),
                       created if isinstance(created, str) and created else None,
                       finished_split(str(status), stop_cls))


def _flow_status(repo: str, issue: int) -> Optional[tuple[str, str]]:
    """(status, title) of the issue's flow dir, or None when it has none. Read-only."""
    for info in _iter_flows(repo):
        if info.issue == issue:
            return info.status, info.title
    return None


def flow_rows(repo: str) -> list[dict[str, Any]]:
    """``[{'issue', 'status'}]`` for every readable flow dir of ``repo``; a finished split has the status
    ``split``. Read-only."""
    return [{'issue': f.issue, 'status': "split" if f.finished_split else f.status} for f in _iter_flows(repo)]


def issue_flow_status(repo: str, issue: int) -> Optional[str]:
    """The status that decides an issue's flow state across every flow dir of it. Read-only.

    A flow that is neither done nor a finished split wins (its status); else ``done`` when any flow is
    done; else ``split`` when any is a finished split; else None (no flow dir).
    """
    infos = [info for info in _iter_flows(repo) if info.issue == issue]
    for info in infos:
        if info.status != "done" and not info.finished_split:
            return info.status
    if any(info.status == "done" for info in infos):
        return "done"
    if any(info.finished_split for info in infos):
        return "split"
    return None


def tracked(repo: str, issue: int) -> bool:
    """Whether the issue already has a live registry row or a flow dir. Read-only."""
    row = next((r for r in load(repo) if r.get("issue") == issue), None)
    return (row is not None and row.get("state") != "removed") or _flow_status(repo, issue) is not None


def set_state(repo: str, issue: int, state: str, **extra: Any) -> Ticket:
    """Set a ticket's state (see STATES), for the orchestrator.

    ``extra`` fields are stored on the ticket too. ValueError for an unknown state, KeyError for an
    unknown issue.
    """
    if state not in STATES:
        raise ValueError(f"invalid state {state!r} (use one of: {', '.join(STATES)})")
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        row = _find(rows, issue)
        row.update(state=state, **extra)
        _save(repo, rows)
    return row


def mark_launched(repo: str, issue: int, now: datetime.datetime) -> Ticket:
    """Record a real (not dry-run) launch: state launched, with ``launched_at``.

    A ``removed`` row is left as it is and returned unchanged, because a late launch result must not
    bring back a ticket that was put away. KeyError for an unknown issue.
    """
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        row = _find(rows, issue)
        if row.get("state") == "removed":
            return row
        row.update(state="launched", launched_at=_iso(now), next_attempt_at=None)
        _save(repo, rows)
    return row


def launch_failed(repo: str, issue: int, error: str, now: datetime.datetime) -> Ticket:
    """Count one failed launch attempt.

    The ticket stays queued with ``next_attempt_at`` pushed out by an exponential backoff
    (30 s, 60 s, 120 s ... capped at 600 s) until ``MAX_LAUNCH_ATTEMPTS`` attempts have failed; then
    it becomes ``launch_failed`` and is not tried again until ``requeue``. ``attempts`` and
    ``last_error`` are kept either way. A ``removed`` row is left as it is and returned unchanged,
    because a late launch result must not bring back a ticket that was put away. KeyError for an
    unknown issue.
    """
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        row = _find(rows, issue)
        if row.get("state") == "removed":
            return row
        attempts = int(row.get("attempts") or 0) + 1
        delay = min(BACKOFF_BASE_SECS * 2 ** (attempts - 1), BACKOFF_MAX_SECS)
        row.update(
            attempts=attempts,
            last_error=str(error),
            launched_at=None,
            next_attempt_at=_iso(now + datetime.timedelta(seconds=delay)),
            state="launch_failed" if attempts >= MAX_LAUNCH_ATTEMPTS else "queued",
        )
        _save(repo, rows)
    return row


def requeue(repo: str, issue: int) -> Ticket:
    """Put a launch_failed (or stuck launched) ticket back in the queue with a fresh attempt count.

    ValueError when the ticket is done or removed, or was not queued by Tower.
    KeyError for an unknown issue.
    """
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        row = _find(rows, issue)
        if source_of(row) != "tower":
            raise ValueError(f"issue {issue} was not queued by Tower and cannot be requeued")
        if row.get("state") in ("done", "removed"):
            raise ValueError(f"issue {issue} is {row.get('state')} and cannot be requeued")
        row.update(state="queued", attempts=0, last_error=None, next_attempt_at=None, launched_at=None)
        _save(repo, rows)
    return row


QueueState = Literal["queued", "blocked", "already_queued", "already_running", "epic", "done", "cannot_block"]


@dataclasses.dataclass(frozen=True)
class QueueResult:
    """What queue_followup did: the state, what the ticket now requires, and a sentence for the human."""
    state: QueueState
    requires: tuple[int, ...] = ()
    message: str = ""


def waits_on(repo: str, issue: int, other: int) -> Optional[str]:
    """Why ``issue`` cannot also wait on ``other``: the loop message when ``other`` already (through any number of
    tickets) waits on ``issue``, else None. Reads the registry; writes nothing."""
    loop = _cycle_path(load(repo), issue, [other])
    return None if loop is None else cycle_message(loop)


def queue_followup(repo: str, issue: int, title: str, blocker: Optional[int] = None) -> QueueResult:
    """
    Put an issue flow3 just filed (or matched) into Tower's queue, in one locked change (#1290).

    With ``blocker`` the issue also requires that ticket: the blocker is added to what the row already requires,
    never replacing it, and a loop is refused with nothing written. An existing row keeps its title. A repeat of
    the same call writes nothing. RegistryBusy and RegistryCorrupt propagate.
    """
    if blocker == issue:
        return QueueResult("cannot_block", (), f"#{issue} cannot be blocked by itself")
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        row = next((r for r in rows if r["issue"] == issue), None)
        state = row.get("state") if row is not None else None
        requires = _int_list(row.get("requires")) if row is not None else []
        kept = tuple(requires)

        def refused(state_now: QueueState, words: str) -> QueueResult:
            if blocker is None:
                return QueueResult(state_now, kept, f"#{issue} {words}")
            return QueueResult("cannot_block", kept, f"#{issue} {words}, so it could not be blocked by #{blocker}")

        epic = row is not None and row.get("kind") == "epic" and state != "removed"
        if row is not None and state == "done":
            return refused("done", "is already done")
        if epic and blocker is None:
            return QueueResult("epic", kept, f"#{issue} is an epic; it does not run by itself")
        if not epic:
            flow = issue_flow_status(repo, issue)
            if flow == "done":
                return refused("done", "is already done")
            own_row = row is not None and source_of(row) == "tower"
            if flow == "split":
                return refused("already_running", "was split; press Start on its card in Tower")
            if flow is not None or (own_row and state == "launched"):
                return refused("already_running", "is already running")
        fresh = row is None or state == "removed"
        if fresh:
            requires = []
        if blocker is not None and blocker not in requires:
            loop = _cycle_path(rows, issue, [blocker])
            if loop is not None:
                return QueueResult("cannot_block", kept, cycle_message(loop))
            requires = requires + [blocker]
        if fresh:
            new = _new_row(issue, title, state="queued", source="tower", priority=None, requires=requires,
                           related=[], stamp=_now_iso())
            if row is None:
                rows.append(new)
            else:
                rows[rows.index(row)] = new
            changed = True
        else:
            assert row is not None
            requeue_it = state != "queued" or source_of(row) != "tower"
            changed = requeue_it or tuple(requires) != kept
            row["requires"] = requires
            if requeue_it:
                row.update(state="queued", source="tower", attempts=0, last_error=None, next_attempt_at=None,
                           launched_at=None)
        if changed:
            _save(repo, rows)
        waits = ", ".join("#%d" % n for n in requires)
        if blocker is not None:
            return QueueResult("blocked", tuple(requires), f"queued, waiting for {waits}")
        if not changed:
            return QueueResult("already_queued", tuple(requires),
                               "already queued" + (f", waiting for {waits}" if waits else ""))
        return QueueResult("queued", tuple(requires), "queued" + (f", waiting for {waits}" if waits else ""))


def remove(repo: str, issue: int) -> Ticket:
    """Mark a ticket removed (it stays in load()). KeyError for an unknown issue."""
    return set_state(repo, issue, "removed")


def priority_of(repo: str, issue: int) -> Priority:
    """The ticket's priority: the stored one read with ``read_priority`` (an unreadable value gives
    PRIORITY_DEFAULT). PRIORITY_DEFAULT is also returned when the registry has no row for the issue, or
    cannot be read. A corrupt registry is reported only through a log warning, which the caller does not see."""
    for row in load(repo):
        if row["issue"] == issue:
            return read_priority(row.get("priority"))
    return PRIORITY_DEFAULT


def plain_requires(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows whose ``requires`` is a list of ints. The server's linked rows carry ``requires`` as dicts
    (``{"issue", "met", ...}``), which ``effective_priorities`` would otherwise silently ignore."""
    out: list[dict[str, Any]] = []
    for row in rows:
        req = row.get("requires") if isinstance(row, dict) else None
        if not isinstance(req, list):
            out.append(row)
            continue
        plain = [r["issue"] for r in req if isinstance(r, dict) and isinstance(r.get("issue"), int)]
        plain += [r for r in req if isinstance(r, int) and not isinstance(r, bool)]
        out.append({**row, "requires": plain})
    return out


def priority_origins(rows: Iterable[Ticket]) -> dict[int, tuple[Priority, list[int]]]:
    """{issue: (effective priority, sorted inherited_from)}. Pure, never stored.

    A ticket's effective priority is at least the highest own priority of any live (not done, not removed)
    ticket that requires it, directly or through a chain of live tickets. ``inherited_from`` lists the live
    tickets whose own priority raised it: empty when nothing raised it (effective equals its own priority).
    """
    rows = list(rows)
    live_ids = {r["issue"] for r in rows if r.get("state") not in ("done", "removed")}
    own = {r["issue"]: read_priority(r.get("priority")) for r in rows}
    best: dict[int, int] = dict(own)
    origins: dict[int, set[int]] = {
        r["issue"]: ({r["issue"]} if r["issue"] in live_ids else set()) for r in rows
    }
    live = {r["issue"]: requires_of(r) for r in rows if r["issue"] in live_ids}
    todo = list(live)
    while todo:
        issue = todo.pop()
        for dep in live.get(issue, []):
            if dep not in best:
                continue
            if best[issue] > best[dep]:
                best[dep] = best[issue]
                origins[dep] = set(origins[issue])
                todo.append(dep)
            elif best[issue] == best[dep]:
                merged = origins[dep] | origins[issue]
                if merged != origins[dep]:
                    origins[dep] = merged
                    todo.append(dep)
    out: dict[int, tuple[Priority, list[int]]] = {}
    for issue, prio in best.items():
        if prio == own[issue]:
            out[issue] = (Priority(prio), [])
        else:
            out[issue] = (Priority(prio), sorted(origins[issue] - {issue}))
    return out


def effective_priorities(rows: Iterable[Ticket]) -> dict[int, Priority]:
    """{issue: priority} where a ticket's priority is at least the highest priority of any live (not done,
    not removed) ticket that requires it, directly or through a chain of live tickets. Pure, never stored.
    """
    return {issue: prio for issue, (prio, _) in priority_origins(rows).items()}


def occupies_slot(row: dict[str, Any]) -> bool:
    """Whether a flow row uses a ``max_running`` slot: ``running``, and its driver is not known dead."""
    return row.get("status") == "running" and row.get("alive", True) is not False


def next_to_launch(
    tickets: list[Ticket],
    flows: list[dict[str, Any]],
    max_running: int,
    now: Optional[datetime.datetime] = None,
    closed: Iterable[int] = frozenset(),
    exclude: Iterable[int] = frozenset(),
    restarts: Iterable[int] = (),
    launch_new: bool = True,
    *,
    merged: Iterable[int] = frozenset(),
    unverified: Optional[Mapping[int, str]] = None,
    overrides: Iterable[int] = frozenset(),
    strict: bool = True,
) -> LaunchPlan:
    """Pick the queued Tower tickets to launch now, and report those held back by a blocking requirement.

    Pure: no git, network or config. Each requirement's verdict comes from ``deps.verdicts`` over the evidence
    built from ``flows``, the registry rows, ``closed`` (issues known to be closed), ``merged`` (issues with
    merge evidence), ``unverified`` (issue -> reason a check failed), ``overrides`` and ``strict``. A ticket is
    ready only when every requirement is met. Otherwise the first unmet verdict in declared order whose why is
    in ``deps.BLOCKING_WHYS`` (stopped, closed-unmerged, unverified) makes a ``Blocked`` entry and the ticket is
    never launched; open and unknown requirements wait without one. A queued ticket that already has a flow
    which is not done is never launched again (flow3 already owns it). With ``now``, a ticket whose
    ``next_attempt_at`` is still in the future (launch backoff) is skipped. Launch order is effective priority
    (``effective_priorities``, highest first), then ``added``, then input position, capped at ``max_running``
    minus the flows that occupy a slot (``occupies_slot``). Only Tower-sourced rows (source == "tower") are
    considered, and never an epic. Issues in ``exclude`` (held ones) are never picked and take no slot; their
    rows still count for requirements and effective priority. A flow with a non-empty
    ``split_into`` (a finished split) reads as ``split``: its dependents wait without a ``Blocked`` entry, and it
    stays in ``has_flow``.

    ``restarts`` are issues whose flow is to be resumed. They share the one order and the free slots
    with the new tickets, using their ticket row's effective priority, ``added`` and position. With no
    ticket row they get PRIORITY_DEFAULT, an empty ``added`` and a position after every row. The
    chosen ones are listed in order under ``resume``, a key present only when ``restarts`` is
    non-empty. With ``launch_new`` False no new ticket is picked; restarts and ``blocked`` are
    unaffected.
    """
    ev = deps.evidence(flows=flows, rows=tickets, states={n: "closed" for n in closed}, merged=merged,
                       unverified=unverified, overrides=overrides, strict=strict)
    has_flow = {f["issue"] for f in flows
                if f.get("status") not in ("done", "unreadable") or f.get("split_into")}
    running = sum(1 for f in flows if occupies_slot(f))
    slots = max(0, max_running - running)
    effective = effective_priorities(tickets)
    # (-priority, added, position, ticket to launch or None, issue to resume or None)
    ready: list[tuple[int, str, int, Optional[Ticket], Optional[int]]] = []
    blocked: list[Blocked] = []

    for pos, tk in enumerate(tickets):
        if source_of(tk) != "tower":  # flow3, backfill, or a damaged source (None): never launched here
            continue
        if tk.get("kind") == "epic" or tk.get("state") != "queued" or tk["issue"] in has_flow:
            continue
        retry_at = _parse_iso(tk.get("next_attempt_at"))
        if now is not None and retry_at is not None and retry_at > now:
            continue
        verdicts = deps.verdicts(requires_of(tk), ev)
        if all(v["met"] for v in verdicts):
            if launch_new and tk["issue"] not in exclude:
                ready.append((-effective[tk["issue"]], str(tk.get("added", "")), pos, tk, None))
            continue
        block = next((v for v in verdicts if not v["met"] and v["why"] in deps.BLOCKING_WHYS), None)
        if block is not None:
            blocked.append({"issue": tk["issue"], "blocker": block["issue"], "why": block["why"],
                            "message": block["message"]})

    wanted = list(dict.fromkeys(restarts))
    rows = {tk["issue"]: (pos, tk) for pos, tk in enumerate(tickets)}
    for index, issue in enumerate(wanted):
        if issue in exclude:
            continue
        pos, row = rows.get(issue, (len(tickets) + index, {}))
        ready.append((-effective.get(issue, PRIORITY_DEFAULT), str(row.get("added", "")), pos, None, issue))

    ready.sort(key=lambda r: r[:3])
    picked = ready[:slots]
    result: LaunchPlan = {"launch": [r[3] for r in picked if r[3] is not None], "blocked": blocked}
    if wanted:
        result["resume"] = [r[4] for r in picked if r[4] is not None]
    return result


def requires_of(row: Ticket) -> list[int]:
    """The row's requirements: ``requires``, else a pre-#783 ``depends_on`` (rows not read through load)."""
    if "requires" in row:
        return _int_list(row.get("requires"))
    return _int_list(row.get("depends_on"))


def requirement_status(
    requires: Iterable[int],
    flows: Iterable[dict[str, Any]],
    states: dict[int, str],
    *,
    rows: Iterable[Ticket] = (),
    merged: Iterable[int] = frozenset(),
    unverified: Optional[Mapping[int, str]] = None,
    overrides: Iterable[int] = frozenset(),
    strict: bool = True,
) -> list[RequirementStatus]:
    """Each requirement as ``{"issue", "met", "why", "message"}``, in the given order. Pure.

    ``flows`` are flow rows (``issue``, ``status``, and optionally ``steps_only`` and ``split_into``); ``states`` maps issue numbers
    to ``"open"`` or ``"closed"`` for what is known; ``rows`` are registry rows (a ``done`` row meets its issue).
    The verdicts are ``deps.verdicts`` over ``deps.evidence`` built from these and the merge evidence arguments,
    so a requirement is met exactly when the worktree step says so. The one difference in wording: when the done
    flow row has ``steps_only`` true, ``why`` is ``closed``, not ``merged`` (a steps-only finish has no pull
    request).
    """
    flows = list(flows)
    ev = deps.evidence(flows=flows, rows=rows, states=states, merged=merged, unverified=unverified,
                       overrides=overrides, strict=strict)
    # A done flow wins over any other flow for its issue, as in deps.evidence: the first done row decides.
    first_done: dict[int, bool] = {}
    for f in flows:
        issue = f.get("issue")
        if isinstance(issue, int) and f.get("status") == "done" and not f.get("split_into"):
            first_done.setdefault(issue, f.get("steps_only") is True)
    out: list[RequirementStatus] = []
    for verdict in deps.verdicts(requires, ev):
        n = verdict["issue"]
        if first_done.get(n):
            out.append({"issue": n, "met": True, "why": "closed", "message": f"#{n} is closed (its steps are done)"})
        else:
            out.append(verdict)
    return out


def waiting_on(repo: str, issue: int) -> list[int]:
    """The queued tickets of ``repo`` that require ``issue``, sorted. Reads strictly: RegistryCorrupt (or OSError) when
    the registry cannot be read, so a caller can say it does not know rather than say nobody waits."""
    rows = [r for r in _load_strict(repo) if r.get("state") == "queued"]
    return required_by(rows).get(issue, [])


def waiting_text(issue: int, waiting: Sequence[int]) -> str:
    """What stopping ``issue`` means for the tickets waiting on it; "" when none do."""
    if not waiting:
        return ""
    names = ["#%d" % n for n in waiting]
    who = names[0] if len(names) == 1 else "%s and %s" % (", ".join(names[:-1]), names[-1])
    one = len(names) == 1
    return ("%s %s on #%d. %s blocked %s."
            % (who, "waits" if one else "wait", issue, "It stays" if one else "They stay",
               deps.release_phrase(issue)))


def required_by(rows: Iterable[Ticket]) -> dict[int, list[int]]:
    """The reverse of ``requires`` over rows that are not removed: issue -> sorted issues requiring it.

    Pure, computed on read and never stored. An issue nothing requires is absent.
    """
    out: dict[int, set[int]] = {}
    for row in rows:
        if row.get("state") == "removed":
            continue
        for n in requires_of(row):
            if n != row.get("issue"):
                out.setdefault(n, set()).add(row["issue"])
    return {n: sorted(v) for n, v in sorted(out.items())}


def epic_labels(rows: Iterable[Ticket]) -> dict[int, str]:
    """issue -> ``"#<epic> <title>"`` for each epic row (not removed) requiring it, joined with ", ".

    Pure, computed on read and never stored. An issue no epic requires is absent.
    """
    found: dict[int, list[str]] = {}
    for row in sorted((r for r in rows if r.get("kind") == "epic" and r.get("state") != "removed"),
                      key=lambda r: r["issue"]):
        label = f"#{row['issue']} {row.get('title') or ''}".strip()
        # Ints as stored, or the server's ``{"issue", "met", ...}`` entries.
        for n in _int_list([d.get("issue") if isinstance(d, dict) else d for d in row.get("requires") or []]):
            found.setdefault(n, []).append(label)
    return {n: ", ".join(v) for n, v in found.items()}


def _valid_legacy(row: Any) -> Optional[Ticket]:
    """A copy of a legacy Tower row with defaults filled, or None when its shape is invalid.

    Valid means: a dict whose ``issue`` is a positive int (not a bool); ``state`` and ``source`` (when
    present) are known values and the (state, source) pair is allowed; ``depends_on`` (when present) is a
    list of ints. The copy carries it as ``requires`` (with ``related`` empty). ``priority`` never makes a
    row invalid: it is read with ``read_priority`` (an unreadable value gives PRIORITY_DEFAULT).
    """
    if not isinstance(row, dict):
        return None
    issue = row.get("issue")
    if isinstance(issue, bool) or not isinstance(issue, int) or issue <= 0:
        return None
    out = dict(row)
    out.setdefault("title", "")
    out["priority"] = read_priority(out.get("priority"))
    out.setdefault("depends_on", [])
    out.setdefault("related", [])
    out.pop("epic", None)
    out.setdefault("state", "queued")
    out.setdefault("source", "tower")
    deps = out.pop("depends_on")
    if not isinstance(deps, list) or any(isinstance(d, bool) or not isinstance(d, int) for d in deps):
        return None
    out.setdefault("requires", deps)
    if not isinstance(out["requires"], list) or not isinstance(out["related"], list):
        return None
    try:
        _check_state_source(out["state"], out["source"])
    except ValueError:
        return None
    return out


def _import_legacy(rows: list[Ticket], legacy: list[Any], result: dict[str, list[Any]], stamp: str) -> bool:
    """Import pre-#675 Tower rows into rows (caller holds the lock). Returns True when rows changed.

    An issue with no row is imported. A collision with a Tower row is skipped (the registry row wins).
    A collision with a flow3 or backfill row takes Tower's priority and requirements and becomes a
    Tower row with its state kept (a launched row without ``launched_at`` gets ``stamp``, so Tower's
    grace check applies). An invalid row is reported by its position in ``legacy``.
    """
    changed = False
    for pos, raw in enumerate(legacy):
        row = _valid_legacy(raw)
        if row is None:
            result["invalid"].append(pos)
            continue
        issue = row["issue"]
        existing = next((r for r in rows if r["issue"] == issue), None)
        if existing is None:
            rows.append(row)
            result["imported"].append(issue)
            changed = True
        elif source_of(existing) == "tower":
            result["skipped"].append(issue)
        else:
            existing.update(priority=row["priority"], requires=row["requires"], source="tower")
            if existing.get("state") == "launched" and not existing.get("launched_at"):
                existing["launched_at"] = stamp
            result["merged"].append(issue)
            changed = True
    return changed


def _backfill_flows(repo: str, rows: list[Ticket], flows: list[FlowInfo], result: dict[str, list[Any]],
                    stamp: str) -> bool:
    """Record a ``backfill`` row for each flow with no row (caller holds the lock). True when rows changed."""
    known = {r["issue"] for r in rows}
    changed = False
    for info in flows:
        if info.issue in known:
            continue
        _ensure_locked(rows, info.issue, info.title, repo=repo, state=_backfill_state(info.status),
                       source="backfill", stamp=info.created or stamp)
        known.add(info.issue)
        result["backfilled"].append(info.issue)
        changed = True
    return changed


def backfill(
    repo: str,
    legacy_rows: Iterable[Any] = (),
    flows: Optional[Iterable[FlowInfo]] = None,
) -> dict[str, list[Any]]:
    """Import legacy Tower rows and record any flow dir that has no row. Idempotent.

    ``flows`` defaults to scanning ``$FLOW3_HOME/<repo>`` (``_iter_flows``). The flow scan runs before
    the lock is taken, so ``FlowDir.create``'s bounded lock wait is not spent on it; the registry is
    then reloaded under one lock hold and both phases re-check against it.

    Returns lists of issues under ``imported``, ``skipped`` (a Tower row already existed), ``merged``
    (Tower intent written onto a flow3 or backfill row) and ``backfilled``; ``invalid`` holds the
    positions of legacy rows with a bad shape, and ``failed`` the names of unreadable flow dirs.
    Raises RegistryCorrupt when tickets.json cannot be parsed, ValueError for a bad repo name.
    """
    result: dict[str, list[Any]] = {"imported": [], "skipped": [], "merged": [], "invalid": [],
                                    "backfilled": [], "failed": []}
    legacy = list(legacy_rows)
    found = list(flows) if flows is not None else list(_iter_flows(repo, result["failed"]))
    stamp = _now_iso()
    with _locked(repo, _mutator_retries()):
        rows = _load_strict(repo)
        changed = _import_legacy(rows, legacy, result, stamp)
        changed = _backfill_flows(repo, rows, found, result, stamp) or changed
        if changed:
            _save(repo, rows)
    return result


__all__ = [
    "Priority",
    "State",
    "Source",
    "Band",
    "PRIORITY_MIN",
    "PRIORITY_MAX",
    "PRIORITY_DEFAULT",
    "PRIORITY_URGENT",
    "PRIORITY_WORDS",
    "parse_priority",
    "read_priority",
    "band",
    "STATES",
    "SOURCES",
    "SOURCE_STATES",
    "MAX_LAUNCH_ATTEMPTS",
    "BACKOFF_BASE_SECS",
    "BACKOFF_MAX_SECS",
    "CREATE_LOCK_RETRIES",
    "CREATE_LOCK_RETRY_SECS",
    "MUTATOR_LOCK_SECS",
    "Ticket",
    "RequirementStatus",
    "Blocked",
    "LaunchPlan",
    "Edge",
    "Conflict",
    "Why",
    "Verdict",
    "message_for",
    "find_cycle",
    "dangling",
    "lines_outside_fences",
    "body_requirements",
    "task_list_refs",
    "read_edges",
    "flow_rows",
    "FlowInfo",
    "RegistryBusy",
    "RegistryCorrupt",
    "load_strict",
    "SplitPartInput",
    "convert_split",
    "home_dir",
    "registry_path",
    "load",
    "ensure",
    "add",
    "set_priority",
    "set_requires",
    "set_state",
    "mark_launched",
    "launch_failed",
    "requeue",
    "QueueResult",
    "QueueState",
    "queue_followup",
    "remove",
    "priority_of",
    "effective_priorities",
    "priority_origins",
    "plain_requires",
    "occupies_slot",
    "next_to_launch",
    "requirement_status",
    "epic_labels",
    "required_by",
    "waiting_on",
    "waiting_text",
    "backfill",
    "issue_flow_status",
    "source_of",
]
