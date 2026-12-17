#!/usr/bin/env python3
"""The Flow v3 inbox: grouping, ordering, full cards, stops, totals (fake stages, no model calls)."""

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
TMP = Path(temp_dir(prefix="flow3-inbox-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")  # no personal principles file leaks in
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from _test_harness import Harness  # noqa: E402

from datetime import datetime, timedelta, timezone  # noqa: E402

from scripts.flow3 import cli, inbox, record, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGES = flow3_fake_stages.REGISTRY


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, with_config=True):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    if with_config:
        cfg = clone / ".claude" / "flow.yaml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n')
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 9):
        (issues / ("%d.md" % n)).write_text("# Ticket %d\n\nBody of %d.\n" % (n, n))
    return clone


def call(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue(), err.getvalue()


def plan(doc):
    PLAN.write_text(json.dumps(doc))


def flow_of(repo, issue):
    return FlowDir.find(repo, issue)


def status_of(repo, issue):
    return flow_of(repo, issue).flow_state().status


h = Harness("Flow v3 inbox")

proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
call(["doctor", "--repo-root", str(proj)])

h.test_result("an empty inbox says so", "Nothing is waiting for you." in inbox.render(inbox.collect(REPO)))

plan({"1": {"plan": {"mode": "needs_human"}}, "2": {"plan": {"mode": "stop"}}, "3": {"plan": {"mode": "needs_human"}},
      "4": {"plan": {"mode": "stop"}}})
call(["run", "1", "--repo-root", str(proj)])
call(["run", "2", "--repo-root", str(proj)])
call(["run", "3", "--repo-root", str(proj)])
call(["run", "4", "--repo-root", str(proj)])
plan({})
call(["run", "5", "--repo-root", str(proj)])  # straight to the merge gate
call(["run", "6", "--repo-root", str(proj)])

data = inbox.collect(REPO)
h.test_result("questions, merge gates and stops are grouped",
              [q["issue"] for q in data["questions"]] == [1, 3]
              and [g["issue"] for g in data["merge_gates"]] == [5, 6]
              and [s["issue"] for s in data["stops"]] == [2, 4], json.dumps({k: [x["issue"] for x in v] for k, v in data.items() if k in ("questions", "merge_gates", "stops")}))
h.test_result("each group is oldest first",
              all(g[i]["since"] <= g[i + 1]["since"] for g in (data["questions"], data["merge_gates"], data["stops"])
                  for i in range(len(g) - 1)))
text = inbox.render(data)
h.test_result("a question shows its whole card, not a pointer",
              "Ship the fake plan step for #1?" in text and "Go ahead" in text and "The flow continues" in text
              and "q-1-plan" in text and "answer 1" in text, text)
h.test_result("a stop shows class, reason, and the resume command",
              "class: runner" in text and "fake stop at plan for #2" in text
              and "python3 -m scripts.flow3 resume %s 2" % REPO in text, text)
h.test_result("a merge gate says how to see and decide it", "gate 5" in text and "merge 5 --merge" in text, text)
h.test_result("section headers carry counts", "QUESTIONS (2)" in text and "MERGE GATES (2)" in text and "STOPS (2)" in text)

# a stop with commits on the branch after it carries a stale-evidence note; an older or equal HEAD does not (#717)
class _FakeFlow:
    def __init__(self, worktree):
        self._wt = worktree

    def get(self, key, default=None):
        return self._wt if key == "worktree" else default


stale_wt = TMP / "stale-wt"
sh(["git", "init", "-q", str(stale_wt)], TMP)
sh(["git", "config", "user.name", "t"], stale_wt)
sh(["git", "config", "user.email", "t@example.invalid"], stale_wt)
(stale_wt / "f.txt").write_text("x\n")
sh(["git", "add", "-A"], stale_wt)
head_time = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
subprocess.run(["git", "commit", "-q", "-m", "c"], cwd=str(stale_wt), check=True,
               env={**os.environ, "GIT_COMMITTER_DATE": head_time.isoformat(), "GIT_AUTHOR_DATE": head_time.isoformat()})
fake = _FakeFlow(str(stale_wt))
h.test_result("a HEAD commit newer than the stop is stale",
              record.head_moved_since(fake, head_time - timedelta(hours=1)) is True)
h.test_result("a HEAD commit at the stop time or older is not stale",
              record.head_moved_since(fake, head_time) is False
              and record.head_moved_since(fake, head_time + timedelta(hours=1)) is False)
h.test_result("no worktree or no stop time is never stale",
              record.head_moved_since(_FakeFlow(""), head_time) is False and record.head_moved_since(fake, None) is False)
def _render_with_stale(flag):
    d = inbox.collect(REPO)
    for st in d["stops"]:
        st["stale"] = flag
    return inbox.render(d)


h.test_result("render notes new commits on a stale stop and not on a fresh one",
              "new commits since this stop" in _render_with_stale(True)
              and "new commits since this stop" not in _render_with_stale(False))

# a batch with every card answered but not yet driven is not shown as an open question card
flow3 = FlowDir.find(REPO, 3)
cli_rc = call(["answer", "3", "--repo", REPO, "--wait"], "q-3-plan: go\n")[0]
h.test_result("answered flows leave the question group", cli_rc == 0
              and [q["issue"] for q in inbox.collect(REPO)["questions"]] == [1])

# costs, totals, soft budget
f1 = FlowDir.find(REPO, 1)
f1.event("call", role="planner", cost_usd=1.25)
f1.event("call", role="planner", cost_usd=0.5)
f5 = FlowDir.find(REPO, 5)
f5.event("call", role="x", cost_usd=2.0)
f5.set("budget_soft_noted", True)
f5.event("budget_soft", soft_usd=5.0)
data = inbox.collect(REPO)
rows = {r["issue"]: r for r in data["flows"]}
h.test_result("flow rows carry cost, and the soft-budget flag",
              abs(rows[1]["cost_usd"] - 1.75) < 1e-6 and rows[5]["over_soft_budget"] and not rows[1]["over_soft_budget"])
h.test_result("today's total sums call costs from today", abs(data["today"]["cost_usd"] - 3.75) < 1e-6
              and data["today"]["flows"] == 2, str(data["today"]))
later = datetime.now(timezone.utc) + timedelta(days=2)
h.test_result("a different day has its own total", inbox.collect(REPO, now=later)["today"]["cost_usd"] == 0.0)
text = inbox.render(data)
h.test_result("the soft budget is noted without stopping anything", "over its soft budget of $5.00" in text, text)
h.test_result("elapsed time formats", inbox.fmt_secs(5) == "5s" and inbox.fmt_secs(600) == "10m"
              and inbox.fmt_secs(3 * 3600 + 300) == "3h05m")

# a flow that says running but has no process is called out
fl7 = FlowDir.create(REPO, 7, "Orphan", proj)
h.test_result("a running flow with no live process is flagged",
              "no live process" in inbox.render(inbox.collect(REPO)))
import fcntl  # noqa: E402
fd = os.open(str(fl7.path / ".run.lock"), os.O_WRONLY | os.O_CREAT)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
h.test_result("is_running sees a held run lock", inbox.is_running(fl7))
os.close(fd)
h.test_result("is_running is false once it is released", not inbox.is_running(fl7))

# cli: inbox --json and the repo filter
rc, out, err = call(["inbox", "--repo", REPO, "--json"])
doc = json.loads(out)
h.test_result("inbox --json is the same data", rc == 0 and [q["issue"] for q in doc["questions"]] == [1]
              and doc["stops"][0]["resume_command"].endswith("resume %s 2" % REPO), out[:200])
rc, out, err = call(["inbox"])
h.test_result("inbox with no --repo covers every repo", rc == 0 and "STOPS (2)" in out, out[:200])
other = make_repo("other")
call(["doctor", "--repo-root", str(other)])
call(["run", "1", "--repo-root", str(other)])
rc, out, err = call(["inbox", "--repo", repoconfig.repo_name(other), "--json"])
h.test_result("--repo narrows the inbox to one repo", json.loads(out)["stops"] == []
              and len(json.loads(out)["merge_gates"]) == 1, out[:200])
rc, out, err = call(["inbox", "--repo-root", str(other), "--json"])
h.test_result("--repo-root narrows the inbox to that checkout's repo", rc == 0 and json.loads(out)["stops"] == []
              and len(json.loads(out)["merge_gates"]) == 1, out[:200])
rc, out, err = call(["status", "--repo-root", str(other), "--json"])
h.test_result("--repo-root narrows status the same way", rc == 0 and len(json.loads(out)["flows"]) == 1, out[:200])
rc, out, err = call(["inbox"])
h.test_result("all-repos inbox sees both", "MERGE GATES (4)" in out, out)

# a reply on file that did not release a parked flow says why (#984)
from scripts.flow3 import voice  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

f1 = FlowDir.find(REPO, 1)


def _q1():
    return [q for q in inbox.collect(REPO)["questions"] if q["issue"] == 1][0]


h.test_result("a parked flow with no reply has an empty note", _q1()["note"] == "", _q1()["note"])

_real_interpret = voice.interpret


def _limit_stop(*_a, **_k):
    raise FlowStop("runner", "usage limit reached while reading the reply", resumable=True)


voice.interpret = _limit_stop
try:
    rc, out, err = call(["answer", "1", "--repo", REPO, "--wait"], "I am not sure yet, tell me more about the risk\n")
finally:
    voice.interpret = _real_interpret
journal_text = (f1.path / "journal.md").read_text() if (f1.path / "journal.md").exists() else ""
h.test_result("a FlowStop while reading a reply exits cleanly and says the reply was not read",
              rc == 0 and "saved but not read" in out and "usage limit reached while reading the reply" in out
              and "answer 1" in out and "Traceback" not in err, out + err)
h.test_result("the unread reply is journalled",
              "Reply saved but not read: usage limit reached while reading the reply" in journal_text, journal_text)
h.test_result("an unread reply releases nothing", status_of(REPO, 1) == "waiting_human"
              and not any(e.get("kind") == "answered" for e in f1.events()), status_of(REPO, 1))
h.test_result("the inbox says the reply was saved but never read",
              "saved but has not been read" in _q1()["note"], _q1()["note"])
rc, out, err = call(["inbox", "--repo", REPO])
h.test_result("`inbox` prints the never-read note on a flow that still has open cards",
              rc == 0 and "saved but has not been read" in out and "q-1-plan" in out, out)

replies = sorted((f1.path / "human").glob("*-reply.md"))
(replies[-1].with_name(replies[-1].stem + ".interpretation.json")).write_text(
    json.dumps({"answers": [], "directions": [], "unplaced": ["tell me more about the risk"]}))
note = _q1()["note"]
h.test_result("a read reply that left a card open names it and quotes what was not placed",
              "left 1 question(s) open: q-1-plan" in note and '"tell me more about the risk"' in note, note)
for p in (f1.path / "human").glob("*-reply*"):
    p.unlink()
h.test_result("with the replies gone the note is empty again", _q1()["note"] == "", _q1()["note"])

# one unreadable flow must not hide the others
bad = FlowDir.find(REPO, 1)
good_before = {r["issue"]: r for r in inbox.collect(REPO)["flows"] if r["issue"] != 1}
with open(str(bad.path / "events.jsonl"), "a") as fh:
    fh.write('{"ts": "2026-01-01T00:00:00+00:00", "kind": "ca')  # a half-written last line
data = inbox.collect(REPO)
rows = {r["issue"]: r for r in data["flows"]}
h.test_result("a corrupt events.jsonl marks that flow unreadable and lists it",
              rows[1].get("unreadable") == "JSONDecodeError reading events.jsonl" and rows[1]["status"] == "unreadable",
              str(rows.get(1)))
h.test_result("every other flow is reported unchanged",
              all(rows[i] == good_before[i] for i in good_before) and not any(
                  r.get("unreadable") for i, r in rows.items() if i != 1))
h.test_result("the unreadable flow contributes no question card", [q["issue"] for q in data["questions"]] == [])
h.test_result("status text carries a one-line note",
              "UNREADABLE: JSONDecodeError reading events.jsonl" in inbox.status_table(data))
rc, out, err = call(["status", "--repo", REPO])
h.test_result("status CLI still succeeds and shows the other flows", rc == 0 and "UNREADABLE" in out
              and "%s/%s" % (REPO, flow_of(REPO, 5).name) in out, out)
rc, out, err = call(["inbox", "--repo", REPO, "--json"])
h.test_result("inbox --json succeeds with the marker",
              rc == 0 and [r["issue"] for r in json.loads(out)["flows"] if r.get("unreadable")] == [1], out[:200])
(bad.path / "state.json").write_text("{not json")
rows = {r["issue"]: r for r in inbox.collect(REPO)["flows"]}
h.test_result("a corrupt state.json is isolated too",
              rows[1]["unreadable"].startswith("JSONDecodeError") and rows[5]["status"] == "merge_gate")

# state.json alone, and the records behind an inbox item, are each isolated and named
(flow_of(REPO, 2).path / "state.json").write_text("{not json")
(flow_of(REPO, 4).path / "stop.json").write_text("{}")
real_read_stop = record.read_stop


def broken_read_stop(flow: FlowDir):
    if flow.name == flow_of(REPO, 4).name:
        raise ValueError("bad stop record")
    return real_read_stop(flow)


record.read_stop = broken_read_stop
try:
    data = inbox.collect(REPO)
finally:
    record.read_stop = real_read_stop
rows = {r["issue"]: r for r in data["flows"]}
h.test_result("a corrupt state.json alone is named",
              rows[2].get("unreadable") == "JSONDecodeError reading state.json", str(rows.get(2)))
h.test_result("a failure building the inbox item is isolated and not blamed on state.json",
              rows[4].get("unreadable") == "ValueError reading its question, stop or ship records"
              and 4 not in [s["issue"] for s in data["stops"]] and rows[5]["status"] == "merge_gate", str(rows.get(4)))

# #984: a running flow whose driver died, past the grace period, is a stop; inside the grace period it is not
dead_proj = make_repo("deadproj")
DEAD = repoconfig.repo_name(dead_proj)
dead = FlowDir.create(DEAD, 3, "Dead driver", dead_proj)
dead.event("stage_start", stage="worktree")
(dead.path / "driver.log").write_text("".join("log line %d\n" % i for i in range(1, 21)))
last_at = record.parse_ts(dead.events()[-1]["ts"])
inbox.collect(DEAD, now=last_at)  # the first probe creates .run.lock; the reads below must create nothing more


def _tree(path):
    return sorted((str(p.relative_to(path)), p.stat().st_size, p.stat().st_mtime_ns) for p in path.rglob("*"))


home_before = _tree(Path(os.environ["FLOW3_HOME"]))
late = inbox.collect(DEAD, now=last_at + timedelta(hours=1))
home_after = _tree(Path(os.environ["FLOW3_HOME"]))
dead_stops = [s for s in late["stops"] if s["issue"] == 3]
item = dead_stops[0] if dead_stops else {}
h.test_result("#984: a dead driver past the grace period is listed under stops as driver-died",
              len(dead_stops) == 1 and item["cls"] == "driver-died" and item["stage"] == "worktree", json.dumps(late["stops"]))
h.test_result("#984: the item names the last event, the log tail, the log as evidence and the resume command",
              "last event: stage_start (worktree)" in item.get("reason", "")
              and item.get("log_tail") == ["log line %d" % i for i in range(6, 21)]
              and item.get("evidence") == str(dead.path / "driver.log")
              and item.get("resume_command") == "python3 -m scripts.flow3 resume %s 3" % DEAD
              and item.get("since") == dead.events()[-1]["ts"], json.dumps(item))
h.test_result("#984: the item carries every key a recorded stop carries",
              set(item) >= {"flow", "repo", "issue", "title", "stage", "since", "stale", "blocked", "worktree", "dirty",
                            "git_in_progress", "last_refusal", "cls", "reason", "evidence", "resume_command",
                            "dirty_protected"}, str(sorted(item)))
h.test_result("#984: listing it writes nothing under the flow home", home_before == home_after)
text = inbox.render(late)
h.test_result("#984: the text shows the reason, at most 8 log lines indented, and the resume command",
              "class: driver-died" in text and "the driver exited without recording a stop" in text
              and "      log line 20" in text and "      log line 13" in text and "log line 12" not in text
              and "resume: python3 -m scripts.flow3 resume %s 3" % DEAD in text, text)
h.test_result("#984: the flow line keeps its no-live-process wording",
              "running (no live process: resume it)" in inbox.status_table(late))
early = inbox.collect(DEAD, now=last_at + timedelta(seconds=60))
h.test_result("#984: inside the grace period the flow is not a stop", early["stops"] == [], json.dumps(early["stops"]))
fresh = FlowDir.create(DEAD, 4, "Just started", dead_proj)
fresh_created = record.parse_ts(fresh.get("created"))
h.test_result("#984: a new flow with no events is dated by its creation, so a starting driver is not a stop",
              4 not in [s["issue"] for s in inbox.collect(DEAD, now=fresh_created + timedelta(seconds=60))["stops"]]
              and 4 in [s["issue"] for s in inbox.collect(DEAD, now=fresh_created + timedelta(hours=1))["stops"]])
fd = os.open(str(dead.path / ".run.lock"), os.O_WRONLY | os.O_CREAT)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
try:
    held = inbox.collect(DEAD, now=last_at + timedelta(hours=1))
finally:
    os.close(fd)
h.test_result("#984: a running flow with a live driver is not a stop",
              3 not in [s["issue"] for s in held["stops"]]
              and [r["alive"] for r in held["flows"] if r["issue"] == 3] == [True], json.dumps(held["stops"]))
(dead.path / "driver.log").unlink()
gone = [s for s in inbox.collect(DEAD, now=last_at + timedelta(hours=1))["stops"] if s["issue"] == 3][0]
h.test_result("#984: with no driver.log the item has no evidence and an empty tail, and says so",
              gone["evidence"] is None and gone["log_tail"] == [] and "driver.log has no output" in gone["reason"]
              and "evidence: none recorded" in inbox.render({**late, "stops": [gone]}), json.dumps(gone))

# #1117: a high finding filed as a follow-up is an alert at the top of `status`, above the flow list.
FlowDir.find(REPO, 5).event(record.FOLLOWUP_ALERT, finding="r0-2", issue=88, severity="high",
                            title="Token is logged", how="filed")
alerted = inbox.collect(REPO)
table = inbox.status_table(alerted)
h.test_result("#1117: a followup_alert is collected and shown in an ALERTS block before FLOWS",
              [(a["issue"], a["followup"]) for a in alerted["alerts"]] == [(5, 88)]
              and table.startswith("ALERTS: HIGH/CRITICAL FINDINGS FILED AS FOLLOW-UPS (1)\n")
              and "[high] Token is logged -> #88 (filed)" in table
              and table.index("ALERTS") < table.index("FLOWS"), table)
h.test_result("#1117: with no alerts, status starts with FLOWS",
              inbox.status_table(dict(alerted, alerts=[])).startswith("FLOWS"))

# a flow stopped by a plan split is finished: no inbox item, no stop card, and its row names the tickets (#1174)
plan({"8": {"plan": {"mode": "stop", "cls": "split"}}})
call(["run", "8", "--repo-root", str(proj)])
split_flow = flow_of(REPO, 8)
split_flow.set_data("plan", {"split": {"filed": [{"number": 21}, {"number": 22}, {"intent": "file"}]}})
split_data = inbox.collect(REPO)
split_row = next(r for r in split_data["flows"] if r["issue"] == 8)
h.test_result("a split stop is no needs-you item and its row lists the sub-tickets",
              status_of(REPO, 8) == "stopped" and all(s["issue"] != 8 for s in split_data["stops"])
              and split_row["split_into"] == [21, 22]
              and all(r.get("split_into", []) == [] for r in split_data["flows"] if r["issue"] != 8),
              json.dumps([split_row, [s["issue"] for s in split_data["stops"]]]))
plan({})

h.summarize_and_exit()
