"""
The dependency edges of a ticket, read from every source at once, and the checks that run on them (#1197).

An edge says "this ticket requires issue N". It can come from the stored Tower row, a GitHub blocked-by link, a
``Requires:`` / ``Blocked by`` / ``Depends on`` body line, and for epics a sub-issue or a task-list reference.
``read_edges`` merges them into one union with a provenance for each edge and reports every disagreement with the
stored edges as a conflict. ``find_cycle`` and ``dangling`` are the checks addplan and doctor share.

Everything here is pure: no I/O, no git, no provider, no config. It imports only the standard library and must never
import ``scripts.flow3.tickets``, because tickets imports deps.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Mapping, Optional, Sequence, TypedDict, get_args

__all__ = [
    "Provenance", "PROVENANCES", "Edge", "ConflictKind", "Conflict", "ReadEdges", "provenance_of", "read_edges",
    "lines_outside_fences", "body_requirements", "task_list_refs","find_cycle", "dangling", "MIN_ISSUE", "MAX_ISSUE",
    "Why", "WHYS", "MET_WHYS", "BLOCKING_WHYS", "Evidence", "evidence", "Verdict", "met", "verdicts",
    "message_for", "doctor_lines",
]

# 'sub-issue' and 'task-list' are stored today by scripts/tower/addplan.py for epics.
Provenance = Literal['github-link', 'body', 'tower', 'split', 'sub-issue', 'task-list']
PROVENANCES = get_args(Provenance)

# Issue number bounds: 1 to 2^31-1 (2147483647)
MIN_ISSUE = 1
MAX_ISSUE = 2147483647

# The one dependency-line pattern. 'needs' is included so a `Needs #N` line gates the same way on every path.
DEPENDENCY_LINE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\[[ xX]\]\s+)?[*_]*"
                             r"(?:requires|blocked\s+by|depends\s+on|needs)\b"
                             r"[*_]*\s*:?[*_]*\s*(#\d{1,10}.*)$", re.IGNORECASE)
_LINE = DEPENDENCY_LINE
_REF = re.compile(r"(?<![\w/])#(\d{1,10})")  # not owner/repo#5: requirements are same-repo only
_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_TASK = re.compile(r"^\s*[-*+]\s+\[[ xX]\]\s+#(\d{1,10})\b")
ConflictKind = Literal['source-only', 'stored-only']


class Edge(TypedDict):
    issue: int
    provenance: Provenance


class Conflict(TypedDict):
    issue: int
    kind: ConflictKind
    sources: list[Provenance]  # the read sources that have the edge (empty for stored-only)


class ReadEdges(TypedDict):
    edges: list[Edge]
    conflicts: list[Conflict]


def provenance_of(raw: object) -> Provenance:
    """``raw`` when it is a known provenance, otherwise 'tower' (a missing or unknown stored source)."""
    if isinstance(raw, str) and raw in PROVENANCES:
        return raw  # type: ignore[return-value]
    return 'tower'


def lines_outside_fences(body: str) -> list[str]:
    """The lines of ``body`` that are not inside a fenced code block (the one fence walker for this module).

    A fence opens with three or more backticks or tildes; a backtick fence does not open when another backtick
    follows the run on the same line (CommonMark inline code). A fence closes only on the same character, with at
    least the opening length and nothing after it. Fence lines themselves are dropped.
    """
    out: list[str] = []
    char = ""
    length = 0
    for line in (body or "").splitlines():
        if char:
            m = _FENCE_OPEN.match(line)
            if m and m.group(1)[0] == char and len(m.group(1)) >= length and not m.group(2).strip():
                char = ""
            continue
        m = _FENCE_OPEN.match(line)
        if m and not (m.group(1)[0] == "`" and "`" in m.group(2)):
            char, length = m.group(1)[0], len(m.group(1))
            continue
        out.append(line)
    return out


def body_requirements(body: str) -> list[int]:
    """Issue numbers on ``Requires:``, ``Blocked by``, ``Depends on`` and ``Needs`` lines, in order, without repeats.

    The phrase must start the line (a list bullet or emphasis may precede it) and be followed by ``#N``.
    Lines inside fenced code blocks are ignored.
    """
    found: dict[int, None] = {}
    for line in lines_outside_fences(body):
        match = DEPENDENCY_LINE.match(line)
        if match:
            found.update((int(n), None) for n in _REF.findall(match.group(1))
                         if MIN_ISSUE <= int(n) <= MAX_ISSUE)
    return list(found)


def task_list_refs(body: str) -> list[int]:
    """Issue numbers on ``- [ ] #N`` and ``- [x] #N`` lines, in order, without repeats; code blocks are ignored."""
    found: dict[int, None] = {}
    for line in lines_outside_fences(body):
        match = _TASK.match(line)
        if match:
            n = int(match.group(1))
            if MIN_ISSUE <= n <= MAX_ISSUE:
                found[n] = None
    return list(found)


def _numbers(values: Iterable[Any]) -> list[int]:
    """The int entries of ``values`` that are issue numbers, in order, without repeats; other entries are skipped."""
    out: dict[int, None] = {}
    for n in values:
        if isinstance(n, int) and not isinstance(n, bool) and MIN_ISSUE <= n <= MAX_ISSUE:
            out[n] = None
    return list(out)


def read_edges(issue: int, *, stored: Sequence[int] = (), stored_source: Optional[Mapping[str, str]] = None,
               body: Optional[str] = None, links: Optional[Sequence[int]] = None,
               sub_issues: Optional[Sequence[int]] = None, epic: bool = False) -> ReadEdges:
    """The union of the requirements of ``issue`` over every source, with provenance, and the disagreements.

    None means the source was not read; an empty list means it was read and had nothing. Self-edges and numbers
    outside MIN_ISSUE..MAX_ISSUE are dropped. ``edges`` lists stored edges first (stored order), then new edges in
    source order github-link, body, sub-issue, task-list; a stored edge keeps its stored provenance.
    ``conflicts`` holds one 'source-only' entry per issue a read source has and the stored list lacks, and one
    'stored-only' entry per stored edge that no read source has. A stored edge is checked only against the source
    matching its provenance, and only when that source was read: github-link needs links; body needs body;
    sub-issue needs epic and sub_issues; task-list needs epic and body. 'tower' and 'split' are never checked.
    Never raises.
    """
    def clean(values: Optional[Iterable[Any]]) -> Optional[list[int]]:
        if values is None:
            return None
        return [n for n in _numbers(values) if n != issue]

    stored_list = clean(stored) or []
    source_lists: list[tuple[Provenance, list[int]]] = []
    links_read = clean(links)
    body_read = clean(body_requirements(body)) if body is not None else None
    if links_read is not None:
        source_lists.append(('github-link', links_read))
    if body_read is not None:
        source_lists.append(('body', body_read))
    if epic:
        subs = clean(sub_issues)
        if subs is not None:
            source_lists.append(('sub-issue', subs))
        tasks = clean(task_list_refs(body)) if body is not None else None
        if tasks is not None:
            source_lists.append(('task-list', tasks))

    stored_prov: dict[int, Provenance] = {}
    for n in stored_list:
        raw = stored_source.get(str(n)) if isinstance(stored_source, Mapping) else None
        stored_prov.setdefault(n, provenance_of(raw))

    edges: list[Edge] = [{"issue": n, "provenance": p} for n, p in stored_prov.items()]
    read_by: dict[int, list[Provenance]] = {}
    for prov, numbers in source_lists:
        for n in numbers:
            sources = read_by.setdefault(n, [])
            if prov not in sources:
                sources.append(prov)
            if n not in stored_prov and all(e["issue"] != n for e in edges):
                edges.append({"issue": n, "provenance": prov})

    conflicts: list[Conflict] = []
    for n, sources in read_by.items():
        if n not in stored_prov:
            conflicts.append({"issue": n, "kind": "source-only", "sources": list(sources)})
    read_provs = {prov for prov, _ in source_lists}
    checkable: dict[Provenance, bool] = {
        'github-link': 'github-link' in read_provs,
        'body': 'body' in read_provs,
        'sub-issue': 'sub-issue' in read_provs,
        'task-list': 'task-list' in read_provs,
        'tower': False,
        'split': False,
    }
    for n, prov in stored_prov.items():
        if n not in read_by and checkable[prov]:
            conflicts.append({"issue": n, "kind": "stored-only", "sources": []})
    conflicts.sort(key=lambda c: c["issue"])
    return {"edges": edges, "conflicts": conflicts}


def find_cycle(graph: Mapping[int, Sequence[int]], root: int) -> Optional[list[int]]:
    """The first ``requires`` loop reachable from ``root`` as a path such as ``[3, 5, 3]``, or None."""
    path: list[int] = [root]
    done: set[int] = set()
    stack = [iter(graph.get(root, []))]
    while stack:
        node = next(stack[-1], None)
        if node is None:
            stack.pop()
            done.add(path.pop())
        elif node in path:
            return path[path.index(node):] + [node]
        elif node not in done:
            path.append(node)
            stack.append(iter(graph.get(node, [])))
    return None


def dangling(requires: Iterable[int], known: Iterable[int], readable: Iterable[int]) -> list[int]:
    """The requirements, in input order, that are neither in ``known`` (live registry rows) nor in ``readable``.

    Call this only when the provider lookup itself succeeded: an issue that could not be read is not a missing one.
    """
    have = set(known) | set(readable)
    return [n for n in requires if n not in have]


Why = Literal['merged', 'override', 'closed', 'closed-unmerged', 'unverified', 'stopped', 'split', 'open',
              'unknown']
WHYS = get_args(Why)
MET_WHYS = frozenset({'merged', 'override', 'closed'})
BLOCKING_WHYS = frozenset({'stopped', 'closed-unmerged', 'unverified'})


@dataclass(frozen=True, kw_only=True)
class Evidence:
    """What is known about the requirements: flow status, issue state, merge evidence and overrides.

    ``flows`` maps issue -> flow status, ``states`` maps issue -> 'open'/'closed', ``unverified`` maps issue -> the
    reason a merge or state lookup failed. ``done_rows`` are issues of rows in state 'done'; ``backfill_done`` is the
    subset whose source is 'backfill'. ``strict`` False is the only way 'closed' is met.
    """
    flows: Mapping[int, str] = field(default_factory=dict)
    states: Mapping[int, str] = field(default_factory=dict)
    merged: frozenset[int] = frozenset()
    unverified: Mapping[int, str] = field(default_factory=dict)
    done_rows: frozenset[int] = frozenset()
    backfill_done: frozenset[int] = frozenset()
    overrides: frozenset[int] = frozenset()
    strict: bool = True


def _issue_of(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def evidence(*, flows: Iterable[Mapping[str, Any]] = (), rows: Iterable[Mapping[str, Any]] = (),
             states: Optional[Mapping[int, str]] = None, merged: Iterable[int] = (),
             unverified: Optional[Mapping[int, str]] = None, overrides: Iterable[int] = (),
             strict: bool = True) -> Evidence:
    """Build an Evidence from flow rows and registry rows. A 'done' flow wins over any other flow for its issue.

    A flow row with a non-empty ``split_into`` is a finished split and reads as 'split', which any other flow wins
    over.
    """
    status: dict[int, str] = {}
    for f in flows:
        issue, st = _issue_of(f.get("issue")), f.get("status")
        if issue is None or not isinstance(st, str) or status.get(issue) == "done":
            continue
        if f.get("split_into"):
            st = "split"
        if st != "split" or issue not in status:
            status[issue] = st
    done_rows: set[int] = set()
    backfill: set[int] = set()
    for row in rows:
        issue = _issue_of(row.get("issue"))
        if issue is None or row.get("state") != "done":
            continue
        done_rows.add(issue)
        if row.get("source") == "backfill":
            backfill.add(issue)
    return Evidence(
        flows=status,
        states=dict(states or {}),
        merged=frozenset(merged),
        unverified=dict(unverified or {}),
        done_rows=frozenset(done_rows),
        backfill_done=frozenset(backfill),
        overrides=frozenset(overrides),
        strict=strict,
    )


def release_phrase(issue: int) -> str:
    """The one wording for when dependants of ``issue`` start. Used by every surface that says it (#1197)."""
    return (f"until #{issue}'s work is merged (closing it unmerged is not enough unless "
            f"`deps.strict_closed: false`)")


def message_for(issue: int, why: Why, reason: str = '') -> str:
    """The one place the wording for a requirement verdict lives."""
    if why == 'closed-unmerged':
        return (f"#{issue} is closed without merged work; reopen it, link the merged PR, "
                f"or set `deps.strict_closed: false`")
    if why == 'unverified':
        return (f"could not check whether #{issue}'s work is merged ({reason}); fetch origin and retry, "
                f"or set `deps.strict_closed: false`")
    if why == 'stopped':
        return f"#{issue}'s flow stopped; resume or fix it"
    if why == 'split':
        return f"#{issue} was split into parts; this ticket starts once its work is merged"
    if why == 'open':
        return f"#{issue} is still open; this ticket starts once its work is merged"
    if why == 'unknown':
        return f"#{issue}'s state is not known yet; it is checked again on the next pass"
    if why == 'merged':
        return f"#{issue} is merged"
    if why == 'override':
        return f"#{issue} was marked met by a person"
    return f"#{issue} is closed (strict check off)"


class Verdict(TypedDict):
    issue: int
    met: bool
    why: Why
    message: str


def _verdict(issue: int, why: Why, reason: str = '') -> Verdict:
    return {"issue": issue, "met": why in MET_WHYS, "why": why, "message": message_for(issue, why, reason)}


def met(issue: int, ev: Evidence) -> Verdict:
    """Whether ``issue`` is met. Total: never raises.

    Precedence: (1) flow 'done' -> merged; (2) issue in done_rows -> merged (a superseded done flow is a known
    carve-out, #1168); (3) in overrides -> override; (4) in merged -> merged; (5) state 'closed': not strict ->
    closed, in unverified -> unverified, else closed-unmerged; (6) in unverified -> unverified; (7) flow 'stopped'
    -> stopped; (8) flow 'split' (a finished split) -> split; (9) state 'open' -> open; (10) unknown.
    """
    if ev.flows.get(issue) == "done":
        return _verdict(issue, 'merged')
    if issue in ev.done_rows:  # a superseded done flow is a known carve-out, #1168
        return _verdict(issue, 'merged')
    if issue in ev.overrides:
        return _verdict(issue, 'override')
    if issue in ev.merged:
        return _verdict(issue, 'merged')
    if ev.states.get(issue) == "closed":
        if not ev.strict:
            return _verdict(issue, 'closed')
        if issue in ev.unverified:
            return _verdict(issue, 'unverified', ev.unverified[issue])
        return _verdict(issue, 'closed-unmerged')
    if issue in ev.unverified:
        return _verdict(issue, 'unverified', ev.unverified[issue])
    if ev.flows.get(issue) == "stopped":
        return _verdict(issue, 'stopped')
    if ev.flows.get(issue) == "split":
        return _verdict(issue, 'split')
    if ev.states.get(issue) == "open":
        return _verdict(issue, 'open')
    return _verdict(issue, 'unknown')


def verdicts(requires: Iterable[int], ev: Evidence) -> list[Verdict]:
    """The verdict of each requirement, in input order."""
    return [met(n, ev) for n in requires]


def _requires_of_row(row: Mapping[str, Any]) -> list[int]:
    raw = row.get("requires")
    if not isinstance(raw, (list, tuple)):
        return []
    return _numbers(raw)


def _canonical_cycle(cycle: list[int]) -> tuple[int, ...]:
    nodes = cycle[:-1]
    start = nodes.index(min(nodes))
    return tuple(nodes[start:] + nodes[:start])


def doctor_lines(*, rows: Sequence[Mapping[str, Any]], ev: Evidence, conflicts: Mapping[int, Sequence[Conflict]],
                 readable: Iterable[int], readable_known: bool) -> list[str]:
    """The WARN and note lines doctor prints for dependencies. Pure; covers rows whose state is not 'removed'.

    Lines are sorted by ticket, then requirement. None of them changes doctor's ok.
    """
    live = [r for r in rows if r.get("state") != "removed"]
    live_issues = {n for n in (_issue_of(r.get("issue")) for r in live) if n is not None}
    readable_set = set(readable)
    found: list[tuple[int, int, str]] = []

    graph: dict[int, list[int]] = {}
    for row in live:
        issue = _issue_of(row.get("issue"))
        if issue is not None:
            graph[issue] = _requires_of_row(row)

    seen_cycles: set[tuple[int, ...]] = set()
    for row in live:
        root = _issue_of(row.get("issue"))
        if root is None:
            continue
        cycle = find_cycle(graph, root)
        if cycle is None:
            continue
        key = _canonical_cycle(cycle)
        if key in seen_cycles:
            continue
        seen_cycles.add(key)
        found.append((cycle[0], 0, "WARN deps: cycle " + " -> ".join(f"#{n}" for n in cycle)))

    for row in live:
        ticket = _issue_of(row.get("issue"))
        if ticket is None:
            continue
        requires = graph.get(ticket, [])
        if row.get("state") != "done":  # a finished row is not re-checked; only its backfill note applies
            if readable_known:
                for n in dangling(requires, live_issues, readable_set):
                    found.append((ticket, n, f"WARN deps: #{ticket} requires #{n}, which is dangling "
                                             f"(not a live ticket and not readable on the remote)"))
            for v in verdicts(requires, ev):
                if v["why"] in ('closed-unmerged', 'unverified'):
                    found.append((ticket, v["issue"], f"WARN deps: #{ticket}: {v['message']}"))
        for c in conflicts.get(ticket, ()) if row.get("state") != "done" else ():
            n = c["issue"]
            if c["kind"] == 'source-only':
                where = ", ".join(c["sources"])
                found.append((ticket, n, f"WARN deps: #{ticket}: #{n} is in {where} but not stored"))
            else:
                found.append((ticket, n, f"WARN deps: #{ticket}: #{n} is stored but in no read source"))
        for n in requires:
            if n in ev.backfill_done:
                found.append((ticket, n, f"note deps: #{ticket} requires #{n}, met by a backfilled done row "
                                         f"(no merge evidence)"))

    found.sort(key=lambda item: (item[0], item[1]))
    return [line for _, _, line in found]
