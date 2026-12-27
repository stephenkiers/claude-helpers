#!/usr/bin/env python3
"""
The Spotlight marker (.metadata_never_index) in every worktrees/ folder: the helper, install.sh and the
/setup-repo doc. File-system facts only; nothing here calls a Spotlight tool.

Run with: python3 tests/test_workflow_spotlight.py
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

from _test_harness import REPO_ROOT, Harness
from _tempdirs import temp_dir

sys.path.insert(0, str(REPO_ROOT))

import run_all  # noqa: E402
from scripts.workflow import spotlight  # noqa: E402

MARKER = ".metadata_never_index"

h = Harness("SPOTLIGHT MARKER TEST SUITE")


def new_dir():
    return Path(temp_dir(prefix="spotlight-")).resolve()


def env_for(root, home=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FLOW3_", "GIT_", "XDG_"))}
    env["HOME"] = str(home or new_dir())
    env["CLAUDE_REPOS_ROOT"] = str(root)
    return env


def helper(root, *args):
    return subprocess.run([sys.executable, "-m", "scripts.workflow.spotlight", *args], cwd=REPO_ROOT,
                          env=env_for(root), capture_output=True, text=True, timeout=60)


def install(env, *args):
    return subprocess.run(["bash", str(REPO_ROOT / "install.sh"), *args], env=env, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL, timeout=120)


def show(result):
    return f"rc={result.returncode} out={result.stdout[-600:]!r} err={result.stderr[-600:]!r}"


def stamp(path):
    st = path.stat()
    return st.st_ino, st.st_mtime_ns


def resolved_root(prefs=None, repos_root=None):
    """(resolve_repos_root(), HOME) with the given preferences.yaml text and CLAUDE_REPOS_ROOT."""
    home = new_dir()
    if prefs is not None:
        (home / ".claude").mkdir()
        (home / ".claude" / "preferences.yaml").write_text(prefs)
    env = {"HOME": str(home)}
    if repos_root is not None:
        env["CLAUDE_REPOS_ROOT"] = repos_root
    with mock.patch.dict(os.environ, env):
        if repos_root is None:
            os.environ.pop("CLAUDE_REPOS_ROOT", None)
        return spotlight.resolve_repos_root(), home


def sample_root():
    """a and b are canonical, c has no worktrees/, d and e involve symlinks, f is a single-tree checkout."""
    base = new_dir()
    root, outside = base / "root", base / "outside"
    (root / "a" / "worktrees").mkdir(parents=True)
    (root / "b" / "worktrees" / "main").mkdir(parents=True)
    (root / "c").mkdir()
    (outside / "d" / "worktrees").mkdir(parents=True)
    (root / "d").symlink_to(outside / "d")
    (outside / "e-target").mkdir()
    (root / "e").mkdir()
    (root / "e" / "worktrees").symlink_to(outside / "e-target")
    (root / "f" / ".git").mkdir(parents=True)
    (root / "f" / "worktrees").mkdir()
    return root, outside


def test_root_resolution():
    h.test_result("the marker is named .metadata_never_index", spotlight.MARKER_NAME == MARKER)

    got, _ = resolved_root("repos_root: /other\n", "/x/y")
    h.test_result("CLAUDE_REPOS_ROOT wins over preferences.yaml", got == Path("/x/y"), str(got))
    real = ("# my preferences\n# repos_root: /commented\nrepos_root: \"~/Code\"  # mine\nother: 1\nrepos_root: /second\n")
    got, home = resolved_root(real)
    h.test_result("the first live repos_root: wins; its comment and quotes drop and ~ expands",
                  got == home / "Code", str(got))
    for label, prefs in (("no preferences file", None), ("no repos_root: line", "# repos_root: /x\nother: 1\n")):
        got, home = resolved_root(prefs)
        h.test_result(f"{label}: the root is ~/Repositories", got == home / "Repositories", str(got))


def test_root_subcommand_and_diagnostics():
    root = new_dir()
    result = helper(root, "root")
    h.test_result("root prints the resolved repos root and exits 0",
                  result.returncode == 0 and result.stdout == f"{root}\n", show(result))

    absent = root / "absent"
    for command in ("ensure", "check"):
        result = helper(absent, command)
        h.test_result(f"{command} on a missing root says so on stderr and still exits 0",
                      result.returncode == 0 and "does not exist" in result.stderr, show(result))
    result = helper(root, "check")
    h.test_result("check names what it examined on stderr, nothing extra on stdout",
                  "checked 0 worktrees/ folder(s)" in result.stderr and result.stdout == "", show(result))

    home = new_dir()
    (home / ".claude").mkdir()
    (home / ".claude" / "preferences.yaml").write_bytes(b"repos_root: \xff\xfe\n")
    with mock.patch.dict(os.environ, {"HOME": str(home)}), mock.patch("sys.stderr") as err:
        os.environ.pop("CLAUDE_REPOS_ROOT", None)
        got = spotlight.resolve_repos_root()
    warned = "".join(call.args[0] for call in err.write.call_args_list)
    h.test_result("an undecodable preferences.yaml is named on stderr and the default root is used",
                  got == home / "Repositories" and "preferences.yaml" in warned, f"{got} {warned!r}")


def test_symlink_is_never_statted_through():
    base = new_dir()
    (base / "real").mkdir()
    (base / "link").symlink_to(base / "real")
    real_isdir = os.path.isdir

    def isdir(path):
        if Path(path) == base / "link":
            raise AssertionError("stat-ed through the symlink")
        return real_isdir(path)

    with mock.patch("os.path.isdir", isdir):
        verdicts = (spotlight._is_real_dir(base / "link"), spotlight._is_real_dir(base / "real"))
        listed = spotlight.worktree_parents(base)
    h.test_result("_is_real_dir tests the link first and never stats through it",
                  verdicts == (False, True) and listed == [], str(verdicts))


def test_backfill_and_check():
    root, outside = sample_root()
    marked = [root / name / "worktrees" for name in "abf"]
    missing = "".join(f"missing-marker: {parent}\n" for parent in marked)

    before = helper(root, "check")
    h.test_result("check lists each unmarked folder, sorted, and exits 1",
                  before.returncode == 1 and before.stdout == missing, show(before))
    h.test_result("check writes nothing", not list(root.parent.rglob(MARKER)))

    first = helper(root, "ensure")
    wrote = [line for line in first.stdout.splitlines() if line.startswith("Wrote ")]
    h.test_result("ensure exits 0 with one Wrote line per new marker",
                  first.returncode == 0 and len(wrote) == 3, show(first))
    h.test_result("a, b and f hold an empty marker, and nothing else does",
                  sorted(root.parent.rglob(MARKER)) == [parent / MARKER for parent in marked]
                  and all((parent / MARKER).stat().st_size == 0 for parent in marked))
    h.test_result("nothing is written through a symlink, and no worktrees/ is created",
                  not (outside / "d" / "worktrees" / MARKER).exists()
                  and not (outside / "e-target" / MARKER).exists()
                  and not (root / "c" / "worktrees").exists())

    stamps = [stamp(parent / MARKER) for parent in marked]
    second = helper(root, "ensure")
    h.test_result("a second ensure is silent and leaves every marker as it was",
                  second.returncode == 0 and "Wrote " not in second.stdout
                  and [stamp(parent / MARKER) for parent in marked] == stamps, show(second))
    after = helper(root, "check")
    h.test_result("check after ensure is clean", after.returncode == 0 and after.stdout == "", show(after))


def test_existing_marker_and_missing_root():
    root = new_dir()
    marker = root / "a" / "worktrees" / MARKER
    marker.parent.mkdir(parents=True)
    marker.write_text("hand-made\n")
    before = stamp(marker)
    result = helper(root, "ensure")
    h.test_result("a hand-made marker is success and is not touched",
                  result.returncode == 0 and marker.read_text() == "hand-made\n" and stamp(marker) == before,
                  show(result))

    absent = root / "absent"
    for command in ("ensure", "check"):
        result = helper(absent, command)
        h.test_result(f"{command} on a missing root exits 0, prints nothing and creates nothing",
                      result.returncode == 0 and result.stdout == "" and not absent.exists(), show(result))


def test_write_failure():
    if os.geteuid() == 0:
        print("SKIP: running as root, mode bits do not block writes")
        return
    root = new_dir()
    blocked, free = root / "a" / "worktrees", root / "b" / "worktrees"
    blocked.mkdir(parents=True)
    free.mkdir(parents=True)
    home = new_dir()
    blocked.chmod(0o555)
    try:
        result = helper(root, "ensure")
        free_marked = (free / MARKER).exists()
        installed = install(env_for(root, home), "--from-worktree", "--skip-profile")
    finally:
        blocked.chmod(0o755)
    h.test_result("a failed write is named on stderr, exits 1, and the rest is still written",
                  result.returncode == 1 and free_marked
                  and f"error: could not write {blocked / MARKER}" in result.stderr, show(result))
    h.test_result("install.sh still links everything, then reports the failed marker step and exits 1",
                  installed.returncode == 1 and "Spotlight marker step failed" in installed.stderr
                  and (home / ".claude" / "commands" / "setup-local.md").is_symlink()
                  and "Claude helpers installed!" in installed.stdout, show(installed))


def test_ensure_parent():
    parent = new_dir()
    result = helper(parent, "ensure", "--parent", str(parent))
    h.test_result("ensure --parent marks that folder",
                  result.returncode == 0 and (parent / MARKER).is_file(), show(result))
    scripts_link = new_dir() / "spotlight.py"
    scripts_link.symlink_to(REPO_ROOT / "scripts" / "workflow" / "spotlight.py")
    plain_parent = new_dir()
    plain = subprocess.run([sys.executable, str(scripts_link), "ensure", "--parent", str(plain_parent)],
                           env=env_for(plain_parent), capture_output=True, text=True, timeout=60)
    h.test_result("the helper also runs as a plain file through a symlink",
                  plain.returncode == 0 and (plain_parent / MARKER).is_file(), show(plain))
    absent = parent / "absent"
    result = helper(parent, "ensure", "--parent", str(absent))
    h.test_result("ensure --parent on a missing folder exits 1 and does not create it",
                  result.returncode == 1 and "is not a directory" in result.stderr and not absent.exists(),
                  show(result))


def test_install():
    root = new_dir()
    parent = root / "a" / "worktrees"
    parent.mkdir(parents=True)
    marker = parent / MARKER
    env = env_for(root)

    first = install(env, "--from-worktree", "--skip-profile")
    h.test_result("install.sh backfills the marker", first.returncode == 0 and marker.is_file(), show(first))
    before = stamp(marker)
    second = install(env, "--from-worktree", "--skip-profile")
    h.test_result("a second install leaves the marker as it was",
                  second.returncode == 0 and stamp(marker) == before, show(second))

    clean = install(env, "--check")
    h.test_result("--check lists no missing marker once the marker is there",
                  "missing-marker:" not in clean.stdout, show(clean))
    if shutil.which("jq"):
        h.test_result("--check exits 0 once the marker is there", clean.returncode == 0, show(clean))
    else:
        print("SKIP: jq is not installed, so --check may exit 1 for an unrelated reason")
    marker.unlink()
    drift = install(env, "--check")
    h.test_result("--check reports a missing marker, exits 1 and writes nothing",
                  drift.returncode == 1 and f"missing-marker: {parent}" in drift.stdout.splitlines()
                  and not marker.exists(), show(drift))


def test_runner_drops_the_ambient_repos_root():
    with mock.patch.dict(os.environ, {"CLAUDE_REPOS_ROOT": "/x"}):
        env = run_all.suite_env(new_dir())
    h.test_result("suite_env drops an ambient CLAUDE_REPOS_ROOT",
                  "CLAUDE_REPOS_ROOT" not in env)


def test_setup_repo_doc():
    text = (REPO_ROOT / "commands" / "setup-repo.md").read_text()
    step2_start, step2_end = text.find("2. **Compute the destination**"), text.find("3. **Detect the default branch")
    h.test_result("setup-repo step 2 is found", 0 <= step2_start < step2_end, str((step2_start, step2_end)))
    step2 = text[step2_start:step2_end]
    order = [step2.find(part) for part in (
        '[ -f "$HOME/.claude/scripts/workflow/spotlight.py" ]',
        "/setup-local",
        'spotlight.py" root',
    )]
    h.test_result("setup-repo step 2: helper guard, then the helper's root, not a shell copy of the rule",
                  -1 not in order and order == sorted(order) and "grep -m1 '^repos_root:'" not in step2,
                  str(order))
    h.test_result("setup-repo step 2 does not count the marker as an existing setup",
                  "counts as empty" in step2 and MARKER in step2)

    match = re.search(r"^4\. \*\*Clone into the layout.*?```bash\n(.*?)```", text, re.M | re.S)
    block = match.group(1) if match else ""
    order = [block.find(part) for part in (
        'mkdir -p "${REPO_DIR}/worktrees"',
        'spotlight.py" ensure --parent "${REPO_DIR}/worktrees"',
        "git clone --",
    )]
    h.test_result("setup-repo step 4: mkdir, marker, then clone",
                  -1 not in order and order == sorted(order), str(order))


def main():
    test_root_resolution()
    test_root_subcommand_and_diagnostics()
    test_symlink_is_never_statted_through()
    test_backfill_and_check()
    test_existing_marker_and_missing_root()
    test_write_failure()
    test_ensure_parent()
    test_install()
    test_runner_drops_the_ambient_repos_root()
    test_setup_repo_doc()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
