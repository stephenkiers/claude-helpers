"""
Merging review cards (#639, PLAN.md 7.5): when several needs_you findings raise the same decision, the human
answers one merged card instead of many.

Only cards of the same kind, with the same option ids and the same recommended option, whose file sets overlap
(#1118; identical sets were required before), are candidates. Critical and security findings are never merged.
One matcher call proposes the groups, and the driver accepts a group only when its own structural check passes:
one shape, and file sets that connect through overlaps. Deferral cards the review step already grouped as one
defect (`defer_group`, finding_dedupe's rules) are merged without the matcher. Any failure means no merging: every finding
keeps its own card. A merged card carries `covers` and a `split` option; the review step fans its answer out
to every covered finding.
"""

import json
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple, TypedDict

from scripts.flow3 import prompts, questions, record, schemas, stakes
from scripts.flow3.context import Ctx
from scripts.flow3.types import CallSpec, FlowStop

Doc = Dict[str, Any]
Key = Tuple[str, Tuple[str, ...], str, FrozenSet[str]]
Item = Tuple[Doc, Doc, List[str]]


class CardCover(TypedDict):
    finding_id: str
    title: str
    lens: str


# Merged card id (the first finding's id) to the ids of the findings its answer covers.
ReviewGroups = Dict[str, List[str]]


def mergeable(f: Doc) -> bool:
    """Critical and security findings always keep their own card."""
    return f.get("severity") != "critical" and not stakes.is_security(f)


def structure_key(q: Doc, files: List[str]) -> Key:
    """What two cards must share to be merged: kind, option ids and recommended option, plus the file set
    (compared by overlap, see compatible). The recommended option is included, so a group whose members
    recommend different options is rejected."""
    options = tuple(sorted(str(o.get("id")) for o in q.get("options") or [] if isinstance(o, dict)))
    return (str(q.get("kind") or ""), options, str(q.get("recommended") or ""),
            frozenset(x.strip() for x in files if x.strip()))


def _overlap(a: Key, b: Key) -> bool:
    """Two file sets overlap; two empty sets count as the same (no file named on either card)."""
    return bool(a[3] & b[3]) or (not a[3] and not b[3])


def compatible(members: List[Key]) -> bool:
    """One shape (kind, option ids, recommended option), and file sets connected through overlaps (#1118)."""
    if not members or len({k[:3] for k in members}) != 1:
        return False
    reached, todo = {0}, [0]
    while todo:
        i = todo.pop()
        for j, k in enumerate(members):
            if j not in reached and _overlap(members[i], k):
                reached.add(j)
                todo.append(j)
    return len(reached) == len(members)


def identity(ids: List[str]) -> ReviewGroups:
    """Every finding on its own card."""
    return {i: [i] for i in ids}


def partition_ok(groups: ReviewGroups, ids: List[str]) -> bool:
    """Every finding is covered exactly once, and each card id is the first id of its list."""
    flat = [i for members in groups.values() for i in members]
    return (len(flat) == len(set(flat)) and set(flat) == set(ids)
            and all(members and key == members[0] for key, members in groups.items()))


def _view(q: Doc, f: Doc, files: List[str]) -> Doc:
    return {
        "finding_id": str(f.get("id") or q.get("id")), "kind": q.get("kind"), "question": q.get("question"),
        "context": q.get("context"), "files": files,
        "options": [{"id": o.get("id"), "label": o.get("label"), "consequence": o.get("consequence"),
                     **({"risk": o["risk"]} if o.get("risk") else {})}
                    for o in q.get("options") or [] if isinstance(o, dict)],
        "title": f.get("title"), "detail": f.get("detail"), "lens": f.get("lens"),
    }


def propose(ctx: Ctx, n: int, views: List[Doc]) -> Optional[List[List[str]]]:
    """One matcher call. None when it fails: the caller then merges nothing."""
    prompt = prompts.render("card_matcher", cards=json.dumps(views, indent=2, sort_keys=True))
    spec = CallSpec(role="card_matcher", prompt=prompt, schema=schemas.CARD_MATCHER, cwd=ctx.worktree,
                    tools=(), label="card-matcher-%d" % n)
    try:
        out = questions.model_call(ctx, spec).output or {}
    except Exception as exc:  # noqa: BLE001 - any matcher failure means no merge, never a stopped run (D1)
        why = exc.reason if isinstance(exc, FlowStop) else "%s: %s" % (type(exc).__name__, exc)
        record.journal(ctx.flow, "Could not group the review cards (%s); each finding is asked on its own card." % why)
        return None
    return [[str(i) for i in g.get("finding_ids") or []] for g in out.get("groups") or [] if isinstance(g, dict)]


def check_groups(proposed: List[List[str]], order: List[str], keys: Dict[str, Key],
                 allowed: Set[str]) -> Tuple[ReviewGroups, List[List[str]]]:
    """Accept the proposed groups that pass the structural check. Returns the groups (in `order`, every id
    in exactly one) and the proposals that were rejected for differing structure."""
    position = {i: p for p, i in enumerate(order)}
    used: Set[str] = set()
    accepted: Dict[str, List[str]] = {}
    rejected: List[List[str]] = []
    for ids in proposed:
        members: List[str] = []
        for i in ids:
            if i in allowed and i in position and i not in used and i not in members:
                members.append(i)
        members.sort(key=lambda i: position[i])
        if len(members) < 2:
            continue
        used.update(members)  # a rejected group's members stay singletons, and are not offered again
        got = [keys.get(i) for i in members]
        if any(k is None for k in got) or not compatible([k for k in got if k is not None]):
            rejected.append(members)
            continue
        accepted[members[0]] = members
    covered = {i for members in accepted.values() for i in members}
    groups: ReviewGroups = {}
    for i in order:
        if i in accepted:
            groups[i] = accepted[i]
        elif i not in covered:
            groups[i] = [i]
    return groups, rejected


def _fix_text(f: Doc) -> str:
    return str(f.get("suggestion") or "").strip() or "%s: %s" % (f.get("title"), f.get("detail"))


def _dedupe(rows: List[Doc], keys: Tuple[str, ...]) -> List[Doc]:
    seen: Set[Tuple[str, ...]] = set()
    out: List[Doc] = []
    for r in rows:
        k = tuple(str(r.get(x) or "") for x in keys)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def merge_question(members: List[Item]) -> Doc:
    """One question for a group of findings. `members` are (built question, finding, named files)."""
    first = members[0][0]
    count = len(members)
    findings = [f for _, f, _ in members]
    titles = [str(f.get("title") or "") for f in findings]
    files: List[str] = []
    for _, _, named in members:
        files.extend(x for x in named if x not in files)
    merged: Doc = dict(first)
    merged["id"] = first["id"]
    merged["question"] = "%s? One answer covers %d findings." % (
        str(first.get("question") or "").strip().rstrip("?"), count)
    # The first finding is already in the question and context; name only the others, and never by id.
    others = "; ".join("%s (%s)" % (str(f.get("title") or "").rstrip("."), f.get("lens")) for f in findings[1:])
    lead = str(first.get("context") or "").strip()
    if lead and lead[-1] not in ".!?":
        lead += "."
    merged["context"] = ("%s This answer also covers: %s." % (lead, others)).strip()
    kind = str(first.get("kind") or "")
    options: List[Doc] = []
    for o in first.get("options") or []:
        o = dict(o)
        if o.get("id") == "fix":
            fixes = " ".join("(%d) %s." % (n, _fix_text(f).rstrip(".;")) for n, f in enumerate(findings, 1))
            tail = ("A checker then reads the change. It can be undone by reverting the commit."
                    if kind == "risk" else "")
            o["consequence"] = ("%s may be changed to fix these %d findings: %s %s"
                                % (", ".join(files), count, fixes, tail)).strip()
            o["impact"] = "You get all %d fixed in this ticket: %s." % (count, "; ".join(titles))
        else:
            o["consequence"] = "%s This applies to all %d findings." % (o.get("consequence") or "", count)
            if str(o.get("impact") or "").strip():
                o["impact"] = "%s This applies to all %d findings." % (str(o["impact"]).strip(), count)
        # Every member's own risk for this option, so a merged card never hides a second finding's risk.
        risks = _dedupe([{"id": str(q["id"]), "text": str(m.get("risk") or "").strip()}
                         for q, _, _ in members for m in q.get("options") or []
                         if isinstance(m, dict) and m.get("id") == o.get("id") and str(m.get("risk") or "").strip()],
                        ("text",))
        if len(risks) > 1:
            o["risk"] = " ".join("%s: %s" % (r["id"], r["text"]) for r in risks)
        elif risks:
            o["risk"] = risks[0]["text"]
        options.append(o)
    options.append({
        "id": questions.SPLIT_OPTION, "label": "Ask me about each finding separately",
        "consequence": ("Nothing is decided yet; each of the %d findings is then handled on its own card, "
                        "and a standing rule may settle some of them without asking you." % count),
        "impact": "You spend a little more time now to answer each finding on its own."})
    merged["options"] = options
    for field in ("risk", "impact"):
        # Every member's own text, so a merged card never hides a second finding's risk or stakes.
        rows = _dedupe([{"id": str(q["id"]), "text": str(q.get(field) or "").strip()}
                        for q, _, _ in members if str(q.get(field) or "").strip()], ("text",))
        if len(rows) > 1:
            merged[field] = " ".join("%s: %s" % (r["id"], r["text"]) for r in rows)
        elif rows:
            merged[field] = rows[0]["text"]
    merged["reversible"] = all(bool(q.get("reversible", True)) for q, _, _ in members)
    merged["expert_views"] = _dedupe([v for q, _, _ in members for v in q.get("expert_views") or []],
                                     ("expert", "favours", "why"))
    themes: List[str] = []
    for q, _, _ in members:
        themes.extend(t for t in q.get("themes") or [] if t not in themes)
    merged["themes"] = themes
    merged["covers"] = [CardCover(finding_id=str(q["id"]), title=str(f.get("title") or ""),
                                  lens=str(f.get("lens") or "")) for q, f, _ in members]
    reason = first.get("recommendation_reason")
    if isinstance(reason, dict):
        reason = dict(reason)
        reason["relied_on"] = _dedupe(
            [r for q, _, _ in members
             for r in (q.get("recommendation_reason") or {}).get("relied_on") or [] if isinstance(r, dict)],
            ("expert", "part", "option"))
        reason["dissent"] = next((str((q.get("recommendation_reason") or {}).get("dissent") or "")
                                  for q, _, _ in members
                                  if str((q.get("recommendation_reason") or {}).get("dissent") or "").strip()), "")
        merged["recommendation_reason"] = reason
    return merged


def defer_groups(items: List[Item]) -> ReviewGroups:
    """Deferral cards the review step grouped as one defect (`defer_group`), first id -> members in order;
    only groups of two or more whose members share one shape (kind, options, recommended option), and never a
    critical or security finding."""
    out: Dict[str, List[str]] = {}
    shapes: Dict[str, set] = {}
    for q, f, named in items:
        g = q.get("defer_group")
        if g and mergeable(f) and not q.get("no_merge"):
            out.setdefault(str(g), []).append(str(q["id"]))
            shapes.setdefault(str(g), set()).add(structure_key(q, named)[:3])
    return {members[0]: members for g, members in out.items() if len(members) > 1 and len(shapes[g]) == 1}


def strip_group(q: Doc) -> Doc:
    """The question without the driver's grouping mark."""
    return {k: v for k, v in q.items() if k != "defer_group"}


def group(ctx: Ctx, n: int, items: List[Item]) -> Tuple[List[Doc], ReviewGroups]:
    """Merge compatible cards. `items` are (built question, finding, named files) in needs_you order.
    Returns one question per group, and the card id to covered finding ids map. Deferral cards grouped as one
    defect are merged first, without the matcher; the rest go to the matcher as before."""
    fixed = defer_groups(items)
    items = [(strip_group(q), f, named) for q, f, named in items]
    plain = [q for q, _, _ in items]
    ids = [str(q["id"]) for q in plain]
    taken = {i for members in fixed.values() for i in members}
    rest = [i for i in ids if i not in taken]
    by_id = {str(q["id"]): it for q, it in zip(plain, items)}
    groups = _matched(ctx, n, [by_id[i] for i in rest], rest)
    groups.update(fixed)
    position = {i: p for p, i in enumerate(ids)}
    ordered: ReviewGroups = {cid: groups[cid] for cid in sorted(groups, key=lambda c: position[c])}
    out: List[Doc] = []
    for cid, members in ordered.items():
        out.append(merge_question([by_id[i] for i in members]) if len(members) > 1 else by_id[cid][0])
    return out, ordered


def _matched(ctx: Ctx, n: int, items: List[Item], ids: List[str]) -> ReviewGroups:
    """The matcher's groups over `items` (ids in order), checked; every id on its own card when nothing merges."""
    # A card the rebuttal round split (`panel`) keeps its own card: its views and reasoning are its own.
    keys: Dict[str, Key] = {str(q["id"]): structure_key(q, named) for q, f, named in items
                            if mergeable(f) and not q.get("panel") and not q.get("no_merge")}
    shared = {i for i, k in keys.items() if any(j != i and compatible([k, o]) for j, o in keys.items())}
    if not shared:
        return identity(ids)
    views = [_view(q, f, named) for q, f, named in items if str(q["id"]) in shared]
    proposed = propose(ctx, n, views)
    if proposed is None:
        return identity(ids)
    # Any mergeable id may appear in a proposal, so a group naming a card that differs in structure is
    # rejected as a whole rather than quietly trimmed (D1).
    groups, rejected = check_groups(proposed, ids, keys, set(keys))
    if not partition_ok(groups, ids):
        record.journal(ctx.flow, "Merging the review cards failed its own check; each finding is asked on its "
                                 "own card.")
        return identity(ids)
    for ids_rejected in rejected:
        record.journal(ctx.flow, "The matcher grouped %s, but they differ in kind, options, recommendation or "
                                 "files; they are asked separately." % ", ".join(ids_rejected))
    return groups
