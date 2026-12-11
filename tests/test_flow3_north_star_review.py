#!/usr/bin/env python3
"""North Star Nick's scouts in the review stage. No real model is called: the fake claude binary answers."""

import json
import os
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

from scripts.flow3 import context, heal, mergegate, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import common, plan, review, worktree  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

LENSES = ("adrs", "docs", "in-flight")
NICK = "North Star Nick"
PICKED = ["Rachel", "Tara TypeSafe", "Uncle Bob"]
SUBJECT = "Add a thing to src/mod.py."
ADR_PATH = "docs/adr/0001-parser.md"
TOUCHES = "SENTINEL-TOUCHES the new thing meets it"
GATE_TITLE = "North Star lenses Nick could not read"
# The first answer of each lens, and a different one for a later run. Both are really in the sources.
OLD = {
    "adrs": {"id": "ADR-0001", "where": ADR_PATH + ":3", "says": "SENTINEL-ADRS the parser stays hand written"},
    "docs": {"id": "README.md", "where": "README.md:3", "says": "SENTINEL-DOCS this tool stays small"},
    "in-flight": {"id": "#12", "where": "#12", "says": "SENTINEL-INFLIGHT rework the thing in src/mod.py"},
}
NEW = {
    "adrs": {"id": "ADR-0001-b", "where": ADR_PATH + ":5", "says": "SENTINEL-ADRS-NEXT errors name their line"},
    "docs": {"id": "README.md-b", "where": "README.md:5", "says": "SENTINEL-DOCS-NEXT it needs no server"},
    "in-flight": {"id": "#13", "where": "#13", "says": "SENTINEL-INFLIGHT-NEXT drop the old thing"},
}
SOURCES = {"adrs": [ADR_PATH], "docs": ["README.md"], "in-flight": ["in-flight.md", "in-flight-issues.md"]}

# Stands in for scripts/in-flight-snapshot.py: logs each run, writes the table and issue bodies, calls no `gh`.
RUNS = TMP / "snapshot-runs.log"
TABLE = ("# In-flight work snapshot\n\n## Open issues\n\n| # | Title |\n|---|---|\n| #12 | %s |\n| #13 | %s |\n"
         % (OLD["in-flight"]["says"], NEW["in-flight"]["says"]))
BODIES = ("# Open issues with bodies\n\n## #12 %s\n\n> %s\n\n## #13 %s\n\n> %s\n"
          % ((OLD["in-flight"]["says"],) * 2 + (NEW["in-flight"]["says"],) * 2))
STUB = TMP / "stub-snapshot.py"
STUB.write_text(
    "import sys\n"
    "from pathlib import Path\n"
    "args = sys.argv[1:]\n"
    "with open(%r, 'a') as fh:\n"
    "    fh.write('run\\n')\n"
    "def put(flag, text):\n"
    "    if flag in args:\n"
    "        Path(args[args.index(flag) + 1]).write_text(text)\n"
    "put('--out', %r)\n"
    "put('--bodies-out', %r)\n" % (str(RUNS), TABLE, BODIES))


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [900]


class Box:
    """A sandbox repo with an ADR and a README, a local-provider issue, a flow, and a ready worktree."""

    def __init__(self):
        from scripts.flow3 import north_star

        north_star.IN_FLIGHT_SCRIPT = STUB
        common.IN_FLIGHT_SCRIPT = STUB  # never reach the real script, whichever module runs it
        _COUNTER[0] += 1
        issue = _COUNTER[0]
        origin = TMP / ("o%d.git" % issue)
        self.clone = TMP / ("c%d" % issue)
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        (self.clone / ".claude").mkdir()
        _cfg = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
        (self.clone / ".claude" / "flow.yaml").write_text(_cfg)
        repoconfig.external_config_file(self.clone).parent.mkdir(parents=True, exist_ok=True)
        repoconfig.external_config_file(self.clone).write_text(_cfg)
        (self.clone / "README.md").write_text("# Tool\n\n%s\n\n%s\n" % (OLD["docs"]["says"], NEW["docs"]["says"]))
        (self.clone / "docs" / "adr").mkdir(parents=True)
        (self.clone / ADR_PATH).write_text(
            "# ADR-0001: Parser\n\n%s\n\n%s\n" % (OLD["adrs"]["says"], NEW["adrs"]["says"]))
        (self.clone / "docs" / "principles.md").write_text(
            "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
            "Revisit if: The helper does not fit.\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        issues = origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / ("%d.md" % issue)).write_text("# Plan ticket\n\n\n%s\n" % SUBJECT)
        self.flow = FlowDir.create(repoconfig.repo_name(self.clone), issue, "Plan ticket", self.clone)
        self.ctx = context.build(self.flow)
        worktree.run(self.ctx)
        # The in-flight snapshot is only made for a GitHub repo; the issue itself still comes from local files.
        self.ctx.provider.name = "github"
        self.commits = 0

    def branch_commit(self):
        """A new change on the ticket branch, so the next review round has a diff."""
        self.commits += 1
        wt = Path(str(self.ctx.worktree))
        (wt / "src").mkdir(exist_ok=True)
        (wt / "src" / ("mod%d.py" % self.commits)).write_text("value = %d\n" % self.commits)
        sh(["git", "add", "-A"], wt)
        sh(["git", "commit", "-q", "-m", "work %d" % self.commits], wt)

    def advance_base(self, merge):
        """A commit lands on origin/main; with `merge` it is also merged into the ticket branch."""
        (self.clone / "moved.txt").write_text("moved\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "base moves"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "fetch", "-q", "origin"], self.ctx.worktree)
        if merge:
            sh(["git", "merge", "-q", "--no-edit", "origin/main"], self.ctx.worktree)


def answers(calls):
    """Replace the scripted answers; the log of earlier calls is kept."""
    consumed = Path(str(SCRIPT) + ".consumed")
    if consumed.exists():
        consumed.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def reset(calls):
    if LOG.exists():
        LOG.unlink()
    answers(calls)


def invocations(role=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def scout_calls():
    return invocations("north_star_scout")


def scout(lens, entries=OLD):
    return {"role": "north_star_scout", "label": lens, "output": {
        "sources_read": SOURCES[lens], "unreadable": [],
        "related": [dict(entries[lens], touches=TOUCHES)]}}


def scouts(entries=OLD):
    return [scout(x, entries) for x in LENSES]


def failing(lens, times=1):
    return [{"role": "north_star_scout", "label": lens, "mode": "api_error"} for _ in range(times)]


def a_plan():
    return {
        "goal": "Add the thing",
        "non_goals": [],
        "acceptance_criteria": [{"id": "c1", "text": "The thing works"}],
        "units": [{"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"],
                   "acceptance": ["c1"]}],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py", "home": "tests/test_mod.py"}],
    }


def run_plan(box, scout_answers):
    router = {"role": "plan_selector", "output": {"stakes": {"summary": "A small change.", "level": "low"},
                                                  "experts": [{"name": n, "why": "why"} for n in PICKED]}}
    experts = [{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}} for n in [NICK] + PICKED]
    reset([router] + experts + scout_answers + [
        {"role": "plan_synthesis", "output": {"status": "done", "plan": a_plan()}},
        {"role": "plan_auditor", "output": {"verdict": "pass"}}])
    res = plan.run(box.ctx)
    assert res.kind == "done", "the plan stage did not finish: %r" % (res,)


def no_plan_stage(box, scout_answers):
    """A flow that has a plan but no scout results."""
    box.flow.set_data("plan", {"plan": a_plan()})
    reset(scout_answers)


def run_review(box):
    box.branch_commit()
    return review.run(box.ctx)


def nick_prompt():
    calls = [c for c in invocations() if c["label"] == NICK and c["role"] in ("reviewer", "reviewer_mech")]
    assert calls, "North Star Nick was not called in review"
    return calls[-1]["prompt"]


def read(path):
    return path.read_text() if path.exists() else ""


def review_record(box):
    return "".join(p.read_text() for p in (box.flow.path / "steps").glob("*-review.md"))


def blind_line(lens):
    return "NORTH STAR BLIND: %s scout could not be used (" % lens


def runs():
    return len(read(RUNS).splitlines())


h = Harness("Flow v3 review stage: North Star scouts")


# ---- T9: plan then review in one flow ------------------------------------------------------------
def t9():
    from scripts.flow3 import north_star

    box = Box()
    h.test_result("T9: the worktree step recorded only base_sha, installed and base_check",
                  sorted(box.flow.data("worktree")) == ["base_check", "base_sha", "installed"]
                  and box.flow.get("base") == "main", repr(box.flow.data("worktree")))
    run_plan(box, scouts())
    saved = north_star.load_state(box.ctx)
    run_review(box)
    h.test_result("T9: merge_base is the sha the plan stage saved",
                  bool(saved.get("base_sha")) and north_star.merge_base(box.ctx) == saved["base_sha"],
                  repr((saved.get("base_sha"), north_star.merge_base(box.ctx))))
    h.test_result("T9: review makes no new scout call", len(scout_calls()) == 3, str(len(scout_calls())))
    prompt = nick_prompt()
    for lens in LENSES:
        h.test_result("T9: Nick sees the plan's %s quote" % lens, OLD[lens]["says"] in prompt)
    h.test_result("T9: Nick does not see the 'touches' text", TOUCHES not in prompt)
    h.test_result("T9: Nick sees the open-work table", "| #12 | %s |" % OLD["in-flight"]["says"] in prompt)
    stamp = "Open issues and pull requests as of %s UTC" % saved["snapshot"]["made_at"]
    h.test_result("T9: the table carries its timestamp", stamp in prompt, stamp)


# ---- T10: a moved merge-base or a changed plan runs the scouts again -----------------------------
def t10_base_merged():
    box = Box()
    run_plan(box, scouts())
    box.advance_base(merge=True)
    answers(scouts(NEW))
    run_review(box)
    h.test_result("T10 (base merged): three new scout calls", len(scout_calls()) == 6, str(len(scout_calls())))
    h.test_result("T10 (base merged): Nick is told what changed and why",
                  "Changed since the earlier scout run (base-moved)" in nick_prompt())


def t10_base_not_merged():
    box = Box()
    run_plan(box, scouts())
    box.advance_base(merge=False)
    answers(scouts(NEW))
    run_review(box)
    h.test_result("T10 (base advanced, not merged): no new scout call", len(scout_calls()) == 3,
                  str(len(scout_calls())))


def t10_plan_changed():
    from scripts.flow3 import north_star

    box = Box()
    run_plan(box, scouts())
    syn = box.flow.data("plan").get("syn")
    questions.amend_plan_interfaces(box.ctx, "implement", {"id": "Q1", "decision": "What shape is the thing?"},
                                    Answer("Q1", "accept", "a list", "human", shape="thing() -> list"))
    h.test_result("T10 (plan changed): the addendum is on the plan and syn is untouched",
                  len(box.flow.data("plan")["plan"]["interfaces"]) == 1 and box.flow.data("plan").get("syn") == syn)
    answers(scouts(NEW))
    run_review(box)
    h.test_result("T10 (plan changed): three new scout calls", len(scout_calls()) == 6, str(len(scout_calls())))
    prompt = nick_prompt()
    heading = "Changed since the earlier scout run (plan-changed)"
    h.test_result("T10 (plan changed): Nick's prompt has the changed section", heading in prompt)
    section = prompt[prompt.find(heading):] if heading in prompt else ""
    changed = north_star.changes(north_star.load_state(box.ctx))
    for lens in LENSES:
        diff = changed.get(lens) or {}
        h.test_result("T10 (plan changed): %s has the new and the gone entry" % lens,
                      [e.get("says") for e in diff.get("new") or []] == [NEW[lens]["says"]]
                      and [e.get("says") for e in diff.get("gone") or []] == [OLD[lens]["says"]], repr(diff))
        h.test_result("T10 (plan changed): the section shows the %s entries" % lens,
                      NEW[lens]["says"] in section and OLD[lens]["says"] in section)
    run_review(box)
    h.test_result("T10 (plan changed): a second round with no further change makes no scout call",
                  len(box.flow.data("review")["rounds"]) == 2 and len(scout_calls()) == 6, str(len(scout_calls())))


# ---- T11: no plan results, and a lens that was blind ---------------------------------------------
def t11_no_plan_results():
    box = Box()
    no_plan_stage(box, scouts())
    run_review(box)
    h.test_result("T11 (no plan results): one call per lens",
                  sorted(c["label"] for c in scout_calls()) == sorted(LENSES),
                  repr([c["label"] for c in scout_calls()]))


def blind_after_plan():
    box = Box()
    run_plan(box, [scout("adrs"), scout("in-flight")] + failing("docs"))
    assert len(scout_calls()) == 3, "expected three scout calls in the plan stage, got %d" % len(scout_calls())
    return box


def t11_retry_succeeds():
    box = blind_after_plan()
    answers([scout("docs")])
    run_review(box)
    added = [c["label"] for c in scout_calls()[3:]]
    h.test_result("T11 (retry succeeds): exactly one call, for the blind lens", added == ["docs"], repr(added))
    prompt = nick_prompt()
    h.test_result("T11 (retry succeeds): Nick reads the lens and is not told it is blind",
                  OLD["docs"]["says"] in prompt and blind_line("docs") not in prompt)
    h.test_result("T11 (retry succeeds): the merge gate raises nothing", GATE_TITLE not in mergegate.screen(box.ctx))


def t11_fails_twice():
    box = blind_after_plan()
    journal = box.flow.path / "journal.md"
    before = len(read(journal))
    answers(failing("docs", 4))
    res = run_review(box)
    added = [c["label"] for c in scout_calls()[3:]]
    h.test_result("T11 (fails twice): two calls, for the blind lens", added == ["docs", "docs"], repr(added))
    h.test_result("T11 (fails twice): the flow continues", res.kind == "done", repr(res))
    h.test_result("T11 (fails twice): Nick's prompt has the blind line", blind_line("docs") in nick_prompt())
    for name, text in (("journal", read(journal)[before:]), ("review step record", review_record(box))):
        h.test_result("T11 (fails twice): the %s mentions it" % name,
                      "docs" in text and ("blind" in text.lower() or "could not" in text.lower()), text)
    screen = mergegate.screen(box.ctx)
    section = screen.split(GATE_TITLE, 1)[1] if GATE_TITLE in screen else ""
    h.test_result("T11 (fails twice): the merge gate lists the lens", "docs" in section.split("\n\n")[0], screen)


# ---- T12: unusable saved state, and a panel without Nick -----------------------------------------
def put_state(box, value):
    """Overwrite the saved 'north_star' key where it is kept."""
    if box.flow.get("north_star") is not None:
        box.flow.set("north_star", value)
    else:
        box.flow.set_data("north_star", value)


def t12_unusable_state():
    from scripts.flow3 import north_star

    cases = {
        "corrupt, not a mapping": lambda good: "garbage",
        "corrupt, wrong shape": lambda good: {"version": 1, "lenses": "garbage"},
        "old version": lambda good: dict(good, version=0),
    }
    for name, spoil in cases.items():
        box = Box()
        run_plan(box, scouts())
        good = north_star.load_state(box.ctx)
        assert good.get("version") == 1, "the plan stage saved no version 1 state: %r" % good
        put_state(box, spoil(good))
        h.test_result("T12 (%s): the state loads as missing" % name, north_star.load_state(box.ctx) == {},
                      repr(north_star.load_state(box.ctx)))
        answers(scouts())
        res = run_review(box)
        h.test_result("T12 (%s): review runs all three scouts again" % name,
                      res.kind == "done" and len(scout_calls()) == 6, str(len(scout_calls())))


def t12_panel_without_nick():
    box = Box()
    no_plan_stage(box, scouts())
    before = runs()
    saved = (review.ALWAYS_PROMOTED, review.FOLLOW_UP_ALWAYS)
    review.ALWAYS_PROMOTED = tuple(n for n in saved[0] if n != NICK)
    review.FOLLOW_UP_ALWAYS = tuple(n for n in saved[1] if n != NICK)
    try:
        run_review(box)
    finally:
        review.ALWAYS_PROMOTED, review.FOLLOW_UP_ALWAYS = saved
    h.test_result("T12 (no Nick): Nick was not on the panel",
                  not any(c["label"] == NICK for c in invocations()))
    h.test_result("T12 (no Nick): no scout call", not scout_calls(), str(len(scout_calls())))
    h.test_result("T12 (no Nick): the snapshot script did not run", runs() == before, repr((before, runs())))
    # The same round with Nick on the panel does both, so the checks above are not empty.
    control = Box()
    no_plan_stage(control, scouts())
    before = runs()
    run_review(control)
    h.test_result("T12 (with Nick): the scouts and the snapshot script run",
                  len(scout_calls()) == 3 and runs() > before, repr((len(scout_calls()), before, runs())))


for case in (t9, t10_base_merged, t10_base_not_merged, t10_plan_changed, t11_no_plan_results,
             t11_retry_succeeds, t11_fails_twice, t12_unusable_state, t12_panel_without_nick):
    try:
        case()
    except Exception as exc:  # noqa: BLE001 - report it and run the other cases
        h.test_result("%s ran to the end" % case.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
