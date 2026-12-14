#!/usr/bin/env python3
"""North Star Nick's three scouts in the plan stage. No real model is called: the fake claude binary answers."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir("flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from scripts.flow3 import context, heal, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

LENSES = ("adrs", "docs", "in-flight")
NICK = "North Star Nick"
PICKED = ["Rachel", "Tara TypeSafe", "Uncle Bob"]

ADR_PATH = "docs/adr/0001-parser.md"
QUOTES = {
    "adrs": "SENTINEL-ADRS the parser stays hand written",
    "docs": "SENTINEL-DOCS this tool stays small",
    "in-flight": "SENTINEL-INFLIGHT rework the thing in src/mod.py",
}
WHERE = {"adrs": ADR_PATH + ":3", "docs": "README.md:3", "in-flight": "#12"}
IDS = {"adrs": "ADR-0001", "docs": "README.md", "in-flight": "#12"}
SOURCES = {"adrs": [ADR_PATH], "docs": ["README.md"], "in-flight": ["in-flight.md", "in-flight-issues.md"]}

# Stands in for scripts/in-flight-snapshot.py: writes the table and the issue bodies, calls no `gh`.
STUB = TMP / "stub-snapshot.py"
STUB.write_text(
    "import sys\n"
    "from pathlib import Path\n"
    "args = sys.argv[1:]\n"
    "def put(flag, text):\n"
    "    if flag in args:\n"
    "        Path(args[args.index(flag) + 1]).write_text(text)\n"
    "put('--out', '# In-flight work snapshot\\n\\n## Open issues\\n\\n| # | Title |\\n|---|---|\\n| #12 | %s |\\n')\n"
    "put('--bodies-out', '# Open issues with bodies\\n\\n## #12 %s\\n\\n> %s\\n')\n"
    % ((QUOTES["in-flight"],) * 3))


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [700]


def make_ctx():
    """A sandbox repo with an ADR and a README, a local-provider issue, a flow, and a ready worktree."""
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
    (clone / ".claude").mkdir()
    _cfg = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
    (clone / ".claude" / "flow.yaml").write_text(_cfg)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(_cfg)
    (clone / "README.md").write_text("# Tool\n\n%s\n" % QUOTES["docs"])
    (clone / "docs" / "adr").mkdir(parents=True)
    (clone / ADR_PATH).write_text("# ADR-0001: Parser\n\n%s\n" % QUOTES["adrs"])
    (clone / "docs" / "principles.md").write_text(
        "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
        "Revisit if: The helper does not fit.\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Plan ticket\n\n\nAdd a thing to src/mod.py.\n")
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


def invocations(role=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def scout(lens):
    return {"role": "north_star_scout", "label": lens, "output": {
        "sources_read": SOURCES[lens], "unreadable": [],
        "related": [{"id": IDS[lens], "where": WHERE[lens], "says": QUOTES[lens],
                     "touches": "The new thing meets it."}]}}


def failing(lens, mode, times=1):
    return [{"role": "north_star_scout", "label": lens, "mode": mode} for _ in range(times)]


def good_plan():
    return {
        "goal": "Add the thing",
        "non_goals": [],
        "acceptance_criteria": [{"id": "c1", "text": "The thing works"}],
        "units": [{"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"],
                   "acceptance": ["c1"]}],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py", "home": "tests/test_mod.py"}],
    }


def stage_calls(scouts):
    router = {"role": "plan_selector", "output": {"stakes": {"summary": "A small change.", "level": "low"},
                                                  "experts": [{"name": n, "why": "why"} for n in PICKED]}}
    experts = [{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}} for n in [NICK] + PICKED]
    return [router] + experts + scouts + [
        {"role": "plan_synthesis", "output": {"status": "done", "plan": good_plan()}},
        {"role": "plan_auditor", "output": {"verdict": "pass"}}]


def nick_prompt():
    calls = [c for c in invocations("plan_expert") if c["label"] == NICK]
    assert len(calls) == 1, "expected one call for Nick, got %d" % len(calls)
    return calls[0]["prompt"]


def worth_a_look(ctx):
    record_text = next((ctx.flow.path / "steps").glob("*-plan.md")).read_text()
    found = re.search(r"^## Worth a look\n(.*?)(?=^## |\Z)", record_text, re.M | re.S)
    return found.group(1) if found else ""


def worth_line(lens):
    return "- North Star Nick's %s scout was blind (" % lens


h = Harness("Flow v3 plan stage: North Star scouts")


# ---- T1: three scouts, before Nick, and only Nick reads them --------------------------------------
def t1():
    ctx = make_ctx()
    script(stage_calls([scout(x) for x in LENSES]))
    res = plan.run(ctx)
    scouts = invocations("north_star_scout")
    h.test_result("T1: the plan stage finishes", res.kind == "done", repr(res))
    h.test_result("T1: exactly three scout calls, one per lens",
                  sorted(c["label"] for c in scouts) == sorted(LENSES), repr([c["label"] for c in scouts]))
    h.test_result("T1: the scouts run on haiku", all(c["model"] == "haiku" for c in scouts),
                  repr([c["model"] for c in scouts]))
    nick = [c for c in invocations("plan_expert") if c["label"] == NICK]
    h.test_result("T1: every scout ends before Nick starts",
                  len(scouts) == 3 and len(nick) == 1 and all(c["end"] <= nick[0]["start"] for c in scouts))
    others = [c["prompt"] for c in invocations("plan_expert") if c["label"] != NICK]
    for lens in LENSES:
        h.test_result("T1: the %s entry reaches Nick and no other expert" % lens,
                      QUOTES[lens] in nick_prompt() and len(others) == 3
                      and not any(QUOTES[lens] in p for p in others))
    h.test_result("T1: no lens is reported blind",
                  not any("NORTH STAR BLIND: %s" % x in nick_prompt() for x in LENSES))


# ---- T2: one scout fails ---------------------------------------------------------------------------
def check_one_blind(name, ctx, res, bad):
    h.test_result("T2 (%s): the plan stage finishes" % name, res.kind == "done", repr(res))
    prompt = nick_prompt()
    h.test_result("T2 (%s): Nick is told only the %s lens is blind" % (name, bad),
                  all(("NORTH STAR BLIND: %s" % x in prompt) == (x == bad) for x in LENSES))
    worth = worth_a_look(ctx)
    h.test_result("T2 (%s): Worth a look names only the %s lens" % (name, bad),
                  all((worth_line(x) in worth) == (x == bad) for x in LENSES), worth)


def t2_api_error():
    ctx = make_ctx()
    script(stage_calls([scout("adrs"), scout("in-flight")] + failing("docs", "api_error")))
    res = plan.run(ctx)
    h.test_result("T2 (api_error): still three scout calls", len(invocations("north_star_scout")) == 3,
                  repr([c["label"] for c in invocations("north_star_scout")]))
    check_one_blind("api_error", ctx, res, "docs")


def t2_max_turns():
    ctx = make_ctx()
    # Several entries so that a retry of the same scout fails too.
    script(stage_calls([scout("docs"), scout("in-flight")] + failing("adrs", "max_turns", 4)))
    res = plan.run(ctx)
    check_one_blind("max_turns", ctx, res, "adrs")


# ---- T3: all three scouts fail ---------------------------------------------------------------------
def t3():
    ctx = make_ctx()
    script(stage_calls([e for x in LENSES for e in failing(x, "api_error")]))
    res = plan.run(ctx)
    h.test_result("T3: the flow continues with all three scouts failed", res.kind == "done", repr(res))
    prompt = nick_prompt()
    h.test_result("T3: three blind lines in Nick's prompt",
                  all("NORTH STAR BLIND: %s" % x in prompt for x in LENSES))
    worth = worth_a_look(ctx)
    h.test_result("T3: three Worth-a-look lines", all(worth_line(x) in worth for x in LENSES), worth)


# ---- T4: a resumable stop is not blindness -----------------------------------------------------------
def stop_of(fn):
    try:
        fn()
    except FlowStop as exc:
        return exc
    return None


def statuses(ctx):
    from scripts.flow3 import north_star

    return {lens: row.get("status") for lens, row in (north_star.load_state(ctx).get("lenses") or {}).items()}


def t4_budget():
    from scripts.flow3 import north_star

    ctx = make_ctx()
    ctx.flow.event("call", role="plan_selector", cost_usd=1000.0)  # past the hard ceiling
    script([scout(x) for x in LENSES])
    stop = stop_of(lambda: north_star.ensure(ctx, stage="plan", subject="Add a thing to src/mod.py."))
    h.test_result("T4: a budget stop propagates as a resumable FlowStop",
                  stop is not None and stop.cls == "budget" and stop.resumable, repr(stop))
    h.test_result("T4: no lens is saved as blind after the budget stop", "blind" not in statuses(ctx).values(),
                  repr(statuses(ctx)))


def t4_resume():
    from scripts.flow3 import north_star

    def run_ensure():
        north_star.ensure(ctx, stage="plan", subject="Add a thing to src/mod.py.")

    ctx = make_ctx()
    # A usage limit past the wait ceiling is a resumable stop. It hits the last lens, after the other two.
    limit = {"role": "north_star_scout", "label": "in-flight", "mode": "limit", "resets_at": 4102444800,
             "sleep": 1}
    script([scout("adrs"), scout("docs"), limit])
    os.environ["FLOW3_LIMIT_CEILING_SECS"] = "0"
    try:
        stop = stop_of(run_ensure)
    finally:
        os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
        shared = Path(os.environ["FLOW3_HOME"]) / "limit.json"
        if shared.exists():
            shared.unlink()
    saved = statuses(ctx)
    h.test_result("T4: a resumable stop during a scout call propagates",
                  stop is not None and stop.resumable, repr(stop))
    h.test_result("T4: the two finished lenses are saved ok and none is blind",
                  saved.get("adrs") == "ok" and saved.get("docs") == "ok" and "blind" not in saved.values(),
                  repr(saved))
    script([scout("in-flight")])
    run_ensure()
    calls = [c["label"] for c in invocations("north_star_scout")]
    h.test_result("T4: the resume makes exactly one scout call", calls == ["in-flight"], repr(calls))
    h.test_result("T4: after the resume all three lenses are ok",
                  statuses(ctx) == {x: "ok" for x in LENSES}, repr(statuses(ctx)))


for case in (t1, t2_api_error, t2_max_turns, t3, t4_budget, t4_resume):
    try:
        case()
    except Exception as exc:  # noqa: BLE001 - report it and run the other cases
        h.test_result("%s ran to the end" % case.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
