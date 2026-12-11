"""
Merging duplicate review findings (#1053, PLAN.md 7.5): one round's findings that name the same file and the same
defect collapse into one before the verifier, so a defect three reviewers raise is ruled on once.

Groups come first from a strict text rule: every member must match every other member. Contrarian Carl may then
propose groups, and they can only join rule groups. Code checks every joined group (same non-empty file, nearby
lines, critical or security members only as exact duplicates), and on any failure drops all of Carl's joins so
only the text rule merges. The verifier rules on each absorbed report, and a merged finding is refuted only when
every one of those reports is refuted.

Merging runs in two stages. `collapse` (before verification) keeps the survivor's id, wording, severity and detail as
the reviewer wrote them, and lists each absorbed copy once in `merged_from`, so the verifier judges every report on its
own wording. `finish_merged` (after verification) sets the title, line, suggestion, severity, lens, challenge and
detail from the reports that stood, and appends an 'also reported as' line for each live absorbed copy.
"""

import re
from typing import Any, Collection, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from scripts.flow3 import followup_match
from scripts.flow3.steps import review_merge

Doc = Dict[str, Any]

LINE_WINDOW = 10
MIN_FIX_WORDS = 6
_SEV = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
_OWNED = ('merged', 'merged_from', 'merged_lenses', 'merged_by')
SUFFIX = 'also reported as '
# Separator between per-id challenges on a merged finding. _merge joins with it; finish_merged parses it back, and
# only splits where the next piece starts with a member id, so challenge text may contain it.
_CHALLENGE_SEP = ' | '


def protected(f: Mapping[str, Any]) -> bool:
    return not review_merge.mergeable(dict(f))


def _ids_ok(ids: Sequence[str]) -> bool:
    """True when every id is non-empty and none repeats. Merging keys on id, so collapse and carl_refusal both need it."""
    return all(ids) and len(set(ids)) == len(ids)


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
    """True when both lines are present and within LINE_WINDOW, or both are missing. One missing line is not near."""
    la, lb = _line(a), _line(b)
    if la is None and lb is None:
        return True
    if la is None or lb is None:
        return False
    return abs(la - lb) <= LINE_WINDOW


def exact_duplicate(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """True when two findings name the same file, title, detail and suggestion, and their lines agree or are missing."""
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
    """
    The text rule. Both need the same non-empty file and lines that pass _lines_ok. Protected findings merge only as
    exact duplicates. Otherwise the title words must be the same set (order and repeats are ignored, on purpose), or
    the suggestions must share the same set of at least MIN_FIX_WORDS distinct words. When either side is a scout,
    the detail words are compared instead of the title words.
    """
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
    """
    True when every group has at least two distinct ids of known findings, none in two groups, all in one non-empty
    file, with lines that pass _lines_ok, and protected members only as exact duplicates. False fails the whole set.
    """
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
    """
    The index of the kept member: the first with a security lens, else the highest severity, else the first in
    the list order. Precondition: members is non-empty (min raises ValueError on an empty list).
    """
    for k, m in enumerate(members):
        if 'security' in str(m.get('lens') or '').lower():
            return k
    return min(range(len(members)), key=lambda k: (_SEV.get(str(members[k].get('severity') or ''), 4), k))


def _rule_groups(findings: Sequence[Mapping[str, Any]]) -> List[List[int]]:
    """The text-rule groups, as finding indexes: each finding joins the first group whose members all match it."""
    rule: List[List[int]] = []
    for i, f in enumerate(findings):
        for g in rule:
            if all(same_defect(f, findings[j]) for j in g):
                g.append(i)
                break
        else:
            rule.append([i])
    return rule


def _carl_join(rule: List[List[int]], proposed: Optional[Sequence[Sequence[str]]],
               findings: Sequence[Mapping[str, Any]]) -> Optional[List[Tuple[List[int], bool]]]:
    """
    The joined groups that Carl's proposal makes over the rule groups, as (finding indexes, from_carl), or None when
    the proposal or the joined groups fail the check. None means every one of Carl's joins is dropped.
    """
    if not proposed or not check_groups(proposed, findings):
        return None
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
    carl_groups = [[str(findings[j].get('id') or '') for j in idx] for idx, from_carl in joined if from_carl]
    if not check_groups(carl_groups, findings):
        return None
    return joined


def carl_refusal(raw: object, findings: Sequence[Mapping[str, Any]]) -> str:
    """
    Why Carl's proposal would be refused, for the journal: '' when he proposed nothing or his joins are applied,
    'ids not unique' when an id is empty or repeated (collapse then merges nothing), 'malformed' when parse_groups
    gives nothing for a non-empty value, 'failed the check' when a check fails. It delegates to _carl_join, the single
    decision group() also uses.
    """
    if not raw:
        return ''
    ids = [str(f.get('id') or '') for f in findings]
    if not _ids_ok(ids):
        return 'ids not unique'
    groups = parse_groups(raw, ids)
    if not groups:
        return 'malformed'
    if _carl_join(_rule_groups(findings), groups, findings) is None:
        return 'failed the check'
    return ''


def group(findings: Sequence[Mapping[str, Any]],
          proposed: Optional[Sequence[Sequence[str]]] = None) -> List[Tuple[List[str], bool]]:
    """
    (ids, from_carl) pairs. Text-rule groups first; Carl's checked groups may join them. Any failed check drops all
    of Carl's joins (the text rule still merges) and nothing is raised; the caller sees only the groups returned.
    """
    rule = _rule_groups(findings)

    def ids_of(idx: Sequence[int]) -> List[str]:
        return [str(findings[j].get('id') or '') for j in idx]

    chosen: List[Tuple[List[int], bool]] = [(sorted(g), False) for g in rule]
    joined = _carl_join(rule, proposed, findings)
    if joined is not None:
        chosen = joined

    chosen.sort(key=lambda t: t[0][0])
    return [(ids_of(idx), from_carl) for idx, from_carl in chosen]


def _also_line(m: Mapping[str, Any]) -> str:
    lens = str(m.get('lens') or '').strip()
    title = str(m.get('title') or '').strip()
    detail = str(m.get('detail') or '').strip()
    fix = str(m.get('suggestion') or '').strip()
    head = SUFFIX[0].upper() + SUFFIX[1:] + str(m.get('id') or '')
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
    """
    Stage 1, before verification. The survivor keeps its own id, title, line, suggestion and lens as the reviewer wrote
    them. Its severity is the group maximum, and its detail gets one 'also reported as' line per absorbed copy. Each
    absorbed copy is listed in merged_from, once each. Each member's challenge is prefixed with its id, so Carl's doubt
    stays attached to the report it disputed. finish_merged rebuilds severity, detail and the rest from the live reports
    after verification.
    """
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
    challenges = ['%s: %s' % (str(m.get('id') or ''), str(m.get('challenge'))) for m in members if m.get('challenge')]
    if challenges:
        surv['challenge'] = _CHALLENGE_SEP.join(challenges)
    sevs = [str(m.get('severity') or '') for m in members if str(m.get('severity') or '') in _SEV]
    if sevs:
        surv['severity'] = min(sevs, key=lambda s: _SEV[s])
    own_detail = str(surv.get('detail') or '')
    surv['detail'] = '\n'.join(x for x in [own_detail] + [_also_line(d) for d in merged_from] if x)
    surv['merged'] = [str(m.get('id') or '') for m in others]
    surv['merged_by'] = 'carl' if from_carl else 'rule'
    surv['merged_lenses'] = merged_lenses
    surv['merged_from'] = merged_from
    return surv


def collapse(findings: Sequence[Mapping[str, Any]],
             proposed: Optional[Sequence[Sequence[str]]] = None) -> List[Doc]:
    """
    One finding per distinct defect, before verification (stage 1; see _merge).

    Returns: one dict per distinct defect, in list order. When an id is empty or repeated the ids cannot key the merge,
    so nothing merges: every copy is returned unmerged (no 'merged' key), with its ids unchanged, and nothing is raised.
    The caller is not told by the return value; carl_refusal reports it for Carl's proposal.
    """
    copies: List[Doc] = []
    for f in findings:
        c = dict(f)
        for k in _OWNED:
            c.pop(k, None)
        copies.append(c)
    ids = [str(c.get('id') or '') for c in copies]
    if not _ids_ok(ids):
        return copies
    index = {i: k for k, i in enumerate(ids)}
    out: List[Tuple[int, Doc]] = []
    for gids, from_carl in group(copies, proposed):
        idx = [index[i] for i in gids]
        if len(idx) < 2:
            out.append((idx[0], copies[idx[0]]))
            continue
        members = [copies[i] for i in idx]
        survivor = idx[pick_survivor(members)]
        out.append((survivor, _merge(members, from_carl)))
    out.sort(key=lambda t: t[0])
    return [d for _, d in out]


def finish_merged(f: Doc) -> None:
    """
    Stage 2, after verification: rebuild a merged finding from the reports that stood, in place. Live members are the
    ids whose member_verdicts entry is neither 'refuted' nor 'unruled'; when there are none, every member is live. A
    finding with no member_verdicts (not verified) has every member live. Severity becomes the highest among the live
    reports: the kept report's own severity when it is live, and each live absorbed copy. When the kept id is not live,
    its title, lens, line, suggestion and detail come from one copy, the first live absorbed copy: confirmed first, then
    needs_measurement, then any live one. The line and suggestion are cleared when that copy has none. Missing line and
    suggestion are backfilled from live members only. The lens is that copy's lens, and merged_lenses keeps every other
    reporter's lens, excluding the lens the finding now carries. The challenge keeps only the disputes of live ids, and
    this applies whether or not the kept id is live. 'Also reported as' lines are appended for the live absorbed copies,
    except the copy the finding was rebuilt from. merged, merged_by, merged_from and the kept id are left as they are.
    When the copy to rebuild from is missing, the text fields are left unchanged. Does nothing when nothing was absorbed.
    """
    merged = [str(x) for x in f.get('merged') or []]
    if not merged:
        return
    fid = str(f.get('id') or '')
    mv: Mapping[str, Any] = f.get('member_verdicts') or {}
    entries: Dict[str, Doc] = {str(e.get('id') or ''): e for e in f.get('merged_from') or []}
    ids = [fid] + merged
    live = [i for i in ids if mv.get(i) not in ('refuted', 'unruled')] or ids
    rebased = fid not in live
    pick = ''
    src: Doc = {}
    if rebased:
        pick = next((i for i in merged if i in live and mv.get(i) == 'confirmed'), '') or next(
            (i for i in merged if i in live and mv.get(i) == 'needs_measurement'), '') or next(
            (i for i in merged if i in live), '')
    rebuild = rebased and pick in entries
    if rebuild:
        src = entries[pick]
        orig_lenses = [str(f.get('lens') or '')] + [str(entries[i].get('lens') or '') for i in merged if i in entries]
        f['title'] = str(src.get('title') or f.get('title') or '')
        f['lens'] = str(src.get('lens') or '')
        kept_lenses: List[str] = []
        for x in orig_lenses:
            if x and x != f['lens'] and x not in kept_lenses:
                kept_lenses.append(x)
        f['merged_lenses'] = kept_lenses
        for key in ('line', 'suggestion'):
            if src.get(key) not in (None, ''):
                f[key] = src[key]
            else:
                f.pop(key, None)
    if any(i not in live for i in ids):
        # Split only before a piece that starts with a member id and ': ', so a challenge may contain the separator.
        pieces = re.split(re.escape(_CHALLENGE_SEP) + r'(?=(?:%s): )' % '|'.join(re.escape(i) for i in ids),
                          str(f.get('challenge') or ''))
        kept_parts = [p for p in pieces if p.split(': ', 1)[0] in live]
        if kept_parts:
            f['challenge'] = _CHALLENGE_SEP.join(kept_parts)
        else:
            f.pop('challenge', None)
    pool: List[Doc] = ([] if rebased else [f]) + [entries[i] for i in merged if i in live and i in entries]
    for key in ('line', 'suggestion'):
        if f.get(key) in (None, ''):
            nxt = next((m.get(key) for m in pool if m.get(key) not in (None, '')), None)
            if nxt is not None:
                f[key] = nxt
    sevs = [str(m.get('severity') or '') for m in pool if str(m.get('severity') or '') in _SEV]
    if sevs:
        f['severity'] = min(sevs, key=lambda s: _SEV[s])
    if rebuild or not rebased:
        own = str(f.get('detail') or '')
        # Stage 1 already appended an 'also reported as' line per absorbed copy; drop those exact lines before rebuilding.
        stage1 = {_also_line(entries[i]) for i in merged if i in entries}
        own_base = '\n'.join(x for x in own.split('\n') if x not in stage1)
        base = str(src.get('detail') or '') if rebuild else own_base
        also = [entries[i] for i in merged if i in live and i in entries and not (rebuild and i == pick)]
        f['detail'] = '\n'.join(x for x in [base] + [_also_line(m) for m in also] if x)


def group_verdict(f: Mapping[str, Any], ruled: Mapping[str, Mapping[str, Any]]) -> Optional[Doc]:
    """
    The verdict for a finding and its merged copies, or None when no id in the group gave a usable verdict (the caller
    then counts the finding confirmed). An id the verifier did not rule on, or gave a verdict other than confirmed,
    refuted or needs_measurement, is 'unruled' and is left out of the decision: silence never confirms a finding the
    verifier refuted. Refuted when every decided id is refuted; otherwise confirmed when any decided id is confirmed;
    otherwise needs_measurement, whose command comes only from an id that needs measurement. None when nothing is
    decided.
    """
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
    for i in ids:
        r = ruled.get(i)
        verdict = '' if r is None else str(r.get('verdict') or '')
        member_verdicts[i] = verdict if verdict in ('confirmed', 'refuted', 'needs_measurement') else 'unruled'
    decided = [i for i in ids if member_verdicts[i] != 'unruled']
    if not decided:
        return None
    evidence = {i: str((ruled.get(i) or {}).get('evidence') or '') for i in ids}

    def part(i: str) -> str:
        if member_verdicts[i] == 'unruled':
            return '%s: not ruled on; left out of the decision' % i
        return '%s: %s' % (i, evidence[i]) if evidence[i] else i

    if all(member_verdicts[i] == 'refuted' for i in decided):
        return {'verdict': 'refuted', 'evidence': '; '.join(part(i) for i in ids),
                'member_verdicts': member_verdicts}
    if any(member_verdicts[i] == 'confirmed' for i in decided):
        return {'verdict': 'confirmed', 'evidence': '; '.join(part(i) for i in ids),
                'member_verdicts': member_verdicts}
    command = next((str(ruled[i].get('command')) for i in ids
                    if member_verdicts[i] == 'needs_measurement' and ruled[i].get('command')), '')
    return {'verdict': 'needs_measurement', 'command': command,
            'evidence': '; '.join(part(i) for i in ids),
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
