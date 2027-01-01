#!/usr/bin/env python3
"""
A repair of a red full check at merge that changes a check file asks a person before the merge gate (#1509).

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_merge_repair_check_files.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-repaircheckfiles-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import check_files, context, engine, gitops, heal, mergegate, questions, repair_record, runner  # noqa: E402
from scripts.flow3 import stages  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import merge_repair  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 merge repair check files")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

# The repo's own check script, named by every check command. Red while the branch's x.txt is not "fixed".
CHECK_FILE = "scripts/check.py"
CHECK_PY = '''import sys
from pathlib import Path
x = Path("x.txt")
if x.exists() and x.read_text() != "fixed\\n":
    print("FAILED tests/test_own.py::test_one - assert 1 == 2")
    sys.exit(1)
'''
LOOSENED = CHECK_PY + "# changed by the repair\n"


def parked(name: str, writes: "Dict[str, str] | None" = None, run_cmd: str = "", flagged: str = CHECK_FILE,
           extra: "Dict[str, str] | None" = None) -> "tuple[FlowDir, Path, Dict[str, Any]]":
    """Merge a red ticket whose fixer also edits a check file; return the flow parked on its question."""
    cmd = "python3 " + CHECK_FILE
    yml = ["provider: local", "check:", "  fast: '%s'" % cmd, "  full: '%s'" % cmd,
           "  tests: '%s {files}'" % cmd, "  confirm_red: false", "  sweep_every: 0"]
    origin, clone, wt = TMP / (name + "-origin.git"), TMP / name, TMP / (name + "-wt")
    fresh_repo(TMP, origin, clone, dict({".claude/flow.yaml": "\n".join(yml) + "\n", CHECK_FILE: CHECK_PY,
                                         "tests/test_own.py": "# own\n"}, **(extra or {})), set_head=True)
    (origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
    (origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
    flow = FlowDir.create(name, 1, "Add feature X", clone)
    branch = "flow3/1-add-feature-x"
    gitops.create_worktree(clone, wt, branch, "origin/main")
    for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
        flow.set(key, value)
    (wt / "x.txt").write_text("x\n")
    gitops.commit_all(wt, "Issue #1: Add feature X")
    gitops.push(wt, branch)
    pr = context.build(flow).provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
    flow.set("pr", pr.number)
    flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X", "head": gitops.head_sha(wt)})
    flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "X", "files": ["x.txt"]}]}})
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    script = TMP / (name + "-script.json")
    script.write_text(json.dumps({"calls": [
        {"role": "fixer", "write_files": writes or {"x.txt": "fixed\n", CHECK_FILE: LOOSENED}, "run": run_cmd,
         "output": {"status": "done", "summary": "did it"}}]}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)

    run(flow, Event("merge_decision", decision="merge"))

    state = flow.flow_state()
    assert (state.stage, state.status) == ("merge_repair", "waiting_human"), state
    batch = questions.open_batch(flow)
    assert batch is not None and len(batch["cards"]) == 1, batch
    assert flagged in json.dumps(batch["cards"][0]), batch
    return flow, wt, batch["cards"][0]


def run(flow: FlowDir, event: Event) -> None:
    table = dict(stages.registry())
    table["ship"] = lambda ctx: StageResult("done", {})  # shipping again is not under test
    engine.run_flow(flow, event, table, context.build)


def reply(flow: FlowDir, card: Dict[str, Any], words: str) -> None:
    questions.apply_reply(context.build(flow), "%s: %s" % (card["id"], words))
    run(flow, Event("answered"))


def option(card: Dict[str, Any], word: str) -> str:
    found: List[str] = [o["id"] for o in card["options"]
                        if o["id"].lower().startswith(word) or o["label"].lower().startswith(word)]
    assert len(found) == 1, (word, card["options"])
    return found[0]


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T20 a repair that changes a check file asks first, and Allow leads to the merge gate")
def _allowed() -> None:
    flow, wt, card = parked("allow")
    reply(flow, card, option(card, "allow"))
    assert flow.flow_state().status == "merge_gate", flow.flow_state()
    assert (wt / CHECK_FILE).read_text() == LOOSENED


@case("T20 Undo, or an unclear answer, reverts the check file and stops as protected")
def _not_allowed() -> None:
    for name, words in (("undo", None), ("unclear", "hmm, hard to say either way")):
        flow, wt, card = parked(name)
        reply(flow, card, words or option(card, "undo"))
        state = flow.flow_state()
        assert state.status == "stopped" and state.stop is not None and state.stop.cls == "protected", (name, state)
        assert (wt / CHECK_FILE).read_text() == CHECK_PY, name
        assert gitops.git(["show", "HEAD:" + CHECK_FILE], wt).strip() == CHECK_PY.strip(), name
        assert (wt / "x.txt").read_text() == "fixed\n", "the undo took the code fix with it: " + name
        assert gitops.git(["show", "HEAD:x.txt"], wt) == "fixed", name


@case("a renamed check file is asked about, and Undo restores the old name and drops the new one")
def _renamed() -> None:
    flow, wt, card = parked("rename", writes={"x.txt": "fixed\n"}, run_cmd="mv conftest.py helpers.py",
                            flagged="conftest.py", extra={"conftest.py": "# conf\n"})
    reply(flow, card, option(card, "undo"))
    state = flow.flow_state()
    assert state.stop is not None and state.stop.cls == "protected", state
    assert (wt / "conftest.py").read_text() == "# conf\n" and not (wt / "helpers.py").exists()
    assert (wt / "x.txt").read_text() == "fixed\n"
    assert gitops.git(["show", "HEAD:conftest.py"], wt) == "# conf"
    assert gitops.git(["ls-tree", "--name-only", "HEAD", "--", "helpers.py"], wt) == ""
    assert gitops.git(["status", "--porcelain"], wt) == ""


@case("a check file a person committed while the card was open is left alone by Undo")
def _hand_commit_while_open() -> None:
    flow, wt, card = parked("handopen")
    by_hand = LOOSENED + "# by hand\n"
    (wt / CHECK_FILE).write_text(by_hand)
    gitops.commit_all(wt, "by hand")
    reply(flow, card, option(card, "undo"))
    state = flow.flow_state()
    assert state.stop is not None and state.stop.cls == "protected", state
    assert CHECK_FILE in state.stop.reason and "by hand" in state.stop.reason, state.stop.reason
    assert (wt / CHECK_FILE).read_text() == by_hand


@case("an Undo that fails to apply is not lost")
def _undo_fails() -> None:
    flow, wt, card = parked("undofail")
    questions.apply_reply(context.build(flow), "%s: %s" % (card["id"], option(card, "undo")))
    real = check_files._undo

    def broken(ctx: Any, files: List[str]) -> Any:
        raise gitops.GitError("index.lock exists")

    check_files._undo = broken  # type: ignore[assignment]
    try:
        check_files.settle(context.build(flow))
    except gitops.GitError:
        pass
    else:
        raise AssertionError("the failed undo was swallowed")
    finally:
        check_files._undo = real  # type: ignore[assignment]
    run(flow, Event("answered"))
    state = flow.flow_state()
    assert state.stop is not None and state.stop.cls == "protected", state
    assert (wt / CHECK_FILE).read_text() == CHECK_PY


@case("an Allow counts only for the head it was asked about")
def _approval_head() -> None:
    flow, wt, card = parked("head")
    reply(flow, card, option(card, "allow"))
    (wt / CHECK_FILE).write_text(LOOSENED + "# later\n")
    gitops.commit_all(wt, "a later change to the check file")
    asked: List[List[str]] = []
    real = check_files.ask

    def ask(ctx: Any, files: List[str]) -> StageResult:
        asked.append(files)
        return StageResult("needs_human", {})

    check_files.ask = ask  # type: ignore[assignment]
    try:
        merge_repair._green_end(context.build(flow))
    finally:
        check_files.ask = real  # type: ignore[assignment]
    assert asked == [[CHECK_FILE]], asked


def unit(name: str) -> "tuple[FlowDir, Path, Any]":
    """A repo with a flow and a ctx, no check run: the rounds are made by hand in round_of."""
    origin, clone = TMP / (name + "-origin.git"), TMP / name
    fresh_repo(TMP, origin, clone, {CHECK_FILE: CHECK_PY, "x.txt": "base\n", "conftest.py": "# conf\n"}, set_head=True)
    flow = FlowDir.create(name, 9, "Unit", clone)
    cfg = SimpleNamespace(commit_hooks=False, check_fast="python3 " + CHECK_FILE,
                          check_full="python3 " + CHECK_FILE, check_base="", check_tests="",
                          check_tests_by_pattern=(), base="main")
    return flow, clone, SimpleNamespace(flow=flow, worktree=clone, issue=9, cfg=cfg)


def round_of(flow: FlowDir, clone: Path, writes: Dict[str, str], pre: str, remove: List[str] = []) -> None:
    """Record a repair round from `pre` that writes and removes files and commits them."""
    for path in remove:
        (clone / path).unlink()
    for path, text in writes.items():
        (clone / path).write_text(text)
    gitops.commit_all(clone, "repair round")
    n = repair_record.begin_round(flow, pre)
    repair_record.end_round(flow, n, gitops.head_sha(clone), "green")


@case("Undo of a round that also fixed code keeps the code fix")
def _keeps_code() -> None:
    flow, clone, ctx = unit("keepcode")
    round_of(flow, clone, {"x.txt": "fixed\n", CHECK_FILE: LOOSENED}, gitops.head_sha(clone))
    undone, protected = check_files._undo(ctx, [CHECK_FILE])
    assert undone == [CHECK_FILE] and protected == [], (undone, protected)
    assert gitops.git(["show", "HEAD:x.txt"], clone) == "fixed"
    assert gitops.git(["show", "HEAD:" + CHECK_FILE], clone) == CHECK_PY.strip()


@case("Undo leaves a check file alone when a merge of main changed it after the round")
def _between_rounds() -> None:
    flow, clone, ctx = unit("between")
    round_of(flow, clone, {CHECK_FILE: LOOSENED}, gitops.head_sha(clone))
    by_main = CHECK_PY + "# main\n"
    (clone / CHECK_FILE).write_text(by_main)
    gitops.commit_all(clone, "merge of main")
    undone, protected = check_files._undo(ctx, [CHECK_FILE])
    assert undone == [] and protected == [CHECK_FILE], (undone, protected)
    assert (clone / CHECK_FILE).read_text() == by_main
    assert gitops.git(["show", "HEAD:" + CHECK_FILE], clone) == by_main.strip()


@case("a check file main changed, with no repair round touching it, is not asked about")
def _main_merged_no_round() -> None:
    flow, clone, ctx = unit("mainmerged")
    (clone / CHECK_FILE).write_text(LOOSENED)
    gitops.commit_all(clone, "main's change to the check file")
    asked: List[List[str]] = []
    real = check_files.ask

    def ask(_ctx: Any, files: List[str]) -> StageResult:
        asked.append(files)
        return StageResult("needs_human", {})

    check_files.ask = ask  # type: ignore[assignment]
    try:
        merge_repair._green_end(ctx)
    finally:
        check_files.ask = real  # type: ignore[assignment]
    assert asked == [], asked
    assert repair_record.load(flow)["phase"] == "repaired"
    assert gitops.git(["show", "HEAD:" + CHECK_FILE], clone) == LOOSENED.strip()


@case("Undo of a round that renamed a check file restores the old name, drops the new one, and commits")
def _rename_unit() -> None:
    flow, clone, ctx = unit("renameunit")
    round_of(flow, clone, {"helpers.py": "# conf\n"}, gitops.head_sha(clone), remove=["conftest.py"])
    undone, protected = check_files._undo(ctx, ["conftest.py"])
    assert sorted(undone) == ["conftest.py", "helpers.py"] and protected == [], (undone, protected)
    assert gitops.git(["show", "HEAD:conftest.py"], clone) == "# conf"
    assert gitops.git(["ls-tree", "--name-only", "HEAD", "--", "helpers.py"], clone) == ""
    assert gitops.git(["status", "--porcelain"], clone) == ""


@case("the files that decide how checks run are told apart from ordinary source")
def _which_files() -> None:
    cfg = SimpleNamespace(check_fast="python3 ./scripts/check.py", check_full="", check_base="", check_tests="",
                          check_tests_by_pattern=())
    checks_like = ["sub/conftest.py", "justfile", "pyproject.toml", ".github/workflows/x.yml", CHECK_FILE]
    assert check_files.changed(checks_like + ["src/app.py", "README.md"], cfg) == checks_like


@case("a script named only in pre_merge, install, or a check.tests command is a check file")
def _named_elsewhere() -> None:
    base = dict(check_fast="", check_full="", install="", pre_merge=(), check_tests="", check_tests_by_pattern=())
    cases = [
        ("pre_merge", dict(base, pre_merge=("sh scripts/pre-merge.sh",))),
        ("install", dict(base, install="bash scripts/install.sh")),
        ("check.tests single", dict(base, check_tests="python3 scripts/run_tests.py {files}")),
        ("check.tests mapping", dict(base, check_tests_by_pattern=(("*.py", "python3 scripts/mapped.py {files}"),))),
    ]
    named = ["scripts/pre-merge.sh", "scripts/install.sh", "scripts/run_tests.py", "scripts/mapped.py"]
    for label, fields in cases:
        cfg = SimpleNamespace(**fields)
        path = named[[c[0] for c in cases].index(label)]
        assert check_files.changed([path, "src/unrelated.py"], cfg) == [path], (label, path)


@case("Undo of a round that renamed one check file to another undoes both names once, with no leftover")
def _rename_both_check_files() -> None:
    origin, clone = TMP / "renameboth-origin.git", TMP / "renameboth"
    wf = ".github/workflows/"
    body = "name: a\non: push\n"
    fresh_repo(TMP, origin, clone, {wf + "a.yml": body, "x.txt": "base\n"}, set_head=True)
    flow = FlowDir.create("renameboth", 9, "Unit", clone)
    cfg = SimpleNamespace(commit_hooks=False, check_fast="", check_full="", check_base="", check_tests="",
                          check_tests_by_pattern=())
    ctx = SimpleNamespace(flow=flow, worktree=clone, issue=9, cfg=cfg)
    pre = gitops.head_sha(clone)
    gitops.git(["mv", wf + "a.yml", wf + "b.yml"], clone)
    gitops.commit_all(clone, "repair round renames a check file")
    n = repair_record.begin_round(flow, pre)
    repair_record.end_round(flow, n, gitops.head_sha(clone), "green")
    undone, protected = check_files._undo(ctx, [wf + "a.yml", wf + "b.yml"])
    assert sorted(undone) == [wf + "a.yml", wf + "b.yml"] and protected == [], (undone, protected)
    assert gitops.git(["show", "HEAD:" + wf + "a.yml"], clone) == body.strip()
    assert gitops.git(["ls-tree", "--name-only", "HEAD", "--", wf + "b.yml"], clone) == ""
    assert gitops.git(["status", "--porcelain"], clone) == ""


@case("a repair round that edits a script named only in merge.pre_merge asks the check-files card")
def _pre_merge_script() -> None:
    cmd = "python3 " + CHECK_FILE
    yml = ["provider: local", "check:", "  fast: '%s'" % cmd, "  full: '%s'" % cmd,
           "  tests: '%s {files}'" % cmd, "  confirm_red: false", "  sweep_every: 0",
           "merge:", "  pre_merge: ['sh scripts/pre-merge.sh']"]
    flow, wt, card = parked("premerge", writes={"x.txt": "fixed\n", "scripts/pre-merge.sh": "exit 0\n# loosened\n"},
                            flagged="scripts/pre-merge.sh",
                            extra={".claude/flow.yaml": "\n".join(yml) + "\n", "scripts/pre-merge.sh": "exit 0\n"})
    assert "scripts/pre-merge.sh" in json.dumps(card), card


h.summarize_and_exit()
