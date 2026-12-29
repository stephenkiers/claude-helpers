"""The merge repair record: what the full check failed on, what the fixer rounds changed, and the view shown to the person.

Everything is kept under the flow data key `merge_repair`. A round is started (and saved with its `pre` commit) before
the fixer runs, so a round that was killed still counts against MAX_ROUNDS.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

from scripts.flow3 import gitops
from scripts.flow3.paths import is_test_path
from scripts.flow3.state import FlowDir

KEY = "merge_repair"
MAX_ROUNDS = 2
DIFF_LINE_LIMIT = 400

HEADLINE = "NOT MERGED. You chose merge, the full check failed, and a fixer repaired it. Choose again."
NO_CHANGE_NOTE = "Nothing was changed: the check passed when it ran again."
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


def view(flow: FlowDir, worktree: Path, cfg: Any) -> Optional[Dict[str, Any]]:
    """What the merge gate and Tower show after a repair; None unless the phase is `repaired`."""
    rec = load(flow)
    if rec["phase"] != "repaired":
        return None
    approved = rec["approved_head"]
    head = approved
    for row in rec["rounds"]:
        if row["post"]:
            head = row["post"]

    all_lines = _clean(gitops.diff(worktree, approved, head)).splitlines()
    truncated = len(all_lines) > DIFF_LINE_LIMIT
    diff = "\n".join(all_lines[:DIFF_LINE_LIMIT])
    diff_command = "git diff %s %s" % (approved, head)

    repair_files = sorted(set(gitops.diff_names(worktree, approved, head)))
    branch_files = set(gitops.diff_names(worktree, "origin/" + cfg.base, approved))
    outside = [f for f in repair_files if f not in branch_files]
    test_edits = [f for f in repair_files if is_test_path(f) and _existed_at(worktree, approved, f)]

    headline = HEADLINE
    if head == approved:
        headline = "%s %s" % (HEADLINE, NO_CHANGE_NOTE)

    return {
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
    out.append("Protected files: %s (%s)" % (check.get("state") or "empty", ", ".join(check.get("files") or []) or "none"))
    out.append("")
    out.append(NO_REVIEW_NOTE)
    out.append(NEXT_MERGE_NOTE)
    out.append(SEND_BACK_NOTE)
    return out
