"""
Thin, explicit wrappers over git for Flow v3. Every call is a subprocess with an argument list (no
shell). Nothing here ever force-pushes: Flow v3 merges base into the branch rather than rewriting history.
"""

import fnmatch
import re
import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import List, Literal, Optional, Sequence, Set, Tuple


class GitError(Exception):
    """A git command failed. The message carries the command and its stderr."""


# Paths in git's output come back as they are on disk, not C-quoted, so a non-ASCII name read from `diff
# --name-only` or `ls-files` matches the same name read with `-z` (`changed_files`) or written in a plan (#915).
_UNQUOTED = ["-c", "core.quotePath=false"]


def git(args: List[str], cwd: Path, check: bool = True) -> str:
    """
    Run `git <args>` in cwd and return stripped stdout.

    Raises GitError (with stderr) when check is true and git exits non-zero. With check false the
    stdout is returned whatever the exit code.
    """
    try:
        proc = subprocess.run(["git"] + _UNQUOTED + list(args), cwd=str(cwd), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True)
    except OSError as exc:
        raise GitError("git %s: %s" % (" ".join(args), exc))
    if check and proc.returncode != 0:
        raise GitError("git %s failed (exit %d): %s"
                       % (" ".join(args), proc.returncode, proc.stderr.strip()))
    return proc.stdout.strip()


def _git_rc(args: List[str], cwd: Path) -> Tuple[int, str, str]:
    """Run git and return (exit code, stdout, stderr). A directory that cannot be entered or a missing git
    comes back as exit code 127 with the error as stderr, never as an exception. 127 is not 1, so a caller
    that reads exit code 1 as a real git answer (symbolic-ref: detached HEAD) is not misled."""
    try:
        proc = subprocess.run(["git"] + _UNQUOTED + list(args), cwd=str(cwd), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    except OSError as exc:
        return 127, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def head_sha(cwd: Path) -> str:
    return git(["rev-parse", "HEAD"], cwd)


def is_ancestor(cwd: Path, commit: str, ref: str) -> Literal["yes", "no", "error"]:
    """Whether `commit` is an ancestor of `ref`, by `git merge-base --is-ancestor`. Exit 0 is 'yes', exit 1
    is 'no'; any other exit, or a git that cannot run, is 'error' (unknown, never read as 'no'). Never fetches."""
    try:
        rc = _git_rc(["merge-base", "--is-ancestor", commit, ref], cwd)[0]
    except (GitError, OSError):
        return "error"
    if rc == 0:
        return "yes"
    if rc == 1:
        return "no"
    return "error"


def tree_id(cwd: Path, ref: str = "HEAD") -> str:
    """The git tree id of ref (what a check ran against)."""
    return git(["rev-parse", ref + "^{tree}"], cwd)


def worktree_fingerprint(cwd: Path) -> str:
    """
    A hex sha256 over HEAD, the porcelain status, the binary diff against HEAD, and the bytes of every
    untracked file (so an edit to an untracked file changes it too). It changes when a tracked file is
    edited, an untracked file appears or is edited, or HEAD moves. It writes no objects and no index (no
    temporary index, no `git add`), and git runs with no optional locks, so it never takes the index lock
    or refreshes the index. Raises GitError when git fails; callers fail soft to "".
    """
    head = head_sha(cwd)
    status = subprocess.run(["git", "--no-optional-locks", "status", "--porcelain=v1", "-z",
                            "--untracked-files=all"], cwd=str(cwd),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if status.returncode != 0:
        raise GitError("git status failed: %s" % status.stderr.decode("utf-8", "replace").strip())
    patch = subprocess.run(["git", "--no-optional-locks", "diff", "HEAD", "--binary"], cwd=str(cwd),
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if patch.returncode != 0:
        raise GitError("git diff failed: %s" % patch.stderr.decode("utf-8", "replace").strip())
    digest = hashlib.sha256()
    for part in (head.encode("utf-8"), status.stdout, patch.stdout):
        digest.update(part)
        digest.update(b"\0")
    for entry in status.stdout.split(b"\0"):
        if not entry.startswith(b"?? "):
            continue
        rel = entry[3:]
        path = cwd / os.fsdecode(rel)
        digest.update(rel)
        digest.update(b"\0")
        digest.update(_untracked_bytes(path))
        digest.update(b"\0")
    return digest.hexdigest()


def _untracked_bytes(path: Path) -> bytes:
    """The content of an untracked file for the fingerprint: a symlink's target text, a regular file's
    bytes, and nothing for anything that vanished between git status and here.

    D3: Hash in 1 MiB chunks instead of reading the whole file into memory."""
    try:
        if os.path.islink(str(path)):
            return os.fsencode(os.readlink(str(path)))
        if os.path.isfile(str(path)):
            # D3: Hash in 1 MiB chunks to avoid loading large files into memory
            digest = hashlib.sha256()
            chunk_size = 1024 * 1024  # 1 MiB
            with open(str(path), "rb") as fh:
                while True:
                    chunk = fh.read(chunk_size)
                    if not chunk:
                        break
                    digest.update(chunk)
            return digest.digest()
    except OSError:
        return b"unreadable"
    return b""


def worktree_path_for(repo_root: Path, issue: int, slug: str) -> Path:
    """A sibling of repo_root named <issue>-<slug>."""
    return repo_root.parent / ("%d-%s" % (issue, slug))


def _identity_args(cwd: Path) -> List[str]:
    """`-c` options supplying a fallback committer identity only when the repo has none."""
    args: List[str] = []
    if not git(["config", "user.name"], cwd, check=False):
        args += ["-c", "user.name=flow3"]
    if not git(["config", "user.email"], cwd, check=False):
        args += ["-c", "user.email=flow3@example.invalid"]
    return args


def _same_path(a: Path, b: Path) -> bool:
    return os.path.realpath(str(a)) == os.path.realpath(str(b))


def _worktrees(repo_root: Path) -> List[Tuple[Path, str]]:
    """(path, branch short name or "") for every worktree of the repo."""
    out = git(["worktree", "list", "--porcelain"], repo_root)
    found: List[Tuple[Path, str]] = []
    path: Optional[Path] = None
    branch = ""
    for line in out.splitlines() + [""]:
        if line.startswith("worktree "):
            path = Path(line[len("worktree "):])
            branch = ""
        elif line.startswith("branch "):
            branch = line[len("branch "):]
            if branch.startswith("refs/heads/"):
                branch = branch[len("refs/heads/"):]
        elif line == "" and path is not None:
            found.append((path, branch))
            path = None
    return found


def create_worktree(repo_root: Path, path: Path, branch: str, base_ref: str) -> None:
    """
    Create a worktree at path on `branch`, starting a new branch from base_ref. An existing branch is
    reused. When path already is a worktree on that branch this does nothing.
    """
    for wt_path, wt_branch in _worktrees(repo_root):
        if _same_path(wt_path, path):
            if wt_branch == branch:
                return
            raise GitError("%s is already a worktree on branch %r, not %r" % (path, wt_branch, branch))
    exists = _git_rc(["rev-parse", "--verify", "--quiet", "refs/heads/" + branch], repo_root)[0] == 0
    if exists:
        git(["worktree", "add", str(path), branch], repo_root)
    else:
        git(["worktree", "add", "-b", branch, str(path), base_ref], repo_root)


def remove_worktree(repo_root: Path, path: Path) -> None:
    """Remove a worktree (forced: uncommitted work in it is discarded) and prune."""
    if path.exists():
        git(["worktree", "remove", "--force", str(path)], repo_root)
        if path.exists():
            shutil.rmtree(str(path), ignore_errors=True)
    git(["worktree", "prune"], repo_root)


def changed_files(cwd: Path) -> List[str]:
    """
    Uncommitted paths, including untracked files inside new directories. A rename lists both the new
    and the old path, so a protected-path check sees either side.
    """
    # --no-optional-locks: a poll (Tower, the stop screen) must never take index.lock and fail a concurrent commit.
    out = subprocess.run(["git", "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=all"],
                         cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if out.returncode != 0:
        raise GitError("git status failed: %s" % out.stderr.decode("utf-8", "replace").strip())
    entries = out.stdout.decode("utf-8", "surrogateescape").split("\0")
    files: Set[str] = set()
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        status, name = entry[:2], entry[3:]
        files.add(name)
        if "R" in status or "C" in status:
            if i < len(entries) and entries[i]:
                files.add(entries[i])
            i += 1
    return sorted(files)


# Git's own in-progress markers, in its git dir. REBASE_HEAD is not listed: git can leave it behind after a
# rebase has finished, so only the rebase-merge and rebase-apply directories show a rebase that is running.
_OPERATION_STATE = (
    ("MERGE_HEAD", "a merge is in progress"),
    ("CHERRY_PICK_HEAD", "a cherry-pick is in progress"),
    ("REVERT_HEAD", "a revert is in progress"),
    ("rebase-merge", "a rebase is in progress"),
    ("rebase-apply", "a rebase is in progress"),
)


def in_progress(cwd: Path, branch: str = "", strict: bool = False) -> str:
    """
    What is unfinished in a worktree, as a phrase ("a merge is in progress", "HEAD is detached"), or "" when
    nothing is. Covers a merge, cherry-pick, revert or rebase in progress, unmerged paths (a conflict from
    any source, such as `git stash apply`), a detached HEAD, and HEAD on a branch other than `branch` when one
    is given. Read-only: it takes no optional lock.

    With strict, a git command that fails (so the state cannot be read) returns a phrase starting
    "git could not say" instead of skipping that check. Without it, a failed check is skipped as before.
    """
    rc, out, err = _git_rc(["rev-parse", "--absolute-git-dir"], cwd)
    git_dir: Optional[Path] = Path(out.strip()) if rc == 0 and out.strip() else None
    if git_dir is None and strict:
        return "git could not say whether an operation is in progress: %s" % err.strip()
    for name, phrase in _OPERATION_STATE:
        if git_dir is not None and (git_dir / name).exists():
            return phrase
    rc, out, err = _git_rc(["--no-optional-locks", "diff", "--name-only", "--diff-filter=U"], cwd)
    if rc != 0 and strict:
        return "git could not say whether an operation is in progress: %s" % err.strip()
    if rc == 0 and out.strip():
        return "unmerged files (a conflict) are present"
    rc, out, err = _git_rc(["symbolic-ref", "-q", "--short", "HEAD"], cwd)
    current = out.strip() if rc == 0 else ""
    if not current:
        # Only treat exit code 1 (HEAD is not a symbolic ref) as detached; other failures may indicate other problems.
        if rc == 1:
            return "HEAD is detached"
        if strict:
            return "git could not say whether an operation is in progress: %s" % err.strip()
        return ""
    if branch and current != branch:
        return "HEAD is on %s, not on %s" % (current, branch)
    return ""


def commit_all(cwd: Path, message: str, paths: Optional[List[str]] = None,
               hooks: bool = True) -> Optional[str]:
    """Stage everything (or only paths) and commit. Returns the new sha, or None when nothing changed.
    With hooks false the commit skips the repo's commit hooks."""
    if paths is None:
        git(["add", "-A"], cwd)
    elif paths:
        git(["add", "-A", "--"] + list(paths), cwd)
    else:
        return None
    if _git_rc(["diff", "--cached", "--quiet"], cwd)[0] == 0:
        return None
    git(_identity_args(cwd) + ["commit", "-q"] + ([] if hooks else ["--no-verify"]) + ["-m", message], cwd)
    return head_sha(cwd)


def _context_args(context: Optional[int]) -> List[str]:
    return [] if context is None else ["-U%d" % context]


def diff(cwd: Path, base_ref: str, head: str = "HEAD", context: Optional[int] = None) -> str:
    """The diff of head against its merge base with base_ref (`context` lines around each change, else git's 3)."""
    proc = subprocess.run(["git", "diff"] + _context_args(context) + ["%s...%s" % (base_ref, head)], cwd=str(cwd),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise GitError("git diff failed: %s" % proc.stderr.decode("utf-8", "replace").strip())
    return proc.stdout.decode("utf-8", "replace")


def diff_names(cwd: Path, base_ref: str, head: str = "HEAD", renames: bool = True) -> List[str]:
    """The paths changed between base_ref and head. With renames False a rename lists both its old and new path."""
    args = ["diff", "--name-only"] + ([] if renames else ["--no-renames"])
    out = git(args + ["%s...%s" % (base_ref, head)], cwd)
    return [line for line in out.splitlines() if line]


def _diff_between(cwd: Path, frm: str, to: str, paths: Optional[List[str]] = None,
                  context: Optional[int] = None) -> Tuple[str, List[str]]:
    """The two-dot diff from the tree or commit `frm` to `to`, and the files it names."""
    tail = (["--"] + list(paths)) if paths else []
    proc = subprocess.run(["git", "diff"] + _context_args(context) + [frm, to] + tail, cwd=str(cwd),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise GitError("git diff failed: %s" % proc.stderr.decode("utf-8", "replace").strip())
    names = git(["diff", "--name-only", frm, to] + tail, cwd)
    return proc.stdout.decode("utf-8", "replace"), [line for line in names.splitlines() if line]


def own_change(cwd: Path, base_ref: str, since: Optional[str] = None,
               head: str = "HEAD", context: Optional[int] = None) -> Tuple[str, List[str]]:
    """
    The branch's own change up to `head`, as (diff, files): what the branch did, never what a merge
    from `base_ref` brought in.

    With no `since`, that is everything since the merge base with `base_ref`. With `since` (a commit
    already looked at, such as the last reviewed head), it is only what the branch did after it:
      - no base merge since then: the plain diff since..head;
      - the base was merged in since then: `since` is first merged with the new merge base in memory
        (git merge-tree, nothing is checked out), and head is diffed against that tree, so the base's
        own changes cancel out;
      - that in-memory merge conflicts: the diff since..head, limited to the files the branch itself
        changed against the merge base. The base's edits to those same files show, its other files do not.
    `context` is the number of unchanged lines shown around each change (git's default 3 when None).
    Raises GitError when `base_ref` and `head` share no history.
    """
    mb = git(["merge-base", base_ref, head], cwd)
    if not since:
        return _diff_between(cwd, mb, head, context=context)
    if _git_rc(["merge-base", "--is-ancestor", mb, since], cwd)[0] == 0:
        return _diff_between(cwd, since, head, context=context)
    rc, out, _ = _git_rc(["merge-tree", "--write-tree", since, mb], cwd)
    tree = out.splitlines()[0].strip() if out.strip() else ""
    if rc == 0 and tree:
        return _diff_between(cwd, tree, head, context=context)
    own_files = _diff_between(cwd, mb, head)[1]
    if not own_files:
        return "", []
    return _diff_between(cwd, since, head, own_files, context=context)


def fetch(cwd: Path) -> None:
    git(["fetch", "--quiet", "origin"], cwd)


def is_behind(cwd: Path, base_ref: str) -> bool:
    """True when base_ref has commits that HEAD lacks."""
    return int(git(["rev-list", "--count", "HEAD..%s" % base_ref], cwd) or "0") > 0


def merge_in(cwd: Path, base_ref: str) -> Tuple[bool, List[str]]:
    """
    Merge base_ref into HEAD. Returns (True, []) when clean (including already up to date). On
    conflict returns (False, conflicted files) and leaves the merge in progress for the caller to
    resolve or abort_merge. Raises GitError for any failure that is not a conflict.
    A conflict that git settled itself from a remembered resolution (rerere with autoupdate) is
    clean: the merge is committed here, as git stops short of that (#984).
    """
    rc, _out, err = _git_rc(_identity_args(cwd) + ["merge", "--no-edit", base_ref], cwd)
    if rc == 0:
        return True, []
    conflicted = [line for line in git(["diff", "--name-only", "--diff-filter=U"], cwd,
                                       check=False).splitlines() if line]
    if conflicted:
        return False, conflicted
    if _replayed_resolution(cwd):
        git(_identity_args(cwd) + ["commit", "--no-edit"], cwd)
        return True, []
    raise GitError("git merge %s failed: %s" % (base_ref, err.strip()))


def _replayed_resolution(cwd: Path) -> bool:
    """
    True when a merge is in progress with every path staged and no conflict marker left in what is
    staged. Precondition: the caller found no unmerged path. git prints its marker finding in
    English only under the C locale, which `--check` is run with here.
    """
    if _git_rc(["rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd)[0] != 0:
        return False
    done = subprocess.run(["git", "diff", "--cached", "--check", "HEAD"], cwd=str(cwd),
                          env={**os.environ, "LC_ALL": "C"}, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True)
    return "leftover conflict marker" not in done.stdout


def abort_merge(cwd: Path) -> None:
    git(["merge", "--abort"], cwd)


def push(cwd: Path, branch: str) -> None:
    """A normal push of branch to origin. Never forces."""
    args = ["push", "origin", "%s:%s" % (branch, branch)]
    for arg in args:
        assert not arg.startswith("--force") and not arg.startswith("+"), "force push is not allowed"
    git(args, cwd)


def revert_paths(cwd: Path, paths: List[str]) -> None:
    """
    Restore tracked paths to HEAD and delete untracked files among them. A path that is only in the index (a file
    staged by hand, or the new side of a staged rename) has no HEAD version to restore: it is taken out of the index
    and then removed from the worktree. Raises GitError when any of the paths still has a change afterwards, so a
    caller never takes a partial revert for a full one.
    """
    if not paths:
        return
    for path in paths:
        if git(["ls-tree", "--name-only", "HEAD", "--", path], cwd):
            git(["checkout", "HEAD", "--", path], cwd)
        elif git(["ls-files", "--", path], cwd):
            git(["rm", "-q", "-f", "--cached", "--", path], cwd)
        git(["clean", "-fdq", "--", path], cwd)
    left = git(["status", "--porcelain", "--untracked-files=all", "--"] + list(paths), cwd)
    if left:
        raise GitError("the revert left changes: %s" % ", ".join(left.splitlines()[:5]))


# "**/" at the start of a pattern or after a "/": it stands for zero or more directories.
_ANY_DIRS = re.compile(r"(?<![^/])\*\*/")


def _glob_forms(pattern: str) -> List[str]:
    """The pattern, plus each form with some of its "**/" removed, so fnmatch can match zero directories."""
    head, *rest = _ANY_DIRS.split(pattern)
    forms = [head]
    for part in rest:
        forms = [f + joint + part for f in forms for joint in ("**/", "")]
    return forms


def match_any(path: str, patterns: Sequence[str]) -> bool:
    """
    True when a pattern equals path, is a directory prefix of it (`docs/` or `docs` matches
    `docs/a/b.md`), or matches by fnmatch (`*` and `**` may span directories; `**/` may also match none).
    """
    path = path[2:] if path.startswith("./") else path
    for pattern in patterns:
        if not pattern:
            continue
        pattern = pattern[2:] if pattern.startswith("./") else pattern
        base = pattern.rstrip("/")
        if path == pattern or path == base or path.startswith(base + "/"):
            return True
        if any(fnmatch.fnmatchcase(path, form) for form in _glob_forms(pattern)):
            return True
    return False


def match_protected(path: str, patterns: Sequence[str]) -> bool:
    """
    match_any, ignoring case: a protected path matches whatever case the plan or the repo used (PROGRESS.md).
    Use it for every protected_paths check, so `Secrets/x` and `secrets/x` are the same protected file.
    """
    return match_any(path.casefold(), [p.casefold() for p in patterns if p])
