"""Plain-English wording for a stop card (#1396).

``describe`` turns a stop's class (and, for a few classes, a recognised shape of its reason) into four short
fields a person can act on: ``headline``, ``what_happened``, ``recommended`` and ``choices``. It is computed when
the stop is read, never stored, so stops already on disk get it too. No model call, no I/O.

The fields never quote the raw reason, a log line, compiler output, a path or an internal id: those stay in the
stop's own ``reason``/``evidence``/``worktree`` fields, which the page shows under a collapsed Details. The one
thing taken from a reason is an issue number (``#123``), which a person can look up. An unknown class gets the
generic wording, never the raw reason.

The wording for a ``check`` stop depends on what its recorded ``tried`` list says the fixers did (read with
``check_attempts.classify``); missing or unreadable facts give the neutral wording. The failing test names are not
part of the four wording fields: they are data in the separate ``failing`` field, bounded and cleaned by
``failing_view``.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .check_attempts import classify
from .types import MAX_FAILING_TESTS, STOP_CLASSES

DRIVER_DIED = "driver-died"
# Every class a stop card can show: the driver's stop classes plus the inbox's dead-driver item.
CLASSES = STOP_CLASSES + (DRIVER_DIED,)

PUT_AWAY = "Put it away if the work is no longer wanted"

_COPY: Dict[str, Dict[str, Any]] = {
    "limit": {
        "headline": "Paused: the model's usage limit was reached",
        "what_happened": "The model provider's usage limit ran out partway through a step. Nothing is wrong with "
                         "the work itself.",
        "recommended": "Resume once the limit has reset.",
        "choices": ["Resume after the limit resets", PUT_AWAY],
    },
    "runner": {
        "headline": "A model call failed",
        "what_happened": "A call to the model failed or came back in a form the flow could not use, more times "
                         "than it retries by itself.",
        "recommended": "Resume. This is usually a one-off; if it stops the same way again, look at Details.",
        "choices": ["Resume", PUT_AWAY],
    },
    "environment": {
        "headline": "Setup failed",
        "what_happened": "Something around the code failed: making the worktree, installing dependencies or "
                         "filing a ticket. The work itself was not judged.",
        "recommended": "Fix the setup problem shown in Details, then resume.",
        "choices": ["Fix the setup, then resume", PUT_AWAY],
    },
    "conflict": {
        "headline": "The branch conflicts with main",
        "what_happened": "Bringing the branch up to date with main hit conflicts the flow could not settle on its "
                         "own.",
        "recommended": "Resolve the conflicts in the worktree and commit, then resume.",
        "choices": ["Resolve the conflicts by hand, then resume", PUT_AWAY],
    },
    "check": {
        "headline": "A check failed",
        "what_happened": "A check failed, so this ticket stopped.",
        "recommended": "Open Details to see what fails, fix it in the worktree and commit, then resume. A resume runs "
                       "the check again, so a real failure stops it here again until it is fixed.",
        "choices": ["Fix it by hand and commit, then resume", "Resume to run the check again", PUT_AWAY],
    },
    "implement": {
        "headline": "The implementer could not finish",
        "what_happened": "The agent writing the code could not complete part of the plan.",
        "recommended": "Open Details to see which part, finish it by hand and commit, then resume.",
        "choices": ["Finish it by hand, then resume", "Resume to try again", PUT_AWAY],
    },
    "permission": {
        "headline": "An action was not allowed",
        "what_happened": "A step tried to do something its permissions do not allow, so it stopped instead.",
        "recommended": "Check in Details what was refused. Do it by hand if it is safe, then resume.",
        "choices": ["Do it by hand, then resume", PUT_AWAY],
    },
    "protected": {
        "headline": "A protected file was changed",
        "what_happened": "The work changed a file the flow may not change on its own, such as an existing test. "
                         "It stopped so a person can judge the change.",
        "recommended": "Look at the change in the worktree. Keep it or undo it by hand and commit, then resume.",
        "choices": ["Keep the change, then resume", "Undo the change, then resume", PUT_AWAY],
    },
    "base-red": {
        "headline": "Main is failing its own check",
        "what_happened": "The default branch fails its own check, not this ticket's changes. flow3 has paused this "
                         "ticket, and it stays paused until main is green.",
        "recommended": "Get main green first. A resume after that goes on.",
        "choices": ["Fix main, then resume", PUT_AWAY],
    },
    "budget": {
        "headline": "Spending reached its ceiling",
        "what_happened": "This ticket has spent as much on model calls as its ceiling allows.",
        "recommended": "Decide whether the ticket is worth more spend. If it is, raise this ticket's limit, then "
                       "resume; resuming alone does not raise it.",
        "choices": ["Raise this ticket's limit, then resume", "Finish it by hand", PUT_AWAY],
    },
    "merge-contended": {
        "headline": "Main kept moving during the merge",
        "what_happened": "Other merges landed while this one was being checked, more times than the flow retries.",
        "recommended": "Resume when main is quieter.",
        "choices": ["Resume", PUT_AWAY],
    },
    "merge": {
        "headline": "The merge did not go through",
        "what_happened": "The merge step could not merge the pull request or could not confirm that it merged.",
        "recommended": "Open Details to see what the merge said, sort it out, then resume.",
        "choices": ["Fix the cause, then resume", PUT_AWAY],
    },
    "dependency": {
        "headline": "Waiting on another ticket",
        "what_happened": "This ticket depends on another ticket that is not merged yet.",
        "recommended": "Resume once the other ticket is merged.",
        "choices": ["Resume after the other ticket merges", PUT_AWAY],
    },
    "config": {
        "headline": "The repo's flow settings need fixing",
        "what_happened": "A setting in the repo's flow.yaml could not be used.",
        "recommended": "Fix the setting (`flow3 doctor` shows what is wrong), then resume.",
        "choices": ["Fix the settings, then resume", PUT_AWAY],
    },
    "human": {
        "headline": "Waiting on you",
        "what_happened": "The flow reached a point that needs a person's decision or hands.",
        "recommended": "Open Details to see what it asks, do that, then resume.",
        "choices": ["Do what it asks, then resume", PUT_AWAY],
    },
    "held": {
        "headline": "Held on purpose",
        "what_happened": "Someone put a hold on this ticket, so it stopped at a safe point.",
        "recommended": "Release the hold when you want it to continue.",
        "choices": ["Release the hold", PUT_AWAY],
    },
    "not_fit": {
        "headline": "Not for flow3",
        "what_happened": "The suitability check judged this ticket to be something flow3 should not run, such as an "
                         "experiment, an investigation or a human action.",
        "recommended": "Run it anyway if you disagree with the check, or remove it from Tower.",
        "choices": ["Run it anyway", "Remove it"],
    },
    "split": {
        "headline": "Split into smaller tickets",
        "what_happened": "This ticket was split; its sub-tickets carry the work.",
        "recommended": "Nothing to do here. Follow the sub-tickets.",
        "choices": [],
    },
    DRIVER_DIED: {
        "headline": "The flow's process stopped unexpectedly",
        "what_happened": "The program running this ticket exited without recording a stop, for example after a "
                         "crash, a restart or the machine sleeping.",
        "recommended": "Resume to start it again from its last saved point.",
        "choices": ["Resume", PUT_AWAY],
    },
}

GENERIC: Dict[str, Any] = {
    "headline": "This ticket stopped",
    "what_happened": "The flow stopped for a reason Tower has no plain wording for yet.",
    "recommended": "Open Details to see why, then resume or put it away.",
    "choices": ["Resume", PUT_AWAY],
}

FAILING_SHOWN = 5
FAILING_NAME_MAX = 100

# Wording for a check stop whose recorded `tried` says what the fixers did. Only fixed text is used.
_CHECK_NONE_WHAT = "A check failed and no automatic fix was tried for this failure."
_CHECK_NO_FIXER_WHAT = "A check failed and no fixer could be started for this failure."
_CHECK_JUDGE_WHAT = "The automatic fixes that were tried did not clear the failure."
_CHECK_STILL_FAILS = "The check still fails"
_CHECK_FIXERS_AGAIN = "Resume to let the fixers try again"
_CHECK_JUDGE_AGAIN = "Resume to try again"


def _rounds_what(n: int) -> str:
    if n == 1:
        return "The check still fails after 1 automatic fix round."
    return "The check still fails after %d automatic fix rounds." % n


_ALREADY_MERGED_RE = re.compile(r"\balready merged\b", re.I)

# Recognised shapes of a reason that deserve more specific wording than the class alone. Only fixed text is used.
# What a blocked step's reason starts with (`heal.BLOCKED_NEEDS` names the need). Anchored at the start, so a worker's
# own words, which the reason quotes at its end, can never pick the wording.
_BLOCKED = r"^the \S+ cannot finish from here: it needs "

# A stage's question-round cap (`work.question_cap_stop`): a plain resume asks the open questions.
_KEPT_ASKING_RE = re.compile(r"kept (?:asking|raising) questions", re.I)
_KEPT_ASKING = {
    "headline": "The agent kept asking questions",
    "what_happened": "One part of the work reached its limit of question rounds with questions still open.",
    "recommended": "Resume; flow3 asks you the open questions before it goes on.",
    "choices": ["Resume and answer them", PUT_AWAY],
}

# (class, pattern over the reason, wording, id). The first match wins; `special_id` gives the id to `stop_card`.
_SPECIAL = (
    ("implement", re.compile(_BLOCKED + r"a command run, which it cannot do"), {
        "headline": "A step needs a command the agent cannot run",
        "what_happened": "A step of the plan can only be finished by running a command, and the agent that builds the "
                         "code is not allowed to run any.",
        "recommended": "Resume with a note that drops or moves that step; the setup is not at fault.",
        "choices": ["Resume with a note", PUT_AWAY + ", then plan it again"],
    }, "blocked-shell"),
    ("implement", re.compile(_BLOCKED + r"a change in a file it may not edit"), {
        "headline": "The agent needs a change in a file it may not edit",
        "what_happened": "The work needs a change in a file that is closed to the agent, so it stopped before "
                         "changing it.",
        "recommended": "Make that change by hand in the worktree and commit it, then resume. A plain resume is refused "
                       "until something there changes.",
        "choices": ["Change it by hand, then resume", "Release the spec files and resume, when that is offered",
                    PUT_AWAY],
    }, "blocked-other-file"),
    ("environment", re.compile(_BLOCKED + r"a change to the environment"), {
        "headline": "The ticket needs a tool or setting that is missing",
        "what_happened": "The work needs a tool, a dependency or a setting that this machine does not have.",
        "recommended": "Set it up on this machine, recheck if wanted, then resume.",
        "choices": ["Set it up, then resume", PUT_AWAY],
    }, "blocked-environment"),
    ("implement", re.compile(r"asked questions while editing existing tests", re.I), {
        "headline": "The implementer has questions about changing tests",
        "what_happened": "While changing existing tests, the agent asked questions instead of finishing. Changing "
                         "tests needs a person's say.",
        "recommended": "Resume; flow3 runs the test changes again and asks you any questions as cards.",
        "choices": ["Resume", PUT_AWAY],
    }, "test-edit-questions"),
    ("implement", _KEPT_ASKING_RE, _KEPT_ASKING, "kept-asking"),
    ("conflict", _KEPT_ASKING_RE, _KEPT_ASKING, "kept-asking"),
    ("implement", re.compile(r"is not committed|no commit in the worktree changes", re.I), {
        "headline": "A hand edit is not committed",
        "what_happened": "A part handed to a person is waiting for its change to be committed in the worktree.",
        "recommended": "Commit the change in the worktree, then resume.",
        "choices": ["Commit it, then resume", PUT_AWAY],
    }, "hand-edit-uncommitted"),
    ("human", re.compile(r"uncommitted changes", re.I), {
        "headline": "The worktree has uncommitted changes",
        "what_happened": "There are changes in the worktree that are not committed, so the flow will not carry on "
                         "over them.",
        "recommended": "Commit them if they belong to this ticket, or remove them, then resume.",
        "choices": ["Commit them and resume", "Remove them by hand, then resume", PUT_AWAY],
    }, "dirty-worktree"),
    ("merge", _ALREADY_MERGED_RE, {
        "headline": "Already merged",
        "what_happened": "The pull request was merged outside the flow.",
        "recommended": "Put it away; there is nothing left to do.",
        "choices": ["Put it away"],
    }, "already-merged"),
)

_ISSUE_RE = re.compile(r"depends on #(\d+)")


def _special(cls: str, reason: str) -> Optional[Tuple[Mapping[str, Any], str]]:
    for special_cls, pattern, override, name in _SPECIAL:
        if cls == special_cls and pattern.search(reason):
            return override, name
    return None


def special_id(cls: Optional[str], reason: Optional[str] = "") -> Optional[str]:
    """The id of the known shape this reason has within its class (``dirty-worktree``, ``kept-asking``); else None."""
    special = _special(str(cls or ""), str(reason or ""))
    return special[1] if special is not None else None


def split_unsigned(count: int) -> Dict[str, Any]:
    """The card for a split ticket that is shown only because ``count`` issues it found still wait for a yes."""
    many = "%d issues wait" % count if count != 1 else "1 issue waits"
    return {
        "headline": "%s for your yes" % many,
        "what_happened": "This ticket was split into smaller ones, which carry its work. flow3 also found %s outside "
                         "it and has filed nothing yet." % ("problems" if count != 1 else "a problem"),
        "recommended": "Say what happens to each one. Nothing else is left to do on this ticket.",
        "choices": ["File it, now or for later", "Leave it"],
    }


def describe(cls: Optional[str], reason: Optional[str] = "") -> Dict[str, Any]:
    """The card wording for one stop: ``headline``, ``what_happened``, ``recommended``, ``choices`` (a list).

    ``reason`` only picks a more specific wording for a few known shapes; it is never copied into the result,
    except a dependency's issue number. An unknown or empty class gets the generic wording.
    """
    key = str(cls or "")
    base = _COPY.get(key, GENERIC)
    out: Dict[str, Any] = {k: (list(v) if isinstance(v, list) else v) for k, v in base.items()}
    text = str(reason or "")
    special = _special(key, text)
    if special is not None:
        out.update({k: (list(v) if isinstance(v, list) else v) for k, v in special[0].items()})
    if key == "dependency":
        m = _ISSUE_RE.search(text)
        if m:
            out["headline"] = "Waiting on #%s" % m.group(1)
            out["what_happened"] = "This ticket depends on #%s, which is not merged yet." % m.group(1)
            out["recommended"] = "Resume once #%s is merged." % m.group(1)
    return out


def _clean_name(raw: str) -> str:
    """One failing test name, cleaned for display: no control or format characters, one line, bounded."""
    name = raw
    if "::" in name:
        # The pytest message starts at the first " - " outside [...] after "::"; a parametrised id may hold " - ".
        depth = 0
        for i in range(name.index("::"), len(name)):
            ch = name[i]
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth = max(0, depth - 1)
            elif depth == 0 and name.startswith(" - ", i):
                name = name[:i]
                break
        else:
            # No depth-0 " - " was found. A still-open '[' (an unmatched bracket in a parameter) would hide a message,
            # so cut after the first "] - " instead. A bare " - " here is part of a truncated id, not a message.
            if depth > 0:
                j = name.find("] - ", name.index("::"))
                if j != -1:
                    name = name[:j + 1]
    kept = []
    for ch in name:
        cat = unicodedata.category(ch)
        if cat == "Cc":
            kept.append(" ")
        elif cat != "Cf":
            kept.append(ch)
    name = " ".join("".join(kept).split())
    if len(name) > FAILING_NAME_MAX:
        name = name[:FAILING_NAME_MAX - 1] + "…"
    return name


def failing_view(value: Any) -> Optional[Dict[str, Any]]:
    """The failing test names a check stop named, bounded and cleaned for the card; None when none are usable."""
    if not isinstance(value, (list, tuple)):
        return None
    names: List[str] = []
    for raw in list(value)[:MAX_FAILING_TESTS]:
        if not isinstance(raw, str):
            continue
        name = _clean_name(raw)
        if name and name not in names:
            names.append(name)
    if not names:
        return None
    shown = names[:FAILING_SHOWN]
    more = len(names) - len(shown)
    return {"names": shown, "more": more, "at_least": more > 0 and len(value) >= MAX_FAILING_TESTS}


def describe_stop(stop: Mapping[str, Any]) -> Dict[str, Any]:
    """The card wording for a raw stop (``cls``, ``reason``, ``tried``, ``failing_tests``).

    A ``check`` stop's wording follows what its ``tried`` list says the fixers did; its failing test names go in a
    ``failing`` key, only when there are usable ones. Every other class gets ``describe(cls, reason)``.
    """
    cls = str(stop.get("cls") or "")
    reason = stop.get("reason")
    if cls != "check":
        return describe(cls, reason)
    out = describe(cls, reason)
    attempts = classify(stop.get("tried"))
    if attempts.kind == "rounds":
        out["headline"] = _CHECK_STILL_FAILS
        out["what_happened"] = _rounds_what(attempts.rounds)
        out["choices"] = _check_choices(_CHECK_FIXERS_AGAIN)
    elif attempts.kind == "judge":
        out["headline"] = _CHECK_STILL_FAILS
        out["what_happened"] = _CHECK_JUDGE_WHAT
        out["choices"] = _check_choices(_CHECK_JUDGE_AGAIN)
    elif attempts.kind == "none":
        out["what_happened"] = _CHECK_NONE_WHAT
    elif attempts.kind == "no_fixer":
        out["what_happened"] = _CHECK_NO_FIXER_WHAT
    failing = failing_view(stop.get("failing_tests"))
    if failing is not None:
        out["failing"] = failing
    return out


def _check_choices(resume: str) -> List[str]:
    return ["Fix it by hand and commit, then resume", resume, PUT_AWAY]


def already_merged(reason: Optional[str]) -> bool:
    """True when a merge stop's reason says the pull request was merged outside the flow."""
    return bool(_ALREADY_MERGED_RE.search(str(reason or "")))


def waiting_on(reason: Optional[str]) -> Optional[int]:
    """The issue a dependency stop waits on, read from its reason; None when it names none."""
    m = _ISSUE_RE.search(str(reason or ""))
    return int(m.group(1)) if m else None


def known_classes() -> List[str]:
    """Every class with its own wording (for tests and docs)."""
    return sorted(_COPY)
