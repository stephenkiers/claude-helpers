"""
Pre-check freshen: decide whether the current branch needs a rebase onto origin/<base>
before /shipit runs `checks validate`, and do it when that is safe.

The rebase targets the sha captured from origin/<base> (not the ref), so a move of the ref
during the run cannot change what is rebased onto.

All decisions are made here in Python. Outcomes:

- fresh       origin/<base> is already an ancestor of HEAD (no rebase needed)
- rebased     the branch was rebased onto origin/<base>
- skipped     freshen does not apply; the tree is untouched and today's check runs unchanged
- needs_human a stale pushed branch needs a force-push that was not authorized (exit 3)
- stop        the rebase left the tree in a state a human must look at (exit 1)

A pushed branch that was rebased locally gets a per-worktree lease record so a later run can
still publish it with `--force-with-lease=<branch>:<lease_sha>` instead of stranding it.
The record is written before the rebase (rebased_head null) and rewritten after it succeeds.
"""

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import git
from . import merge


LEASE_FILE_NAME = "shipit-freshen-lease.json"
REBASE_MARKERS = ("rebase-merge", "rebase-apply")
REBASE_TIMEOUT = 600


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
    rebased_head: Optional[str],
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


def _read_record_raw(worktree: Path, branch: str) -> Optional[dict]:
    """The lease record for this branch as written, without validation and without deleting it."""
    try:
        path = lease_record_path(worktree)
        if not path.exists():
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if (
        isinstance(record, dict)
        and record.get("branch") == branch
        and isinstance(record.get("lease_sha"), str)
    ):
        return record
    return None


def _offline_lease_ok(worktree: Path, rec: dict) -> bool:
    """The ancestry checks of read_valid_lease that need no remote, for skip paths that carry a record."""
    try:
        lease_sha = rec.get("lease_sha")
        return (
            isinstance(lease_sha, str)
            and not git.is_ancestor(lease_sha, "HEAD", cwd=Path(worktree))
            and _rebased_head_ok(worktree, rec.get("rebased_head"))
        )
    except Exception:
        return False


def _carry_checked(worktree: Path, branch: str) -> Tuple[Optional[str], Optional[str]]:
    """(lease_branch, lease_sha) of the record on disk when it passes the offline checks, else (None, None). Never deletes."""
    rec = _read_record_raw(worktree, branch)
    if rec is None or not _offline_lease_ok(worktree, rec):
        return None, None
    return branch, rec["lease_sha"]


def _rebased_head_ok(worktree: Path, rebased_head: Any) -> bool:
    """rebased_head is null (killed between the two writes) or still an ancestor of HEAD."""
    return rebased_head is None or (
        isinstance(rebased_head, str)
        and git.is_ancestor(rebased_head, "HEAD", cwd=Path(worktree))
    )


def read_valid_lease(worktree: Path, branch: str, remote_sha: Optional[str]) -> Optional[dict]:
    """
    Return the lease record only while it still describes this branch: same branch, the remote
    still sits at lease_sha, lease_sha is not an ancestor of HEAD (the local rebase is still in
    effect), and rebased_head is null (the process was killed after the rebase but before the
    second write) or an ancestor of HEAD.

    When only the rebased_head condition fails (the rebased commits were amended or rebased again),
    the lease is not valid but the record is kept on disk, so a skip can report the recorded
    lease_sha and the human can still push by hand (see stale_lease_note). Any other invalid record
    is deleted. Missing or unreadable records return None.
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
    remote_holds = (
        record.get("branch") == branch
        and remote_sha is not None
        and isinstance(lease_sha, str)
        and remote_sha == lease_sha
        and not git.is_ancestor(lease_sha, "HEAD", cwd=Path(worktree))
    )
    if remote_holds and _rebased_head_ok(worktree, record.get("rebased_head")):
        return record
    if not remote_holds:
        _remove_lease(worktree)
    return None


def stale_lease_note(worktree: Path, branch: str) -> str:
    """
    Text for a skip reason when a lease record for this branch is on disk but its rebased_head is no
    longer an ancestor of HEAD (amended or rebased again). Empty when there is no such record.
    """
    rec = _read_record_raw(worktree, branch)
    if rec is None:
        return ""
    try:
        if git.is_ancestor(rec["lease_sha"], "HEAD", cwd=Path(worktree)):
            return ""
        if _rebased_head_ok(worktree, rec.get("rebased_head")):
            return ""
    except Exception:
        return ""
    return (
        f"; a lease record from an earlier freshen rebase is kept: recorded lease_sha {rec['lease_sha']}, "
        "but the rebased commits were amended or rebased again, so it is not used; check the branch and "
        f"push by hand with --force-with-lease={branch}:{rec['lease_sha']}"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _skip(
    reason: str,
    base: Optional[str],
    lease_branch: Optional[str] = None,
    lease_sha: Optional[str] = None,
) -> FreshenResult:
    return FreshenResult("skipped", reason, base, lease_branch, lease_sha)


def _carry(rec: Optional[dict], branch: str) -> Tuple[Optional[str], Optional[str]]:
    """(lease_branch, lease_sha) to report for a known lease record, else (None, None)."""
    if rec is None:
        return None, None
    return branch, rec["lease_sha"]


def _err_text(e: BaseException) -> str:
    return str(e) or type(e).__name__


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


def _git_path(worktree: Path, name: str) -> Path:
    out = git.run_git_command(["rev-parse", "--git-path", name], cwd=Path(worktree))
    return Path(worktree) / out


def _git_path_exists(worktree: Path, name: str) -> bool:
    return _git_path(worktree, name).exists()


def _marker_is_ours(worktree: Path, marker: str, pre_head: str, onto_sha: str, branch: str) -> bool:
    """
    True when this rebase marker was started by our rebase: orig-head is the HEAD we captured,
    onto is the sha captured from origin/<base> and passed explicitly to git rebase, so the
    comparison holds even if the ref has moved since, and head-name (when present) is our branch.
    """
    try:
        path = _git_path(worktree, marker)
        if not path.is_dir():
            return False
        if (path / "orig-head").read_text(encoding="utf-8").strip() != pre_head:
            return False
        if (path / "onto").read_text(encoding="utf-8").strip() != onto_sha:
            return False
        head_name = path / "head-name"
        if head_name.exists() and head_name.read_text(encoding="utf-8").strip() != f"refs/heads/{branch}":
            return False
        return True
    except Exception:
        return False


def _stash_snapshot(worktree: Path) -> Dict[str, str]:
    """{commit sha: reflog subject} for every stash entry. The stash stack is shared by worktrees."""
    out = git.run_git_command(["stash", "list", "--format=%H %gs"], cwd=Path(worktree))
    snap: Dict[str, str] = {}
    for line in out.splitlines():
        sha, _, subject = line.partition(" ")
        if sha:
            snap[sha] = subject
    return snap


def _stash_ref_for(worktree: Path, sha: str) -> str:
    """The stash@{n} name of the entry with this commit sha, or the sha itself if it is not listed."""
    out = git.run_git_command(["stash", "list", "--format=%H"], cwd=Path(worktree))
    for index, line in enumerate(out.splitlines()):
        if line.strip() == sha:
            return f"stash@{{{index}}}"
    return sha


def _new_autostash_entries(worktree: Path, before: Dict[str, str], pre_head: str) -> List[str]:
    """
    Commit shas of autostash entries made by this run: not in the snapshot taken before the rebase,
    subject containing 'autostash', and based on pre_head. The stash stack is shared by all worktrees,
    so the parent check keeps another session's autostash entry from being claimed.
    """
    after = _stash_snapshot(worktree)
    found: List[str] = []
    for sha, subject in after.items():
        if sha in before or "autostash" not in subject:
            continue
        parent = git.run_git_command(["rev-parse", f"{sha}^1"], cwd=Path(worktree)).strip()
        if parent == pre_head:
            found.append(sha)
    return found


def _cached_stack_parent(worktree: Path) -> Tuple[bool, Optional[str]]:
    """(is_stacked, parent) from .claude/github-cache.json. A missing cache means not stacked."""
    path = Path(worktree) / ".claude" / "github-cache.json"
    if not path.exists():
        return False, None
    data = json.loads(path.read_text(encoding="utf-8"))
    stack = data.get("stack") if isinstance(data, dict) else None
    if not isinstance(stack, dict) or stack.get("isStacked") is not True:
        return False, None
    parent = stack.get("parentBranch")
    return True, parent if isinstance(parent, str) and parent else "?"


def _rebase_failed(
    worktree: Path,
    base: str,
    branch: str,
    pushed: bool,
    remote_sha: Optional[str],
    prior: Optional[dict],
    stash_before: Dict[str, str],
    pre_head: str,
    onto_sha: str,
    start_err: str,
) -> FreshenResult:
    """
    The rebase we started raised. Abort only a rebase this run started (its marker matches our
    pre_head, onto_sha and branch), then verify the tree is as it was. A rebase that never started
    has no marker, so there is nothing to abort and the checks alone decide. When git refused to
    start because another rebase already exists, that rebase is not ours: it is left alone.
    """
    if "already a rebase" in start_err:
        # Another process's rebase is in progress in this worktree. Undo our lease record and skip.
        if prior is not None:
            write_lease_record(worktree, branch, prior["lease_sha"], prior["rebased_head"], base)
            return _skip("rebase or merge in progress", base, *_carry(prior, branch))
        _remove_lease(worktree)
        return _skip("rebase or merge in progress", base)

    abort_err: Optional[str] = None
    if any(_marker_is_ours(worktree, m, pre_head, onto_sha, branch) for m in REBASE_MARKERS):
        try:
            git.run_git_command(["rebase", "--abort"], cwd=worktree)
        except Exception as e:
            abort_err = _err_text(e)

    verified = abort_err is None
    if verified:
        try:
            verified = (
                not any(_git_path_exists(worktree, m) for m in REBASE_MARKERS)
                and git.get_current_branch(cwd=worktree) == branch
                and git.get_head_sha(worktree) == pre_head
                and not _new_autostash_entries(worktree, stash_before, pre_head)
            )
        except Exception:
            verified = False

    if verified:
        if prior is not None:
            # HEAD is back where it was before this run, so the earlier lease still holds.
            write_lease_record(worktree, branch, prior["lease_sha"], prior["rebased_head"], base)
            return _skip(
                "rebase failed and was aborted; run /expert-rebase before merge",
                base,
                *_carry(prior, branch),
            )
        _remove_lease(worktree)
        return _skip("rebase failed and was aborted; run /expert-rebase before merge", base)

    try:
        entries = _new_autostash_entries(worktree, stash_before, pre_head)
    except Exception:
        entries = []
    stash_note = f"; your changes are in autostash stash commit {entries[0]}" if entries else ""
    detail = f" ({abort_err})" if abort_err else ""
    reason = (
        f"rebase failed and could not be verified as aborted; finish or abort the rebase by hand{detail}"
        f"{stash_note}"
    )
    return FreshenResult(
        "stop",
        reason,
        base,
        branch if pushed else None,
        remote_sha if pushed else None,
    )


# ---------------------------------------------------------------------------
# Decision logic
# ---------------------------------------------------------------------------

def freshen(
    worktree: Path,
    *,
    rebase_pushed: bool = False,
    interactive: bool = False,
) -> FreshenResult:
    state: Dict[str, Any] = {
        "base": None,
        "rebase_started": False,
        "lease_branch": None,
        "lease_sha": None,
    }
    try:
        return _freshen(Path(worktree), rebase_pushed, interactive, state)
    except Exception as e:
        if state["rebase_started"]:
            # HEAD may already be rewritten; a skip would promise an untouched tree.
            return FreshenResult(
                "stop",
                f"internal error after rebase: {_err_text(e)}",
                state["base"],
                state["lease_branch"],
                state["lease_sha"],
            )
        return _skip(f"internal error: {type(e).__name__}", state["base"])


def _freshen(
    worktree: Path,
    rebase_pushed: bool,
    interactive: bool,
    state: Dict[str, Any],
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

    # The lease record on disk, read once and kept only if it passes the offline checks. Every skip
    # below reports it, so a skip never hides a known lease. Reading never deletes the record.
    carried = _carry_checked(worktree, branch)
    # A record kept only because rebased_head failed is not carried, but its lease_sha is named.
    note = stale_lease_note(worktree, branch)

    # (d) fetch origin/<base>
    fetch_err = merge.fetch_base(worktree, base)
    if fetch_err is not None:
        return _skip(f"fetch failed: {fetch_err}{note}", base, *carried)

    # (e) already up to date with origin/<base>
    if git.is_ancestor(f"origin/{base}", "HEAD", cwd=worktree):
        lease: Optional[dict] = None
        if lease_record_path(worktree).exists():
            ok, remote_sha = _ls_remote_sha(worktree, branch)
            if not ok:
                # Unknown remote state: keep the record on disk and report the skip.
                return _skip("ls-remote failed" + note, base, *carried)
            lease = read_valid_lease(worktree, branch, remote_sha)
        reason = f"up to date with origin/{base}"
        if lease is not None:
            reason += f"; rebased locally in an earlier run, remote still at {lease['lease_sha']}"
            return FreshenResult("fresh", reason, base, branch, lease["lease_sha"])
        reason += stale_lease_note(worktree, branch)
        return FreshenResult("fresh", reason, base, None, None)

    # (f) stacked branch (ancestry-only, ported from shipit.md step 3). Scans every local branch,
    # not only the ones checked out in a worktree.
    names = git.run_git_command(
        ["for-each-ref", "--format=%(refname:short)", "refs/heads"], cwd=worktree
    )
    for other in names.splitlines():
        other = other.strip()
        if not other or other in (base, branch):
            continue
        if git.is_ancestor(other, "HEAD", cwd=worktree) and not git.is_ancestor(
            other, f"origin/{base}", cwd=worktree
        ):
            return _skip(f"stacked on {other}; use /stack-sync{note}", base, *carried)

    # (f2) the stack cache says this branch is stacked (fail closed on an unreadable cache)
    try:
        is_stacked, parent = _cached_stack_parent(worktree)
    except Exception:
        return _skip("internal error: stack cache unreadable" + note, base, *carried)
    if is_stacked:
        return _skip(f"stacked on {parent}; use /stack-sync{note}", base, *carried)

    # (g) pushed state
    ok, remote_sha = _ls_remote_sha(worktree, branch)
    if not ok:
        return _skip("ls-remote failed" + note, base, *carried)

    pushed = False
    rec: Optional[dict] = None
    if remote_sha is None:
        _remove_lease(worktree)  # unpushed: any lease record is stale
    elif git.is_ancestor(remote_sha, "HEAD", cwd=worktree):
        pushed = True
    else:
        rec = read_valid_lease(worktree, branch, remote_sha)
        if rec is None:
            return _skip("remote branch ahead of HEAD" + stale_lease_note(worktree, branch), base)
        pushed = True

    # (h) pushed without authorization: report, change nothing
    if pushed and not rebase_pushed:
        reason = "stale pushed branch, rebase needs force-push"
        if interactive:
            reason += "; ask the user"
        if rec is not None:
            reason += f"; already rebased locally once, remote still at {rec['lease_sha']}"
        return FreshenResult("needs_human", reason, base, branch, rec["lease_sha"] if rec else None)

    # (i) rebase
    for marker in REBASE_MARKERS:
        if _git_path_exists(worktree, marker):  # re-check right before we start our own rebase
            return _skip("rebase or merge in progress", base)

    stash_before = _stash_snapshot(worktree)
    pre_head = git.get_head_sha(worktree)
    # Remote-tracking refs are shared across worktrees, so rebase onto this captured sha, not
    # the ref; _marker_is_ours compares against the same value. ^{commit} peels tags; the
    # length check accepts SHA-1 (40-hex) and SHA-256 (64-hex) object ids.
    # A missing origin/<base> (rev-parse exits non-zero) and a malformed result both report
    # "base unresolvable"; both skip before any rebase starts.
    try:
        onto_sha = git.run_git_command(
            ["rev-parse", "--verify", f"origin/{base}^{{commit}}"], cwd=worktree
        ).strip()
    except Exception:
        return _skip("base unresolvable" + note, base, *carried)
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", onto_sha) is None:
        return _skip("base unresolvable" + note, base, *carried)
    if pushed and remote_sha is not None:
        # Record the remote sha before history changes. rebased_head is null until the rebase
        # succeeds, so an interrupted run never looks like a finished rebase.
        write_lease_record(worktree, branch, remote_sha, None, base)

    state["rebase_started"] = True
    if pushed:
        state["lease_branch"] = branch
        state["lease_sha"] = remote_sha
    try:
        # Rebase onto the captured sha, not the ref: remote-tracking refs are shared across
        # worktrees, so a concurrent fetch could move origin/<base> after capture, and then
        # _marker_is_ours would not recognise (or abort) a failed rebase (#921).
        git.run_git_command(
            ["rebase", "--autostash", onto_sha], cwd=worktree, timeout=REBASE_TIMEOUT
        )
    except Exception as e:
        return _rebase_failed(
            worktree, base, branch, pushed, remote_sha, rec, stash_before, pre_head, onto_sha, _err_text(e)
        )

    # Post-rebase: HEAD has been rewritten, so nothing here may report a plain skip.
    try:
        unmerged = git.run_git_command(["ls-files", "-u"], cwd=worktree).strip()
        new_autostash = _new_autostash_entries(worktree, stash_before, pre_head)
        new_head = git.get_head_sha(worktree)

        if unmerged or new_autostash:
            if new_autostash:
                ref = _stash_ref_for(worktree, new_autostash[0])
                reason = (
                    "autostash did not re-apply cleanly; your changes are in autostash "
                    f"entry {ref} (commit {new_autostash[0]})"
                )
            else:
                reason = "autostash did not re-apply cleanly; no stash entry was found"
            if pushed and remote_sha is not None:
                write_lease_record(worktree, branch, remote_sha, new_head, base)
                reason += f"; branch was rebased locally, remote still at {remote_sha}"
                return FreshenResult("stop", reason, base, branch, remote_sha)
            return FreshenResult("stop", reason, base, None, None)

        if pushed and remote_sha is not None:
            write_lease_record(worktree, branch, remote_sha, new_head, base)
            return FreshenResult("rebased", f"rebased onto origin/{base}", base, branch, remote_sha)
        return FreshenResult("rebased", f"rebased onto origin/{base}", base, None, None)
    except Exception as e:
        return FreshenResult(
            "stop",
            f"internal error after rebase: {_err_text(e)}",
            base,
            branch if pushed else None,
            remote_sha if pushed else None,
        )


def freshen_line(result: FreshenResult) -> str:
    if result.action == "skipped":
        return f"FRESHEN: skipped ({result.reason})"
    return f"FRESHEN: {result.action} ({result.reason})"
