#!/usr/bin/env python3
"""
Check minutes per flow3 ticket, read from the flows' `check` events.

Reads `<flow3 home>/<repo>/<flow>/events.jsonl` (the home is $FLOW3_HOME, else ~/.claude/flow3) and prints,
per repo and per check mode, how many flows ran that mode, and the median and total per flow of the
minutes the check command ran and the minutes it waited in the check queue. A `check` event written
before the events carried `duration_secs` and `queue_wait_secs` is counted as unmeasured and reported
as a count, never as zero minutes. A flow whose events for a mode are all unmeasured is left out of
that mode's median and total.

It also breaks the runs down by mode and check-queue lane (`main`, where suite runs wait, or `short`, where
static fast checks and spec-test runs wait): per mode and lane the number of measured runs, the median and
90th-percentile run time and queue wait in seconds, and the totals of both; results reused from an earlier
run on the same tree (`check_reused` events, 0.0 s) are counted on their own, never mixed into those medians.
One line per repo gives the share of all measured check time that was spent waiting. An event written before
the events carried a lane reads as `main`.

Read-only: it writes nothing (paths.flow_home creates an empty flow3 home if there is none, as every
flow3 command does).

Usage:
  python3 scripts/flow3-check-minutes.py [--repo NAME] [--since YYYY-MM-DD] [--json]

Exit codes: 0 on success, 2 on a usage error.
"""

import argparse
import datetime
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.flow3.paths import flow_home  # noqa: E402

TIMING_FIELDS = ("duration_secs", "queue_wait_secs")


def _measured(event: Dict[str, Any]) -> bool:
    return all(isinstance(event.get(k), (int, float)) and not isinstance(event.get(k), bool)
               for k in TIMING_FIELDS)


def _stats(minutes: List[float]) -> Dict[str, Optional[float]]:
    """Median and total, or None for both when no flow was measured (an unknown is not zero minutes)."""
    if not minutes:
        return {"median": None, "total": None}
    return {"median": round(statistics.median(minutes), 2), "total": round(sum(minutes), 2)}


def aggregate(events: Iterable[Dict[str, Any]], repo: Optional[str] = None,
              since: Optional[str] = None) -> Dict[str, Any]:
    """
    Check minutes per repo and mode from event dicts, each carrying "repo" and "flow" beside its own
    fields. Only `kind == "check"` events count; `repo` keeps one repo, and `since` (YYYY-MM-DD) keeps
    events whose `ts` date is on or after it. Pure.

    Returns {"repos": {repo: {"flows": n, "modes": {mode: {"flows": measured flows, "unmeasured":
    events without timings, "check_minutes": {"median", "total"}, "queue_wait_minutes": {"median",
    "total"}}}}}}. Medians and totals are over flows, each flow's minutes summed first; both are None
    when no flow has a measured event for the mode.
    """
    # repo -> mode -> flow -> [check secs, wait secs]; and unmeasured counts and flow sets
    per_flow: Dict[str, Dict[str, Dict[str, List[float]]]] = {}
    unmeasured: Dict[str, Dict[str, int]] = {}
    flows: Dict[str, Set[str]] = {}
    for ev in events:
        if ev.get("kind") != "check":
            continue
        r = str(ev.get("repo") or "")
        if not r or (repo is not None and r != repo):
            continue
        if since is not None and str(ev.get("ts") or "")[:10] < since:
            continue
        mode = str(ev.get("mode") or "?")
        flow = str(ev.get("flow") or "")
        flows.setdefault(r, set()).add(flow)
        modes = per_flow.setdefault(r, {}).setdefault(mode, {})
        counts = unmeasured.setdefault(r, {})
        counts.setdefault(mode, 0)
        if not _measured(ev):
            counts[mode] += 1
            continue
        row = modes.setdefault(flow, [0.0, 0.0])
        row[0] += float(ev["duration_secs"])
        row[1] += float(ev["queue_wait_secs"])
    out: Dict[str, Any] = {}
    for r in sorted(per_flow):
        mode_out: Dict[str, Any] = {}
        for mode in sorted(per_flow[r]):
            rows = list(per_flow[r][mode].values())
            mode_out[mode] = {
                "flows": len(rows),
                "unmeasured": unmeasured[r][mode],
                "check_minutes": _stats([c / 60.0 for c, _ in rows]),
                "queue_wait_minutes": _stats([w / 60.0 for _, w in rows]),
            }
        out[r] = {"flows": len(flows[r]), "modes": mode_out}
    return {"repos": out}


def _p90(values: List[float]) -> float:
    """The 90th percentile by nearest rank (the smallest value at or above 90% of the sorted values)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.9 * len(ordered)) - 1)]


def _secs(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"median": None, "p90": None, "total": None}
    return {"median": round(statistics.median(values), 1), "p90": round(_p90(values), 1),
            "total": round(sum(values), 1)}


def lane_breakdown(events: Iterable[Dict[str, Any]], repo: Optional[str] = None,
                   since: Optional[str] = None) -> Dict[str, Any]:
    """
    Run time and queue wait per repo, mode and lane, from the same event dicts as `aggregate` (and the same
    `repo` and `since` filters). Each measured `check` event is one run; an event with no `lane` is `main`. A
    `check_reused` event, or a `check` event marked `reused`, counts in `reused` per mode and is never a run.
    Events without timings are not runs either (aggregate counts them). Pure.

    Returns {repo: {"lanes": {mode: {lane: {"runs": n, "run_secs": {"median", "p90", "total"},
    "queue_wait_secs": {...}}}}, "reused": {mode: n}, "wait_share": waiting / (waiting + running) over every
    run, or None when no measured time}}.
    """
    runs: Dict[str, Dict[str, Dict[str, List[List[float]]]]] = {}
    reused: Dict[str, Dict[str, int]] = {}
    for ev in events:
        kind = ev.get("kind")
        if kind not in ("check", "check_reused"):
            continue
        r = str(ev.get("repo") or "")
        if not r or (repo is not None and r != repo):
            continue
        if since is not None and str(ev.get("ts") or "")[:10] < since:
            continue
        mode = str(ev.get("mode") or "?")
        if kind == "check_reused" or ev.get("reused") is True:
            counts = reused.setdefault(r, {})
            counts[mode] = counts.get(mode, 0) + 1
            runs.setdefault(r, {})
            continue
        if not _measured(ev):
            continue
        lane = str(ev.get("lane") or "main")
        cell = runs.setdefault(r, {}).setdefault(mode, {}).setdefault(lane, [[], []])
        cell[0].append(float(ev["duration_secs"]))
        cell[1].append(float(ev["queue_wait_secs"]))
    out: Dict[str, Any] = {}
    for r in sorted(set(runs) | set(reused)):
        lanes: Dict[str, Any] = {}
        ran = waited = 0.0
        for mode in sorted(runs.get(r, {})):
            for lane in sorted(runs[r][mode]):
                durations, waits = runs[r][mode][lane]
                ran += sum(durations)
                waited += sum(waits)
                lanes.setdefault(mode, {})[lane] = {"runs": len(durations), "run_secs": _secs(durations),
                                                    "queue_wait_secs": _secs(waits)}
        share = round(waited / (ran + waited), 3) if ran + waited > 0 else None
        out[r] = {"lanes": lanes, "reused": dict(sorted(reused.get(r, {}).items())), "wait_share": share}
    return out


def load_events(home: Path, repo: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every event under home, each tagged with its repo and flow directory names. Unreadable lines are skipped."""
    rows: List[Dict[str, Any]] = []
    if not home.is_dir():
        return rows
    for path in sorted(home.glob("*/*/events.jsonl")):
        flow_dir = path.parent
        r = flow_dir.parent.name
        if repo is not None and r != repo:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict):
                rows.append({**ev, "repo": r, "flow": flow_dir.name})
    return rows


def render(report: Dict[str, Any]) -> str:
    """The report as plain text, one block per repo and one line per mode, then per mode and lane."""
    repos = report.get("repos") or {}
    lanes = report.get("lanes") or {}
    if not repos:
        return "No check events found.\n"
    lines: List[str] = []
    def num(value: Optional[float]) -> str:
        return "-" if value is None else "%.1f" % value

    for r, data in repos.items():
        lines.append("%s: %d flow(s) with checks" % (r, data["flows"]))
        for mode, m in data["modes"].items():
            check, wait = m["check_minutes"], m["queue_wait_minutes"]
            lines.append("  %-12s %3d measured flow(s)  check min median %s total %s  "
                         "queue-wait min median %s total %s  unmeasured events %d"
                         % (mode, m["flows"], num(check["median"]), num(check["total"]),
                            num(wait["median"]), num(wait["total"]), m["unmeasured"]))
        lines.extend(_render_lanes(lanes.get(r)))
    return "\n".join(lines) + "\n"


def _render_lanes(data: Optional[Dict[str, Any]]) -> List[str]:
    """The per mode and lane lines of one repo (seconds per run), its reused counts and its waiting share."""
    if not data:
        return []
    def num(value: Optional[float]) -> str:
        return "-" if value is None else "%.1f" % value

    lines = ["  by mode and lane (seconds per run):"]
    for mode, per_lane in data["lanes"].items():
        for lane, c in per_lane.items():
            run, wait = c["run_secs"], c["queue_wait_secs"]
            lines.append("    %-12s %-5s %4d run(s)  run median %s p90 %s total %s  wait median %s p90 %s total %s"
                         % (mode, lane, c["runs"], num(run["median"]), num(run["p90"]), num(run["total"]),
                            num(wait["median"]), num(wait["p90"]), num(wait["total"])))
    for mode, n in data["reused"].items():
        lines.append("    %-12s reused %d result(s) from an earlier run on the same tree (not timed)" % (mode, n))
    share = data["wait_share"]
    lines.append("  waiting: %s of all measured check time" % ("-" if share is None else "%.0f%%" % (share * 100)))
    return lines


def _date(text: str) -> str:
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD, got %r" % text)
    return text


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check minutes per flow3 ticket, from the flows' check events.")
    ap.add_argument("--repo", help="only this repo (its directory name under the flow3 home)")
    ap.add_argument("--since", type=_date, help="only events on or after this date (YYYY-MM-DD, UTC)")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    args = ap.parse_args(argv)
    events = load_events(flow_home(), args.repo)
    report = aggregate(events, repo=args.repo, since=args.since)
    report["lanes"] = lane_breakdown(events, repo=args.repo, since=args.since)
    sys.stdout.write(json.dumps(report, indent=1, sort_keys=True) + "\n" if args.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
