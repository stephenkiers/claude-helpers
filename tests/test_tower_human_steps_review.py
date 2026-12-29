#!/usr/bin/env python3
"""Regression tests for Tower's human-steps review fixes: repeated-step ids, and the limits on the checklist
refresh and the steps resume. Temporary homes and a fake gateway; no network."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-steps-review-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, human_steps as hs  # noqa: E402
from scripts.flow3.provider import Issue  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, StageResult  # noqa: E402
from scripts.tower import commands, flow3cli, heals, needs, reader  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower human steps: review fixes")


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


def repeated_step_ids():
    step = hs.step_id("Create the key", None, "before_build") + "-2"
    for kind, payload in (("step_done", {"step": step}), ("step_drop", {"step": step, "reason": "no"}),
                          ("step_reopen", {"step": step}), ("step_confirm", {"keep": [step], "build": "build"})):
        repo = "ids-%s" % kind
        try:
            commands.submit(repo, kind, dict(payload, repo=repo, issue=1))
            error = ""
        except ValueError as exc:
            error = str(exc)
        check("%s accepts a repeated step's id" % kind, not error and len(commands.pending(repo)) == 1, error)


class Gateway:
    """Every call runs and fails."""

    def __init__(self, **extra):
        self.calls = []
        self.extra = extra

    def _res(self, name, issue):
        self.calls.append((name, issue))
        return dict({"argv": [name], "exit": 1, "stdout": "", "stderr": "", "dry_run": False}, **self.extra)

    def step_sync(self, repo, issue):
        return self._res("step_sync", issue)

    def drive_answered(self, repo, issue, priority=None):
        return self._res("drive_answered", issue)

    def resume(self, repo, issue, priority=None, *, auto=False):
        return self._res("resume", issue)


def failed_refresh_stops_the_rest():
    for label, extra in (("a failure", {}), ("a timeout", {"timed_out": True})):
        gw = Gateway(**extra)
        heals._refresh_steps("r", {}, [{"issue": 1}, {"issue": 2}], lambda item: True, gw,
                             datetime.now(timezone.utc), False)
        check("%s stops the remaining refreshes" % label, len(gw.calls) == 1, gw.calls)


def resume_is_limited():
    repo, gw = "cap", Gateway()
    flow = FlowDir.create(repo, 1, "Errand ticket", TMP / repo)
    body = "Wire up payments.\n\n## Human steps\n- [ ] Create the project\n- [ ] Turn on billing (before merge)\n"
    hs.sync(flow, Issue(number=1, title="Errand ticket", body=body, state="open", depends_on=()))

    def worktree(f):
        return StageResult("needs_human" if hs.enter_gate(f, "before_build") else "done")

    engine.run_flow(flow, Event("start"), {"worktree": worktree}, lambda f: f)
    hs.complete(flow, hs.load(flow).steps[0].id, None, now=datetime.now(timezone.utc).isoformat())
    start = datetime.now(timezone.utc) + timedelta(hours=1)

    def tick(seconds):
        heals.run(repo, reader.snapshot(repo), [{"issue": 1, "state": "launched"}], gw,
                  start + timedelta(seconds=seconds), False, 10)

    def sends():
        return sum(1 for c in gw.calls if c[0] == "drive_answered")

    tick(0)
    check("an open before-merge step does not hold the resume", sends() == 1, gw.calls)
    tick(1)
    check("a failed resume is not retried at once", sends() == 1, gw.calls)
    for k in range(1, 6):
        tick(k * (heals.ANSWERED_GRACE_SECS + 1))
    doc = json.loads((Path(os.environ["TOWER_HOME"]) / repo / "heals.json").read_text())
    check("after MAX_ANSWERED failed tries it is listed stalled",
          sends() == heals.MAX_ANSWERED and 1 in doc.get("stalled", []), (gw.calls, doc))


def put_away_says_why():
    got = needs.put_away("human_steps", {"issue": 1}, "r")
    check("a flow waiting on steps with no summary says why it can't be put away",
          got["can"] is False
          and got["why"] == "flow3 did not say what would be dropped, so review it from the command line.", got)
    info = {"status": "waiting_human", "steps": [{"id": "s1", "text": "Create the project"}], "token": "0a1b2c3d4e5f"}
    got = needs.put_away("human_steps", {"issue": 1, "put_away_info": info}, "r")
    check("a flow waiting on steps can be put away, and shows the steps it drops",
          got["can"] is True and got["why"] == "" and got["drops"] == info, got)


def corrupt_record_is_named_not_hidden():
    # F12: a corrupt human steps record shows as its own error, never as an unreadable flow or a bad state.json.
    from scripts.flow3 import inbox
    flow = FlowDir.create("corrupt-repo", 5, "Corrupt record", TMP)
    hs.sync(flow, Issue(number=5, title="Corrupt record", body="## Human steps\n- [ ] Create the key\n", state="open", depends_on=()))

    def corrupt(doc):
        doc["data"][hs.KEY]["steps"] = "garbage"

    flow.update(corrupt)
    import dataclasses
    flow.set_flow_state(dataclasses.replace(flow.flow_state(), status="waiting_human"))
    snap = reader.snapshot("corrupt-repo")
    rows = [r for r in snap["flows"] if r.get("issue") == 5]
    check("the flow keeps its row (not an unreadable flow)",
          len(rows) == 1 and not rows[0].get("unreadable") and rows[0].get("status") == "waiting_human", rows)
    waiting = [i for i in snap["human_steps"] if i.get("issue") == 5]
    err = str((waiting[0].get("steps") or {}).get("error")) if waiting else ""
    check("it is listed as a steps item that names the human steps record",
          len(waiting) == 1 and "human steps record" in err and not waiting[0].get("ready"), waiting)
    check("the item says nothing about state.json", "state.json" not in err, err)
    check("steps_view of a corrupt record is an error line, not an exception",
          "human steps record" in str((inbox.steps_view(flow) or {}).get("error")))


def step_prompt_checks_the_step_id():
    # F21: the prompt endpoint takes only a real step id, so a leading dash never reaches the CLI.
    from scripts.tower import server as tower_server
    app = tower_server.TowerApp(8789, dist_dir=TMP / "nodist")
    hdr = {"Host": "127.0.0.1:8789", "X-Tower-Token": app.token}
    (TMP / "tower" / "prompt-repo").mkdir(parents=True, exist_ok=True)
    (TMP / "tower" / "prompt-repo" / "control.json").write_text("{}")
    for bad in ("--help", "-x", "abc", "ZZZZZZZZZZ", hs.step_id("a", "b", "before_build") + "-99999"):
        status, _, body = app.handle("GET", "/api/step-prompt?repo=prompt-repo&issue=3&step=" + bad, hdr, b"")
        check("step id %r is refused with 400 'invalid step id'" % bad,
              status == 400 and b"invalid step id" in body, (status, body[:80]))


def locked_step_refusal_reaches_the_receipt():
    """Ruling 5: the before-merge lock is the CLI's refusal; Tower must show its words, not a bare exit code."""
    def runner(argv, stdin_bytes, env, timeout, cwd):
        return (1, "", hs.LOCKED_MESSAGE + "\n")

    repo = "locked-repo"
    orch = Orchestrator(repo, TMP / "repos" / repo, flow3cli.Gateway(dry_run=False, runner=runner), {"max_running": 0})
    out = orch._step_command("c1", "step_done", {"repo": repo, "issue": 5, "step": "abc123def456"})
    receipt = json.loads((orch.dir / "receipts" / "c1.json").read_text())
    check("a locked step's refusal is an error that carries the CLI's words",
          out["ok"] is False and hs.LOCKED_MESSAGE in (out["error"] or "") and receipt["status"] == "error"
          and hs.LOCKED_MESSAGE in (receipt["error"] or ""), (out["error"], receipt))


for scenario in (repeated_step_ids, failed_refresh_stops_the_rest, resume_is_limited, put_away_says_why,
                 corrupt_record_is_named_not_hidden, step_prompt_checks_the_step_id, locked_step_refusal_reaches_the_receipt):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenarios
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
