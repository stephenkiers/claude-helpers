"""
Per-ticket metrics derived from a flow's events.jsonl and state.json.

Observational only (ADR-0016): this module reads flow records and git history
to report figures. It never changes a flow's outcome, and a failure to measure
must never stop or fail ship or merge.
"""

import json
import re
import statistics
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from scripts.flow3 import gate_open, gitops, human_steps, state
from scripts.flow3.paths import is_test_path
from scripts.flow3.types import CLOSING_EVENT_KINDS, TERMINAL_EVENT_KINDS, not_driver_activity
# Kept importable here: not_driver_activity builds on it, and the engine must share the same predicate.
from scripts.flow3.types import resume_bookkeeping  # noqa: F401


_BRACE_RENAME = re.compile(r'\{([^{}]*) => ([^{}]*)\}')


def numstat_path(path: str) -> str:
    """The new path of a `git diff --numstat` path column.

    A rename shows as `old => new` or `dir/{old => new}/rest`; the new side is returned, with the doubled slash
    an empty side leaves (`a/{ => b}/c`) collapsed. Any other path is returned unchanged.
    """
    if '{' in path and ' => ' in path:
        new = _BRACE_RENAME.sub(lambda m: m.group(2), path)
        return new.replace('//', '/').lstrip('/')
    if ' => ' in path:
        return path.split(' => ', 1)[1]
    return path


def numstat_counts(numstat: str, is_test: Callable[[str], bool] = is_test_path) -> Dict[str, int]:
    """Sum `git diff --numstat` output into test/code added/removed and binary file counts.

    Renamed rows are classified by their new path; binary rows (`-\t-\tpath`) count no lines.
    """
    counts = {
        'code_added': 0,
        'code_removed': 0,
        'test_added': 0,
        'test_removed': 0,
        'binary_files': 0,
    }
    for line in numstat.splitlines():
        parts = line.split('\t')
        if len(parts) != 3:
            continue
        added, removed, path = parts
        if added == '-' or removed == '-':
            counts['binary_files'] += 1
            continue
        try:
            a = int(added)
            r = int(removed)
        except ValueError:
            continue
        if is_test(numstat_path(path)):
            counts['test_added'] += a
            counts['test_removed'] += r
        else:
            counts['code_added'] += a
            counts['code_removed'] += r
    return counts


def changed_lines(repo: Path, base_ref: str, head: str) -> Dict[str, int]:
    """Line counts for base_ref...head. The three dots diff from the merge-base."""
    output = gitops.git(
        ['diff', '--numstat', '--no-color', '--no-renames', '%s...%s' % (base_ref, head)],
        repo,
    )
    return numstat_counts(output, is_test_path)


def record_changed_lines(flow: Any, repo: Path, base_ref: str, head: str, at: str) -> None:
    """Write a 'changed_lines' event for the flow. Never raises."""
    try:
        counts = changed_lines(repo, base_ref, head)
        flow.event('changed_lines', at=at, base=base_ref, head=head, **counts)
    except Exception as exc:
        try:
            flow.event(
                'changed_lines',
                at=at,
                base=base_ref,
                head=head,
                error='%s: %s' % (type(exc).__name__, exc),
            )
        except Exception:
            pass


# Every stop class maps explicitly to the bucket its wait counts in. Machine stops are idle;
# anything that needs a person is 'person'. An unknown class reads as 'person' at runtime.
STOP_BUCKET: Dict[str, str] = {
    'limit': 'idle',
    'merge-contended': 'idle',
    'runner': 'person',
    'environment': 'person',
    'conflict': 'person',
    'check': 'person',
    'implement': 'person',
    'permission': 'person',
    'protected': 'person',
    'base-red': 'person',
    'budget': 'person',
    'merge': 'person',
    'dependency': 'person',
    'config': 'person',
    'human': 'person',
    'held': 'person',
    'not_fit': 'person',  # waits on a human in Needs You
    'split': 'idle',  # the flow ended on purpose; nobody is waited on
}
MACHINE_STOP_CLASSES: Tuple[str, ...] = tuple(c for c, b in STOP_BUCKET.items() if b == 'idle')


def check_timed(event: Mapping[str, Any]) -> bool:
    """True when the event carries numeric duration_secs and queue_wait_secs (bool is not a number)."""
    for key in ('duration_secs', 'queue_wait_secs'):
        value = event.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
    return True


@dataclass(frozen=True)
class FlowTimes:
    active_secs: Optional[float]
    person_wait_secs: Optional[float]
    idle_secs: Optional[float]
    check_secs: Optional[float]
    queue_wait_secs: Optional[float]
    check_unmeasured: int
    finished_ts: Optional[str]
    asleep_secs: Optional[float] = None
    terminal_kind: Optional[str] = None


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _span(start: datetime, end: datetime) -> float:
    return max(0.0, (end - start).total_seconds())


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _union_secs(spans: Sequence[Tuple[datetime, datetime]], start: datetime, end: datetime) -> float:
    """Seconds covered by the union of `spans`, clipped to start..end (overlaps count once)."""
    clipped = sorted((max(s, start), min(e, end)) for s, e in spans if min(e, end) > max(s, start))
    total = 0.0
    cur_s: Optional[datetime] = None
    cur_e: Optional[datetime] = None
    for s, e in clipped:
        if cur_e is None or s > cur_e:
            if cur_s is not None and cur_e is not None:
                total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_s is not None and cur_e is not None:
        total += (cur_e - cur_s).total_seconds()
    return total


def _minus_secs(spans: Sequence[Tuple[datetime, datetime]], cuts: Sequence[Tuple[datetime, datetime]],
                start: datetime, end: datetime) -> float:
    """Seconds of the union of `spans` that the union of `cuts` does not cover, clipped to start..end.
    |A minus B| = |A or B| - |B|, so the union logic above serves both sets."""
    return _union_secs(list(spans) + list(cuts), start, end) - _union_secs(cuts, start, end)


def flow_times(events: Sequence[Mapping[str, Any]]) -> FlowTimes:
    """Split one flow's wall time into active, person-wait and idle seconds, plus check and queue time.

    Walks the events in file order and stops at the first event whose kind is in TERMINAL_EVENT_KINDS (finish,
    merged_elsewhere, superseded), and ignores everything after it. Active is all
    running time (it includes check and queue time); person and idle intervals never count as active.
    """
    buckets: Dict[str, float] = {'running': 0.0, 'person': 0.0, 'idle': 0.0}
    saw_transition = False
    mode: Optional[str] = None
    since: Optional[datetime] = None
    last_real_ts: Optional[datetime] = None
    before_start_ts: Optional[datetime] = None
    limit_spans: List[Tuple[datetime, datetime]] = []
    call_spans: List[Tuple[datetime, datetime]] = []
    finished_ts: Optional[str] = None
    terminal_kind: Optional[str] = None
    slept_spans: List[Tuple[datetime, datetime]] = []
    check_sum = 0.0
    queue_sum = 0.0
    saw_check = False
    saw_queue = False
    unmeasured = 0

    def close(name: str, start: datetime, end: datetime) -> None:
        """Add start..end to bucket `name`. Running time covered by a rate-limit wait goes to idle instead, except
        where another call of the flow was running at the same time: that time is still working, so it stays active.
        A retry sleep therefore counts as idle only while no other call of the flow was running."""
        total = _span(start, end)
        if name != 'running':
            buckets[name] += total
            return
        held = _minus_secs(limit_spans, call_spans, start, end)
        buckets['running'] += total - held
        buckets['idle'] += held
        limit_spans.clear()
        call_spans.clear()

    for ev in events:
        dt = _parse_ts(ev.get('ts'))
        if dt is None:
            continue
        kind = ev.get('kind')
        # Sleep between events (during a check, say), stamped by the writer; counted like a call's.
        slept_before = _number(ev.get('slept_before_ms'))
        if mode == 'running' and slept_before is not None and slept_before > 0:
            slept_spans.append((dt - timedelta(milliseconds=slept_before), dt))
        bookkeeping = not_driver_activity(ev)

        if kind == 'driver_start':
            # The last real event before the first pin since the last real event: a refused or repeated resume
            # does not move the gap start.
            if before_start_ts is None:
                before_start_ts = last_real_ts

        elif kind == 'transition':
            saw_transition = True
            if ev.get('status') == 'running':
                if mode is not None and since is not None:
                    close(mode, since, dt)
                mode = 'running'
                since = dt
                limit_spans.clear()
                call_spans.clear()

        elif kind in ('park', 'merge_gate'):
            if mode in (None, 'running'):
                if mode is not None and since is not None:
                    close(mode, since, dt)
                mode = 'person'
                since = dt

        elif kind == 'stop':
            if mode != 'person' and mode != 'idle':
                if mode is not None and since is not None:
                    close(mode, since, dt)
                mode = STOP_BUCKET.get(str(ev.get('cls')), 'person')
                since = dt

        elif kind == 'heal':
            # An in-process rate-limit sleep: the wait runs while the flow stays running, so it is split out later.
            wait = _number(ev.get('wait_secs'))
            if mode == 'running' and ev.get('cls') == 'limit' and wait is not None and wait > 0:
                limit_spans.append((dt, dt + timedelta(seconds=wait)))

        elif kind == 'limit_wait':
            # A sleep on the shared back-off before a call starts (runner.run). Same treatment as a heal limit wait.
            secs = _number(ev.get('secs'))
            if mode == 'running' and secs is not None and secs > 0:
                limit_spans.append((dt, dt + timedelta(seconds=secs)))

        elif kind == 'call':
            # The call ran over [ts - duration, ts]. A limit sleep overlapping it is working time, not idle.
            duration = _number(ev.get('duration_ms'))
            if duration is not None and duration >= 0:
                call_spans.append((dt - timedelta(milliseconds=duration), dt))
            # The record says how long the machine slept, not when; it is placed at the call's end so that
            # parallel calls which slept through the same nap overlap and count once.
            slept = _number(ev.get('slept_ms'))
            if mode == 'running' and slept is not None and slept > 0:
                slept_spans.append((dt - timedelta(milliseconds=slept), dt))

        elif kind == 'driver_died':
            if mode == 'running' and since is not None:
                gap_start: Optional[datetime] = None
                if before_start_ts is not None and before_start_ts >= since:
                    gap_start = before_start_ts
                if gap_start is None:
                    last_ts = _parse_ts(ev.get('last_ts'))
                    if last_ts is not None and last_ts >= since:
                        gap_start = last_ts
                if gap_start is None:
                    gap_start = since
                close('running', since, gap_start)
                buckets['idle'] += _span(gap_start, dt)
                since = dt

        elif kind in TERMINAL_EVENT_KINDS:
            if mode is not None and since is not None:
                if (kind in CLOSING_EVENT_KINDS and mode == 'running' and ev.get('previous_status') == 'running'
                        and last_real_ts is not None and last_real_ts >= since):
                    # A dead driver's flow closed by hand or superseded: the gap after its last real event is idle, not active.
                    close('running', since, last_real_ts)
                    buckets['idle'] += _span(last_real_ts, dt)
                else:
                    close(mode, since, dt)
            mode = None
            since = None
            finished_ts = ev.get('ts')
            terminal_kind = kind
            break

        elif kind == 'check':
            if ev.get('reused') is not True:
                if check_timed(ev):
                    check_sum += float(ev['duration_secs'])
                    queue_sum += float(ev['queue_wait_secs'])
                    saw_check = True
                    saw_queue = True
                else:
                    unmeasured += 1

        elif kind == 'merge_line_wait':
            secs = _number(ev.get('secs'))
            if secs is not None:
                queue_sum += secs
                saw_queue = True

        if not bookkeeping:
            last_real_ts = dt
            before_start_ts = None

    if not saw_transition:
        active = person = idle = None
        asleep_total = None
    else:
        asleep = 0.0
        if slept_spans:
            first, last = min(s for s, _ in slept_spans), max(end for _, end in slept_spans)
            asleep = min(_union_secs(slept_spans, first, last), buckets['running'])
        active = buckets['running'] - asleep
        person = buckets['person']
        idle = buckets['idle'] + asleep
        asleep_total = asleep

    return FlowTimes(
        active_secs=active,
        person_wait_secs=person,
        idle_secs=idle,
        check_secs=check_sum if saw_check else None,
        queue_wait_secs=queue_sum if saw_queue else None,
        check_unmeasured=unmeasured,
        finished_ts=finished_ts,
        asleep_secs=asleep_total,
        terminal_kind=terminal_kind,
    )


@dataclass(frozen=True)
class Spend:
    cost_usd: float
    plan_cost_usd: float
    unpriced_calls: int
    calls: int
    # Calls in the review stage after a `review_round` event with round >= 1 (#1117).
    followup_review_cost_usd: float = 0.0


def _cost(ev: Mapping[str, Any]) -> float:
    try:
        return float(ev.get('cost_usd') or 0.0)
    except (TypeError, ValueError):
        return 0.0


def flow_spend(events: Sequence[Mapping[str, Any]]) -> Spend:
    """Total call cost, the part spent inside plan stages, the part spent in review rounds after round 0,
    and how many calls were unpriced."""
    plan_cost = 0.0
    followup = 0.0
    unpriced = 0
    calls = 0
    open_stage: Optional[str] = None
    review_round = 0

    for ev in events:
        kind = ev.get('kind')
        if kind == 'stage_start':
            open_stage = ev.get('stage')
        elif kind == 'stage_end':
            if open_stage is not None and ev.get('stage') == open_stage:
                open_stage = None
        elif kind == 'review_round':
            rnd = ev.get('round')
            review_round = rnd if isinstance(rnd, int) and not isinstance(rnd, bool) else 0
        elif kind == 'call':
            calls += 1
            if isinstance(open_stage, str) and open_stage.startswith('plan'):
                plan_cost += _cost(ev)
            if open_stage == 'review' and review_round >= 1:
                followup += _cost(ev)
            if ev.get('parsed') is False or ev.get('timed_out') is True:
                unpriced += 1

    return Spend(
        cost_usd=state.cost_of([dict(ev) for ev in events]),
        plan_cost_usd=plan_cost,
        unpriced_calls=unpriced,
        calls=calls,
        followup_review_cost_usd=followup,
    )


# -- per-ticket rows -------------------------------------------------------------------------

ABANDONED = '_abandoned'
LINE_KEYS = ('code_added', 'code_removed', 'test_added', 'test_removed', 'binary_files')


@dataclass(frozen=True)
class TicketRow:
    repo: str
    issue: int
    title: str
    finished: Optional[str]
    attempts: int
    lines: Optional[Dict[str, int]]
    lines_at: Optional[str]
    review_lines: Optional[int]
    light: Optional[bool]
    cost_usd: Optional[float]
    plan_cost_usd: Optional[float]
    unpriced_calls: int
    active_secs: Optional[float]
    person_wait_secs: Optional[float]
    idle_secs: Optional[float]
    check_secs: Optional[float]
    queue_wait_secs: Optional[float]
    check_unmeasured: int
    merged_elsewhere: bool
    code_head: Optional[str]
    unreadable: Optional[str]
    # Review rounds after round 0 (#1117, owner's Q2): their cost, the findings they kept and how many were
    # high or critical, and how many found defects were still open at the merge gate.
    followup_review_cost_usd: Optional[float] = None
    followup_findings: Optional[int] = None
    followup_majors: Optional[int] = None
    regressions_at_gate: Optional[int] = None
    asleep_secs: Optional[float] = None
    superseded: bool = False
    # A steps-only finish: no build and no pull request. It is a finished ticket, not a failed or unbuilt run, and
    # its build figures are left out of the medians.
    steps_only: bool = False


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _dig(doc: Any, *keys: str) -> Any:
    cur = doc
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _round0_size(doc: Any) -> Optional[Dict[str, Any]]:
    rounds = _dig(doc, 'data', 'review', 'rounds')
    if not isinstance(rounds, list) or not rounds or not isinstance(rounds[0], dict):
        return None
    size = rounds[0].get('size')
    return size if isinstance(size, dict) else None


def _followup_counts(doc: Any) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """(findings, majors, at gate) of the review rounds after round 0; None each when the flow had none.
    At gate is what the merge gate lists as open, by its own rules (gate_open, #1117 F33): later-round *doing it*
    findings no fix round fixed and no later round carried, plus every regression a fix check found that no fix
    round fixed."""
    rounds = _dig(doc, 'data', 'review', 'rounds')
    review = [r for r in rounds or [] if isinstance(r, dict)]
    later = [r for r in review if _is_int(r.get('round')) and r['round'] >= 1]
    fixes = [r for r in _dig(doc, 'data', 'fix', 'rounds') or [] if isinstance(r, dict)]
    regressions = len(gate_open.open_regressions(fixes))
    if not later:
        return None, None, (regressions or None)
    shut = gate_open.fixed_ids(fixes) | gate_open.carried_ids(review)
    live = [f for r in later for f in r.get('findings') or [] if isinstance(f, dict) and f.get('status') != 'refuted']
    majors = [f for f in live if f.get('severity') in ('critical', 'high')]
    open_ = [f for f in live if f.get('bucket') == 'doing_it' and str(f.get('id')) not in shut]
    return len(live), len(majors), len(open_) + regressions


def _counts_of(event: Mapping[str, Any]) -> Optional[Dict[str, int]]:
    if not all(_is_int(event.get(k)) for k in LINE_KEYS):
        return None
    return {k: int(event[k]) for k in LINE_KEYS}


def _lines_of(events: Sequence[Mapping[str, Any]], state_doc: Any) -> Tuple[Optional[Dict[str, int]], Optional[str]]:
    """The changed-line counts from the latest successful merge or ship record in file order (a later ship supersedes
    an earlier merge); else (None, 'review0') when a round-0 review size exists; else (None, None)."""
    # The last successful record in file order wins, so a later ship supersedes an earlier merge record.
    best: Optional[Tuple[Dict[str, int], str]] = None
    for ev in events:
        if ev.get('kind') != 'changed_lines' or 'error' in ev or ev.get('at') not in ('merge', 'ship'):
            continue
        counts = _counts_of(ev)
        if counts is not None:
            best = (counts, str(ev.get('at')))
    if best is not None:
        return best
    size = _round0_size(state_doc)
    if size is not None and _is_int(size.get('lines')):
        return None, 'review0'
    return None, None


def _read_events(flow_dir: Path) -> List[Dict[str, Any]]:
    try:
        text = (flow_dir / 'events.jsonl').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue  # a torn line
        if isinstance(ev, dict):
            out.append(ev)
    return out


@dataclass(frozen=True)
class _Flow:
    repo: str
    dir_name: str
    issue: int
    abandoned: bool
    doc: Optional[Dict[str, Any]]
    events: List[Dict[str, Any]]
    error: Optional[str]
    steps_only: bool = False


def _steps_only(flow_dir: Path) -> bool:
    """True when the flow's human-steps record says it finished steps-only. A corrupt record reads as False."""
    try:
        return human_steps.load(state.FlowDir(flow_dir)).steps_only
    except human_steps.StepError:
        return False


def _issue_prefix(name: str) -> int:
    m = re.match(r'(\d+)', name)
    return int(m.group(1)) if m else 0


def _load_flow(repo: str, flow_dir: Path, abandoned: bool) -> _Flow:
    issue = _issue_prefix(flow_dir.name)
    try:
        doc = json.loads((flow_dir / 'state.json').read_text(encoding='utf-8'))
        if not isinstance(doc, dict):
            raise ValueError('state.json is not an object')
    except (OSError, ValueError) as exc:
        return _Flow(repo, flow_dir.name, issue, abandoned, None, [], str(exc) or type(exc).__name__)
    if _is_int(doc.get('issue')):
        issue = int(doc['issue'])
    return _Flow(repo, flow_dir.name, issue, abandoned, doc, _read_events(flow_dir), None,
                 steps_only=_steps_only(flow_dir))


def _flow_dirs(home: Path, repo: Optional[str]) -> List[Tuple[str, Path, bool]]:
    """(repo name, flow directory, abandoned) for every flow directory that holds a state.json."""
    found: List[Tuple[str, Path, bool]] = []
    if not home.is_dir():
        return found
    for rdir in sorted(home.iterdir()):
        if not rdir.is_dir():
            continue
        if rdir.name == ABANDONED:
            for adir in sorted(rdir.iterdir()):
                if not adir.is_dir() or (repo is not None and adir.name != repo):
                    continue
                for fdir in sorted(adir.iterdir()):
                    if fdir.is_dir() and (fdir / 'state.json').exists():
                        found.append((adir.name, fdir, True))
            continue
        if repo is not None and rdir.name != repo:
            continue
        for fdir in sorted(rdir.iterdir()):
            if fdir.is_dir() and (fdir / 'state.json').exists():
                found.append((rdir.name, fdir, False))
    return found


def _sum(values: Sequence[Optional[float]]) -> Optional[float]:
    nums = [v for v in values if v is not None]
    return float(sum(nums)) if nums else None


def _date_of(ts: Optional[str]) -> Optional[str]:
    dt = _parse_ts(ts)
    return dt.date().isoformat() if dt is not None else None


def _finished_row(key: Tuple[str, int], flows: List[_Flow], since: Optional[str]) -> Optional[TicketRow]:
    repo, issue = key
    done = [f for f in flows if not f.abandoned and _dig(f.doc, 'flow', 'status') == 'done']
    if not done:
        return None
    fin = done[-1]
    fin_times = flow_times(fin.events)
    finished = _date_of(fin_times.finished_ts)
    if since is not None and (finished is None or finished < since):
        return None

    counted = [fin] + [f for f in flows if f.abandoned]
    times = [flow_times(f.events) for f in counted]
    spends = [flow_spend(f.events) if f.events else None for f in counted]
    lines, lines_at = _lines_of(fin.events, fin.doc)
    size = _round0_size(fin.doc) or {}
    review_lines = size.get('lines') if _is_int(size.get('lines')) else None
    light = size.get('light') if isinstance(size.get('light'), bool) else None
    code_head = None
    for ev in fin.events:
        if ev.get('kind') == 'driver_start' and isinstance(ev.get('code_head'), str):
            code_head = ev['code_head'][:8] or None
            break
    title = fin.doc.get('title') if fin.doc else None
    title = title if isinstance(title, str) and title else fin.dir_name
    later_found, later_majors, at_gate = _followup_counts(fin.doc)

    return TicketRow(
        repo=repo,
        issue=issue,
        title=title,
        finished=finished,
        attempts=len(flows),
        lines=lines,
        lines_at=lines_at,
        review_lines=review_lines,
        light=light,
        cost_usd=_sum([s.cost_usd if s else None for s in spends]),
        plan_cost_usd=_sum([s.plan_cost_usd if s else None for s in spends]),
        unpriced_calls=sum(s.unpriced_calls for s in spends if s),
        active_secs=_sum([t.active_secs for t in times]),
        person_wait_secs=_sum([t.person_wait_secs for t in times]),
        idle_secs=_sum([t.idle_secs for t in times]),
        check_secs=_sum([t.check_secs for t in times]),
        queue_wait_secs=_sum([t.queue_wait_secs for t in times]),
        check_unmeasured=sum(t.check_unmeasured for t in times),
        merged_elsewhere=fin_times.terminal_kind == 'merged_elsewhere',
        superseded=fin_times.terminal_kind == 'superseded',
        code_head=code_head,
        unreadable=None,
        followup_review_cost_usd=_sum([s.followup_review_cost_usd if s else None for s in spends]),
        followup_findings=later_found,
        followup_majors=later_majors,
        regressions_at_gate=at_gate,
        asleep_secs=_sum([t.asleep_secs for t in times]),
        steps_only=fin.steps_only,
    )


def ticket_rows(home: Path, repo: Optional[str] = None, since: Optional[str] = None) -> List[TicketRow]:
    """One row per finished ticket (a group of flows with one live flow at status done), plus one
    UNREADABLE row per flow whose state.json cannot be read. Abandoned attempts add to their ticket.

    `since`, when given, must be a zero-padded YYYY-MM-DD string: finish dates (UTC) are compared to it as text.
    The CLI normalises the user's value before calling this."""
    groups: Dict[Tuple[str, int], List[_Flow]] = {}
    broken: List[_Flow] = []
    for repo_name, flow_dir, abandoned in _flow_dirs(Path(home), repo):
        flow = _load_flow(repo_name, flow_dir, abandoned)
        if flow.error is not None:
            broken.append(flow)
        else:
            groups.setdefault((repo_name, flow.issue), []).append(flow)

    rows: List[TicketRow] = []
    for key in sorted(groups):
        row = _finished_row(key, groups[key], since)
        if row is not None:
            rows.append(row)
    for flow in broken:
        rows.append(TicketRow(
            repo=flow.repo, issue=flow.issue, title=flow.dir_name, finished=None, attempts=1,
            lines=None, lines_at=None, review_lines=None, light=None, cost_usd=None, plan_cost_usd=None,
            unpriced_calls=0, active_secs=None, person_wait_secs=None, idle_secs=None, check_secs=None,
            queue_wait_secs=None, check_unmeasured=0, merged_elsewhere=False, superseded=False, code_head=None,
            unreadable=flow.error,
        ))
    return rows


_HEADERS = ('repo#issue', 'finished', 'lines(code +a/-r, test +a/-r)', 'spend$', 'plan$', 'later_review$',
            'later(found/major/at_gate)', 'active_h', 'you_h', 'idle_h', 'asleep_min', 'check_min', 'queue_min', 'tries', 'light',
            'r0', 'flow3', 'title')


def _total_lines(row: TicketRow) -> int:
    lines = row.lines or {}
    return sum(int(lines.get(k, 0)) for k in ('code_added', 'code_removed', 'test_added', 'test_removed'))


def _order_key(sort: str) -> Callable[[TicketRow], Tuple[Any, ...]]:
    if sort == 'date':
        return lambda r: (r.finished is None, r.finished or '', r.repo, r.issue)

    def size_key(r: TicketRow) -> Tuple[Any, ...]:
        value: Optional[int] = _total_lines(r) if r.lines is not None else r.review_lines
        return (value is None, -(value or 0), r.repo, r.issue)
    return size_key


def _hours(secs: Optional[float]) -> str:
    return '-' if secs is None else '%.1f' % (secs / 3600.0)


def _minutes(secs: Optional[float]) -> str:
    return '-' if secs is None else '%.1f' % (secs / 60.0)


def _lines_cell(row: TicketRow) -> str:
    if row.lines is not None:
        c = row.lines
        cell = 'code +%d/-%d, test +%d/-%d' % (c['code_added'], c['code_removed'], c['test_added'], c['test_removed'])
        return cell + (' @ship' if row.lines_at == 'ship' else '')
    if row.lines_at == 'review0' and row.review_lines is not None:
        return 'r0:%d' % row.review_lines
    return '-'


def _printable(text: str) -> str:
    """Text with every non-printable character (an ESC, a CR, a newline) replaced by a space, so it cannot
    recolour or break the table. Titles come from state.json, which anyone who can write an issue can change."""
    return ''.join(c if c.isprintable() else ' ' for c in text)


def _later_cell(row: TicketRow) -> str:
    if row.followup_findings is None and row.regressions_at_gate is None:
        return '-'

    def part(v: Optional[int]) -> str:
        return '-' if v is None else str(v)
    return '%s/%s/%s' % (part(row.followup_findings), part(row.followup_majors), part(row.regressions_at_gate))


def _cells(row: TicketRow) -> List[str]:
    ref = '%s#%d' % (row.repo, row.issue)
    if row.unreadable is not None:
        return [ref] + ['-'] * (len(_HEADERS) - 2) + ['UNREADABLE: %s' % _printable(row.unreadable)]
    spend = '-' if row.cost_usd is None else '%.2f' % row.cost_usd
    if row.cost_usd is not None and row.unpriced_calls > 0:
        spend += '+%d' % row.unpriced_calls
    check = _minutes(row.check_secs)
    if row.check_unmeasured > 0:
        check += ' (%d untimed)' % row.check_unmeasured
    suffix = ' (superseded)' if row.superseded else (' (elsewhere)' if row.merged_elsewhere else '')
    title = _printable(row.title)[:40] + suffix
    light = '-' if row.light is None else ('yes' if row.light else 'no')
    return [
        ref,
        row.finished or '-',
        _lines_cell(row),
        spend,
        '-' if row.plan_cost_usd is None else '%.2f' % row.plan_cost_usd,
        '-' if row.followup_review_cost_usd is None else '%.2f' % row.followup_review_cost_usd,
        _later_cell(row),
        _hours(row.active_secs),
        _hours(row.person_wait_secs),
        _hours(row.idle_secs),
        _minutes(row.asleep_secs),
        check,
        _minutes(row.queue_wait_secs),
        str(row.attempts),
        light,
        '-' if row.review_lines is None else str(row.review_lines),
        row.code_head or '-',
        title,
    ]


def _median_text(values: Sequence[Optional[float]], scale: float, fmt: str) -> str:
    nums = [v / scale for v in values if v is not None]
    return '-' if not nums else fmt % statistics.median(nums)


def _group_median_line(label: str, group: Sequence[TicketRow]) -> str:
    """One median line for a light / non-light group; unknown values are skipped, n= is the group's row count."""
    return '%s medians (n=%d): spend$ %s  plan$ %s  active_h %s  lines %s' % (
        label,
        len(group),
        _median_text([r.cost_usd for r in group], 1, '%.2f'),
        _median_text([r.plan_cost_usd for r in group], 1, '%.2f'),
        _median_text([r.active_secs for r in group], 3600, '%.1f'),
        _median_text([float(_total_lines(r)) if r.lines is not None else None for r in group], 1, '%.0f'),
    )


def render(rows: List[TicketRow], sort: str = 'lines') -> str:
    if not rows:
        return 'No finished flows found.\n'
    ok = sorted((r for r in rows if r.unreadable is None), key=_order_key(sort))
    bad = [r for r in rows if r.unreadable is not None]
    # A steps-only finish has no build, so it stays in the table but not in the build medians.
    built = [r for r in ok if not r.steps_only]
    table = [list(_HEADERS)] + [_cells(r) for r in ok + bad]
    last = len(_HEADERS) - 1
    widths = [max(len(row[i]) for row in table) for i in range(last)]
    out = []
    for row in table:
        parts = [row[i].ljust(widths[i]) for i in range(last)] + [row[last]]
        out.append('  '.join(parts).rstrip())
    measured = [r for r in built if not r.superseded]
    left_out = sum(1 for r in ok if r.superseded)
    overall = 'medians: spend$ %s  plan$ %s  active_h %s  you_h %s  idle_h %s  check_min %s  queue_min %s' % (
        _median_text([r.cost_usd for r in measured], 1, '%.2f'),
        _median_text([r.plan_cost_usd for r in measured], 1, '%.2f'),
        _median_text([r.active_secs for r in measured], 3600, '%.1f'),
        _median_text([r.person_wait_secs for r in measured], 3600, '%.1f'),
        _median_text([r.idle_secs for r in measured], 3600, '%.1f'),
        _median_text([r.check_secs for r in measured], 60, '%.1f'),
        _median_text([r.queue_wait_secs for r in measured], 60, '%.1f'),
    )
    if left_out > 0:
        overall += '  (%d superseded left out)' % left_out
    out.append(overall)
    out.append(_group_median_line('light', [r for r in measured if r.light is True]))
    out.append(_group_median_line('non-light', [r for r in measured if r.light is False]))
    out.append('%d finished ticket(s)' % len(ok))
    return '\n'.join(out) + '\n'


def rows_json(rows: List[TicketRow]) -> List[Dict[str, Any]]:
    return [asdict(r) for r in rows]
