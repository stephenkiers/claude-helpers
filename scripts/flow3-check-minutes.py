#!/usr/bin/env python3
"""
Check minutes per flow3 ticket, read from the flows' `check` events.

Reads `<flow3 home>/<repo>/<flow>/events.jsonl` (the home is $FLOW3_HOME, else ~/.claude/flow3) and prints,
per repo and per check mode, how many flows ran that mode, and the median and total per flow of the
minutes the check command ran and the minutes it waited in the check queue. A `check` event written
before the events carried `duration_secs` and `queue_wait_secs` is counted as unmeasured and reported
as a count, never as zero minutes. A flow whose events for a mode are all unmeasured is left out of
that mode's median and total.

Read-only: it writes nothing (paths.flow_home creates an empty flow3 home if there is none, as every
flow3 command does).

Usage:
  python3 scripts/flow3-check-minutes.py [--repo NAME] [--since YYYY-MM-DD] [--json]

Exit codes: 0 on success, 2 on a usage error.
"""

import argparse
import datetime
import json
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
    """The report as plain text, one block per repo and one line per mode."""
    repos = report.get("repos") or {}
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
    return "\n".join(lines) + "\n"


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
    report = aggregate(load_events(flow_home(), args.repo), repo=args.repo, since=args.since)
    sys.stdout.write(json.dumps(report, indent=1, sort_keys=True) + "\n" if args.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
