"""
Check files: the files that decide how the checks run (a justfile, a Makefile, a test config, the CI workflows, and
the file a configured check, install, pre-merge or test command names). A merge repair that changes one of them is not trusted on its own.

`ask` puts one must_ask card to the person, with the change to those files. `settle` reads the answer when the
stage is entered again. An approval counts for the head it was asked about only; anything other than a clear
approval undoes the repair's change to the check files, commits the undo, and stops the flow as `protected`.
Undo touches only the check files that a repair round changed (and the copy a round renamed one to). The rest
of the repair, and anything merged in from main or hand-committed, stays on the branch.

The state lives in the merge repair record (`check_files`): "waiting" while the card is open, "allowed" or
"undone" once it is settled.
"""

import fnmatch
import os
import shlex
from typing import Any, Dict, List, Optional, Sequence, Tuple

from scripts.flow3 import gitops, questions, record, repair_record
from scripts.flow3.context import Ctx
from scripts.flow3.types import FlowStop, StageResult

STAGE = "merge_repair"
CARD = "merge-check-files"
UNDO = "undo"
ALLOW = "allow"
DIFF_LINE_LIMIT = 400
WORKFLOW_PREFIX = ".github/workflows/"

# Matched against the file's name, in any folder.
NAME_PATTERNS = (
    "justfile", ".justfile", "Makefile", "conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml",
    "ruff.toml", ".ruff.toml", "mypy.ini", ".coveragerc", "noxfile.py", "package.json", "tsconfig*.json",
    "biome.json", ".eslintrc*", "eslint.config.*", "vitest.config.*", "vite.config.*", "jest.config.*",
    "playwright.config.*",
)


def _is_check_name(path: str) -> bool:
    if path.startswith(WORKFLOW_PREFIX):
        return True
    base = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(base, pattern) for pattern in NAME_PATTERNS)


def _command_list(cfg: Any) -> List[str]:
    """Every command that decides how the checks, the install, pre-merge and the tests run."""
    commands: List[str] = [str(getattr(cfg, "check_fast", "") or ""), str(getattr(cfg, "check_full", "") or ""),
                           str(getattr(cfg, "install", "") or "")]
    commands += [str(c or "") for c in (getattr(cfg, "pre_merge", None) or [])]
    tests = getattr(cfg, "check_tests", "") or ""
    commands.append(str(tests))
    for pair in (getattr(cfg, "check_tests_by_pattern", None) or []):
        commands.append(str(pair[1] or ""))
    return commands


def _command_tokens(cfg: Any) -> List[str]:
    """The words of the repo's check, install, pre-merge and test commands (each one a possible file name)."""
    out: List[str] = []
    for command in _command_list(cfg):
        try:
            words = shlex.split(command)
        except ValueError:
            words = command.split()
        for word in words:
            word = word[2:] if word.startswith("./") else word
            if word and not (word.startswith("{") and word.endswith("}")):
                out.append(word)
    return out


def changed(paths: Sequence[str], cfg: Any) -> List[str]:
    """
    The paths, in the order given, that control the checks: by name, by the workflows folder, or named in a check,
    install, pre-merge or test command.
    """
    named = _command_tokens(cfg)
    out: List[str] = []
    for path in paths:
        if _is_check_name(path) or any(path == t or path.endswith("/" + t) for t in named):
            if path not in out:
                out.append(path)
    return out


def _state(ctx: Ctx) -> Dict[str, Any]:
    return repair_record.load(ctx.flow)["check_files"]


def _save_state(ctx: Ctx, state: str, files: List[str], head: str) -> None:
    repair_record.save(ctx.flow, check_files={"files": list(files), "state": state, "head": head})


def _diff_text(ctx: Ctx, base: str, head: str, files: List[str]) -> str:
    text = gitops.git(["diff", base, head, "--"] + list(files), ctx.worktree)
    lines = text.splitlines()
    shown = lines[:DIFF_LINE_LIMIT]
    if len(lines) > DIFF_LINE_LIMIT:
        shown.append("... cut at %d lines. To see all of it, run: git diff %s %s -- %s"
                     % (DIFF_LINE_LIMIT, base, head, " ".join(files)))
    return "\n".join(shown)


def ask(ctx: Ctx, files: List[str]) -> StageResult:
    """Save `waiting` and the head it is about, then put the one must_ask card to the person."""
    head = gitops.head_sha(ctx.worktree)
    _save_state(ctx, "waiting", files, head)
    base = repair_record.load(ctx.flow)["approved_head"] or head
    names = ", ".join(files)
    question = {
        "id": CARD,
        "question": "The repair changed %s, which decide how the checks run. Should flow3 keep that change?" % names,
        "context": "The full check failed at merge and a fixer repaired it. The repair edited a check file. "
                   "Here is that change:\n\n" + _diff_text(ctx, base, head, files),
        "options": [
            {"id": UNDO, "label": "Undo the change to the check files",
             "consequence": "Only the named check files go back to how they were before the repair. The repair's "
                            "other changes stay on the branch. The undo is committed, the flow stops as protected, "
                            "and nothing merges."},
            {"id": ALLOW, "label": "Allow the change",
             "consequence": "The repair stays and its change to the check files is trusted for this head only. A later "
                            "repair that changes a check file asks again."},
        ],
        "recommended": UNDO, "kind": "risk", "reversible": True, "must_ask": True,
        "risk": "A change to a check file can make a check pass without the code being fixed.",
        "outcome": "The checks are only changed by a person who has seen the change.",
        "themes": ["merge-repair", "check-files"],
    }
    _auto, cards = questions.resolve(ctx, STAGE, [question])
    record.journal(ctx.flow, "A merge repair changed check files (%s). Asked you whether to keep the change." % names)
    if not cards:  # a must_ask card always reaches the human; this is only a guard
        raise FlowStop("protected", "the merge repair changed check files (%s) and no question could be asked" % names)
    return StageResult("needs_human", {})


def _content(ctx: Ctx, rev: str, path: str) -> Optional[str]:
    """The blob id of `path` at `rev`, or None when the path is absent there."""
    rc, out, _ = gitops._git_rc(["rev-parse", "-q", "--verify", "%s:%s" % (rev, path)], ctx.worktree)
    return out.strip() if rc == 0 else None


def _rename_partners(ctx: Ctx, pre: str, post: str, flagged: set) -> List[str]:
    """The new names a round gave to flagged files (a rename), so the undo can remove the renamed copy too."""
    rc, out, _ = gitops._git_rc(["diff", "--name-status", "-M", pre, post], ctx.worktree)
    if rc != 0:
        return []
    partners: List[str] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[0].startswith("R") and parts[1] in flagged:
            partners.append(parts[2])
    return partners


def _undo_plan(ctx: Ctx, files: List[str]) -> Dict[str, List[Tuple[str, str]]]:
    """
    Each path to undo -> the (pre, post) of every repair round that changed it, in round order. A round that renamed
    a flagged file gives its new name too, so the renamed copy is removed.
    """
    plan: Dict[str, List[Tuple[str, str]]] = {}
    for row in repair_record.load(ctx.flow)["rounds"]:
        if not row["pre"] or not row["post"]:
            continue
        names = set(repair_record.round_files(ctx, row["n"]))
        hit = [f for f in files if f in names]
        if not hit:
            continue
        for path in dict.fromkeys(hit + _rename_partners(ctx, row["pre"], row["post"], set(hit))):
            plan.setdefault(path, []).append((row["pre"], row["post"]))
    return plan


def _unbroken(ctx: Ctx, path: str, spans: List[Tuple[str, str]]) -> bool:
    """True when no commit between the rounds changed `path`: each round began where the one before it ended."""
    return all(_content(ctx, spans[i + 1][0], path) == _content(ctx, spans[i][1], path)
               for i in range(len(spans) - 1))


def _undo(ctx: Ctx, files: List[str]) -> Tuple[List[str], List[str]]:
    """
    Put back the check files the rounds changed, and commit only those paths. Only the asked-about files are touched,
    never other work. A path is left alone (and reported as protected) when HEAD differs from the last round's end, or
    when anything else (a hand commit, a merge of main) changed it between two rounds. Returns (undone, protected).
    Safe to run again: a path already at its first `pre` content is skipped, and nothing is committed when nothing
    changed.
    """
    undone: List[str] = []
    protected: List[str] = []
    for path, spans in _undo_plan(ctx, files).items():
        pre, post = spans[0][0], spans[-1][1]
        head_content = _content(ctx, "HEAD", path)
        if head_content == _content(ctx, pre, path):
            continue
        if head_content != _content(ctx, post, path) or not _unbroken(ctx, path, spans):
            protected.append(path)
            continue
        if _content(ctx, pre, path) is None:
            # Tracked at HEAD, so `git add -A -- path` stages the deletion of the file removed here.
            if os.path.lexists(os.path.join(str(ctx.worktree), path)):
                os.remove(os.path.join(str(ctx.worktree), path))
        else:
            gitops.git(["checkout", pre, "--", path], ctx.worktree)
        undone.append(path)
    if undone:
        gitops.commit_all(ctx.worktree, "flow3 #%d: undo the repair's change to check files (%s)"
                          % (ctx.issue, ", ".join(undone)), paths=undone, hooks=ctx.cfg.commit_hooks)
    return undone, protected


def settle(ctx: Ctx) -> None:
    """Read the person's answer. Allowed: save `allowed` for the head asked about. Anything else: undo, then stop.

    Does nothing when no question is waiting. When the card is still unanswered, it stays `waiting`: the caller
    must not go on until the state is `allowed`.
    """
    state = _state(ctx)
    if state["state"] != "waiting":
        return
    answer = questions.peek_answers(ctx, STAGE).get(CARD)
    if answer is None:
        return
    files = state["files"]
    if answer.option_id == ALLOW:
        _save_state(ctx, "allowed", files, state["head"])
        questions.take_answers(ctx, STAGE)
        record.journal(ctx.flow, "Allowed the repair's change to check files (%s) for this head." % ", ".join(files))
        return
    undone, protected = _undo(ctx, files)
    _save_state(ctx, "undone", files, state["head"])
    questions.take_answers(ctx, STAGE)
    said = answer.text or answer.option_id or "(no answer)"
    record.journal(ctx.flow, "Undid the repair's change to check files (%s)." % (", ".join(undone) or "none"))
    left = ""
    if protected:
        left = " Left alone because the branch changed them after the repair, so undo them by hand: %s." % (
            ", ".join(protected))
    raise FlowStop("protected", "the merge repair changed check files (%s) and they were not approved; the person said: "
                                "\"%s\".%s" % (", ".join(files), said, left))
