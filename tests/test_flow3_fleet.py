#!/usr/bin/env python3
"""
The Flow v3 fleet: parsing, the --max cap, parking, ordering, blocking (fake stages, no model calls).
"""
import contextlib
import io
import json
import os
import time
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-fleet-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")  # no personal principles file leaks in
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)
LOG = TMP / "fake.log"
os.environ["FLOW3_FAKE_LOG"] = str(LOG)
os.environ["FLOW3_FLEET_POLL"] = "0.2"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, fleet, inbox, repoconfig  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGES = flow3_fake_stages.REGISTRY
REAL_STAGE_ENV = "tests.flow3_fake_stages"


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



class Done(Exception):
    """Raised from the supervisor's sleep hook when the scenario has what it wanted."""


def run_fleet(fleet_id, until, on_tick=None, limit=240.0):
    """Supervise in this process (children are real subprocesses) until `until()` is true."""
    t0 = time.time()

    def hook(secs):
        time.sleep(secs)
        if on_tick:
            on_tick()
        if until():
            raise Done()
        if time.time() - t0 > limit:
            raise AssertionError("fleet scenario timed out")

    try:
        return fleet.supervise(fleet_id, sleep=hook)
    except Done:
        return None


def status(repo, issue):
    f = FlowDir.find(repo, issue)
    return f.flow_state().status if f else None


def spans():
    """issue -> list of (start, end) for every stage run, from the fake log."""
    open_at, out = {}, {}
    for line in LOG.read_text().splitlines():
        t, issue, stage, what = line.split()
        key = (int(issue), stage)
        if what == "start":
            open_at[key] = float(t)
        else:
            out.setdefault(int(issue), []).append((open_at.pop(key), float(t)))
    return out


def max_overlap(per_issue):
    events = []
    for issue, rows in per_issue.items():
        events += [(min(s for s, _ in rows), 1), (max(e for _, e in rows), -1)]
    events.sort(key=lambda e: (e[0], e[1]))
    cur = best = 0
    for _, d in events:
        cur += d
        best = max(best, cur)
    return best


def tail_logs():
    return "\n".join("%s: %s" % (p.name, p.read_text()[-400:]) for p in sorted(TMP.glob("home/*/fleets/*.log")))


def new_fleet(repo_root, spec, max_parallel):
    repo = repoconfig.repo_name(repo_root)
    return fleet.start(repo, repo_root, fleet.parse_specs(spec), max_parallel,
                       launch=lambda args, log: 0), repo


h = Harness("Flow v3 fleet")

# ---- parse_specs ------------------------------------------------------------------------------------
def shape(text):
    return [(t.issue, t.after) for t in fleet.parse_specs(text)]


def bad(text):
    try:
        fleet.parse_specs(text)
    except fleet.FleetError:
        return True
    return False


h.test_result("parse: independent tickets", shape("12,13,14") == [(12, []), (13, []), (14, [])])
h.test_result("parse: a chain", shape("12>13>14") == [(12, []), (13, [12]), (14, [13])])
h.test_result("parse: mixed, with spaces and #", shape("#12 > 13, 14") == [(12, []), (13, [12]), (14, [])])
h.test_result("parse: a ticket named twice keeps every prerequisite",
              shape("1>3,2>3") == [(1, []), (3, [1, 2]), (2, [])])
h.test_result("parse: junk, empty, zero, self and cycles are errors",
              bad("") and bad("a") and bad("1,,2") and bad("0") and bad("1>1") and bad("1>2,2>1") and bad("1>"))

# ---- the cap -------------------------------------------------------------------------------------------
proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
os.environ["FLOW3_STAGES"] = REAL_STAGE_ENV
call(["doctor", "--repo-root", str(proj)])
# Tickets 1 and 2 hold at their plan stage until RELEASE exists, so both slots stay busy on purpose.
RELEASE = TMP / "release-cap"
plan({"1": {"plan": {"hold": str(RELEASE)}},
      "2": {"plan": {"hold": str(RELEASE)}},
      "3": {}})
fid, _ = new_fleet(proj, "1,2,3", 2)


def log_rows():
    """Every fake-stage log line as (issue, stage, what, time), in the order they were written."""
    if not LOG.exists():
        return []
    rows = []
    for line in LOG.read_text().splitlines():
        t, issue, stage, what = line.split()
        rows.append((int(issue), stage, what, float(t)))
    return rows


def log_index(pred):
    return [k for k, row in enumerate(log_rows()) if pred(row)]


def stage_started(issue, stage):
    return bool(log_index(lambda r: r[0] == issue and r[1] == stage and r[2] == "start"))


def in_fleet_doc(doc, issue):
    key = str(issue)
    return key in (doc.get("launched") or []) or key in (doc.get("attempts") or {})


cap = {"counted": 0, "cap_broken": False, "released": False}


def tick_cap():
    # Once tickets 1 and 2 have both started plan, each further pass must show no ticket 3 launch or attempt.
    if cap["released"] or not (stage_started(1, "plan") and stage_started(2, "plan")):
        return
    if in_fleet_doc(fleet.load_fleet(fid), 3):
        cap["cap_broken"] = True
    cap["counted"] += 1
    if cap["counted"] >= 3:
        RELEASE.touch()
        cap["released"] = True


rc = run_fleet(fid, lambda: all(status(REPO, i) == "merge_gate" for i in (1, 2, 3)), on_tick=tick_cap)
per = spans()
h.test_result("all three tickets reach the merge gate", all(status(REPO, i) == "merge_gate" for i in (1, 2, 3)),
              tail_logs())
h.test_result("the cap held: 3 was never launched or attempted while 1 and 2 held plan",
              not cap["cap_broken"] and cap["counted"] >= 3, str(cap))
h.test_result("never more than --max run at once, and two do run together", max_overlap(per) == 2, str(per))
h.test_result("ticket 3 started no earlier than the earliest last-stage end of 1 or 2",
              3 in per and min(s for s, _ in per[3]) >= min(max(e for _, e in per[1]), max(e for _, e in per[2])),
              str(per))
text = fleet.status_text(fleet.load_fleet(fid))
h.test_result("fleet status shows each ticket's state and flow", "#1" in text and "merge_gate" in text, text)
rc, out, err = call(["fleet", "status", fid])
h.test_result("fleet status through the cli", rc == 0 and fid in out, out + err)
rc, out, err = call(["fleet", "status", "--repo", REPO])
h.test_result("fleet status lists the repo's fleets", rc == 0 and fid in out, out + err)

# ---- a parked ticket does not hold the others --------------------------------------------------------
proj2 = make_repo("proj2")
REPO2 = repoconfig.repo_name(proj2)
call(["doctor", "--repo-root", str(proj2)])
LOG.unlink()
plan({"1": {"plan": {"mode": "needs_human"}}, "2": {"plan": {"secs": 0.5}}, "3": {"plan": {"secs": 0.5}}})
fid, _ = new_fleet(proj2, "1,2,3", 1)
run_fleet(fid, lambda: status(REPO2, 2) == "merge_gate" and status(REPO2, 3) == "merge_gate")
h.test_result("with --max 1, a parked ticket frees its slot so 2 and 3 finish",
              status(REPO2, 1) == "waiting_human" and status(REPO2, 2) == "merge_gate"
              and status(REPO2, 3) == "merge_gate", tail_logs())
states = fleet.classify(fleet.load_fleet(fid))
h.test_result("the parked ticket is classified parked, not active", states[1] == "parked", str(states))
rc, out, err = call(["inbox", "--repo", REPO2])
h.test_result("its question is in the inbox", "q-1-plan" in out, out)

# ---- ordering: B starts only once A is done -----------------------------------------------------------
proj3 = make_repo("proj3")
REPO3 = repoconfig.repo_name(proj3)
call(["doctor", "--repo-root", str(proj3)])
LOG.unlink()
plan({})
fid, _ = new_fleet(proj3, "1>2", 3)
seen = {"passes": 0, "waited": True, "merged": False, "merge_rc": None}


def tick3():
    # Count supervisor passes while A sits at the merge gate; B must be absent during every one of them.
    if seen["merged"] or status(REPO3, 1) != "merge_gate":
        return
    doc = fleet.load_fleet(fid)
    if FlowDir.find(REPO3, 2) is not None or in_fleet_doc(doc, 2):
        seen["waited"] = False
    seen["passes"] += 1
    if seen["passes"] >= 3 and not inbox.is_running(FlowDir.find(REPO3, 1)):
        seen["merged"] = True
        seen["merge_rc"] = call(["merge", "1", "--repo", REPO3, "--merge", "--wait"])[0]


run_fleet(fid, lambda: status(REPO3, 2) == "merge_gate", on_tick=tick3)
h.test_result("B did not start while A sat at the merge gate", seen["waited"] and seen["passes"] >= 3,
              str(seen))
h.test_result("the merge of #1 returns rc 0", seen["merge_rc"] == 0, str(seen))
a_ends = log_index(lambda r: r[0] == 1 and r[2] == "end")
b_starts = log_index(lambda r: r[0] == 2 and r[2] == "start")
h.test_result("B started only after A was merged and done",
              status(REPO3, 1) == "done" and status(REPO3, 2) == "merge_gate"
              and bool(a_ends) and bool(b_starts) and max(a_ends) < min(b_starts), tail_logs())

# ---- a stopped prerequisite blocks its dependants; the supervisor exits on its own -------------------
proj4 = make_repo("proj4")
REPO4 = repoconfig.repo_name(proj4)
call(["doctor", "--repo-root", str(proj4)])
plan({"1": {"plan": {"mode": "stop"}}, "3": {"plan": {"mode": "stop"}}})
fid, _ = new_fleet(proj4, "1>2,3", 2)
rc = run_fleet(fid, lambda: False)
states = fleet.classify(fleet.load_fleet(fid))
h.test_result("the supervisor exits by itself when only stopped chains remain", rc == 0, str(rc))
h.test_result("1 is stopped, 2 is blocked behind it, 3 ran independently and stopped too",
              states == {1: "stopped", 2: "blocked", 3: "stopped"} and FlowDir.find(REPO4, 2) is None, str(states))
text = fleet.status_text(fleet.load_fleet(fid))
h.test_result("status names the blocked ticket and what it waits on", "blocked" in text and "after #1" in text, text)

# ---- one supervisor per fleet --------------------------------------------------------------------------
with nonblocking_flock(fleet.fleets_dir(REPO4) / ("%s.lock" % fid)):
    h.test_result("a second supervisor for the same fleet exits at once", fleet.supervise(fid) == 0)

# ---- a launch that never starts is retried, then called stopped --------------------------------------------
proj5 = make_repo("proj5")
REPO5 = repoconfig.repo_name(proj5)
launches = []


def dead_launch(args, log):
    launches.append(args)
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


fid, _ = new_fleet(proj5, "1", 1)
fleet.supervise(fid, launch=dead_launch, sleep=lambda s: None)
states = fleet.classify(fleet.load_fleet(fid))
h.test_result("a launch that never creates its flow is tried %d times, then stopped" % fleet.MAX_LAUNCHES,
              len(launches) == fleet.MAX_LAUNCHES and states == {1: "stopped"}, "%s %s" % (launches, states))
h.test_result("the first launch is `run`, with the repo root",
              launches[0][:2] == ["run", "1"] and str(proj5) in launches[0], str(launches))

# ---- the cli front door --------------------------------------------------------------------------------------
launched = []
fleet.launch_detached = lambda args, log: launched.append(list(args)) or 1
rc, out, err = call(["fleet", "start", "1,2", "--max", "2", "--repo-root", str(proj5)])
h.test_result("fleet start refuses before doctor has passed", rc == 1 and "doctor" in err, err)
call(["doctor", "--repo-root", str(proj5)])
rc, out, err = call(["fleet", "start", "1,2", "--max", "0", "--repo-root", str(proj5)])
h.test_result("fleet start rejects --max 0", rc == 1 and "--max" in err, err)
rc, out, err = call(["fleet", "start", "2>1,1>2", "--repo-root", str(proj5)])
h.test_result("fleet start rejects a cycle", rc == 1 and "cycle" in err, err)
rc, out, err = call(["fleet", "start", "1,2", "--max", "2", "--repo-root", str(proj5)])
h.test_result("fleet start launches one detached supervisor and says what to run next",
              rc == 0 and launched and launched[-1][:2] == ["fleet", "supervise"] and "fleet board" in out
              and "nothing is merged for you" in out, "%s %s" % (launched, out + err))
rc, out, err = call(["fleet", "status", "no-such-fleet"])
h.test_result("fleet status of an unknown id is exit 1", rc == 1, err)

# ---- one corrupt flow is listed as unreadable; the other tickets still show and the supervisor carries on ----
from scripts.flow3.types import FlowState  # noqa: E402

UNREAD_ROOT = TMP / "unread-root"
TRUNCATED_EVENTS = json.dumps({"ts": "2026-01-01T00:00:00+00:00", "kind": "start"}) + '\n{"ts": "2026-01-0'


def _healthy(repo, issue, status="running", stage="implement"):
    flow = FlowDir.create(repo, issue, "Healthy %d" % issue, UNREAD_ROOT)
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")
    return flow


def _fleet_doc(fid, repo, issues):
    doc = {"id": fid, "repo": repo, "repo_root": str(TMP), "max": 3,
           "tickets": [{"issue": n, "after": []} for n in issues], "launched": {}}
    fleet._save(doc)
    return doc


def _damage_state_json(flow):
    (flow.path / "state.json").write_text("{ not json")


def _damage_events(flow):
    (flow.path / "events.jsonl").write_text(TRUNCATED_EVENTS)


def _damage_wrong_flow(flow):
    (flow.path / "state.json").write_text(json.dumps(dict(flow.load(), flow=None)))


for label, bad_issue, good_issue, damage, exc_name in (
        ("corrupt state.json", 931, 930, _damage_state_json, "JSONDecodeError"),
        ("truncated events.jsonl", 941, 940, _damage_events, "JSONDecodeError"),
        ("wrong-typed state.json", 951, 950, _damage_wrong_flow, "AttributeError")):
    rep_u = "unread-%d" % bad_issue
    _healthy(rep_u, good_issue)
    damage(_healthy(rep_u, bad_issue))
    text_u = fleet.status_text(_fleet_doc("fx-status-%d" % bad_issue, rep_u, [good_issue, bad_issue]))
    bad_line = next((ln for ln in text_u.splitlines() if ln.startswith("  #%d" % bad_issue)), "")
    good_line = next((ln for ln in text_u.splitlines() if ln.startswith("  #%d" % good_issue)), "")
    h.test_result("fleet status with a %s lists that ticket as unreadable" % label,
                  "unreadable: " in bad_line, text_u)
    h.test_result("fleet status with a %s shows a non-empty error" % label,
                  bad_line.partition("unreadable: ")[2].strip() != "", text_u)
    h.test_result("fleet status with a %s names the exception %s" % (label, exc_name),
                  bad_line.partition("unreadable: ")[2].strip().startswith(exc_name + ":"), bad_line)
    h.test_result("fleet status with a %s still shows the healthy ticket beside it" % label,
                  "stage implement, flow running" in good_line, text_u)

# A wrong-typed flow block: classify marks the ticket unreadable instead of raising.
rep_c = "unread-classify"
for issue_c, value_c in ((981, None), (982, "running")):
    flow_c = _healthy(rep_c, issue_c)
    doc_now_c = flow_c.load()
    doc_now_c["flow"] = value_c
    (flow_c.path / "state.json").write_text(json.dumps(doc_now_c))
states_c = fleet.classify(_fleet_doc("fx-classify", rep_c, [981, 982]))
h.test_result("classify marks a state.json with \"flow\": null unreadable (no raise)", states_c[981] == "unreadable",
              str(states_c))
h.test_result("classify marks a state.json with \"flow\": \"running\" unreadable (no raise)",
              states_c[982] == "unreadable", str(states_c))

# The supervisor: a stopped ticket with a truncated events.jsonl is skipped, and a healthy one beside it is resumed.
def _stopped(repo, issue, events_text=None):
    flow = _healthy(repo, issue, status="stopped", stage="fix")
    stop = flow.path / "stop.json"
    stop.write_text(json.dumps({"cls": "limit", "reason": "rate limit", "stage": "fix", "evidence": None,
                                "resume_command": "python3 -m scripts.flow3 resume %d" % issue}))
    os.utime(str(stop), (1_000_000_000, 1_000_000_000))  # long past the limit cool-off
    if events_text is not None:
        (flow.path / "events.jsonl").write_text(events_text)
    return flow


rep_s = "unread-supervisor"
_stopped(rep_s, 961)
_stopped(rep_s, 962, events_text=TRUNCATED_EVENTS)
doc_s = _fleet_doc("fx-supervisor", rep_s, [961, 962])
launches_s = []


def record_s(args, log):
    launches_s.append(list(args))
    return 4242


raised_s = ""
resumed_s = -1
wants_s = None
try:
    wants_s = fleet.heal_pending(doc_s)
    resumed_s = fleet._auto_resume(doc_s, 5, {}, record_s)
except Exception as exc:  # the point of the test: one bad flow must not end the supervisor
    raised_s = repr(exc)
h.test_result("the supervisor does not raise on a stopped ticket with a truncated events.jsonl", not raised_s,
              raised_s)
h.test_result("the ticket with the truncated events.jsonl is not resumed",
              ["resume", rep_s, "962"] not in launches_s and fleet._last_activity(doc_s, 962) is None,
              str(launches_s))
h.test_result("the healthy stopped ticket beside it is still resumed",
              ["resume", rep_s, "961"] in launches_s and wants_s is True and resumed_s == 1, str(launches_s))

rep_b = "unread-supervisor-only"
_stopped(rep_b, 971, events_text=TRUNCATED_EVENTS)
doc_b = _fleet_doc("fx-supervisor-only", rep_b, [971])
h.test_result("heal_pending is False when the only stopped ticket's events.jsonl is unreadable",
              fleet.heal_pending(doc_b) is False and fleet.will_heal(doc_b, 971, "limit") is False)

# r1-14: the supervisor asks about the same unreadable ticket every pass; the fleet log gets its line once.
rep_once = "unread-once"
_damage_events(_healthy(rep_once, 991))
doc_once = _fleet_doc("fx-once", rep_once, [991])
fleet._UNREADABLE_LOGGED.clear()
out_once = io.StringIO()
with contextlib.redirect_stdout(out_once):
    fleet._last_activity(doc_once, 991)
    fleet._last_activity(doc_once, 991)
h.test_result("the unreadable-flow line for a supervisor pass is printed once, not on every call",
              out_once.getvalue().count("#991 unreadable: ") == 1, out_once.getvalue())

h.summarize_and_exit()
