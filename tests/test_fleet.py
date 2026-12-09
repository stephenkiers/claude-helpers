#!/usr/bin/env python3
"""Tests for scripts/fleet.py (/expert-fleet dispatcher bookkeeping)."""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import REPO_ROOT, Harness

SCRIPT = REPO_ROOT / "scripts" / "fleet.py"
_spec = importlib.util.spec_from_file_location("fleet", SCRIPT)
fl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fl)

REPO = "o/r"

# A stand-in for `claude -p`: reads the prompt (last argv), writes flow state like /expert-flow would,
# prints the json event array. Fresh run -> hand-off; resume -> park; answer -> done.
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
prompt = sys.argv[-1]
flows = Path(os.environ["HOME"]) / ".claude" / "flows" / "o_r"
log = Path(os.environ["FAKE_LOG"])
with open(log, "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
issue = int(os.environ["FAKE_ISSUE"])
fd = flows / f"{issue}-x-abc"
def state(**kw):
    fd.mkdir(parents=True, exist_ok=True)
    st = {"issue": issue, "updated": "2026-10-16T00:00:00Z", "live": None, "attempts": {}}
    st.update(kw)
    (fd / "state.json").write_text(json.dumps(st))
if prompt.startswith("/expert-flow --resume"):
    state(step="plan", status="awaiting", worktree=os.getcwd(), attempts={"plan": 1})
    (fd / "fleet-ask.json").write_text(json.dumps({"status": "open", "kind": "gate", "step": "plan",
        "question_file": None, "report_file": None, "gate": {"header": "Flow stop"}}))
elif prompt.startswith("/expert-flow"):
    wt = Path(os.environ["FAKE_WT"]); wt.mkdir(exist_ok=True)
    state(step="plan", status="paused", worktree=str(wt))
else:
    (fd / "fleet-ask.json").write_text(json.dumps({"status": "answered"}))
    state(step="merge", status="done", pr="https://x/pr/1")
print(json.dumps([{"type": "system"}, {"type": "result", "session_id": "sess-1", "result": "ok", "is_error": False}]))
'''


def write_state(root, issue, **kw):
    d = root / "o_r" / f"{issue}-slug-id"
    d.mkdir(parents=True, exist_ok=True)
    st = {"issue": issue, "updated": "2026-10-16T00:00:00Z", "live": None, "attempts": {}}
    st.update(kw)
    (d / "state.json").write_text(json.dumps(st))
    return d


# Variant stand-in for the #526 contract test: the resumed ticket parks a `Test changes` relay question.
BLOB_ID = "0123456789abcdef0123456789abcdef01234567"
PATCH_TEXT = "-    assert old_value == 1\n+    assert old_value == 2"
FAKE_CLAUDE_TEST_CHANGES = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
prompt = sys.argv[-1]
flows = Path(os.environ["HOME"]) / ".claude" / "flows" / "o_r"
log = Path(os.environ["FAKE_LOG"])
with open(log, "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}) + "\n")
issue = int(os.environ["FAKE_ISSUE"])
fd = flows / f"{issue}-x-abc"
def state(**kw):
    fd.mkdir(parents=True, exist_ok=True)
    st = {"issue": issue, "updated": "2026-10-16T00:00:00Z", "live": None, "attempts": {}}
    st.update(kw)
    (fd / "state.json").write_text(json.dumps(st))
if prompt.startswith("/expert-flow --resume"):
    state(step="implement", status="awaiting", worktree=os.getcwd(), attempts={"implement": 1})
    (fd / "questions").mkdir(exist_ok=True)
    q = {"kind": "form", "summary": "Test changes pending", "context_path": None, "questions": [{
        "id": "t1", "question": "Apply this existing-test edit?", "header": "Test changes", "multiSelect": False,
        "options": [{"label": "Approve", "description": "Apply the edit."},
                    {"label": "Decline", "description": "Leave the test as is."}],
        "brief": os.environ["FAKE_PATCH"] + "\nblob " + os.environ["FAKE_BLOB"]}]}
    (fd / "questions" / "implement-01.json").write_text(json.dumps(q))
    (fd / "fleet-ask.json").write_text(json.dumps({"status": "open", "kind": "relay", "step": "implement",
        "question_file": "questions/implement-01.json", "report_file": None}))
elif prompt.startswith("/expert-flow"):
    wt = Path(os.environ["FAKE_WT"]); wt.mkdir(exist_ok=True)
    state(step="plan", status="paused", worktree=str(wt))
else:
    (fd / "fleet-ask.json").write_text(json.dumps({"status": "answered"}))
    state(step="merge", status="done", pr="https://x/pr/1")
print(json.dumps([{"type": "system"}, {"type": "result", "session_id": "sess-9", "result": "ok", "is_error": False}]))
'''


def check_test_changes_ask_contract(h):
    """Ask-file contract and fleet plumbing for a `Test changes` question (#526, Q2 merge gate).

    This does NOT prove that the real implement step emits the ask under --fleet, and it does NOT show
    that a test-only plan completes: fleet.py never reads the receipt's split basis, so those claims are
    evidenced only by the recorded fleet run (plan Step 11) or its OUTSTANDING fallback.
    """
    print()
    print("### Fleet: Test changes ask-file contract and plumbing")
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "claude"
        fake.write_text(FAKE_CLAUDE_TEST_CHANGES)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        main_wt = Path(tmp) / "main"
        main_wt.mkdir()
        wt = Path(tmp) / "wt-9"
        log = Path(tmp) / "log.jsonl"
        tickets = Path(tmp) / "t.json"
        tickets.write_text(json.dumps([{"issue": 9, "title": "nine"}]))
        env = {**os.environ, "HOME": str(home), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               "FAKE_LOG": str(log), "FAKE_ISSUE": "9", "FAKE_WT": str(wt),
               "FAKE_PATCH": PATCH_TEXT, "FAKE_BLOB": BLOB_ID}

        def cli(*args):
            return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env)

        r = cli("init", "--repo", REPO, "--main-worktree", str(main_wt), "--epic", "https://g/o/r/issues/101",
                "--tickets", str(tickets))
        fleet_dir = Path(r.stdout.strip())
        r = cli("run", str(fleet_dir), "9")
        h.test_result("Test changes ask parks the ticket", "parked" in r.stdout, f"stdout={r.stdout!r} err={r.stderr!r}")

        fdata = json.loads((fleet_dir / "fleet.json").read_text())
        items = fl.inbox(fdata, home / ".claude" / "flows")
        h.test_result("inbox carries the parked Test changes question",
                      len(items) == 1 and items[0]["issue"] == 9
                      and items[0]["question_data"]["questions"][0]["header"] == "Test changes",
                      f"items={items!r}")
        if len(items) != 1:
            return
        qfile = Path(tmp) / "q.json"
        qfile.write_text(json.dumps(items[0]["question_data"]))
        out = Path(tmp) / "rendered.json"
        proc = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "flow-render-questions.py"),
                               str(qfile), "--out", str(out)], capture_output=True, text=True)
        rendered = out.read_text() if out.exists() else ""
        h.test_result("rendered question has the header, the patch text and the 40-hex blob id",
                      proc.returncode == 0 and "Test changes" in rendered
                      and "assert old_value == 2" in rendered and BLOB_ID in rendered,
                      f"rc={proc.returncode} err={proc.stderr!r}")

        msg = Path(tmp) / "m.txt"
        msg.write_text("Fleet answer for Test changes:\nApprove")
        r = cli("run", str(fleet_dir), "9", "--message-file", str(msg))
        last = json.loads(log.read_text().splitlines()[-1])
        h.test_result("answer resumes the same session id and the ticket reaches done",
                      last["argv"][:3] == ["-p", "--resume", "sess-9"]
                      and last["argv"][-1] == "Fleet answer for Test changes:\nApprove"
                      and r.stdout.strip().startswith("FLEET #9 done"),
                      f"argv={last['argv']!r} stdout={r.stdout!r}")


def main():
    h = Harness("fleet")

    # parse_dep
    h.test_result("int dep is in-repo", fl.parse_dep(5, REPO) == (REPO, 5))
    h.test_result("'#5' is in-repo", fl.parse_dep("#5", REPO) == (REPO, 5))
    h.test_result("cross-repo dep", fl.parse_dep("a/b#7", REPO) == ("a/b", 7))

    # parse_claude_output
    sid, res, err = fl.parse_claude_output(json.dumps([{"type": "system"}, {"type": "result", "session_id": "s", "result": "r", "is_error": False}]))
    h.test_result("parses event array", (sid, res, err) == ("s", "r", False))
    sid, _, err = fl.parse_claude_output(json.dumps({"type": "result", "session_id": "s2", "result": "", "is_error": True}))
    h.test_result("parses single object", sid == "s2" and err)
    h.test_result("non-json is an error", fl.parse_claude_output("boom")[2] is True)

    # claude_cmd
    h.test_result("fresh cmd", fl.claude_cmd("/x", "auto") == ["claude", "-p", "--permission-mode", "auto", "--output-format", "json", "/x"])
    h.test_result("resume cmd", fl.claude_cmd("hi", "auto", "s")[:4] == ["claude", "-p", "--resume", "s"])

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "flows"
        data = {"repo": REPO, "max_parallel": 2, "tickets": [
            {"issue": 1, "deps": []},
            {"issue": 2, "deps": [1]},
            {"issue": 3, "deps": []},
            {"issue": 4, "deps": []},
            {"issue": 5, "deps": ["a/b#9"]},
            {"issue": 6, "deps": []},
        ]}
        write_state(root, 1, step="merge", status="paused", pr="https://x/pr/1")
        write_state(root, 3, step="plan", status="paused")
        d4 = write_state(root, 4, step="review", status="awaiting")
        (d4 / "fleet-ask.json").write_text(json.dumps({"status": "open", "kind": "relay", "step": "review",
                                                       "question_file": "questions/review-01.json", "report_file": None}))
        (d4 / "questions").mkdir()
        (d4 / "questions" / "review-01.json").write_text(json.dumps({"questions": [{"id": "q1"}]}))
        write_state(root, 6, step="implement", status="running")
        rows = {r["issue"]: r for r in fl.compute(data, root, closed=lambda r, n: False)}
        h.test_result("held at merge gate with PR", rows[1]["state"] == "held")
        h.test_result("dep on held ticket blocks", rows[2]["state"] == "blocked" and rows[2]["unmet"] == ["#1"])
        h.test_result("hand-off state", rows[3]["state"] == "handoff")
        h.test_result("open ask -> parked", rows[4]["state"] == "parked" and rows[4]["ask"] == "relay")
        h.test_result("cross-repo dep unmet", rows[5]["state"] == "blocked" and rows[5]["unmet"] == ["a/b#9"])
        h.test_result("running flow without process -> stalled", rows[6]["state"] == "stalled")
        h.test_result("ready lists launchable with deps met", fl.ready(data, list(rows.values())) == [3])

        rows2 = {r["issue"]: r for r in fl.compute(data, root, closed=lambda r, n: (r, n) == ("a/b", 9))}
        h.test_result("closed dep is satisfied", rows2[5]["state"] == "pending" and not rows2[5]["unmet"])
        # ready() keeps data["tickets"] order. Both candidates fit under max_parallel=2, so this line checks
        # the ordering only; the cap itself is exercised by the running-ticket assertion below.
        h.test_result("ready keeps ticket order", fl.ready(data, list(rows2.values())) == [3, 5])
        rows2[6]["state"] = "running"
        h.test_result("running ticket takes a slot", fl.ready(data, list(rows2.values())) == [3])

        (root / "o_r" / "1-slug-id" / "state.json").write_text(json.dumps({"issue": 1, "status": "done", "step": "merge"}))
        rows3 = {r["issue"]: r for r in fl.compute(data, root, closed=lambda r, n: False)}
        h.test_result("done in-fleet dep unblocks", rows3[2]["state"] == "pending")

        items = fl.inbox(data, root)
        h.test_result("inbox has the parked relay", len(items) == 1 and items[0]["issue"] == 4
                      and items[0]["question_data"] == {"questions": [{"id": "q1"}]})
        (d4 / "fleet-ask.json").write_text(json.dumps({"status": "answered"}))
        h.test_result("answered ask leaves inbox", fl.inbox(data, root) == [])

        # Regression guard: find_flow picks the newest flow by state.json `updated`, not by directory name.
        # The newer directory ("7-other-id2") sorts before the older one ("7-slug-id"), so a pick by name
        # (max or last glob match) would return the older flow and fail this assertion.
        write_state(root, 7, step="plan", status="failed")
        newer = root / "o_r" / "7-other-id2"
        newer.mkdir()
        (newer / "state.json").write_text(json.dumps({"issue": 7, "updated": "2026-10-17T00:00:00Z", "status": "done"}))
        h.test_result("find_flow newest by updated", fl.find_flow(REPO, 7, root) == newer)

    # wait: settles only on a changed receipt with a decision or awaiting marker
    h.test_result("stub is not settled", not fl._receipt_settled("STUB: x\nDecision: PASS"))
    h.test_result("decision settles", fl._receipt_settled("ATTEMPT: 1\nDecision: PASS"))
    h.test_result("awaiting marker settles", fl._receipt_settled("ATTEMPT: 1\n<!-- awaiting-answers: q -->"))
    with tempfile.TemporaryDirectory() as tmp:
        rc = Path(tmp) / "01-plan.md"
        rc.write_text("ATTEMPT: 1\n<!-- awaiting-answers: questions/plan-01.json -->")
        h.test_result("already-settled receipt settles immediately (FLEET-WAIT-STALE)",
                      fl.wait(rc, 0.2, 0.05) == "settled")
        h.test_result("require_change: unchanged settled receipt times out",
                      fl.wait(rc, 0.2, 0.05, require_change=True) == "timeout")
        t0 = time.monotonic()
        h.test_result("already-settled returns well before a long timeout",
                      fl.wait(rc, 120, 60) == "settled" and time.monotonic() - t0 < 30)
        rc.write_text("STUB: x\nDecision: PASS")
        h.test_result("unsettled stub receipt still times out", fl.wait(rc, 0.2, 0.05) == "timeout")
        rc.write_text("ATTEMPT: 1\n<!-- awaiting-answers: questions/plan-01.json -->")
        # fl.wait reads its baseline before its first sleep, so writing the changed receipt from the
        # first patched sleep guarantees the write lands after the baseline.
        real_sleep = fl.time.sleep
        written = [False]

        def poll_sleep(secs):
            if not written[0]:
                written[0] = True
                rc.write_text("ATTEMPT: 1\nDecision: PASS")
            real_sleep(secs)

        fl.time.sleep = poll_sleep
        try:
            result = fl.wait(rc, 20, 0.05, require_change=True)
        finally:
            fl.time.sleep = real_sleep
        h.test_result("changed receipt settles", result == "settled" and written[0] is True,
                      f"result={result!r} written={written[0]}")

    # End-to-end `run` with a fake claude, in a temp HOME: fresh -> hand-off -> resume -> park, then answer -> done.
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "claude"
        fake.write_text(FAKE_CLAUDE)
        fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
        main_wt = Path(tmp) / "main"
        main_wt.mkdir()
        wt = Path(tmp) / "wt-8"
        log = Path(tmp) / "log.jsonl"
        tickets = Path(tmp) / "t.json"
        tickets.write_text(json.dumps([{"issue": 8, "title": "eight"}]))
        env = {**os.environ, "HOME": str(home), "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               "FAKE_LOG": str(log), "FAKE_ISSUE": "8", "FAKE_WT": str(wt)}

        def cli(*args):
            return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env)

        r = cli("init", "--repo", REPO, "--main-worktree", str(main_wt), "--epic", "https://g/o/r/issues/100", "--tickets", str(tickets))
        fleet_dir = Path(r.stdout.strip())
        h.test_result("init creates fleet dir under ~/.claude/fleets", r.returncode == 0 and fleet_dir.is_dir()
                      and str(fleet_dir).startswith(str(home / ".claude" / "fleets" / "o_r" / "100-")))
        h.test_result("ready lists the new ticket", cli("ready", str(fleet_dir)).stdout.split() == ["8"])

        r = cli("run", str(fleet_dir), "8")
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        h.test_result("run: fresh from main, then resume in worktree",
                      [c["argv"][-1] for c in calls] == ["/expert-flow 8 --fleet", "/expert-flow --resume 8 --fleet"]
                      and calls[0]["cwd"] == str(main_wt.resolve()) and Path(calls[1]["cwd"]).resolve() == wt.resolve())
        h.test_result("run reports parked", r.stdout.strip().startswith("FLEET #8 parked (gate at plan)"))
        fdata = json.loads((fleet_dir / "fleet.json").read_text())
        t = fdata["tickets"][0]
        h.test_result("session recorded, pid cleared", t["session"] == "sess-1" and t["pid"] is None and len(t["runs"]) == 2)
        h.test_result("parked ticket is not ready", cli("ready", str(fleet_dir)).stdout.strip() == "")

        msg = Path(tmp) / "m.txt"
        msg.write_text("Fleet answer for Flow stop:\nRetry")
        r = cli("run", str(fleet_dir), "8", "--message-file", str(msg))
        last = json.loads(log.read_text().splitlines()[-1])
        h.test_result("answer resumes the session in its cwd", last["argv"][:3] == ["-p", "--resume", "sess-1"]
                      and last["argv"][-1] == "Fleet answer for Flow stop:\nRetry" and Path(last["cwd"]).resolve() == wt.resolve())
        h.test_result("run reports done with PR", r.stdout.strip() == "FLEET #8 done at merge pr=https://x/pr/1")
        st = json.loads(cli("status", str(fleet_dir), "--json").stdout)
        h.test_result("status json shape", st["rows"][0]["state"] == "done" and st["ready"] == [])

    # Heal cap and record structure (Step 7)
    print()
    print("### Heal write-ahead cap and record structure")
    with tempfile.TemporaryDirectory() as tmp:
        data = {"repo": REPO, "tickets": [{"issue": 42}]}
        t = data["tickets"][0]

        # Write-ahead cap: once per cause
        result1 = fl.heal_write_ahead(t, "missing-deps", "implement")
        h.test_result("heal_write_ahead returns True on first call", result1 is True)
        h.test_result(
            "heal_write_ahead creates heals entry",
            "heals" in t and "missing-deps" in t["heals"],
        )
        h.test_result(
            "heal_write_ahead sets outcome to 'attempted'",
            t["heals"]["missing-deps"]["outcome"] == "attempted",
        )

        result2 = fl.heal_write_ahead(t, "missing-deps", "implement")
        h.test_result("heal_write_ahead returns False on second call (cap hit)", result2 is False)
        h.test_result(
            "heal_write_ahead doesn't duplicate cause entry",
            len(t.get("heals", {})) == 1,
        )

        # Different cause still works
        result3 = fl.heal_write_ahead(t, "other-cause", "implement")
        h.test_result("heal_write_ahead works for different cause", result3 is True)

        # heal_finish updates the record
        fl.heal_finish(t, "missing-deps", "install", "healed", "retry-recommended", "0a1b2c3d4e5f6071")
        h.test_result(
            "heal_finish updates tool name",
            t["heals"]["missing-deps"]["tool"] == "install",
        )
        h.test_result(
            "heal_finish updates outcome",
            t["heals"]["missing-deps"]["outcome"] == "healed",
        )
        h.test_result(
            "heal_finish updates recommendation",
            t["heals"]["missing-deps"]["recommendation"] == "retry-recommended",
        )
        h.test_result(
            "heal_finish updates stop_key",
            t["heals"]["missing-deps"]["stop_key"] == "0a1b2c3d4e5f6071",
        )

        # Attempted outcome (crashed heal)
        t2 = {"issue": 43}
        fl.heal_write_ahead(t2, "missing-deps", "implement")
        h.test_result(
            "'attempted' outcome is written when heal crashes",
            t2["heals"]["missing-deps"]["outcome"] == "attempted",
        )

        # A non-dict heals value is replaced rather than crashing the write-ahead
        t4 = {"issue": 45, "heals": "garbage"}
        h.test_result("heal_write_ahead recovers from a non-dict heals value",
                      fl.heal_write_ahead(t4, "missing-deps", "implement") is True
                      and t4["heals"]["missing-deps"]["outcome"] == "attempted")

        # heal_note for diagnosis or probe refusal, written through the real function
        t3 = {"issue": 44}
        fl.heal_set_note(t3, "f0e1d2c3b4a59687", "Manifest changed; needs approval.")
        h.test_result("heal_note has stop_key", t3["heal_note"]["stop_key"] == "f0e1d2c3b4a59687")
        h.test_result("heal_note has line", "Manifest changed" in t3["heal_note"]["line"])
        fl.heal_set_note(t3, "f0e1d2c3b4a59687", "x" * 300)
        h.test_result("heal_note line is bounded to 160 chars", len(t3["heal_note"]["line"]) == 160)

        # matching_heal: a record older than the latest run describes an earlier attempt
        K = "0a1b2c3d4e5f6071"
        stale = {"runs": [{"ended": "2026-11-02T10:00:00Z"}],
                 "heals": {"missing-deps": {"stop_key": K, "at": "2026-11-02T09:00:00Z", "outcome": "healed"}},
                 "heal_note": {"stop_key": K, "at": "2026-11-02T09:00:00Z", "line": "old"}}
        h.test_result("matching_heal ignores a heal older than the latest run",
                      fl.matching_heal(stale, K) == (None, None))
        current = {"runs": [{"ended": "2026-11-02T10:00:00Z"}],
                   "heals": {"missing-deps": {"stop_key": K, "at": "2026-11-02T11:00:00Z", "outcome": "healed"}},
                   "heal_note": {"stop_key": K, "at": "2026-11-02T11:00:00Z", "line": "new"}}
        h.test_result("matching_heal returns a heal newer than the latest run",
                      fl.matching_heal(current, K)[0] is current["heals"]["missing-deps"]
                      and fl.matching_heal(current, K)[1] is current["heal_note"])
        h.test_result("matching_heal with no runs accepts any record for the key",
                      fl.matching_heal({"heals": {"missing-deps": {"stop_key": K, "at": "2026-11-02T09:00:00Z"}}}, K)[0]
                      is not None)
        h.test_result("matching_heal with a different key matches nothing",
                      fl.matching_heal(current, "ffffffffffffffff") == (None, None))

        # Project override: an absent .claude/project.yaml means no override and no diagnosis
        sys.path.insert(0, str(REPO_ROOT))
        from scripts.workflow import heal as heal_mod
        h.test_result("absent project.yaml gives an empty override with no diagnosis",
                      heal_mod._read_project_override(Path(tmp)) == ({}, None))

    # heal_child_alive: a recorded heal child is alive only while its pid and start time both still match
    print()
    print("### Heal child identity and resume refusal")
    with tempfile.TemporaryDirectory() as tmp:
        child = subprocess.Popen(["sleep", "30"])
        try:
            started = fl._proc_start(child.pid)
            h.test_result("live child with matching start time counts as alive",
                          fl.heal_child_alive({"heal_child": {"pid": child.pid, "started": started}}) is True)
            h.test_result("live pid with a different start time (reuse) does not count",
                          fl.heal_child_alive({"heal_child": {"pid": child.pid,
                                                              "started": "Mon Jan  1 00:00:00 2000"}}) is False)
            h.test_result("no heal_child recorded does not count",
                          fl.heal_child_alive({}) is False)
        finally:
            child.kill()
            child.wait()
        h.test_result("reaped child no longer counts as alive",
                      fl.heal_child_alive({"heal_child": {"pid": child.pid, "started": started}}) is False)

        # run() refuses to resume while the recorded heal child lives, and launches nothing
        fleet_dir = Path(tmp) / "fleet"
        fleet_dir.mkdir()
        live = subprocess.Popen(["sleep", "30"])
        try:
            (fleet_dir / "fleet.json").write_text(json.dumps({
                "repo": REPO, "main_worktree": tmp, "tickets": [
                    {"issue": 8, "heal_child": {"pid": live.pid, "started": fl._proc_start(live.pid)}}]}))
            real_launch = fl._launch
            launched: list = []
            fl._launch = lambda *a, **k: launched.append(a)
            try:
                import io as _io
                import contextlib as _ctx
                buf = _io.StringIO()
                with _ctx.redirect_stdout(buf):
                    rc = fl.run(fleet_dir, 8, None)
            finally:
                fl._launch = real_launch
            h.test_result("run refuses to resume while the heal child is alive", rc == 2,
                          f"rc={rc}")
            h.test_result("refusal says heal still running", "heal still running" in buf.getvalue(),
                          f"stdout={buf.getvalue()!r}")
            h.test_result("refusal launches no claude", launched == [])
        finally:
            live.kill()
            live.wait()

        # _run_cli is bounded: a grandchild holding stdout must not wedge the supervisor
        real_grace = fl.HEAL_TERM_GRACE_SECS
        fl.HEAL_TERM_GRACE_SECS = 0.3
        spawned: list = []
        try:
            t0 = time.monotonic()
            out = fl._run_cli(["sh", "-c", "sleep 30 & sleep 30"], Path(tmp), 0.3, on_spawn=spawned.append)
            elapsed = time.monotonic() - t0
        finally:
            fl.HEAL_TERM_GRACE_SECS = real_grace
        h.test_result("_run_cli returns None on timeout", out is None)
        h.test_result("_run_cli timeout is bounded under 15 seconds", elapsed < 15, f"elapsed={elapsed:.2f}s")
        h.test_result("_run_cli reports the child pid to on_spawn", len(spawned) == 1 and isinstance(spawned[0], int))

    check_test_changes_ask_contract(h)

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
