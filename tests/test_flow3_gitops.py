#!/usr/bin/env python3

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, files=None):
    """A bare origin plus a clone with main pushed. Returns (clone, origin)."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    for rel, text in (files or {"README.md": "hi\n"}).items():
        p = clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    return clone, origin


def commit_push(clone, rel, text, msg, branch="main"):
    p = clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", msg], clone)
    sh(["git", "push", "-q", "origin", "HEAD:" + branch], clone)
    return sh(["git", "rev-parse", "HEAD"], clone)

from scripts.flow3 import gitops  # noqa: E402

h = Harness("Flow v3 gitops")
clone, origin = make_repo("g1", {"a.txt": "one\n", "dir/b.txt": "b\n"})

# worktree create / reuse / remove
wt = gitops.worktree_path_for(clone, 7, "thing")
h.test_result("worktree_path_for is a sibling", wt == clone.parent / "7-thing", str(wt))
gitops.create_worktree(clone, wt, "flow/7-thing", "origin/main")
h.test_result("create_worktree makes the dir", (wt / "a.txt").exists())
h.test_result("worktree is on the branch", gitops.git(["branch", "--show-current"], wt) == "flow/7-thing")
gitops.create_worktree(clone, wt, "flow/7-thing", "origin/main")
h.test_result("create_worktree is a no-op the second time", True)
gitops.remove_worktree(clone, wt)
h.test_result("remove_worktree deletes the dir", not wt.exists())
gitops.create_worktree(clone, wt, "flow/7-thing", "origin/main")
h.test_result("branch is reused after removal", (wt / "a.txt").exists())
gitops.remove_worktree(clone, wt)

# changed_files: untracked nested, rename
(clone / "new" / "deep").mkdir(parents=True)
(clone / "new" / "deep" / "x.txt").write_text("x")
sh(["git", "mv", "a.txt", "renamed.txt"], clone)
changed = gitops.changed_files(clone)
h.test_result("changed_files sees untracked nested file", "new/deep/x.txt" in changed, str(changed))
h.test_result("changed_files sees the rename (new and old)",
              "renamed.txt" in changed and "a.txt" in changed, str(changed))

# revert_paths
(clone / "dir" / "b.txt").write_text("changed\n")
gitops.revert_paths(clone, ["dir/b.txt", "new"])
h.test_result("revert_paths restores a tracked file", (clone / "dir" / "b.txt").read_text() == "b\n")
h.test_result("revert_paths deletes untracked files", not (clone / "new").exists())
sh(["git", "mv", "renamed.txt", "a.txt"], clone)

# commit_all
h.test_result("commit_all returns None when clean", gitops.commit_all(clone, "nothing") is None)
(clone / "c.txt").write_text("c")
(clone / "d.txt").write_text("d")
sha = gitops.commit_all(clone, "only c", paths=["c.txt"])
h.test_result("commit_all with paths commits only those",
              sha == gitops.head_sha(clone) and gitops.changed_files(clone) == ["d.txt"])
sha2 = gitops.commit_all(clone, "rest")
h.test_result("commit_all stages everything", sha2 is not None and gitops.changed_files(clone) == [])
h.test_result("tree_id is a tree", len(gitops.tree_id(clone)) == 40)

# commit_all supplies an identity when the repo has none
bare_id = TMP / "noid"
sh(["git", "init", "-q", "-b", "main", str(bare_id)], TMP)
(bare_id / "f").write_text("f")
env_home = TMP / "emptyhome"
env_home.mkdir()
os.environ["HOME"] = str(env_home)
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["XDG_CONFIG_HOME"] = str(env_home)
try:
    h.test_result("commit_all works without identity", gitops.commit_all(bare_id, "m") is not None)
except gitops.GitError as exc:
    h.test_result("commit_all works without identity", False, str(exc))

# is_behind / merge_in clean
other, _ = make_repo("g2", {"f.txt": "1\n"})
sh(["git", "checkout", "-q", "-b", "feat"], other)
commit_push(other, "feat.txt", "feat\n", "feat work", branch="feat")
h.test_result("not behind at first", not gitops.is_behind(other, "origin/main"))
sh(["git", "checkout", "-q", "main"], other)
commit_push(other, "main2.txt", "m\n", "main moves")
sh(["git", "checkout", "-q", "feat"], other)
sh(["git", "fetch", "-q", "origin"], other)
h.test_result("is_behind after base moved", gitops.is_behind(other, "origin/main"))
clean, files = gitops.merge_in(other, "origin/main")
h.test_result("merge_in clean", clean and files == [] and not gitops.is_behind(other, "origin/main"))

# merge_in conflict then abort
sh(["git", "checkout", "-q", "main"], other)
commit_push(other, "f.txt", "main side\n", "main edits f")
sh(["git", "checkout", "-q", "-b", "side", "HEAD~1"], other)
(other / "f.txt").write_text("side edit\n")
gitops.commit_all(other, "side edits f")
sh(["git", "fetch", "-q", "origin"], other)
clean, files = gitops.merge_in(other, "origin/main")
h.test_result("merge_in reports conflict", (not clean) and files == ["f.txt"], str((clean, files)))
gitops.abort_merge(other)
h.test_result("abort_merge restores a clean tree", gitops.changed_files(other) == [])

# merge_in: a conflict git settles from a remembered resolution is a clean merge (#984)
rr, _ = make_repo("g-rerere", {"f.txt": "1\n"})
sh(["git", "config", "rerere.enabled", "true"], rr)
sh(["git", "config", "rerere.autoupdate", "true"], rr)
commit_push(rr, "f.txt", "main side\n", "main edits f")
sh(["git", "checkout", "-q", "-b", "side", "HEAD~1"], rr)
(rr / "f.txt").write_text("side edit\n")
gitops.commit_all(rr, "side edits f")
clean, files = gitops.merge_in(rr, "origin/main")
h.test_result("rerere: the first meeting is a conflict", (not clean) and files == ["f.txt"], str((clean, files)))
(rr / "f.txt").write_text("both sides\n")
sh(["git", "add", "f.txt"], rr)
sh(["git", "commit", "-q", "--no-edit"], rr)  # records the resolution
sh(["git", "reset", "-q", "--hard", "HEAD~1"], rr)
clean, files = gitops.merge_in(rr, "origin/main")
h.test_result("rerere: the replayed resolution is a clean, committed merge",
              clean and files == [] and (rr / "f.txt").read_text() == "both sides\n"
              and gitops.changed_files(rr) == [] and not gitops.is_behind(rr, "origin/main")
              and gitops._git_rc(["rev-parse", "-q", "--verify", "MERGE_HEAD"], rr)[0] != 0,
              str((clean, files)))
# a remembered resolution that still holds a marker is not replayed as success
sh(["git", "reset", "-q", "--hard", "HEAD~1"], rr)
h.test_result("no merge in progress is not a replayed resolution", not gitops._replayed_resolution(rr))
subprocess.run(["git", "merge", "--no-edit", "origin/main"], cwd=str(rr), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
(rr / "f.txt").write_text("<<<<<<< HEAD\nside edit\n=======\nmain side\n>>>>>>> origin/main\n")
sh(["git", "add", "f.txt"], rr)
h.test_result("a staged conflict marker is not a replayed resolution", not gitops._replayed_resolution(rr))
gitops.abort_merge(rr)

# diff helpers
h.test_result("diff_names lists the branch's change", gitops.diff_names(other, "origin/main") == ["f.txt"])
h.test_result("diff has the edit", "side edit" in gitops.diff(other, "origin/main"))

# push never forces, and a diverged push is refused
sh(["git", "checkout", "-q", "feat"], other)
(other / "p.txt").write_text("p")
gitops.commit_all(other, "p")
gitops.push(other, "feat")
h.test_result("push works", gitops.git(["rev-parse", "refs/heads/feat"], TMP / "g2-origin.git") == gitops.head_sha(other))
sh(["git", "reset", "-q", "--hard", "HEAD~1"], other)
(other / "q.txt").write_text("q")
gitops.commit_all(other, "q")
try:
    gitops.push(other, "feat")
    refused = False
except gitops.GitError:
    refused = True
h.test_result("diverged push is refused (no force)", refused)
seen = []
real_git = gitops.git
gitops.git = lambda args, cwd, check=True: seen.append(list(args)) or ""
try:
    gitops.push(other, "feat")
finally:
    gitops.git = real_git
h.test_result("push is a plain refspec push",
              seen == [["push", "origin", "feat:feat"]]
              and not any(a.startswith("--force") or a.startswith("+") for a in seen[0]), str(seen))

# GitError carries stderr
try:
    gitops.git(["rev-parse", "--verify", "nope"], other)
    msg = ""
except gitops.GitError as exc:
    msg = str(exc)
h.test_result("GitError raised on failure", "nope" in msg or "fatal" in msg or "exit" in msg, msg)
h.test_result("check=False returns output", gitops.git(["rev-parse", "--verify", "nope"], other, check=False) is not None)

# match_any
TABLE = [
    ("docs/a/b.md", ["docs/"], True), ("docs/a/b.md", ["docs"], True), ("docs", ["docs"], True),
    ("docsx/a", ["docs"], False), ("a.lock", ["a.lock"], True), ("src/a/b.py", ["src/**/*.py"], True),
    ("src/a.py", ["**/*.py"], True), ("src/a.txt", ["*.py"], False), ("x", [], False),
    ("db/migrations/001.sql", ["db/migrations/**"], True), ("other", ["db/", "x"], False),
]
for path, pats, want in TABLE:
    h.test_result("match_any %r %r" % (path, pats), gitops.match_any(path, pats) == want)

# -- #716: worktree fingerprint without object-store writes (spec-blind round 2) ---------------------
_fp_clone716, _ = make_repo("fp716", {"a.txt": "one\n"})
_fp0716 = gitops.worktree_fingerprint(_fp_clone716)
h.test_result("716-4 the fingerprint is the same twice on an unchanged worktree",
              gitops.worktree_fingerprint(_fp_clone716) == _fp0716)
(_fp_clone716 / "a.txt").write_text("two\n")
_fp1716 = gitops.worktree_fingerprint(_fp_clone716)
h.test_result("716-4 the fingerprint changes after an uncommitted edit to a tracked file", _fp1716 != _fp0716)
(_fp_clone716 / "new.txt").write_text("new\n")
_fp2716 = gitops.worktree_fingerprint(_fp_clone716)
h.test_result("716-4 the fingerprint changes after a new untracked file", _fp2716 != _fp1716)
sh(["git", "add", "-A"], _fp_clone716)
sh(["git", "commit", "-q", "-m", "next"], _fp_clone716)
_fp3716 = gitops.worktree_fingerprint(_fp_clone716)
h.test_result("716-4 the fingerprint changes after a commit", _fp3716 != _fp2716)


def _object_count716(clone):
    return sum(1 for p in (clone / ".git" / "objects").rglob("*") if p.is_file())


(_fp_clone716 / "loose.txt").write_text("untracked\n")
_before716 = _object_count716(_fp_clone716)
gitops.worktree_fingerprint(_fp_clone716)
_after716 = _object_count716(_fp_clone716)
h.test_result("716-5 worktree_fingerprint writes no objects with an untracked file present",
              _after716 == _before716, "before=%d after=%d" % (_before716, _after716))


# -- in_progress: REBASE_HEAD alone is not a rebase; git's rebase directories are ---------------
# A leftover REBASE_HEAD with no rebase directory: git can leave it after a finished rebase.
ip_stale, _ = make_repo("ip-stale-rebase-head")
stale_git_dir = Path(sh(["git", "rev-parse", "--absolute-git-dir"], ip_stale))
(stale_git_dir / "REBASE_HEAD").write_text(sh(["git", "rev-parse", "HEAD"], ip_stale) + "\n")
h.test_result("in_progress: a leftover REBASE_HEAD with no rebase directory is not a rebase",
              gitops.in_progress(ip_stale, "main") == "", repr(gitops.in_progress(ip_stale, "main")))

# A live conflicted rebase still reports a rebase.
ip_live, _ = make_repo("ip-live-rebase", {"f.txt": "base\n"})
commit_push(ip_live, "f.txt", "main side\n", "main change", branch="main")
sh(["git", "checkout", "-q", "-b", "topic", "HEAD~1"], ip_live)
commit_push(ip_live, "f.txt", "topic side\n", "topic change", branch="topic")
rebase = subprocess.run(["git", "rebase", "main"], cwd=str(ip_live), stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
h.test_result("in_progress: a live conflicted rebase reports a rebase in progress",
              rebase.returncode != 0 and gitops.in_progress(ip_live, "topic") == "a rebase is in progress",
              repr(gitops.in_progress(ip_live, "topic")))
subprocess.run(["git", "rebase", "--abort"], cwd=str(ip_live), stdin=subprocess.DEVNULL,
               stdout=subprocess.PIPE, stderr=subprocess.PIPE)

# A clean worktree on the expected branch reports nothing; a detached HEAD and a wrong branch are named.
ip_clean, _ = make_repo("ip-clean")
h.test_result("in_progress: a clean worktree on the expected branch reports nothing",
              gitops.in_progress(ip_clean, "main") == "")
ip_det, _ = make_repo("ip-detached")
sh(["git", "checkout", "-q", "--detach"], ip_det)
h.test_result("in_progress: a detached HEAD is named", gitops.in_progress(ip_det, "main") == "HEAD is detached")
ip_wrong, _ = make_repo("ip-wrong-branch")
sh(["git", "checkout", "-q", "-b", "other"], ip_wrong)
h.test_result("in_progress: HEAD on another branch is named",
              gitops.in_progress(ip_wrong, "main") == "HEAD is on other, not on main")

# git cannot run at all (the worktree directory does not exist, so the subprocess raises OSError): a
# non-strict check cannot say, so it returns "" and does not report a detached HEAD.
ip_missing_cwd = Path(ip_clean).parent / "no-such-worktree-820"
h.test_result("in_progress: non-strict with git unable to run returns '' (not a detached HEAD)",
              gitops.in_progress(ip_missing_cwd, "main") == "", repr(gitops.in_progress(ip_missing_cwd, "main")))

# own_change: the branch's own change, never what a merge from the base brought in (#779).
def own_repo(name):
    """A ticket branch with one commit of its own (t.txt), reviewed at `first`."""
    repo, _ = make_repo(name, {"t.txt": "one\n", "shared.txt": "a\nb\nc\n", "other.txt": "x\n"})
    sh(["git", "checkout", "-q", "-b", "ticket"], repo)
    first = commit_local(repo, "t.txt", "one\nticket\n", "ticket work")
    return repo, first


def commit_local(repo, rel, text, msg):
    (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", msg], repo)
    return sh(["git", "rev-parse", "HEAD"], repo)


def main_moves(repo, rel, text):
    """Another ticket lands on main and is pushed; the ticket branch is checked out again."""
    sh(["git", "checkout", "-q", "main"], repo)
    commit_push(repo, rel, text, "someone else's work")
    sh(["git", "checkout", "-q", "ticket"], repo)


oc, oc_first = own_repo("own-plain")
d, names = gitops.own_change(oc, "origin/main")
h.test_result("own_change: with no merge, round 0 is the branch's diff against the merge base",
              names == ["t.txt"] and "+ticket" in d, repr(names))
commit_local(oc, "t.txt", "one\nticket\nfix\n", "fix")
d, names = gitops.own_change(oc, "origin/main", oc_first)
h.test_result("own_change: with no merge, a later round is the plain diff since the reviewed head",
              names == ["t.txt"] and "+fix" in d and "+ticket" not in d, d)

om, om_first = own_repo("own-merged")
main_moves(om, "other.txt", "x\nfrom main\n")
sh(["git", "merge", "-q", "--no-edit", "origin/main"], om)
d, names = gitops.own_change(om, "origin/main")
h.test_result("own_change: round 0 after a merge from main leaves main's files out",
              names == ["t.txt"] and "from main" not in d, repr(names))
d, names = gitops.own_change(om, "origin/main", om_first)
h.test_result("own_change: a later round with only a merge from main since the last one is empty",
              names == [] and d == "", repr((names, d)))
commit_local(om, "t.txt", "one\nticket\nfix\n", "fix after merge")
d, names = gitops.own_change(om, "origin/main", om_first)
h.test_result("own_change: a later round after a merge from main shows only the ticket's new work",
              names == ["t.txt"] and "+fix" in d and "from main" not in d, d)
old_d = gitops.diff(om, om_first)
h.test_result("own_change: the plain three-dot diff this replaces does include main's work",
              "from main" in old_d)
# main moved again but was not merged: origin's newer tip changes nothing.
main_moves(om, "other.txt", "x\nfrom main\nagain\n")
h.test_result("own_change: a newer unmerged main changes nothing",
              gitops.own_change(om, "origin/main", om_first) == (d, names))

# Main and the ticket edit the same file at different lines: main's line is not the ticket's change.
os_, os_first = own_repo("own-same-file")
commit_local(os_, "shared.txt", "a\nb\nc\nticket line\n", "ticket edits shared")
os_second = sh(["git", "rev-parse", "HEAD"], os_)
main_moves(os_, "shared.txt", "main line\na\nb\nc\n")
sh(["git", "merge", "-q", "--no-edit", "origin/main"], os_)
commit_local(os_, "shared.txt", "main line\na\nb\nc\nticket line\nfix line\n", "fix")
d, names = gitops.own_change(os_, "origin/main", os_second)
h.test_result("own_change: in a file both sides edited, only the ticket's new lines show",
              names == ["shared.txt"] and "+fix line" in d and "+main line" not in d, d)

# The in-memory merge conflicts: fall back to the ticket's own files only.
ocf, ocf_first = own_repo("own-conflict")
main_moves(ocf, "t.txt", "one\nmain says\n")
main_moves(ocf, "other.txt", "x\nmain other\n")
merged = subprocess.run(["git", "merge", "--no-edit", "origin/main"], cwd=str(ocf), stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
commit_local(ocf, "t.txt", "one\nmain says\nticket\n", "resolve")
d, names = gitops.own_change(ocf, "origin/main", ocf_first)
h.test_result("own_change: when the in-memory merge conflicts, only the ticket's own files are shown",
              merged.returncode != 0 and names == ["t.txt"] and "main other" not in d, repr((merged.returncode, names)))

# #915 (8): a non-ASCII file name read from `diff --name-only` matches the raw name `changed_files` (-z) reports
# and a plan writes, instead of coming back C-quoted ("caf\303\251.py").
from scripts.flow3 import heal  # noqa: E402

repo, _ = make_repo("quoted-names")
since = gitops.head_sha(repo)
(repo / "café.py").write_text("x = 1\n")
h.test_result("#915: changed_files reports the raw non-ASCII name", gitops.changed_files(repo) == ["café.py"],
              str(gitops.changed_files(repo)))
sh(["git", "add", "-A"], repo)
sh(["git", "commit", "-q", "-m", "add"], repo)
h.test_result("#915: diff_names reports the raw non-ASCII name, not a quoted one",
              gitops.diff_names(repo, since) == ["café.py"], str(gitops.diff_names(repo, since)))
present, missing, _concrete = heal.allowed_status(repo, ["café.py"], since)
h.test_result("#915: a unit that wrote its non-ASCII file counts it as present",
              present == ["café.py"] and missing == [], str((present, missing)))

for path, pattern, want in [
    ("test/a-flow.test.ts", "test/**/*flow*.test.ts", True),
    ("test/x/y/a-flow.test.ts", "test/**/*flow*.test.ts", True),
    (".env", "**/.env", True),
    ("a/b/.env", "**/.env", True),
    ("a/b/c", "a/**/b/**/c", True),
    ("a/x/b/c", "a/**/b/**/c", True),
    ("other/a-flow.test.ts", "test/**/*flow*.test.ts", False),
    ("x.env", "**/.env", False),
    ("ab", "a**/b", False),
]:
    h.test_result("#1497: %s against %s" % (path, pattern), gitops.match_any(path, [pattern]) is want)
h.test_result("#1497: a **/ protection covers a top-level file, in any case",
              gitops.match_protected(".ENV", ["**/.env"]))

h.summarize_and_exit()
