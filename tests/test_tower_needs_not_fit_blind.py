#!/usr/bin/env python3
"""T16: a not_fit flow reaches Tower's Needs You through the real detached path: the real CLI, engine and worktree
stage, the fake claude binary, then inbox.collect, reader.snapshot and needs.queue."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-needs-notfit-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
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

from scripts.flow3 import cli, detach, heal, inbox, questions, repoconfig, runner, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import StageResult  # noqa: E402
from scripts.tower import needs, reader  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Tower needs-you shows not_fit tickets")

YAML = 'provider: "local"\ncheck:\n  full: "true"\n'
ORIGIN, CLONE = TMP / "origin.git", TMP / "proj"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": YAML}, set_head=True)
repoconfig.external_config_file(CLONE).parent.mkdir(parents=True, exist_ok=True)
repoconfig.external_config_file(CLONE).write_text(YAML)
ISSUES = ORIGIN / "flow3" / "issues"
ISSUES.mkdir(parents=True)
REPO = repoconfig.repo_name(CLONE)

STAGES = {"worktree": worktree.run, "plan": lambda ctx: StageResult("needs_human")}
LAUNCHED = []
# A live pid, so a launched driver that has not run yet does not look dead.
detach.launch_detached = lambda args, log: LAUNCHED.append(list(args)) or os.getpid()


def call(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    old, sys.stdin = sys.stdin, io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue() + err.getvalue()


def drain():
    while LAUNCHED:
        call(LAUNCHED.pop(0))


def parked(n, kind):
    """File ticket `n` and run it detached, with the model calling it `kind`."""
    (ISSUES / ("%d.md" % n)).write_text("# Ticket %d\n\nLook into it.\n" % n)
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": [
        {"role": "suitability", "output": {"ticket_kind": kind, "reason": "Because.", "steps": []}}]}))
    call(["run", str(n), "--repo-root", str(CLONE), "--detach"])
    drain()


def seen(n):
    """What Tower and the inbox show for ticket `n`: (snapshot stops, flow rows, Needs You entries, inbox stops)."""
    snap = reader.snapshot(REPO)
    queued = needs.queue({REPO: snap}, {REPO: tickets.load(REPO)}, {}, datetime.now(timezone.utc), top=0,
                         with_entries=True)
    return tuple([x for x in xs if x.get("issue") == n]
                 for xs in (snap["stops"], snap["flows"], queued["entries"], inbox.collect(REPO)["stops"]))


def suit(items):
    return (items[0].get("suitability") or {}) if len(items) == 1 else {}


def test_judged_and_declined():
    rc, out = call(["doctor", "--repo-root", str(CLONE)])
    h.test_result("doctor passes in the sandbox", rc == 0, out)

    judged, declined = 11, 12
    parked(judged, "investigation")
    parked(declined, "unsure")
    cards = (questions.open_batch(FlowDir.find(REPO, declined)) or {}).get("cards") or [{}]
    call(["answer", str(declined), "--repo", REPO, "--wait"], stdin="%s: dont_build\n" % cards[0].get("id"))
    drain()

    sha = (FlowDir.find(REPO, judged).data("suitability") or {}).get("text_sha")
    want = {"state": "judged", "verdict": "not_fit", "ticket_kind": "investigation",
            "looks_like": "an investigation", "reason": "Because.", "suggestion": "/expert-spike",
            "copy_prompt": "/expert-spike %s#%d" % (REPO, judged), "text_sha": sha}
    stops, rows, entries, inboxed = seen(judged)
    h.test_result("T16 one Needs You entry for the investigation ticket, a not_fit stop",
                  len(entries) == 1 and entries[0]["kind"] == "problem" and entries[0]["cls"] == "not_fit"
                  and len(inboxed) == 1, "%r %r" % (entries, inboxed))
    h.test_result("T16 the Needs You entry carries the whole judged suitability",
                  bool(sha) and suit(entries) == want, "got %r, want %r" % (suit(entries), want))
    h.test_result("T16 the snapshot stop item and flow row carry the same suitability",
                  suit(stops) == want and suit(rows) == want, "%r %r" % (stops, rows))

    _, _, entries, _ = seen(declined)
    got = suit(entries)
    h.test_result("T16 a declined flow has one entry, state declined, with null looks_like and suggestion",
                  got.get("state") == "declined" and "looks_like" in got and got["looks_like"] is None
                  and "suggestion" in got and got["suggestion"] is None, repr(entries))

    for n in (judged, declined):
        (ISSUES / ("%d.closed" % n)).write_text("")
    for n, state in ((judged, "judged"), (declined, "declined")):
        _, _, entries, _ = seen(n)
        h.test_result("T16 the %s entry stays when the issue is closed" % state,
                      suit(entries).get("state") == state, repr(entries))


try:
    test_judged_and_declined()
except Exception as exc:  # report a crash as a failure
    h.test_result("test_judged_and_declined", False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
