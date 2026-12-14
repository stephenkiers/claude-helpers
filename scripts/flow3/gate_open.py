"""
What the merge gate counts as still open, read from the flow's records alone (no model, no git), so the gate screen,
the PR text (steps/review.open_findings) and the ticket metrics agree (#1117 F2, F3, F33).
"""
from typing import Any, Dict, Iterable, List, Mapping, Set

Doc = Dict[str, Any]


def _dicts(rows: Any) -> List[Doc]:
    return [r for r in rows or [] if isinstance(r, dict)] if isinstance(rows, list) else []


def fixed_ids(fix_rounds: Iterable[Mapping[str, Any]]) -> Set[str]:
    """Every finding id any fix round fixed."""
    return {str(i) for r in fix_rounds for i in r.get("fixed") or []}


def carried_ids(review_rounds: Iterable[Mapping[str, Any]]) -> Set[str]:
    """Ids of findings whose fix did not land and that a later review round raised again as a finding of its own
    (`source: not_landed`, `repeat_of`; #1117). The later finding is the one listed."""
    return {str(f.get("repeat_of")) for r in review_rounds for f in _dicts(r.get("findings"))
            if f.get("source") == "not_landed" and f.get("repeat_of")}


def open_regressions(fix_rounds: Any) -> List[Doc]:
    """
    The regressions a fix check found in a fix (`regressions` on any fix round, not only the last: a send-back fix
    round after it records none), minus those a fix round fixed. No review round reads them, so they are open. One
    entry per id (the newest record), in the order first found; each is the regression finding plus `fix_round`
    (the index of the fix round that found it) and, when that fix round recorded it, `review_round`.
    """
    rounds = _dicts(fix_rounds)
    done = fixed_ids(rounds)
    out: Dict[str, Doc] = {}
    for n, r in enumerate(rounds):
        for g in _dicts(r.get("regressions")):
            gid = str(g.get("id") or "")
            if gid and gid not in done:
                out[gid] = dict(g, fix_round=n)
                if isinstance(r.get("review_round"), int):
                    out[gid]["review_round"] = r["review_round"]
    return list(out.values())


def regression_reason(g: Mapping[str, Any]) -> str:
    """Why a regression from open_regressions is open, for the gate line and the PR text."""
    return "the fix check of fix round %s found the fix introduced this (%s, %s)" % (
        g.get("fix_round", "?"), g.get("severity") or "?", g.get("file") or "no file")
