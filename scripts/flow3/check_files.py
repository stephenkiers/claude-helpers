"""
Check files: the files that decide how the checks run (a justfile, a Makefile, a test config, the CI workflows, and
the file a configured check command names). A merge repair that changes one of them is not trusted on its own.

`ask` puts one must_ask card to the person, with the change to those files. `settle` reads the answer when the
stage is entered again. An approval counts for the head it was asked about only; anything other than a clear
approval undoes the repair's change to the check files, commits the undo, and stops the flow as `protected`.

The state lives in the merge repair record (`check_files`): "waiting" while the card is open, "allowed" or
"undone" once it is settled.
"""

import fnmatch
import shlex
from typing import Any, Dict, List, Sequence

from scripts.flow3 import gitops, heal, questions, record, repair_record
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


def _command_tokens(cfg: Any) -> List[str]:
    """The words of the repo's configured check commands (each one a possible file name)."""
    out: List[str] = []
    for attr in ("check_fast", "check_full", "check_base"):
        command = str(getattr(cfg, attr, "") or "")
        try:
            words = shlex.split(command)
        except ValueError:
            words = command.split()
        for word in words:
            word = word[2:] if word.startswith("./") else word
            if word:
                out.append(word)
    return out


def changed(paths: Sequence[str], cfg: Any) -> List[str]:
    """The paths, in the order given, that control the checks: by name, by the workflows folder, or named in a check command."""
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
            {"id": UNDO, "label": "Undo the repair",
             "consequence": "The check files go back to how they were before the repair. The undo is committed and "
                            "the flow stops as protected. Nothing merges."},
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


def _first_check_round(ctx: Ctx, files: List[str]) -> str:
    """The `pre` commit of the first repair round that changed a check file; the approved head when none did."""
    for row in repair_record.load(ctx.flow)["rounds"]:
        if set(repair_record.round_files(ctx, row["n"])) & set(files):
            return row["pre"]
    return repair_record.load(ctx.flow)["approved_head"]


def _undo(ctx: Ctx, files: List[str], pre: str) -> None:
    """Put the tree back to `pre` and commit that. Files the repair added are removed."""
    for path in gitops.diff_names(ctx.worktree, pre, "HEAD"):
        if heal.in_head(ctx.worktree, path, rev=pre):
            gitops.git(["checkout", pre, "--", path], ctx.worktree)
        else:
            gitops.git(["rm", "-q", "-f", "--", path], ctx.worktree)
    gitops.commit_all(ctx.worktree, "flow3 #%d: undo the repair's change to check files (%s)"
                      % (ctx.issue, ", ".join(files)))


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
    questions.take_answers(ctx, STAGE)
    files = state["files"]
    if answer.option_id == ALLOW:
        _save_state(ctx, "allowed", files, state["head"])
        record.journal(ctx.flow, "Allowed the repair's change to check files (%s) for this head." % ", ".join(files))
        return
    pre = _first_check_round(ctx, files)
    _undo(ctx, files, pre)
    _save_state(ctx, "undone", files, state["head"])
    said = answer.text or answer.option_id or "(no answer)"
    record.journal(ctx.flow, "Undid the repair's change to check files (%s)." % ", ".join(files))
    raise FlowStop("protected", "the merge repair changed check files (%s) and they were not approved; the person said: "
                                "\"%s\"" % (", ".join(files), said))
