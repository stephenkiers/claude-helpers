"""
Pre-check freshen: decide whether the current branch needs a rebase onto origin/<base>
before /shipit runs `checks validate`, and do it when that is safe.

All decisions are made here in Python. Outcomes:

- fresh       origin/<base> is already an ancestor of HEAD (no rebase needed)
- rebased     the branch was rebased onto origin/<base>
- skipped     freshen does not apply; the tree is untouched and today's check runs unchanged
- needs_human a stale pushed branch needs a force-push that was not authorized (exit 3)
- stop        the rebase left the tree in a state a human must look at (exit 1)

A pushed branch that was rebased locally gets a per-worktree lease record so a later run can
still publish it with `--force-with-lease=<branch>:<lease_sha>` instead of stranding it.
"""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import git
from . import merge


LEASE_FILE_NAME = "shipit-freshen-lease.json"


@dataclass(frozen=True)
class FreshenResult:
    action: str  # 'fresh' | 'rebased' | 'skipped' | 'needs_human' | 'stop'
    reason: str
    base: Optional[str]
    lease_branch: Optional[str]
    lease_sha: Optional[str]

    @property
    def exit_code(self) -> int:
        if self.action == "needs_human":
            return 3
        if self.action == "stop":
            return 1
        return 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "reason": self.reason,
            "base": self.base,
            "lease_branch": self.lease_branch,
            "lease_sha": self.lease_sha,
        }


# ---------------------------------------------------------------------------
# Lease record
# ---------------------------------------------------------------------------

def lease_record_path(worktree: Path) -> Path:
    """Path of the lease record in the worktree's own git dir (never the work tree)."""
    out = git.run_git_command(["rev-parse", "--git-path", LEASE_FILE_NAME], cwd=Path(worktree))
    return Path(worktree) / out


def write_lease_record(
    worktree: Path,
    branch: str,
    lease_sha: str,
    rebased_head: str,
    base: str,
) -> None:
    """Atomically write {branch, lease_sha, rebased_head, base} to the lease record."""
    path = lease_record_path(worktree)
    payload = {
        "branch": branch,
        "lease_sha": lease_sha,
        "rebased_head": rebased_head,
        "base": base,
    }
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=LEASE_FILE_NAME + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _remove_lease(worktree: Path) -> None:
    try:
        lease_record_path(worktree).unlink()
    except Exception:
        pass


def read_valid_lease(worktree: Path, branch: str, remote_sha: Optional[str]) -> Optional[dict]:
    """
    Return the lease record only while it still describes this branch: same branch, the remote
    still sits at lease_sha, and lease_sha is not an ancestor of HEAD (i.e. the local rebase is
    still in effect). Any other record is deleted. Missing or unreadable records return None.
    """
    try:
        path = lease_record_path(worktree)
        if not path.exists():
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(record, dict):
        return None

    lease_sha = record.get("lease_sha")
    valid = (
        record.get("branch") == branch
        and remote_sha is not None
        and isinstance(lease_sha, str)
        and remote_sha == lease_sha
        and not git.is_ancestor(lease_sha, "HEAD", cwd=Path(worktree))
    )
    if valid:
        return record
    _remove_lease(worktree)
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _skip(reason: str, base: Optional[str]) -> FreshenResult:
    return FreshenResult("skipped", reason, base, None, None)


def _ls_remote_sha(worktree: Path, branch: str) -> Tuple[bool, Optional[str]]:
    """(ok, sha). ok is False when ls-remote fails; sha is None when the branch is not on origin."""
    try:
        out = git.run_git_command(["ls-remote", "--heads", "origin", branch], cwd=Path(worktree))
    except Exception:
        return False, None
    wanted = f"refs/heads/{branch}"
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == wanted:
            return True, parts[0]
    return True, None


def _git_path_exists(worktree: Path, name: str) -> bool:
    out = git.run_git_command(["rev-parse", "--git-path", name], cwd=Path(worktree))
    return (Path(worktree) / out).exists()


def _stash_count(worktree: Path) -> int:
    return len(git.run_git_command(["stash", "list"], cwd=Path(worktree)).splitlines())


# ---------------------------------------------------------------------------
# Decision logic
# ---------------------------------------------------------------------------

def freshen(
    worktree: Path,
    *,
    rebase_pushed: bool = False,
    interactive: bool = False,
) -> FreshenResult:
    state: Dict[str, Optional[str]] = {"base": None}
    try:
        return _freshen(Path(worktree), rebase_pushed, interactive, state)
    except Exception as e:
        return _skip(f"internal error: {type(e).__name__}", state["base"])


def _freshen(
    worktree: Path,
    rebase_pushed: bool,
    interactive: bool,
    state: Dict[str, Optional[str]],
) -> FreshenResult:
    # (a) base branch
    try:
        base, _base_err = git.get_default_branch(cwd=worktree)
    except Exception:
        base = None
    if not base:
        return _skip("base unresolvable", None)
    state["base"] = base

    # (b) current branch
    branch = git.get_current_branch(cwd=worktree)
    if not branch:
        return _skip("detached HEAD", base)

    # (c) rebase or merge in progress
    for marker in ("rebase-merge", "rebase-apply", "MERGE_HEAD"):
        if _git_path_exists(worktree, marker):
            return _skip("rebase or merge in progress", base)

    # (d) fetch origin/<base>
    fetch_err = merge.fetch_base(worktree, base)
    if fetch_err is not None:
        return _skip(f"fetch failed: {fetch_err}", base)

    # (e) already up to date with origin/<base>
    if git.is_ancestor(f"origin/{base}", "HEAD", cwd=worktree):
        lease: Optional[dict] = None
        if lease_record_path(worktree).exists():
            _ok, remote_sha = _ls_remote_sha(worktree, branch)
            lease = read_valid_lease(worktree, branch, remote_sha)
        reason = f"up to date with origin/{base}"
        if lease is not None:
            reason += f"; rebased locally in an earlier run, remote still at {lease['lease_sha']}"
            return FreshenResult("fresh", reason, base, branch, lease["lease_sha"])
        return FreshenResult("fresh", reason, base, None, None)

    # (f) stacked branch (ancestry-only, ported from shipit.md step 3)
    listing = git.run_git_command(["worktree", "list", "--porcelain"], cwd=worktree)
    prefix = "branch refs/heads/"
    for line in listing.splitlines():
        if not line.startswith(prefix):
            continue
        other = line[len(prefix):]
        if other in (base, branch):
            continue
        if git.is_ancestor(other, "HEAD", cwd=worktree) and not git.is_ancestor(
            other, f"origin/{base}", cwd=worktree
        ):
            return _skip(f"stacked on {other}; use /stack-sync", base)

    # (g) pushed state
    ok, remote_sha = _ls_remote_sha(worktree, branch)
    if not ok:
        return _skip("ls-remote failed", base)

    pushed = False
    rec: Optional[dict] = None
    if remote_sha is None:
        _remove_lease(worktree)  # unpushed: any lease record is stale
    elif git.is_ancestor(remote_sha, "HEAD", cwd=worktree):
        pushed = True
    else:
        rec = read_valid_lease(worktree, branch, remote_sha)
        if rec is None:
            return _skip("remote branch ahead of HEAD", base)
        pushed = True

    # (h) pushed without authorization: report, change nothing
    if pushed and not rebase_pushed:
        reason = "stale pushed branch, rebase needs force-push"
        if interactive:
            reason += "; ask the user"
        if rec is not None:
            reason += f"; already rebased locally once, remote still at {rec['lease_sha']}"
        return FreshenResult("needs_human", reason, base, branch, None)

    # (i) rebase
    stash_before = _stash_count(worktree)
    try:
        git.run_git_command(["rebase", "--autostash", f"origin/{base}"], cwd=worktree)
    except Exception:
        try:
            git.run_git_command(["rebase", "--abort"], cwd=worktree)
        except Exception:
            pass
        return _skip("rebase failed and was aborted; run /expert-rebase before merge", base)

    unmerged = git.run_git_command(["ls-files", "-u"], cwd=worktree).strip()
    stash_after = _stash_count(worktree)
    new_head = git.get_head_sha(worktree)

    if unmerged or stash_after > stash_before:
        stash_entry = git.run_git_command(
            ["stash", "list", "-1", "--format=%gd %H"], cwd=worktree
        ).strip()
        reason = f"autostash did not re-apply cleanly; your changes are in {stash_entry}"
        if pushed and remote_sha is not None:
            write_lease_record(worktree, branch, remote_sha, new_head, base)
            reason += f"; branch was rebased locally, remote still at {remote_sha}"
            return FreshenResult("stop", reason, base, branch, remote_sha)
        return FreshenResult("stop", reason, base, None, None)

    if pushed and remote_sha is not None:
        write_lease_record(worktree, branch, remote_sha, new_head, base)
        return FreshenResult("rebased", f"rebased onto origin/{base}", base, branch, remote_sha)
    return FreshenResult("rebased", f"rebased onto origin/{base}", base, None, None)


def freshen_line(result: FreshenResult) -> str:
    if result.action == "skipped":
        return f"FRESHEN: skipped ({result.reason})"
    return f"FRESHEN: {result.action} ({result.reason})"
