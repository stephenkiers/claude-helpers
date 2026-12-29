"""
Thin, explicit wrappers over git for Flow v3. Every call is a subprocess with an argument list (no
shell).

- `push` never forces.
- `push_lease` is the only forced push, and it always pins the expected remote sha.
- `rebase_onto`, `rebase_continue`, `rebase_abort` and `squash_since` are the functions that rewrite local
  history.

No step calls the history-rewriting functions yet: Flow v3 still merges base into the branch.
"""

import fnmatch
import re
import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Literal, Optional, Sequence, Set, Tuple


class GitError(Exception):
    """A git command failed. The message carries the command and its stderr."""


class LeaseRejected(GitError):
    """The remote branch is not at the expected sha, so nothing was pushed."""


# Paths in git's output come back as they are on disk, not C-quoted, so a non-ASCII name read from `diff
# --name-only` or `ls-files` matches the same name read with `-z` (`changed_files`) or written in a plan (#915).
_UNQUOTED = ["-c", "core.quotePath=false"]


def git(args: List[str], cwd: Path, check: bool = True, errors: Optional[str] = None) -> str:
    """
    Run `git <args>` in cwd and return stripped stdout.

    Raises GitError (with stderr) when check is true and git exits non-zero. With check false the
    stdout is returned whatever the exit code. errors is passed to the text decoding of the output
    (None keeps the strict default).
    """
    try:
        proc = subprocess.run(["git"] + _UNQUOTED + list(args), cwd=str(cwd), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True, errors=errors)
    except OSError as exc:
        raise GitError("git %s: %s" % (" ".join(args), exc))
    if check and proc.returncode != 0:
        raise GitError("git %s failed (exit %d): %s"
                       % (" ".join(args), proc.returncode, proc.stderr.strip()))
    return proc.stdout.strip()


def _git_rc(args: List[str], cwd: Path, env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    """Run git and return (exit code, stdout, stderr). A directory that cannot be entered or a missing git
    comes back as exit code 127 with the error as stderr, never as an exception. 127 is not 1, so a caller
    that reads exit code 1 as a real git answer (symbolic-ref: detached HEAD) is not misled.
    With env, those variables are added to the inherited environment; None leaves the call unchanged."""
    full_env = None if env is None else {**os.environ, **env}
    try:
        proc = subprocess.run(["git"] + _UNQUOTED + list(args), cwd=str(cwd), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                              env=full_env)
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


def _z_fields(cwd: Path, args: List[str]) -> List[str]:
    """The NUL-separated fields of a `git ... -z` listing. Names are kept exactly: not stripped, not quoted."""
    rc, out, err = _git_rc(args, cwd)
    if rc != 0:
        raise GitError("git %s failed (exit %d): %s" % (" ".join(args), rc, err.strip()))
    return [field for field in out.split("\0") if field]


def _rewritten_change(cwd: Path, mb: str, since: str, head: str, old_base: Optional[str],
                      context: Optional[int]) -> Tuple[str, List[str]]:
    """
    The ticket's change for a branch whose history was rewritten after `since` (a rebase). Merges
    `since` onto the new merge base `mb` in memory. A clean merge shows only what changed after
    `since`; on a conflict, the conflicted files show the ticket's whole change against `mb`, and the
    other files show what changed after `since`. If git cannot do the in-memory merge, returns the
    whole change since the merge base with base_ref.
    """
    args = ["merge-tree", "--write-tree", "--name-only", "--no-messages", "-z"]
    if old_base is not None:
        args.append("--merge-base=%s" % old_base)
    rc, out, _ = _git_rc(args + [since, mb], cwd)
    fields = [field for field in out.split("\0") if field]
    tree = fields[0] if fields else ""
    if rc not in (0, 1) or (rc == 1 and not tree):
        return _diff_between(cwd, mb, head, context=context)
    if rc == 0:
        return _diff_between(cwd, tree, head, context=context)
    conflicted = fields[1:]
    if not conflicted:
        return _diff_between(cwd, mb, head, context=context)
    wanted = set(conflicted)
    status_fields = _z_fields(cwd, ["diff", "--name-status", "-M", "-z", mb, head])
    i = 0
    while i < len(status_fields):
        status = status_fields[i]
        if status[:1] in ("R", "C") and i + 2 < len(status_fields):
            old_path, new_path = status_fields[i + 1], status_fields[i + 2]
            if status.startswith("R") and (old_path in wanted or new_path in wanted):
                wanted.update((old_path, new_path))
            i += 3
        else:
            i += 2
    literal_own = [":(literal)" + path for path in sorted(wanted)]
    own_diff, own_names = _diff_between(cwd, mb, head, paths=literal_own, context=context)
    rest = [path for path in _z_fields(cwd, ["diff", "--name-only", "--no-renames", "-z", tree, head])
            if path not in wanted]
    if not rest:
        return own_diff, sorted(set(own_names))
    rest_diff, rest_names = _diff_between(cwd, tree, head, paths=[":(literal)" + p for p in rest],
                                          context=context)
    return own_diff + rest_diff, sorted(set(own_names) | set(rest_names))


def own_change(cwd: Path, base_ref: str, since: Optional[str] = None,
               head: str = "HEAD", context: Optional[int] = None,
               old_base: Optional[str] = None) -> Tuple[str, List[str]]:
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
    Rewritten history (`since` is no longer an ancestor of head, as after a rebase): a clean in-memory
    merge shows only what changed after since; on a conflict the conflicted files show the ticket's
    whole change against the new base, so earlier ticket lines reappear there but no base line does.
    `old_base` is the old parent commit for a branch moved with `rebase --onto`; without it such a
    diff may include the old parent's changes.
    `context` is the number of unchanged lines shown around each change (git's default 3 when None).
    Raises GitError when `base_ref` and `head` share no history, or when `old_base` is not a commit name
    (an empty name included). If git cannot do the in-memory merge, returns the whole change since the
    merge base with base_ref.
    """
    if old_base is not None:
        old_base = _commit_id(cwd, old_base)
    mb = git(["merge-base", base_ref, head], cwd)
    if not since:
        return _diff_between(cwd, mb, head, context=context)
    rewritten = _git_rc(["merge-base", "--is-ancestor", since, head], cwd)[0] == 1
    if rewritten and old_base is not None:
        return _rewritten_change(cwd, mb, since, head, old_base, context)
    if _git_rc(["merge-base", "--is-ancestor", mb, since], cwd)[0] == 0:
        return _diff_between(cwd, since, head, context=context)
    if rewritten:
        return _rewritten_change(cwd, mb, since, head, old_base, context)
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
    return not _staged_markers(cwd)


def _staged_markers(cwd: Path) -> bool:
    """True when what is staged (against HEAD) still holds a conflict marker. Run under the C locale so git's
    English marker finding is what is matched. --check echoes staged lines, so its output is decoded
    tolerantly. GitError when the check cannot run or exits with anything but 0 (none found) or 2 (found),
    so a failed check never reads as 'no markers'."""
    try:
        done = subprocess.run(["git", "diff", "--cached", "--check", "HEAD"], cwd=str(cwd),
                              stdin=subprocess.DEVNULL, env={**os.environ, "LC_ALL": "C"},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf-8", errors="replace")
    except OSError as exc:
        raise GitError("git diff --cached --check: %s" % exc)
    if done.returncode not in (0, 2):
        raise GitError("git diff --cached --check failed (exit %d): %s" % (done.returncode, done.stderr.strip()))
    return "leftover conflict marker" in done.stdout


# An added line that opens, closes or leaves a diff3/zdiff3 base (`|||||||`) of a conflict, as `git diff -U0`
# prints it. A lone "=======" is not one.
_ADDED_MARKER = re.compile(r"\+(<{7,}|\|{7,}|>{7,})( |$)")


def _staged_conflict(cwd: Path) -> bool:
    """True when _staged_markers finds a marker and the staged diff (against HEAD) adds an opening, base or closing
    conflict line (<<<<<<<, |||||||, >>>>>>>). The rebase functions use this, so a legitimate line of '=======' (a Markdown underline) does
    not block them. GitError when git cannot print the staged diff."""
    if not _staged_markers(cwd):
        return False
    try:
        proc = subprocess.run(["git", "diff", "--cached", "--no-color", "--no-ext-diff", "--no-textconv", "-U0",
                               "HEAD"], cwd=str(cwd), stdin=subprocess.DEVNULL,
                              env={**os.environ, "LC_ALL": "C"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise GitError("git diff --cached: %s" % exc)
    if proc.returncode != 0:
        raise GitError("git diff --cached failed (exit %d): %s"
                       % (proc.returncode, proc.stderr.decode("utf-8", "replace").strip()))
    text = proc.stdout.decode("utf-8", "replace")
    return any(_ADDED_MARKER.match(line) for line in text.splitlines())


def abort_merge(cwd: Path) -> None:
    git(["merge", "--abort"], cwd)


# The rebase options Flow v3 always passes: no auto-stash, no ref updates beyond the branch, and no editor.
_REBASE_CONFIG = ["-c", "rebase.autoStash=false", "-c", "rebase.updateRefs=false"]
# The editor is set in the environment because an inherited GIT_EDITOR beats `-c core.editor`.
_REBASE_ENV = {"GIT_EDITOR": "true", "GIT_SEQUENCE_EDITOR": "true", "LC_ALL": "C"}


def _commit_id(cwd: Path, name: str) -> str:
    """The full sha of the commit name. GitError when name is empty, starts with '-', or is not a commit."""
    if not name or name.startswith("-"):
        raise GitError("not a commit: %r" % name)
    try:
        return git(["rev-parse", "--verify", "--quiet", name + "^{commit}"], cwd)
    except GitError:
        raise GitError("not a commit: %r" % name)


def _rebase_dir(cwd: Path) -> Optional[Path]:
    """The rebase-merge or rebase-apply directory of the git dir when one exists, else None."""
    git_dir = Path(git(["rev-parse", "--absolute-git-dir"], cwd))
    for name in ("rebase-merge", "rebase-apply"):
        if (git_dir / name).exists():
            return git_dir / name
    return None


def _unmerged(cwd: Path) -> List[str]:
    return [line for line in git(["diff", "--name-only", "--diff-filter=U"], cwd).splitlines() if line]


def _file_text(path: Path) -> str:
    """The text of path, or '' when it is missing."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _continue_rebase(cwd: Path) -> Tuple[int, str, str]:
    return _git_rc(_identity_args(cwd) + _REBASE_CONFIG + ["rebase", "--continue"], cwd, env=_REBASE_ENV)


def _settle_rebase(cwd: Path, rc: int, out: str, err: str) -> Tuple[bool, List[str]]:
    """
    Read the state after a rebase or continue command (rc, out, err). Stops that rerere already resolved
    are continued in a loop; a stop that makes no progress raises. Never returns (False, []).
    git may print its reason on either stream, so both are reported.
    """
    last: Optional[Tuple[str, str]] = None
    while True:
        rdir = _rebase_dir(cwd)
        if rdir is None:
            if rc == 0:
                return True, []
            raise GitError("git rebase failed: %s" % (err.strip() + "\n" + out.strip()).strip())
        files = _unmerged(cwd)
        if files:
            # Ask rerere once more before calling this a conflict: it does nothing when disabled, and stages a
            # recorded resolution only with rerere.autoupdate.
            _rc, again_out, again_err = _git_rc(["rerere"], cwd, env={"LC_ALL": "C"})
            files = _unmerged(cwd)
            if files:
                return False, files
            out, err = out + again_out, err + again_err
        replayed = "using previous resolution" in out or "using previous resolution" in err
        marked = _staged_conflict(cwd)
        if not replayed or marked:
            detail = " (a conflict marker is staged)" if marked else ""
            reason = (err.strip() + "\n" + out.strip()).strip()
            raise GitError("git rebase stopped without a conflict to resolve%s: %s" % (detail, reason))
        token = (head_sha(cwd), _file_text(rdir / "git-rebase-todo"))
        if token == last:
            reason = (err.strip() + "\n" + out.strip()).strip()
            raise GitError("the rebase does not advance past HEAD %s: %s" % (token[0], reason))
        last = token
        rc, out, err = _continue_rebase(cwd)


def rebase_onto(cwd: Path, new_base: str, old_base: Optional[str] = None) -> Tuple[bool, List[str]]:
    """
    Rebase the current branch onto new_base (or, with old_base, `rebase --onto new_base old_base`: only the
    commits after old_base). Three outcomes:
      - (True, []): finished;
      - (False, conflicted files): a conflict, and the rebase is left in progress for the caller to resolve
        (rebase_continue) or undo (rebase_abort);
      - GitError: any other failure. The rebase is aborted, except when the abort itself fails or the rebase
        on disk is not this call's: then it is left in place, so a caller should check in_progress() after a
        GitError. A rebase already in progress, a detached HEAD, a bad commit name, or an old_base that is not
        an ancestor of HEAD raises before anything changes.
    Merge commits are dropped, along with any conflict resolution or edit made inside them, even when the
    result is clean; a caller that must keep them calls squash_since first. A branch whose work is all
    upstream finishes with (True, []) and HEAD equal to new_base, which a caller must check before pushing.
    """
    phrase = in_progress(cwd, strict=True)
    if phrase:
        raise GitError("cannot rebase: %s" % phrase)
    new = _commit_id(cwd, new_base)
    old: Optional[str] = None
    if old_base is not None:
        old = _commit_id(cwd, old_base)
        if _git_rc(["merge-base", "--is-ancestor", old, "HEAD"], cwd)[0] != 0:
            raise GitError("%s is not an ancestor of HEAD" % old_base)
    orig = head_sha(cwd)
    args = _identity_args(cwd) + _REBASE_CONFIG + ["rebase", "--no-autosquash", "--no-rebase-merges",
                                                   "--empty=drop", "--no-fork-point"]
    args += [new] if old is None else ["--onto", new, old]
    rc, out, err = _git_rc(args, cwd, env=_REBASE_ENV)
    try:
        return _settle_rebase(cwd, rc, out, err)
    except GitError as exc:
        rdir = _rebase_dir(cwd)
        if rdir is None:
            raise
        if _file_text(rdir / "orig-head").strip() == orig and _file_text(rdir / "onto").strip() == new:
            arc, _aout, aerr = _git_rc(["rebase", "--abort"], cwd)
            if arc != 0:
                raise GitError("%s; the abort also failed: %s" % (exc, aerr.strip()))
            raise
        raise GitError("%s; a rebase that is not this one is still in progress and was left alone" % exc)


def rebase_continue(cwd: Path) -> Tuple[bool, List[str]]:
    """
    Continue the rebase in progress after the caller has staged its resolutions. Returns (True, []) when
    finished, or (False, files) when paths are still unmerged or the next commit conflicts. GitError when no
    rebase is in progress, when a conflict marker is staged, or when git fails. It never aborts, so a
    GitError can leave the rebase in progress. A lone '=======' line (a Markdown underline, for example) is
    allowed; staged content with conflict text (<<<<<<<, ||||||| or >>>>>>> lines) is still refused.
    """
    if _rebase_dir(cwd) is None:
        raise GitError("no rebase is in progress")
    files = _unmerged(cwd)
    if files:
        return False, files
    if _staged_conflict(cwd):
        raise GitError("a conflict marker is staged; resolve it before continuing the rebase")
    return _settle_rebase(cwd, *_continue_rebase(cwd))


def rebase_abort(cwd: Path) -> None:
    git(["rebase", "--abort"], cwd)


def squash_since(cwd: Path, merge_base: str, message: str) -> Optional[str]:
    """
    Replace every commit after merge_base with one commit of the same tree, using `reset --soft` and a
    commit. Returns the new sha. Returns None, and moves nothing, when HEAD's tree already equals
    merge_base's tree. Raises GitError for an operation in progress, staged changes, a merge_base that is
    not an ancestor of HEAD, or a failed commit; after a failed commit HEAD is restored to its old sha.
    The commit runs the repo's commit hooks. The commit has the same tree unless a commit hook changes and
    stages files, in which case the hook's version is what is committed. A hook that stages files and then
    fails can leave those changes staged after HEAD is restored. Unstaged edits stay in the worktree, uncommitted.
    """
    phrase = in_progress(cwd, strict=True)
    if phrase:
        raise GitError("cannot squash: %s" % phrase)
    if _git_rc(["diff", "--cached", "--quiet"], cwd)[0] != 0:
        raise GitError("cannot squash: there are staged changes")
    mb = _commit_id(cwd, merge_base)
    if _git_rc(["merge-base", "--is-ancestor", mb, "HEAD"], cwd)[0] != 0:
        raise GitError("%s is not an ancestor of HEAD" % merge_base)
    if tree_id(cwd, mb) == tree_id(cwd, "HEAD"):
        return None
    saved = head_sha(cwd)
    git(["reset", "--soft", mb], cwd)
    try:
        git(_identity_args(cwd) + ["commit", "-q", "-m", message], cwd, errors="replace")
    except BaseException as exc:
        # Any exit (a failed hook, an interrupt) restores HEAD; reset --soft is safe even if the
        # commit was made, because it returns the branch to its old sha.
        rc, _out, err = _git_rc(["reset", "--soft", saved], cwd)
        if rc != 0:
            raise GitError("%s; restoring HEAD to %s also failed: %s" % (exc, saved, err.strip())) from exc
        raise
    return head_sha(cwd)


def push(cwd: Path, branch: str) -> None:
    """A normal push of branch to origin. Never forces."""
    args = ["push", "origin", "%s:%s" % (branch, branch)]
    for arg in args:
        assert not arg.startswith("--force") and not arg.startswith("+"), "force push is not allowed"
    git(args, cwd)


# Environment for remote calls: C locale so git's English messages can be matched, and no prompt for credentials.
_REMOTE_ENV = {"LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"}


def _check_branch(cwd: Path, branch: str) -> None:
    """GitError when branch is empty, starts with '-', or is not a valid branch name."""
    if not branch or branch.startswith("-"):
        raise GitError("not a branch name: %r" % branch)
    if _git_rc(["check-ref-format", "refs/heads/" + branch], cwd)[0] != 0:
        raise GitError("not a valid branch name: %r" % branch)


def remote_head(cwd: Path, branch: str) -> Optional[str]:
    """The sha of refs/heads/<branch> on origin, or None when the branch is absent there.
    GitError when the remote cannot be read or the branch name is invalid."""
    _check_branch(cwd, branch)
    rc, out, err = _git_rc(["ls-remote", "origin", "refs/heads/" + branch], cwd, env=_REMOTE_ENV)
    if rc != 0:
        raise GitError("git ls-remote failed (exit %d): %s" % (rc, err.strip()))
    # ls-remote patterns match by suffix, so a line may name a longer ref: compare the ref name exactly.
    for line in out.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1] == "refs/heads/" + branch:
            return fields[0]
    return None


_FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_ZERO_SHAS = ("0" * 40, "0" * 64)


def push_lease(cwd: Path, branch: str, sha: str, expected: str) -> None:
    """
    Force-push sha to refs/heads/<branch> on origin, but only if the remote branch is still at expected:
    `--force-with-lease=<branch>:<expected>`. A remote that has moved raises LeaseRejected and nothing is
    pushed. Any other failure (hook, auth, network) raises a plain GitError.
    Git reports success when the remote already holds sha, even with a stale expected, so a retry after a
    lost reply is safe.
    sha and expected must be full lowercase hex object ids and not all zeros, else GitError before any push.
    An empty sha would delete the remote branch, and an empty expected would mean the branch must not exist.
    """
    _check_branch(cwd, branch)
    for name, value in (("sha", sha), ("expected", expected)):
        if not _FULL_SHA.fullmatch(value or "") or value in _ZERO_SHAS:
            raise GitError("%s is not a full object id: %r" % (name, value))
    rc, _out, err = _git_rc(["-c", "push.followTags=false", "-c", "push.recurseSubmodules=no", "push",
                             "--force-with-lease=%s:%s" % (branch, expected), "origin",
                             "%s:refs/heads/%s" % (sha, branch)], cwd, env=_REMOTE_ENV)
    if rc == 0:
        return
    # Match the stale-info text in stderr only, so the branch name in a message is never what matches.
    if "(stale info)" in err:
        raise LeaseRejected("the remote branch moved; nothing was pushed: %s" % err.strip())
    try:
        current: Optional[str] = remote_head(cwd, branch)
    except GitError:
        raise GitError("git push failed (exit %d): %s" % (rc, err.strip()))
    if current == sha:
        return
    if current != expected:
        raise LeaseRejected("the remote branch moved; nothing was pushed: %s" % err.strip())
    raise GitError("git push failed (exit %d): %s" % (rc, err.strip()))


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
