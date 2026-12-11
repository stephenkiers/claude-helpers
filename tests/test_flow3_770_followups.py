#!/usr/bin/env python3
"""
Follow-ups from #716 (#770): the one-attempt spec-file release, the resume notes, the card release and
the stop screen. Fake claude binary and fake stages only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import dataclasses
import io
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-770-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, context, engine, gitops, heal, questions, record, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix, implement, work  # noqa: E402
from scripts.flow3.types import Event, FlowStop, StageResult, make_stop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("flow3 #770 follow-ups")

SPEC = "tests/test_a.py"
DONE = {"status": "done", "summary": "did it"}
NOTE_STATE = ("note: this stop has no recorded worktree state, so resume cannot tell whether "
              "anything changed")
NOTE_NOTHING = ("note: --release released nothing: this stop names no files to release, so this runs as a "
                "plain resume")
RELEASE_ONLY = ("resume refused: --release applies only to a stop where the implement fixer is blocked "
                "on another file")
STAGE_NAMES = ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")
_counter = {"n": 0}


# -- sandbox (a copy of the minimal Box in test_flow3_implement.py) ------------------------------

def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


RUNNER_PY = '''
import sys
d = sys.argv[1]
which = sys.argv[2]
lines = []
try:
    lines = [x for x in open(d + "/" + which + "results").read().split("\\n") if x]
except OSError:
    pass
cur = lines.pop(0) if lines else "pass"
open(d + "/" + which + "results", "w").write("\\n".join(lines) + "\\n")
if cur == "pass":
    sys.exit(0)
print("FAILED tests/test_a.py::test_one - assert 1 == 2")
sys.exit(1)
'''


def mkplan(edits: Optional[List[Dict[str, str]]] = None, files: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
            "units": [{"id": "u1", "title": "first", "files": files or ["src/a.py"], "steps": ["write a"],
                       "acceptance": ["ac1"]}],
            "interfaces": [{"name": "f", "signature": "def f()", "file": "src/a.py"}],
            "test_spec": [{"id": "t1", "behaviour": "f works", "test_file": SPEC}],
            "untestable_reason": "", "existing_test_edits": edits or []}


class Box:
    """One sandbox: bare origin, clone (also the worktree), and a control dir for check and fake claude."""

    def __init__(self, name: str, plan: Optional[Dict[str, Any]] = None) -> None:
        self.name = name
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(RUNNER_PY)
        check = "python3 %s/check.py %s " % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: \"%s''\"" % check, "  full: \"%s''\"" % check,
               "  timeout_secs: 60", "  tests: \"%sspec {files}\"" % check,
               "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0", "protected_paths: [docs/]"]
        base = {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n",
                SPEC: "def test_one():\n    assert True\n", "tests/test_old.py": "def test_old():\n    assert 1\n"}
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        for rel, text in base.items():
            p = self.clone / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set("protected", [SPEC])
        self.flow.set_data("worktree", {"base_sha": gitops.head_sha(self.clone)})
        self.flow.set_data("plan", {"phase": "done", "plan": plan or mkplan()})
        self.flow.set_data("spec_tests", {"files": [SPEC], "commit": None, "skipped": ""})
        self.ctx = context.build(self.flow)

    def results(self, *lines: str) -> None:
        (self.ctl / "results").write_text("\n".join(lines) + "\n")

    def script(self, calls: List[Dict[str, Any]]) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        path.write_text(json.dumps({"calls": calls}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        os.environ["FLOW3_FAKE_LOG"] = str(self.ctl / ("log%d.jsonl" % _counter["n"]))
        limit = HOME / "limit.json"
        if limit.exists():
            limit.unlink()


def w(label: str, rel: str, text: str = "x = 1\n") -> Dict[str, Any]:
    return {"role": "implementer", "label": label, "write_files": {rel: text}, "output": DONE}


def blocked_fix(what: str = "cannot edit tests/test_a.py") -> Dict[str, Any]:
    return {"role": "fixer", "label": "fix-r1",
            "output": {"status": "blocked", "summary": "could not",
                       "blocked": {"reason": "The error is in a spec test.", "needs": "other_file", "what": what}}}


def script_blocked(b: Box, text: str = "x = 1\n") -> None:
    """The unit writes, the fast check is red, and the check fixer blocks on the spec file."""
    b.results("fail", "fail", "pass")
    b.script([w("unit-u1", "src/a.py", text), blocked_fix()])


def stages(calls: List[str], impl: Optional[Callable[[Any], StageResult]] = None) -> Dict[str, Any]:
    def mk(name: str) -> Callable[[Any], StageResult]:
        def fn(c: Any) -> StageResult:
            calls.append(name)
            if name == "implement" and impl is not None:
                return impl(c)
            return StageResult("done", {"fix_needed": False} if name == "review" else {})
        return fn
    return {s: mk(s) for s in STAGE_NAMES}


def blocked_impl(what: str) -> Callable[[Any], StageResult]:
    def impl(c: Any) -> StageResult:
        raise heal.blocked_stop(c, "implementer", {"status": "blocked", "reason": "cannot finish from here",
                                                   "blocked": {"needs": "other_file", "what": what}}, None, [])
    return impl


def stopped(name: str, impl: Callable[[Any], StageResult]) -> Box:
    b = Box(name)
    engine.run_flow(b.flow, Event("start"), stages([], impl), context.build)
    return b


def forget_state(b: Box) -> None:
    """Make the stop look like one written before head and tree were recorded."""
    state = b.flow.flow_state()
    old = dataclasses.replace(state.stop, head="", tree="")
    b.flow.set_flow_state(dataclasses.replace(state, stop=old))
    record.write_stop(b.flow, old)


def resume(b: Box, calls: List[str], *flags: str, impl: Optional[Callable[[Any], StageResult]] = None) -> Any:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(["resume", b.name, "1"] + list(flags), stages=stages(calls, impl), build_ctx=context.build)
    return rc, err.getvalue()


def nothing_released(flow: FlowDir) -> bool:
    return work.released_paths(flow) == [] and not work.resume_release_active(flow)


@contextlib.contextmanager
def captured_writes(seen: List[Dict[str, Any]]) -> Any:
    real = heal.write_call

    def fake(ctx: Any, spec: Any, allowed: Any, protected: Any, message: str, done_when: Any = None) -> Any:
        seen.append({"role": spec.role, "prompt": spec.prompt, "allowed": list(allowed),
                     "protected": list(protected)})
        return SimpleNamespace(output={}, session_id=None)

    heal.write_call = fake  # type: ignore[assignment]
    try:
        yield
    finally:
        heal.write_call = real  # type: ignore[assignment]


def protected_section(prompt: str) -> str:
    return prompt.split("## Protected paths", 1)[1].split("\n## ", 1)[0]


def open_card_id(flow: FlowDir) -> str:
    batch = questions.open_batch(flow)
    return str(batch["cards"][0]["id"]) if batch else ""


def run_stop(b: Box) -> Optional[FlowStop]:
    try:
        implement.run(b.ctx)
    except FlowStop as stop:
        return stop
    return None


def case(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


# -- T1, T2, T3: the fix stage's record and the release keys --------------------------------------

def t1() -> None:
    b = Box("t1")
    stage = fix._Stage(b.ctx, {"units": {}, "log": [], "attempt": 1})
    work.set_released(b.flow, [SPEC], owner="resume", role="implementer")
    stage.save()
    data = b.flow.data("fix_progress")
    h.test_result("T1 save keeps the resume release and its role",
                  data.get("resume_released") == [SPEC] and data.get("resume_released_role") == "implementer",
                  repr(data))
    allowed = work.allowed_with_released(b.ctx, ["src/a.py"], role="fixer")
    protected = work.protected_paths(b.ctx, role="fixer")
    h.test_result("T1 the implementer's release stays closed to the fixer after a save",
                  SPEC not in allowed and SPEC in protected, "%r %r" % (allowed, protected))


def t2() -> None:
    b = Box("t2")
    p = {"units": {}, "log": [], "attempt": 1, "released": [SPEC], "released_by": "fix",
         "resume_released": [SPEC], "resume_released_role": "implementer"}
    fix._Stage(b.ctx, p).save()
    data = b.flow.data("fix_progress")
    h.test_result("T2 save does not bring back release keys that storage no longer holds",
                  not any(k in data for k in ("resume_released", "resume_released_role", "released_by"))
                  and not data.get("released") and not work.resume_release_active(b.flow), repr(data))


def t3() -> None:
    b = Box("t3")
    b.flow.set_data("fix_progress", {"resume_released": [SPEC], "resume_released_role": "implementer"})
    b.flow.set_data("sendback", {"notes": "rename f", "handled": False})
    real = heal.write_call

    def halt(*a: Any, **k: Any) -> Any:
        raise FlowStop("runner", "halted by the test")

    heal.write_call = halt  # type: ignore[assignment]
    raised: Optional[BaseException] = None
    try:
        fix.run(b.ctx)
    except (FlowStop, KeyError) as exc:
        raised = exc
    finally:
        heal.write_call = real  # type: ignore[assignment]
    data = b.flow.data("fix_progress")
    h.test_result("T3 a record holding only release keys starts the fix stage fresh, with no KeyError",
                  isinstance(raised, FlowStop) and all(k in data for k in ("units", "log", "attempt"))
                  and data.get("resume_released") == [SPEC]
                  and data.get("resume_released_role") == "implementer", "%r %r" % (raised, data))


# -- T4 to T7: the resume notes -------------------------------------------------------------------

def t4() -> None:
    b = stopped("t4", blocked_impl("the worker needs a product decision"))
    forget_state(b)
    calls: List[str] = []
    rc, err = resume(b, calls, "--release")
    h.test_result("T4 --release with no state and no files prints both notes once, runs once, releases nothing",
                  rc == 0 and err.count(NOTE_STATE) == 1 and err.count(NOTE_NOTHING) == 1
                  and calls.count("implement") == 1 and nothing_released(b.flow)
                  and not any(e.get("kind") == "release" and e.get("paths") for e in b.flow.events()),
                  "rc=%s err=%r calls=%r" % (rc, err, calls))


def t5() -> None:
    b = stopped("t5", blocked_impl("cannot edit tests/test_a.py"))
    forget_state(b)
    calls: List[str] = []
    rc, err = resume(b, calls, "--release")
    released = [e for e in b.flow.events() if e.get("kind") == "release" and SPEC in (e.get("paths") or [])]
    h.test_result("T5 --release with no state but a named spec file prints only the state note and releases it",
                  rc == 0 and err.count(NOTE_STATE) == 1 and NOTE_NOTHING not in err and "implement" in calls
                  and bool(released), "rc=%s err=%r calls=%r" % (rc, err, calls))


def t6() -> None:
    b = stopped("t6a", blocked_impl("the worker needs a product decision"))
    (b.clone / "README.md").write_text("changed\n")
    # Committed: resume refuses a dirty worktree (#811), which is not what this case is about.
    sh(["git", "commit", "-qam", "hand edit"], b.clone)
    calls: List[str] = []
    rc, err = resume(b, calls, "--release")
    h.test_result("T6 --release naming no files on a changed worktree says it released nothing",
                  rc == 0 and err.count(NOTE_NOTHING) == 1 and NOTE_STATE not in err and "implement" in calls,
                  "rc=%s err=%r calls=%r" % (rc, err, calls))

    b = stopped("t6b", blocked_impl("cannot edit tests/test_a.py"))
    forget_state(b)
    rc, err = resume(b, [])
    h.test_result("T6 a plain resume of an old no-state stop prints only the state note, once",
                  rc == 0 and err.count(NOTE_STATE) == 1 and NOTE_NOTHING not in err, "rc=%s err=%r" % (rc, err))

    def limit(c: Any) -> StageResult:
        raise FlowStop("limit", "budget ceiling reached")

    b = stopped("t6c", limit)
    rc, err = resume(b, [], "--release")
    h.test_result("T6 --release on a limit stop is still refused", rc == 1 and RELEASE_ONLY in err,
                  "rc=%s err=%r" % (rc, err))


def t7() -> None:
    b = stopped("t7", blocked_impl("cannot edit tests/test_a.py"))
    forget_state(b)
    launched: List[Any] = []
    real = subprocess.Popen

    def popen(args: Any, *a: Any, **k: Any) -> Any:
        if "scripts.flow3" in list(args):  # the detached driver; git still runs for real
            launched.append(args)
            return SimpleNamespace(pid=4242)
        return real(args, *a, **k)

    subprocess.Popen = popen  # type: ignore[assignment,misc]
    try:
        rc, err = resume(b, [], "--detach")
    finally:
        subprocess.Popen = real  # type: ignore[misc]
    h.test_result("T7 resume --detach prints the no-state note to the caller and is not refused",
                  rc == 0 and NOTE_STATE in err and len(launched) == 1, "rc=%s err=%r %r" % (rc, err, launched))


# -- T8: end to end with the real implement stage -------------------------------------------------

def t8() -> None:
    b = Box("t8")
    seen: List[Any] = []

    def real_impl(c: Any) -> StageResult:
        try:
            return implement.run(c)
        finally:
            seen.append(c.flow.data("card_release"))

    script_blocked(b)
    action = engine.run_flow(b.flow, Event("start"), stages([], real_impl), context.build)
    h.test_result("T8 the blocked fixer parks the flow on the blocked-spec-files card",
                  action.kind == "park" and open_card_id(b.flow) == "blocked-spec-files",
                  "%s %s" % (action.kind, open_card_id(b.flow)))

    script_blocked(b, "x = 3\n")
    questions.apply_reply(b.ctx, "blocked-spec-files: release")
    action = engine.run_flow(b.flow, Event("answered"), stages([], real_impl), context.build)
    h.test_result("T8 the released attempt blocks again and the flow stops, with card_release set during it",
                  action.kind == "stop" and seen[-1] == {"files": [SPEC]}, "%s %r" % (action.kind, seen))
    disk = record.read_stop(b.flow) or {}
    stop = b.flow.flow_state().stop
    h.test_result("T8 the stop records the card release in stop.json and in the flow state",
                  disk.get("released") == [SPEC] and stop is not None and list(stop.released) == [SPEC],
                  "%r %r" % (disk.get("released"), stop))

    calls: List[str] = []
    rc, err = resume(b, calls, "--release")
    h.test_result("T8 a repeat --release on the unchanged worktree is refused and changes nothing",
                  rc == 1 and "the release already applied" in err and calls == [] and nothing_released(b.flow)
                  and (b.flow.path / "stop.json").exists() and b.flow.flow_state().status == "stopped",
                  "rc=%s err=%r calls=%r" % (rc, err, calls))

    (b.clone / "README.md").write_text("changed\n")
    # Committed: resume refuses a dirty worktree (#811), which is not what this case is about.
    sh(["git", "commit", "-qam", "hand edit"], b.clone)
    calls = []
    rc, err = resume(b, calls, "--release")
    h.test_result("T8 after a tracked edit the same resume runs the implement stage",
                  rc != 1 and "resume refused" not in err and "implement" in calls,
                  "rc=%s err=%r calls=%r" % (rc, err, calls))


# -- T9 to T12: roles at the call sites and in the prompts ----------------------------------------

EDIT_OLD = [{"file": "tests/test_old.py", "why": "the name changed"}]


def edits_call(name: str, role: str) -> Dict[str, Any]:
    b = Box(name, plan=mkplan(edits=EDIT_OLD))
    work.set_released(b.flow, [SPEC], owner="resume", role=role)
    seen: List[Dict[str, Any]] = []
    with captured_writes(seen):
        implement._Stage(b.ctx).edits()
    return seen[0]


def t9() -> None:
    got = edits_call("t9a", "implementer")
    h.test_result("T9 the test-edits call may edit a spec file released to the implementer",
                  SPEC in got["allowed"] and SPEC not in got["protected"], repr((got["allowed"], got["protected"])))
    got = edits_call("t9b", "fixer")
    h.test_result("T9 the test-edits call may not edit a spec file released to the fixer",
                  SPEC in got["protected"] and SPEC not in got["allowed"], repr((got["allowed"], got["protected"])))


def fix_code_call(name: str, role: str) -> Dict[str, Any]:
    b = Box(name)
    work.set_released(b.flow, [SPEC], owner="resume", role=role)
    stage = implement._Stage(b.ctx)
    seen: List[Dict[str, Any]] = []
    with captured_writes(seen):
        stage._fix_code(stage.plan["units"][0], "boom", "The code is wrong.")
    return seen[0]


def t10() -> None:
    got = fix_code_call("t10a", "fixer")
    h.test_result("T10 the code fixer may edit a spec file released to the fixer",
                  SPEC in got["allowed"] and SPEC not in got["protected"], repr((got["allowed"], got["protected"])))
    got = fix_code_call("t10b", "implementer")
    h.test_result("T10 the code fixer may not edit a spec file released to the implementer",
                  bool(got["allowed"]) and SPEC in got["protected"] and SPEC not in got["allowed"],
                  repr((got["allowed"], got["protected"])))


def t11() -> None:
    b = Box("t11", plan=mkplan(files=["src/a.py", SPEC], edits=[{"file": SPEC, "why": "w"}]))
    work.set_released(b.flow, [SPEC], owner="resume", role="implementer")
    plan = implement._Stage(b.ctx).plan
    h.test_result("T11 a released spec file is still dropped from the plan's unit files and test edits",
                  plan["units"][0]["files"] == ["src/a.py"] and plan["existing_test_edits"] == [], repr(plan))


def check_fixer_prompt(b: Box) -> str:
    seen: List[Dict[str, Any]] = []
    with captured_writes(seen):
        work.check_fixer(b.ctx, ["src/a.py"])(SimpleNamespace(mode="fast", trimmed="E741"), 1)  # type: ignore[arg-type]
    return protected_section(seen[0]["prompt"])


def t12() -> None:
    b = Box("t12a", plan=mkplan(edits=EDIT_OLD))
    work.set_released(b.flow, [SPEC], owner="resume", role="implementer")
    text = check_fixer_prompt(b)
    h.test_result("T12 the fixer prompt lists a file released to the implementer as protected",
                  "- " + SPEC in text, text)
    seen: List[Dict[str, Any]] = []
    with captured_writes(seen):
        implement._Stage(b.ctx).edits()
    text = protected_section(seen[0]["prompt"])
    h.test_result("T12 the implementer prompt does not list its own released file as protected",
                  SPEC not in text, text)
    b = Box("t12b")
    work.set_released(b.flow, [SPEC], owner="resume", role="fixer")
    text = check_fixer_prompt(b)
    h.test_result("T12 the fixer prompt does not list its own released file as protected", SPEC not in text, text)


# -- T13 to T15: how long a release lasts and what a stop records ---------------------------------

def t13() -> None:
    b = Box("t13a")
    script_blocked(b)
    first = implement.run(b.ctx)
    assert first.kind == "needs_human" and open_card_id(b.flow) == "blocked-spec-files"
    ask = {"id": "q-park", "question": "Which name?", "context": "Naming a helper in src/a.py.",
           "options": [{"id": "a", "label": "Name A", "consequence": "Uses A."},
                       {"id": "b", "label": "Name B", "consequence": "Uses B."}],
           "recommended": "a", "kind": "risk", "reversible": True, "risk": "Picking wrong renames a public helper."}
    b.script([{"role": "implementer", "label": "unit-u1",
               "output": {"status": "needs_answers", "summary": "asking", "questions": [ask]}}])
    questions.apply_reply(b.ctx, "blocked-spec-files: release")
    second = implement.run(b.ctx)
    assert second.kind == "needs_human" and open_card_id(b.flow) == "q-park"
    b.results("fail", "fail", "pass")
    b.script([w("unit-u1-answers", "src/a.py", "x = 4\n"), blocked_fix()])
    questions.apply_reply(b.ctx, "q-park: a")
    stop = run_stop(b)
    h.test_result("T13 a released attempt that parked and blocks again is a stop with no new card, release ended",
                  stop is not None and open_card_id(b.flow) != "blocked-spec-files"
                  and not work.resume_release_active(b.flow),
                  "%s card=%s %r" % (stop, open_card_id(b.flow), b.flow.data("fix_progress")))

    b = Box("t13b")
    work.set_released(b.flow, [SPEC], owner="resume", role="fixer")
    script_blocked(b)
    stop = run_stop(b)
    h.test_result("T13 with a resume release active at entry, a spec-file block is a stop, not a card",
                  stop is not None and open_card_id(b.flow) == "", "%s card=%s" % (stop, open_card_id(b.flow)))


def t14() -> None:
    b = Box("t14")
    work.set_released(b.flow, [SPEC], owner="resume", role="fixer")
    active: List[bool] = []

    def impl(c: Any) -> StageResult:
        active.append(work.resume_release_active(c.flow))
        return implement.run(c)

    script_blocked(b)
    action = engine.run_flow(b.flow, Event("start"), stages([], impl), context.build)
    h.test_result("T14 a release left by a killed attempt is swept, and the new attempt parks on the card",
                  active == [False] and action.kind == "park" and open_card_id(b.flow) == "blocked-spec-files",
                  "%r %s %s" % (active, action.kind, open_card_id(b.flow)))


def t15() -> None:
    other = "tests/test_old.py"
    b = Box("t15a")
    b.flow.set("protected", [SPEC, other])
    engine.run_flow(b.flow, Event("start"), stages([], blocked_impl("cannot edit tests/test_a.py")),
                    context.build)

    def both(c: Any) -> StageResult:
        c.flow.set_data("card_release", {"files": [other]})
        return blocked_impl("cannot edit tests/test_a.py")(c)

    rc, err = resume(b, [], "--release", impl=both)
    got = (record.read_stop(b.flow) or {}).get("released")
    h.test_result("T15 an attempt with a resume and a card release records both, the resume one first",
                  rc == 2 and got == [SPEC, other], "rc=%s err=%r released=%r" % (rc, err, got))

    b = Box("t15b")
    engine.run_flow(b.flow, Event("start"), stages([], lambda c: StageResult("needs_human")), context.build)
    b.flow.set_data("fix_progress", {"released": [SPEC], "released_by": "resume"})
    engine.run_flow(b.flow, Event("answered"), stages([], blocked_impl("cannot edit tests/test_a.py")),
                    context.build)
    stop = b.flow.flow_state().stop
    h.test_result("T15 a legacy resume release never records '(release)' and is ended afterwards",
                  stop is not None and "(release)" not in stop.released
                  and not work.resume_release_active(b.flow), repr(stop))


# -- T16: the stop screen -------------------------------------------------------------------------

def screen_for(name: str, stage: str, released: List[str]) -> str:
    b = Box(name)
    stop = make_stop("implement", "the fixer is blocked", stage, "resume-cmd %s" % name,
                     blocked={"needs": "other_file", "what": SPEC, "said": "stuck", "role": "fixer",
                              "files": [SPEC]},
                     worktree=str(b.clone), head=gitops.head_sha(b.clone),
                     tree=gitops.worktree_fingerprint(b.clone), released=released)
    b.flow.set_flow_state(dataclasses.replace(b.flow.flow_state(), stage=stage, status="stopped", stop=stop))
    record.write_stop(b.flow, stop)
    return record.stop_screen(b.flow)


def t16() -> None:
    text = screen_for("t16a", "implement", [])
    h.test_result("T16 an unreleased implement stop offers the --release command",
                  "Release:   resume-cmd t16a --release" in text, text)
    text = screen_for("t16b", "implement", [SPEC])
    h.test_result("T16 a stop whose files were all released says already applied and offers no --release",
                  "already applied" in text and "resume-cmd t16b --release" not in text, text)
    text = screen_for("t16c", "fix", [])
    h.test_result("T16 a non-implement stop shows no Release line", "Release:" not in text, text)


for _name, _fn in (("T1", t1), ("T2", t2), ("T3", t3), ("T4", t4), ("T5", t5), ("T6", t6), ("T7", t7),
                   ("T8", t8), ("T9", t9), ("T10", t10), ("T11", t11), ("T12", t12), ("T13", t13),
                   ("T14", t14), ("T15", t15), ("T16", t16)):
    case(_name, _fn)

h.summarize_and_exit()
