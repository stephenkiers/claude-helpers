"""The merge repair record: what the full check failed on, what the fixer rounds changed, and the view shown to the person.

Everything is kept under the flow data key `merge_repair`. A round is started (and saved with its `pre` commit) before
the fixer runs, so a round that was killed still counts against MAX_ROUNDS.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from scripts.flow3 import gitops
from scripts.flow3.paths import is_test_path
from scripts.flow3.state import FlowDir

KEY = "merge_repair"
MAX_ROUNDS = 2
DIFF_LINE_LIMIT = 400

HEADLINE_START = "NOT MERGED. You chose merge and the full check failed."
HEADLINE_END = "Choose again."
FIXED_NOTE = "A fixer repaired it."
MAIN_MERGED_NOTE = "No fixer changed anything. Main was merged in and the check now passes."
HAND_NOTE = "No fixer changed anything. The check passes after commits made by hand."
NO_CHANGE_NOTE = "Nothing was changed: the check passed when it ran again."
SYNC_NOTE = "Main was merged into the branch during the repair; what main brought in is not shown."
NO_REVIEW_NOTE = "No review round looked at the repair."
NEXT_MERGE_NOTE = "The next merge runs the full check again."
SEND_BACK_NOTE = "You can send the ticket back."

_CHECK_STATES = ("empty", "waiting", "allowed", "undone")


def _default_check_files() -> Dict[str, Any]:
    return {"files": [], "state": "empty", "head": ""}


def _defaults() -> Dict[str, Any]:
    return {
        "approved_head": "", "what_failed": "", "tried": [], "output_path": "", "phase": "",
        "files": [], "unnameable": [], "base_sha": "", "comparison": None, "rounds": [],
        "rerun_done": False, "hold_recorded": False, "check_files": _default_check_files(),
        "repaired_head": "",  # HEAD when the repair ended green; the commit the next merge decision is made at
        "synced_head": "",  # HEAD after a base-red resume merged main in; "" when it never did
    }


def load(flow: FlowDir) -> Dict[str, Any]:
    """The whole repair record, every field present (defaults filled in)."""
    stored = flow.data(KEY)
    rec = _defaults()
    rec.update({k: v for k, v in stored.items() if k in rec})
    rounds_raw = rec["rounds"]
    rec["rounds"] = [
        {"n": int(r.get("n") or 0), "pre": str(r.get("pre") or ""), "post": str(r.get("post") or ""),
         "judged": bool(r.get("judged")), "result": str(r.get("result") or "")}
        for r in (rounds_raw if isinstance(rounds_raw, list) else []) if isinstance(r, dict)
    ]
    check = rec["check_files"] if isinstance(rec["check_files"], dict) else {}
    state = str(check.get("state") or "empty")
    rec["check_files"] = {
        "files": [str(f) for f in (check.get("files") or [])],
        "state": state if state in _CHECK_STATES else "empty",
        "head": str(check.get("head") or ""),
    }
    return rec


def save(flow: FlowDir, **fields: Any) -> None:
    """Write the given fields into the repair record, keeping the rest."""
    rec = load(flow)
    for key, value in fields.items():
        if key not in _defaults():
            raise KeyError("not a repair record field: %s" % key)
        rec[key] = value
    flow.set_data(KEY, rec)


def start(flow: FlowDir, approved_head: str, what_failed: str, tried: List[str], output_path: str) -> None:
    """Begin a repair for a merge decision made at `approved_head`: no rounds yet, phase `repair`."""
    rec = _defaults()
    rec.update({"approved_head": approved_head, "what_failed": what_failed, "tried": list(tried),
                "output_path": output_path, "phase": "repair"})
    flow.set_data(KEY, rec)


def begin_round(flow: FlowDir, pre: str) -> int:
    """Record a round that is about to start, with its `pre` commit. Returns the round number."""
    rec = load(flow)
    n = len(rec["rounds"]) + 1
    rec["rounds"].append({"n": n, "pre": pre, "post": "", "judged": False, "result": ""})
    flow.set_data(KEY, rec)
    return n


def end_round(flow: FlowDir, n: int, post: str, result: str) -> None:
    """Record the commit a round finished on and its result."""
    rec = load(flow)
    for row in rec["rounds"]:
        if row["n"] == n:
            row["post"] = post
            row["result"] = result
            break
    else:
        raise KeyError("no repair round %d" % n)
    flow.set_data(KEY, rec)


def mark_judged(flow: FlowDir, n: int) -> None:
    """Note that the round's result has been judged."""
    rec = load(flow)
    for row in rec["rounds"]:
        if row["n"] == n:
            row["judged"] = True
            break
    else:
        raise KeyError("no repair round %d" % n)
    flow.set_data(KEY, rec)


def rounds_left(flow: FlowDir) -> int:
    """Rounds still allowed: MAX_ROUNDS minus the rounds started (killed rounds count)."""
    return max(0, MAX_ROUNDS - len(load(flow)["rounds"]))


def round_files(ctx: Any, n: int) -> List[str]:
    """The files round `n` changed, from its `pre` commit to its `post` commit. Empty when it made no commit."""
    for row in load(ctx.flow)["rounds"]:
        if row["n"] == n:
            if not row["pre"] or not row["post"]:
                return []
            return gitops.diff_names(ctx.worktree, row["pre"], row["post"], renames=False)
    raise KeyError("no repair round %d" % n)


def all_round_files(ctx: Any) -> List[str]:
    """Every file any repair round changed (both sides of a rename), in round order, without repeats."""
    out: List[str] = []
    for row in load(ctx.flow)["rounds"]:
        for path in round_files(ctx, row["n"]):
            if path not in out:
                out.append(path)
    return out


def _clean(text: str) -> str:
    """Text with control characters removed; newlines and tabs kept."""
    return "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch) != "Cc")


def _existed_at(worktree: Path, commit: str, path: str) -> bool:
    rc, _, _ = gitops._git_rc(["cat-file", "-e", "%s:%s" % (commit, path)], worktree)
    return rc == 0


def repaired_head(flow: FlowDir) -> str:
    """The commit a finished repair ended on; "" unless the phase is `repaired`."""
    rec = load(flow)
    return str(rec["repaired_head"] or "") if rec["phase"] == "repaired" else ""


def _ranges(worktree: Path, rec: Dict[str, Any], head: str) -> List[Tuple[str, str]]:
    """
    The commit ranges that are the repair's: from the approved head to `head`. When main was merged in, the rounds
    finished before the merge and then everything after it, so what main brought in is left out.
    """
    synced = rec["synced_head"]
    if not synced:
        return [(rec["approved_head"], head)]
    out = [(row["pre"], row["post"]) for row in rec["rounds"]
           if row["pre"] and row["post"] and row["pre"] != row["post"]
           and gitops._git_rc(["merge-base", "--is-ancestor", row["post"], synced], worktree)[0] == 0]
    out.append((synced, head))
    return out


def view(flow: FlowDir, worktree: Path, cfg: Any) -> Optional[Dict[str, Any]]:
    """
    What the merge gate and Tower show after a repair; None unless the phase is `repaired`, and None once the
    worktree has moved past the repaired commit.
    """
    rec = load(flow)
    head = rec["repaired_head"]
    if rec["phase"] != "repaired" or not head:
        return None
    try:
        current = gitops.head_sha(worktree)
    except (gitops.GitError, OSError):
        current = head
    if current != head:
        return None
    approved = rec["approved_head"]
    ranges = _ranges(worktree, rec, head)

    all_lines: List[str] = []
    for frm, to in ranges:
        all_lines.extend(_clean(gitops.diff(worktree, frm, to)).splitlines())
    truncated = len(all_lines) > DIFF_LINE_LIMIT
    diff = "\n".join(all_lines[:DIFF_LINE_LIMIT])
    diff_command = " && ".join("git diff %s %s" % pair for pair in ranges)

    repair_files = sorted({f for frm, to in ranges for f in gitops.diff_names(worktree, frm, to)})
    edited = sorted({f for frm, to in ranges for f in gitops.diff_names(worktree, frm, to, renames=False)})
    branch_files = set(gitops.diff_names(worktree, "origin/" + cfg.base, approved))
    outside = [f for f in repair_files if f not in branch_files]
    before = [approved] + ([rec["synced_head"]] if rec["synced_head"] else [])
    test_edits = [f for f in edited if is_test_path(f) and any(_existed_at(worktree, c, f) for c in before)]

    if head == approved:
        note = NO_CHANGE_NOTE
    elif any(row["pre"] and row["post"] and row["pre"] != row["post"] for row in rec["rounds"]):
        note = FIXED_NOTE
    elif rec["synced_head"] and rec["synced_head"] != approved:
        note = MAIN_MERGED_NOTE
    else:
        note = HAND_NOTE
    headline = " ".join([HEADLINE_START, note, HEADLINE_END])

    return {
        "main_merged_in": bool(rec["synced_head"]),
        "headline": headline,
        "what_failed": rec["what_failed"],
        "comparison": rec["comparison"],
        "rounds": rec["rounds"],
        "diff": diff,
        "diff_truncated": truncated,
        "diff_command": diff_command,
        "test_edits": test_edits,
        "outside_files": outside,
        "check_files": rec["check_files"],
    }


def lines(view: Dict[str, Any]) -> List[str]:
    """The view as plain text lines, for the merge gate screen and Tower's merge card."""
    out: List[str] = [view["headline"], ""]
    out.append("What failed: %s" % _clean(str(view["what_failed"])))
    comparison = view.get("comparison")
    if isinstance(comparison, dict) and comparison.get("verdict"):
        out.append("Main compared with the branch: %s%s" % (
            comparison["verdict"], (" (%s)" % comparison["reason"]) if comparison.get("reason") else ""))
    out.append("Fixer rounds: %d" % len(view["rounds"]))
    for row in view["rounds"]:
        out.append("  Round %d: %s" % (row["n"], row["result"] or "no result"))
    out.append("")
    if view.get("main_merged_in"):
        out.append(SYNC_NOTE)
    out.append("What the repair changed (%s):" % view["diff_command"])
    out.extend(view["diff"].splitlines() if view["diff"] else ["  (no changes)"])
    if view["diff_truncated"]:
        out.append("... cut at %d lines. To see all of it, run: %s" % (DIFF_LINE_LIMIT, view["diff_command"]))
    out.append("")
    out.append("Existing tests the repair edited:")
    out.extend(["  %s" % f for f in view["test_edits"]] or ["  none"])
    out.append("Files the repair touched outside the branch's own diff:")
    out.extend(["  %s" % f for f in view["outside_files"]] or ["  none"])
    check = view["check_files"]
    names = ", ".join(check.get("files") or [])
    outcome = {"allowed": "allowed by you", "undone": "undone"}.get(check.get("state"), "waiting for your answer")
    out.append("Check files the repair changed: %s" % ("%s (%s)" % (names, outcome) if names else "none"))
    out.append("")
    out.append(NO_REVIEW_NOTE)
    out.append(NEXT_MERGE_NOTE)
    out.append(SEND_BACK_NOTE)
    return out
