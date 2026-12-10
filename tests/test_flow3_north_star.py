#!/usr/bin/env python3
"""The north_star module: scout results, decision paths and the in-flight snapshot. No real model is called."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir("flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import config, context, heal, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

LENSES = ("adrs", "docs", "in-flight")
SUBJECT = "Add a thing to src/mod.py."
YAML_PATH = ".claude/reviewers/north-star-nick-local.yaml"
ADR_PATH = "docs/adr/0001-parser.md"
QUOTES = {
    "adrs": "SENTINEL-ADRS the parser stays hand written",
    "docs": "SENTINEL-DOCS this tool stays small",
    "in-flight": "SENTINEL-INFLIGHT rework the thing in src/mod.py",
}
WHERE = {"adrs": ADR_PATH + ":3", "docs": "README.md:3", "in-flight": "#12"}
IDS = {"adrs": "ADR-0001", "docs": "README.md", "in-flight": "#12"}
SOURCES = {"adrs": [ADR_PATH], "docs": ["README.md"], "in-flight": ["in-flight.md", "in-flight-issues.md"]}
FABRICATED = "SENTINEL-FABRICATED this sentence is in no file"

TABLE = ("# In-flight work snapshot\n\n## Open issues\n\n| # | Title |\n|---|---|\n| #12 | %s |\n"
         % QUOTES["in-flight"])
BODIES = "# Open issues with bodies\n\n## #12 %s\n\n> %s\n" % (QUOTES["in-flight"], QUOTES["in-flight"])
RUNS = TMP / "snapshot-runs.log"


def make_stub(name, table=TABLE, err=None, code=0):
    """A stand-in for scripts/in-flight-snapshot.py. It logs each run to RUNS and calls no `gh`."""
    path = TMP / name
    path.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with open(%r, 'a') as fh:\n"
        "    fh.write('run\\n')\n"
        "if %d:\n"
        "    sys.exit(%d)\n"
        "def put(flag, text):\n"
        "    if flag in args:\n"
        "        Path(args[args.index(flag) + 1]).write_text(text)\n"
        "put('--out', %r)\n"
        "put('--bodies-out', %r)\n"
        "err = %r\n"
        "if err:\n"
        "    (Path(args[args.index('--out') + 1]).parent / 'in-flight.err').write_text(err)\n"
        % (str(RUNS), code, code, table, BODIES, err))
    return path


STUB = make_stub("stub-ok.py")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [800]


def put_files(root, files):
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def make_ctx(files=None):
    """A sandbox repo (plus `files` in its base commit), a local-provider issue, a flow and its worktree."""
    from scripts.flow3 import north_star

    north_star.IN_FLIGHT_SCRIPT = STUB
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    base_files = {
        ".claude/flow.yaml": "provider: local\ncheck: {full: 'true'}\n"
                             "questions: {trust: normal, confirm_plan: false}\n",
        "README.md": "# Tool\n\n%s\n" % QUOTES["docs"],
        ADR_PATH: "# ADR-0001: Parser\n\n%s\n" % QUOTES["adrs"],
    }
    base_files.update(files or {})
    put_files(clone, base_files)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Plan ticket\n\n\n%s\n" % SUBJECT)
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Plan ticket", clone)
    ctx = context.build(flow)
    worktree.run(ctx)
    # The in-flight snapshot is only made for a GitHub repo; the issue itself still comes from local files.
    ctx.provider.name = "github"
    return ctx


def script(calls):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def entry(lens, says=None):
    return {"id": IDS[lens], "where": WHERE[lens], "says": says or QUOTES[lens], "touches": "The new thing meets it."}


def scout(lens, related=None, sources=None, times=2):
    """Scripted answers for one lens; repeated so a retry of the same scout gets the same answer."""
    output = {"sources_read": SOURCES[lens] if sources is None else sources, "unreadable": [],
              "related": [entry(lens)] if related is None else related}
    return [{"role": "north_star_scout", "label": lens, "output": output} for _ in range(times)]


def run_scouts(ctx, **answers):
    """Run `ensure` for the plan stage; `answers` overrides a lens (in-flight is passed as in_flight)."""
    from scripts.flow3 import north_star

    calls = []
    for lens in LENSES:
        calls += answers.get(lens.replace("-", "_")) or scout(lens)
    script(calls)
    return north_star.ensure(ctx, stage="plan", subject=SUBJECT)


def rendered(ctx, state):
    from scripts.flow3 import north_star

    snap = north_star.current_snapshot(ctx, state)
    return north_star.render(state, stage="plan", snap=snap)


def blind_line(lens):
    return "NORTH STAR BLIND: %s scout could not be used (" % lens


def runs():
    return len(RUNS.read_text().splitlines()) if RUNS.exists() else 0


h = Harness("Flow v3: north_star module")


# ---- T5: nothing related, blind, and quotes that are not in the file ------------------------------
def t5_nothing_related_and_no_sources():
    ctx = make_ctx()
    state = run_scouts(ctx, adrs=scout("adrs", related=[]), docs=scout("docs", related=[], sources=[]))
    lenses = state["lenses"]
    text = rendered(ctx, state)
    h.test_result("T5: no related entries but sources read is status ok",
                  lenses["adrs"]["status"] == "ok" and lenses["adrs"]["entries"] == [], repr(lenses["adrs"]))
    h.test_result("T5: 'nothing related' has no blind line", blind_line("adrs") not in text, text)
    h.test_result("T5: empty sources_read is blind", lenses["docs"]["status"] == "blind", repr(lenses["docs"]))
    h.test_result("T5: the lens with no sources has a blind line", blind_line("docs") in text, text)


def t5_dropped_quotes():
    ctx = make_ctx()
    state = run_scouts(ctx, adrs=scout("adrs", related=[entry("adrs"), entry("adrs", FABRICATED)]),
                       docs=scout("docs", related=[entry("docs", FABRICATED)]))
    lenses = state["lenses"]
    text = rendered(ctx, state)
    adrs = lenses["adrs"]
    h.test_result("T5: a quote absent from its file is dropped and the real one is kept",
                  adrs["status"] == "ok" and [e["says"] for e in adrs["entries"]] == [QUOTES["adrs"]]
                  and adrs["dropped"] == 1, repr(adrs))
    h.test_result("T5: the dropped quote never reaches the rendered block",
                  FABRICATED not in text and QUOTES["adrs"] in text, text)
    docs = lenses["docs"]
    h.test_result("T5: a lens whose only entries were all dropped is blind",
                  docs["status"] == "blind" and docs["entries"] == [], repr(docs))
    h.test_result("T5: that lens has a blind line", blind_line("docs") in text, text)


# ---- T6: decision_paths --------------------------------------------------------------------------
FALLBACK = {"docs/adr", "docs/decisions", "adr"}
FALLBACK_FILES = {"docs/decisions/0001.md": "d\n", "adr/0001.md": "a\n"}


def yaml_docs(**keys):
    return "strategicDocuments:\n" + "".join("  %s: %s\n" % kv for kv in keys.items())


def paths_at_base(ctx):
    from scripts.flow3 import north_star

    base = sh(["git", "rev-parse", "origin/main"], ctx.worktree)
    paths, missing = north_star.decision_paths(ctx, base)
    return {p.rstrip("/") for p in paths}, {p.rstrip("/") for p in missing}


def t6_configured():
    files = {"records/index.md": "i\n", "records/adr/1.md": "a\n", "records/decisions/1.md": "d\n",
             "records/constraints/1.md": "c\n",
             YAML_PATH: yaml_docs(adrIndex="records/index.md", adrDirectory="records/adr/",
                                  decisionsDirectory="records/decisions/",
                                  constraintsDirectory="records/constraints/")}
    paths, missing = paths_at_base(make_ctx(files))
    want = {"records/index.md", "records/adr", "records/decisions", "records/constraints"}
    h.test_result("T6: the four strategicDocuments keys are read", paths == want and not missing,
                  repr((paths, missing)))


def t6_rejected_and_missing():
    files = {YAML_PATH: yaml_docs(adrIndex="/etc/hosts", adrDirectory="docs/adr/",
                                  decisionsDirectory="../outside/", constraintsDirectory="records/missing/")}
    paths, missing = paths_at_base(make_ctx(files))
    h.test_result("T6: a good configured path is kept", "docs/adr" in paths, repr(paths))
    h.test_result("T6: absolute and '..' paths are rejected",
                  not any(p.startswith("/") or ".." in p for p in paths | missing),
                  repr((paths, missing)))
    h.test_result("T6: a configured path that is missing is reported", "records/missing" in missing, repr(missing))


def t6_fallback():
    cases = {
        "missing file": None,
        "malformed yaml": "strategicDocuments: [unclosed\n",
        "non-mapping strategicDocuments": "strategicDocuments:\n  - records/adr/\n",
    }
    for name, text in cases.items():
        files = dict(FALLBACK_FILES)
        if text is not None:
            files[YAML_PATH] = text
        paths, _ = paths_at_base(make_ctx(files))
        h.test_result("T6: %s falls back to the default directories" % name, paths == FALLBACK, repr(paths))


def t6_branch_edit_ignored():
    files = {"records/adr/1.md": "a\n", YAML_PATH: yaml_docs(adrDirectory="records/adr/")}
    ctx = make_ctx(files)
    put_files(ctx.worktree, {YAML_PATH: yaml_docs(adrDirectory="branch-only/"), "branch-only/1.md": "b\n"})
    sh(["git", "add", "-A"], ctx.worktree)
    sh(["git", "commit", "-q", "-m", "branch edit"], ctx.worktree)
    paths, _ = paths_at_base(ctx)
    h.test_result("T6: a branch-only edit to the yaml is ignored", paths == {"records/adr"}, repr(paths))


# ---- T7: a snapshot that cannot be trusted -------------------------------------------------------
def check_blind_snapshot(name, want, stub=None, provider="github"):
    from scripts.flow3 import north_star

    ctx = make_ctx()
    ctx.provider.name = provider
    if stub is not None:
        north_star.IN_FLIGHT_SCRIPT = stub
    snap = north_star.snapshot(ctx)
    h.test_result("T7 (%s): the snapshot is blind '%s'" % (name, want), snap.blind == want, repr(snap.blind))
    state = run_scouts(ctx)
    text = rendered(ctx, state)
    h.test_result("T7 (%s): the block names only the in-flight lens blind" % name,
                  all((blind_line(x) in text) == (x == "in-flight") for x in LENSES), text)


def t7_not_github():
    check_blind_snapshot("non-GitHub provider", "not-github", provider="local")


def t7_script_fails():
    check_blind_snapshot("script exits non-zero", "snapshot-unavailable", stub=make_stub("stub-fail.py", code=3))


def t7_err_file():
    stub = make_stub("stub-err.py", err="in-flight snapshot had failures:\n\nprs: `gh pr list` failed\n")
    check_blind_snapshot("in-flight.err present", "snapshot-partial", stub=stub)


def t7_unavailable_section():
    stub = make_stub("stub-unavailable.py",
                     table=TABLE + "\n## Open pull requests\n\nunavailable: `gh pr list` failed\n")
    check_blind_snapshot("unavailable section", "snapshot-partial", stub=stub)


# ---- T8: reuse a fresh snapshot, refresh an old one ----------------------------------------------
def t8():
    from scripts.flow3 import north_star

    ctx = make_ctx()
    state = run_scouts(ctx)
    made_at = state["snapshot"]["made_at"]
    before = runs()
    fresh = north_star.current_snapshot(ctx, state, now=time.time() + 60)
    h.test_result("T8: a recent snapshot is reused without running the script",
                  runs() == before and fresh.made_at == made_at, repr((before, runs(), made_at, fresh.made_at)))
    text = north_star.render(state, stage="plan", snap=fresh)
    h.test_result("T8: the block says when the snapshot was made", "as of %s UTC" % fresh.made_at in text, text)
    north_star._SNAPS.clear()  # an in-memory snapshot of this flow is reused whatever its age; a fresh process is not
    north_star.current_snapshot(ctx, state, now=time.time() + config.IN_FLIGHT_MAX_AGE_SECS + 60)
    h.test_result("T8: an old snapshot reruns the script", runs() == before + 1, repr((before, runs())))


for case in (t5_nothing_related_and_no_sources, t5_dropped_quotes, t6_configured, t6_rejected_and_missing,
             t6_fallback, t6_branch_edit_ignored, t7_not_github, t7_script_fails, t7_err_file,
             t7_unavailable_section, t8):
    try:
        case()
    except Exception as exc:  # noqa: BLE001 - report it and run the other cases
        h.test_result("%s ran to the end" % case.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
