#!/usr/bin/env python3
"""The places that make temp folders (doctor, tests-command, main-check, merge, the CLI) use scratch folders.

Run with: python3 tests/test_flow3_scratch_sites.py
"""
import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="scratch-sites-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ.pop("FLOW3_CONFIG_HOME", None)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import checks, scratch  # noqa: E402

DAY = 86400

# A flow3 process of its own. argv: code root, action, then the action's arguments.
CHILD = """
import json, signal, sys
from pathlib import Path
signal.signal(signal.SIGINT, signal.default_int_handler)
sys.path.insert(0, sys.argv[1])
from scripts.flow3 import mainsweep, provider, repoconfig
action, args = sys.argv[2], sys.argv[3:]
if action == "doctor":
    report = repoconfig.doctor(Path(args[0]))
    print(json.dumps({"ok": report.ok, "lines": list(report.lines)}))
elif action == "testscheck":
    repoconfig.check_tests_command(Path(args[0]), "*.sh")
elif action == "maincheck":
    mainsweep.run(Path(args[0]), repoconfig.load(Path(args[0])), force=True)
elif action == "merge":
    origin, head = args
    provider.LocalProvider(Path(origin), "r").merge_pr(1, head, "squash")
"""

# Holds a scratch folder open until killed. argv: code root, prefix, ready file.
OWNER = """
import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts.flow3 import scratch
with scratch.scratch_dir(sys.argv[2], sweep_first=False) as folder:
    Path(sys.argv[3] + ".tmp").write_text(str(folder))
    os.replace(sys.argv[3] + ".tmp", sys.argv[3])
    time.sleep(120)
"""


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


def new_dir(name: str) -> Path:
    path = TMP / name
    path.mkdir(parents=True)
    return path


def make_repo(name: str) -> Path:
    """A bare origin plus a clone with main pushed."""
    origin = TMP / "owner" / (name + ".git")
    origin.parent.mkdir(exist_ok=True)
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    sh(["git", "config", "commit.gpgsign", "false"], clone)
    (clone / "t.sh").write_text("#!/bin/sh\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    return clone


def write_config(repo: Path, install: Optional[str] = None) -> None:
    lines = ['provider: "local"']
    if install is not None:
        lines.append("install: %s" % json.dumps(install))
    lines += ["check:", '  full: "true"', "  tests:", '    "*.sh": "true {files}"']
    path = repo / ".claude" / "flow.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def child_env(root: Path) -> Dict[str, str]:
    return {**os.environ, "TMPDIR": str(root)}


def start_child(root: Path, log: Path, *args: str) -> "subprocess.Popen[Any]":
    with open(log, "w") as out:
        return subprocess.Popen([sys.executable, "-c", CHILD, str(ROOT)] + list(args),
                                env=child_env(root), stdout=out, stderr=out)


def stop(proc: "subprocess.Popen[Any]") -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def wait_for(condition: Callable[[], bool], secs: float = 30.0) -> bool:
    end = time.time() + secs
    while not condition():
        if time.time() > end:
            return False
        time.sleep(0.05)
    return True


def group_live(pgid: int) -> bool:
    out = sh(["ps", "-A", "-o", "pgid=,stat="], TMP)
    rows = [line.split() for line in out.splitlines()]
    return any(len(r) == 2 and r[0] == str(pgid) and not r[1].startswith("Z") for r in rows)


def kill_group(pgid: int) -> None:
    with contextlib.suppress(OSError):
        os.killpg(pgid, signal.SIGKILL)


def slow_install(ready: Path) -> str:
    """An install command that starts a background sleep, writes its group id to `ready`, and waits."""
    path, tmp = shlex.quote(str(ready)), shlex.quote(str(ready) + ".tmp")
    return "sleep 60 >/dev/null 2>&1 & echo $$ > %s && mv %s %s; wait" % (tmp, tmp, path)


def start_slow(name: str, action: str) -> "tuple":
    """Start `action` in a repo with a slow install. Returns (process, install pgid, repo, TMPDIR root)."""
    repo = make_repo(name)
    ready = TMP / (name + "-ready")
    write_config(repo, install=slow_install(ready))
    root = new_dir(name + "-root")
    log = TMP / (name + ".log")
    proc = start_child(root, log, action, str(repo))
    wait_for(lambda: ready.exists() or proc.poll() is not None)
    if not ready.exists():
        stop(proc)
        raise RuntimeError("the install never started: " + log.read_text())
    return proc, int(ready.read_text()), repo, root


def registered(repo: Path, folder: Path) -> List[str]:
    """Worktree paths the repo lists that lie inside folder."""
    inside = []
    for line in sh(["git", "worktree", "list", "--porcelain"], repo).splitlines():
        if line.startswith("worktree ") and folder.resolve() in Path(line[len("worktree "):]).resolve().parents:
            inside.append(line)
    return inside


def check_killed_site(h: Harness, action: str, prefix: str) -> None:
    label = "T18 %s" % action
    proc, pgid, repo, root = start_slow("killed-" + action, action)
    try:
        # Kill only once the install is recorded and its placeholder dropped. A kill before that lands in the
        # Popen-to-record gap, where the placeholder rightly keeps the folder (covered in test_flow3_scratch.py).
        def recorded() -> bool:
            return any((f / "agents" / ("%d.json" % pgid)).is_file() and not list((f / "agents").glob("pending-*"))
                       for f in root.glob(prefix + "*"))
        h.test_result(label + " install recorded before the kill", wait_for(recorded, 30))
        proc.send_signal(signal.SIGKILL)
        proc.wait()
        kill_group(pgid)
        wait_for(lambda: not group_live(pgid), 10)
        folders = list(root.glob(prefix + "*"))
        h.test_result(label + " leaves one folder with an owner.lock",
                      len(folders) == 1 and (folders[0] / "owner.lock").is_file(),
                      repr([list(f.iterdir()) for f in folders]))
        if len(folders) != 1:
            return
        folder = folders[0]
        h.test_result(label + " worktree registered before the sweep", len(registered(repo, folder)) == 1)
        with open(TMP / (action + "-sweep.log"), "w") as err:
            result = scratch.sweep(repo, root=root, err=err)
        h.test_result(label + " sweep removes the folder", not folder.exists(), repr(result))
        h.test_result(label + " sweep removes the registration", registered(repo, folder) == [],
                      repr(registered(repo, folder)))
    finally:
        kill_group(pgid)
        stop(proc)


def test_killed_doctor(h: Harness) -> None:
    check_killed_site(h, "doctor", "flow3-doctor-")


def test_killed_testscheck(h: Harness) -> None:
    check_killed_site(h, "testscheck", "flow3-testscheck-")


def test_killed_maincheck(h: Harness) -> None:
    check_killed_site(h, "maincheck", "flow3-main-check-")


def test_merge_leaves_nothing(h: Harness) -> None:
    repo = make_repo("merge")
    origin = TMP / "owner" / "merge.git"
    sh(["git", "checkout", "-q", "-b", "feature"], repo)
    (repo / "f.txt").write_text("f\n")
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "feature"], repo)
    sh(["git", "push", "-q", "origin", "feature"], repo)
    head = sh(["git", "rev-parse", "HEAD"], repo)
    (origin / "flow3" / "prs").mkdir(parents=True)
    (origin / "flow3" / "prs" / "1.json").write_text(json.dumps(
        {"number": 1, "url": "local://r/pr/1", "branch": "feature", "base": "main", "title": "t", "body": "",
         "state": "open"}))
    root = new_dir("merge-root")
    log = TMP / "merge.log"
    proc = start_child(root, log, "merge", str(origin), head)
    try:
        code = proc.wait(60)
    finally:
        stop(proc)
    h.test_result("T18 merge_pr succeeds", code == 0 and "f.txt" in sh(["git", "ls-tree", "--name-only", "main"],
                                                                       origin), log.read_text())
    h.test_result("T18 merge_pr leaves no flow3-merge- folder", list(root.glob("flow3-merge-*")) == [],
                  repr(list(root.iterdir())))


def test_interrupted_doctor(h: Harness) -> None:
    proc, pgid, _repo, root = start_slow("interrupted", "doctor")
    try:
        record_written = wait_for(lambda: bool(list(root.glob("flow3-doctor-*/agents/%d.json" % pgid))), 10)
        h.test_result("T19 the install command is recorded in the folder's agents dir", record_written,
                      repr(list(root.glob("*/*"))))
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            pass
        h.test_result("T19 the interrupted process exits", proc.poll() is not None)
        h.test_result("T19 no live process from the install", wait_for(lambda: not group_live(pgid), 10))
        h.test_result("T19 no flow3-doctor- folder", list(root.glob("flow3-doctor-*")) == [],
                      repr(list(root.iterdir())))
    finally:
        kill_group(pgid)
        stop(proc)


def unmarked(root: Path, name: str, days: float) -> Path:
    folder = root / name
    folder.mkdir()
    (folder / "data").write_text("x")
    stamp = time.time() - days * DAY
    os.utime(str(folder / "data"), (stamp, stamp))
    os.utime(str(folder), (stamp, stamp))
    return folder


def run_doctor(repo: Path, root: Path) -> Dict[str, Any]:
    done = subprocess.run([sys.executable, "-c", CHILD, str(ROOT), "doctor", str(repo)], env=child_env(root),
                          capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError("doctor failed to run: " + done.stderr)
    return json.loads(done.stdout.splitlines()[-1])


def check_leftover_notes(h: Harness, label: str, report: Dict[str, Any], old: Path, fresh: Path) -> None:
    lines = report["lines"]
    h.test_result(label + " found line",
                  any(ln.startswith("note leftovers: found 2 unmarked leftover temp folder(s)") for ln in lines),
                  repr(lines))
    deleted = [ln for ln in lines if ln.startswith("note leftovers: deleted unmarked leftover")]
    h.test_result(label + " only the old folder is reported deleted",
                  len(deleted) == 1 and old.name in deleted[0], repr(lines))
    h.test_result(label + " old folder gone, fresh one kept", not old.exists() and fresh.exists())


def test_doctor_reports_leftovers(h: Harness) -> None:
    repo = make_repo("leftovers")
    write_config(repo)
    clean = run_doctor(repo, new_dir("clean-root"))
    root = new_dir("leftovers-root")
    old = unmarked(root, "flow3-doctor-old", 8)
    fresh = unmarked(root, "flow3-doctor-fresh", 0)
    report = run_doctor(repo, root)
    check_leftover_notes(h, "T20", report, old, fresh)
    h.test_result("T20 ok is the same as without leftovers", report["ok"] == clean["ok"],
                  repr((clean, report)))


def test_doctor_reports_leftovers_with_bad_config(h: Harness) -> None:
    repo = make_repo("bad-config")
    write_config(repo)
    (repo / ".claude" / "flow.yaml").write_text("check: {}\n")
    root = new_dir("bad-config-root")
    old = unmarked(root, "flow3-doctor-old", 8)
    fresh = unmarked(root, "flow3-doctor-fresh", 0)
    report = run_doctor(repo, root)
    h.test_result("T20 invalid config is not ok, with the FAIL config line",
                  report["ok"] is False and any(ln.startswith("FAIL config:") for ln in report["lines"]),
                  repr(report))
    check_leftover_notes(h, "T20 invalid config", report, old, fresh)


def test_resume_sweeps(h: Harness) -> None:
    repo = make_repo("resume")
    write_config(repo)
    root = new_dir("resume-root")
    ready = TMP / "resume-ready"
    log = TMP / "resume-owner.log"
    with open(log, "w") as out:
        owner = subprocess.Popen([sys.executable, "-c", OWNER, str(ROOT), "flow3-testscheck-", str(ready)],
                                 env=child_env(root), stdout=out, stderr=out)
    try:
        wait_for(lambda: ready.exists() or owner.poll() is not None)
        if not ready.exists():
            raise RuntimeError("owner process did not get ready: " + log.read_text())
        folder = Path(ready.read_text())
    finally:
        stop(owner)
    h.test_result("T21 dead-owner folder exists before resume", folder.is_dir() and folder.parent.resolve() == root)
    done = subprocess.run([sys.executable, "-m", "scripts.flow3", "resume", "999", "--repo-root", str(repo)],
                          cwd=str(ROOT), env=child_env(root), capture_output=True, text=True, timeout=120)
    h.test_result("T21 resume of an unknown flow fails",
                  done.returncode != 0 and "no flow for issue 999" in done.stderr, done.stdout + done.stderr)
    h.test_result("T21 the dead-owner folder is removed", not folder.exists(), done.stderr)


def test_check_run_leaves_no_placeholder(h: Harness) -> None:
    work = new_dir("placeholder-run")
    adir = work / "agents"
    seen = work / "seen"
    run = checks.run("ls %s > %s" % (shlex.quote(str(adir)), shlex.quote(str(seen))), work, "install", 30,
                     work / "out.log", agents_dir=adir)
    h.test_result("T64 check.run succeeds", run.ok, run.trimmed)
    left = sorted(p.name for p in adir.iterdir()) if adir.is_dir() else []
    h.test_result("T64 no pending-*.json remains", [n for n in left if n.startswith("pending-")] == [], repr(left))
    h.test_result("T64 no record remains", left == [], repr(left))
    h.test_result("T64 the command saw its record or placeholder", seen.is_file() and seen.read_text().strip() != "",
                  seen.read_text() if seen.is_file() else "no output")


def main() -> None:
    h = Harness("Flow v3 scratch folder sites")
    tests = (
        test_killed_doctor, test_killed_testscheck, test_killed_maincheck, test_merge_leaves_nothing,
        test_interrupted_doctor, test_doctor_reports_leftovers, test_doctor_reports_leftovers_with_bad_config,
        test_resume_sweeps, test_check_run_leaves_no_placeholder,
    )
    for test in tests:
        try:
            test(h)
        except Exception:
            h.test_result(test.__name__ + " raised", False, traceback.format_exc())
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
