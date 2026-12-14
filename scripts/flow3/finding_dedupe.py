"""
Merge duplicate review findings within one round (#1053). Pure: no I/O, no git.

Several lenses often report the same defect in the same file. Before the verifier runs, the review step
collapses such findings to one: the first one found keeps its id, records the ids it absorbed in `merged`,
and takes the worst severity in its group. The verifier, the Triage Chief, the fixers and the merge gate
then see distinct items only.

The rule is conservative. Two findings are the same defect only when they name the same non-empty file, sit
within LINE_WINDOW lines of each other (or both have no line; a finding with a line never merges with one
without), and either their titles are near-identical (a difflib ratio of at least TITLE_RATIO, measured over words, so
"thing 1" and "thing 2" stay apart) or their suggested fixes are the same text of at least MIN_FIX_WORDS words
(a terse "add a test" names no defect). Titles that differ by a negation word ("is released" against "is not
released") are never near-identical. A critical or security finding merges only on an exact match: the same
normalised title, detail and fix, and equal lines (or both missing), so a serious finding is never folded into a
merely similar one, nor a second site of it into the first.

A keeper records each absorbed copy's own id, line and detail in `merged_from`, so no location is lost.
"""
import difflib
import re
from typing import Any, Dict, List, Optional, Tuple

from scripts.flow3 import stakes

__all__ = ["TITLE_RATIO", "MIN_FIX_WORDS", "LINE_WINDOW", "normalize", "same_defect", "groups", "collapse", "into", "against_prior",
           "also_text"]

Doc = Dict[str, Any]

TITLE_RATIO = 0.85
MIN_FIX_WORDS = 4
LINE_WINDOW = 10
# Normalised negation tokens; "t" is what is left of can't, won't, isn't once punctuation is stripped.
_NEGATIONS = ("not", "no", "never", "without", "isn", "doesn", "don", "cannot", "t")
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


def _line(f: Doc) -> Optional[int]:
    """The finding's line as an int; None when missing, empty or not a number."""
    v = f.get("line")
    if isinstance(v, bool):
        return None
    try:
        return int(str(v).strip()) if v is not None else None
    except ValueError:
        return None


def _negation_differs(ta: str, tb: str) -> bool:
    return any(w in _NEGATIONS for w in set(ta.split()) ^ set(tb.split()))


def _strict(f: Doc) -> bool:
    """A critical or security finding: it merges only on an exact title, detail, fix and line match."""
    return f.get("severity") == "critical" or stakes.is_security(f)


def same_defect(a: Doc, b: Doc) -> bool:
    """True when two findings name the same non-empty file and the same defect (see the module docstring)."""
    if not _path(a) or _path(a) != _path(b):
        return False
    la, lb = _line(a), _line(b)
    if (la is None) != (lb is None) or (la is not None and lb is not None and abs(la - lb) > LINE_WINDOW):
        return False
    ta, tb, fa, fb = normalize(a.get("title") or ""), normalize(b.get("title") or ""), _fix(a), _fix(b)
    if _strict(a) or _strict(b):
        return (bool(ta) and ta == tb and fa == fb and la == lb
                and normalize(a.get("detail") or "") == normalize(b.get("detail") or ""))
    return ((bool(ta) and not _negation_differs(ta, tb)
             and difflib.SequenceMatcher(None, ta.split(), tb.split()).ratio() >= TITLE_RATIO)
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
    held come first), `merged_from` (each absorbed copy's own id, line and detail; missing keys omitted) and the
    worst severity in its group. A keeper that absorbed a not-landed finding takes its `source` and `repeat_of` when it
    has no `repeat_of` of its own (#1117 F32). Its own line and detail are kept, and a Carl challenge stays on the finding it
    was made on: a merged copy's challenge is not moved to the keeper. The input is not changed.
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
            keeper["merged_from"] = list(keeper.get("merged_from") or []) + [
                e for r in rest for e in [{k: r[k] for k in ("id", "line", "detail") if r.get(k) is not None}]
                + list(r.get("merged_from") or [])]
            merged[g[0]] = ids
            keeper["severity"] = min((str(x.get("severity") or "low") for x in [keeper] + rest),
                                     key=lambda s: _SEVERITY_RANK.get(s, 3))
            # #1117 F32: a not-landed finding absorbed into another still carries its original, so the gate and the
            # PR text list the defect once (gate_open.carried_ids reads `source` and `repeat_of`).
            landed = next((r for r in rest if r.get("source") == "not_landed" and r.get("repeat_of")), None)
            if landed is not None and keeper.get("source") != "not_landed" and not keeper.get("repeat_of"):
                keeper["source"], keeper["repeat_of"] = "not_landed", landed["repeat_of"]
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


def against_prior(cur: Doc, prior_rounds: List[Doc]) -> Dict[str, str]:
    """
    Link this round's findings to earlier rounds' (#1118): a finding that `same_defect`s an earlier one records
    `repeat_of` (the earlier id; the newest earlier round wins), unless it already has one (a not-landed fix).
    Its own id is kept, so nothing downstream loses it. Runs once per round: the record is `cur["prior_dedupe"]`
    ({id: earlier id}); a later call (a resumed round) changes nothing. Returns that record.
    """
    if "prior_dedupe" in cur:
        done: Dict[str, str] = cur["prior_dedupe"]
        return done
    earlier = [f for rnd in reversed(prior_rounds) if isinstance(rnd, dict)
               for f in rnd.get("findings") or [] if isinstance(f, dict) and f.get("status") != "refuted"]
    linked: Dict[str, str] = {}
    for f in cur.get("findings") or []:
        if not isinstance(f, dict) or f.get("repeat_of"):
            continue
        twin = next((p for p in earlier if same_defect(p, f)), None)
        if twin is not None:
            f["repeat_of"] = str(twin.get("id"))
            linked[str(f.get("id"))] = str(twin.get("id"))
    cur["prior_dedupe"] = linked
    return linked


def also_text(f: Doc) -> str:
    """
    ' (also r1-7 at line 14, r1-9)' for a keeper that absorbed other findings, else ''. A merged id shows its
    line when `merged_from` knows it and it differs from the keeper's.
    """
    lines = {str(e.get("id")): _line(e) for e in f.get("merged_from") or [] if isinstance(e, dict)}
    ids = [str(i) for i in f.get("merged") or []]
    own = _line(f)
    return " (also %s)" % ", ".join(
        i + (" at line %d" % n if (n := lines.get(i)) is not None and n != own else "") for i in ids) if ids else ""
