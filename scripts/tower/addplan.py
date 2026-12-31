"""What adding a ticket would bring along: its open requirements and the links recorded on GitHub (#784).

``build`` only reads (the registry, flow dirs, pending add commands and the provider); nothing is written. The CLI
and ``POST /api/add-plan`` show its result and then queue either the ``accept`` or the ``decline`` payloads.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Iterable, Optional

from scripts.flow3.provider import IssueNotFound
from scripts.flow3.tickets import lines_outside_fences  # the one fence walker

from . import commands, reader, tickets
from .paths import repo_dir
from .store import read_json
from .tickets import body_requirements, dangling, find_cycle, read_edges, task_list_refs  # noqa: F401 (re-export)
from .util import exc_line

log = logging.getLogger("tower")

# Issue number bounds: 1 to 2^31-1 (2147483647)
MIN_ISSUE = 1
MAX_ISSUE = 2147483647

_REF = re.compile(r"(?<![\w/])#(\d{1,10})")  # not owner/repo#5: requirements are same-repo only
# Deliberately separate from DEPENDENCY_LINE: this only drives a warning about links that were not read,
# and defuse must not use it.
HINT_LINE = re.compile(r'^\s*(?:(?:[-*+]|\d+[.)])\s+)?(?:\[[ xX]\]\s+)?[*_]*(?:needs|after|wait)\b', re.IGNORECASE)


def provider_for(repo: str) -> Optional[Any]:
    """The flow3 provider of the checkout recorded in the repo's control.json, or None when unknown."""
    try:
        control = read_json(repo_dir(repo) / "control.json", {})
    except OSError:
        return None
    root = control.get("repo_root") if isinstance(control, dict) else None
    if not isinstance(root, str) or not root or not Path(root).is_dir():
        return None
    try:
        from scripts.flow3 import provider, repoconfig  # lazy: only an add pays for it

        return provider.for_repo(Path(root), repoconfig.load(Path(root)))
    except Exception as exc:  # an unconfigured checkout must not stop a plain add
        log.warning("tower: %s: no issue provider: %s", repo, exc_line(exc))
        return None


def missed_links(body: str, members: Iterable[int], found: Iterable[int]) -> list[tuple[int, str]]:
    """(mentioned number, stripped line) for lines starting Needs, After or Wait that name one of ``members``
    not in ``found``. Each number appears once across the body; code blocks are ignored."""
    members = set(members)
    found = set(found)
    seen: set[int] = set()
    out: list[tuple[int, str]] = []
    for line in lines_outside_fences(body or ""):
        if not HINT_LINE.match(line):
            continue
        for n in (int(x) for x in _REF.findall(line)):
            if n in members and n not in found and n not in seen:
                seen.add(n)
                out.append((n, line.strip()))
    return out


def _running_flows(repo: str) -> dict[int, str]:
    """issue -> stage of its flow that is not done. A finished split (non-empty ``split_into``) is not running."""
    return {f["issue"]: str(f.get("stage") or "unknown") for f in reader.snapshot(repo).get("flows") or []
            if isinstance(f, dict) and isinstance(f.get("issue"), int) and f.get("status") not in ("done", "unreadable")
            and not (isinstance(f.get("split_into"), list) and f.get("split_into"))}


def _known(repo: str) -> dict[int, dict[str, Any]]:
    """Live registry rows by issue, plus the pending commands the orchestrator has not consumed yet.

    A pending add contributes its payload when the issue has no row. A pending set_requires replaces the
    ``requires`` of a Tower row that is queued, launch_failed or ready_to_close (the same rule as
    ``tickets.set_requires``), applied in queue order on a copy, so later checks see the edit that will
    be applied first. Loaded rows and command payloads are never mutated.
    """
    rows = {t["issue"]: t for t in tickets.load(repo) if t.get("state") != "removed"}
    for cmd in commands.pending(repo):
        payload = cmd.get("payload")
        if cmd.get("kind") not in ("add", "set_requires") or not isinstance(payload, dict):
            continue
        if commands.record(cmd, commands.PENDING)["status"] != "pending" or not isinstance(payload.get("issue"), int):
            continue
        number = payload["issue"]
        if cmd.get("kind") == "add":
            rows.setdefault(number, payload)
            continue
        requires = payload.get("requires")
        row = rows.get(number)
        if row is None or not isinstance(requires, list):
            continue
        if tickets.source_of(row) == "tower" and row.get("state", "queued") in ("queued", "launch_failed",
                                                                               "ready_to_close"):
            copy = {k: v for k, v in row.items() if k != "requires_source"}
            copy["requires"] = list(requires)
            rows[number] = copy
    return rows


def _check_cycle(graph: dict[int, list[int]], root: int) -> None:
    """ValueError naming the first ``requires`` cycle reachable from ``root`` (deps.find_cycle)."""
    from scripts.flow3.tickets import cycle_message  # one wording for every dependency cycle
    loop = find_cycle(graph, root)
    if loop is not None:
        raise ValueError(cycle_message(loop))


def build(repo: str, issue: int, provider: Any, *, title: Optional[str] = None, priority: Optional[Any] = None,
          requires: Iterable[int] = (), related: Iterable[int] = (), epic: bool = False) -> dict[str, Any]:
    """The add plan for ``issue``. See the module docstring.

    Returns ``issue``, ``title``, ``links`` (every requirement of the ticket and of each pulled-in one),
    ``offers`` (open and not recorded, found recursively), ``accept`` (add payloads, requirements first),
    ``decline`` (the ticket alone, with only the given requirements), ``warnings`` (failed lookups) and
    ``hints`` (with ``epic`` only, else []: one dict per sub-issue ``{'issue', 'mentions', 'lines', 'requires',
    'launched'}`` for a Needs/After/Wait line naming another sub-issue that is not a requirement of it; only
    sub-issues queued or adopted by this add, held queued/launch_failed/ready_to_close, or launched).
    A ticket Tower already holds gets no offers or imports. An offer or link whose ticket has a flow that is
    not done carries ``flow`` (its stage). ValueError for a cycle or a bad priority. ``priority`` is a number
    0-100 or an old word (``tickets.parse_priority``); None means not given, and only the ticket's own payload
    carries one when given.

    With ``epic``, the ticket also requires its sub-issues and task-list references (closed ones included,
    never offered), a held ticket is searched again, a running flow flow3 started is offered so that
    accepting adopts it, each link carries ``title``, the ticket's payload carries ``kind: "epic"`` and
    ``decline`` is empty. ValueError when the epic itself has a running flow.
    A finished split does not count as the epic's running flow, so its parent can become an epic.
    """
    prio = None if priority is None else tickets.parse_priority(priority)
    given = list(dict.fromkeys(int(n) for n in requires))
    related = list(dict.fromkeys(int(n) for n in related))
    known = _known(repo)
    running = _running_flows(repo)
    if epic and issue in running:
        raise ValueError("#%d has a running flow (%s) and cannot be an epic" % (issue, running[issue]))
    warnings: list[str] = []
    cache: dict[int, Any] = {}
    confirmed_missing: set[int] = set()  # the provider said the issue does not exist (not a failed read)

    def lookup(number: int) -> Any:
        if number not in cache:
            try:
                cache[number] = provider.get_issue(number)
            except Exception as exc:
                cache[number] = None
                if isinstance(exc, IssueNotFound):
                    confirmed_missing.add(number)
                warnings.append("could not read #%d: %s" % (number, exc_line(exc)))
        return cache[number]

    root = lookup(issue)
    root_title = title or (root.title if root is not None else "") or "Issue %d" % issue
    # A Tower add on a Tower row is refused, so nothing is pulled in for it.
    # An epic add is the exception: it adds to a held ticket.
    recorded = not epic and issue in known and tickets.source_of(known[issue]) == "tower"

    def imported(number: int) -> dict[int, str]:
        if recorded:
            return {}
        links: Optional[list[int]] = None
        try:
            links = [int(n) for n in provider.blocked_by(number)]
        except Exception as exc:
            warnings.append("could not read the blocked-by links of #%d: %s" % (number, exc_line(exc)))
        found = lookup(number)
        body = found.body if found is not None else ""
        edges = read_edges(number, links=links)["edges"]
        out: dict[int, str] = {e["issue"]: e["provenance"] for e in edges}
        # read_edges drops self-edges; an add keeps them so the cycle check refuses them.
        if number in (links or []):
            out[number] = "github-link"
        # The body is read here, not by read_edges.
        for n in body_requirements(body):
            out.setdefault(n, "body")
        return out

    def children() -> dict[int, str]:
        subs: Optional[list[int]] = None
        try:
            subs = [int(n) for n in provider.sub_issues(issue)]
        except Exception as exc:
            warnings.append("could not read the sub-issues of #%d: %s" % (issue, exc_line(exc)))
        # The epic's own structure. A sub-issue also named on a body line stays 'sub-issue'; body lines are
        # read by imported() with their own source.
        out: dict[int, str] = {}
        for n in subs or []:
            if n != issue:
                out.setdefault(n, "sub-issue")
        for n in task_list_refs(root.body if root is not None else ""):
            if n != issue:
                out.setdefault(n, "task-list")
        return out

    links: list[dict[str, Any]] = []
    offers: list[dict[str, Any]] = []
    sources: dict[int, dict[int, str]] = {}  # ticket being added -> requirement -> source
    todo = [issue]
    kids: set[int] = set()
    for node in todo:  # grows while iterating
        found = dict.fromkeys(given, "given") if node == issue else {}
        extra = children() if epic and node == issue else {}
        if epic and node == issue:
            kids = set(extra)
        for n, source in [*extra.items(), *imported(node).items()]:
            found.setdefault(n, source)
        sources[node] = found
        for n, source in found.items():
            target = lookup(n)
            state = str(target.state).lower() if target is not None else ""
            state = state if state in ("open", "closed") else ("closed" if state == "merged" else "unknown")
            link = {"from": node, "issue": n, "source": source, "state": state, "queued": n in known}
            flow = {"flow": running[n]} if n in running else {}
            link.update(flow)
            if epic:
                link["title"] = (target.title if target is not None else "") or "Issue %d" % n
            links.append(link)
            adopt = epic and n in running and n in known and tickets.source_of(known[n]) != "tower"
            if state == "open" and (n not in known or adopt) and n != issue and not recorded and n not in todo:
                todo.append(n)
                offers.append({"issue": n, "title": target.title or "Issue %d" % n, **flow})

    hints: list[dict[str, Any]] = []
    for n in sorted(kids):
        child = cache.get(n)
        # A closed or merged sub-issue is finished work: no hint, whatever Tower holds for it.
        if child is None or str(child.state).lower() in ("closed", "merged"):
            continue
        row = known.get(n)
        if n not in sources and row is None:  # never queued
            continue
        if row is not None and row.get("state") == "done":
            continue
        if n in running or (row is not None and row.get("state") == "launched"):
            launched = True
        elif n in sources:
            launched = False
        elif row is not None and tickets.source_of(row) == "tower" and \
                row.get("state", "queued") in ("queued", "launch_failed", "ready_to_close"):
            launched = False  # a pending add payload has no state yet: it is queued
        else:
            continue
        if n in sources:
            have = list(sources[n])
        else:
            have = [d for d in ((row or {}).get("requires") or []) if isinstance(d, int)]
        pairs = missed_links(child.body or "", kids - {n}, have)
        if not pairs:
            continue
        hints.append({"issue": n, "mentions": list(dict.fromkeys(m for m, _ in pairs)),
                      "lines": list(dict.fromkeys(line for _, line in pairs)),
                      "requires": have, "launched": launched})

    graph = {n: [d for d in row.get("requires") or [] if isinstance(d, int)] for n, row in known.items()}
    graph.update((n, list(dict.fromkeys([*graph.get(n, []), *found]))) for n, found in sources.items())
    _check_cycle(graph, issue)

    if provider is not None:
        # A requirement the provider cannot find, and the registry does not hold, is refused. get_issue cannot
        # tell "not found" from a failed read; issue_states omits the former and raises on the latter.
        readable = {n for n, target in cache.items() if target is not None}
        needed = list(dict.fromkeys(n for found in sources.values() for n in found))
        suspects = dangling(needed, known, readable)
        if suspects:
            try:
                states = provider.issue_states(suspects)
            except Exception as exc:
                warnings.append("could not check that %s exists: %s"
                                % (", ".join("#%d" % n for n in suspects), exc_line(exc)))
            else:
                for n in suspects:
                    if n in states:
                        continue
                    named = [(ticket, found[n]) for ticket, found in sources.items() if n in found]
                    # Refused only when the provider confirmed the issue is missing. A failed read is kept
                    # as unknown, with a warning, whatever issue_states omitted.
                    if n in confirmed_missing and any(source == "given" for _, source in named):
                        raise ValueError("dangling requirement #%d: not in the registry and the issue does not "
                                         "exist; check the number" % n)
                    # Imported, not typed: the edge is kept, so the plan can still be declined.
                    for ticket, source in named:
                        fix = "fix that line" if source in ("body", "task-list") else "remove that link"
                        if n in confirmed_missing:
                            what = "the issue does not exist"
                        else:
                            what = "could not confirm the issue exists"
                        warnings.append("dangling requirement #%d (%s of #%d): %s; %s"
                                        % (n, source, ticket, what, fix))

    titles = {o["issue"]: o["title"] for o in offers}

    def payload(number: int, found: dict[int, str]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "issue": number,
            "title": root_title if number == issue else titles[number],
            "requires": list(found),
            "related": related if number == issue else [],
        }
        # A pulled-in ticket carries no priority: a new row gets the default, an adopted row keeps its own,
        # and effective_priorities raises it while it is needed. The root carries one only when given.
        if number == issue and prio is not None:
            out["priority"] = prio
        marked = {str(n): s for n, s in found.items() if s != "given"}
        if marked:
            out["requires_source"] = marked
        if epic and number == issue:
            out["kind"] = "epic"
        return out

    ordered: list[int] = []
    seen: set[int] = set()

    def visit(number: int) -> None:
        if number in seen:
            return
        seen.add(number)
        for dep in sources[number]:
            if dep in sources:
                visit(dep)
        ordered.append(number)

    visit(issue)
    incomplete = bool(warnings)
    return {"issue": issue, "title": root_title, "links": links, "offers": offers,
            "accept": [payload(n, sources[n]) for n in ordered],
            "decline": [] if epic else [payload(issue, dict.fromkeys(given, "given"))], "warnings": warnings,
            "hints": hints, "incomplete": incomplete}


def check_requires(repo: str, issue: int, requires: list[int]) -> list[int]:
    """Refuse a ``requires`` replacement for ``issue`` that could not be queued; return its current requires.

    ``_known`` supplies the registry plus pending adds and pending requirement edits, so the current list
    returned is the one the orchestrator will hold when this command is applied. ValueError for an unknown
    ticket, a launched or done one (same wording as ``tickets.set_requires``), or a cycle against that view
    ('dependency cycle: #a -> #b -> #a'). Nothing is written.
    """
    known = _known(repo)
    row = known.get(issue)
    if row is None:
        raise ValueError(f"issue {issue} is not recorded in {repo}")
    state = row.get("state")
    if state == "launched":
        raise ValueError(f"issue {issue} is already launched; changing its requirements would not stop it "
                         f"(hold it with: python3 -m scripts.tower hold {issue} --repo {repo})")
    if state == "done":
        raise ValueError(f"issue {issue} is already done")
    graph = {n: [d for d in r.get("requires") or [] if isinstance(d, int)] for n, r in known.items()}
    graph[issue] = [int(n) for n in requires]
    _check_cycle(graph, issue)
    return [d for d in row.get("requires") or [] if isinstance(d, int)]
