#!/usr/bin/env python3
"""#1290: the sign-off list. flow3 files nothing it was not told to file: it is listed, answered at the merge, with
`flow3 signoff`, or left, and what waits for an answer blocks the merge and putting the ticket away."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-signoff-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _template_repo import seeded_repo  # noqa: E402
from _test_harness import Harness  # noqa: E402
from scripts.flow3 import cli, context, engine, followups, human_steps, inbox, mergegate, mustdo  # noqa: E402
from scripts.flow3 import low_tracker_issue, record, repoconfig, signoff, tickets  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import review_route  # noqa: E402
from scripts.flow3.types import Event, FlowState, make_stop  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("Flow v3 sign-off list")
_N = [100]


class Flow:
    """One ticket on a local-provider repo of its own, at the merge gate, with a real worktree (the clone)."""

    def __init__(self, status="merge_gate", stage="merge_gate", stop=None, signoff_off=False):
        _N[0] += 1
        self.n = _N[0]
        self.origin, self.clone = TMP / ("o%d.git" % self.n), TMP / ("c%d" % self.n)
        self.head = seeded_repo(TMP, self.origin, self.clone, {"README.md": "hi\n"})
        outside = repoconfig.external_config_file(self.clone)
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text("provider: local\ncheck: {full: 'true'}\n"
                           + ("questions: {file_signoff: false}\n" if signoff_off else ""))
        issues = self.origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / ("%d.md" % self.n)).write_text("# Ticket\n\nBody.\n")
        self.repo = repoconfig.repo_name(self.clone)
        self.flow = FlowDir.create(self.repo, self.n, "Ticket", self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set("pr", 5)
        self.flow.set_data("ship", {"head": self.head})
        self.flow.set_flow_state(FlowState(stage=stage, status=status, stop=stop))
        if stop is not None:
            record.write_stop(self.flow, stop)
        self.ctx = context.build(self.flow)
        self.fail = set()

    def add(self, fid, **kw):
        """List one finding, as the stages do."""
        rec = {}
        kw = dict({"source": "review", "severity": "high", "files": ["src/%s.py" % fid], "why": "WHY-" + fid}, **kw)
        words = signoff.add(self.ctx, rec, followups.Finding(
            fid, "key-" + fid, "Title " + fid, "Body " + fid, "", "finding " + fid, lambda: followups.NO_MATCH),
            lambda: None, **kw)
        return rec, words

    def build(self, flow):
        ctx = context.build(flow)
        real = ctx.provider.create_issue

        def create(title, body):
            if title in self.fail:
                raise ProviderError("offline")
            return real(title, body)
        ctx.provider.create_issue = create
        return ctx

    def run(self, *argv):
        """Run a command in-process; (exit code, all output, the events a driver was started with)."""
        events, out = [], io.StringIO()
        real = cli._drive
        cli._drive = lambda flow, event, *a, **k: events.append(event) or 0
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                rc = cli.main([argv[0], str(self.n), "--repo", self.repo] + list(argv[1:]), stages={},
                              build_ctx=self.build)
        finally:
            cli._drive = real
        return rc, out.getvalue(), events

    def filed(self):
        """Titles of the issues created, in order."""
        files = sorted((self.origin / "flow3" / "issues").glob("*.md"), key=lambda p: int(p.stem))
        return [p.read_text().splitlines()[0][2:] for p in files if p.stem != str(self.n)]

    def queued(self):
        return {r["title"]: r["requires"] for r in tickets.load(self.repo) if r["issue"] != self.n}

    def statuses(self):
        return [i["status"] for i in signoff.items(self.flow)]


# ---- the list -----------------------------------------------------------------------------------
f = Flow()
rec, words = f.add("a")
_, again = f.add("a")
h.test_result("a finding is listed, not filed or queued, and twice the same is one item",
              f.statuses() == ["pending"] and f.filed() == [] and f.queued() == {} and rec["pending"] == "f1"
              and words == again == "waiting for your yes, not filed yet (f1)", words + str(signoff.items(f.flow)))
f.add("own", own_change=True)
h.test_result("a finding in this ticket's own change is recommended blocked and offers no start now",
              [(r["recommended"], [c["id"] for c in r["choices"]]) for r in signoff.public_rows(f.flow)]
              == [("later", ["now", "blocked", "later", "leave"]), ("blocked", ["blocked", "later", "leave"])])
lows = {"l1": "- [ ] low one <!-- k -->"}
low_id = signoff.add_lows(f.ctx, lows)
h.test_result("a missing low-severity tracker is one item, kept or left",
              low_id == "f3" and [c["id"] for c in signoff.public_rows(f.flow)[2]["choices"]] == ["later", "leave"]
              and f.filed() == [])

screen = mergegate.screen(f.ctx)
screen = screen if isinstance(screen, str) else "\n".join(screen)
h.test_result("the merge screen lists what waits, why, and the choices",
              "Issues waiting for your yes (3)" in screen and "WHY-a" in screen and "Title own" in screen
              and "--followup f1=later" in screen, screen[:1500])

# ---- merge refuses ------------------------------------------------------------------------------
rc, out, events = f.run("merge", "--merge")
h.test_result("a merge with no answers exits 1, names each item and the flags, and files nothing",
              rc == 1 and not events and all(t in out for t in ("f1", "f2", "f3", "--followup f2=blocked"))
              and f.filed() == [] and f.statuses() == ["pending"] * 3, out)
rc, out, events = f.run("merge", "--merge", "--followup", "f1=later")
h.test_result("a merge that answers only some of them files none", rc == 1 and not events and f.filed() == [], out)
for flags in (["--followup", "f2=now"], ["--followup", "f9=later"], ["--followup", "f1=soon"],
              ["--followup", "f1=later", "--followup", "f1=leave"]):
    rc, out, events = f.run("merge", "--merge", "--followups", "recommended", *flags)
    h.test_result("refused before anything is filed: %s" % " ".join(flags),
                  rc == 1 and not events and f.filed() == [] and f.statuses() == ["pending"] * 3, out)
rc, out, events = f.run("merge", "--merge", "--followups", "leave", "--expect-head", "0" * 40)
h.test_result("a moved head refuses before anything is decided",
              rc == 1 and not events and "nothing was filed" in out and f.statuses() == ["pending"] * 3, out)
f.flow.set_data("ship", {"head": "1" * 40})
rc, out, events = f.run("merge", "--merge", "--followups", "leave")
h.test_result("without --expect-head the head is compared with the commit the gate judged",
              rc == 1 and not events and f.statuses() == ["pending"] * 3, out)
f.flow.set_data("ship", {"head": f.head})
with nonblocking_flock(f.flow.path / ".run.lock"):
    rc, out, events = f.run("merge", "--merge", "--followups", "leave")
    rc2, out2, _ = f.run("signoff", "--followups", "leave")
h.test_result("a busy flow is refused, for merge and signoff",
              rc != 0 and rc2 != 0 and not events and f.statuses() == ["pending"] * 3, out + out2)
rc, out, _ = f.run("merge", "--stop", "x", "--followups", "leave")
h.test_result("the follow-up flags go only with --merge", rc == 1 and "signoff" in out, out)

for argv, decision in ((["--send-back", "do x"], "send_back"), (["--finish", "sonnet"], "finish"),
                       (["--update"], "update"), (["--stop", "why"], "stop")):
    rc, out, events = f.run("merge", *argv)
    h.test_result("%s asks nothing and keeps the list" % argv[0],
                  rc == 0 and [e.decision for e in events] == [decision] and f.statuses() == ["pending"] * 3, out)

# ---- merge applies ------------------------------------------------------------------------------
rc, out, events = f.run("merge", "--merge", "--followup", "f1=now", "--followups", "recommended")
queued = f.queued()
h.test_result("answered in full, everything is filed and queued as chosen, then the merge goes on",
              rc == 0 and [e.decision for e in events] == ["merge"] and f.statuses() == ["done"] * 3
              and f.filed()[:2] == ["Title a", "Title own"] and len(f.filed()) == 3
              and queued == {"Title a": [], "Title own": [f.n]}, out + str((f.filed(), queued)))
rc, out, events = f.run("merge", "--merge", "--followup", "f1=now")
h.test_result("the same command again files nothing twice", rc == 0 and len(events) == 1 and len(f.filed()) == 3, out)

f = Flow()
f.add("a")
f.add("b")
f.add("c")
f.fail = {"Title b"}
rc, out, events = f.run("merge", "--merge", "--followups", "recommended", "--followup", "f3=leave")
h.test_result("one failed filing stops the merge and is named; the others are settled",
              rc == 1 and not events and "f2 failed" in out and f.statuses() == ["done", "failed", "declined"]
              and f.filed() == ["Title a"], out)
f.fail = set()
rc, out, events = f.run("merge", "--merge", "--followups", "recommended", "--followup", "f3=leave")
h.test_result("the next run files only the failed one and merges",
              rc == 0 and len(events) == 1 and f.filed() == ["Title a", "Title b"], out)

# ---- a stop part way ----------------------------------------------------------------------------
f = Flow()
f.add("a")
signoff.save_choices(f.flow, {"f1": "later"})
h.test_result("a choice saved and not yet carried out still holds the merge",
              len(signoff.open_items(f.flow)) == 1 and signoff.unanswered(f.flow) == [])
rc, out, events = f.run("merge", "--merge")
h.test_result("the next merge finishes it without asking again", rc == 0 and events and f.filed() == ["Title a"], out)

# ---- the engine's own refusals ------------------------------------------------------------------
f = Flow()
f.add("a")
raised = ""
try:
    engine.run_flow(f.flow, Event("merge_decision", decision="merge"), {}, lambda fl: f.ctx)
except ValueError as exc:
    raised = str(exc)
h.test_result("the driver refuses a merge decision while an item waits", "signoff %d" % f.n in raised, raised)
f.flow.set_flow_state(FlowState(stage="merge", status="stopped", stop=make_stop("human", "x", "merge", "resume")))
refusal = engine.resume_refusal(f.flow, Event("resume"), lambda fl: f.ctx)
h.test_result("and a resume that would merge", bool(refusal) and "signoff %d" % f.n in str(refusal), str(refusal))
f.flow.set_flow_state(FlowState(stage="fix", status="stopped", stop=make_stop("human", "x", "fix", "resume")))
h.test_result("a resume of an earlier stage is not held back", "signoff" not in str(
    engine.resume_refusal(f.flow, Event("resume"), lambda fl: f.ctx)))

# ---- signoff, abandon, inbox --------------------------------------------------------------------
rc, out, _ = f.run("signoff")
h.test_result("signoff with no answers prints the list and changes nothing",
              rc == 0 and "Title a" in out and "--followup f1=later" in out and f.statuses() == ["pending"], out)
box = inbox.collect(f.repo)
stop = next(s for s in box["stops"] if s["issue"] == f.n)
h.test_result("the inbox shows a stop's list and the command, on the screen too",
              [r["id"] for r in stop["followups"]] == ["f1"]
              and "signoff %d" % f.n in inbox.render(box), str(stop.get("followups")))
rc, out, _ = f.run("abandon")
h.test_result("abandon is refused while an item waits, and names signoff",
              rc == 1 and "signoff %d" % f.n in out and f.flow.path.exists(), out)
rc, out, events = f.run("signoff", "--followups", "leave")
h.test_result("signoff answers a stopped flow, which stays stopped",
              rc == 0 and not events and f.statuses() == ["declined"] and f.filed() == []
              and f.flow.flow_state().status == "stopped", out)
tickets.add(f.repo, 12, "Waits", requires=[f.n])
f.flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
rc, out, _ = f.run("merge", "--stop", "x")
h.test_result("merge --stop warns about the ticket waiting on this one", rc == 0 and "#12 waits on #%d" % f.n in out, out)
f.flow.set_flow_state(FlowState(stage="fix", status="stopped", stop=make_stop("human", "x", "fix", "resume")))
h.test_result("the stop in the inbox carries it",
              next(s for s in inbox.collect(f.repo)["stops"] if s["issue"] == f.n)["waited_on_by"] == [12])
real_waiting = tickets.waiting_on
tickets.waiting_on = lambda *a: (_ for _ in ()).throw(tickets.RegistryCorrupt("bad"))
unread = cli._dependents_warning(f.flow, f.n)
tickets.waiting_on = real_waiting
h.test_result("a registry that cannot be read is said, not hidden",
              unread == "Could not check which tickets wait on this one.", unread)
rc, out, _ = f.run("abandon")
h.test_result("abandon then goes through, with the warning", rc == 0 and "#12 waits on #%d" % f.n in out
              and not f.flow.path.exists(), out)

f = Flow(status="done", stage="done")
f.add("a")
shutil.rmtree(f.clone / "src", ignore_errors=True)
f.flow.set("worktree", str(TMP / "gone"))
rc, out, _ = f.run("signoff", "--followup", "f1=later")
h.test_result("signoff works on a finished flow whose worktree is gone", rc == 0 and f.filed() == ["Title a"], out)

# ---- merged elsewhere ---------------------------------------------------------------------------
f = Flow()
f.add("a")
rc, out, _ = f.run("merged-elsewhere")
h.test_result("merged-elsewhere leaves a flow in place (exit 3) while an item waits, and says both steps",
              rc == 3 and "signoff %d" % f.n in out and "To close it later" in out
              and f.flow.flow_state().status == "merge_gate", out)

# ---- a split ticket -----------------------------------------------------------------------------
f = Flow(status="stopped", stage="plan", stop=make_stop("split", "split into 2", "plan", "resume"))
h.test_result("a split ticket with nothing waiting stays out of the inbox", not inbox.collect(f.repo)["stops"])
f.add("a", source="plan")
stops = inbox.collect(f.repo)["stops"]
h.test_result("it shows while an item waits, offers no resume, and says blocked lasts until it is closed",
              len(stops) == 1 and stops[0]["copy"]["headline"] == "1 issue waits for your yes"
              and "resume" not in [a["kind"] for a in stops[0]["actions"]]
              and any("until #%d is closed" % f.n in c["text"] for c in stops[0]["followups"][0]["choices"]),
              str(stops)[:800])
waits = [dict(signoff.choices_for({}, issue, split))["blocked"] for issue, split in ((7, True), (7, False), (0, False))]
h.test_result("blocked says what releases it: a split ticket closed with a merged PR, else merged work",
              "until #7 is closed with a merged PR linked" in waits[0]
              and "until #7's work is merged" in waits[1] and "until this ticket's work is merged" in waits[2]
              and all("`deps.strict_closed: false`" in w and "until until" not in w for w in waits), str(waits))

# ---- fixed after all ----------------------------------------------------------------------------
f = Flow()
f.add("a")
f.add("b")
real_fixed = mustdo.fixed_finding_ids
mustdo.fixed_finding_ids = lambda flow: ["a"]
rc, out, events = f.run("merge", "--merge", "--followups", "recommended")
mustdo.fixed_finding_ids = real_fixed
h.test_result("a finding fixed since is dropped, not filed", rc == 0 and f.statuses() == ["dropped", "done"]
              and f.filed() == ["Title b"], out)

# ---- the setting --------------------------------------------------------------------------------
f = Flow(signoff_off=True)
h.test_result("the setting is read from the outside file", signoff.enabled(f.ctx.cfg) is False)
f.add("a")
rc, out, events = f.run("merge", "--merge")
h.test_result("turned off later, an item already listed is still asked", rc == 1 and not events and f.filed() == [], out)
h.test_result("a ctx without the field asks", signoff.enabled(SimpleNamespace()) is True)

repo_root = str(f.clone)
repoconfig.external_config_file(f.clone).unlink()
rc = cli.main(["init", "--repo-root", repo_root, "--set", "check.full=true", "--set", "questions.file_signoff=false"])
h.test_result("init can turn the setting off", rc == 0 and repoconfig.load(f.clone).questions_file_signoff is False)

# ---- answers a person did not give, and the low tracker -----------------------------------------
FOUND = {"id": "r0-1", "title": "a nit in z", "file": "src/z.py", "line": 3, "severity": "low", "lens": "L", "detail": "d"}
DEFERRED = {"finding_id": "r0-1", "reason": "R", "kind": "beyond_ticket", "scope": "beyond"}

f = Flow()
got = review_route.file_deferral(f.ctx, {"filed": {}}, {"finding_id": "r0-1", "deferral": DEFERRED}, FOUND,
                                 lambda _phase: None, "blocked", human=False)
row = signoff.items(f.flow)
h.test_result("an answer settled without the person is listed with its timing, not filed or queued",
              f.filed() == [] and f.queued() == {} and "settled without asking you" in got.line
              and [(i["source"], i["recommended"], i["status"]) for i in row] == [("settled", "blocked", "pending")],
              got.line + str(row))

f = Flow()


def track(title, fid):
    item = dict(DEFERRED, finding_id=fid)
    review_route.track_lows(f.ctx, {}, [item], {fid: dict(FOUND, id=fid, title=title)}, [], lambda _phase: None)
    return item


track("a nit in z", "r0-1")
listed = [(i["source"], i["status"]) for i in signoff.items(f.flow)]
h.test_result("a missing low tracker is one listed item and creates nothing",
              listed == [("low_tracker", "pending")] and f.filed() == [], str(listed))
f.run("signoff", "--followups", "recommended")
made = f.filed()
track("another nit", "r0-2")
h.test_result("a tracker that exists gets its line at once, with no new item",
              len(made) == 1 and f.filed() == made and signoff.open_items(f.flow) == []
              and any("another nit" in p.read_text() for p in (f.origin / "flow3" / "issues").glob("*.md")), str(made))

# ---- an item the privacy check refuses ----------------------------------------------------------
f = Flow()
f.add("a")
f.add("b")
real_hits = human_steps.private_hits
human_steps.private_hits = lambda flow, text: ("s1",) if "Body a" in text else ()
try:
    res = signoff.apply(f.ctx, {"f1": "later", "f2": "later"})
finally:
    human_steps.private_hits = real_hits
h.test_result("a refused item fails with the step named, and the others are still filed",
              [r.ok for r in res] == [False, True] and "s1" in res[0].line and f.statuses() == ["failed", "done"]
              and f.filed() == ["Title b"], repr((res, f.statuses(), f.filed())))

# ---- low lines the person already decided -------------------------------------------------------
def low(key):
    return "- [ ] low %s <!-- flow3-low %s -->" % (key, key)


f = Flow()
signoff.add_lows(f.ctx, {"l1": low("k1")})
signoff.apply(f.ctx, {"f1": "leave"})
second = signoff.add_lows(f.ctx, {"l1": low("k1"), "l2": low("k2")})
rows = signoff.items(f.flow)
h.test_result("a new line after a declined tracker is a new item holding only the new line",
              second == "f2" and [(i["status"], i["tracker_lines"], i["finding_ids"]) for i in rows]
              == [("declined", [low("k1")], ["l1"]), ("pending", [low("k2")], ["l2"])], str(rows))
signoff.apply(f.ctx, {"f2": "leave"})
again = signoff.add_lows(f.ctx, {"l1": low("k1")})
h.test_result("only declined lines again: no new item, the holder's id",
              again == "f1" and len(signoff.items(f.flow)) == 2 and signoff.open_items(f.flow) == [], again)
f = Flow()
signoff.add_lows(f.ctx, {"l1": low("k1")})
signoff.save_choices(f.flow, {"f1": "later"})
h.test_result("an item being filed is not extended",
              signoff.add_lows(f.ctx, {"l2": low("k2")}) == "f2"
              and signoff.items(f.flow)[0]["tracker_lines"] == [low("k1")], str(signoff.items(f.flow)))

# ---- the same problem again, with more to it ----------------------------------------------------
f = Flow()
f.add("a")
signoff.add(f.ctx, {}, followups.Finding("a2", "key-a", "T", "B", "", "finding a2", lambda: followups.NO_MATCH),
            lambda: None, source="plan", recommended="now", own_change=True)
row = signoff.items(f.flow)[0]
h.test_result("a re-add from this ticket's own change escalates the item and drops start now",
              row["own_change"] and row["finding_ids"] == ["a", "a2"] and row["recommended"] == "later"
              and [c["id"] for c in signoff.public_rows(f.flow)[0]["choices"]] == ["blocked", "later", "leave"], str(row))
f = Flow()
f.add("a", recommended="now")
f.add("a", own_change=True)
h.test_result("a recommendation the escalated item no longer allows becomes blocked",
              signoff.items(f.flow)[0]["recommended"] == "blocked", str(signoff.items(f.flow)))
signoff.drop_fixed(f.flow, ["a"])
f.add("a")
h.test_result("a dropped item that comes back is pending again", f.statuses() == ["pending"], str(f.statuses()))
signoff.apply(f.ctx, {"f1": "leave"})
rec, words = f.add("a")
h.test_result("a declined item stays declined", f.statuses() == ["declined"] and "leave" in words, words)

f = Flow()
f.add("a", finding_ids=["a", "b"])
h.test_result("one of two findings fixed keeps the item",
              signoff.drop_fixed(f.flow, ["a"]) == [] and f.statuses() == ["pending"])
h.test_result("both fixed drops it", signoff.drop_fixed(f.flow, ["a", "b"]) == ["f1"] and f.statuses() == ["dropped"])


# ---- a finding already tracked ------------------------------------------------------------------
def tracked(closed=False, same_title=False):
    """A flow with one item matched to issue #4242, listed for "blocked"."""
    f = Flow()
    issues = f.origin / "flow3" / "issues"
    (issues / "4242.md").write_text("# Old one\n\nBody.\n")
    signoff.add(f.ctx, {}, followups.Finding("a", "key-a", "Title a", "Body a", "", "finding a",
                                             lambda: followups.Match(4242, "likely")),
                lambda: None, source="review", recommended="blocked")
    if closed:
        (issues / "4242.closed").write_text("")
    if same_title:
        (issues / "4243.md").write_text("# Title  A!\n\nBody.\n")
    return f


f = tracked()
res = signoff.apply(f.ctx, {"f1": "blocked"})
h.test_result("a matched item chosen blocked queues that issue and creates nothing",
              res[0].ok and f.filed() == ["Old one"] and f.queued() == {"Title a": [f.n]}
              and signoff.items(f.flow)[0]["issue"] == 4242, repr((res, f.filed(), f.queued())))
f = tracked(closed=True)
res = signoff.apply(f.ctx, {"f1": "later"})
h.test_result("a match closed since it was listed is not used; a new issue is filed",
              res[0].ok and f.filed() == ["Old one", "Title a"] and signoff.items(f.flow)[0]["issue"] != 4242,
              repr((res, f.filed())))
f = tracked(closed=True, same_title=True)
res = signoff.apply(f.ctx, {"f1": "later"})
h.test_result("an open issue with exactly the same title is used instead",
              res[0].ok and signoff.items(f.flow)[0]["issue"] == 4243 and len(f.filed()) == 2, repr((res, f.filed())))

f = tracked(closed=True, same_title=True)
res = signoff.apply(f.ctx, {"f1": "now"})
status = signoff.status_text(signoff.items(f.flow)[0])
h.test_result("a same-title issue that was never shown is not queued, and the status says why",
              res[0].ok and f.queued() == {} and len(f.filed()) == 2 and "not queued: #4243" in status
              and "not queued: #4243" in res[0].line, repr((res, status, f.queued())))

# ---- the same problem filed from a card ---------------------------------------------------------
f = Flow()
rec, _ = f.add("a")
f.flow.set_data("review", {"filed": {"a": dict(rec)}})
mine = {"filed": {"a": dict(rec)}}
signoff.close_as(f.flow, "key-a", 77, mine)
row = signoff.items(f.flow)[0]
h.test_result("close_as settles the listed item as that issue, on the stored and the caller's records",
              row["status"] == "done" and row["matched"] and row["issue"] == 77 and signoff.open_items(f.flow) == []
              and mine["filed"]["a"]["issue"] == 77 and f.flow.data("review")["filed"]["a"]["issue"] == 77,
              str((row, mine)))

f = Flow()
f.add("a")
real_back = signoff._write_back
signoff._write_back = lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())
try:
    signoff.apply(f.ctx, {"f1": "later"})
except KeyboardInterrupt:
    pass
finally:
    signoff._write_back = real_back
left = f.statuses()
signoff.apply(f.ctx, {})
h.test_result("a stop before the follow-on writes leaves the item filing, and the next run finishes it once",
              left == ["filing"] and f.statuses() == ["done"] and f.filed() == ["Title a"], str((left, f.filed())))

# ---- failures -----------------------------------------------------------------------------------
f = Flow()
signoff.add_lows(f.ctx, {"l1": low("k1")})
real_add = low_tracker_issue.add


def offline(*a, **k):
    raise ProviderError("offline")


low_tracker_issue.add = offline
try:
    res = signoff.apply(f.ctx, {"f1": "later"})
finally:
    low_tracker_issue.add = real_add
row = signoff.items(f.flow)[0]
h.test_result("a tracker that cannot be updated fails the item and keeps its lines",
              not res[0].ok and row["status"] == "failed" and row["tracker_lines"] == [low("k1")]
              and "offline" in row["error"], str(row))
try:
    signoff.parse_choices(f.flow, ["f1=later", "f1=leave"])
    said = ""
except ValueError as exc:
    said = str(exc)
h.test_result("two choices for one item are refused", "two choices" in said, said)

h.summarize_and_exit()
