"""
Per-ticket metrics derived from a flow's events.jsonl and state.json.

Observational only (ADR-0016): this module reads flow records and git history
to report figures. It never changes a flow's outcome, and a failure to measure
must never stop or fail ship or merge.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple

from scripts.flow3 import gitops, state
from scripts.flow3.types import STOP_CLASSES
from scripts.testctl.inventory import is_test_file


def numstat_counts(numstat: str, is_test: Callable[[str], bool] = is_test_file) -> Dict[str, int]:
    """Sum `git diff --numstat` output into test/code added/removed and binary file counts."""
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
        if is_test(path):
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
    return numstat_counts(output)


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


def flow_times(events: Sequence[Mapping[str, Any]]) -> FlowTimes:
    """Split one flow's wall time into active, person-wait and idle seconds, plus check and queue time.

    Walks the events in file order and stops at the first finish or merged_elsewhere. Active is all
    running time (it includes check and queue time); person and idle intervals never count as active.
    """
    buckets: Dict[str, float] = {'running': 0.0, 'person': 0.0, 'idle': 0.0}
    saw_transition = False
    mode: Optional[str] = None
    since: Optional[datetime] = None
    prev_ts: Optional[datetime] = None
    before_start_ts: Optional[datetime] = None
    finished_ts: Optional[str] = None
    check_sum = 0.0
    queue_sum = 0.0
    saw_check = False
    saw_queue = False
    unmeasured = 0

    for ev in events:
        dt = _parse_ts(ev.get('ts'))
        if dt is None:
            continue
        kind = ev.get('kind')

        if kind == 'driver_start':
            before_start_ts = prev_ts

        elif kind == 'transition':
            saw_transition = True
            if ev.get('status') == 'running':
                if mode is not None and since is not None:
                    buckets[mode] += _span(since, dt)
                mode = 'running'
                since = dt

        elif kind in ('park', 'merge_gate'):
            if mode in (None, 'running'):
                if mode is not None and since is not None:
                    buckets[mode] += _span(since, dt)
                mode = 'person'
                since = dt

        elif kind == 'stop':
            if mode != 'person' and mode != 'idle':
                if mode is not None and since is not None:
                    buckets[mode] += _span(since, dt)
                mode = STOP_BUCKET.get(ev.get('cls'), 'person')
                since = dt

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
                buckets['running'] += _span(since, gap_start)
                buckets['idle'] += _span(gap_start, dt)
                since = dt

        elif kind in ('finish', 'merged_elsewhere'):
            if mode is not None and since is not None:
                buckets[mode] += _span(since, dt)
            mode = None
            since = None
            finished_ts = ev.get('ts')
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

        prev_ts = dt

    if not saw_transition:
        active = person = idle = None
    else:
        active = buckets['running']
        person = buckets['person']
        idle = buckets['idle']

    return FlowTimes(
        active_secs=active,
        person_wait_secs=person,
        idle_secs=idle,
        check_secs=check_sum if saw_check else None,
        queue_wait_secs=queue_sum if saw_queue else None,
        check_unmeasured=unmeasured,
        finished_ts=finished_ts,
    )


@dataclass(frozen=True)
class Spend:
    cost_usd: float
    plan_cost_usd: float
    unpriced_calls: int
    calls: int


def flow_spend(events: Sequence[Mapping[str, Any]]) -> Spend:
    """Total call cost, the part spent inside plan stages, and how many calls were unpriced."""
    plan_cost = 0.0
    unpriced = 0
    calls = 0
    open_stage: Optional[str] = None

    for ev in events:
        kind = ev.get('kind')
        if kind == 'stage_start':
            open_stage = ev.get('stage')
        elif kind == 'stage_end':
            if open_stage is not None and ev.get('stage') == open_stage:
                open_stage = None
        elif kind == 'call':
            calls += 1
            in_plan = isinstance(open_stage, str) and open_stage.startswith('plan')
            if in_plan:
                try:
                    plan_cost += float(ev.get('cost_usd') or 0.0)
                except (TypeError, ValueError):
                    pass
            if ev.get('parsed') is False or ev.get('timed_out') is True:
                unpriced += 1

    return Spend(
        cost_usd=state.cost_of(list(events)),
        plan_cost_usd=plan_cost,
        unpriced_calls=unpriced,
        calls=calls,
    )
