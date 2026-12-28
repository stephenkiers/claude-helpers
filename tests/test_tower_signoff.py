#!/usr/bin/env python3
"""#1290 in Tower: the issues flow3 wants to file reach the merge gate and a stop, and the answers reach flow3."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-signoff-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _template_repo import seeded_repo  # noqa: E402
from _test_harness import Harness  # noqa: E402
from scripts.flow3 import context, followups, inbox, record, repoconfig, signoff  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from scripts.tower import commands, needs, reader, tickets  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower sign-off")


def refused(kind, payload):
    try:
        commands.validate(kind, payload)
    except ValueError as exc:
        return str(exc)
    return ""


# ---- commands ----
ALL = {"f1": "now", "f2": "blocked", "f3": "later", "f40": "leave"}
h.test_result("merge and signoff take a choice for each item",
              refused("merge", {"issue": 1, "action": "merge", "followups": ALL}) == ""
              and refused("signoff", {"issue": 1, "followups": ALL}) == "")
for bad in ({}, [], "f1=now", {"f1": "file_it"}, {"f1": None}, {"x1": "now"}, {"f1 --stop": "now"}, {"f1\n": "now"}):
    h.test_result("bad followups refused: %r" % (bad,),
                  bool(refused("signoff", {"issue": 1, "followups": bad}))
                  and bool(refused("merge", {"issue": 1, "action": "merge", "followups": bad})))
h.test_result("followups go only with the action merge",
              "merge" in refused("merge", {"issue": 1, "action": "stop", "followups": {"f1": "now"}}))
h.test_result("signoff needs its answers", bool(refused("signoff", {"issue": 1})))

# ---- gateway ----
seen = []


def runner(argv, stdin, env, timeout, cwd):
    seen.append((argv[3:], timeout))
    return 0, "", ""


gw = Gateway(dry_run=False, runner=runner, timeout=7.0, answer_timeout=70.0)
gw.merge("alpha", 5, "merge", "", expect_head="abc1234", followups={"f1": "blocked", "f2": "leave"})
gw.merge("alpha", 5, "merge", "")
gw.signoff("alpha", 5, {"f1": "blocked"})
h.test_result("answers become --followup flags, with the long limit because filing calls GitHub", seen == [
    (["merge", "5", "--repo", "alpha", "--merge", "--expect-head=abc1234", "--followup=f1=blocked",
      "--followup=f2=leave"], 70.0),
    (["merge", "5", "--repo", "alpha", "--merge"], 7.0),
    (["signoff", "5", "--repo", "alpha", "--followup=f1=blocked"], 70.0)], repr(seen))
try:
    gw.merge("alpha", 5, "stop", "", followups={"f1": "now"})
    h.test_result("the gateway refuses answers with a stop", False)
except ValueError:
    h.test_result("the gateway refuses answers with a stop", len(seen) == 3)


# ---- a flow with one item, at the gate and stopped ----
def make(issue, status, stage, stop=None, items=1):
    origin, clone = TMP / ("o%d.git" % issue), TMP / ("c%d" % issue)
    head = seeded_repo(TMP, origin, clone, {"README.md": "hi\n"})
    outside = repoconfig.external_config_file(clone)
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("provider: local\ncheck: {full: 'true'}\n")
    flow = FlowDir.create("alpha", issue, "Ticket %d" % issue, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("ship", {"head": head})
    flow.set_flow_state(FlowState(stage=stage, status=status, stop=stop))
    if stop is not None:
        record.write_stop(flow, stop)
    ctx = context.build(flow)
    for n in range(items):
        signoff.add(ctx, {}, followups.Finding("r0-%d" % n, "key%d" % n, "Title %d" % n, "Body", "", "found",
                                               lambda: followups.NO_MATCH),
                    lambda: None, source="review", severity="high", files=["src/x.py"], why="Because.")
    return flow


gate = make(5, "merge_gate", "merge")
stopped = make(6, "stopped", "fix", make_stop("check", "the check failed", "fix", "resume 6"))
split = make(7, "stopped", "plan", make_stop("split", "split into #8", "plan", "resume 7"))
tickets.add("alpha", 12, title="Waits", requires=[5, 6])

recap = reader.merge_recap("alpha", gate.path.name)
h.test_result("the recap lists the item, its choices and who waits",
              [f["title"] for f in recap["followups"]] == ["Title 0"] and recap["followups"][0]["why"] == "Because."
              and [c["id"] for c in recap["followups"][0]["choices"]] == list(signoff.CHOICES)
              and recap["followups"][0]["choice"] is None and recap["waited_on_by"] == [12], repr(recap["followups"]))
h.test_result("the verdict says one waits for a yes",
              recap["level"] == "warn" and "1 issue waits for your yes." in recap["warnings"], repr(recap["warnings"]))
real = signoff.public_rows
signoff.public_rows = lambda flow: 1 / 0
try:
    broken = reader.merge_recap("alpha", gate.path.name)
finally:
    signoff.public_rows = real
h.test_result("a list that cannot be read is said, not hidden",
              "waiting for your yes" in " ".join(broken["warnings"]) and broken["followups"] == [], repr(broken["warnings"]))

NOW = datetime.now(timezone.utc)
snap = dict(inbox.collect("alpha"), repo="alpha", flows=[])
q = needs.queue({"alpha": snap}, {"alpha": []}, {}, NOW, 10)
by = {e["issue"]: e for e in q["top"]}
h.test_result("Needs you carries both on the gate, the stop and the split ticket",
              all(len(by[n]["followups"]) == 1 for n in (5, 6, 7)) and by[5]["waited_on_by"] == [12]
              and by[7]["waited_on_by"] == [], repr({k: v["followups"] for k, v in by.items()})[:300])

d6, d7 = reader.flow_detail("alpha", stopped.path.name)["stop"], reader.flow_detail("alpha", split.path.name)["stop"]
h.test_result("the ticket page's stop carries them too; a split ticket says what it waits for",
              len(d6["followups"]) == 1 and d6["waited_on_by"] == [12] and len(d7["followups"]) == 1
              and "yes" in str(d7["copy"]).lower() and d7["copy"] != d6["copy"], repr(d7["copy"]))


# ---- orchestrator ----
class Fake:
    dry_run = False

    def __init__(self, code=0, err=""):
        self.calls, self.code, self.err = [], code, err

    def _out(self):
        return {"argv": [], "exit": self.code, "stdout": "", "stderr": self.err, "dry_run": False}

    def signoff(self, repo, issue, answers):
        self.calls.append(("signoff", issue, answers))
        return self._out()

    def merge(self, repo, issue, action, notes, priority=None, **kw):
        self.calls.append((action, issue, kw))
        return self._out()


fake = Fake()
orch = Orchestrator("alpha", str(TMP / "c5"), fake, {"max_running": 1})
head = recap["head"]
one = orch._handle({"kind": "signoff", "payload": {"issue": 6, "followups": {"f1": "later"}}, "id": "aa01"})
two = orch._handle({"kind": "merge", "id": "aa02", "payload": {
    "issue": 5, "action": "merge", "head": head, "followups": {"f1": "blocked"}}})
three = orch._handle({"kind": "merge", "id": "aa03", "payload": {"issue": 5, "action": "stop"}})
h.test_result("the orchestrator hands the answers to flow3, and a stop carries none",
              one["ok"] and two["ok"] and three["ok"] and fake.calls == [
                  ("signoff", 6, {"f1": "later"}), ("merge", 5, {"expect_head": head, "followups": {"f1": "blocked"}}),
                  ("stop", 5, {})], repr((fake.calls, one, two, three)))
long = "refused: " + "f1 needs an answer. " * 40 + "END"
orch.gateway = Fake(1, long)
out = orch._handle({"kind": "signoff", "payload": {"issue": 6, "followups": {"f1": "later"}}, "id": "aa04"})
h.test_result("flow3's refusal reaches the person whole", not out["ok"] and long in str(out), str(out)[-200:])

h.summarize_and_exit()
