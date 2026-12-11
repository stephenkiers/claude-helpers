"""
Merge duplicate review findings within one round (#1053). Pure: no I/O, no git.

Several lenses often report the same defect in the same file. Before the verifier runs, the review step
collapses such findings to one: the first one found keeps its id, records the ids it absorbed in `merged`,
and takes the worst severity in its group. The verifier, the Triage Chief, the fixers and the merge gate
then see distinct items only.

The rule is conservative. Two findings are the same defect only when they name the same non-empty file and
either their titles are near-identical (a difflib ratio of at least TITLE_RATIO, measured over words, so
"thing 1" and "thing 2" stay apart) or their suggested fixes are the same text of at least MIN_FIX_WORDS words
(a terse "add a test" names no defect). A critical or security finding merges only on an exact match of both
title and fix, so a serious finding is never folded into a merely similar one.
"""
import difflib
import re
from typing import Any, Dict, List, Tuple

__all__ = ["TITLE_RATIO", "MIN_FIX_WORDS", "normalize", "same_defect", "groups", "collapse", "into", "also_text"]

Doc = Dict[str, Any]

TITLE_RATIO = 0.85
MIN_FIX_WORDS = 4
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def normalize(text: str) -> str:
    """Lowercase, punctuation stripped, whitespace collapsed."""
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())


def _path(f: Doc) -> str:
    p = str(f.get("file") or "").strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return re.sub(r"/+", "/", p).lower()


def _fix(f: Doc) -> str:
    return normalize(str(f.get("suggestion") or f.get("fix") or ""))


def _strict(f: Doc) -> bool:
    """A critical or security finding: it merges only on an exact title and fix match."""
    return (f.get("severity") == "critical" or "security" in str(f.get("lens") or "").lower()
            or bool(f.get("security")) or normalize(str(f.get("category") or "")) == "security")


def same_defect(a: Doc, b: Doc) -> bool:
    """True when two findings name the same non-empty file and the same defect (see the module docstring)."""
    if not _path(a) or _path(a) != _path(b):
        return False
    ta, tb, fa, fb = normalize(a.get("title") or ""), normalize(b.get("title") or ""), _fix(a), _fix(b)
    if _strict(a) or _strict(b):
        return bool(ta) and ta == tb and fa == fb
    return ((bool(ta) and difflib.SequenceMatcher(None, ta.split(), tb.split()).ratio() >= TITLE_RATIO)
            or (len(fa.split()) >= MIN_FIX_WORDS and fa == fb))


def groups(findings: List[Doc]) -> List[List[str]]:
    """
    Finding ids grouped by defect, greedy in list order: each finding joins the first earlier group whose
    first member it matches. A refuted finding is never grouped (it stands alone).
    """
    out: List[List[Doc]] = []
    for f in findings:
        home = None if f.get("status") == "refuted" else next(
            (g for g in out if g[0].get("status") != "refuted" and same_defect(g[0], f)), None)
        if home is None:
            out.append([f])
        else:
            home.append(f)
    return [[str(f.get("id")) for f in g] for g in out]


def collapse(findings: List[Doc]) -> Tuple[List[Doc], Doc]:
    """
    The kept findings (the first of each group, in original order) and a record
    {"raw": N, "distinct": M, "merged": {keeper_id: [merged ids]}}. A keeper gets `merged` (any ids it already
    held come first) and the worst severity in its group; a Carl challenge on a merged finding moves to a
    keeper that has none. The input is not changed.
    """
    by_id = {str(f.get("id")): f for f in findings}
    kept: List[Doc] = []
    merged: Dict[str, List[str]] = {}
    for g in groups(findings):
        keeper = dict(by_id[g[0]])
        if len(g) > 1:
            rest = [by_id[i] for i in g[1:]]
            ids = [str(x) for x in keeper.get("merged") or []]
            for r in rest:
                ids += [i for i in [str(r.get("id"))] + [str(x) for x in r.get("merged") or []] if i not in ids]
            keeper["merged"] = ids
            merged[g[0]] = ids
            keeper["severity"] = min((str(x.get("severity") or "low") for x in [keeper] + rest),
                                     key=lambda s: _SEVERITY_RANK.get(s, 3))
            if "challenge" not in keeper:
                keeper.update(next(({"challenge": r["challenge"]} for r in rest if "challenge" in r), {}))
        kept.append(keeper)
    return kept, {"raw": len(findings), "distinct": len(kept), "merged": merged}


def into(cur: Doc) -> List[Doc]:
    """
    Collapse a review round's findings once: on the first call, `cur["findings"]` becomes the kept list and
    `cur["dedupe"]` the record; a later call (a resumed round) changes nothing. Returns `cur["findings"]`.
    """
    if "dedupe" not in cur:
        cur["findings"], cur["dedupe"] = collapse(list(cur.get("findings") or []))
    kept: List[Doc] = cur["findings"]
    return kept


def also_text(f: Doc) -> str:
    """' (also r1-7, r1-9)' for a keeper that absorbed other findings, else ''."""
    ids = [str(i) for i in f.get("merged") or []]
    return " (also %s)" % ", ".join(ids) if ids else ""
