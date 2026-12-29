#!/usr/bin/env python3
"""The Flow v3 command line, driven in-process with fake stages (no model calls)."""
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
from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-cli-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")  # no personal principles file leaks in
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from scripts.flow3 import cli, codepin, detach, principles, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGES = flow3_fake_stages.REGISTRY


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, with_config=True):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    seeded_repo(TMP, origin, clone, {"README.md": "hi\n"}, set_head=True)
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


h = Harness("Flow v3 cli")

# ---- init, doctor ---------------------------------------------------------------------------
bare = make_repo("bare", with_config=False)
rc, out, err = call(["init", "--repo-root", str(bare)])
h.test_result("init without a detectable check still writes, loudly, exit 0",
              rc == 0 and repoconfig.external_config_file(bare).exists() and "check.full" in out, out + err)
h.test_result("init writes outside the repo by default, leaving the checkout untouched",
              not (bare / ".claude").exists() and sh(["git", "status", "--porcelain"], bare) == "", out)
inrepo = make_repo("inrepo", with_config=False)
rc, out, err = call(["init", "--repo-root", str(inrepo), "--in-repo", "--set", "check.full=true"])
h.test_result("init --in-repo writes .claude/flow.yaml in the repo",
              rc == 0 and (inrepo / ".claude/flow.yaml").exists()
              and not repoconfig.external_config_file(inrepo).exists(), out + err)
rc, out, err = call(["init", "--repo-root", str(bare)])
h.test_result("init refuses to overwrite", rc == 1 and "--force" in err, err)
rc, out, err = call(["init", "--repo-root", str(bare), "--force", "--set", "check.full=true",
                     "--set", "protected_paths=db/migrations,package-lock.json", "--set", "provider=local"])
cfg = repoconfig.load(bare)
h.test_result("init --force --set writes a file that parses, with list and dotted keys",
              rc == 0 and cfg.check_full == "true" and cfg.protected_paths == ("db/migrations", "package-lock.json"),
              out + err)
rc, out, err = call(["init", "--repo-root", str(bare), "--force", "--set", "nope=1"])
h.test_result("init rejects an unknown --set key", rc == 1 and "KEY=VALUE" in err, err)

outside_repo = make_repo("outside-apply", with_config=False)
outside_file = repoconfig.external_config_file(outside_repo)
outside_file.parent.mkdir(parents=True, exist_ok=True)
outside_file.write_text('provider: "local"\ncheck:\n  full: "true"\nquestions:\n  panel_stances: true\n'
                        '  consensus: apply\n')
rc, out, err = call(["init", "--repo-root", str(outside_repo), "--in-repo", "--force",
                     "--set", "questions.panel_stances=true", "--set", "questions.consensus=apply"])
h.test_result("init --in-repo consensus NOTE names the outside file that wins, and its apply value",
              rc == 0 and "effective value is show" not in out and str(outside_file) in out
              and "consensus is apply" in out and "is in force and decides" in out
              and "its questions.consensus is apply." in out, out + err)


def consensus_note_over(text):
    """`init --in-repo` asking for apply while the outside flow.yaml, which is in force, holds `text`."""
    outside_file.write_text(text)
    return call(["init", "--repo-root", str(outside_repo), "--in-repo", "--force",
                 "--set", "questions.panel_stances=true", "--set", "questions.consensus=apply"])


rc, out, err = consensus_note_over('provider: "local"\ncheck:\n  full: "true"\nquestions:\n  panel_stances: true\n'
                                   '  consensus: show\n')
h.test_result("init --in-repo consensus NOTE reports show when the outside file in force says show",
              rc == 0 and str(outside_file) in out and "its questions.consensus is show." in out
              and "effective value is show" not in out and "does not load" not in out, out + err)
for label, text, reason in (
        ("invalid", 'provider: "local"\ncheck:\n  full: "true"\nquestions:\n  consensus: bogus\n',
         "must be show or apply"),
        ("unparseable", 'provider: "local"\ncheck: [\n', None)):
    outside_file.write_text(text)
    try:
        repoconfig.load(outside_repo)
        load_error = ""
    except repoconfig.ConfigError as exc:
        load_error = str(exc)
    rc, out, err = consensus_note_over(text)
    h.test_result("init --in-repo consensus NOTE says an %s outside file does not load, and why" % label,
                  rc == 0 and bool(load_error) and (reason is None or reason in load_error)
                  and str(outside_file) in out and "is in force and decides, and it does not load: " + load_error in out
                  and "doctor" in out and "its questions.consensus is" not in out
                  and outside_file.read_text() == text, out + err)

proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
rc, out, err = call(["run", "1", "--repo-root", str(proj)])
h.test_result("run is refused until doctor has passed", rc == 1 and "doctor" in err, err)
rc, out, err = call(["doctor", "--repo-root", str(proj)])
h.test_result("doctor passes on a good config", rc == 0 and "passed" in out, out + err)

# ---- run to the gate --------------------------------------------------------------------------
plan({})
real_head = codepin.checkout_head
codepin.checkout_head = lambda: "c0ffee0000"  # never the real checkout's commit
try:
    rc, out, err = call(["run", "1", "--repo-root", str(proj)])
finally:
    codepin.checkout_head = real_head
fl = flow_of(REPO, 1)
h.test_result("run takes the title from the provider and reaches the merge gate",
              rc == 0 and fl is not None and fl.get("title") == "Ticket 1" and status_of(REPO, 1) == "merge_gate"
              and "gate 1" in out, out + err)
starts = [e for e in fl.events() if e["kind"] == "driver_start"] if fl is not None else []
h.test_result("#984: a driving run records one driver_start event with the code commit, before the first stage",
              len(starts) == 1 and starts[0]["code_head"] == "c0ffee0000" and starts[0]["failed_imports"] == []
              and [e["kind"] for e in fl.events()].index("driver_start")  # type: ignore[union-attr]
              < [e["kind"] for e in fl.events()].index("stage_start"), str(starts))  # type: ignore[union-attr]
call(["status", "--repo-root", str(proj)])
h.test_result("#984: a read-only command records no driver_start",
              len([e for e in fl.events() if e["kind"] == "driver_start"]) == 1)  # type: ignore[union-attr]
rc, out, err = call(["run", "1", "--repo-root", str(proj)])
h.test_result("run twice is refused", rc == 1 and "exists" in err, err)
rc, out, err = call(["run", "99", "--repo-root", str(proj)])
h.test_result("run for a missing issue is one error line", rc == 1 and err.count("\n") == 1, err)

# ---- merge decisions ---------------------------------------------------------------------------
rc, out, err = call(["gate", "1", "--repo", REPO])
h.test_result("gate prints the merge screen", rc == 0 and "MERGE GATE" in out, out + err)
rc, out, err = call(["merge", "1", "--repo", REPO, "--send-back", "  "])
h.test_result("send-back with empty notes is refused", rc == 1 and "notes" in err, err)
rc, out, err = call(["merge", "1", "--repo", REPO])
h.test_result("merge with no choice is a usage error", rc == 1, err)
rc, out, err = call(["merge", "1", "--repo", REPO, "--merge", "--stop"])
h.test_result("merge choices are mutually exclusive", rc == 1, err)

launched = []
real_launch = detach.launch_detached
detach.launch_detached = lambda args, log: launched.append((list(args), str(log))) or 4242
rc, out, err = call(["merge", "1", "--repo", REPO, "--send-back", "tighten the docs"])
fl = flow_of(REPO, 1)
h.test_result("send-back saves the direction and the notes, then detaches a drive child",
              rc == 0 and launched and launched[-1][0][:4] == ["drive", REPO, "1", "merge_decision"]
              and "send_back" in launched[-1][0] and "tighten the docs" in launched[-1][0]
              and fl.data("sendback") == {"notes": "tighten the docs", "handled": False, "items": ["sb1-1"]}
              and [(i["id"], i["source"], i["status"]) for i in fl.data("mustdo")["items"]] == [("sb1-1", "sendback", "open")]
              and any("tighten the docs" in str(d.get("text")) for d in fl.get("directions")),
              "%s %s" % (launched, out + err))
rc, out, err = call(["merge", "1", "--repo", REPO, "--update"])
h.test_result("--update detaches a drive child with the update decision",
              rc == 0 and launched[-1][0][:4] == ["drive", REPO, "1", "merge_decision"]
              and "update" in launched[-1][0], "%s %s" % (launched, out + err))
rc, out, err = call(["merge", "1", "--repo", REPO, "--finish", "sonnet"])
fl = flow_of(REPO, 1)
h.test_result("--finish sonnet records the model and drives a finish decision",
              rc == 0 and launched[-1][0][:4] == ["drive", REPO, "1", "merge_decision"] and "finish" in launched[-1][0]
              and fl.data("finish") == {"model": "sonnet", "done": False}, "%s %s" % (launched[-1], out + err))
n = len(launched)
rc, out, err = call(["merge", "1", "--repo", REPO, "--finish", "hand"])
h.test_result("--finish hand drives nothing and says how to resume", rc == 0 and len(launched) == n
              and "resume 1 --commit" in out, out + err)
detach.launch_detached = real_launch
rc, out, err = call(["merge", "1", "--repo", REPO, "--send-back", "tighten the docs", "--wait"])
fl = flow_of(REPO, 1)
h.test_result("send-back --wait drives in this process, back to the gate",
              rc == 0 and status_of(REPO, 1) == "merge_gate" and fl.flow_state().sendbacks == 1, out + err)
rc, out, err = call(["merge", "1", "--repo", REPO, "--stop", "not now", "--wait"])
h.test_result("--stop stops with the human's words and exits 2", rc == 2 and "not now" in out
              and status_of(REPO, 1) == "stopped", out + err)
rc, out, err = call(["merge", "1", "--repo", REPO, "--merge"])
h.test_result("merge when not at the gate is refused", rc == 1 and "not at the merge gate" in err, err)
rc, out, err = call(["resume", REPO, "1"])
h.test_result("resume of a human stop at the gate returns to the gate", rc == 0 and status_of(REPO, 1) == "merge_gate",
              out + err)
# ---- the red-sweep hold on --merge (#792 part 3) ----------------------------------------------
import dataclasses  # noqa: E402
from scripts.flow3 import mainsweep  # noqa: E402


def flow_files(f):
    return {str(q): q.read_bytes() for q in sorted(f.path.rglob("*")) if q.is_file()}


sweep_file = mainsweep.state_path(proj)
assert sweep_file is not None
mainsweep.write_state(sweep_file, {"last_green": "a" * 40, "red": {"tip": "c" * 40, "suspects": ["x 1"], "merges": 1}})
fl = flow_of(REPO, 1)
before = flow_files(fl)
rc, out, err = call(["merge", "1", "--repo", REPO, "--merge"])
h.test_result("--merge while the newest sweep is red is refused with the hold and how to lift it",
              rc == 1 and "The default branch is red: the full check failed on cccccccccccc (1 merges since the last "
              "green sweep). Main is frozen: no merges until it is green." in err and "Merges are held." in err
              and "main-check --force" in err
              and "--merge --while-red" in err, err)
h.test_result("a held --merge records nothing: no merge_decision event, flow files and status unchanged",
              flow_files(fl) == before and status_of(REPO, 1) == "merge_gate"
              and not any(e["kind"] == "merge_decision" for e in fl.events()), err)
rc, out, err = call(["merge", "1", "--repo", REPO, "--send-back", "x", "--while-red"])
h.test_result("--while-red without --merge is a usage error", rc == 1 and "--while-red goes with --merge" in err, err)
h.test_result("--while-red without --merge records nothing", flow_files(fl) == before)

launched = []
detach.launch_detached = lambda args, log: launched.append((list(args), str(log))) or 4243
try:
    saved_sendback = fl.data("sendback")
    rc, out, err = call(["merge", "1", "--repo", REPO, "--send-back", "tighten the docs"])
    h.test_result("--send-back is never held by a red sweep",
                  rc == 0 and launched and "send_back" in launched[-1][0], out + err)
    fl.set_data("sendback", saved_sendback)
    launched.clear()
    rc, out, err = call(["merge", "1", "--repo", REPO, "--merge", "--while-red"])
    journal = (fl.path / "journal.md").read_text()
    h.test_result("--merge --while-red proceeds and journals that the human merged while red",
                  rc == 0 and launched and launched[-1][0][:4] == ["drive", REPO, "1", "merge_decision"]
                  and "merge" in launched[-1][0]
                  and "merged while the default branch was red" in journal and "cccccccccccc" in journal,
                  out + err + journal[-300:])
    launched.clear()
    real_load = repoconfig.load
    cli.repoconfig.load = lambda root: dataclasses.replace(real_load(root), check_sweep_every=0)  # type: ignore
    try:
        rc, out, err = call(["merge", "1", "--repo", REPO, "--merge"])
    finally:
        cli.repoconfig.load = real_load  # type: ignore
    h.test_result("check.sweep_every 0 never holds, even with an old red in the file",
                  rc == 0 and launched and "Merges are held" not in err, out + err)
    launched.clear()
    sweep_file.write_text("{not json")
    rc, out, err = call(["merge", "1", "--repo", REPO, "--merge"])
    h.test_result("an unreadable sweep state never holds: one stderr line, the merge goes ahead",
                  rc == 0 and launched and len(err.strip().splitlines()) == 1 and "not held" in err, out + err)
    launched.clear()
    sweep_file.unlink()
    rc, out, err = call(["merge", "1", "--repo", REPO, "--merge"])
    h.test_result("no red sweep: --merge goes ahead as before", rc == 0 and launched and err == "", out + err)
finally:
    detach.launch_detached = real_launch
h.test_result("the hold tests leave the flow at the gate", status_of(REPO, 1) == "merge_gate")

rc, out, err = call(["merge", "1", "--repo", REPO, "--merge", "--wait"])
h.test_result("--merge finishes the flow", rc == 0 and status_of(REPO, 1) == "done" and "done" in out, out + err)

# ---- stop, resume -----------------------------------------------------------------------------
plan({"2": {"plan": {"mode": "stop"}}})
rc, out, err = call(["run", "2", "--repo-root", str(proj)])
h.test_result("a stage stop prints the stop screen and exits 2", rc == 2 and "STOPPED" in out
              and "fake stop" in out, out + err)
rc, out, err = call(["stop-screen", "2", "--repo", REPO])
h.test_result("stop-screen shows the stop", rc == 0 and "fake stop at plan" in out, out)
plan({})
rc, out, err = call(["resume", "2", "--repo-root", str(proj)])
h.test_result("resume by issue alone (cwd repo) continues to the gate", rc == 0 and status_of(REPO, 2) == "merge_gate",
              out + err)
rc, out, err = call(["resume", REPO, "777"])
h.test_result("resume of an unknown flow is exit 1", rc == 1, err)
rc, out, err = call(["why", "2", "nothing", "--repo", REPO])
h.test_result("why on an unknown query answers, exit 0", rc == 0 and "No decision" in out, out)

# ---- parking, answering ----------------------------------------------------------------------------
plan({"3": {"plan": {"mode": "needs_human"}}, "4": {"plan": {"mode": "needs_human"}}})
rc3, out3, _ = call(["run", "3", "--repo-root", str(proj)])
rc4, out4, _ = call(["run", "4", "--repo-root", str(proj)])
h.test_result("a park exits 0 and points at the inbox", rc3 == 0 and rc4 == 0 and "inbox" in out3
              and status_of(REPO, 3) == "waiting_human", out3 + out4)
rc, out, err = call(["inbox", "--repo", REPO])
h.test_result("inbox shows both questions in full", rc == 0 and "q-3-plan" in out and "q-4-plan" in out
              and "Go ahead" in out and "answer 3" in out, out)
rc, out, err = call(["answer", "3", "--repo", REPO], "")
h.test_result("answer with nothing on stdin is refused", rc == 1 and "stdin" in err, err)
launched.clear()
detach.launch_detached = lambda args, log: launched.append((list(args), str(log))) or 4243
rc, out, err = call(["answer", "3", "--repo", REPO], "q-3-plan: go\n")
detach.launch_detached = real_launch
h.test_result("answer records, then detaches `drive ... answered` by default",
              rc == 0 and launched and launched[-1][0] == ["drive", REPO, "3", "answered"]
              and "All answered" in out, "%s %s" % (launched, out + err))
# what the detached child does, in process:
rc, out, err = call(["drive", REPO, "3", "answered"])
h.test_result("the drive child sends `answered` and the flow runs on to the gate",
              rc == 0 and status_of(REPO, 3) == "merge_gate", out + err)
rc, out, err = call(["drive", REPO, "3", "answered"])
h.test_result("a repeated drive event is a one-line error, not a crash", rc == 1 and err.count("\n") == 1, err)

# reply across two flows: 4 still parked; 5 parks fresh
plan({"4": {"plan": {"mode": "needs_human"}}, "5": {"plan": {"mode": "needs_human"}}})
call(["run", "5", "--repo-root", str(proj)])
blocks = cli.split_reply("#4: q-4-plan: go\nmore for four\n#5: q-5-plan: go")
h.test_result("split_reply gives each block its own text (rest of the header line included)",
              blocks == [(4, "q-4-plan: go\nmore for four"), (5, "q-5-plan: go")], str(blocks))
h.test_result("split_reply marks unheaded text as issue 0", cli.split_reply("hello\n") == [(0, "hello")])
rc, out, err = call(["reply", "--repo", REPO], "intro line\n#4: q-4-plan: go\n")
h.test_result("text before the first header is refused", rc == 1 and "header" in err, err)
rc, out, err = call(["reply", "--repo", REPO], "q-4-plan: go\n")
h.test_result("an unheaded reply with two open tickets lists them", rc == 1 and "#4" in err and "#5" in err, err)
rc, out, err = call(["reply", "--repo", REPO, "--wait"], "#4: q-4-plan: go\n#5: q-5-plan: go\n")
h.test_result("reply answers both tickets and drives both to the gate",
              rc == 0 and status_of(REPO, 4) == "merge_gate" and status_of(REPO, 5) == "merge_gate", out + err)
rc, out, err = call(["reply", "--repo", REPO], "#4: hi\n#4: again\n")
h.test_result("two blocks for one issue are refused", rc == 1, err)

# a partly answered batch stays parked
plan({"6": {"plan": {"mode": "needs_human"}}})
call(["run", "6", "--repo-root", str(proj)])
rc, out, err = call(["answer", "6", "--repo", REPO, "--wait"], "q-6-plan: wait\n")
h.test_result("a fast-path answer completes the batch and the flow moves on", rc == 0
              and status_of(REPO, 6) == "merge_gate", out + err)

# ---- say, overrule ------------------------------------------------------------------------------------
rc, out, err = call(["say", "6", "keep", "the", "diff", "small", "--repo", REPO])
h.test_result("say saves a binding direction",
              rc == 0 and any(d["text"] == "keep the diff small" for d in flow_of(REPO, 6).get("directions")), out + err)
rc, out, err = call(["answer", "6", "--repo", REPO, "--wait"], "also mention the tests\n")
h.test_result("answer with no open question is kept as a direction", rc == 0 and "direction" in out
              and any(d["text"].startswith("also mention") for d in flow_of(REPO, 6).get("directions")), out + err)
rc, out, err = call(["overrule", "6", "q-6-plan", "wait", "--repo", REPO])
h.test_result("overrule needs a reason", rc == 1 and "--reason" in err, err)
rc, out, err = call(["overrule", "6", "q-6-plan", "wait", "--repo", REPO, "--reason", "I changed my mind"])
rows = [r for r in principles.read_decisions(REPO) if r.get("overruled")]
h.test_result("overrule marks the decision and adds a direction",
              rc == 0 and rows and rows[-1]["answer"] == "wait" and "send-back" in out
              and any("Overruled" in d["text"] for d in flow_of(REPO, 6).get("directions")), out + err)

# ---- principles ---------------------------------------------------------------------------------------
rc, out, err = call(["principles", "init", "--repo-root", str(proj), "--themes", "docs-follow-code,P-fail-closed"])
ext_principles = repoconfig.external_principles_file(proj)
text = ext_principles.read_text() if ext_principles.exists() else ""
h.test_result("principles init writes outside the repo by default", not (proj / "docs/principles.md").exists())
goal, plist = principles.parse(text, "project")
h.test_result("principles init writes the chosen seeds and a placeholder goal",
              rc == 0 and [p.id for p in plist] == ["P-docs-follow-code", "P-fail-closed"] and "Edit the Goal" in out,
              out + err + text)
class _Ctx:
    repo_root = proj
    cfg = repoconfig.load(proj)


h.test_result("a flow reads the principles file kept outside the repo",
              [p.id for p in principles.load_for(_Ctx)[1]][:2] == ["P-docs-follow-code", "P-fail-closed"])
rc, out, err = call(["principles", "init", "--repo-root", str(proj)])
h.test_result("principles init never overwrites", rc == 1 and "never overwritten" in err, err)
rc, out, err = call(["principles", "init", "--repo-root", str(inrepo), "--in-repo", "--themes", "P-fail-closed"])
h.test_result("principles init --in-repo writes the repo's own file",
              rc == 0 and (inrepo / "docs/principles.md").exists(), out + err)
rc, out, err = call(["principles", "init", "--repo-root", str(inrepo)])
h.test_result("principles init refuses an outside file the repo's own would shadow",
              rc == 1 and "wins over" in err, err)
rc, out, err = call(["principles", "suggest", "--repo", REPO])
h.test_result("principles suggest works with little history", rc == 0, out + err)
rc, out, err = call(["principles", "init", "--repo-root", str(bare), "--themes", "bogus"])
h.test_result("principles init rejects an unknown theme", rc == 1 and "unknown theme" in err, err)

# ---- detach on run, status, usage -----------------------------------------------------------------------
launched.clear()
detach.launch_detached = lambda args, log: launched.append((list(args), str(log))) or 4244
rc, out, err = call(["run", "7", "--repo-root", str(proj), "--detach"])
detach.launch_detached = real_launch
h.test_result("run --detach creates the flow in the parent and launches `drive ... resume`",
              rc == 0 and flow_of(REPO, 7) is not None and launched[-1][0] == ["drive", REPO, "7", "resume"]
              and launched[-1][1].endswith("driver.log"), "%s %s" % (launched, out + err))
rc, out, err = call(["status", "--repo", REPO, "--json"])
doc = json.loads(out)
h.test_result("status --json lists every flow with cost and stage",
              rc == 0 and {f["issue"] for f in doc["flows"]} >= {1, 2, 3, 6, 7} and "today" in doc, out[:300])
rc, out, err = call(["status"])
h.test_result("status with no repo shows all repos", rc == 0 and "FLOWS" in out and "Today" in out, out)
h.test_result("bad usage exits 1", call(["bogus"])[0] == 1 and call([])[0] == 1 and call(["run"])[0] == 1)
h.test_result("--help exits 0", call(["--help"])[0] == 0)

# ---- tests-command ----------------------------------------------------------------------------
tc = make_repo("testscmd")
rc, out, err = call(["doctor", "--repo-root", str(tc)])
rc, out, err = call(["tests-command", "*.rs", "cargo test -- {names}", "--repo-root", str(tc), "--no-check"])
h.test_result("tests-command saves the entry, prints the list and keeps the doctor pass",
              rc == 0 and "*.rs  ->  cargo test -- {names}" in out
              and repoconfig.load(tc).check_tests_by_pattern == (("*.rs", "cargo test -- {names}"),)
              and repoconfig.doctor_passed(tc), out + err)
rc, out, err = call(["tests-command", "*.rs", "cargo test", "--repo-root", str(tc)])
h.test_result("tests-command with no placeholder is one error line and exit 1",
              rc == 1 and "{files}" in err and err.count("\n") == 1, err)

# -- tests-command output: migration note, Replaced, the doctor --checks hint -----------
tc2 = make_repo("testscmd2")
rc, out, err = call(["doctor", "--repo-root", str(tc2)])
# First save with one-command migration
(tc2 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests: "bun test {files}"\n')
subprocess.run(["git", "add", "-A"], cwd=str(tc2), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
subprocess.run(["git", "commit", "-q", "-m", "one-cmd"], cwd=str(tc2), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
subprocess.run(["git", "push", "-q", "origin", "main"], cwd=str(tc2), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
rc, out, err = call(["doctor", "--repo-root", str(tc2)])
rc, out, err = call(["tests-command", "*.rs", "cargo test -- {names}", "--repo-root", str(tc2), "--no-check"])
h.test_result("tests-command over a one-command check.tests notes that the old command was kept under *",
              rc == 0 and "  *.rs  ->  cargo test -- {names}\n  *  ->  bun test {files}\n" in out
              and "NOTE: the one command was kept under `*` (catch-all)." in out, out)
h.test_result("tests-command ends by suggesting the driver's doctor --checks",
              out.rstrip("\n").splitlines()[-1] == "The command has not been run yet. Try `python3 -m scripts.flow3 "
              "doctor --checks` to validate it, then resume the flow.", out)

rc, out, err = call(["tests-command", "*.rs", "cargo nextest run {names}", "--repo-root", str(tc2), "--no-check"])
h.test_result("tests-command on a pattern already there says Replaced and has no NOTE",
              rc == 0 and "Replaced the command for *.rs.\n" in out and "NOTE:" not in out
              and "  *.rs  ->  cargo nextest run {names}\n  *  ->  bun test {files}\n" in out, out)

# Saving `*` over a one-command check.tests replaces that command: no "kept under *" note, no migration.
tc3 = make_repo("testscmd3")
(tc3 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests: "bun test {files}"\n')
subprocess.run(["git", "add", "-A"], cwd=str(tc3), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
subprocess.run(["git", "commit", "-q", "-m", "one-cmd-star"], cwd=str(tc3), check=True, stdout=subprocess.PIPE,
               stderr=subprocess.PIPE)
rc, out, err = call(["tests-command", "*", "bun test --rerun {files}", "--repo-root", str(tc3), "--no-check"])
h.test_result("tests-command '*' over a one-command check.tests is a replace, with no kept-under-* NOTE",
              rc == 0 and "Replaced the command for *.\n" in out and "NOTE:" not in out
              and "  *  ->  bun test --rerun {files}\n" in out and "kept under" not in out, out + err)

# ---- abandon ------------------------------------------------------------------------------------------
rc, out, err = call(["abandon", "6", "--repo", REPO])
h.test_result("abandon refuses a flow that is not stopped without a yes", rc == 1
              and "Nothing was moved. Putting this flow away needs a yes" in err
              and flow_of(REPO, 6) is not None, out + err)
call(["merge", "6", "--repo", REPO, "--stop", "wrong ticket", "--wait"])
old_path = flow_of(REPO, 6).path
# The first, pre-lock status read raises FileNotFoundError when a concurrent abandon has moved the directory:
# that must be the one-line 'no flow for issue' error, not a traceback.
_real_fs = FlowDir.flow_state
_fs_calls = {"n": 0}


def _gone_on_first_read(self):
    _fs_calls["n"] += 1
    if _fs_calls["n"] == 1:
        raise FileNotFoundError(str(self.path))
    return _real_fs(self)


FlowDir.flow_state = _gone_on_first_read
try:
    rc, out, err = call(["abandon", "6", "--repo", REPO])
finally:
    FlowDir.flow_state = _real_fs
h.test_result("abandon whose flow vanished before the first status read is one 'no flow for issue' line",
              rc == 1 and err.strip() == "no flow for issue 6" and old_path.exists(), out + err)
# The flow is read before the locks and again under them. A flow that changed by then (here: a resume got in
# between) must not be moved.
from types import SimpleNamespace  # noqa: E402


def abandon_with_status_changed_under_the_locks(status):
    """Run abandon on flow 6, whose status reads as `status` from the moment the put-away locks are held.
    Returns (rc, out, err, number of status reads made under the locks)."""
    real_locks, real_state = cli._put_away_locks, FlowDir.flow_state
    reads = {"n": 0}

    def changed(self):
        reads["n"] += 1
        return SimpleNamespace(status=status)

    @contextlib.contextmanager
    def locks(flow):
        with real_locks(flow):
            FlowDir.flow_state = changed
            try:
                yield
            finally:
                FlowDir.flow_state = real_state

    cli._put_away_locks = locks
    try:
        return call(["abandon", "6", "--repo", REPO]) + (reads["n"],)
    finally:
        cli._put_away_locks = real_locks


rc, out, err, under_lock = abandon_with_status_changed_under_the_locks("waiting_human")
h.test_result("abandon reads the flow again under the locks and refuses one that changed since it was shown",
              rc == 1 and cli.put_away.CHANGED_TEXT in err and old_path.exists() and under_lock >= 1, out + err)
rc, out, err = call(["abandon", "6", "--repo", REPO])
moved = list((old_path.parent.parent / cli.ABANDONED_DIR / old_path.parent.name).glob(old_path.name + "-*"))
h.test_result("abandon moves a stopped flow's record away, whole",
              rc == 0 and flow_of(REPO, 6) is None and not old_path.exists() and len(moved) == 1
              and (moved[0] / "state.json").exists() and str(moved[0]) in out, out + err)
rc, out, err = call(["status", "--repo", REPO])
h.test_result("an abandoned flow leaves status, and the other flows still list",
              rc == 0 and old_path.name not in out and flow_of(REPO, 5).name in out, out + err)
rc, out, err = call(["inbox", "--repo", REPO])
h.test_result("the inbox still works with an abandoned record on disk", rc == 0, out + err)
# A process that looked the flow up before the abandon, then runs it: a FlowGone, not a traceback.
from scripts.flow3 import engine  # noqa: E402
from scripts.flow3.types import Event  # noqa: E402
try:
    engine.run_flow(FlowDir(old_path), Event("stage_done", stage="x", info={}), {}, lambda f: None)
    gone_msg = None
except engine.FlowGone as exc:
    gone_msg = str(exc)
h.test_result("a run on a flow moved away after lookup reports 'no flow for issue', not a traceback",
              gone_msg is not None and gone_msg.startswith("no flow for issue"), repr(gone_msg))
plan({})
rc, out, err = call(["run", "6", "--repo-root", str(proj)])
h.test_result("the issue can be run again from the start after an abandon",
              rc == 0 and status_of(REPO, 6) == "merge_gate", out + err)

# ---- abandon: the run lock and the re-check under it -----------------------------------------
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

call(["merge", "6", "--repo", REPO, "--stop", "again", "--wait"])
flow6 = flow_of(REPO, 6)
h.test_result("setup: flow 6 is stopped again for the lock tests", status_of(REPO, 6) == "stopped", "")

with nonblocking_flock(flow6.path / ".run.lock"):
    rc, out, err = call(["abandon", "6", "--repo", REPO])
h.test_result("abandon refuses, and moves nothing, while the run lock is held",
              rc == 1 and "already running" in err and flow6.path.exists(), out + err)

rc, out, err, under_lock = abandon_with_status_changed_under_the_locks("running")
h.test_result("abandon re-checks under the lock: a flow resumed after the first check is not moved",
              rc == 1 and "Its driver may still be working" in err and flow6.path.exists() and under_lock >= 1,
              out + err)

# -- #716: resume guard, release and engine-captured stop state (spec-blind round 2) ----------------
import dataclasses as _dc716  # noqa: E402
from scripts.flow3 import context as _context716, engine as _engine716, record as _record716  # noqa: E402
from scripts.flow3 import gitops as _gitops716, heal as _heal716  # noqa: E402
from scripts.flow3.steps import work as _work716  # noqa: E402
from types import SimpleNamespace as _SimpleNS716  # noqa: E402
from scripts.flow3.types import Event as _Event716, FlowStop as _FlowStop716, StageResult as _StageResult716  # noqa: E402

NOTHING716 = "resume refused: nothing changed in the worktree since this stop"
NOTE716 = "note: this stop has no recorded worktree state, so resume cannot tell whether anything changed"
_YML716 = ("provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n  timeout_secs: 60\n"
           "budget:\n  soft_usd: 15.0\n  hard_usd: 40.0\n")


def _repo716(name, protected=()):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    extra = ("protected_paths: [%s]\n" % ", ".join(protected)) if protected else ""
    files = {".claude/flow.yaml": _YML716 + extra, "README.md": "hi\n", "tests/test_a.py": "a = 1\n",
             "tests/test_b.py": "b = 1\n", "tests/test_c.py": "c = 1\n", "ci/gate.sh": "exit 0\n",
             "src/app.py": "x = 1\n"}
    seeded_repo(TMP, origin, clone, files, set_head=True)
    return clone


def _stages716(clone, calls, implement=None):
    def mk(name):
        def fn(c):
            calls.append(name)
            if name == "worktree":
                c.flow.set("worktree", str(clone))
                return _StageResult716("done")
            if name == "implement" and implement is not None:
                return implement(c)
            return _StageResult716("done", {"fix_needed": False} if name == "review" else {})
        return fn
    return {s: mk(s) for s in ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")}


def _start716(name, issue, clone, implement, spec=("tests/test_a.py",)):
    flow = FlowDir.create(name, issue, "Blocked " + name, clone)
    flow.set("protected", list(spec))
    _engine716.run_flow(flow, _Event716("start"), _stages716(clone, [], implement), _context716.build)
    return flow


def _resume716(argv, clone, calls, implement=None):
    err, out = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        rc = cli.main(argv, stages=_stages716(clone, calls, implement), build_ctx=_context716.build)
    return rc, err.getvalue()


def _blocked716(what, needs="other_file"):
    def impl(c):
        raise _heal716.blocked_stop(c, "implementer", {"status": "blocked", "blocked": {"needs": needs, "what": what},
                                                    "reason": "cannot finish from here"}, None, [])
    return impl


def _blockedrole716(what, role):
    def impl(c):
        raise _heal716.blocked_stop(c, role, {"status": "blocked", "blocked": {"needs": "other_file", "what": what},
                                              "reason": "cannot finish from here"}, None, [])
    return impl


def _first716(make_exc):
    seen = {"n": 0}

    def impl(c):
        seen["n"] += 1
        if seen["n"] == 1:
            raise make_exc(c)
        return _StageResult716("done")
    return impl


def _always716(make_exc):
    def impl(c):
        raise make_exc(c)
    return impl


def _done716(c):
    return _StageResult716("done")


def _unchanged716(flow):
    return (flow.path / "stop.json").exists() and flow.flow_state().status == "stopped"


def _released_none716(flow):
    return _work716.released_paths(flow) == [] and not _work716.resume_release_active(flow)


_popen716 = []
_real_popen716 = subprocess.Popen

# 10. unchanged other_file stop refuses a plain resume
_c10 = _repo716("f716-10")
_fl10 = _start716("f716-10", 10, _c10, _blocked716("cannot edit tests/test_a.py"))
_calls10 = []
_rc10, _err10 = _resume716(["resume", "f716-10", "10"], _c10, _calls10, _done716)
h.test_result("716-10 an unchanged other_file stop refuses a plain resume with nothing run or changed",
              _rc10 == 1 and NOTHING716 in _err10 and _calls10 == [] and _unchanged716(_fl10),
              "rc=%s err=%r calls=%r" % (_rc10, _err10, _calls10))

# 11. same with --detach: refused before any detached process is launched
_c11 = _repo716("f716-11")
_fl11 = _start716("f716-11", 11, _c11, _blocked716("cannot edit tests/test_a.py"))


def _spy716(*a, **k):
    # Matched below on the launch's own module argument: a worktree path can contain "drive".
    _popen716.append(a)
    return _real_popen716(*a, **k)


subprocess.Popen = _spy716
try:
    _rc11, _err11 = _resume716(["resume", "f716-11", "11", "--detach"], _c11, [], _done716)
finally:
    subprocess.Popen = _real_popen716
h.test_result("716-11 the same refusal with --detach launches no detached driver",
              _rc11 == 1 and NOTHING716 in _err11 and not any("scripts.flow3" in a[0] for a in _popen716)
              and _unchanged716(_fl11), "rc=%s err=%r popen=%r" % (_rc11, _err11, _popen716))

# 12. a tracked edit after the stop lets the resume through
_c12 = _repo716("f716-12")
_fl12 = _start716("f716-12", 12, _c12, _blocked716("cannot edit tests/test_a.py"))
(_c12 / "tests" / "test_a.py").write_text("a = 2\n")
_calls12 = []
_rc12, _err12 = _resume716(["resume", "f716-12", "12", "--commit"], _c12, _calls12, _done716)
h.test_result("716-12 an uncommitted edit to a tracked file lets resume run the stage once",
              _rc12 == 0 and _calls12.count("implement") == 1, "rc=%s err=%r calls=%r" % (_rc12, _err12, _calls12))

# 13. a stop from a real engine run, then an immediate engine resume: refused
_c13 = _repo716("f716-13")
_fl13 = _start716("f716-13", 13, _c13, _blocked716("cannot edit tests/test_a.py"))
_refused13 = False
try:
    _engine716.run_flow(_fl13, _Event716("resume"), _stages716(_c13, [], _done716), _context716.build)
except _engine716.ResumeRefused as exc:
    _refused13 = NOTHING716 in str(exc)
h.test_result("716-13 an engine-written stop refuses an immediate resume with no edit in between",
              _refused13 and _unchanged716(_fl13), "refused=%s" % _refused13)

# 14. limit and merge-contended stops still resume on an unchanged tree
for _issue14, _cls14 in ((14, "limit"), (114, "merge-contended")):
    _c14 = _repo716("f716-%d" % _issue14)
    _start716("f716-%d" % _issue14, _issue14, _c14,
              _always716(lambda c, k=_cls14: _FlowStop716(k, "stopped for the test")))
    _calls14 = []
    _rc14, _err14 = _resume716(["resume", "f716-%d" % _issue14, str(_issue14)], _c14, _calls14, _done716)
    h.test_result("716-14 a %s stop still resumes on an unchanged tree" % _cls14,
                  _rc14 == 0 and "implement" in _calls14 and NOTHING716 not in _err14,
                  "rc=%s err=%r calls=%r" % (_rc14, _err14, _calls14))

# 15. environment blocked stop still resumes on an unchanged tree
_c15 = _repo716("f716-15")
_start716("f716-15", 15, _c15, _first716(lambda c: _heal716.blocked_stop(
    c, "implementer", {"status": "blocked", "blocked": {"needs": "environment", "what": "node is missing"},
                       "reason": "environment"}, None, [])))
_calls15 = []
_rc15, _err15 = _resume716(["resume", "f716-15", "15"], _c15, _calls15, _done716)
h.test_result("716-15 an environment blocked stop still resumes on an unchanged tree",
              _rc15 == 0 and "implement" in _calls15 and NOTHING716 not in _err15,
              "rc=%s err=%r calls=%r" % (_rc15, _err15, _calls15))

# 16. an other_file stop with no recorded head/tree resumes with the notice
_c16 = _repo716("f716-16")
_fl16 = _start716("f716-16", 16, _c16, _blocked716("cannot edit tests/test_a.py"))
_old16 = _dc716.replace(_fl16.flow_state().stop, head="", tree="")
_fl16.set_flow_state(_dc716.replace(_fl16.flow_state(), stop=_old16))
_record716.write_stop(_fl16, _old16)
_calls16 = []
_rc16, _err16 = _resume716(["resume", "f716-16", "16"], _c16, _calls16, _done716)
h.test_result("716-16 an old other_file stop with no recorded worktree state resumes with a notice",
              _rc16 == 0 and NOTE716 in _err16 and "implement" in _calls16,
              "rc=%s err=%r calls=%r" % (_rc16, _err16, _calls16))

# 17. the engine records head, tree and worktree on the stop and in stop.json
_c17 = _repo716("f716-17")
_fl17 = _start716("f716-17", 17, _c17, _blocked716("cannot edit tests/test_a.py"))
_st17 = _fl17.flow_state().stop
_disk17 = _record716.read_stop(_fl17) or {}
h.test_result("716-17 an engine stop records worktree, head and tree in state.json and stop.json",
              _st17.worktree == str(_c17) and _st17.head == _gitops716.head_sha(_c17) and _st17.tree != ""
              and _st17.tree == _gitops716.worktree_fingerprint(_c17)
              and _disk17.get("head") == _st17.head and _disk17.get("tree") == _st17.tree
              and _disk17.get("worktree") == _st17.worktree, repr(_st17))

# 18. a flow.yaml-protected path is refused and nothing is released
_c18 = _repo716("f716-18", protected=["ci/gate.sh"])
_fl18 = _start716("f716-18", 18, _c18, _blocked716("cannot edit tests/test_a.py and ci/gate.sh"),
                  spec=("ci/gate.sh", "tests/test_a.py"))
_calls18 = []
_rc18, _err18 = _resume716(["resume", "f716-18", "18", "--release", "--path=ci/gate.sh"], _c18, _calls18, _done716)
h.test_result("716-18 a flow.yaml-protected path is refused and nothing is released",
              _rc18 == 1 and "resume refused: ci/gate.sh is protected by flow.yaml and is never released" in _err18
              and _released_none716(_fl18) and _unchanged716(_fl18) and _calls18 == [],
              "rc=%s err=%r" % (_rc18, _err18))

# 19. a legal path mixed with a protected one: refused as a whole
_c19 = _repo716("f716-19", protected=["ci/gate.sh"])
_fl19 = _start716("f716-19", 19, _c19, _blocked716("cannot edit tests/test_a.py and ci/gate.sh"),
                  spec=("ci/gate.sh", "tests/test_a.py"))
_calls19 = []
_rc19, _err19 = _resume716(["resume", "f716-19", "19", "--release", "--path=tests/test_a.py", "--path=ci/gate.sh"],
                           _c19, _calls19, _done716)
h.test_result("716-19 a legal path mixed with a protected one refuses the whole request",
              _rc19 == 1 and _released_none716(_fl19) and _unchanged716(_fl19) and _calls19 == [],
              "rc=%s err=%r" % (_rc19, _err19))

# 20. a spec file not named by the stop is refused
_c20 = _repo716("f716-20")
_fl20 = _start716("f716-20", 20, _c20, _blocked716("cannot edit tests/test_a.py"),
                  spec=("tests/test_a.py", "tests/test_c.py"))
_rc20, _err20 = _resume716(["resume", "f716-20", "20", "--release", "--path=tests/test_c.py"], _c20, [], _done716)
h.test_result("716-20 a spec file not in the stop's blocked files is refused",
              _rc20 == 1 and "is not one of the files this stop is blocked on" in _err20 and _released_none716(_fl20),
              "rc=%s err=%r" % (_rc20, _err20))

# 21. a path that is not a spec file is refused
_c21 = _repo716("f716-21")
_fl21 = _start716("f716-21", 21, _c21, _blocked716("cannot edit tests/test_a.py"))
_rc21, _err21 = _resume716(["resume", "f716-21", "21", "--release", "--path=src/app.py"], _c21, [], _done716)
h.test_result("716-21 a path that is not a spec test file is refused",
              _rc21 == 1 and "is not one of this flow's spec test files" in _err21 and _released_none716(_fl21),
              "rc=%s err=%r" % (_rc21, _err21))

# 22. absolute and ".." paths are refused as not relative
_c22 = _repo716("f716-22")
_fl22 = _start716("f716-22", 22, _c22, _blocked716("cannot edit tests/test_a.py"))
_rc22a, _err22a = _resume716(["resume", "f716-22", "22", "--release", "--path=/abs/tests/test_a.py"], _c22, [], _done716)
_rc22b, _err22b = _resume716(["resume", "f716-22", "22", "--release", "--path=tests/../tests/test_a.py"], _c22, [], _done716)
h.test_result("716-22 absolute and dot-dot paths are refused as not relative to the worktree",
              _rc22a == 1 and _rc22b == 1 and "is not a relative path in the worktree" in _err22a
              and "is not a relative path in the worktree" in _err22b and _released_none716(_fl22),
              "a=%r b=%r" % (_err22a, _err22b))

# 22b. protected_paths are never released, whatever their pattern form: a glob, a directory, a ./ prefix
for _lbl22, _pat22, _spec22 in (("glob", "tests/*", "tests/test_a.py"), ("dir", "tests/", "tests/test_a.py"),
                                ("dot-slash", "./ci/gate.sh", "ci/gate.sh")):
    _n22 = "f716-22b-" + _lbl22
    _c22b = _repo716(_n22, protected=[_pat22])
    _fl22b = _start716(_n22, 140 + len(_lbl22), _c22b, _blocked716("cannot edit %s" % _spec22), spec=(_spec22,))
    _calls22b = []
    _rc22b, _err22b = _resume716(["resume", _n22, str(140 + len(_lbl22)), "--release", "--path=" + _spec22], _c22b,
                                 _calls22b, _done716)
    h.test_result("716-22 a %s protected pattern is never released (refused, nothing run or released)" % _lbl22,
                  _rc22b == 1 and "protected by flow.yaml" in _err22b and _calls22b == []
                  and _released_none716(_fl22b), "rc=%s err=%r calls=%r" % (_rc22b, _err22b, _calls22b))
    _stop22b = _fl22b.flow_state().stop
    h.test_result("716-22 a %s protected pattern is never in the stop's blocked files" % _lbl22,
                  _stop22b is not None and (_stop22b.blocked or {}).get("files") == [], repr(_stop22b))

# 22c. a protected file planted straight into the resume-release state is still not editable and still protected
_c22c = _repo716("f716-22c", protected=["ci/gate.sh"])
_fl22c = _start716("f716-22c", 150, _c22c, _blocked716("cannot edit tests/test_a.py"), spec=("tests/test_a.py", "ci/gate.sh"))
_fl22c.set_data("fix_progress", {"resume_released": ["ci/gate.sh", "tests/test_a.py"], "resume_released_role": "implementer",
                                 "released": ["ci/gate.sh"], "released_by": "fix"})
_ctx22c = _context716.build(_fl22c)
_allowed22c = _work716.allowed_with_released(_ctx22c, ["src/a.py"], role="implementer")
h.test_result("716-22 a protected file planted in the release state is not allowed and stays protected",
              "ci/gate.sh" not in _allowed22c and "tests/test_a.py" in _allowed22c
              and "ci/gate.sh" in _work716.protected_paths(_ctx22c), "%r %r" % (_allowed22c, _work716.protected_paths(_ctx22c)))

# 22d. the release that already applied is refused when nothing changed since the stop it produced
_c22d = _repo716("f716-22d")
_fl22d = _start716("f716-22d", 151, _c22d, _blocked716("cannot edit tests/test_a.py"))
_rc22d1, _err22d1 = _resume716(["resume", "f716-22d", "151", "--release"], _c22d, [], _blocked716("cannot edit tests/test_a.py"))
_calls22d = []
_rc22d2, _err22d2 = _resume716(["resume", "f716-22d", "151", "--release"], _c22d, _calls22d, _done716)
h.test_result("716-22 a second --release on an unchanged tree is refused: the release already applied",
              _rc22d1 == 2 and _rc22d2 == 1 and "the release already applied" in _err22d2 and _calls22d == []
              and _unchanged716(_fl22d) and _released_none716(_fl22d), "%s %r | %s %r" % (_rc22d1, _err22d1, _rc22d2, _err22d2))

# 23. --release on a limit stop and on a human blocked stop
_c23a = _repo716("f716-23a")
_fl23a = _start716("f716-23a", 23, _c23a, _always716(lambda c: _FlowStop716("limit", "budget ceiling reached")))
_rc23a, _err23a = _resume716(["resume", "f716-23a", "23", "--release"], _c23a, [], _done716)
_c23b = _repo716("f716-23b")
_fl23b = _start716("f716-23b", 24, _c23b, _blocked716("which test wins", needs="human"))
_rc23b, _err23b = _resume716(["resume", "f716-23b", "24", "--release"], _c23b, [], _done716)
_applies23 = "resume refused: --release applies only to a stop where the implement fixer is blocked on another file"
h.test_result("716-23 --release is refused on a limit stop and on a human blocked stop",
              _rc23a == 1 and _rc23b == 1 and _applies23 in _err23a and _applies23 in _err23b
              and _released_none716(_fl23a) and _released_none716(_fl23b),
              "a=%r b=%r" % (_err23a, _err23b))

# 24. an other_file stop with no files and no --path
_c24 = _repo716("f716-24")
_fl24 = _start716("f716-24", 25, _c24, _blocked716("the fixer needs a product decision"))
_calls24 = []
_rc24, _err24 = _resume716(["resume", "f716-24", "25", "--release"], _c24, _calls24, _done716)
h.test_result("716-24 --release on an unchanged other_file stop with no blocked files is refused, nothing released or run",
              _rc24 == 1 and NOTHING716 in _err24 and _calls24 == [] and _released_none716(_fl24)
              and _unchanged716(_fl24),
              "rc=%s err=%r calls=%r" % (_rc24, _err24, _calls24))
_c24b = _repo716("f716-24b")
_fl24b = _start716("f716-24b", 125, _c24b, _blocked716("the fixer needs a product decision"))
_calls24b = []
_rc24b, _err24b = _resume716(["resume", "f716-24b", "125"], _c24b, _calls24b, _done716)
h.test_result("716-24 a plain resume of an unchanged other_file stop with no named spec file is refused too",
              _rc24b == 1 and NOTHING716 in _err24b and _calls24b == [] and _unchanged716(_fl24b),
              "rc=%s err=%r calls=%r" % (_rc24b, _err24b, _calls24b))
(_c24b / "src" / "app.py").write_text("x = 2\n")
_calls24c = []
_rc24c, _err24c = _resume716(["resume", "f716-24b", "125", "--commit"], _c24b, _calls24c, _done716)
h.test_result("716-24 the same stop resumes once the worktree changed",
              _rc24c == 0 and "implement" in _calls24c, "rc=%s err=%r calls=%r" % (_rc24c, _err24c, _calls24c))

# 25. --path without --release
_c25 = _repo716("f716-25")
_fl25 = _start716("f716-25", 26, _c25, _blocked716("cannot edit tests/test_a.py"))
_rc25, _err25 = _resume716(["resume", "f716-25", "26", "--path=tests/test_a.py"], _c25, [], _done716)
h.test_result("716-25 --path without --release exits 1 with the usage message",
              _rc25 == 1 and "--path needs --release" in _err25, "rc=%s err=%r" % (_rc25, _err25))

# 26. the release is the change: an unchanged tree with --release runs the stage
_c26 = _repo716("f716-26")
_fl26 = _start716("f716-26", 27, _c26, _blocked716("cannot edit tests/test_a.py"))
_calls26 = []
_rc26, _err26 = _resume716(["resume", "f716-26", "27", "--release"], _c26, _calls26, _done716)
h.test_result("716-26 an unchanged other_file stop with --release is not refused and the stage runs",
              _rc26 == 0 and NOTHING716 not in _err26 and "implement" in _calls26,
              "rc=%s err=%r calls=%r" % (_rc26, _err26, _calls26))

# 27. during the released attempt the spec file is not protected and is allowed for the fixer, through the
# real call sites (run_unit_checked for the implementer, check_fixer for the fixer), not by calling the helper
_c27 = _repo716("f716-27")
_fl27 = _start716("f716-27", 28, _c27, _blockedrole716("cannot edit tests/test_a.py", "fixer"))
_seen27 = {}


def _capture27(key):
    def write_call(ctx, spec, allowed, protected, message, done_when=None):
        _seen27[key] = {"allowed": list(allowed), "protected": list(protected), "role": spec.role}
        return _SimpleNS716(output={}, session_id=None)
    return write_call


def _impl27(c):
    real = _heal716.write_call
    try:
        _heal716.write_call = _capture27("implementer")
        _work716.run_unit_checked(c, {"id": "u1", "files": ["src/a.py"]}, "implementer", "prompt", "msg", check=False)
        _heal716.write_call = _capture27("fixer")
        _work716.check_fixer(c, ["src/a.py"])(_SimpleNS716(mode="fast", trimmed="E741"), 1)
    finally:
        _heal716.write_call = real
    return _StageResult716("done")


_rc27, _err27 = _resume716(["resume", "f716-27", "28", "--release"], _c27, [], _impl27)
_i27, _f27 = _seen27.get("implementer", {}), _seen27.get("fixer", {})
h.test_result("716-27 the fixer that was blocked may edit the released file at the real call site and it is not protected",
              _rc27 == 0 and _f27.get("allowed") == ["src/a.py", "tests/test_a.py"]
              and "tests/test_a.py" not in _f27.get("protected", ["x"]), "rc=%s err=%r %r" % (_rc27, _err27, _seen27))
h.test_result("716-27 the release is the blocked role's only: an implementer call site does not get it",
              _i27.get("allowed") == ["src/a.py"] and "tests/test_a.py" in _i27.get("protected", []),
              repr(_seen27))

# 28. the release lasts one attempt: done, stop, crash end it; a park keeps it for the answer (below)
for _label28, _impl28 in (
        ("done", _done716),
        ("stop", _always716(lambda c: _FlowStop716("runner", "fixer gave up"))),
        ("crash", _always716(lambda c: RuntimeError("boom")))):
    _c28 = _repo716("f716-28-" + _label28)
    _fl28 = _start716("f716-28-" + _label28, 29, _c28, _blocked716("cannot edit tests/test_a.py"))
    _rc28, _err28 = _resume716(["resume", "f716-28-" + _label28, "29", "--release"], _c28, [], _impl28)
    h.test_result("716-28 the release is cleared when the released attempt ends by %s" % _label28,
                  _released_none716(_fl28), "rc=%s err=%r data=%r" % (_rc28, _err28, _fl28.data("fix_progress")))

# 28 park: the release survives the park AND the answer; the continued stage still has the file released, and
# its end clears it. (The answered event must not sweep it as a "leftover".)
_c28p = _repo716("f716-28-park")
_fl28p = _start716("f716-28-park", 129, _c28p, _blocked716("cannot edit tests/test_a.py"))
_seen28p = {}


def _park28(c):
    _seen28p["during_park"] = list(_work716.released_paths(c.flow))
    return _StageResult716("needs_human")


_rc28p, _err28p = _resume716(["resume", "f716-28-park", "129", "--release"], _c28p, [], _park28)
_after_park28 = list(_work716.released_paths(_fl28p))


def _continued28(c):
    _seen28p["continued"] = list(_work716.released_paths(c.flow))
    _seen28p["allowed"] = _work716.allowed_with_released(c, ["src/a.py"], role="implementer")
    _seen28p["protected"] = list(_work716.protected_paths(c))
    return _StageResult716("done")


_engine716.run_flow(_fl28p, _Event716("answered"), _stages716(_c28p, [], _continued28), _context716.build)
h.test_result("716-28 a park keeps the release, the answered event does not sweep it, and the continued stage still sees it",
              _after_park28 == ["tests/test_a.py"] and _seen28p.get("continued") == ["tests/test_a.py"]
              and _seen28p.get("allowed") == ["src/a.py", "tests/test_a.py"]
              and "tests/test_a.py" not in _seen28p.get("protected", ["x"]),
              "park=%r after=%r seen=%r err=%r" % (_seen28p.get("during_park"), _after_park28, _seen28p, _err28p))
h.test_result("716-28 the continued stage's end clears the release",
              _released_none716(_fl28p), repr(_fl28p.data("fix_progress")))

# 29. a released attempt that stops again records the release on the new stop
_c29 = _repo716("f716-29")
_fl29 = _start716("f716-29", 30, _c29, _blocked716("cannot edit tests/test_a.py"))
_rc29, _err29 = _resume716(["resume", "f716-29", "30", "--release"], _c29, [],
                           _blocked716("cannot edit tests/test_a.py"))
_disk29 = _record716.read_stop(_fl29) or {}
h.test_result("716-29 a released attempt that stops again writes released on the new stop.json",
              _disk29.get("released") == ["tests/test_a.py"], "stop=%r" % (_disk29,))

# 30. a leftover resume-owned release is swept before the stage; a fix-owned one is left alone
_c30 = _repo716("f716-30")
_fl30 = _start716("f716-30", 31, _c30, _always716(lambda c: _FlowStop716("limit", "budget")))
_fl30.set_data("fix_progress", {"released": ["tests/test_a.py"], "released_by": "resume"})
_seen30 = {}


def _impl30(c):
    _seen30["released"] = list(_work716.released_paths(c.flow))
    return _StageResult716("done")


_resume716(["resume", "f716-30", "31"], _c30, [], _impl30)
h.test_result("716-30 a leftover resume-owned release is cleared before a plain resume runs its stage",
              _seen30.get("released") == [] and _released_none716(_fl30), repr(_seen30))

_c30b = _repo716("f716-30b")
_fl30b = _start716("f716-30b", 32, _c30b, _always716(lambda c: _FlowStop716("limit", "budget")))
_fl30b.set_data("fix_progress", {"released": ["tests/test_a.py"], "released_by": "fix"})
_seen30b = {}


def _impl30b(c):
    _seen30b["released"] = list(_work716.released_paths(c.flow))
    return _StageResult716("done")


_resume716(["resume", "f716-30b", "32"], _c30b, [], _impl30b)
h.test_result("716-30 a fix-owned release is left as it is by a plain resume",
              _seen30b.get("released") == ["tests/test_a.py"]
              and (_fl30b.data("fix_progress") or {}).get("released") == ["tests/test_a.py"], repr(_seen30b))

# 31. N1: role matching - release with implementer role, test that implementer includes it
_c31 = _repo716("f716-31")
_fl31 = _start716("f716-31", 33, _c31, _blocked716("cannot edit tests/test_a.py"))
_seen31 = {}


def _impl31(c):
    _seen31["with_implementer"] = _work716.allowed_with_released(c, ["src/a.py"], role="implementer")
    return _StageResult716("done")


_rc31, _err31 = _resume716(["resume", "f716-31", "33", "--release"], _c31, [], _impl31)
h.test_result("716-31 release with implementer role includes the file when role=implementer",
              _rc31 == 0 and _seen31.get("with_implementer") == ["src/a.py", "tests/test_a.py"],
              "rc=%s err=%r seen=%r" % (_rc31, _err31, _seen31))

# ---- a dead driver's protected edits: --commit refuses them whatever the status (r1-1 .. r1-27, r1-2, r1-24) ----
from scripts.flow3 import agents as agents_mod  # noqa: E402
from scripts.flow3.types import FlowState, StageResult  # noqa: E402

DD_SPEC = "tests/spec_dd.py"


class _SpyStages(dict):
    """Every stage name maps to a stage that records its name and finishes. Nothing here calls a model."""

    def __init__(self, calls):
        super().__init__()
        self.calls = calls

    def get(self, key, default=None):
        def fn(ctx):
            self.calls.append(key)
            return StageResult(kind="done")
        return fn


def dd_repo(name):
    clone = make_repo(name)
    (clone / "tests").mkdir()
    (clone / DD_SPEC).write_text("spec = 1\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "spec"], clone)
    return clone


def dd_flow(name, issue, clone, status, stage="implement"):
    flow = FlowDir.create(name, issue, "Dead driver " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("protected", [DD_SPEC])
    flow.set_flow_state(FlowState(stage=stage, status=status))
    return flow


def dd_call(argv, calls):
    """Run the CLI in-process. Returns (rc, stderr). Ticket-free: build_ctx is the flow itself."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=_SpyStages(calls), build_ctx=lambda f: f)
    return rc, err.getvalue()


def dd_head(clone):
    return sh(["git", "rev-parse", "HEAD"], clone)


# A: plain resume of a dead running flow (dirty protected file), then --commit: refused, nothing committed or run.
dd_a = dd_repo("dd-a")
dd_flow("dd-a", 41, dd_a, "running")
dd_a_head = dd_head(dd_a)
(dd_a / DD_SPEC).write_text("half-written by a dead agent\n")
dd_a_calls = []
dd_a_rc1, dd_a_err1 = dd_call(["resume", "dd-a", "41"], dd_a_calls)
dd_a_flow = flow_of("dd-a", 41)
h.test_result("dd-a a plain resume of the dead running flow stops it at the dirty tree and runs no stage",
              dd_a_flow.flow_state().status == "stopped" and dd_a_calls == [] and bool(dd_a_flow.data("dead_driver_edits")),
              "rc=%s err=%r" % (dd_a_rc1, dd_a_err1))
dd_a_rc2, dd_a_err2 = dd_call(["resume", "dd-a", "41", "--commit"], dd_a_calls)
h.test_result("dd-a resume --commit after that stop refuses the protected file, names it, and commits nothing",
              dd_a_rc2 == 1 and DD_SPEC in dd_a_err2 and "resume refused" in dd_a_err2
              and dd_head(dd_a) == dd_a_head and dd_a_calls == [],
              "rc=%s err=%r" % (dd_a_rc2, dd_a_err2))

# B: a stopped flow whose orphan agent is still alive: --commit stops it, then refuses its protected edit.
dd_b = dd_repo("dd-b")
dd_flow("dd-b", 42, dd_b, "stopped")
dd_b_head = dd_head(dd_b)
(dd_b / DD_SPEC).write_text("tampered by a live orphan\n")
dd_b_calls = []
dd_b_proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
try:
    agents_mod.record(flow_of("dd-b", 42).path / "agents", dd_b_proc.pid, role="implement", label="sleep 300")
    dd_b_rc, dd_b_err = dd_call(["resume", "dd-b", "42", "--commit"], dd_b_calls)
    dd_b_killed = dd_b_proc.poll() is not None
finally:
    if dd_b_proc.poll() is None:
        dd_b_proc.kill()
        dd_b_proc.wait()
h.test_result("dd-b --commit on a stopped flow stops its live orphan agent, then refuses the protected file it wrote",
              dd_b_rc == 1 and dd_b_killed and DD_SPEC in dd_b_err and dd_head(dd_b) == dd_b_head and dd_b_calls == [],
              "rc=%s killed=%s err=%r" % (dd_b_rc, dd_b_killed, dd_b_err))

# C: --commit --detach on a dead running flow with a dirty protected file: refused in the foreground, nothing launched.
dd_c = dd_repo("dd-c")
dd_flow("dd-c", 43, dd_c, "running")
(dd_c / DD_SPEC).write_text("edited\n")
dd_c_launched = []
dd_c_real_launch = detach.launch_detached
detach.launch_detached = lambda argv, log: dd_c_launched.append(argv) or 12345
try:
    dd_c_rc, dd_c_err = dd_call(["resume", "dd-c", "43", "--commit", "--detach"], [])
finally:
    detach.launch_detached = dd_c_real_launch
h.test_result("dd-c --commit --detach on a dead running flow with a protected file exits 1 in the foreground",
              dd_c_rc == 1 and DD_SPEC in dd_c_err and not dd_c_launched, "rc=%s err=%r" % (dd_c_rc, dd_c_err))

# D: --commit --detach while a live driver holds the run lock: busy is reported first, nothing is journaled.
dd_d = dd_repo("dd-d")
dd_d_flow = dd_flow("dd-d", 44, dd_d, "running")
(dd_d / DD_SPEC).write_text("edited while the driver runs\n")
dd_d_launched = []
dd_d_real_launch = detach.launch_detached
detach.launch_detached = lambda argv, log: dd_d_launched.append(argv) or 12345
try:
    with nonblocking_flock(dd_d_flow.path / ".run.lock"):
        dd_d_rc, dd_d_err = dd_call(["resume", "dd-d", "44", "--commit", "--detach"], [])
finally:
    detach.launch_detached = dd_d_real_launch
dd_d_journal = (dd_d_flow.path / "journal.md").read_text() if (dd_d_flow.path / "journal.md").exists() else ""
h.test_result("dd-d --commit --detach on a held run lock says already running, launches nothing, journals no refusal",
              dd_d_rc == 1 and "already running" in dd_d_err and not dd_d_launched and "Resume refused" not in dd_d_journal,
              "rc=%s err=%r" % (dd_d_rc, dd_d_err))

# E: a record written before the UTC/C pin (no started_fmt) that does not match is unverified: kept, not signalled.
dd_e_dir = TMP / "dd-e-agents"
dd_e_dir.mkdir(parents=True, exist_ok=True)
dd_e_proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
try:
    dd_e_rec = dd_e_dir / ("%d.json" % dd_e_proc.pid)
    dd_e_rec.write_text(json.dumps({"pid": dd_e_proc.pid, "pgid": dd_e_proc.pid, "role": "implement",
                                    "label": "sleep 300", "started": "Mon Jan  1 00:00:00 2001"}))
    dd_e_stopped, dd_e_failures = agents_mod.stop_all(dd_e_dir)
    dd_e_kept = dd_e_rec.exists()
    dd_e_alive = dd_e_proc.poll() is None
finally:
    if dd_e_proc.poll() is None:
        dd_e_proc.kill()
        dd_e_proc.wait()
h.test_result("dd-e a pre-pin record that does not match is reported as could not verify, kept, and its agent left alive",
              not dd_e_stopped and any("could not verify" in f for f in dd_e_failures) and dd_e_kept and dd_e_alive,
              repr((dd_e_stopped, dd_e_failures)))


class _ParkStages(_SpyStages):
    """Every stage records its name and parks the flow, so a run ends at the first stage. Nothing here calls a model."""

    def get(self, key, default=None):
        def fn(ctx):
            self.calls.append(key)
            return StageResult(kind="needs_human")
        return fn


def dd_call_park(argv, calls):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=_ParkStages(calls), build_ctx=lambda f: f)
    return rc, err.getvalue()


def dd_marker(name, issue):
    return bool(flow_of(name, issue).data("dead_driver_edits"))


# F: --commit --detach while a live driver holds the run lock and the status reads stopped: busy, nothing signalled.
dd_f = dd_repo("dd-f")
dd_flow("dd-f", 45, dd_f, "stopped")
(dd_f / DD_SPEC).write_text("edited by a live driver\n")
dd_f_launched = []
dd_f_real_launch = detach.launch_detached
dd_f_proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
try:
    agents_mod.record(flow_of("dd-f", 45).path / "agents", dd_f_proc.pid, role="implement", label="sleep 300")
    detach.launch_detached = lambda argv, log: dd_f_launched.append(argv) or 12345
    with nonblocking_flock(flow_of("dd-f", 45).path / ".run.lock"):
        dd_f_rc, dd_f_err = dd_call(["resume", "dd-f", "45", "--commit", "--detach"], [])
    dd_f_alive = dd_f_proc.poll() is None
finally:
    detach.launch_detached = dd_f_real_launch
    if dd_f_proc.poll() is None:
        dd_f_proc.kill()
        dd_f_proc.wait()
h.test_result("dd-f --commit --detach while another driver holds the lock says already running and signals no agent",
              dd_f_rc == 1 and "already running" in dd_f_err and dd_f_alive and not dd_f_launched,
              "rc=%s err=%r alive=%s" % (dd_f_rc, dd_f_err, dd_f_alive))

# G: a second --commit after a refused one still refuses the protected file (the stopped agent's evidence persists).
dd_g = dd_repo("dd-g")
dd_flow("dd-g", 46, dd_g, "stopped")
dd_g_head = dd_head(dd_g)
(dd_g / DD_SPEC).write_text("tampered by a live orphan\n")
dd_g_calls = []
dd_g_proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
try:
    agents_mod.record(flow_of("dd-g", 46).path / "agents", dd_g_proc.pid, role="implement", label="sleep 300")
    dd_g_rc1, dd_g_err1 = dd_call(["resume", "dd-g", "46", "--commit"], dd_g_calls)
    dd_g_rc2, dd_g_err2 = dd_call(["resume", "dd-g", "46", "--commit"], dd_g_calls)
finally:
    if dd_g_proc.poll() is None:
        dd_g_proc.kill()
        dd_g_proc.wait()
h.test_result("dd-g a second --commit refuses the protected file that the first one refused, and commits nothing",
              dd_g_rc1 == 1 and dd_g_rc2 == 1 and DD_SPEC in dd_g_err2 and "resume refused" in dd_g_err2
              and dd_head(dd_g) == dd_g_head and dd_g_calls == [] and dd_marker("dd-g", 46),
              "rc1=%s rc2=%s err2=%r" % (dd_g_rc1, dd_g_rc2, dd_g_err2))

# H: a live orphan record with a clean tree at a step boundary keeps the marker (the orphan may still write).
dd_h = dd_repo("dd-h")
dd_flow("dd-h", 47, dd_h, "running")
dd_h_calls = []
dd_h_proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
try:
    agents_mod.record(flow_of("dd-h", 47).path / "agents", dd_h_proc.pid, role="implement", label="sleep 300")
    dd_h_rc, dd_h_err = dd_call_park(["resume", "dd-h", "47"], dd_h_calls)
    dd_h_alive = dd_h_proc.poll() is None
finally:
    if dd_h_proc.poll() is None:
        dd_h_proc.kill()
        dd_h_proc.wait()
h.test_result("dd-h a plain resume with a live orphan keeps the marker at a clean step boundary, and stops no agent",
              dd_h_calls != [] and dd_marker("dd-h", 47) and dd_h_alive,
              "calls=%r rc=%s err=%r alive=%s" % (dd_h_calls, dd_h_rc, dd_h_err, dd_h_alive))

# I: run --detach on a brand-new flow (created at the worktree stage, status running) marks no dead driver.
dd_i = dd_repo("dd-i")
dd_i_flow = FlowDir.create("dd-i", 48, "Dead driver dd-i", dd_i)
dd_i_flow.set("worktree", str(dd_i))
dd_i_calls = []
engine.run_flow(dd_i_flow, Event("resume"), _ParkStages(dd_i_calls), lambda f: f)
h.test_result("dd-i run --detach on a new flow leaves no dead_driver_edits marker",
              not dd_i_flow.data("dead_driver_edits"), "marker=%r" % (dd_i_flow.data("dead_driver_edits"),))

# J: a git failure at the step boundary keeps the marker (the tree could not be read as clean).
import shutil  # noqa: E402
dd_j = dd_repo("dd-j")
dd_flow("dd-j", 49, dd_j, "running")
shutil.rmtree(dd_j / ".git")
dd_j_calls = []
dd_j_rc, dd_j_err = dd_call_park(["resume", "dd-j", "49"], dd_j_calls)
h.test_result("dd-j a plain resume whose git status fails keeps the dead_driver_edits marker",
              dd_marker("dd-j", 49), "rc=%s err=%r" % (dd_j_rc, dd_j_err))

# K: --commit --detach on a dead running flow whose agent cannot be stopped or verified: refused in the foreground,
# the refusal names the agent, and no detached child is launched.
dd_k = dd_repo("dd-k")
dd_k_flow = dd_flow("dd-k", 50, dd_k, "running")
dd_k_launched = []
dd_k_real_launch = detach.launch_detached
detach.launch_detached = lambda argv, log: dd_k_launched.append(argv) or 12345
dd_k_proc = subprocess.Popen(["sleep", "300"], start_new_session=True)
try:
    dd_k_rec = dd_k_flow.path / "agents" / ("%d.json" % dd_k_proc.pid)
    dd_k_rec.parent.mkdir(parents=True, exist_ok=True)
    dd_k_rec.write_text(json.dumps({"pid": dd_k_proc.pid, "pgid": dd_k_proc.pid, "role": "implement",
                                    "label": "sleep 300", "started": "Mon Jan  1 00:00:00 2001"}))
    dd_k_rc, dd_k_err = dd_call(["resume", "dd-k", "50", "--commit", "--detach"], [])
    dd_k_kept = dd_k_rec.exists() and dd_k_proc.poll() is None
finally:
    detach.launch_detached = dd_k_real_launch
    if dd_k_proc.poll() is None:
        dd_k_proc.kill()
        dd_k_proc.wait()
h.test_result("dd-k --commit --detach with an agent that cannot be verified exits 1 in the foreground and launches nothing",
              dd_k_rc == 1 and "could not stop an agent" in dd_k_err and dd_k_kept and not dd_k_launched,
              "rc=%s err=%r launched=%r" % (dd_k_rc, dd_k_err, dd_k_launched))

# 32. N1: role matching - release with implementer role, test that fixer does NOT include it
_c32 = _repo716("f716-32")
_fl32 = _start716("f716-32", 34, _c32, _blocked716("cannot edit tests/test_a.py"))
_seen32 = {}


def _impl32(c):
    _seen32["with_fixer"] = _work716.allowed_with_released(c, ["src/a.py"], role="fixer")
    return _StageResult716("done")


_rc32, _err32 = _resume716(["resume", "f716-32", "34", "--release"], _c32, [], _impl32)
h.test_result("716-32 release with implementer role does NOT include the file when role=fixer",
              _rc32 == 0 and _seen32.get("with_fixer") == ["src/a.py"],
              "rc=%s err=%r seen=%r" % (_rc32, _err32, _seen32))

# 33. N1: role matching - release with implementer role, test that None role does NOT include it
_c33 = _repo716("f716-33")
_fl33 = _start716("f716-33", 35, _c33, _blocked716("cannot edit tests/test_a.py"))
_seen33 = {}


def _impl33(c):
    _seen33["with_none"] = _work716.allowed_with_released(c, ["src/a.py"], role=None)
    return _StageResult716("done")


_rc33, _err33 = _resume716(["resume", "f716-33", "35", "--release"], _c33, [], _impl33)
h.test_result("716-33 release with implementer role does NOT include the file when role=None",
              _rc33 == 0 and _seen33.get("with_none") == ["src/a.py"],
              "rc=%s err=%r seen=%r" % (_rc33, _err33, _seen33))

# 35. D1: fingerprint-unchanged refusal does NOT fire after the worktree changes
_c35 = _repo716("f716-35")
_fl35 = _start716("f716-35", 37, _c35, _blocked716("cannot edit tests/test_a.py"))
(_c35 / "tests" / "test_a.py").write_text("a = 2\n")
_calls35 = []
_rc35, _err35 = _resume716(["resume", "f716-35", "37", "--commit"], _c35, _calls35, _done716)
h.test_result("716-35 D1: plain resume fires the stage after worktree changes",
              _rc35 == 0 and "implement" in _calls35 and NOTHING716 not in _err35,
              "rc=%s err=%r calls=%r" % (_rc35, _err35, _calls35))

# 36. forced failure of _end_release: monkeypatch to raise, verify error handling and sweep on next run
_c36 = _repo716("f716-36")
_fl36 = _start716("f716-36", 38, _c36, _blocked716("cannot edit tests/test_a.py"))
_calls36a = []


def _set_released_raises36(flow, paths, owner="fix", role=None):
    if not paths and owner == "resume":
        raise OSError("intentional test failure while ending the release")
    return _real_set_released36(flow, paths, owner=owner, role=role)


_real_set_released36 = _work716.set_released
_work716.set_released = _set_released_raises36
try:
    _rc36a, _err36a = _resume716(["resume", "f716-36", "38", "--release"], _c36, _calls36a, _done716)
finally:
    _work716.set_released = _real_set_released36
_failed_to_end36 = "could not end the one-attempt release" in _err36a
_progress36a = _fl36.data("fix_progress") or {}
# After the failed _end_release, the resume_released should still be there (not ended)
_still_released36 = "resume_released" in _progress36a or _progress36a.get("released_by") == "resume"
h.test_result("716-36 _end_release failure: error is printed and release is NOT ended",
              _rc36a == 0 and _failed_to_end36 and _still_released36 and "implement" in _calls36a,
              "rc=%s err=%r progress=%r calls=%r" % (_rc36a, _err36a, _progress36a, _calls36a))

# 37. continuation of 36: plain resume sweeps the leftover release
_calls36b = []
_rc36b, _err36b = _resume716(["resume", "f716-36", "38"], _c36, _calls36b, _done716)
_progress36b = _fl36.data("fix_progress") or {}
# After plain resume, the leftover resume-owned release should be swept from fix_progress
_leftover_swept = "resume_released" not in _progress36b and not _work716.resume_release_active(_fl36)
h.test_result("716-37 _end_release failure: leftover resume release is swept on next plain resume",
              _rc36b == 0 and _leftover_swept, "rc=%s progress=%r resume_active=%s"
              % (_rc36b, _progress36b, _work716.resume_release_active(_fl36)))


# ---- merge decisions: one lock (.run.lock) guards the approved head ---------------------------

def gate_flow(repo):
    f = FlowDir.create(repo, 1, "Gate", TMP / "gate-root")
    f.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    f.set_data("merge_expect", {"head": "0000000"})
    return f


def merge_call(argv, stages):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=stages, build_ctx=lambda f: f)
    return rc, out.getvalue(), err.getvalue()


def untouched(f):
    return f.data("merge_expect") == {"head": "0000000"} and f.flow_state().status == "merge_gate"


seen = []


def merge_stage(f):
    """The merge stage: what head it was given, and what a second decision made meanwhile does to it."""
    try:
        engine.run_flow(f, Event("merge_decision", decision="merge", expect_head="bbbbbbb"), {}, lambda x: x)
        second = "ran"
    except engine.FlowBusy:
        second = "busy"
    rc2, out2, err2 = merge_call(["merge", "1", "--repo", f.get("repo"), "--merge", "--expect-head", "ccccccc"], {})
    seen.append((second, rc2, "not at the merge gate" in err2, f.data("merge_expect")))
    return StageResult(kind="done")


launched = []
real_launch = detach.launch_detached
detach.launch_detached = lambda argv, log: launched.append(argv) or 12345
try:
    busy = gate_flow("o.busy")
    with nonblocking_flock(busy.path / ".run.lock"):
        for extra in (["--wait"], []):
            rc, out, err = merge_call(["merge", "1", "--repo", "o.busy", "--merge", "--expect-head", "aaaaaaa"]
                                      + extra, {"merge": merge_stage})
            h.test_result("merge %s is refused while the run lock is held, and changes nothing" % (extra or "detached"),
                          rc == 1 and "already running" in err and untouched(busy) and not launched and not seen,
                          out + err)
        try:
            engine.run_flow(busy, Event("merge_decision", decision="merge", expect_head="aaaaaaa"), {}, lambda x: x)
            refused = False
        except engine.FlowBusy:
            refused = True
        h.test_result("the driver refuses a merge decision on a held lock before writing the head",
                      refused and untouched(busy), str(busy.data("merge_expect")))

    for label, status, stage in (("done", "done", "done"), ("stopped", "stopped", "merge_gate")):
        late = gate_flow("o.late-" + label)
        late.set_flow_state(FlowState(stage=stage, status=status))
        try:
            engine.run_flow(late, Event("merge_decision", decision="merge", expect_head="aaaaaaa"), {}, lambda x: x)
            message = ""
        except ValueError as exc:
            message = str(exc)
        h.test_result("the driver refuses a merge decision on a %s flow and leaves the head alone" % label,
                      "not at the merge gate" in message and late.data("merge_expect") == {"head": "0000000"},
                      message)

    for bad in (["--merge", "--expect-head", "not-a-sha"], ["--stop", "no", "--expect-head", "aaaaaaa"]):
        f = gate_flow("o.bad" + bad[0])
        rc, out, err = merge_call(["merge", "1", "--repo", "o.bad" + bad[0]] + bad, {})
        h.test_result("merge %s %s rejects --expect-head and changes nothing" % (bad[0], bad[-1]),
                      rc == 1 and "--expect-head" in err and untouched(f) and not launched, out + err)

    waited = gate_flow("o.waited")
    rc, out, err = merge_call(["merge", "1", "--repo", "o.waited", "--merge", "--expect-head", "AAAAAAA", "--wait"],
                              {"merge": merge_stage})
    h.test_result("merge --wait hands the approved head to the merge stage, and a second decision cannot replace it",
                  rc == 0 and seen == [("busy", 1, True, {"head": "aaaaaaa"})], str((rc, seen, out, err)))

    for extra, expected in ((["--expect-head", "ddddddd"], {"head": "ddddddd"}), ([], {})):
        repo = "o.detached%d" % len(extra)
        f = gate_flow(repo)
        del launched[:], seen[:]
        rc, out, err = merge_call(["merge", "1", "--repo", repo, "--merge"] + extra, {"merge": merge_stage})
        h.test_result("a detached merge %s leaves the head for the driver to write" % (extra or "without a head"),
                      rc == 0 and len(launched) == 1 and untouched(f), str((rc, launched, out, err)))
        rc, out, err = merge_call(launched[0], {"merge": merge_stage})
        h.test_result("the detached driver gives the merge stage the head from its command line %s" % (expected,),
                      rc == 0 and [x[3] for x in seen] == [expected], str((rc, seen, out, err)))
finally:
    detach.launch_detached = real_launch


# drive --detach keeps --while-red and --expect-head for a merge decision; without them neither is passed on.
drv_repo = dd_repo("drv-r13")
dd_flow("drv-r13", 47, drv_repo, "stopped", stage="merge_gate")
drv_launched = []
drv_real_launch = detach.launch_detached
detach.launch_detached = lambda argv, log: drv_launched.append(list(argv)) or 12346
try:
    drv_rc, drv_err = dd_call(["drive", "drv-r13", "47", "merge_decision", "--decision", "merge",
                               "--while-red", "--expect-head", "abc", "--detach"], [])
    drv_with = drv_launched[-1] if drv_launched else []
    drv_rc2, drv_err2 = dd_call(["drive", "drv-r13", "47", "merge_decision", "--decision", "merge", "--detach"], [])
    drv_without = drv_launched[-1] if len(drv_launched) > 1 else []
finally:
    detach.launch_detached = drv_real_launch
h.test_result("drive merge_decision --detach passes --while-red and --expect-head to the child driver",
              drv_rc == 0 and "--while-red" in drv_with and drv_with[drv_with.index("--expect-head") + 1] == "abc",
              "rc=%s argv=%r err=%r" % (drv_rc, drv_with, drv_err))
h.test_result("drive merge_decision --detach without the flags passes neither to the child driver",
              drv_rc2 == 0 and "--while-red" not in drv_without and "--expect-head" not in drv_without,
              "rc=%s argv=%r err=%r" % (drv_rc2, drv_without, drv_err2))


# main-check --start-if-due (/cleanup's trigger): one line, exit 0 in every case; nothing without a flow3 config.
sweep_repo = make_repo("swp")
sweep_cfg = sweep_repo / ".claude" / "flow.yaml"
sweep_launched = []
real_launch = detach.launch_detached


def sweep_set(every):
    sweep_cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n  sweep_every: %d\n' % every)


def sweep_land(count):
    for _ in range(count):
        n = len(list(sweep_repo.glob("s*.txt")))
        (sweep_repo / ("s%d.txt" % n)).write_text("s\n")
        sh(["git", "add", "s%d.txt" % n], sweep_repo)
        sh(["git", "commit", "-q", "-m", "s%d" % n], sweep_repo)
    sh(["git", "push", "-q", "origin", "main"], sweep_repo)


def sweep_launch(args, log):
    sweep_launched.append((args, log))
    return 1


def sweep_boom(args, log):
    raise OSError("spawn exploded")


detach.launch_detached = sweep_launch
try:
    start = ["main-check", "--start-if-due", "--repo-root", str(sweep_repo)]
    # (name, setup, expected stdout line or "" for none, stderr must contain, launches so far)
    for name, setup, want_out, want_err, launches in [
        ("first run records the starting point", lambda: sweep_set(2),
         "Default-branch sweep: not due (0 of 2 merges since the last green sweep).", "", 0),
        ("not due", lambda: sweep_land(1),
         "Default-branch sweep: not due (1 of 2 merges since the last green sweep).", "", 0),
        ("off", lambda: sweep_set(0), "Default-branch sweep: off (check.sweep_every is 0).", "", 0),
        ("due", lambda: (sweep_set(2), sweep_land(1)), "Default-branch sweep: started in the background (log: ", "",
         1),
        ("a fault", lambda: setattr(detach, "launch_detached", sweep_boom), "",
         "main-check: the default-branch sweep was not started: spawn exploded", 1),
    ]:
        setup()
        rc, out, err = call(start)
        out_ok = out.strip().startswith(want_out) if want_out else out == ""
        h.test_result("main-check --start-if-due, %s: one line, exit 0" % name,
                      rc == 0 and out_ok and len(out.splitlines()) <= 1 and want_err in err
                      and len(sweep_launched) == launches, str((rc, out, err, sweep_launched)))
    detach.launch_detached = sweep_launch
    h.test_result("main-check --start-if-due starts main-check for the repo root, logging to spawn.log",
                  sweep_launched[0][0] == ["main-check", "--repo-root", str(sweep_repo.resolve())]
                  and str(sweep_launched[0][1]).endswith("main-check/spawn.log"), repr(sweep_launched))
    from scripts.flow3 import mainsweep as _mainsweep792  # noqa: E402
    with nonblocking_flock(_mainsweep792._lock_path(_mainsweep792.state_path(sweep_repo))):
        rc, out, err = call(start)
    h.test_result("main-check --start-if-due while a sweep runs: already running, exit 0, nothing started",
                  rc == 0 and out.strip() == "Default-branch sweep: already running." and len(sweep_launched) == 1,
                  str((rc, out, err)))
    no_cfg = make_repo("swp-nocfg", with_config=False)
    rc, out, err = call(["main-check", "--start-if-due", "--repo-root", str(no_cfg)])
    h.test_result("main-check --start-if-due with no flow3 config prints nothing and exits 0",
                  rc == 0 and out == "" and err == "" and len(sweep_launched) == 1, str((rc, out, err)))
    for other in ("--force", "--status"):
        rc, out, err = call(start + [other])
        h.test_result("main-check --start-if-due cannot be combined with %s" % other,
                      rc != 0 and "not allowed with" in err and len(sweep_launched) == 1, str((rc, out, err)))
finally:
    detach.launch_detached = real_launch

h.summarize_and_exit()
