#!/usr/bin/env python3
"""Tests for scripts/flow3/scratch.py (leftover temp folder sweep) and the agent record helpers it uses.

Run with: python3 tests/test_flow3_scratch.py
"""
import contextlib
import errno
import fcntl
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Iterator, List, Optional

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import agents, checks, scratch  # noqa: E402

DAY = 86400

# Holds a scratch folder open until killed. argv: code root, prefix, repo ('' for none), ready file.
OWNER = """
import subprocess, sys, time, os
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts.flow3 import scratch
prefix, repo, ready = sys.argv[2], sys.argv[3], sys.argv[4]
with scratch.scratch_dir(prefix, Path(repo) if repo else None, sweep_first=False) as folder:
    if repo:
        subprocess.run(["git", "-C", repo, "worktree", "add", "-q", "--detach", str(folder / "base"), "HEAD"],
                       check=True, capture_output=True)
    Path(ready + ".tmp").write_text(str(folder))
    os.replace(ready + ".tmp", ready)
    time.sleep(120)
"""


def new_dir(tmp: Path, name: str) -> Path:
    path = tmp / name
    path.mkdir(parents=True)
    return path


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo)] + list(args), check=True, capture_output=True, text=True).stdout


def make_repo(tmp: Path, name: str, store: Optional[Path] = None) -> Path:
    """A repo with one commit. With store, its git dir lives there (git init --separate-git-dir)."""
    repo = new_dir(tmp, name)
    git(repo, "init", "-q", *(["--separate-git-dir", str(store)] if store is not None else []))
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "README").write_text("x\n")
    git(repo, "add", "README")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def add_worktree(repo: Path, path: Path) -> None:
    git(repo, "worktree", "add", "-q", "--detach", str(path), "HEAD")


def registered(repo: Path, folder: Path) -> List[str]:
    """Worktree paths the repo lists that lie inside folder."""
    inside = []
    for line in git(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            path = Path(line[len("worktree "):]).resolve()
            if folder.resolve() in path.parents:
                inside.append(str(path))
    return inside


def resolved(paths: Any) -> List[Path]:
    return [Path(p).resolve() for p in paths]


def start_owner(tmp: Path, root: Path, repo: Optional[Path], prefix: str) -> "tuple":
    """Start a process holding a scratch_dir under root. Returns (process, folder)."""
    ready = Path(temp_dir(prefix="scratch-ready-")) / "ready"
    log = ready.parent / "log"
    env = {**os.environ, "TMPDIR": str(root)}
    with open(log, "w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-c", OWNER, str(REPO_ROOT), prefix, str(repo) if repo else "", str(ready)],
            env=env, stdout=out, stderr=out)
    end = time.time() + 30
    while not ready.exists():
        if proc.poll() is not None or time.time() > end:
            stop(proc)
            raise RuntimeError("owner process did not get ready: " + log.read_text())
        time.sleep(0.05)
    return proc, Path(ready.read_text()).resolve()


def stop(proc: "subprocess.Popen[Any]") -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def dead_folder(tmp: Path, root: Path, repo: Optional[Path] = None, prefix: str = "flow3-merge-") -> Path:
    """A marked folder whose owner was SIGKILLed."""
    proc, folder = start_owner(tmp, root, repo, prefix)
    proc.send_signal(signal.SIGKILL)
    proc.wait()
    return folder


def set_age(path: Path, now: float, days: float) -> None:
    """Set the mtime of path and everything under it, children first."""
    stamp = now - days * DAY
    for dirpath, dirnames, filenames in os.walk(str(path), topdown=False):
        for name in filenames + dirnames:
            os.utime(os.path.join(dirpath, name), (stamp, stamp), follow_symlinks=False)
    os.utime(str(path), (stamp, stamp))


def unmarked_folder(root: Path, name: str, now: float, days: float, size: int = 10) -> Path:
    folder = new_dir(root, name)
    (folder / "data").write_bytes(b"x" * size)
    set_age(folder, now, days)
    return folder


def sweep(repo: Optional[Path], root: Path, **kwargs: Any) -> Any:
    kwargs.setdefault("err", io.StringIO())
    return scratch.sweep(repo, root=root, **kwargs)


@contextlib.contextmanager
def captured_stdout() -> Iterator[List[str]]:
    """Capture file descriptor 1 and sys.stdout, so output from subprocesses counts too."""
    out: List[str] = []
    sys.stdout.flush()
    saved = os.dup(1)
    buf = io.StringIO()
    with tempfile.TemporaryFile() as f:
        os.dup2(f.fileno(), 1)
        try:
            with contextlib.redirect_stdout(buf):
                yield out
        finally:
            os.dup2(saved, 1)
            os.close(saved)
            f.seek(0)
            out.append(buf.getvalue() + f.read().decode(errors="replace"))


def record_path(folder: Path, pid: int) -> Path:
    return scratch.agents_dir(folder) / ("%d.json" % pid)


def edit_record(folder: Path, pid: int, drop: tuple = (), **changes: Any) -> None:
    path = record_path(folder, pid)
    data = json.loads(path.read_text())
    data.update(changes)
    for key in drop:
        data.pop(key, None)
    path.write_text(json.dumps(data))


@contextlib.contextmanager
def recorded_sleeper(folder: Path) -> Iterator["subprocess.Popen[bytes]"]:
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        agents.record(scratch.agents_dir(folder), proc.pid, "check", "sleep 60", timeout_secs=30)
        yield proc
    finally:
        stop(proc)


@contextlib.contextmanager
def recorded_leaderless_group(folder: Path) -> Iterator["tuple"]:
    """A recorded shell that has exited, leaving a `sleep 60` in its group. Yields (leader pid, sleep pid)."""
    leader = subprocess.Popen(["sh", "-c", "sleep 60 >/dev/null 2>&1 & echo $!; sleep 1"],
                              start_new_session=True, stdout=subprocess.PIPE)
    try:
        assert leader.stdout is not None
        child = int(leader.stdout.readline())
        agents.record(scratch.agents_dir(folder), leader.pid, "check", "shell", timeout_secs=30)
        leader.wait(10)
        leader.stdout.close()
        yield leader.pid, child
    finally:
        with contextlib.suppress(OSError):
            os.killpg(leader.pid, signal.SIGKILL)
        leader.wait()


def pid_running(pid: int) -> bool:
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def test_killed_and_live_owner(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    live, live_folder = start_owner(tmp, root, repo, "flow3-doctor-")
    try:
        dead = dead_folder(tmp, root, repo, "flow3-doctor-")
        result = sweep(repo, root)
        h.test_result("T1 dead folder listed in removed", dead in resolved(result.removed), repr(result))
        h.test_result("T1 dead folder is gone", not dead.exists())
        h.test_result("T1 no registration inside it", registered(repo, dead) == [], repr(registered(repo, dead)))
        h.test_result("T2 live folder listed in kept", live_folder in resolved(result.kept), repr(result))
        h.test_result("T2 live folder still exists", (live_folder / "base" / "README").exists())
        h.test_result("T2 live registration still listed", len(registered(repo, live_folder)) == 1)
    finally:
        stop(live)


def test_left_alone(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    now = time.time()
    target = unmarked_folder(tmp, "target", now, 30)
    link = root / "flow3-doctor-x"
    link.symlink_to(target)
    other = unmarked_folder(root, "flow3-other-abc", now, 30)
    fresh = new_dir(root, "flow3-testscheck-abc")
    (fresh / "a").write_bytes(b"x" * 1234)
    (fresh / "sub").mkdir()
    (fresh / "sub" / "b").write_bytes(b"x" * 100)
    result = sweep(None, root, now=now)
    h.test_result("T3 symlink and target untouched", link.is_symlink() and (target / "data").exists())
    h.test_result("T3 other prefix untouched", (other / "data").exists())
    h.test_result("T3 fresh unmarked folder untouched", (fresh / "a").exists() and (fresh / "sub" / "b").exists())
    found = [u for u in result.unmarked if Path(u.path).resolve() == fresh]
    h.test_result("T3 listed once as not deleted", len(found) == 1 and found[0].deleted is False,
                  repr(result.unmarked))
    h.test_result("T3 size_bytes", bool(found) and found[0].size_bytes == 1334, repr(found))


def test_unmarked_ages(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    old = new_dir(root, "flow3-doctor-a1b2c3d4")
    add_worktree(repo, old / "base")
    set_age(old, now, 8)
    recent = new_dir(root, "flow3-doctor-recent")
    (recent / "f").write_text("x")
    os.utime(str(recent / "f"), (now - DAY, now - DAY))
    os.utime(str(recent), (now - 8 * DAY, now - 8 * DAY))
    half = new_dir(root, "flow3-testscheck-half")
    (half / "owner.lock.tmp").write_text("")
    set_age(half, now, 8)
    result = sweep(repo, root, now=now)
    deleted = {Path(u.path).resolve(): u.deleted for u in result.unmarked}
    h.test_result("T4 old folder deleted", not old.exists() and deleted.get(old) is True, repr(result))
    h.test_result("T4 folder with a recent file kept", (recent / "f").exists() and deleted.get(recent) is False,
                  repr(result))
    h.test_result("T4 lone owner.lock.tmp folder deleted", not half.exists(), repr(result))
    h.test_result("T4 registration in deleted folder gone", registered(repo, old) == [], repr(registered(repo, old)))


def test_report(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    now = time.time()
    old = unmarked_folder(root, "flow3-merge-old", now, 8, size=1500000)
    fresh = unmarked_folder(root, "flow3-merge-fresh", now, 0, size=1500000)
    buf = io.StringIO()
    with captured_stdout() as out:
        scratch.sweep(None, root=root, now=now, report=True, err=buf)
    lines = buf.getvalue().splitlines()
    summary = [ln for ln in lines if ln.startswith("flow3: found 2 unmarked leftover temp folder(s)")]
    h.test_result("T5 summary line", len(summary) == 1, repr(lines))
    h.test_result("T5 total MB and oldest age",
                  bool(summary) and re.search(r"\d+\.\d MB in total, oldest untouched for 8\.0 days", summary[0])
                  is not None, repr(summary))
    gone = [ln for ln in lines if ln.startswith("flow3: deleted unmarked leftover ")]
    h.test_result("T5 only the deleted folder is named",
                  len(gone) == 1 and str(old) in gone[0] and str(fresh) not in gone[0], repr(lines))
    h.test_result("T5 nothing on stdout", out == [""], repr(out))


def test_unremovable_unmarked(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    now = time.time()
    folder = new_dir(root, "flow3-merge-stuck")
    sub = new_dir(folder, "sub")
    (sub / "f").write_text("x")
    set_age(folder, now, 8)
    sub.chmod(0o000)
    try:
        result = sweep(None, root, now=now)
        found = [u for u in result.unmarked if Path(u.path).resolve() == folder]
        h.test_result("T6 unmarked, not deleted", len(found) == 1 and found[0].deleted is False, repr(result))
        h.test_result("T6 listed in failed", folder in resolved(p for p, _ in result.failed), repr(result.failed))
        lines = scratch.report_lines(result)
        h.test_result("T6 warning line",
                      any("warning: could not remove leftover %s" % folder in ln for ln in lines), repr(lines))
        h.test_result("T6 no deleted line",
                      not any("deleted unmarked leftover %s" % folder in ln for ln in lines), repr(lines))
    finally:
        sub.chmod(0o700)


def test_initializing_lock(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root, repo, "flow3-doctor-")
    git(repo, "worktree", "lock", "--reason", "initializing", str(folder / "base"))
    result = sweep(repo, root)
    h.test_result("T7 folder removed", not folder.exists(), repr(result))
    h.test_result("T7 registration gone", registered(repo, folder) == [], repr(registered(repo, folder)))


def test_missing_main_check(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    folder = new_dir(tmp, "flow3-main-check-a1b2c3d4").resolve()
    add_worktree(repo, folder / "tip")
    shutil.rmtree(folder)
    h.test_result("T8 registered before the sweep", len(registered(repo, folder)) == 1)
    result = sweep(repo, new_dir(tmp, "empty"))
    h.test_result("T8 stale registration removed", registered(repo, folder) == [], repr(registered(repo, folder)))
    lines = scratch.report_lines(result)
    h.test_result("T8 report says registrations were dropped",
                  any("dropped 1 stale worktree registration(s)" in ln for ln in lines), repr(lines))
    h.test_result("T8 report does not say a folder was removed",
                  not any("removed 1 temp folder(s)" in ln for ln in lines), repr(lines))


def test_no_repo(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    plain = dead_folder(tmp, root)
    repo = make_repo(tmp, "gone-repo")
    orphan = dead_folder(tmp, root, repo)
    shutil.rmtree(repo)
    result = sweep(None, root)
    h.test_result("T9 folder with no repo removed", not plain.exists(), repr(result))
    h.test_result("T9 folder whose repo was deleted removed", not orphan.exists(), repr(result))


def test_scratch_dir_exit(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    boom = ValueError("boom")
    for raises in (False, True):
        label = "T10 body raises" if raises else "T10 normal exit"
        caught = None
        folder = None
        try:
            with scratch.scratch_dir("flow3-doctor-", repo, root=root, err=io.StringIO()) as folder:
                add_worktree(repo, folder / "base")
                if raises:
                    raise boom
        except ValueError as e:
            caught = e
        h.test_result(label + " exception unchanged", caught is (boom if raises else None), repr(caught))
        h.test_result(label + " folder removed", folder is not None and not folder.exists())
        h.test_result(label + " registration removed", folder is not None and registered(repo, folder) == [])


def test_orphaned_command(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root)
    with recorded_sleeper(folder) as proc:
        # This process is the parent, so reap the sleep as soon as it dies.
        reaper = threading.Thread(target=proc.wait, daemon=True)
        reaper.start()
        result = sweep(None, root, now=time.time())
        h.test_result("T11 kept within timeout", folder.exists() and folder in resolved(result.kept), repr(result))
        h.test_result("T11 process alive within timeout", pid_running(proc.pid))
        edit_record(folder, proc.pid, started_at=time.time() - 31)
        result = sweep(None, root, now=time.time())
        reaper.join(10)
        h.test_result("T11 process group stopped", not reaper.is_alive() and not agents._members_live(proc.pid))
        h.test_result("T11 folder removed", not folder.exists(), repr(result))


def test_group_liveness(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root)
    with recorded_leaderless_group(folder) as (_leader, child):
        result = sweep(None, root)
        h.test_result("T12 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
        time.sleep(0.2)
        h.test_result("T12 group member still alive", pid_running(child))


def test_expired_leaderless(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root)
    with recorded_leaderless_group(folder) as (leader, child):
        edit_record(folder, leader, started_at=time.time() - 100)
        result = sweep(None, root)
        h.test_result("T13 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
        h.test_result("T13 warning names the pid as not verified",
                      any(str(leader) in w and "verif" in w.lower() for w in result.warnings), repr(result.warnings))
        time.sleep(0.3)
        h.test_result("T13 sleep not signalled", pid_running(child))


def test_expired_no_boot(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root)
    with recorded_sleeper(folder) as proc:
        edit_record(folder, proc.pid, boot="", started_at=time.time() - 100)
        result = sweep(None, root)
        h.test_result("T14 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
        h.test_result("T14 warning recorded", bool(result.warnings), repr(result))
        time.sleep(0.3)
        h.test_result("T14 process still alive", proc.poll() is None, repr(proc.returncode))


def check_kept_with_warning(h: Harness, label: str, folder: Path, root: Path) -> None:
    result = sweep(None, root)
    h.test_result(label + " folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result(label + " warning recorded", bool(result.warnings), repr(result))


def test_unverifiable_records(h: Harness, tmp: Path) -> None:
    incomplete = json.dumps({"pid": "x", "pgid": 123, "role": "check", "label": "x", "started": "s",
                             "started_at": time.time(), "timeout_secs": 30})
    cases = (
        ("T15 garbage json", "123.json", "{not json"),
        ("T15 half-written record", ".123.json.tmp", "{not json"),
        ("T15 empty object", "123.json", "{}"),
        ("T15 non-numeric pid", "123.json", incomplete),
    )
    for label, name, content in cases:
        root = new_dir(tmp, label.replace(" ", "-"))
        folder = dead_folder(tmp, root)
        scratch.agents_dir(folder).mkdir(exist_ok=True)
        (scratch.agents_dir(folder) / name).write_text(content)
        check_kept_with_warning(h, label, folder, root)

    for label, pgid in (("T15 pgid differs from pid", 1), ("T15 pgid zero", 0)):
        root = new_dir(tmp, label.replace(" ", "-"))
        folder = dead_folder(tmp, root)
        with recorded_sleeper(folder) as proc:
            edit_record(folder, proc.pid, pgid=pgid, started_at=time.time() - 100)
            h.test_result(label + " verifier rejects it",
                          scratch._verify_record(record_path(folder, proc.pid)) is not None)
            check_kept_with_warning(h, label, folder, root)
            time.sleep(0.3)
            h.test_result(label + " nothing signalled", proc.poll() is None, repr(proc.returncode))

    for label in ("T15 no started_at or timeout_secs", "T15 start time mismatch without started_fmt"):
        root = new_dir(tmp, label.replace(" ", "-"))
        folder = dead_folder(tmp, root)
        with recorded_sleeper(folder) as proc:
            if "mismatch" in label:
                edit_record(folder, proc.pid, drop=("started_fmt",), started="not-the-start-time",
                            started_at=time.time() - 100)
            else:
                edit_record(folder, proc.pid, drop=("started_at", "timeout_secs"))
            check_kept_with_warning(h, label, folder, root)
            time.sleep(0.3)
            h.test_result(label + " process still alive", proc.poll() is None, repr(proc.returncode))


def test_sweep_never_raises(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root)
    sub = new_dir(folder, "sub")
    (sub / "f").write_text("x")
    sub.chmod(0o000)
    try:
        buf = io.StringIO()
        with captured_stdout() as out:
            result = scratch.sweep(repo, root=root, err=buf)
        h.test_result("T16 listed in failed", folder in resolved(p for p, _ in result.failed), repr(result))
        h.test_result("T16 warning on err", "warning:" in buf.getvalue(), repr(buf.getvalue()))
        h.test_result("T16 owner.lock still present", (folder / "owner.lock").exists())
        h.test_result("T16 nothing on stdout", out == [""], repr(out))
        with scratch.scratch_dir("flow3-doctor-", repo, root=root, err=io.StringIO()) as new:
            h.test_result("T16 scratch_dir still yields a new folder", new.is_dir() and new.resolve() != folder)
    finally:
        sub.chmod(0o700)


def test_record_helpers(h: Harness, tmp: Path) -> None:
    d = tmp / "agents"
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        before = time.time()
        agents.record(d, proc.pid, "check", "sleep 60", timeout_secs=12)
        after = time.time()
        good = d / ("%d.json" % proc.pid)
        data = json.loads(good.read_text())
        h.test_result("T17 timeout_secs stored", data.get("timeout_secs") == 12, repr(data))
        started_at = data.get("started_at")
        h.test_result("T17 started_at is now",
                      isinstance(started_at, (int, float)) and before - 1 <= started_at <= after + 1, repr(data))

        garbage = d / "123.json"
        garbage.write_text("{not json")
        half = d / ".456.json.tmp"
        half.write_text("{")
        raw = {Path(p).name: value for p, value in agents.read_raw(d)}
        h.test_result("T17 garbage json reads as None", garbage.name in raw and raw[garbage.name] is None, repr(raw))
        h.test_result("T17 tmp file reads as None", half.name in raw and raw[half.name] is None, repr(raw))
        h.test_result("T17 neither is deleted", garbage.exists() and half.exists())

        h.test_result("T17 fresh record verifies", bool(data.get("boot"))
                      and agents.strict_identity_problem(data) is None, repr(data))
        h.test_result("T17 changed start time has a reason",
                      bool(agents.strict_identity_problem({**data, "started": "not-the-start-time"})))
        h.test_result("T17 empty boot has a reason", bool(agents.strict_identity_problem({**data, "boot": ""})))
        stop(proc)
        h.test_result("T17 exited leader has a reason", bool(agents.strict_identity_problem(data)))
    finally:
        stop(proc)


def test_user_worktrees_survive(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    home = new_dir(tmp, "home")
    now = time.time()
    queue = new_dir(home, "flow3-merge-queue")
    wt = queue / "wt"
    add_worktree(repo, wt)
    (queue / "sibling.txt").write_text("keep")
    set_age(queue, now, 8)
    result = sweep(repo, new_dir(tmp, "root"), now=now)
    h.test_result("T20 user worktree kept on disk", (wt / "README").exists(), repr(result))
    h.test_result("T20 sibling file kept", (queue / "sibling.txt").exists())
    h.test_result("T20 registration kept", len(registered(repo, queue)) == 1, repr(registered(repo, queue)))


def test_main_checkout_survives(h: Harness, tmp: Path) -> None:
    now = time.time()
    # Case 1: the main checkout has flow3's exact layout (<elsewhere>/flow3-doctor-XXXXXXXX/base), is aged 8 days,
    # and is the repo_root. Its own parent must not be taken as a candidate.
    elsewhere = new_dir(tmp, "elsewhere")
    parent = new_dir(elsewhere, "flow3-doctor-a1b2c3d4").resolve()
    repo = make_repo(parent, "base")
    set_age(parent, now, 8)
    sweep(repo, new_dir(tmp, "root"), now=now)
    h.test_result("T21 main checkout kept", (repo / "README").exists())
    h.test_result("T21 main checkout git dir kept", (repo / ".git").exists())
    h.test_result("T21 parent kept", parent.exists())
    # Case 2: a linked worktree elsewhere is repo_root, and the main checkout sits in a correctly shaped parent.
    # The main checkout is then the first listed entry, so the skip of that entry is what keeps it safe. The
    # common-dir guard is stubbed out for this sweep, so only the first-entry skip can protect main2.
    parent2 = new_dir(elsewhere, "flow3-doctor-b1c2d3e4").resolve()
    main2 = make_repo(parent2, "base")
    linked = tmp / "linked-wt"
    add_worktree(main2, linked)
    set_age(parent2, now, 8)
    real_common = scratch._common_dir
    scratch._common_dir = lambda repo_root: None
    try:
        sweep(linked, new_dir(tmp, "root2"), now=now)
    finally:
        scratch._common_dir = real_common
    h.test_result("T21 main checkout kept when a linked worktree is repo_root", (main2 / "README").exists())
    h.test_result("T21 main checkout git dir kept when a linked worktree is repo_root", (main2 / ".git").exists())
    h.test_result("T21 parent kept when a linked worktree is repo_root", parent2.exists())


def test_shaped_outside_root(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    add_worktree(repo, folder / "base")
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T22 shaped folder outside root removed", not folder.exists(), repr(result))
    h.test_result("T22 registration gone", registered(repo, folder) == [], repr(registered(repo, folder)))


def test_found_through_registration(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root_a = new_dir(tmp, "root-a")
    root_b = new_dir(tmp, "root-b")
    dead = dead_folder(tmp, root_a, repo, "flow3-doctor-")
    result = sweep(repo, root_b)
    h.test_result("T23 dead folder under another root removed", dead in resolved(result.removed) and not dead.exists(),
                  repr(result))
    h.test_result("T23 registration gone", registered(repo, dead) == [], repr(registered(repo, dead)))


def test_expired_stop_failure(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root)
    with recorded_sleeper(folder) as proc:
        edit_record(folder, proc.pid, started_at=time.time() - 100)
        real = agents.stop_all
        agents.stop_all = lambda adir, grace=5.0, **kwargs: ([], ["agent check (stub) could not be stopped"])
        try:
            result = sweep(None, root)
        finally:
            agents.stop_all = real
        h.test_result("T24 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
        h.test_result("T24 folder not in removed", folder not in resolved(result.removed), repr(result))
        h.test_result("T24 stop failure in warnings", any("stub" in w for w in result.warnings), repr(result.warnings))


def test_verifier_fails_before_kill(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = dead_folder(tmp, root)
    # The shell ignores SIGTERM, and so does its child, so the group survives TERM and reaches the KILL step.
    ready = tmp / "trap-ready"
    proc = subprocess.Popen(["sh", "-c", 'trap "" TERM; : > "$0"; sleep 60', str(ready)], start_new_session=True)
    try:
        # Wait until the trap is in place; a faster start-time lookup can otherwise send TERM before it is set.
        deadline = time.time() + 10
        while not ready.exists() and time.time() < deadline:
            time.sleep(0.01)
        agents.record(scratch.agents_dir(folder), proc.pid, "check", "stubborn", timeout_secs=30)
        edit_record(folder, proc.pid, started_at=time.time() - 100)
        calls: List[Path] = []
        real = scratch._verify_record

        def flaky(path: Path) -> Optional[str]:
            calls.append(path)
            if len(calls) == 1:
                return None  # verified before SIGTERM
            return "leader's start time differs (pid reused?)"  # fails before SIGKILL

        scratch._verify_record = flaky
        try:
            result = sweep(None, root)
        finally:
            scratch._verify_record = real
        h.test_result("T25 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
        h.test_result("T25 warning carries the verifier reason",
                      any("pid reused" in w for w in result.warnings), repr(result.warnings))
        h.test_result("T25 no KILL: group still running", proc.poll() is None and agents._members_live(proc.pid))
        h.test_result("T25 verifier ran before TERM and before KILL", len(calls) == 2, repr(calls))
    finally:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def test_teardown_keeps_going(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = new_dir(root, "flow3-merge-teardown")
    for name in ("stuck", "other"):
        (new_dir(folder, name) / "f").write_text("x")
    (folder / "loose").write_text("x")
    real = shutil.rmtree
    first: List[str] = []  # the name of the first child the remover is asked to delete, whatever the listing order

    def picky(path: Any, *args: Any, **kwargs: Any) -> Any:
        name = os.path.basename(str(path))
        if not first:
            first.append(name)
            raise PermissionError("denied")
        return real(path, *args, **kwargs)

    shutil.rmtree = picky
    try:
        reason = scratch._remove(folder, {"repo_root": None, "common_dir": None})
    finally:
        shutil.rmtree = real
    failing = first[0] if first else ""
    others = [n for n in ("stuck", "other") if n != failing]
    kept = sorted(n for n in ("stuck", "other") if (folder / n).exists())
    h.test_result("T26 error returned", reason is not None, repr(reason))
    h.test_result("T26 only the failing child is kept", kept == [failing], repr((first, kept)))
    h.test_result("T26 the other child removed", all(not (folder / n).exists() for n in others), repr(kept))
    h.test_result("T26 loose file removed", not (folder / "loose").exists())
    h.test_result("T26 folder kept", folder.exists())


def test_failed_deregistration(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    folder = new_dir(root, "flow3-doctor-a1b2c3d4").resolve()
    add_worktree(repo, folder / "base")
    shutil.rmtree(folder)
    real_repo_git = scratch._repo_git
    real_drop = scratch._drop_admin_dirs

    def failing(marker: Any) -> Any:
        run = real_repo_git(marker)
        if run is None:
            return None

        def wrapped(args: List[str]) -> Optional[str]:
            if args[:2] in (["worktree", "unlock"], ["worktree", "remove"]):
                return None  # the registration cannot be removed
            return run(args)

        return wrapped

    scratch._repo_git = failing
    scratch._drop_admin_dirs = lambda common, folder: None
    try:
        result = sweep(repo, root)
    finally:
        scratch._repo_git = real_repo_git
        scratch._drop_admin_dirs = real_drop
    h.test_result("T27 folder lands in failed", folder in resolved(p for p, _ in result.failed), repr(result.failed))
    h.test_result("T27 not reported as removed", folder not in resolved(result.removed), repr(result.removed))
    h.test_result("T27 registration still listed", len(registered(repo, folder)) == 1)


def test_being_created(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    now = time.time()
    folder = unmarked_folder(root, "flow3-merge-creating", now, 8)
    holder = os.open(str(folder / "owner.lock.tmp"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        set_age(folder, now, 8)
        result = sweep(None, root, now=now)
        h.test_result("T28 folder kept", folder.exists(), repr(result))
        h.test_result("T28 not reported as an unmarked leftover",
                      not any(Path(u.path).resolve() == folder for u in result.unmarked), repr(result.unmarked))
        h.test_result("T28 not in failed", not any(Path(p).resolve() == folder for p, _ in result.failed),
                      repr(result.failed))
    finally:
        os.close(holder)


def test_non_git_repo_root(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    plain = new_dir(tmp, "plain")  # not a repo, and outside any enclosing repo
    now = time.time()
    old = unmarked_folder(root, "flow3-merge-old", now, 8)
    result = sweep(plain, root, now=now)
    lines = scratch.report_lines(result)
    h.test_result("T30 aged unmarked folder deleted", not old.exists(), repr(result))
    h.test_result("T30 deletion reported", any(ln.startswith("deleted unmarked leftover %s" % old) for ln in lines),
                  repr(lines))
    h.test_result("T30 no failure", not result.failed, repr(result.failed))


def test_marked_plain_repo_root(h: Harness, tmp: Path) -> None:
    store = tmp / "store"  # the common dir, which stays valid
    root = new_dir(tmp, "root")
    repo = make_repo(tmp, "repo", store=store)
    dead = dead_folder(tmp, root, repo, "flow3-doctor-")
    shutil.rmtree(repo)
    new_dir(tmp, "repo")  # the recorded repo_root is now a plain directory
    result = sweep(None, root)
    h.test_result("T31 dead folder removed", not dead.exists(), repr(result))
    listed = subprocess.run(["git", "--git-dir", str(store.resolve()), "worktree", "list", "--porcelain"],
                            capture_output=True, text=True).stdout
    h.test_result("T31 registration dropped through the common dir", str(dead.resolve()) not in listed, repr(listed))


def test_setup_lock_contention(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    real_open = os.open
    ok = False

    def contend(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, flags, *args, **kwargs)
        if str(path).endswith("owner.lock.tmp") and flags & os.O_EXCL:
            # Another process holds the tmp lock for about 0.2s, right after the owner creates the file.
            holder = real_open(str(path), os.O_RDONLY)
            fcntl.flock(holder, fcntl.LOCK_EX)
            threading.Timer(0.2, os.close, args=(holder,)).start()
        return fd

    os.open = contend
    try:
        with scratch.scratch_dir("flow3-doctor-", None, root=root, sweep_first=False,
                                 err=io.StringIO()) as folder:
            ok = folder.is_dir() and (folder / "owner.lock").exists()
    finally:
        os.open = real_open
    h.test_result("T32 scratch_dir succeeds while the tmp lock is briefly held", ok)


def test_setup_probe_error(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    now = time.time()
    folder = unmarked_folder(root, "flow3-merge-probe", now, 8)
    (folder / "owner.lock.tmp").write_text("")
    set_age(folder, now, 8)
    real = fcntl.flock

    def failing(fd: int, op: int) -> None:
        raise OSError(errno.ENOLCK, "no locks available")

    fcntl.flock = failing
    try:
        result = sweep(None, root, now=now)
    finally:
        fcntl.flock = real
    h.test_result("T33 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result("T33 warning names the probe error and the remedy",
                  any("could not probe its setup lock" in w and "delete" in w for w in result.warnings),
                  repr(result.warnings))
    entries = [u for u in result.unmarked if Path(u.path).resolve() == folder]
    h.test_result("T33 counted as an unmarked leftover, not deleted", len(entries) == 1 and entries[0].deleted is False,
                  repr(result.unmarked))
    h.test_result("T33 report line counts it", "found 1 unmarked leftover" in "\n".join(scratch.report_lines(result)),
                  repr(scratch.report_lines(result)))


def test_rmtree_vanished(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    now = time.time()
    folder = unmarked_folder(root, "flow3-merge-vanish", now, 8)
    real = shutil.rmtree

    def vanishing(path: Any, *args: Any, **kwargs: Any) -> None:
        raise FileNotFoundError(errno.ENOENT, "entry vanished", str(path))  # the folder itself stays

    shutil.rmtree = vanishing
    try:
        result = sweep(None, root, now=now)
    finally:
        shutil.rmtree = real
    entries = [u for u in result.unmarked if Path(u.path).resolve() == folder]
    h.test_result("T34 still listed as unmarked and not deleted",
                  len(entries) == 1 and entries[0].deleted is False and folder.exists(), repr(result.unmarked))
    h.test_result("T34 listed in failed", folder in resolved(p for p, _ in result.failed), repr(result.failed))


def test_user_worktree_in_root(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    queue = new_dir(root, "flow3-merge-queue")
    wt = queue / "wt"
    add_worktree(repo, wt)
    (queue / "sibling.txt").write_text("keep")
    set_age(queue, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T37 folder kept", queue.exists(), repr(result))
    h.test_result("T37 user worktree kept on disk", (wt / "README").exists())
    h.test_result("T37 sibling file kept", (queue / "sibling.txt").exists())
    h.test_result("T37 registration kept", len(registered(repo, queue)) == 1, repr(registered(repo, queue)))
    h.test_result("T37 warning emitted", any("not the flow3 layout; not touched" in w for w in result.warnings),
                  repr(result.warnings))


def test_checkout_guards(h: Harness, tmp: Path) -> None:
    now = time.time()
    # Case 1: repo_root is a linked worktree at <flow3-doctor-XXXXXXXX>/base.
    main = make_repo(tmp, "main")
    parent = new_dir(tmp, "flow3-doctor-a1b2c3d4").resolve()
    linked = parent / "base"
    add_worktree(main, linked)
    set_age(parent, now, 8)
    sweep(linked, new_dir(tmp, "root"), now=now)
    h.test_result("T36 checkout kept", (linked / "README").exists())
    h.test_result("T36 checkout registration kept", len(registered(main, parent)) == 1, repr(registered(main, parent)))
    # Case 2: the common dir lies inside a correctly shaped candidate parent. It sits under logs/, a name flow3
    # makes, so the unknown-entry check does not catch it and only the common-dir guard keeps the parent.
    parent_b = new_dir(tmp, "flow3-doctor-b1c2d3e4").resolve()
    new_dir(parent_b, "logs")
    store = parent_b / "logs" / "store"
    main_b = make_repo(tmp, "main-b", store=store)
    wt_b = parent_b / "base"
    add_worktree(main_b, wt_b)
    set_age(parent_b, now, 8)
    sweep(main_b, new_dir(tmp, "root-b"), now=now)
    h.test_result("T36 common dir inside a candidate survives", store.is_dir(), repr(store))
    h.test_result("T36 worktree inside it survives", (wt_b / "README").exists())


def test_shaped_outside_with_extra_file(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    add_worktree(repo, folder / "base")
    (folder / "notes.txt").write_text("mine")
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T35 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result("T35 notes.txt kept", (folder / "notes.txt").exists())
    h.test_result("T35 registration kept", len(registered(repo, folder)) == 1, repr(registered(repo, folder)))
    h.test_result("T35 warning names notes.txt", any("notes.txt" in w for w in result.warnings), repr(result.warnings))


def test_locked_worktree_outside_root(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    add_worktree(repo, folder / "base")
    git(repo, "worktree", "lock", str(folder / "base"))
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T38 locked worktree folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result("T38 registration kept", len(registered(repo, folder)) == 1, repr(registered(repo, folder)))
    h.test_result("T38 warning says locked", any("locked" in w for w in result.warnings), repr(result.warnings))


def test_setup_open_denied(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    now = time.time()
    folder = unmarked_folder(root, "flow3-merge-denied", now, 8)
    (folder / "owner.lock.tmp").write_text("")
    set_age(folder, now, 8)
    real_open = os.open

    def denying(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if str(path).endswith("owner.lock.tmp"):
            raise PermissionError(errno.EACCES, "denied", str(path))
        return real_open(path, flags, *args, **kwargs)

    os.open = denying
    try:
        result = sweep(None, root, now=now)
    finally:
        os.open = real_open
    h.test_result("T39 folder kept when the probe cannot open the tmp lock",
                  folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result("T39 warning emitted", any("could not probe its setup lock" in w for w in result.warnings),
                  repr(result.warnings))


def test_marked_with_extra_worktree(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    dead = dead_folder(tmp, root, repo, "flow3-doctor-")
    add_worktree(repo, dead / "x")
    result = sweep(repo, root)
    h.test_result("T41 dead marked folder removed", not dead.exists(), repr(result))
    h.test_result("T41 no registration inside it", registered(repo, dead) == [], repr(registered(repo, dead)))


def test_marked_merge_with_worktree(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    dead = dead_folder(tmp, root, repo, "flow3-merge-")
    result = sweep(repo, root)
    h.test_result("T42 dead marked merge folder removed", not dead.exists(), repr(result))
    h.test_result("T42 no registration inside it", registered(repo, dead) == [], repr(registered(repo, dead)))


def test_plain_dir_inside_other_repo(h: Harness, tmp: Path) -> None:
    store = tmp / "store"  # the common dir, which stays valid
    root = new_dir(tmp, "root")
    repo = make_repo(tmp, "repo", store=store)
    dead = dead_folder(tmp, root, repo, "flow3-doctor-")
    shutil.rmtree(repo)
    git(tmp, "init", "-q")  # tmp becomes an enclosing repo, which git finds by walking up from the plain repo_root
    new_dir(tmp, "repo")
    result = sweep(None, root)
    h.test_result("T43 dead folder removed", not dead.exists(), repr(result))
    listed = subprocess.run(["git", "--git-dir", str(store.resolve()), "worktree", "list", "--porcelain"],
                            capture_output=True, text=True).stdout
    h.test_result("T43 registration pruned in the recorded repo", str(dead.resolve()) not in listed, repr(listed))


def test_listing_unavailable(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    folder = unmarked_folder(root, "flow3-merge-unlisted", now, 8)
    real = scratch._repo_git

    def stub(marker: Any) -> Any:
        run = real(marker)
        if run is None:
            return None

        def wrapped(args: List[str]) -> Optional[str]:
            if args[:2] == ["worktree", "list"]:
                return None  # the listing fails
            return run(args)

        return wrapped

    scratch._repo_git = stub
    try:
        result = sweep(repo, root, now=now)
    finally:
        scratch._repo_git = real
    entries = [u for u in result.unmarked if Path(u.path).resolve() == folder]
    h.test_result("T40 folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result("T40 reported as unmarked and not deleted", len(entries) == 1 and entries[0].deleted is False,
                  repr(result.unmarked))
    h.test_result("T40 warning says the listing failed",
                  any("could not list worktrees" in w for w in result.warnings), repr(result.warnings))


def test_user_worktree_nested_in_root(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    queue = new_dir(root, "flow3-merge-queue")
    new_dir(queue, "sub")
    wt = queue / "sub" / "wt"
    add_worktree(repo, wt)
    (queue / "sibling.txt").write_text("keep")
    set_age(queue, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T44 folder kept", queue.exists(), repr(result))
    h.test_result("T44 nested user worktree kept on disk", (wt / "README").exists(), repr(result))
    h.test_result("T44 sibling file kept", (queue / "sibling.txt").exists())
    h.test_result("T44 registration kept", len(registered(repo, queue)) == 1, repr(registered(repo, queue)))


def test_user_worktree_is_root_folder(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    queue = root / "flow3-merge-queue"
    add_worktree(repo, queue)  # the folder itself is the user's worktree
    (queue / "sibling.txt").write_text("keep")
    set_age(queue, now, 8)
    result = sweep(repo, root, now=now)
    listed = git(repo, "worktree", "list", "--porcelain")
    h.test_result("T45 folder kept", queue.exists(), repr(result))
    h.test_result("T45 user worktree kept on disk", (queue / "README").exists(), repr(result))
    h.test_result("T45 registration kept", str(queue.resolve()) in listed, repr(listed))


def test_group_problem_pid_one(h: Harness, tmp: Path) -> None:
    for p in (1, 0, -5):
        h.test_result("T46 pid %d with pgid %d is not a valid group" % (p, p),
                      scratch._group_problem({"pid": p, "pgid": p}) is not None)


def check_outside_dirty(h: Harness, tmp: Path, label: str, config: bool, mutate: Any) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    add_worktree(repo, folder / "base")
    if config:
        git(repo, "config", "status.showUntrackedFiles", "no")
    work = mutate(folder / "base")
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result(label + " folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result(label + " work survives", work.exists(), repr(work))
    h.test_result(label + " registration kept", len(registered(repo, folder)) == 1, repr(registered(repo, folder)))
    h.test_result(label + " warning says uncommitted changes",
                  any("uncommitted changes" in w for w in result.warnings), repr(result.warnings))


def write_untracked(base: Path) -> Path:
    path = base / "new.txt"
    path.write_text("work")
    return path


def edit_tracked(base: Path) -> Path:
    path = base / "README"
    path.write_text("changed\n")
    return path


def test_dirty_outside_root(h: Harness, tmp: Path) -> None:
    check_outside_dirty(h, new_dir(tmp, "untracked-config"), "T47 untracked file, showUntrackedFiles=no", True,
                        write_untracked)
    check_outside_dirty(h, new_dir(tmp, "untracked"), "T48 untracked file", False, write_untracked)
    check_outside_dirty(h, new_dir(tmp, "modified"), "T49 modified tracked README", False, edit_tracked)


def test_outside_initializing_lock(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    add_worktree(repo, folder / "base")
    git(repo, "worktree", "lock", "--reason", "initializing", str(folder / "base"))
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T50 folder with an initializing lock removed", not folder.exists(), repr(result))
    h.test_result("T50 registration gone", registered(repo, folder) == [], repr(registered(repo, folder)))


def test_outside_missing_checkout(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    add_worktree(repo, folder / "base")
    shutil.rmtree(str(folder / "base"))  # the registration remains, its checkout is gone
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T51 folder removed", not folder.exists(), repr(result))
    h.test_result("T51 registration pruned", registered(repo, folder) == [], repr(registered(repo, folder)))


def test_outside_half_built_checkout(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    wt = folder / "base"
    add_worktree(repo, wt)
    git(repo, "worktree", "lock", "--reason", "initializing", str(wt))
    admin = Path(git(wt, "rev-parse", "--absolute-git-dir").strip())
    (admin / "index").unlink()  # a killed add never wrote a complete index, so git status reports changes
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T52 half-built folder with an initializing lock removed", not folder.exists(), repr(result))
    h.test_result("T52 registration pruned", registered(repo, folder) == [], repr(registered(repo, folder)))


def test_outside_git_file_removed(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    other = new_dir(tmp, "elsewhere")
    folder = new_dir(other, "flow3-doctor-a1b2c3d4").resolve()
    wt = folder / "base"
    add_worktree(repo, wt)
    (wt / ".git").unlink()  # the checkout has lost its .git, so git status cannot read it
    set_age(folder, now, 8)
    result = sweep(repo, root, now=now)
    h.test_result("T53 folder without a worktree .git removed", not folder.exists(), repr(result))
    h.test_result("T53 registration pruned", registered(repo, folder) == [], repr(registered(repo, folder)))


def test_listing_runner_unavailable(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    root = new_dir(tmp, "root")
    now = time.time()
    folder = unmarked_folder(root, "flow3-merge-no-runner", now, 8)
    real = scratch._repo_git

    def stub(marker: Any) -> Any:
        return None  # git cannot be run for the repo, so there is no listing at all

    scratch._repo_git = stub
    try:
        result = sweep(repo, root, now=now)
    finally:
        scratch._repo_git = real
    entries = [u for u in result.unmarked if Path(u.path).resolve() == folder]
    h.test_result("T54 aged unmarked folder kept", folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result("T54 reported as unmarked and not deleted", len(entries) == 1 and entries[0].deleted is False,
                  repr(result.unmarked))
    h.test_result("T54 warning says the listing failed",
                  any("could not list worktrees" in w for w in result.warnings), repr(result.warnings))


def hand_marked_folder(root: Path) -> Path:
    """A marked folder whose owner.lock nobody holds, made in this process (no owner child)."""
    folder = Path(tempfile.mkdtemp(prefix="flow3-merge-", dir=str(root))).resolve()
    (folder / scratch.LOCK_NAME).write_text(json.dumps(scratch._new_marker(None)) + "\n")
    return folder


def write_placeholder(folder: Path, body: str) -> Path:
    adir = scratch.agents_dir(folder)
    adir.mkdir(parents=True, exist_ok=True)
    path = adir / ("%s%d-%s.json" % (agents.PLACEHOLDER_PREFIX, os.getpid(), os.urandom(4).hex()))
    path.write_text(body)
    return path


def test_placeholder_unexpired(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = hand_marked_folder(root)
    before = time.time()
    path = checks._write_placeholder(scratch.agents_dir(folder), 30)
    h.test_result("T60 placeholder written", path is not None and path.is_file() and agents.is_placeholder(path))
    data = json.loads(path.read_text()) if path is not None else {}
    h.test_result("T60 placeholder fields", data.get("placeholder") is True and data.get("owner_pid") == os.getpid()
                  and data.get("timeout_secs") == 30
                  and abs(data.get("expires_at", 0) - (data.get("started_at", 0) + 30 + checks.PLACEHOLDER_GRACE_SECS))
                  < 1e-6 and before - 1 <= data.get("started_at", 0) <= time.time() + 1, repr(data))
    h.test_result("T60 no tmp file left", [p.name for p in scratch.agents_dir(folder).iterdir()] == [path.name]
                  if path is not None else False)
    result = sweep(None, root, now=time.time())
    h.test_result("T60 unexpired placeholder keeps the folder", folder.exists() and folder in resolved(result.kept),
                  repr(result))
    h.test_result("T60 no warning for a placeholder", result.warnings == [], repr(result.warnings))
    nolimit = checks._write_placeholder(scratch.agents_dir(folder), None)
    ndata = json.loads(nolimit.read_text()) if nolimit is not None else {}
    h.test_result("T60 no timeout uses the fallback", ndata.get("expires_at", 0) - ndata.get("started_at", 0)
                  == checks.PLACEHOLDER_NO_TIMEOUT_SECS + checks.PLACEHOLDER_GRACE_SECS, repr(ndata))
    unwritable = tmp / "not-a-dir"
    unwritable.write_text("")
    h.test_result("T60 a placeholder that cannot be written gives None",
                  checks._write_placeholder(unwritable / "agents", 30) is None)


def test_placeholder_expired(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = hand_marked_folder(root)
    now = time.time()
    write_placeholder(folder, json.dumps({"placeholder": True, "owner_pid": os.getpid(), "started_at": now - 200,
                                          "timeout_secs": 30, "expires_at": now - 110}))
    result = sweep(None, root, now=now)
    h.test_result("T61 expired placeholder is idle: folder removed", not folder.exists()
                  and folder in resolved(result.removed), repr(result))


def test_placeholder_unreadable(h: Harness, tmp: Path) -> None:
    root = new_dir(tmp, "root")
    folder = hand_marked_folder(root)
    path = write_placeholder(folder, "{half")
    mtime = os.lstat(str(path)).st_mtime
    result = sweep(None, root, now=mtime + 60)
    h.test_result("T62 fresh unreadable placeholder keeps the folder",
                  folder.exists() and folder in resolved(result.kept), repr(result))
    h.test_result("T62 fresh unreadable placeholder is not deleted", path.exists())
    result = sweep(None, root, now=mtime + 3600 + 60 + 1)
    h.test_result("T62 stale unreadable placeholder is ignored: folder removed", not folder.exists(), repr(result))


def test_placeholder_not_a_record(h: Harness, tmp: Path) -> None:
    adir = tmp / "agents"
    adir.mkdir()
    # Shaped like a record of a pid that does not exist: a reader that took it for one would delete it.
    path = adir / ("%s%d-abcd.json" % (agents.PLACEHOLDER_PREFIX, os.getpid()))
    path.write_text(json.dumps({"placeholder": True, "pid": 999999, "pgid": 999999, "role": "check", "label": "x",
                                "started": "", "owner_pid": os.getpid(), "expires_at": time.time() + 60}))
    h.test_result("T63 read_raw skips a placeholder", agents.read_raw(adir) == [], repr(agents.read_raw(adir)))
    h.test_result("T63 live ignores a placeholder", agents.live(adir) == [] and path.exists())
    stopped, failures = agents.stop_all(adir, grace=0.1)
    h.test_result("T63 stop_all ignores a placeholder", stopped == [] and failures == [] and path.exists(),
                  repr((stopped, failures)))


def main() -> None:
    h = Harness("Flow v3 scratch folders")
    tmp = Path(temp_dir(prefix="scratch-suite-")).resolve()
    tests = (
        test_killed_and_live_owner, test_left_alone, test_unmarked_ages, test_report, test_unremovable_unmarked,
        test_initializing_lock, test_missing_main_check, test_no_repo, test_scratch_dir_exit,
        test_orphaned_command, test_group_liveness, test_expired_leaderless, test_expired_no_boot,
        test_unverifiable_records, test_sweep_never_raises, test_record_helpers,
        test_user_worktrees_survive, test_main_checkout_survives, test_shaped_outside_root,
        test_found_through_registration, test_expired_stop_failure, test_verifier_fails_before_kill,
        test_teardown_keeps_going, test_failed_deregistration, test_being_created,
        test_non_git_repo_root, test_marked_plain_repo_root, test_setup_lock_contention, test_setup_probe_error,
        test_rmtree_vanished, test_user_worktree_in_root, test_checkout_guards, test_shaped_outside_with_extra_file,
        test_locked_worktree_outside_root, test_setup_open_denied, test_marked_with_extra_worktree,
        test_marked_merge_with_worktree, test_plain_dir_inside_other_repo, test_listing_unavailable,
        test_user_worktree_nested_in_root, test_user_worktree_is_root_folder, test_group_problem_pid_one,
        test_dirty_outside_root, test_outside_initializing_lock, test_outside_missing_checkout,
        test_outside_half_built_checkout, test_outside_git_file_removed, test_listing_runner_unavailable,
        test_placeholder_unexpired, test_placeholder_expired, test_placeholder_unreadable,
        test_placeholder_not_a_record,
    )
    for test in tests:
        try:
            test(h, new_dir(tmp, test.__name__))
        except Exception:
            h.test_result(test.__name__ + " raised", False, traceback.format_exc())
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
