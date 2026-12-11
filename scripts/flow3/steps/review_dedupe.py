"""
Merging duplicate review findings (#1053, PLAN.md 7.5): one round's findings that name the same file and the same
defect collapse into one before the verifier, so a defect three reviewers raise is ruled on once.

Groups come first from a strict text rule: every member must match every other member. Contrarian Carl may then
propose groups, and they can only join rule groups. Code checks every joined group (same non-empty file, nearby
lines, critical or security members only as exact duplicates), and on any failure drops all of Carl's joins so
only the text rule merges. The verifier rules on each absorbed report, and a merged finding is refuted only when
every one of those reports is refuted.
"""

from typing import Any, Collection, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from scripts.flow3 import followup_match
from scripts.flow3.steps import review_merge

Doc = Dict[str, Any]

LINE_WINDOW = 10
MIN_FIX_WORDS = 6
_SEV = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
_OWNED = ('merged', 'merged_from', 'merged_lenses', 'merged_by')
SUFFIX = 'also reported as '


def protected(f: Mapping[str, Any]) -> bool:
    return not review_merge.mergeable(dict(f))


def _words(text: Any) -> FrozenSet[str]:
    return frozenset(followup_match.normal_title(str(text or '')).split())


def _squash(text: Any) -> str:
    return ' '.join(str(text or '').split())


def _file(f: Mapping[str, Any]) -> str:
    return followup_match.normal_file(str(f.get('file') or ''))


def _line(f: Mapping[str, Any]) -> Optional[int]:
    raw: Any = f.get('line')
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _lines_ok(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    la, lb = _line(a), _line(b)
    if la is None or lb is None:
        return True
    return abs(la - lb) <= LINE_WINDOW


def exact_duplicate(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    fa = _file(a)
    if not fa or fa != _file(b):
        return False
    if _squash(a.get('title')) != _squash(b.get('title')):
        return False
    if _squash(a.get('detail')) != _squash(b.get('detail')):
        return False
    if _squash(a.get('suggestion')) != _squash(b.get('suggestion')):
        return False
    la, lb = _line(a), _line(b)
    return la is None or lb is None or la == lb


def same_defect(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    fa = _file(a)
    if not fa or fa != _file(b) or not _lines_ok(a, b):
        return False
    if protected(a) or protected(b):
        return exact_duplicate(a, b)
    if a.get('source') == 'scout' or b.get('source') == 'scout':
        wa, wb = _words(a.get('detail')), _words(b.get('detail'))
    else:
        wa, wb = _words(a.get('title')), _words(b.get('title'))
    if wa and wa == wb:
        return True
    sa, sb = _words(a.get('suggestion')), _words(b.get('suggestion'))
    return len(sa) >= MIN_FIX_WORDS and sa == sb


def parse_groups(raw: object, shown: Collection[str]) -> List[List[str]]:
    """Carl's `duplicates` value as id lists. [] (fail closed) on any malformed input; never raises."""
    try:
        if not isinstance(raw, list):
            return []
        out: List[List[str]] = []
        for item in raw:
            if not isinstance(item, dict):
                return []
            ids = item.get('ids')
            if not isinstance(ids, list):
                return []
            if not all(isinstance(i, str) and i in shown for i in ids):
                return []
            out.append(list(ids))
        return out
    except Exception:  # noqa: BLE001 - malformed input must never raise (fail closed)
        return []


def check_groups(groups: Sequence[Sequence[str]], findings: Sequence[Mapping[str, Any]]) -> bool:
    by_id = {str(f.get('id') or ''): f for f in findings}
    seen: Set[str] = set()
    for g in groups:
        if len(g) < 2:
            return False
        members: List[Mapping[str, Any]] = []
        for i in g:
            if i not in by_id or i in seen:
                return False
            seen.add(i)
            members.append(by_id[i])
        files = {_file(m) for m in members}
        if len(files) != 1 or '' in files:
            return False
        pairs = [(a, b) for k, a in enumerate(members) for b in members[k + 1:]]
        if not all(_lines_ok(a, b) for a, b in pairs):
            return False
        if any(protected(m) for m in members) and not all(exact_duplicate(a, b) for a, b in pairs):
            return False
    return True


def pick_survivor(members: Sequence[Mapping[str, Any]]) -> int:
    for k, m in enumerate(members):
        if 'security' in str(m.get('lens') or '').lower():
            return k
    return min(range(len(members)), key=lambda k: (_SEV.get(str(members[k].get('severity') or ''), 4), k))


def group(findings: Sequence[Mapping[str, Any]],
          proposed: Optional[Sequence[Sequence[str]]] = None) -> List[Tuple[List[str], bool]]:
    """(ids, from_carl) pairs. Text-rule groups first; Carl's checked groups may join them."""
    rule: List[List[int]] = []
    for i, f in enumerate(findings):
        for g in rule:
            if all(same_defect(f, findings[j]) for j in g):
                g.append(i)
                break
        else:
            rule.append([i])

    def ids_of(idx: Sequence[int]) -> List[str]:
        return [str(findings[j].get('id') or '') for j in idx]

    chosen: List[Tuple[List[int], bool]] = [(sorted(g), False) for g in rule]
    if proposed and check_groups(proposed, findings):
        id_to_rule = {str(findings[j].get('id') or ''): r for r, g in enumerate(rule) for j in g}
        parent = list(range(len(rule)))

        def root(x: int) -> int:
            while parent[x] != x:
                x = parent[x]
            return x

        for pg in proposed:
            touched = [id_to_rule[i] for i in pg]
            for r in touched[1:]:
                parent[root(r)] = root(touched[0])
        comps: Dict[int, List[int]] = {}
        for r in range(len(rule)):
            comps.setdefault(root(r), []).append(r)
        joined: List[Tuple[List[int], bool]] = []
        for rs in comps.values():
            idx = sorted(j for r in rs for j in rule[r])
            joined.append((idx, len(rs) >= 2))
        carl_groups = [ids_of(idx) for idx, from_carl in joined if from_carl]
        if check_groups(carl_groups, findings):
            chosen = joined

    chosen.sort(key=lambda t: t[0][0])
    return [(ids_of(idx), from_carl) for idx, from_carl in chosen]


def _also_line(m: Mapping[str, Any]) -> str:
    lens = str(m.get('lens') or '').strip()
    title = str(m.get('title') or '').strip()
    detail = str(m.get('detail') or '').strip()
    fix = str(m.get('suggestion') or '').strip()
    head = 'Also reported as %s' % str(m.get('id') or '')
    if lens:
        head += ' (%s)' % lens
    if title:
        head += ': %s' % title
    if detail:
        head += '. %s' % detail
    if fix:
        head += ' Fix: %s' % fix
    return head


def _merge(members: List[Doc], from_carl: bool) -> Doc:
    s = pick_survivor(members)
    surv = dict(members[s])
    others = [m for k, m in enumerate(members) if k != s]
    lens_surv = str(surv.get('lens') or '')
    merged_lenses: List[str] = []
    for m in others:
        lens = str(m.get('lens') or '')
        if lens and lens != lens_surv and lens not in merged_lenses:
            merged_lenses.append(lens)
    merged_from: List[Doc] = []
    for m in others:
        d: Doc = {'id': str(m.get('id') or '')}
        for k in ('lens', 'severity', 'title', 'file', 'line', 'detail', 'suggestion'):
            v = m.get(k)
            if v is not None and v != '':
                d[k] = v
        merged_from.append(d)
    known = [m for m in members if str(m.get('severity') or '') in _SEV]
    if known:
        surv['severity'] = min(known, key=lambda m: _SEV[str(m.get('severity'))]).get('severity')
    for key in ('line', 'suggestion'):
        if surv.get(key) in (None, ''):
            nxt = next((m.get(key) for m in members if m.get(key) not in (None, '')), None)
            if nxt is not None:
                surv[key] = nxt
    challenges = [str(m.get('challenge')) for m in members if m.get('challenge')]
    if challenges:
        surv['challenge'] = ' | '.join(challenges)
    lines = [_also_line(m) for m in others]
    base = str(surv.get('detail') or '')
    surv['detail'] = '\n'.join(x for x in [base] + lines if x)
    surv['merged'] = [str(m.get('id') or '') for m in others]
    surv['merged_by'] = 'carl' if from_carl else 'rule'
    surv['merged_lenses'] = merged_lenses
    surv['merged_from'] = merged_from
    return surv


def collapse(findings: Sequence[Mapping[str, Any]],
             proposed: Optional[Sequence[Sequence[str]]] = None) -> List[Doc]:
    copies: List[Doc] = []
    for f in findings:
        c = dict(f)
        for k in _OWNED:
            c.pop(k, None)
        copies.append(c)
    index = {str(c.get('id') or ''): i for i, c in enumerate(copies)}
    out: List[Tuple[int, Doc]] = []
    for ids, from_carl in group(copies, proposed):
        idx = [index[i] for i in ids]
        if len(idx) < 2:
            out.append((idx[0], copies[idx[0]]))
            continue
        members = [copies[i] for i in idx]
        survivor = idx[pick_survivor(members)]
        out.append((survivor, _merge(members, from_carl)))
    out.sort(key=lambda t: t[0])
    return [d for _, d in out]


def group_verdict(f: Mapping[str, Any], ruled: Mapping[str, Mapping[str, Any]]) -> Optional[Doc]:
    fid = str(f.get('id') or '')
    merged = [str(x) for x in f.get('merged') or []]
    if not merged:
        r = ruled.get(fid)
        if r is None:
            return None
        out = dict(r)
        out['member_verdicts'] = {fid: str(r.get('verdict') or '')}
        return out
    ids = [fid] + merged
    if not any(i in ruled for i in ids):
        return None
    member_verdicts: Dict[str, str] = {}
    confirmed: List[str] = []
    refuted: List[str] = []
    for i in ids:
        r = ruled.get(i)
        verdict = 'confirmed' if r is None else str(r.get('verdict') or '')
        member_verdicts[i] = verdict
        if verdict == 'refuted':
            refuted.append(i)
        elif verdict == 'confirmed':
            confirmed.append(i)
    evidence = {i: str((ruled.get(i) or {}).get('evidence') or '') for i in ids}
    if len(refuted) == len(ids):
        return {'verdict': 'refuted', 'evidence': '; '.join('%s: %s' % (i, evidence[i]) for i in ids),
                'member_verdicts': member_verdicts}
    if confirmed:
        parts = ['%s: %s' % (i, evidence[i]) if evidence[i] else i for i in confirmed]
        parts += ['%s refuted: %s' % (i, evidence[i]) for i in refuted]
        return {'verdict': 'confirmed', 'evidence': '; '.join(parts), 'member_verdicts': member_verdicts}
    command = next((str((ruled.get(i) or {}).get('command')) for i in ids
                    if (ruled.get(i) or {}).get('command')), '')
    return {'verdict': 'needs_measurement', 'command': command,
            'evidence': '; '.join('%s: %s' % (i, evidence[i]) for i in ids),
            'member_verdicts': member_verdicts}


def finding_view(f: Mapping[str, Any]) -> Doc:
    keys = ('id', 'lens', 'file', 'line', 'severity', 'title', 'detail', 'suggestion', 'challenge',
            'merged_from', 'merged_lenses')
    return {k: f[k] for k in keys if k in f}


def found_view(f: Mapping[str, Any]) -> Doc:
    keys = ('id', 'lens', 'file', 'line', 'severity', 'title', 'detail', 'suggestion', 'status', 'evidence',
            'merged')
    return {k: f[k] for k in keys if k in f}


def lenses_of(f: Mapping[str, Any]) -> List[str]:
    return [str(f.get('lens') or '')] + [str(x) for x in f.get('merged_lenses') or []]


def record_fields(cur: Mapping[str, Any]) -> Doc:
    findings = cur.get('findings') or []
    return {
        'raw_count': int(cur.get('raw_count') or len(findings)),
        'distinct_count': len(findings),
        'carl_merges': [str(f['id']) for f in findings if f.get('merged_by') == 'carl'],
    }


def count_text(rnd: Mapping[str, Any]) -> str:
    raw = rnd.get('raw_count')
    findings = rnd.get('findings') or []
    distinct = len(findings)
    if raw is None or int(raw) <= distinct:
        return ''
    clauses: List[str] = []
    for f in findings:
        if not f.get('merged'):
            continue
        clause = '%s also covers %s' % (f.get('id'), ', '.join(str(x) for x in f['merged']))
        if f.get('merged_by') == 'carl':
            clause += ' (grouped by Carl)'
        clauses.append(clause)
    return '; '.join(['%d reports, %d distinct findings' % (int(raw), distinct)] + clauses)


def label(title: str, merged: Sequence[str]) -> str:
    if not merged:
        return title
    return '%s; also reported as %s' % (title, ', '.join(merged))


def also(merged: Sequence[str]) -> str:
    if not merged:
        return ''
    return '; ' + SUFFIX + ', '.join(merged)
