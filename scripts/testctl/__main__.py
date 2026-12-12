"""
`python3 -m scripts.testctl guard --base <rev> [--reasons <path>] [--config <json>] [--json] [--inform]`

`guard` reports what this branch adds to the test suite against the per-ticket caps (see guard.py). `scan`
classifies every unit at a revision, for timing the scan and sampling precision.
"""
import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from scripts.testctl import guard
from scripts.testctl.inventory import GitError


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m scripts.testctl")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("guard", help="what this branch adds to the tests, against the per-ticket caps")
    g.add_argument("--base", required=True, help="the ticket base (the merge base with HEAD is used)")
    g.add_argument("--head", default="HEAD")
    g.add_argument("--repo", default=".")
    g.add_argument("--reasons", type=Path, help='JSON {"<cap>": {"reason": "...", "by": "human"|"agent"}}')
    g.add_argument("--config", type=Path, help="JSON holding the flow.yaml `tests:` mapping")
    g.add_argument("--timings", type=Path, help="suite timings JSON (default: the shared run_all file)")
    g.add_argument("--json", action="store_true")
    g.add_argument("--inform", action="store_true", help="always exit 0")
    s = sub.add_parser("scan", help="classify every unit at a revision (JSON)")
    s.add_argument("--rev", default="HEAD")
    s.add_argument("--repo", default=".")
    s.add_argument("--summary", action="store_true", help="counts and scan time only")
    args = ap.parse_args(argv)

    if args.cmd == "scan":
        try:
            result = guard.scan_all(Path(args.repo), args.rev)
        except GitError as exc:
            print("test guard: %s" % exc, file=sys.stderr)
            return 2
        if args.summary:
            units = result["units"]
            print("%d files, %d units (%d large, %d with doc-only checks) in %.2f s" % (
                result["files"], len(units), sum(u["size"] == "large" for u in units),
                sum(1 for u in units if u["doc_only"]), result["scan_seconds"]))
        else:
            print(json.dumps(result, indent=1))
        return 0

    try:
        config = guard.load_config_file(args.config) if args.config else guard.GuardConfig()
        timings = guard.owners.load_timings(Path(args.repo), args.timings) if args.timings else None
        report = guard.run_guard(Path(args.repo), args.base, config=config, reasons_path=args.reasons,
                                 timings=timings, head=args.head)
    except (GitError, guard.ConfigError) as exc:
        print("test guard: %s" % exc, file=sys.stderr)
        return 0 if args.inform else 2
    if args.json:
        print(json.dumps(report, indent=1, sort_keys=True))
    else:
        print("\n".join(guard.render(report)))
        print("(%.2f s)" % report["scan_seconds"])
    if args.inform:
        return 0
    return 1 if guard.breached(report) else 0


if __name__ == "__main__":
    sys.exit(main())
