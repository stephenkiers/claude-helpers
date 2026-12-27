"""
`python3 -m scripts.testctl guard --base <rev> [--reasons <path>] [--config <json>] [--json] [--inform]`
`python3 -m scripts.testctl mutation [--paths ...] [--budget-min 30] [--new] [--report [RUN_FILE]]`
`python3 -m scripts.testctl sweep [--level scan|mechanical|full] (--repo <path> | --all) [--max N] [--no-check]`
`python3 -m scripts.testctl time --repo <path> [--cmd '<runner> {file}'] [--glob G] [--out <tsv>] [--no-queue]`

`guard` reports what this branch adds to the test suite against the per-ticket caps (see guard.py). `scan`
classifies every unit at a revision, for timing the scan and sampling precision. `mutation` runs (or continues) the
periodic mutation run and prints its report (see mutation.py); `mutation --report` only prints the newest report.
`sweep` is the cleanup command for any repo: `scan` prints one table and writes nothing, `mechanical` tidies the
tests on a new local branch and never pushes (see sweep.py). `time` runs every test file on its own, records wall and
child CPU per file, and flags the files that wait or set the time of a parallel run (see timing.py).
"""
import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from scripts.testctl import guard, mutation, sweep, timing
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
    m = sub.add_parser("mutation", help="periodic mutation run: pseudo-tested functions, survivors, idle suites")
    m.add_argument("--repo", default=".")
    m.add_argument("--rev", default="HEAD", help="the revision a new run mutates (a resumed run keeps its own)")
    m.add_argument("--paths", nargs="*", default=[], help="scope to these scripts/ files or directories")
    m.add_argument("--functions", nargs="*", default=[], help="scope to these <path>::<qualname> functions")
    m.add_argument("--budget-min", type=float, default=mutation.DEFAULT_BUDGET_MIN,
                   help="CPU minutes of the suite children per invocation (default 30)")
    m.add_argument("--jobs", type=int, default=mutation.DEFAULT_JOBS, help="suites run at once per mutant")
    m.add_argument("--max-per-function", type=int, default=mutation.DEFAULT_MAX_PER_FUNCTION)
    m.add_argument("--slice", type=int, default=mutation.DEFAULT_SLICE,
                   help="modules in the rotating slice when no function changed since the last run")
    m.add_argument("--new", action="store_true", help="plan a new run even when the newest one is unfinished")
    m.add_argument("--no-queue", action="store_true", help="do not take turns of the repo's check queue")
    m.add_argument("--store", type=Path, help="run files directory (default ~/.claude/testctl/mutation/<owner>.<name>)")
    m.add_argument("--report", nargs="?", const="", default=None, metavar="RUN_FILE",
                   help="print the report of RUN_FILE (default: the newest run) and run nothing")
    m.add_argument("--json", action="store_true")
    m.add_argument("--quiet", action="store_true", help="no per-mutant progress lines")
    w = sub.add_parser("sweep", help="test cleanup for any repo: scan (read-only) or mechanical (local branch)")
    w.add_argument("--level", choices=sweep.LEVELS, default="scan")
    where = w.add_mutually_exclusive_group(required=True)
    where.add_argument("--repo", help="one repo (any checkout of it)")
    where.add_argument("--all", action="store_true", help="every repo under $CLAUDE_REPOS_ROOT (~/Repositories)")
    w.add_argument("--max", type=int, default=None, help="at most N actions per batch (mechanical)")
    w.add_argument("--no-check", action="store_true", help="skip the final full check (mechanical)")
    w.add_argument("--no-queue", action="store_true", help="do not take turns of the repo's check queue")
    w.add_argument("--worktree-dir", help="parent directory of the new sweep worktree (default: beside the repo's)")
    w.add_argument("--no-deps", action="store_true",
                   help="skip deps ensure in the new worktree (it refuses a worktree outside the repo's worktree parent)")
    w.add_argument("--json", action="store_true", help="scan rows as JSON")
    time_help = "serial per-file wall and CPU timing; flags waiting and floor-setting files"
    t = sub.add_parser("time", help=time_help, description=time_help)
    t.add_argument("--repo", required=True)
    t.add_argument("--cmd", dest="file_cmd", help="shell command for one file, with a {file} placeholder "
                                                  "(default: this Python, then {file})")
    t.add_argument("--glob", default=timing.DEFAULT_GLOB, help="test files, relative to --repo (default %(default)s)")
    t.add_argument("--jobs", type=int, default=1, help="only 1 is supported")
    t.add_argument("--timeout", type=float, default=timing.DEFAULT_TIMEOUT, help="seconds per file (default 600)")
    t.add_argument("--cores", type=int, help="cores for the floor threshold (default: this machine's)")
    t.add_argument("--out", type=Path, help="TSV outside --repo; an existing one is resumed "
                                            "(default ~/.claude/testctl/time/<owner>.<name>/<time>.tsv)")
    t.add_argument("--force", action="store_true", help="continue an --out written with another configuration")
    t.add_argument("--no-queue", action="store_true", help="do not take a turn of the repo's check queue")
    args = ap.parse_args(argv)

    if args.cmd == "mutation":
        return _mutation(args)
    if args.cmd == "time":
        return timing.run(Path(args.repo), args.file_cmd, args.glob, args.jobs, args.timeout, args.cores, args.out,
                          force=args.force, queue=not args.no_queue)
    if args.cmd == "sweep":
        return sweep.main(args.level, args.repo, args.all, args.max, run_check=not args.no_check,
                          worktree_dir=args.worktree_dir, as_json=args.json, queue=not args.no_queue,
                          deps=not args.no_deps)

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


def _mutation(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if args.report is not None:
        store = mutation.store_dir(repo, args.store)
        path = Path(args.report) if args.report else mutation.latest_run(store)
        if path is None or not path.is_file():
            print("mutation: no run file in %s" % store, file=sys.stderr)
            return 2
        run = mutation.load_run(path)
    else:
        opts = mutation.Options(paths=args.paths, functions=args.functions,
                                max_per_function=args.max_per_function, slice_modules=args.slice)
        log = (lambda s: None) if args.quiet else (lambda s: print("mutation: " + s, file=sys.stderr, flush=True))
        try:
            result = mutation.execute(repo, store=args.store, rev=args.rev, opts=opts,
                                      budget_seconds=args.budget_min * 60, jobs=args.jobs, new=args.new,
                                      queue=not args.no_queue, log=log)
        except RuntimeError as exc:
            print("mutation: %s" % exc, file=sys.stderr)
            return 2
        path, run = result.path, result.run
        if result.stopped == "budget":
            print("mutation: budget reached after %d mutant(s); the next run continues %s" % (result.ran, path.name),
                  file=sys.stderr)
    summary = mutation.summarize(run)
    summary["file"] = str(path)
    if args.json:
        print(json.dumps(summary, indent=1, sort_keys=True))
    else:
        print("\n".join(mutation.render(summary)))
        print("(%s)" % path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
