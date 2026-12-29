"""
Which requirements were really merged. For each issue number, the provider names the merge commit of the
pull request that closed it; that commit counts as merged only when it is an ancestor of `origin/<base>`.
A lookup that fails, or a git answer that is not yes or no, is recorded as unverified, never as merged.
"""

from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, TypedDict

from scripts.flow3 import deps, gitops


class MergeEvidence(TypedDict):
    merged: List[int]
    unverified: Dict[int, str]


class Gathered(TypedDict):
    edges: deps.ReadEdges
    evidence: deps.Evidence
    unread: List[str]


def _one_line(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return text[:300] or type(exc).__name__


def merge_evidence(provider: Any, repo_root: Path, base: str, numbers: Sequence[int]) -> MergeEvidence:
    """The issues among `numbers` whose closing pull request is merged into origin/<base>, plus the ones
    that could not be checked, each with a one-line reason. Never fetches."""
    merged: List[int] = []
    unverified: Dict[int, str] = {}
    for number in dict.fromkeys(int(n) for n in numbers):
        try:
            sha = provider.merged_pr(number)
        except Exception as exc:  # noqa: BLE001 - any failed lookup is unverified, the loop goes on
            unverified[number] = "could not read the merge state: %s" % _one_line(exc)
            continue
        if sha is None:
            continue
        verdict = gitops.is_ancestor(repo_root, sha, "origin/" + base)
        if verdict == "yes":
            merged.append(number)
        elif verdict == "error":
            unverified[number] = "merge commit %s not found under origin/%s; fetch origin" % (sha[:12], base)
    return {"merged": merged, "unverified": unverified}


class StoredEdges(TypedDict):
    stored: List[int]
    stored_source: Optional[Dict[str, str]]
    epic: bool


def stored_edges(rows: Sequence[Mapping[str, Any]], issue: int) -> StoredEdges:
    """What the live registry row of `issue` stores. A row whose state is 'removed' is not the ticket's row."""
    from scripts.flow3 import tickets  # lazy, as in gather

    row = next((r for r in rows if r.get("issue") == issue and r.get("state") != "removed"), None)
    if row is None:
        return {"stored": [], "stored_source": None, "epic": False}
    return {"stored": tickets.requires_of(dict(row)), "stored_source": row.get("requires_source"),
            "epic": row.get("kind") == "epic"}


def needs_merge_check(numbers: Sequence[int], states: Mapping[int, str], flows: Sequence[Mapping[str, Any]],
                      rows: Sequence[Mapping[str, Any]]) -> List[int]:
    """The closed issues among `numbers` with no done flow and no done row."""
    done = {f["issue"] for f in flows if f.get("status") == "done"}
    done |= {r["issue"] for r in rows if r.get("state") == "done"}
    return [n for n in numbers if states.get(n) == "closed" and n not in done]


def gather(repo: str, issue: int, provider: Any, repo_root: Path, base: str, strict: bool, *,
           body: Optional[str], refresh: Optional[Callable[[], None]] = None) -> Gathered:
    """The one input-assembly helper for flow3 callers: the edges of `issue` and the evidence for them.

    Reads the registry and the flow dirs, the provider's blocked-by links and the states of the edge issues.
    A failed read never raises: it is recorded in `unread` (the registry, links) or as unverified (states). A
    registry that cannot be read is a stop (#1197): its reason is in `unread` and no stored requirements are seen.
    A row whose state is 'removed' is not the ticket's row. With `strict`, the closed edges with no done flow or
    done row get a merge check. Never fetches itself: `refresh`, when given, is called once just before that merge
    check (and not at all when there is none), so the caller can bring origin/<base> up to date.
    """
    from scripts.flow3 import tickets  # lazy: tickets imports deps, and keeping it out of module load avoids a cycle

    unread: List[str] = []
    try:
        rows = tickets.load_strict(repo)
    except (tickets.RegistryCorrupt, OSError) as exc:
        rows = []
        unread.append("could not read the ticket registry: %s" % _one_line(exc))
    flows = tickets.flow_rows(repo)
    own = stored_edges(rows, issue)

    links: Optional[List[int]]
    try:
        links = list(provider.blocked_by(issue))
    except Exception as exc:  # noqa: BLE001 - a failed link read is recorded, never a stop here
        links = None
        unread.append("could not read the blocked-by links of #%d: %s" % (issue, _one_line(exc)))

    read = deps.read_edges(issue, stored=own["stored"], stored_source=own["stored_source"], body=body, links=links,
                           epic=own["epic"])
    edge_issues = [e["issue"] for e in read["edges"]]

    states: Dict[int, str] = {}
    unverified: Dict[int, str] = {}
    if edge_issues:
        try:
            states = dict(provider.issue_states(edge_issues))
        except Exception as exc:  # noqa: BLE001 - every edge is then unverified, with the reason
            reason = _one_line(exc)
            unverified = {n: reason for n in edge_issues}

    merged: List[int] = []
    if strict:
        closed = needs_merge_check(edge_issues, states, flows, rows)
        if closed:
            if refresh is not None:
                refresh()
            checked = merge_evidence(provider, repo_root, base, closed)
            merged = checked["merged"]
            unverified.update(checked["unverified"])

    ev = deps.evidence(flows=flows, rows=rows, states=states, merged=merged, unverified=unverified, strict=strict)
    return {"edges": read, "evidence": ev, "unread": unread}
