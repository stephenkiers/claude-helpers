#!/usr/bin/env python3
"""Behaviour tests for the suitability check at the worktree stage: the real CLI, engine and worktree stage,
with a stub plan stage and the fake claude binary. One sandbox repo, two scenarios, a new ticket per case."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-suit-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT, LOG = TMP / "fake-script.json", TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)
os.environ.pop("FLOW3_STAGES", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import cli, context, detach, heal, human_steps, questions, repoconfig, runner, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import StageResult  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("flow3 worktree suitability")

YAML = 'provider: "local"\ncheck:\n  full: "true"\nquestions:\n  epic_answers: "apply"\n'
ORIGIN, CLONE = TMP / "origin.git", TMP / "proj"
seeded_repo(TMP, ORIGIN, CLONE, {
    ".claude/flow.yaml": YAML,
    "docs/principles.md": "# Goal\nA tool.\n\n## P-x: Build\nStatement: Always build the ticket.\n"
                          "Spirit: Ship.\nRevisit if: Never.\n"}, set_head=True)
repoconfig.external_config_file(CLONE).parent.mkdir(parents=True, exist_ok=True)
repoconfig.external_config_file(CLONE).write_text(YAML)
ISSUES = ORIGIN / "flow3" / "issues"
ISSUES.mkdir(parents=True)
REPO = repoconfig.repo_name(CLONE)

# The plan stage only parks, so a flow at stage "plan" got past the check and the worktree stage.
STAGES = {"worktree": worktree.run, "plan": lambda ctx: StageResult("needs_human")}

LAUNCHED = []
_gone = subprocess.Popen(["true"])
_gone.wait()


def record_launch(args, log):
    LAUNCHED.append(list(args))
    return _gone.pid


detach.launch_detached = record_launch


def call(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    old, sys.stdin = sys.stdin, io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue() + err.getvalue()


def script(*calls, default=None):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    doc = {"calls": list(calls)}
    if default is not None:
        doc["default"] = default
    SCRIPT.write_text(json.dumps(doc))


def says(kind, steps=()):
    return {"role": "suitability", "output": {"ticket_kind": kind, "reason": "Because.", "steps": list(steps)}}


def calls():
    return [json.loads(x) for x in LOG.read_text().splitlines()] if LOG.exists() else []


def roles():
    return [c["role"] for c in calls()]


_NUMBER = [10]


def ticket(body="Add the widget.\n"):
    _NUMBER[0] += 1
    (ISSUES / ("%d.md" % _NUMBER[0])).write_text("# Ticket %d\n\n%s" % (_NUMBER[0], body))
    return _NUMBER[0]


def close_as_merged(number):
    """Close the issue with a merged PR whose merge commit is on origin/main."""
    sha = subprocess.run(["git", "rev-parse", "origin/main"], cwd=str(CLONE), check=True, stdout=subprocess.PIPE,
                         universal_newlines=True).stdout.strip()
    pr = 9000 + number
    (ORIGIN / "flow3" / "prs").mkdir(exist_ok=True)
    (ORIGIN / "flow3" / "prs" / ("%d.json" % pr)).write_text(json.dumps(
        {"number": pr, "state": "merged", "branch": "dep-%d" % number, "base": "main", "title": "Dependency",
         "body": "Closes #%d" % number, "merge_sha": sha}))
    (ISSUES / ("%d.closed" % number)).write_text("")


def run(n, *flags):
    return call(["run", str(n), "--repo-root", str(CLONE), *flags])


def resume(n):
    return call(["resume", REPO, str(n)])


def flow(n):
    return FlowDir.find(REPO, n)


def card(n):
    batch = questions.open_batch(flow(n)) or {}
    found = [c for c in batch.get("cards") or [] if c.get("status") == "open"]
    return found[0] if len(found) == 1 else {}


def answer(n, text):
    return call(["answer", str(n), "--repo", REPO, "--wait"], stdin="%s: %s\n" % (card(n).get("id"), text))


def stop_class(n):
    stop = flow(n).flow_state().stop
    return stop.cls if stop else None


def state_of(n):
    return (flow(n).data("suitability") or {}).get("state")


def built(n):
    path = flow(n).get("worktree")
    return bool(path) and Path(str(path)).is_dir() and flow(n).flow_state().stage == "plan"


def git_view():
    return [subprocess.run(["git", "-C", str(CLONE), *args], check=True, capture_output=True, text=True).stdout
            for args in (["worktree", "list"], ["branch", "--list", "flow3/*"])]


def is_check_card(n):
    c = card(n)
    return (flow(n).flow_state().status == "waiting_human" and c.get("must_ask") is True
            and c.get("human_only") is True
            and sorted(o["id"] for o in c.get("options") or []) == ["build", "dont_build"])


def test_launch_and_verdicts():
    rc, out = call(["doctor", "--repo-root", str(CLONE)])
    h.test_result("doctor passes in the sandbox", rc == 0, out)

    # T4: run and run --detach each check once, with the body and a non-member comment
    for flags in ((), ("--detach",)):
        n = ticket("BODY-MARKER add a widget.\n")
        (ISSUES / ("%d.comments.json" % n)).write_text(json.dumps(
            [{"author": "mallory", "association": "none", "created": "2026-01-01", "body": "OUTSIDER-MARKER"}]))
        script(says("build"))
        LAUNCHED.clear()
        rc, out = run(n, *flags)
        for args in list(LAUNCHED):
            call(args)
        prompts = [c["prompt"] for c in calls()]
        h.test_result("T4 run %s: one suitability call with body and outsider comment, then a worktree" % (flags,),
                      roles() == ["suitability"] and "BODY-MARKER" in prompts[0] and "OUTSIDER-MARKER" in prompts[0]
                      and built(n), "%s %s" % (roles(), out))

    # T5: an investigation stops before anything is created; running it again unchanged does not re-check
    n = ticket()
    before = git_view()
    script(says("investigation"))
    rc, out = run(n)
    h.test_result("T5 stopped as not_fit after only the suitability call",
                  stop_class(n) == "not_fit" and roles() == ["suitability"], "%s %s %s" % (stop_class(n), roles(), out))
    h.test_result("T5 no worktree, no branch, no heal event",
                  git_view() == before and not [e for e in flow(n).events() if e.get("kind") == "heal"])
    run(n)
    h.test_result("T5 running the unchanged ticket again makes no second call",
                  roles() == ["suitability"] and stop_class(n) == "not_fit", str(roles()))

    # T10: a ticket filed the way a split files it is checked like any other
    parent = ticket()
    FlowDir.create(REPO, parent, "Parent", CLONE)
    child = context.build(flow(parent)).provider.create_issue("Split part", "Do the second half.")
    _NUMBER[0] = child
    script(says("build"))
    rc, out = run(child)
    h.test_result("T10 a split sub-ticket gets exactly one suitability call",
                  roles() == ["suitability"] and built(child), "%s %s" % (roles(), out))

    # T9: dependencies come first; a judged record with the same text is not judged again
    dep = ticket()
    n = ticket("Depends on: #%d\n" % dep)
    script(says("build"))
    run(n)
    h.test_result("T9 an unmerged dependency stops before any call",
                  stop_class(n) == "dependency" and roles() == [], "%s %s" % (stop_class(n), roles()))
    close_as_merged(dep)
    resume(n)
    h.test_result("T9 once merged, the check runs once", roles() == ["suitability"] and built(n), str(roles()))
    flow(n).set_data("worktree", {})
    worktree.run(context.build(flow(n)))
    h.test_result("T9 re-entry on a judged record makes no second call", roles() == ["suitability"], str(roles()))

    # T8: a flow from before the change (no record), stopped on a dependency, is never checked
    dep = ticket()
    n = ticket("Depends on: #%d\n" % dep)
    old = FlowDir.create(REPO, n, "Old flow", CLONE)
    old.set_data("suitability", {})
    script()
    resume(n)
    first = stop_class(n)
    close_as_merged(dep)
    rc, out = resume(n)
    h.test_result("T8 an old flow resumes with no suitability call",
                  first == "dependency" and built(n) and roles() == [], "%s %s %s" % (first, roles(), out))


def test_cards_and_failures():
    # T6: unsure and mixed park on one card; an epic ruling does not answer it
    first, second = ticket(), ticket()
    tickets.add(REPO, 500, "Epic", requires=[first, second], kind="epic")
    script(says("unsure"))
    run(first)
    h.test_result("T6 unsure parks on a build/dont_build card despite a matching principle", is_check_card(first),
                  str(card(first)))
    answer(first, "build")
    h.test_result("T6 Build it continues with no second call",
                  built(first) and roles() == ["suitability"] and state_of(first) == "overridden",
                  "%s %s" % (roles(), state_of(first)))
    script(says("mixed", [{"do": "ROTATE-THE-KEY", "bring_back": "the new key id", "when": "before_build"}]),
           default={"role": "epic_matcher", "output": {
               "ruling_id": "R1", "option_id": "build", "confidence": "high", "reason": "same"}})
    run(second)
    proposal = (human_steps.load(flow(second)).proposal or {})
    h.test_result("T6 mixed shows the steps panel listing the step, not answered by the epic",
                  flow(second).flow_state().status == "waiting_human"
                  and [(f["text"], f["asks"], f["when"]) for f in proposal.get("found", [])]
                  == [("ROTATE-THE-KEY", "the new key id", "before_build")],
                  str(proposal))
    human_steps.confirm(flow(second), keep=[s["id"] for s in proposal.get("found", [])], build="dont_build")
    resume(second)  # the panel's answer is only recorded; the flow carries on when it is resumed
    h.test_result("T6 Don't build it stops as not_fit, declined, with no worktree",
                  stop_class(second) == "not_fit" and state_of(second) == "declined"
                  and not flow(second).get("worktree"), "%s %s" % (stop_class(second), state_of(second)))

    n = ticket()
    script(says("unsure"))
    run(n)
    words = "it depends on what the team meant"
    script({"role": "voice", "output": {"directions": [], "answers": [
        {"question_id": card(n).get("id"), "option_id": "", "answer": words, "confidence": "high"}]}},
        says("unsure"))
    answer(n, words)
    h.test_result("T6 a written answer causes one more call and is neither yes nor no",
                  roles().count("suitability") == 1 and is_check_card(n) and not flow(n).get("worktree")
                  and state_of(n) != "declined", "%s %s" % (roles(), state_of(n)))

    for pick, new_kind in (("build", "investigation"), ("dont_build", "build")):
        n = ticket()
        script(says("unsure"))
        run(n)
        (ISSUES / ("%d.md" % n)).write_text("# Ticket %d\n\nEDITED-BODY text.\n" % n)
        script(says(new_kind))
        answer(n, pick)
        decided = built(n) if new_kind == "build" else (stop_class(n) == "not_fit" and not flow(n).get("worktree"))
        h.test_result("T6 an edit discards '%s': one new call on the new text decides" % pick,
                      roles() == ["suitability"] and "EDITED-BODY" in calls()[0]["prompt"] and decided,
                      "%s %s %s" % (roles(), stop_class(n), state_of(n)))

    # T7: a failed check asks the human; a usage limit is an ordinary stop
    for name, reply in (("api_error", {"mode": "api_error"}), ("invalid reply", {"output": {"ticket_kind": "banana"}})):
        n = ticket()
        script(default=reply)
        run(n)
        causes = [e.get("cause") for e in flow(n).events() if e.get("kind") == "suitability"]
        h.test_result("T7 %s gives an unsure card with cause check_failed" % name,
                      is_check_card(n) and "check_failed" in causes, "%s %s" % (causes, stop_class(n)))
    n = ticket()
    script(default={"mode": "limit"})
    os.environ["FLOW3_LIMIT_CEILING_SECS"] = "0"  # stop at once instead of waiting the limit out
    run(n)
    h.test_result("T7 a limit is a limit stop with no card", stop_class(n) == "limit" and card(n) == {},
                  "%s %s" % (stop_class(n), card(n)))
    script(says("build"))
    rc, out = resume(n)
    h.test_result("T7 resuming after the limit runs the check", roles() == ["suitability"] and built(n),
                  "%s %s" % (roles(), out))


for scenario in (test_launch_and_verdicts, test_cards_and_failures):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenario
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
