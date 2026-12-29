#!/usr/bin/env python3
"""Flow v3 gitops: rebase, squash, lease push and own_change after a rewrite."""

import _test_harness  # noqa: F401  (isolates direct runs)
import itertools
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-rebase-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["GIT_EDITOR"] = "false"  # no rebase step may need an editor

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import gitops  # noqa: E402

h = Harness("Flow v3 gitops rebase")
check = h.test_result
numbers = itertools.count()
MARKERS = "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> other\n"


def git(repo, *args):
    return subprocess.run(["git"] + list(args), cwd=str(repo), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def identify(repo):
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.invalid")


def commit(repo, msg, files):
    """Write files (None deletes one), commit everything, return the sha."""
    for rel, text in files.items():
        if text is None:
            (repo / rel).unlink()
        else:
            (repo / rel).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return head(repo)


def ticket(files=None, branch="ticket"):
    """A clone of a bare origin with `files` on main, and `branch` checked out."""
    repo = TMP / ("r%d" % next(numbers))
    git(TMP, "init", "--bare", "-q", "-b", "main", str(repo) + "-origin.git")
    git(TMP, "clone", "-q", str(repo) + "-origin.git", str(repo))
    identify(repo)
    commit(repo, "init", files or {"f.txt": "base\n", "g.txt": "base\n"})
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", branch)
    return repo


def land(repo, files):
    """Commit on main, push it, and go back to the branch."""
    git(repo, "checkout", "-q", "main")
    commit(repo, "main moves", files)
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-")


def head(repo):
    return git(repo, "rev-parse", "HEAD")


def subjects(repo):
    return git(repo, "log", "--format=%s", "origin/main..HEAD").splitlines()


def resolve(repo, rel, text):
    (repo / rel).write_text(text)
    git(repo, "add", rel)


def raised(fn, *args):
    try:
        fn(*args)
    except gitops.GitError as exc:
        return exc
    return None


def untouched(repo, sha):
    return head(repo) == sha and gitops.in_progress(repo, "ticket") == ""


def conflicted():
    """Two ticket commits that each conflict with main."""
    repo = ticket()
    commit(repo, "one", {"f.txt": "ticket f\n"})
    commit(repo, "two", {"g.txt": "ticket g\n"})
    land(repo, {"f.txt": "main f\n", "g.txt": "main g\n"})
    return repo


def clean_and_abort():
    repo = ticket()
    commit(repo, "work", {"t.txt": "ticket\n"})
    land(repo, {"m.txt": "main\n"})
    got = gitops.rebase_onto(repo, "origin/main")
    check("T1/T12 clean rebase", got == (True, []) and (repo / "t.txt").read_text() == "ticket\n"
          and git(repo, "merge-base", "HEAD", "origin/main") == git(repo, "rev-parse", "origin/main")
          and gitops.in_progress(repo, "ticket") == "" and git(repo, "status", "--porcelain") == "", str(got))
    check("T3 continue and abort need a rebase", raised(gitops.rebase_continue, repo) is not None
          and raised(gitops.rebase_abort, repo) is not None)

    repo = conflicted()
    old = head(repo)
    got = gitops.rebase_onto(repo, "origin/main")
    check("T2 conflict is left in progress", got == (False, ["f.txt"])
          and gitops.in_progress(repo) == "a rebase is in progress", str(got))
    gitops.rebase_abort(repo)
    check("T2 abort restores", untouched(repo, old) and (repo / "f.txt").read_text() == "ticket f\n"
          and git(repo, "branch", "--show-current") == "ticket")


def continuing():
    repo = conflicted()
    gitops.rebase_onto(repo, "origin/main")
    check("T3 unmerged paths", gitops.rebase_continue(repo) == (False, ["f.txt"]))
    resolve(repo, "f.txt", MARKERS)
    check("T3 staged marker", raised(gitops.rebase_continue, repo) is not None
          and gitops.in_progress(repo) == "a rebase is in progress")
    resolve(repo, "f.txt", "resolved f\n")
    check("T3 next commit conflicts", gitops.rebase_continue(repo) == (False, ["g.txt"]))
    resolve(repo, "g.txt", "resolved g\n")
    got = gitops.rebase_continue(repo)
    check("T3/T12 finished", got == (True, []) and gitops.in_progress(repo, "ticket") == ""
          and (repo / "f.txt").read_text() == "resolved f\n"
          and (repo / "g.txt").read_text() == "resolved g\n", str(got))

    repo = conflicted()
    gitops.rebase_onto(repo, "origin/main")
    resolve(repo, "f.txt", "main f\n")
    gitops.rebase_continue(repo)
    resolve(repo, "g.txt", "resolved g\n")
    got = gitops.rebase_continue(repo)
    check("T4 emptied commit is dropped", got == (True, []) and subjects(repo) == ["two"], str(subjects(repo)))

    repo = conflicted()
    old = head(repo)
    gitops.rebase_onto(repo, "origin/main")
    resolve(repo, "f.txt", "staged\n")
    check("T14 refuses during a rebase", raised(gitops.rebase_onto, repo, "origin/main") is not None
          and gitops.in_progress(repo) == "a rebase is in progress" and git(repo, "show", ":f.txt") == "staged")
    gitops.rebase_abort(repo)

    git(repo, "config", "rerere.enabled", "true")
    git(repo, "config", "rerere.autoupdate", "true")
    env = dict(os.environ, GIT_EDITOR="true")
    for args, rel in ((["origin/main"], "f.txt"), (["--continue"], "g.txt"), (["--continue"], None)):
        subprocess.run(["git", "rebase"] + args, cwd=str(repo), env=env, capture_output=True)
        if rel:
            resolve(repo, rel, "recorded %s\n" % rel)
    git(repo, "reset", "-q", "--hard", old)
    got = gitops.rebase_onto(repo, "origin/main")
    check("T5 rerere replays", got == (True, []) and (repo / "f.txt").read_text() == "recorded f.txt\n"
          and (repo / "g.txt").read_text() == "recorded g.txt\n" and gitops.in_progress(repo, "ticket") == ""
          and git(repo, "status", "--porcelain") == "", str(got))


def upstream_and_config():
    for extra in (True, False):
        repo = ticket()
        commit(repo, "dup", {"t.txt": "same\n"})
        if extra:
            commit(repo, "kept", {"k.txt": "k\n"})
        land(repo, {"t.txt": "same\n", "m.txt": "more\n"})
        got = gitops.rebase_onto(repo, "origin/main")
        count = git(repo, "rev-list", "--count", "origin/main..HEAD")
        check("T6/T7 upstream commit dropped, extra=%s" % extra, got == (True, []) and count == str(int(extra))
              and (extra or head(repo) == git(repo, "rev-parse", "origin/main")), str((got, count)))

    repo = ticket()
    git(repo, "checkout", "-q", "-b", "parent")
    commit(repo, "p1", {"f.txt": "p1\n"})
    parent = commit(repo, "p2", {"f.txt": "p2\n"})
    git(repo, "checkout", "-q", "-b", "child")
    commit(repo, "child", {"c.txt": "c\n"})
    land(repo, {"f.txt": "p2\n"})
    got = gitops.rebase_onto(repo, "origin/main")
    check("T8 control conflicts without old_base", got == (False, ["f.txt"]), str(got))
    gitops.rebase_abort(repo)
    got = gitops.rebase_onto(repo, "origin/main", old_base=parent)
    check("T8 --onto is clean", got == (True, []) and subjects(repo) == ["child"], str((got, subjects(repo))))

    repo = ticket()
    commit(repo, "one", {"a.txt": "1\n"})
    git(repo, "branch", "mid")
    mid = head(repo)
    commit(repo, "fixup! one", {"a.txt": "2\n"})
    land(repo, {"m.txt": "main\n"})
    old = head(repo)
    for base, old_base in (("origin/main", ""), ("origin/main", git(repo, "rev-parse", "origin/main")),
                           ("nope", None)):
        check("T9 bad names %r %r" % (base, old_base),
              raised(gitops.rebase_onto, repo, base, old_base) is not None and untouched(repo, old))
    for key in ("rebase.updateRefs", "rebase.autoSquash", "rebase.autoStash"):
        git(repo, "config", key, "true")
    (repo / "f.txt").write_text("dirty\n")
    check("T11 dirty tree is not stashed", raised(gitops.rebase_onto, repo, "origin/main") is not None
          and (repo / "f.txt").read_text() == "dirty\n" and git(repo, "stash", "list") == "" and head(repo) == old)
    git(repo, "checkout", "-q", "f.txt")
    gitops.rebase_onto(repo, "origin/main")
    check("T10 other branch stays", git(repo, "rev-parse", "mid") == mid)
    check("T11 fixup survives", subjects(repo) == ["fixup! one", "one"], str(subjects(repo)))

    repo = ticket()
    commit(repo, "add", {"x": "tracked\n"})
    old = commit(repo, "delete", {"x": None})
    land(repo, {"m.txt": "main\n"})
    (repo / "x").write_text("mine\n")
    check("T13 failure leaves no rebase", raised(gitops.rebase_onto, repo, "origin/main") is not None
          and untouched(repo, old) and (repo / "x").read_text() == "mine\n")


def squashing():
    repo = ticket()
    commit(repo, "work", {"t.txt": "ticket\n"})
    land(repo, {"m.txt": "main\n"})
    git(repo, "merge", "-q", "--no-commit", "--no-ff", "origin/main")
    merged = commit(repo, "merge", {"e.txt": "only in the merge\n"})
    land(repo, {"n.txt": "more\n"})
    got = gitops.rebase_onto(repo, "origin/main")
    check("T15 merge is flattened", got == (True, []) and not (repo / "e.txt").exists()
          and git(repo, "rev-list", "--merges", "--count", "origin/main..HEAD") == "0", str(got))
    git(repo, "reset", "-q", "--hard", merged)
    base = git(repo, "merge-base", "origin/main", "HEAD")
    tree = gitops.tree_id(repo)
    sha = gitops.squash_since(repo, base, "squashed")
    check("T16 squash_since makes one commit", sha == head(repo) and gitops.tree_id(repo) == tree
          and git(repo, "log", "--format=%s", base + "..HEAD") == "squashed", str(sha))
    got = gitops.rebase_onto(repo, "origin/main")
    check("T15 squashing first keeps the merge edit", got == (True, []) and (repo / "e.txt").exists()
          and git(repo, "merge-base", "HEAD", "origin/main") == git(repo, "rev-parse", "origin/main"), str(got))

    repo = ticket()
    base = head(repo)
    commit(repo, "one", {"a.txt": "1\n"})
    old = commit(repo, "two", {"a.txt": "2\n"})
    land(repo, {"m.txt": "main\n"})
    check("T17 non-ancestor", raised(gitops.squash_since, repo, "origin/main", "s") is not None
          and head(repo) == old)
    resolve(repo, "f.txt", "staged\n")
    check("T17 staged change", raised(gitops.squash_since, repo, base, "s") is not None and head(repo) == old)
    git(repo, "reset", "-q", "--hard")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    check("T17 failed hook", raised(gitops.squash_since, repo, base, "s") is not None and head(repo) == old)
    hook.write_text("#!/bin/sh\nprintf '\\377' >&2\nexit 1\n")
    hook.chmod(0o755)
    outcome = None
    try:
        gitops.squash_since(repo, base, "s")
    except BaseException as exc:  # whatever the type, HEAD must come back
        outcome = exc
    check("T31 non-UTF-8 hook output raises GitError and restores HEAD",
          isinstance(outcome, gitops.GitError) and head(repo) == old, repr(outcome))
    hook.unlink()
    old = commit(repo, "undo", {"a.txt": None})
    check("T17 cancelled out", gitops.squash_since(repo, base, "s") is None and head(repo) == old)


def latin1_hook_passes():
    repo = ticket()
    base = head(repo)
    commit(repo, "one", {"a.txt": "1\n"})
    commit(repo, "two", {"a.txt": "2\n"})
    tree = gitops.tree_id(repo)
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nprintf '\\377' >&2\nexit 0\n")
    hook.chmod(0o755)
    outcome = None
    try:
        outcome = gitops.squash_since(repo, base, "squashed")
    except BaseException as exc:
        outcome = exc
    check("r1-3 passing hook with non-UTF-8 output keeps its commit",
          outcome == head(repo) and head(repo) != base and gitops.tree_id(repo) == tree
          and git(repo, "rev-list", "--count", base + "..HEAD") == "1", repr(outcome))
    hook.unlink()


def diff3_base_marker():
    repo = conflicted()
    gitops.rebase_onto(repo, "origin/main")
    resolve(repo, "f.txt", "||||||| merged common ancestors\n=======\n")
    exc = raised(gitops.rebase_continue, repo)
    check("r1-2 leftover diff3 base marker is refused", exc is not None
          and gitops.in_progress(repo) == "a rebase is in progress", repr(exc))
    gitops.rebase_abort(repo)


def remote():
    repo = ticket()
    origin = Path(str(repo) + "-origin.git")

    def at(ref="ticket"):
        return git(origin, "rev-parse", ref)

    old = commit(repo, "work", {"t.txt": "1\n"})
    git(repo, "push", "-q", "origin", "ticket", "ticket:x/feature", "ticket:refs/x/refs/heads/feature")
    check("T18 remote_head", gitops.remote_head(repo, "ticket") == old
          and gitops.remote_head(repo, "nope") is None and gitops.remote_head(repo, "feature") is None)
    git(repo, "commit", "-q", "--amend", "-m", "rewritten")
    new = head(repo)
    for branch, sha, expected in (("ticket", "", old), ("ticket", new[:12], old), ("ticket", new, old[:12]),
                                  ("ticket", "0" * 40, old), ("ticket", new, "0" * 40), ("ticket", new, ""),
                                  ("-ticket", new, old)):
        check("T23 rejects %r %r %r" % (branch, sha, expected),
              raised(gitops.push_lease, repo, branch, sha, expected) is not None and at() == old)

    calls, real_run = [], subprocess.run

    def spy(*args, **kwargs):
        calls.append(list(args[0] if args else kwargs["args"]))
        return real_run(*args, **kwargs)

    subprocess.run = spy
    try:
        gitops.push_lease(repo, "ticket", new, old)
    finally:
        subprocess.run = real_run
    pushes = [c[c.index("push"):] for c in calls if "push" in c]
    check("T19 rewritten head is pushed", at() == new)
    check("T21 exact push command", pushes == [["push", "--force-with-lease=ticket:" + old, "origin",
          new + ":refs/heads/ticket"]] and not any("--force" in c for c in calls), str(pushes))
    check("T24 already at sha", raised(gitops.push_lease, repo, "ticket", new, old) is None)

    git(repo, "config", "push.followTags", "true")
    tagged = commit(repo, "tagged", {"t.txt": "2\n"})
    git(repo, "tag", "-a", "v1", "-m", "v1")
    gitops.push_lease(repo, "ticket", tagged, new)
    check("T24 tag stays local", at() == tagged and git(origin, "tag") == "")

    other = TMP / ("r%d" % next(numbers))
    git(TMP, "clone", "-q", "-b", "ticket", str(origin), str(other))
    identify(other)
    theirs = commit(other, "theirs", {"o.txt": "o\n"})
    git(other, "push", "-q", "origin", "ticket")
    mine = commit(repo, "mine", {"t.txt": "3\n"})
    exc = raised(gitops.push_lease, repo, "ticket", mine, tagged)
    check("T20 stale lease", isinstance(exc, gitops.LeaseRejected) and at() == theirs, repr(exc))

    git(repo, "push", "-q", "origin", "HEAD:refs/heads/fix-stale-cache")
    git(repo, "checkout", "-q", "-b", "fix-stale-cache")
    hook = origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    newer = commit(repo, "newer", {"t.txt": "4\n"})
    exc = raised(gitops.push_lease, repo, "fix-stale-cache", newer, mine)
    check("T22 hook rejection is not a lease rejection", exc is not None
          and not isinstance(exc, gitops.LeaseRejected) and at("fix-stale-cache") == mine, repr(exc))
    # A remote that moves between git's lease check and the update: git reports a rejection without "(stale info)".
    real_rc = gitops._git_rc

    def rejected_push(args, cwd, env=None):
        if "push" in args:
            return 1, "", "! [remote rejected] ticket -> ticket (moved)"
        return real_rc(args, cwd, env=env)

    gitops._git_rc = rejected_push
    try:
        third = commit(repo, "third", {"t.txt": "5\n"})
        exc = raised(gitops.push_lease, repo, "ticket", third, mine)  # remote is at theirs: neither expected nor sha
        check("T32 moved remote is a lease rejection", isinstance(exc, gitops.LeaseRejected), repr(exc))
        check("T33 remote already at sha returns", raised(gitops.push_lease, repo, "ticket", theirs, mine) is None)
    finally:
        gitops._git_rc = real_rc
    git(repo, "remote", "set-url", "origin", str(TMP / "gone.git"))
    check("T18 unreachable origin", raised(gitops.remote_head, repo, "ticket") is not None)


LINES = "".join("line%d\n" % i for i in range(20))


def edit(text, number, new):
    return text.replace("line%d\n" % number, new + "\n")


def changed(diff, signs=("+", "-")):
    return [line for line in diff.splitlines() if line.startswith(signs) and not line.startswith(("+++", "---"))]


def rewritten_own_change():
    repo = ticket({"f.txt": LINES})
    since = commit(repo, "work", {"f.txt": edit(LINES, 18, "ticket18")})
    land(repo, {"f.txt": edit(LINES, 1, "MAIN1")})
    gitops.rebase_onto(repo, "origin/main")
    got = gitops.own_change(repo, "origin/main", since)
    check("T25 clean rebase adds nothing", got == ("", []), str(got))
    check("T25 control: plain diff has main's line", "+MAIN1" in git(repo, "diff", since, "HEAD"))
    commit(repo, "more", {"f.txt": (repo / "f.txt").read_text().replace("line10\n", "ticket10\n")})
    d, names = gitops.own_change(repo, "origin/main", since)
    check("T25 only the new commit", names == ["f.txt"] and changed(d) == ["-line10", "+ticket10"], d)

    for name in ("f.txt", "g.txt"):  # T26 keeps the name, T27 renames the file
        repo = ticket({"f.txt": LINES, "other.txt": "x\n"})
        if name != "f.txt":
            git(repo, "mv", "f.txt", name)
        since = commit(repo, "work", {name: edit(LINES, 10, "ticket10")})
        theirs = edit(edit(LINES, 1, "MAIN1"), 10, "MAIN10")
        land(repo, {"f.txt": theirs, "other.txt": "MAIN other\n"})
        got = gitops.rebase_onto(repo, "origin/main")
        resolve(repo, name, theirs.replace("MAIN10\n", "MAIN10\nticket10\nresolved extra\n"))
        gitops.rebase_continue(repo)
        d, names = gitops.own_change(repo, "origin/main", since)
        added = changed(d, ("+",))
        check("T26/T27 conflicted rebase of %s" % name, got == (False, [name]) and "other.txt" not in names
              and "+ticket10" in added and "+resolved extra" in added and "<<<<<<<" not in d and ">>>>>>>" not in d
              and not any("MAIN" in line for line in (changed(d) if name == "f.txt" else added)), d)

    repo = ticket()
    git(repo, "checkout", "-q", "-b", "parent")
    parent = commit(repo, "parent", {"keep.txt": "parent keep\n", "gone.txt": "parent gone\n"})
    git(repo, "checkout", "-q", "-b", "child")
    since = commit(repo, "child", {"c.txt": "child\n"})
    land(repo, {"keep.txt": "parent keep\n"})  # the parent's squash, without the file it dropped
    gitops.rebase_onto(repo, "origin/main", old_base=parent)
    d, names = gitops.own_change(repo, "origin/main", since, old_base=parent)
    check("T28 dropped parent file is not shown", "gone.txt" not in names and "gone.txt" not in d
          and "parent" not in d, d)
    commit(repo, "later", {"c.txt": "child\nlater\n"})
    d, names = gitops.own_change(repo, "origin/main", since, old_base=parent)
    check("T28 later child commit shows", names == ["c.txt"] and "+later" in changed(d), d)

    repo = ticket()
    since = commit(repo, "work", {"f.txt": "ticket\n"})
    land(repo, {"f.txt": "main\n", "g.txt": "main g\n"})
    subprocess.run(["git", "merge", "origin/main"], cwd=str(repo), capture_output=True)
    commit(repo, "resolve", {"f.txt": "main\nticket\n"})
    got = gitops.own_change(repo, "origin/main", since)
    check("T29 merge result unchanged", got[1] == ["f.txt"]
          and got[0].strip() == git(repo, "diff", since + "..HEAD", "--", "f.txt"), str(got))
    check("T29 old_base ignored for an ancestor since",
          gitops.own_change(repo, "origin/main", since, old_base=git(repo, "rev-parse", since + "~1")) == got)
    for bad in ("", "nope"):
        check("T30 own_change rejects old_base %r" % bad,
              raised(gitops.own_change, repo, "origin/main", since, old_base=bad) is not None)


def quoted_names():
    # A quoted name that conflicts: its own lines must still show after the rebase.
    name = 'q"f.txt'
    repo = ticket({name: LINES})
    since = commit(repo, "work", {name: edit(LINES, 18, "ticket18")})
    land(repo, {name: edit(LINES, 18, "MAIN18")})
    got = gitops.rebase_onto(repo, "origin/main")
    resolve(repo, name, edit(LINES, 18, "resolved18"))
    got2 = gitops.rebase_continue(repo)
    d, names = gitops.own_change(repo, "origin/main", since)
    check("T34 quoted conflicting name shows its lines", got[0] is False and got2 == (True, [])
          and "+resolved18" in changed(d, ("+",)), str((got, got2, names, d)))

    # A quoted name that is changed after since while another file conflicts.
    repo = ticket({name: LINES, "c.txt": "c\n"})
    since = commit(repo, "work", {name: edit(LINES, 10, "ticket10"), "c.txt": "ticket c\n"})
    land(repo, {"c.txt": "main c\n"})
    got = gitops.rebase_onto(repo, "origin/main")
    resolve(repo, "c.txt", "resolved c\n")
    got2 = gitops.rebase_continue(repo)
    commit(repo, "more", {name: edit(LINES, 15, "ticket15")})
    d, names = gitops.own_change(repo, "origin/main", since)
    check("T35 quoted name changed after since shows", got[0] is False and got2 == (True, [])
          and "+ticket15" in changed(d, ("+",)), str((got, got2, names, d)))


def latin1_resolution():
    repo = ticket()
    commit(repo, "one", {"f.txt": "ticket f\n"})
    commit(repo, "two", {"g.txt": "ticket g\n"})
    land(repo, {"f.txt": "main f\n", "g.txt": "main g\n"})
    gitops.rebase_onto(repo, "origin/main")
    (repo / "f.txt").write_bytes("r\u00e9solu \n".encode("latin-1"))  # trailing space, not UTF-8
    git(repo, "add", "f.txt")
    outcome = None
    try:
        outcome = gitops.rebase_continue(repo)
    except gitops.GitError as exc:
        outcome = exc
    check("T36 latin-1 resolution with trailing space finishes the step", outcome == (False, ["g.txt"]),
          repr(outcome))


def stopped_without_conflict():
    repo = conflicted()
    gitops.rebase_onto(repo, "origin/main")
    resolve(repo, "f.txt", "resolved f\n")
    (repo / "g.txt").write_text("unstaged edit\n")  # tracked, modified, not staged
    exc = raised(gitops.rebase_continue, repo)
    check("T37 stopped rebase keeps git's reason and stays in progress", exc is not None
          and gitops.in_progress(repo, "ticket") == "a rebase is in progress"
          and str(exc).split(":", 1)[-1].strip() != "", repr(exc))


def lone_equals_line():
    repo = ticket()
    commit(repo, "one", {"f.txt": "ticket f\n", "h.md": "Heading\n=======\n"})
    land(repo, {"f.txt": "main f\n"})
    got = gitops.rebase_onto(repo, "origin/main")
    resolve(repo, "f.txt", "resolved f\n")
    check("T38 lone ======= heading does not block", got == (False, ["f.txt"])
          and gitops.rebase_continue(repo) == (True, []) and gitops.in_progress(repo, "ticket") == "",
          str(got))


for scenario in (clean_and_abort, continuing, upstream_and_config, squashing, latin1_hook_passes, remote,
                 rewritten_own_change, quoted_names, latin1_resolution, stopped_without_conflict,
                 lone_equals_line, diff3_base_marker):
    try:
        scenario()
    except Exception as exc:  # one broken scenario must not hide the others
        check(scenario.__name__, False, repr(exc))

h.summarize_and_exit()
