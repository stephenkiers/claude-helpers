"""
The Flow v3 command line. Every command here is a thin wrapper: the work is in engine, driver, inbox
and the stage modules. Usage is in docs/v3/USING.md.

Exit codes: 0 fine, 1 a refused or bad command (one stderr line), 2 the flow stopped (stop screen shown).

Issue commands find the flow by issue number: `--repo NAME` if given, else the repo of the current
directory (or `--repo-root`), else the only flow with that number.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Tuple

from scripts.flow3 import awake, detach, driver as driver_mod, engine, epic, hold, human_steps, inbox, record, repoconfig, voice
from scripts.flow3 import mainsweep, mustdo, principles, questions, scratch, ticket_metrics, tickets, tower_view, watch
from scripts.flow3 import agents, budget_raise, gitops, put_away, recheck, shutdown, signoff, stop_note, suitability
from scripts.flow3 import repair_record
from scripts.flow3 import profile as profile_mod
from scripts.flow3 import stages as stages_mod
from scripts.flow3.engine import FlowBusy, MERGE_COMMAND_ROLES
from scripts.flow3.gitops import GitError
from scripts.flow3.inbox import DRIVER
from scripts.flow3.provider import ProviderError
from scripts.flow3.paths import flow_home
from scripts.flow3.repoconfig import ConfigError
from scripts.flow3.state import FlowDir
from scripts.flow3.tower_live import age_secs, tower_live
from scripts.workflow.fsutil import LockHeld, nonblocking_flock, read_json_object
from scripts.flow3.types import Event, FlowStop

BuildCtx = Callable[[FlowDir], Any]
# merged-elsewhere: exit code for a flow left in place, and how hard to try for the run lock.
MERGED_ELSEWHERE_LEFT = 3
LOCK_TRIES = 3
LOCK_RETRY_SECS = 0.5
RELEASE_WAIT_TRIES = 20  # about 10s for a driver that is just parking a held flow
SHUTDOWN_POLL_SECS = 5.0
SHUTDOWN_REPEAT_SECS = 60.0  # reprint an unchanged shutdown report this often, so the times stay current


class CliError(Exception):
    """A refused or malformed command: printed as one line on stderr, exit 1."""


def _default_ctx(flow: FlowDir) -> Any:
    from scripts.flow3 import context  # lazy: the context pulls in the provider and repo config
    return context.build(flow)


@contextlib.contextmanager
def _flow_priority(flow: FlowDir) -> Iterator[None]:
    """Set FLOW3_PRIORITY for the body, from the environment or the ticket registry.

    Env wins when non-blank; else the registry priority (30 when absent), as a number. The prior value is
    restored, or removed, on exit. Any failure reading the flow or the registry yields with the
    environment unchanged. A non-blank env value is passed through without checking it.
    If the flow or registry cannot be read, priority falls back to unset with a one-line stderr warning.
    """
    before = os.environ.get("FLOW3_PRIORITY")
    if before and before.strip():
        priority = before
    else:
        try:
            repo, issue = flow.get("repo"), int(flow.get("issue"))
            if not isinstance(repo, str) or not repo:
                raise ValueError("the flow records no repo")
            priority = str(tickets.priority_of(repo, issue))
        except Exception as e:  # fail open on any read failure; the warning below makes it visible
            print("flow3: priority for %s falls back to unset: %s: %s" % (getattr(flow, "name", "?"), type(e).__name__, e),
                  file=sys.stderr)
            yield
            return
    os.environ["FLOW3_PRIORITY"] = priority
    try:
        yield
    finally:
        if before is None:
            os.environ.pop("FLOW3_PRIORITY", None)
        else:
            os.environ["FLOW3_PRIORITY"] = before


# -- parser ----------------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Any:  # argparse would print usage and exit 2; we map to exit 1
        raise CliError("%s (try `%s --help`)" % (message, DRIVER))


def _followup_flags(p: argparse.ArgumentParser, when: str = "") -> None:
    """The two flags that answer the sign-off list."""
    p.add_argument("--followup", action="append", metavar="ID=CHOICE", default=None,
                   help=when + "what to do with one issue waiting for your yes: f1=now, f1=blocked, f1=later or "
                               "f1=leave (repeatable)")
    p.add_argument("--followups", choices=("recommended", "leave"), default=None,
                   help=when + "the same choice for every waiting issue not named by --followup")


def _common(p: argparse.ArgumentParser, root: bool = True) -> None:
    p.add_argument("--repo", default=None, help="repo name (default: the current directory's repo)")
    if root:
        p.add_argument("--repo-root", default=".", help="the repo checkout (default: .)")


def _scope_args(p: argparse.ArgumentParser) -> None:
    """The hold scope: exactly one of ISSUE, --epic N or --whole-repo (checked by _scope_of)."""
    p.add_argument("issue", type=int, nargs="?", default=None, help="the ticket to hold")
    p.add_argument("--epic", type=int, default=None, metavar="N", help="every sub-ticket of epic N")
    p.add_argument("--whole-repo", dest="whole_repo", action="store_true", help="every unfinished flow in the repo")


def priority_arg(text: str) -> int:
    """A ticket priority: a whole number 0-100, or urgent/high/normal/low (``tickets.parse_priority``)."""
    try:
        return tickets.parse_priority(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def positive_int(text: str) -> int:
    """A PR number: an integer above zero. Zero or a negative number is refused by argparse."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a number" % text) from None
    if value <= 0:
        raise argparse.ArgumentTypeError("%r must be a positive PR number" % text)
    return value


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="flow3", description="Flow v3: one ticket from issue to merged PR.")
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)

    p = sub.add_parser("init", help="write the repo's flow.yaml from what is detected (outside the repo)")
    p.add_argument("--repo-root", default=".")
    p.add_argument("--in-repo", action="store_true", help="write .claude/flow.yaml in the repo instead")
    p.add_argument("--force", action="store_true", help="overwrite an existing flow.yaml")
    p.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY=VALUE",
                   help="override a detected value, e.g. check.full='just check' (repeatable)")
    p = sub.add_parser("doctor", help="prove flow.yaml and the install work on a clean base")
    p.add_argument("--repo-root", default=".")
    p.add_argument("--checks", action="store_true",
                   help="also run the checks on the untouched base (slow; the base is assumed green otherwise)")

    p = sub.add_parser("main-check", help="the full check on the default branch's tip, every check.sweep_every merges")
    p.add_argument("--repo-root", default=".")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--force", action="store_true", help="run it now even when it is not due")
    g.add_argument("--status", action="store_true", help="show the last green sweep and whether one is due; run nothing")
    g.add_argument("--start-if-due", action="store_true",
                   help="start a due sweep in the background and return at once; always exits 0 (run by /cleanup)")
    g.add_argument("--fix-ticket", dest="fix_ticket", type=int, default=None, metavar="N",
                   help="mark ticket N as the one fixing main's red (0 clears the mark); main must be recorded red")

    p = sub.add_parser("tests-command", help="save the command that runs one kind of spec test file")
    p.add_argument("pattern", help="which test files, e.g. '*.rs'")
    p.add_argument("test_command", metavar="command",
                   help="the command; {files} becomes the file paths, {names} their names without the extension")
    p.add_argument("--no-check", action="store_true",
                   help="save the command without running it once on a clean base")
    p.add_argument("--repo-root", default=".")
    pr = sub.add_parser("principles", help="starter principles file; candidate principles")
    psub = pr.add_subparsers(dest="pcommand", parser_class=_Parser)
    p = psub.add_parser("init", help="write a starter principles file (outside the repo)")
    p.add_argument("--repo-root", default=".")
    p.add_argument("--in-repo", action="store_true", help="write the principles file in the repo instead")
    p.add_argument("--goal", default="")
    p.add_argument("--themes", default="", help="comma-separated seed theme ids (default: all)")
    p.add_argument("--yes", action="store_true", help="do not ask which seed themes to keep")
    p = psub.add_parser("suggest", help="candidate principles from the decision log")
    _common(p)

    pf = sub.add_parser("profile", help="your private profile repo of principles")
    pfsub = pf.add_subparsers(dest="profcommand", parser_class=_Parser)
    p = pfsub.add_parser("setup", help="record and link the profile repo")
    p.add_argument("--path", default=None, help="the profile repo (a git checkout)")
    p.add_argument("--create", action="store_true", help="create the layout when the path is absent or empty")
    p.add_argument("--adopt", action="store_true", help="move real principles files into the profile repo")
    p.add_argument("--skip", action="store_true", help="use no profile repo")
    p.add_argument("--relink", action="store_true",
                   help="only repair the recorded profile's links: offline, and blocked links are warnings")
    p.add_argument("--create-remote", dest="create_remote", action="store_true",
                   help="when the profile has no remote: create a private GitHub repo for it and push "
                        "(asks first on a terminal; says so and creates nothing when a remote exists; "
                        "not valid with --skip or --relink)")
    pfsub.add_parser("check", help="report profile links that have drifted")
    p = pfsub.add_parser("mode", help="how a source repo's principles are shared")
    p.add_argument("mode", choices=("include", "principles-only", "exclude"))
    p.add_argument("--key", default=None, help="the source repo key (default: the current repo's; required when it has no origin remote)")
    p = pfsub.add_parser("add", help="accept a principle: commit it locally")
    p.add_argument("--id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--statement", required=True)
    p.add_argument("--spirit", required=True)
    p.add_argument("--revisit-if", dest="revisit_if", required=True)
    p.add_argument("--scope", choices=("personal", "project"), default="project")
    p.add_argument("--key", default=None, help="the source repo key (default: the current repo's; required when it has no origin remote)")
    p.add_argument("--quote", default=None, help="the quote behind the principle (needs --session)")
    p.add_argument("--session", default=None)
    p.add_argument("--date", default=None, help="default: today, UTC")
    pfsub.add_parser("push", help="push the profile repo, only when its remote is private")

    for name in ("run", "start"):
        p = sub.add_parser(name, help="start a flow for an issue" if name == "run" else argparse.SUPPRESS)
        p.add_argument("issue", type=int)
        _common(p)
        p.add_argument("--title", default="", help="override the issue's title")
        p.add_argument("--detach", action="store_true", help="drive it in the background")
        p.add_argument("--priority", type=priority_arg, default=None, metavar="N",
                       help="the ticket's priority: a whole number 0-100 or urgent/high/normal/low "
                            "(default: keep the stored one; 30 for a new ticket)")

    p = sub.add_parser("priority", help="set a ticket's priority (never starts a flow)")
    p.add_argument("issue", type=int)
    p.add_argument("priority", type=priority_arg, metavar="N",
                   help="a whole number 0-100, or urgent/high/normal/low (100/65/30/10)")
    _common(p)

    p = sub.add_parser("resume", help="resume a stopped, parked or interrupted flow")
    p.add_argument("target", nargs="+", help="ISSUE, or REPO ISSUE")
    p.add_argument("--repo-root", default=".")
    p.add_argument("--detach", action="store_true", help="drive it in the background")
    p.add_argument("--check-only", dest="check_only", action="store_true",
                   help="exit 0 when a resume would be accepted now; nothing is started")
    p.add_argument("--release", action="store_true",
                   help="let the implement fixer edit the spec files it is blocked on, for one attempt")
    p.add_argument("--path", dest="paths", action="append", default=[], metavar="P",
                   help="with --release: a spec file to release (repeatable; default: the blocked files)")
    p.add_argument("--commit", action="store_true",
                   help="commit the uncommitted changes in the worktree, then resume. Works on stopped, merge_gate "
                        "and running flows. At merge or merge_gate it re-ships the commit and the merge gate asks "
                        "again. It first stops agents left by a dead driver, whatever the flow's status; it is refused "
                        "while a merge-stage command is still running, and for protected files a dead driver may have "
                        "written (commit or revert those by hand). Refused during an unfinished git operation (merge, "
                        "cherry-pick, revert, rebase, unmerged files), when the PR is already merged, and on done or "
                        "parked flows")
    p.add_argument("--auto", action="store_true",
                   help="an automatic resume (Tower's heal, or a restart after a shutdown); not recorded as a human "
                        "answer. A flow parked while holding a one-attempt release keeps it")

    p = sub.add_parser("status", help="every flow's stage, state, cost and time")
    _common(p, root=False)
    p.add_argument("--repo-root", default=None, help="show only the repo of this checkout (default: every repo)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("inbox", help="everything waiting for you, highest score first (priority, age, quick return, "
                                     "kind)")
    _common(p, root=False)
    p.add_argument("--repo-root", default=None, help="show only the repo of this checkout (default: every repo)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("ticket-costs", help="one line per finished ticket: changed lines, spend, active, waiting and idle hours, check and queue minutes")
    _common(p, root=False)
    p.add_argument("--repo-root", default=None, help="show only the repo of this checkout (default: every repo)")
    p.add_argument("--since", default=None, metavar="YYYY-MM-DD", help="only tickets finished on or after this UTC date")
    p.add_argument("--sort", choices=("lines", "date"), default="lines")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("answer", help="answer one flow's open questions (your words on stdin)")
    p.add_argument("issue", type=int)
    _common(p)
    p.add_argument("--wait", action="store_true", help="drive the flow in this process")
    p = sub.add_parser("reply", help="answer several flows at once; stdin blocks start with `#<issue>:`")
    _common(p)
    p.add_argument("--wait", action="store_true")
    ps = sub.add_parser("step", help="a ticket's human steps (the '## Human steps' checklist): list, sync, done, "
                                     "drop, reopen, confirm, prompt")
    stsub = ps.add_subparsers(dest="stepcmd", parser_class=_Parser)
    p = stsub.add_parser("list", help="show the steps (reads the issue first, so a new step shows up; a failed read "
                                      "still shows the stored steps)")
    p.add_argument("issue", type=int)
    p.add_argument("--no-refresh", dest="no_refresh", action="store_true",
                   help="show the stored steps only; do not read the issue or change anything")
    _common(p)
    p = stsub.add_parser("sync", help="add the issue's new steps; never starts a run")
    p.add_argument("issue", type=int)
    _common(p)
    p = stsub.add_parser("done", help="mark a step done; a step that asks for a result reads it on stdin. A step that is already "
                                     "done is refused: reopen it first")
    p.add_argument("issue", type=int)
    p.add_argument("step_id", nargs="?", default=None, metavar="STEP")
    p.add_argument("--confirmed", action="store_true",
                   help="for a Claude session, after a clear yes from the user (the only way Claude can record a step)")
    _common(p)
    p = stsub.add_parser("drop", help="drop a step with a reason")
    p.add_argument("issue", type=int)
    p.add_argument("step_id", nargs="?", default=None, metavar="STEP")
    p.add_argument("--reason", default=None, metavar="TEXT")
    p.add_argument("--outcome", choices=("finished", "not_happening"), default=None,
                   help="asked when the last step of a steps-only ticket is dropped")
    p.add_argument("--confirmed", action="store_true", help=argparse.SUPPRESS)
    _common(p)
    p = stsub.add_parser("reopen", help="reopen a done or dropped step, until the ticket passes its gate")
    p.add_argument("issue", type=int)
    p.add_argument("step_id", nargs="?", default=None, metavar="STEP")
    p.add_argument("--confirmed", action="store_true", help=argparse.SUPPRESS)
    _common(p)
    p = stsub.add_parser("confirm", help="answer the check's panel: which found steps to keep, and what to build")
    p.add_argument("issue", type=int)
    p.add_argument("--keep", nargs="*", default=[], metavar="ID", help="the found steps to keep")
    p.add_argument("--build", choices=("build", "steps_only", "dont_build"), default=None)
    p.add_argument("--confirmed", action="store_true", help=argparse.SUPPRESS)
    _common(p)
    p = stsub.add_parser("prompt", help="the prompt Do it with Claude copies for one step")
    p.add_argument("issue", type=int)
    p.add_argument("step_id", nargs="?", default=None, metavar="STEP")
    _common(p)

    p = sub.add_parser("say", help="give a flow a direction that binds every later step")
    # `issue` is read as text: with --epic, a first word of the direction lands here, so cmd_say rejoins it.
    p.add_argument("issue", nargs="?", default=None, help="the ticket's issue number")
    p.add_argument("text", nargs="*", help="the direction (default: read stdin)")
    p.add_argument("--epic", type=int, default=None, metavar="N",
                   help="give the direction to every sub-ticket of epic N (skips finished flows, and flows whose latest "
                        "direction is this one from this epic, so a re-run is safe)")
    _common(p)
    p = sub.add_parser("hold", help="park in-flight flows at a scope: they stop after their current step")
    _scope_args(p)
    p.add_argument("--reason", default="", help="why (shown on the hold and the stop)")
    p.add_argument("--by", default=os.environ.get("USER") or "human", help="who places the hold (default: $USER)")
    p.add_argument("--say", default=None, metavar="TEXT", help="also give this direction to every covered ticket")
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="show what would be held; change nothing")
    _common(p)
    p = sub.add_parser("release", help="lift a hold; resume the covered flows it alone held")
    _scope_args(p)
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="show what would happen; change nothing")
    _common(p)

    p = sub.add_parser("shutdown", help="park every flow before its next stage and say when it is safe to restart; "
                                        "kills nothing")
    p.add_argument("--cancel", action="store_true", help="lift the shutdown; a live Tower resumes the parked flows")
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="show what is running; change nothing")
    p = sub.add_parser("startup", help="release a shutdown and report what will be resumed; launches nothing itself. "
                                       "`tower up --live` is what launches and resumes, and never releases a "
                                       "shutdown itself")
    p.add_argument("--recover", action="store_true",
                   help="also record flows marked running that have no live driver (after a crash), so Tower "
                        "resumes them")
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="show what would happen; change nothing")
    p.add_argument("--ask", action="store_true",
                   help="ask before releasing and recording, and say nothing when there is nothing to do (used by "
                        "`just tower --live`)")

    p = sub.add_parser("gate", help="show the merge gate screen")
    p.add_argument("issue", type=int)
    _common(p)
    p = sub.add_parser("merge", help="decide at the merge gate")
    p.add_argument("issue", type=int)
    _common(p)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--merge", dest="do_merge", action="store_true")
    group.add_argument("--send-back", dest="send_back", metavar="NOTES", default=None)
    group.add_argument("--finish", dest="finish", choices=("sonnet", "hand"), default=None,
                       help="finish every open fix item before merging: `sonnet` runs one more fix round on "
                            "Sonnet (not reviewed); `hand` prints where to finish it yourself")
    group.add_argument("--update", action="store_true",
                       help="merge the base branch into this one, settle conflicts, and come back to the gate")
    group.add_argument("--stop", dest="stop", nargs="?", const="", default=None, metavar="NOTES")
    p.add_argument("--expect-head", dest="expect_head", metavar="SHA", default=None,
                   help="with --merge: merge only if the branch is still at this commit, else ship it again")
    p.add_argument("--while-red", dest="while_red", action="store_true",
                   help="with --merge: merge this one even though the newest default-branch sweep is red")
    _followup_flags(p, "with --merge: ")
    p.add_argument("--wait", action="store_true")
    p = sub.add_parser("overrule", help="record that you overrule an earlier answer")
    p.add_argument("issue", type=int)
    p.add_argument("question")
    p.add_argument("option")
    p.add_argument("--reason", default="")
    _common(p)

    p = sub.add_parser("wait", help="block until a flow needs you, has stopped, or cannot move")
    p.add_argument("issue", type=int)
    p.add_argument("--timeout", type=float, default=watch.WAIT_TIMEOUT_SECS,
                   help="seconds to wait (default %d)" % int(watch.WAIT_TIMEOUT_SECS))
    p.add_argument("--grace", type=float, default=watch.WAIT_GRACE_SECS,
                   help="seconds to wait for the flow's state to settle (default %d)" % int(watch.WAIT_GRACE_SECS))
    p.add_argument("--json", action="store_true")
    _common(p)
    p = sub.add_parser("stop-screen", help="show why a flow stopped")
    p.add_argument("issue", type=int)
    _common(p)
    p = sub.add_parser("recheck", help="run a stopped flow's fast check again and record the result on its stop; "
                                       "no model call, never resumes")
    p.add_argument("issue", type=int)
    p.add_argument("--detach", action="store_true", help="run it in the background")
    _common(p)
    p = sub.add_parser("raise-budget", help="raise the hard spending limit of one ticket stopped on its budget; "
                                            "flow.yaml is not changed and the flow is not resumed")
    p.add_argument("issue", type=int)
    p.add_argument("--usd", type=float, required=True, help="the new hard limit for this ticket, in USD")
    _common(p)
    p = sub.add_parser("read-note", help="read words typed on a stop card (stdin) into one of its actions, as a "
                                         "proposal (JSON); runs nothing, and saves the words when none fits")
    p.add_argument("issue", type=int)
    p.add_argument("--from-suggestion", action="store_true",
                   help="the words started as the card's suggestion: when no action fits, save nothing")
    _common(p)
    p = sub.add_parser("abandon", help="put a flow with no live driver away so it leaves status and the inbox")
    p.add_argument("issue", type=int)
    p.add_argument("--yes", action="store_true", help="confirm without a prompt")
    p.add_argument("--expect", default="", metavar="TOKEN", help="the token of the summary that was reviewed")
    p.add_argument("--drop-steps", dest="drop_steps", action="store_true",
                   help="also record the ticket's open human steps as dropped")
    p.add_argument("--close-issue", dest="close_issue", action="store_true",
                   help="also close the issue after the flow is put away, without asking")
    _common(p)
    p = sub.add_parser("signoff", help="show or answer the issues flow3 wants to file and has no yes for; never "
                                       "resumes the flow")
    p.add_argument("issue", type=int)
    _followup_flags(p)
    _common(p)
    p = sub.add_parser("run-anyway", help="run a ticket flow3 stopped as not for flow3, once the person says so")
    p.add_argument("issue", type=int)
    p.add_argument("--text-sha", dest="text_sha", default=None, metavar="SHA",
                   help="refuse unless the ticket text is still the text that was checked")
    _common(p)
    p = sub.add_parser("remove", help="take a ticket flow3 stopped as not for flow3 off the queue")
    p.add_argument("issue", type=int)
    _common(p)
    p = sub.add_parser("merged-elsewhere",
                       help="close a flow whose PR was merged outside flow3; checks the PR itself")
    p.add_argument("issue", type=int)
    p.add_argument("--branch", default=None, help="the branch you expect the flow to record")
    p.add_argument("--pr", type=positive_int, default=None, help="the merged PR (default: the flow's recorded PR)")
    p.add_argument("--quiet", action="store_true", help="say nothing when there is no flow or it is already done")
    _common(p)
    p = sub.add_parser("why", help="explain a decision by id, or list what mentions a file")
    p.add_argument("issue", type=int)
    p.add_argument("query")
    _common(p)

    p = sub.add_parser("drive", help=argparse.SUPPRESS)  # internal: what detached children run
    p.add_argument("repo")
    p.add_argument("issue", type=int)
    p.add_argument("event", choices=("resume", "answered", "merge_decision"))
    p.add_argument("--decision", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--expect-head", default="")  # merge_decision: the head the human approved ("" for none)
    p.add_argument("--while-red", dest="while_red", action="store_true")  # merge_decision: merge although main is red
    p.add_argument("--release", action="store_true")
    p.add_argument("--path", dest="paths", action="append", default=[])
    p.add_argument("--commit", action="store_true")
    p.add_argument("--detach", action="store_true", help=argparse.SUPPRESS)  # Tower: start the driver detached

    ep = sub.add_parser("epic", help="answers reused across one epic ticket's group (what Tower runs)")
    esub = ep.add_subparsers(dest="ecommand", parser_class=_Parser)
    p = esub.add_parser("sweep", help="check the group's open cards against the epic's rulings, once")
    p.add_argument("repo")
    p.add_argument("epic", type=int, help="the epic ticket's issue number")
    p.add_argument("--detach", action="store_true", help="run the pass in the background")
    p.add_argument("--answer-only", action="store_true", help=argparse.SUPPRESS)  # Tower: it resumes the tickets
    p = esub.add_parser("rule", help="state a decision that holds for every ticket of the epic")
    p.add_argument("repo")
    p.add_argument("epic", type=int, help="the epic ticket's issue number")
    p.add_argument("text", nargs="*", help="the rule (default: read stdin)")
    return parser


# -- helpers ---------------------------------------------------------------------------------

def _root(args: Any) -> Path:
    return Path(getattr(args, "repo_root", ".") or ".").resolve()


def _repo_of(args: Any) -> str:
    return str(args.repo) if getattr(args, "repo", None) else repoconfig.repo_name(_root(args))


def _find(args: Any, issue: int) -> FlowDir:
    """The flow for an issue: --repo, else the cwd/--repo-root repo, else the only one anywhere."""
    if getattr(args, "repo", None):
        flow = FlowDir.find(str(args.repo), issue)
        if flow is None:
            raise CliError("no flow for issue %d in %s" % (issue, args.repo))
        return flow
    flow = FlowDir.find(repoconfig.repo_name(_root(args)), issue)
    if flow is not None:
        return flow
    matches = [f for f in FlowDir.all() if int(f.get("issue") or 0) == issue]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise CliError("no flow for issue %d" % issue)
    raise CliError("issue %d has flows in several repos (%s); pass --repo"
                   % (issue, ", ".join(sorted(str(f.get("repo")) for f in matches))))


def _read_stdin(what: str) -> str:
    text = sys.stdin.read()
    if not text.strip():
        raise CliError("nothing on stdin: pipe %s in" % what)
    return text


def _run(flow: FlowDir, event: Event, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    action = engine.run_flow(flow, event, stages, build_ctx, pin=True)
    if action.kind == "stop":
        print(record.stop_screen(flow))
        return 2
    if action.kind == "park":
        print("%s: waiting for you. Run `%s inbox` to see the questions." % (flow.name, DRIVER))
    elif action.kind == "merge_gate":
        print("%s: ready to merge. The gate shows which checks passed on this code. Run `%s gate %s`, then `%s merge %s --merge|--send-back NOTES|--finish sonnet|hand|--update|--stop`."
              % (flow.name, DRIVER, flow.get("issue"), DRIVER, flow.get("issue")))
    elif action.kind == "finish":
        print("%s: merged and done." % flow.name)
    else:
        print("%s: %s" % (flow.name, action.kind))
    return 0


def _detach(flow: FlowDir, args: List[str]) -> int:
    pid = detach.launch_detached(["drive", str(flow.get("repo")), str(flow.get("issue"))] + args,
                                 flow.path / "driver.log")
    watch.mark_launched(flow, pid)  # lets wait see a driver that is starting but has not taken the run lock yet
    print("%s: running in the background (pid %d). Log: %s. `%s status` shows progress. Watch it: `%s wait %s --repo %s`."
          % (flow.name, pid, flow.path / "driver.log", DRIVER, DRIVER, flow.get("issue"), flow.get("repo")))
    return 0


def _drive(flow: FlowDir, event: Event, detach: bool, stages: Mapping[str, engine.StageFn],
           build_ctx: BuildCtx) -> int:
    with _flow_priority(flow):
        if detach:
            extra = [event.kind]
            if event.kind == "merge_decision":
                extra += ["--decision", event.decision, "--notes", event.notes,
                          "--expect-head", event.expect_head]
                if event.while_red:
                    extra += ["--while-red"]
            if event.kind == "resume" and event.release:
                extra += ["--release"] + ["--path=%s" % p for p in event.release_paths]
            if event.kind == "resume" and event.commit:
                extra += ["--commit"]
            return _detach(flow, extra)
        return _run(flow, event, stages, build_ctx)


# -- commands --------------------------------------------------------------------------------

_LIST_KEYS = ("protected_paths", "merge.pre_merge", "merge.post_merge")
_INT_KEYS = ("check.timeout_secs",)
_FLOAT_KEYS = ("budget.soft_usd", "budget.hard_usd")
_STR_KEYS = ("base", "provider", "install", "principles", "check.fast", "check.full", "merge.method",
             "merge.command", "check.tests", "questions.trust", "questions.epic_answers", "questions.consensus")
_BOOL_KEYS = ("questions.confirm_plan", "questions.file_signoff", "questions.panel_stances", "comments.trust_org_members")


def _apply_set(values: Dict[str, Any], item: str) -> None:
    key, eq, raw = item.partition("=")
    key = key.strip()
    if not eq or key not in _LIST_KEYS + _INT_KEYS + _FLOAT_KEYS + _STR_KEYS + _BOOL_KEYS:
        raise CliError("--set takes KEY=VALUE with a key from: %s"
                       % ", ".join(_STR_KEYS + _LIST_KEYS + _INT_KEYS + _FLOAT_KEYS + _BOOL_KEYS))
    value: Any = raw
    if key in _BOOL_KEYS:
        if raw.strip().lower() not in ("true", "false"):
            raise CliError("--set %s needs true or false, got %r" % (key, raw))
        value = raw.strip().lower() == "true"
    try:
        if key in _LIST_KEYS:
            value = [v.strip() for v in raw.split(",") if v.strip()]
        elif key in _INT_KEYS:
            value = int(raw)
        elif key in _FLOAT_KEYS:
            value = float(raw)
    except ValueError:
        raise CliError("--set %s needs a number, got %r" % (key, raw))
    head, dot, tail = key.partition(".")
    if dot:
        values.setdefault(head, {})[tail] = value
    else:
        values[head] = value


def cmd_init(args: Any) -> int:
    root = _root(args)
    in_repo = bool(getattr(args, "in_repo", False))
    target = root / repoconfig.CONFIG_RELPATH if in_repo else repoconfig.external_config_file(root)
    if target.exists() and not args.force:
        raise CliError("%s already exists; pass --force to overwrite it" % target)
    values = repoconfig.detect(root)
    detected = json.dumps(values, sort_keys=True)
    for item in args.sets:
        _apply_set(values, item)
    if not (values.get("check") or {}).get("full"):
        if sys.stdin.isatty():
            answer = input("No check command found. Command that exits 0 only when the repo is green: ").strip()
            if answer:
                values.setdefault("check", {})["full"] = answer
    text = repoconfig.render(values)
    missing = not (values.get("check") or {}).get("full")
    if not missing:
        try:
            repoconfig.parse(text)
        except ConfigError as exc:
            raise CliError("the rendered flow.yaml does not parse: %s (nothing written)" % exc)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print("Wrote %s" % target)
    if in_repo and repoconfig.config_file(root) != target:
        print("NOTE: %s exists and wins over the file just written." % repoconfig.config_file(root))
    elif not in_repo and (root / repoconfig.CONFIG_RELPATH).is_file():
        print("NOTE: this file now wins over the repo's own %s." % repoconfig.CONFIG_RELPATH)
    if in_repo and not missing:
        ignored = repoconfig.clamp_in_repo(repoconfig.parse(text)).ignored
        if ignored:
            print("NOTE: %s sets %s, which an in-repo flow.yaml cannot widen; they are ignored. To use them, copy "
                  "it to %s, then delete every key you do not want to grant: everything in the outside file takes "
                  "effect, including the ignored keys listed here and the command keys. `init` writes a fresh file "
                  "from detection (including with --force), so copying keeps your edits and `init` does not."
                  % (target, ", ".join(key for key, _ in ignored), repoconfig.external_config_file(root)))
    if (values.get("questions") or {}).get("consensus") == "apply":
        if in_repo and repoconfig.config_file(root) != target:
            # An outside file exists and wins whole: the in-repo file just written is never read.
            in_force = repoconfig.config_file(root)
            try:
                value = repoconfig.load(root).questions_consensus
            except (ConfigError, UnicodeError) as exc:
                print("NOTE: questions.consensus is apply in %s, but %s is in force and decides, and it does not "
                      "load: %s. Fix that file, then run `%s doctor`." % (target, in_force, exc, DRIVER))
            else:
                print("NOTE: questions.consensus is apply in %s, but %s is in force and decides; its "
                      "questions.consensus is %s." % (target, in_force, value))
        elif in_repo:
            print("NOTE: questions.consensus is apply, but it is ignored in an in-repo file; the effective value is "
                  "show. To turn it on, put it in %s." % repoconfig.external_config_file(root))
        else:
            print("NOTE: questions.consensus is apply: plan questions may be answered by a unanimous panel that includes "
                  "Carl, listed at the merge gate with an overrule command.")
    print("Detected: %s" % detected)
    if missing:
        print("NOTE: no check command was found or given, so `check.full` is a comment. Set it "
              "(`--set check.full='<command>' --force`, or edit the file), then run `%s doctor`." % DRIVER)
    else:
        print("Assumed: check.fast is the same as check.full unless you set it; merge is squash; "
              "budget is the default. Edit the file if any of that is wrong, then run `%s doctor`." % DRIVER)
    return 0


def cmd_doctor(args: Any) -> int:
    report = repoconfig.doctor(_root(args), run_checks=bool(getattr(args, "checks", False)))
    for line in report.lines:
        print(line)
    ignored = sum(1 for line in report.lines if line.startswith("WARN ignored "))
    if report.ok and ignored:
        print("Doctor passed with %d trust-widening key(s) ignored from the in-repo config (see WARN above): `%s run "
              "<issue>` is allowed" % (ignored, DRIVER))
    else:
        print("Doctor %s." % ("passed: `%s run <issue>` is allowed" % DRIVER if report.ok else "FAILED"))
    return 0 if report.ok else 1


def _warn_ignored_config(root: Path) -> None:
    """Print a line for each in-repo key that was ignored. This is advisory only: an unreadable config prints nothing."""
    try:
        cfg = repoconfig.load(root)
    except repoconfig.ConfigError:
        return
    for line in repoconfig.ignored_lines(cfg, root):
        print(line, file=sys.stderr)


def cmd_main_check(args: Any) -> int:
    """The regression sweep of the default branch (mainsweep). 0 green or nothing to do, 1 red, 2 a fault."""
    root = _root(args)
    if getattr(args, "start_if_due", False):
        return _main_check_start_if_due(root)
    if getattr(args, "fix_ticket", None) is not None:
        return _main_check_fix_ticket(root, int(args.fix_ticket))
    try:
        cfg = repoconfig.load(root)
    except ConfigError as exc:
        print("main-check: %s" % exc, file=sys.stderr)
        return 2
    if args.status:
        return mainsweep.status(root, cfg)
    return mainsweep.run(root, cfg, force=bool(args.force))


def _main_check_fix_ticket(root: Path, issue: int) -> int:
    """`main-check --fix-ticket N`: mark N as fixing main's red, or 0 to clear. 1 when main is not recorded red or the
    save failed."""
    if issue < 0:
        print("main-check: --fix-ticket takes a ticket number, or 0 to clear the mark", file=sys.stderr)
        return 1
    if not mainsweep.read_state(root).get("red"):
        if issue == 0:
            print("main is not red, so no ticket is marked.")
            return 0
        print("main-check: main is not recorded red, so there is nothing to mark.", file=sys.stderr)
        return 1
    if not mainsweep.set_fix_ticket(root, issue):
        print("main-check: the mark could not be saved; nothing changed. Try again.", file=sys.stderr)
        return 1
    if issue:
        print("Marked #%d as the ticket fixing main." % issue)
    else:
        print("Cleared the fix ticket: no ticket is marked as fixing main.")
    return 0


def _main_check_start_if_due(root: Path) -> int:
    """`main-check --start-if-due`: one line, exit 0 always. No flow3 config: nothing. A fault: one stderr line."""
    try:
        if not repoconfig.config_file(root).is_file():
            return 0
        cfg = repoconfig.load(root)
    except Exception as exc:
        print("main-check: the default-branch sweep was not started: %s" % exc, file=sys.stderr)
        return 0
    res = mainsweep.start_if_due_at(root, cfg)
    line = mainsweep.start_line(res)
    if line:
        print(line)
    elif res.outcome == mainsweep.FAULT:
        print("main-check: the default-branch sweep was not started: %s" % res.detail, file=sys.stderr)
    return 0


def cmd_tests_command(args: Any) -> int:
    root = _root(args)
    path, outcome = repoconfig.save_tests_command(root, args.pattern, args.test_command)
    cfg = repoconfig.load(root)
    print("Saved in %s. check.tests now runs:" % path)
    for pattern, command in cfg.check_tests_by_pattern:
        print("  %s  ->  %s" % (pattern, command))
    print("The first pattern that matches a test file is used.")
    if outcome == "replaced":
        print("Replaced the command for %s." % args.pattern)
    elif outcome == "migrated":
        print("NOTE: the one command was kept under `*` (catch-all). It matches every file, so the fit check "
              "never stops a spec test of another kind. Replace it with real patterns, e.g. `%s tests-command '*.ts' ...`."
              % DRIVER)
    if args.no_check:
        print("The command has not been run yet. Try `%s doctor --checks` to validate it, then resume the flow."
              % DRIVER)
        return 0
    print("Checking it: running the install command (if set) and %s once on a clean base, on one existing base "
          "file matching %s, if there is one (the full check still runs at the end of the flow)."
          % (args.test_command, args.pattern))
    try:
        report = repoconfig.check_tests_command(root, args.pattern)
    except Exception as exc:  # noqa: BLE001 - the saved command must survive a check that cannot run
        print("The command is saved, but the check could not run: %s." % exc)
        print("The command stays saved. Next: fix the base or toolchain and re-run `%s tests-command`, or fix the "
              "command and re-run it, or re-run with `--no-check` to save without validating." % DRIVER)
        return 1
    for line in report.lines:
        print(line)
    if report.ok and report.tests_skipped:
        print("WARNING: the command is saved but was NOT run: no file on the base matches %s, so it is not "
              "validated. Next: check %s for typos, or add a file matching it to the base and re-run `%s "
              "tests-command`. Resume only if an unvalidated command is acceptable: the judge may then report "
              "that the tests could not be run."
              % (args.pattern, args.pattern, DRIVER))
        return 0
    if report.ok:
        print("The check passed: the command ran once on a clean base, on the one existing base file %s that "
              "matches %s, so it starts and the base is green; it does not prove it selects your spec tests. "
              "Resume the flow with `%s resume <issue>`." % (report.sample, args.pattern, DRIVER))
        return 0
    print("The command is saved, but the check FAILED. The command stays saved. Next: fix the command and re-run "
          "`%s tests-command`, or fix the base or toolchain and re-run it, or re-run with `--no-check` to save "
          "without validating." % DRIVER)
    return 1


def _chosen_seeds(args: Any) -> List[principles.Principle]:
    seeds = principles.SEED_THEMES
    if args.themes.strip():
        want = [t.strip() for t in args.themes.split(",") if t.strip()]
        chosen = []
        for w in want:
            hit = [s for s in seeds if s.id in (w, "P-" + w)]
            if not hit:
                raise CliError("unknown theme %r; known: %s" % (w, ", ".join(s.id for s in seeds)))
            chosen.append(hit[0])
        return chosen
    if args.yes or not sys.stdin.isatty():
        return list(seeds)
    chosen = []
    for s in seeds:
        if input("Keep '%s'? %s [Y/n] " % (s.title, s.statement)).strip().lower() not in ("n", "no"):
            chosen.append(s)
    return chosen


def cmd_principles(args: Any) -> int:
    if args.pcommand == "suggest":
        repo = _repo_of(args)
        found = principles.suggest_candidates(principles.read_decisions(repo))
        if not found:
            print("No candidate principles yet: nothing has repeated or been overruled.")
        for c in found:
            print("- %s: %s (%s)" % (c["theme"], c["proposed_statement"], c["why"]))
        if found:
            print("Add the ones you agree with to your principles file; nothing is added for you.")
        return 0
    if args.pcommand != "init":
        raise CliError("principles needs a subcommand: init or suggest")
    root = _root(args)
    try:
        rel = repoconfig.load(root).principles
    except ConfigError:
        rel = repoconfig.DEFAULT_PRINCIPLES
    in_repo = bool(getattr(args, "in_repo", False))
    target = root / rel if in_repo else repoconfig.external_principles_file(root)
    if target.exists():
        raise CliError("%s already exists; it is never overwritten" % target)
    if not in_repo and (root / rel).is_file():
        raise CliError("the repo already has %s, which wins over a file outside the repo; edit that one" % rel)
    goal = args.goal.strip()
    note = ""
    if not goal:
        goal = "(write one sentence: what this project is for, and who it serves)"
        note = " Edit the Goal line: it is a placeholder."
    chosen = _chosen_seeds(args)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(principles.starter(goal, chosen), encoding="utf-8")
    print("Wrote %s with %d principle(s).%s" % (target, len(chosen), note))
    return 0


# -- profile ---------------------------------------------------------------------------------

def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def _require_profile() -> Path:
    try:
        configured = profile_mod.profile_path()
    except profile_mod.ProfileError as exc:
        raise CliError(str(exc))
    if configured is None:
        raise CliError("no profile repo configured; run `flow3 profile setup`")
    return profile_mod.validate_root(configured)


def _default_key(args: Any) -> str:
    """--key when given; else the current git repo's key. Never falls back to any other key."""
    sub = getattr(args, "profcommand", None) or "profile"
    if getattr(args, "key", None):
        return str(args.key)
    try:
        proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                              check=False)
    except OSError:
        proc = None
    top = proc.stdout.strip() if proc is not None and proc.returncode == 0 else ""
    if not top:
        raise CliError("profile %s needs --key outside a git repo" % sub)
    # Without an origin URL the key falls back to the checkout's directory name, which differs
    # between a checkout and its linked worktrees. Ask for --key instead of guessing.
    origin = subprocess.run(["git", "-C", top, "config", "--get", "remote.origin.url"],
                            capture_output=True, text=True, check=False)
    if origin.returncode != 0 or not origin.stdout.strip():
        raise CliError("profile %s needs --key: this repo has no origin remote, so its key would be its "
                       "directory name, which differs between a checkout and its linked worktrees"
                       % sub)
    try:
        return repoconfig.repo_key(Path(top))
    except ConfigError as exc:
        raise CliError(str(exc))


_PROFILE_PROMPT_HELP = """\
A profile repo is a private git repo that holds your principles (the rules you want Claude to apply
across projects), so they follow you between machines. Answer with:
  <path>       a profile repo you already have, for example one cloned from another machine
  new:<path>   create one there, for example new:~/Repositories/claude-profile"""


def _profile_remote_step(args: Any, root: Path, created: bool) -> Tuple[str, Optional[str], str]:
    """For a profile with no remote: create a private GitHub repo for it, or offer to.

    Runs only for a profile with no remote. Without --create-remote the offer is made only for a
    profile created in this run. When gh is signed in, the line "would create <login>/<name> (private)"
    is always printed first. On a terminal it always asks, with or without --create-remote; the default
    is no, and EOF counts as no. Without a terminal it creates only when --create-remote was given.
    A missing or signed-out gh, a declined question or a failed create leaves the profile local-only
    and is a warning, not an error. Returns the (state, url, reason) that remote_visibility reports
    afterwards, which can be "public" or "unknown" if the new repo does not read back as private;
    the caller treats "public" as a hard failure.
    """
    none = ("none", None, "no remote 'origin'")
    wanted = bool(getattr(args, "create_remote", False))
    if not wanted:
        if not created or not sys.stdin.isatty():
            return none
    login, why = profile_mod.gh_login()
    if login is None:
        if wanted:
            print("warning: no GitHub repo was created: %s" % why)
        return none
    name_problem = profile_mod.repo_name_problem(root.name)
    if name_problem is not None:
        if wanted:
            print("warning: %s" % name_problem)
        return none
    print("would create %s/%s (private)" % (login, root.name))
    if sys.stdin.isatty():
        try:
            answer = input('Create a private GitHub repo %s/%s for this profile and push it, so your other '
                           'machines can clone it? [y/N]: ' % (login, root.name)).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            answer = ""
        if answer not in ("y", "yes"):
            if wanted:
                print("nothing created")
            return none
    try:
        made = profile_mod.create_remote(root)
    except profile_mod.ProfileError as exc:
        print("warning: %s" % exc)
        return profile_mod.remote_visibility(root)
    print("created and pushed: %s (private)" % profile_mod._redact(made))
    print("on another machine: clone it, then run ./install.sh --profile <path to the clone>")
    return profile_mod.remote_visibility(root)


def _profile_setup(args: Any) -> int:
    if args.skip and getattr(args, "create_remote", False):
        raise CliError("profile setup --skip sets up no profile, so --create-remote cannot apply; drop one of them")
    if args.skip:
        print("profile: skipped; ~/.claude/principles.md stays a plain local file")
        return 0
    if getattr(args, "relink", False):
        if args.path or getattr(args, "create", False) or getattr(args, "create_remote", False):
            raise CliError("profile setup --relink uses the recorded profile and stays offline; "
                           "drop --path, --create and --create-remote")
        # No visibility check: relinking sends nothing anywhere, and push checks for itself.
        for st in profile_mod.apply_links(_require_profile(), adopt=args.adopt, strict=False):
            if st.state == "ok":
                print("linked: %s -> %s" % (st.link, st.target))
        return 0
    path_arg = args.path
    create = bool(getattr(args, "create", False))
    if not path_arg:
        # A profile already recorded in preferences is the answer; never re-ask for it.
        try:
            configured = profile_mod.profile_path()
        except profile_mod.ProfileError as exc:
            raise CliError(str(exc))
        if configured is not None:
            path_arg = str(configured)
    if not path_arg:
        if not sys.stdin.isatty():
            raise CliError("profile setup needs --path or --skip")
        print(_PROFILE_PROMPT_HELP)
        path_arg = input("Profile repo path: ").strip()
        if not path_arg:
            raise CliError("profile setup needs --path or --skip")
        create = True  # the prompt promises the path is created when empty
    if path_arg.startswith("new:"):
        path_arg = path_arg[len("new:"):].strip()
        create = True
        if not path_arg:
            raise CliError("new: needs a path after it")
    root = Path(path_arg).expanduser().resolve()
    # Before anything moves or links: a path that cannot be recorded must change nothing.
    profile_mod.check_recordable(root)
    # A fresh clone of an empty repo holds only .git; that still counts as empty.
    created = False
    if create and (not root.exists() or (root.is_dir() and all(p.name == ".git" for p in root.iterdir()))):
        profile_mod.init_layout(root)
        created = True
    root = profile_mod.validate_root(root)
    state, url, reason = profile_mod.remote_visibility(root)
    if state == "none":
        state, url, reason = _profile_remote_step(args, root, created)
    elif getattr(args, "create_remote", False):
        print("the profile already has a remote 'origin' (%s); nothing created" % profile_mod._redact(url or ""))
    if state == "public":
        raise CliError("profile repo remote %s is public; make it private before using it"
                       % profile_mod._redact(url or ""))
    if state == "unknown":
        print("warning: cannot confirm profile remote %s is private (%s); `flow3 profile push` will refuse"
              % (profile_mod._redact(url or ""), reason))
    elif state == "none":
        print("local-only profile (no remote). To keep it on GitHub as a private repo, run: "
              "python3 -m scripts.flow3 profile setup --create-remote")
    # Link first, then record: a profile that is recorded but not linked would report success
    # for principles that never apply.
    for st in profile_mod.apply_links(root, adopt=args.adopt):
        print("linked: %s -> %s" % (st.link, st.target))
    profile_mod.set_profile_path(root)
    return 0


def _profile_check() -> int:
    lines, drift = profile_mod.check_report()
    for line in lines:
        print(line)
    if drift:
        for hint in profile_mod.check_hints():
            print(hint, file=sys.stderr)
    return 1 if drift else 0


def _profile_mode(args: Any) -> int:
    root = _require_profile()
    key = _default_key(args)
    profile_mod.set_source_mode(root, key, args.mode)
    print("profile: %s is now %s" % (key, args.mode))
    if args.mode in ("principles-only", "exclude"):
        leftovers = profile_mod.leftovers_for(root, key, args.mode)
        if not leftovers:
            print("profile: nothing already in the profile is tagged %s" % key)
        in_profile = False
        for path, what in leftovers:
            # The project link lives outside the profile repo: it is neither committed nor pushed.
            if path.is_symlink() and path.parent == profile_mod.config_home():
                print("local link (not pushed): %s (remove it together with projects/%s, or setup recreates it)"
                      % (path, path.name.replace(".principles.md", ".md")))
                continue
            in_profile = True
            print("still in the profile: %s (%s)" % (path, what))
        if in_profile:
            print("warning: the items above that are still in the profile are committed and will be included "
                  "in the next `flow3 profile push`. Git history keeps them even after you remove the files, "
                  "and any remote already pushed to keeps them too. Nothing was deleted; remove them yourself "
                  "if you want them gone.", file=sys.stderr)
        print("note: personal principles in principles.md are not tagged by source, so any added from %s "
              "are not listed here; check that file by hand. Git history keeps what was committed." % key)
    return 0


def _in_repo_principles_file() -> Optional[str]:
    """The configured in-repo principles path when cwd's repo has that file, else None.

    principles.load_for reads the in-repo file first, so a profile principle would be ignored.
    """
    try:
        proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                              check=False)
    except OSError:
        return None
    top = proc.stdout.strip() if proc.returncode == 0 else ""
    if not top:
        return None
    top_path = Path(top)
    try:
        rel = repoconfig.load(top_path).principles
    except ConfigError:
        rel = repoconfig.DEFAULT_PRINCIPLES
    return rel if (top_path / rel).is_file() else None


def _profile_add(args: Any) -> int:
    root = _require_profile()
    key = _default_key(args)
    evidence = None
    if args.quote is not None:
        if not args.session:
            raise CliError("profile add --quote needs --session")
        evidence = profile_mod.Evidence(quote=args.quote, session=args.session, date=args.date or _today())
    elif args.session or args.date:
        raise CliError("profile add --session/--date needs --quote; without a quote nothing about the "
                       "source session would be stored")
    principle = principles.Principle(id=args.id, title=args.title, statement=args.statement,
                                     spirit=args.spirit, revisit_if=args.revisit_if, scope=args.scope)
    if args.scope == "project":
        shadow = _in_repo_principles_file()
        if shadow is not None:
            print("warning: the in-repo %s wins over the profile, so this principle will not apply in this repo"
                  % shadow, file=sys.stderr)
    result = profile_mod.add_principle(root, principle, args.scope, key, evidence=evidence,
                                       interactive=sys.stdin.isatty())
    if result.mode == "exclude":
        print("profile: %s (exclude) excluded: contributes nothing" % key)
        return 0
    if evidence is not None and result.mode == "principles-only":
        # Read after the add: answering the mode prompt records a mode during it.
        if profile_mod.source_mode(root, key) is not None:
            print("quote not stored: %s is principles-only" % key, file=sys.stderr)
        else:
            print("quote not stored: %s has no mode set (the principle itself is added)" % key, file=sys.stderr)
            print("the mode is the human's decision: ask them, and do not change it without their approval",
                  file=sys.stderr)
    if result.committed:
        print("profile: %s (%s) committed locally: %s (run `flow3 profile push` to publish)"
              % (key, result.mode, ", ".join(str(p) for p in result.written)))
    else:
        print("profile: %s (%s) nothing new to commit" % (key, result.mode))
    return 0


def _profile_push() -> int:
    root = _require_profile()
    try:
        profile_mod.push(root)
    except profile_mod.ProfileRefused as exc:
        raise CliError(str(exc))
    return 0


def cmd_profile(args: Any) -> int:
    sub = getattr(args, "profcommand", None)
    try:
        if sub == "setup":
            return _profile_setup(args)
        if sub == "check":
            return _profile_check()
        if sub == "mode":
            return _profile_mode(args)
        if sub == "add":
            return _profile_add(args)
        if sub == "push":
            return _profile_push()
    except profile_mod.ProfileError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except OSError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    raise CliError("profile needs a subcommand: setup, check, mode, add or push")


def _title_for(args: Any, root: Path) -> str:
    if args.title:
        return str(args.title)
    from scripts.flow3 import provider as provider_mod
    cfg = repoconfig.load(root)
    return provider_mod.for_repo(root, cfg).get_issue(args.issue).title


def cmd_run(args: Any, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    root = _root(args)
    if not repoconfig.doctor_passed(root):
        raise CliError("doctor has not passed for this repo's current flow.yaml: run `%s doctor` first" % DRIVER)
    _warn_ignored_config(root)
    repo = _repo_of(args)
    # Before anything is created: a draining (or unreadable) shutdown record refuses every start.
    stopping = [h for h in hold.holds_for(repo, args.issue) if h.scope == hold.SHUTDOWN_SCOPE]
    if stopping:
        raise CliError("#%d was not started: %s" % (args.issue, hold.reason_text(stopping)))
    title = _title_for(args, root)
    try:
        # The pending record is written in the same atomic write that creates the flow, so the check marker
        # (only a flow created here has it) is never missing from a flow that exists.
        flow = FlowDir.create(repo, args.issue, title, root, data=suitability.pending_record())
    except FileExistsError:
        existing = FlowDir.find(repo, args.issue)
        if existing is None or not _is_not_fit(existing):
            raise
        return _recheck_not_fit(existing, args, root, stages, build_ctx)
    _forget_parked(repo, args.issue)  # a new run replaces whatever an old shutdown recorded
    priority = getattr(args, "priority", None)
    if priority is not None:
        # Written after create: ensure() ignores priority on an existing row, and create may give up on the
        # registry lock and write no row (set_priority backfills one from the flow dir).
        try:
            tickets.set_priority(repo, args.issue, priority)
        except Exception as exc:  # never strand a created, undriven flow
            print("flow3: could not record priority %d for #%d: %s; set it with `%s priority %d %d`"
                  % (priority, args.issue, exc, DRIVER, args.issue, priority), file=sys.stderr)
        # The flag beats an inherited value, and a detached child inherits it.
        os.environ["FLOW3_PRIORITY"] = str(priority)
    return _drive(flow, Event("resume") if args.detach else Event("start"), args.detach, stages, build_ctx)


def _is_not_fit(flow: FlowDir) -> bool:
    """True when the flow is stopped with the not_fit class (the ticket is not for flow3). Never raises."""
    try:
        st = flow.flow_state()
    except Exception:
        return False
    return st.status == "stopped" and st.stop is not None and st.stop.cls == "not_fit"


def _recheck_not_fit(flow: FlowDir, args: Any, root: Path, stages: Mapping[str, engine.StageFn],
                     build_ctx: BuildCtx) -> int:
    """`run N` on an existing not_fit flow. The ticket is fetched before the run lock is taken, so a slow provider
    does not hold the lock. Under the lock the flow is checked again, and the text hash is compared with the record.
    Unchanged text: the verdict and the commands are printed again, with no model call. Changed text: the check is
    marked pending and the flow resumes, so the check runs on the new text.

    The pending state makes engine._not_fit_refusal stand aside and makes the worktree stage re-run the check on the
    new text. Without it, a resume of a judged or declined not_fit record is refused."""
    from scripts.flow3 import provider as provider_mod  # lazy, as _title_for does
    cfg = repoconfig.load(root)
    issue = provider_mod.for_repo(root, cfg).get_issue(args.issue)
    text, _truncated = suitability.ticket_text(issue, cfg.comments_trust_org_members)
    fetched_sha = suitability.text_sha(text)
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            _refuse_unless_not_fit(flow)
            changed = fetched_sha != str(((suitability.read(flow) or {}).get("text_sha")) or "")
            if not changed:
                print("%s: not for flow3 (the ticket is unchanged since it was checked)" % flow.name)
                print("\n".join(record.not_fit_lines(record.not_fit_view(flow), args.issue, DRIVER)))
                return 0
            suitability.mark_pending(flow)
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None
    except FileNotFoundError:
        # The flow was removed or abandoned while the ticket was fetched (the lock is taken after the fetch).
        raise CliError("no flow for issue %d" % args.issue) from None
    return _drive(flow, Event("resume"), args.detach, stages, build_ctx)


_NOT_LIVE_STATES = ("done", "removed")  # the states effective_priorities treats as not live


def cmd_priority(args: Any) -> int:
    """Set a ticket's priority in the registry. Never creates a flow or drives anything."""
    repo = _repo_of(args)
    try:
        row = tickets.set_priority(repo, args.issue, args.priority)
    except KeyError:
        print("no ticket or flow for #%d in repo %s; start one with `%s run %d --priority %d`"
              % (args.issue, repo, DRIVER, args.issue, args.priority), file=sys.stderr)
        return 1
    state = str(row.get("state") or "?")
    line = "priority #%d = %d (repo %s, state %s)" % (args.issue, args.priority, repo, state)
    if state in _NOT_LIVE_STATES:
        line += "; this ticket is %s, so nothing will run at this priority" % state
    print(line)
    return 0


def _commit_precheck_locked(flow: FlowDir, event: Event, build_ctx: BuildCtx) -> Tuple[Optional[str], Optional[str]]:
    """engine.commit_precheck, run in the foreground for every --commit (with or without --detach) so the caller sees the
    refusal here, not only in driver.log. It holds the run lock, the same lock engine._run_flow holds: stopping an
    agent is safe only under it (a live driver's agent must never be signalled). A second driver gets FlowBusy at once,
    before anything is stopped. The lock is released before this returns, so a detached child can take it.
    Returns (refusal or None, notice or None)."""
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            return None, engine.commit_precheck(flow, event, build_ctx)
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None
    except engine.ResumeRefused as exc:
        # The engine has journaled the refusal and recorded it on the stop (see engine._refuse).
        return str(exc), None


def cmd_resume(args: Any, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    if len(args.target) == 2:
        repo, raw = args.target
        args.repo = repo
    elif len(args.target) == 1:
        raw = args.target[0]
        args.repo = None
    else:
        raise CliError("resume takes ISSUE or REPO ISSUE")
    if not raw.isdigit():
        raise CliError("%r is not an issue number" % raw)
    release = bool(getattr(args, "release", False))
    paths = tuple(str(p) for p in (getattr(args, "paths", None) or []))
    if paths and not release:
        raise CliError("--path needs --release")
    flow = _find(args, int(raw))
    _refuse_if_held(str(flow.get("repo")), int(raw))  # before any detach or lock
    if getattr(args, "auto", False) and not release and _is_held_stop(flow):
        # A release granted before the flow was parked has not run yet: carry it, as _resume_held does.
        granted = engine.held_release(flow)
        release, paths = bool(granted), granted
    event = Event("resume", release=release, release_paths=paths,
                  commit=bool(getattr(args, "commit", False)))
    if event.commit:
        # Under the run lock, before any git state is read for a refusal or anything is journaled. A live driver holds
        # the lock, so this refuses as busy and signals nothing (see _commit_precheck_locked).
        refusal, notice = _commit_precheck_locked(flow, event, build_ctx)
        if refusal is not None:
            print(refusal, file=sys.stderr)
            return 1
    else:
        refusal, notice = engine.resume_refusal(flow, event, build_ctx)
        if refusal is not None:
            print(refusal, file=sys.stderr)
            # D6: Journal the refusal so the caller sees it in the detached child
            try:
                record.journal(flow, f"Resume refused: {refusal}")
            except (OSError, KeyError, AttributeError):
                pass  # flow may not be accessible yet
            return 1
    # A foreground run prints the notice inside engine._run_flow. A detached run would
    # print it only to driver.log, so print it here, for the caller, before launching.
    if notice is not None and args.detach:
        print(notice, file=sys.stderr)
    check_only = bool(getattr(args, "check_only", False))
    if args.detach or check_only:
        # A detached child that finds the run lock held only logs it to driver.log, so the caller would be told the
        # resume started. A recheck, a read-note or a live driver holds that lock.
        _refuse_if_busy(flow)
    if check_only:
        return 0
    # The config is read again on resume, so say which in-repo keys are ignored, as `run` does (#922 r4-18).
    if flow.get("repo_root"):
        _warn_ignored_config(Path(str(flow.get("repo_root"))))
    if not getattr(args, "auto", False):
        record.human_answer(flow, "commit_resume" if event.commit else "release" if event.release else "resume")
    return _drive(flow, event, args.detach, stages, build_ctx)


def _scope_repo(args: Any) -> Optional[str]:
    """--repo NAME, else the repo of --repo-root when given, else None (every repo)."""
    if getattr(args, "repo", None):
        return str(args.repo)
    if getattr(args, "repo_root", None):
        return repoconfig.repo_name(_root(args))
    return None


def _shutdown_banner() -> Optional[str]:
    """One line saying where a shutdown stands, or None when there is none."""
    try:
        rec = shutdown.load()
    except shutdown.ShutdownError as exc:
        return "Shutdown: %s. No flow can start. Clear it with `%s shutdown --cancel`." % (exc, DRIVER)
    if rec is None:
        return None
    waiting = sum(1 for e in rec.entries if e.status in ("pending", "sent"))
    skipped = sum(1 for e in rec.entries if e.status == "skipped")
    if rec.phase == "draining":
        return ("Shutdown: draining since %s; %d flow(s) parked. Nothing starts until `%s startup` (after the "
                "restart) or `%s shutdown --cancel`; starting Tower live alone does not end the shutdown. "
                "`%s shutdown` shows progress." % (rec.created, waiting, DRIVER, DRIVER, DRIVER)
                + (" %d could not be resumed." % skipped if skipped else ""))
    if skipped and not waiting:
        return ("Shutdown: finished; %d flow(s) not resumed. Dismiss with `%s shutdown --cancel`."
                % (skipped, DRIVER))
    else:
        text = "Shutdown: starting up; %d flow(s) waiting to be resumed by Tower." % waiting
    return text + (" %d could not be resumed." % skipped if skipped else "")


def cmd_status(args: Any) -> int:
    data = inbox.collect(_scope_repo(args))
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    banner = _shutdown_banner()
    if banner:
        print(banner)
    print(inbox.status_table(data))
    return 0


# -- shutdown --------------------------------------------------------------------------------

def _paused_repos() -> List[str]:
    """The repos paused in Tower, from each control.json."""
    try:
        dirs = sorted(tower_view.tower_home().iterdir())
    except OSError:
        return []
    return [d.name for d in dirs if (read_json_object(d / "control.json") or {}).get("paused")]


def _elapsed(secs: float) -> str:
    minutes = int(max(secs, 0) // 60)
    if minutes < 1:
        return "under a minute"
    return "%dm" % minutes if minutes < 60 else "%dh %02dm" % (minutes // 60, minutes % 60)


def _driver_marker(flow: FlowDir) -> Tuple[Optional[int], Optional[float]]:
    """(pid, ts) of the flow's live driver: the newest of .driver.json and the launch marker whose pid is alive."""
    found: List[Tuple[float, int]] = []
    for name in (".driver.json", watch.LAUNCH_FILE):
        doc = read_json_object(flow.path / name) or {}
        pid, ts = doc.get("pid"), doc.get("ts")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or not isinstance(ts, (int, float)):
            continue
        try:
            os.kill(pid, 0)
        except PermissionError:
            pass
        except (OSError, OverflowError):
            continue
        started = agents.started_at(pid)
        if started is not None and started > ts + 2:
            continue  # the pid was reused: this process began after the marker was written
        found.append((float(ts), pid))
    if not found:
        return None, None
    ts, pid = max(found)
    return pid, ts


def _shutdown_flow_report(flow: FlowDir) -> Tuple[List[str], bool]:
    """What one flow means for a restart: (lines to show, whether it blocks the restart)."""
    repo = flow.path.parent.name
    label = "%s/%s" % (repo, flow.name)
    lines: List[str] = []
    blocking = False
    status = stage = ""
    try:
        state = flow.flow_state()
        status, stage = state.status, state.stage
        label = "%s #%d" % (repo, int(flow.get("issue")))
    except Exception as exc:  # one broken flow must not stop the report
        lines.append("  %s: could not be read (%s: %s), so it is not confirmed safe."
                     % (label, type(exc).__name__, exc))
        blocking = True
    live = False
    verified: List[Any] = []
    unverified: List[Any] = []
    try:
        live = shutdown.driver_live(flow.path)
        verified, unverified = agents.scan(flow.path / "agents")
    except Exception as exc:
        lines.append("  %s: its processes could not be checked (%s: %s), so it is not confirmed safe."
                     % (label, type(exc).__name__, exc))
        blocking = True
    pid: Optional[int] = None
    if live:
        pid, ts = _driver_marker(flow)
        lines.append("  %s  stage %s  driver pid %s%s" % (
            label, stage or "?", pid if pid is not None else "unknown",
            "  (running %s)" % _elapsed(time.time() - ts) if ts is not None else ""))
    elif status == "running":
        lines.append("  %s  stage %s: cut off and not recorded (marked running, but it has no live driver). "
                     "`%s startup --recover` records it and a live Tower resumes it." % (label, stage, DRIVER))
    records = verified + unverified
    if not live and status != "running" and records:
        lines.append("  %s  stage %s: no live driver, but agents are still running." % (label, stage or "?"))
    for rec in verified:
        lines.append("      agent %s  pid %d  process group %d" % (rec.role, rec.pid, rec.pgid))
    for rec in unverified:  # no kill hint: the group may belong to something else by now
        lines.append("      %s" % agents.unverified_note(flow.path / "agents", rec))
    if live or records:
        blocking = True
        kills = (["kill %d" % pid] if pid is not None else []) + ["kill -- -%d" % rec.pgid for rec in verified]
        if kills:
            lines.append("      stuck? open Claude, or by hand: %s" % "; ".join(kills))
    return lines, blocking


def _shutdown_scan() -> Tuple[List[str], bool]:
    """Every flow of every repo: (report lines, whether anything still blocks a restart)."""
    lines: List[str] = []
    blocking = False
    for flow in FlowDir.all():
        found, blocks = _shutdown_flow_report(flow)
        lines += found
        blocking = blocking or blocks
    return lines, blocking


def _print_safe() -> None:
    print("Safe to restart.")
    print("After restarting, run `%s startup` to release the parked flows, and `python3 -m scripts.tower up --live` "
          "so Tower resumes them." % DRIVER)
    print("Epic sweeps and main checks are not tracked here: check for them yourself.")


def _watch_shutdown() -> int:
    """Report until nothing blocks a restart. It never times out. Without a terminal it reports once (exit 1 while
    something is still running), so a script or an agent is not left hanging."""
    follow = sys.stdout.isatty()
    last: Optional[List[str]] = None
    printed_at = 0.0
    try:
        while True:
            lines, blocking = _shutdown_scan()
            rec = shutdown.load()
            if rec is None or rec.phase != "draining":
                print("The shutdown was lifted elsewhere; stopped watching.")
                return 1
            # The "(running 5m)" suffix changes on its own, so it does not count as a change.
            shape = [re.sub(r"  \(running [^)]*\)", "", line) for line in lines]
            if shape != last or time.monotonic() - printed_at >= SHUTDOWN_REPEAT_SECS:
                for line in lines:
                    print(line)
                last, printed_at = shape, time.monotonic()
                if blocking:
                    print("Not safe to restart yet. The shutdown stays in place; %s." % (
                        "Ctrl-C only stops watching" if follow else "run `%s shutdown` again to check" % DRIVER))
                    sys.stdout.flush()
            if not blocking:
                _print_safe()
                return 0
            if not follow:
                return 1
            time.sleep(SHUTDOWN_POLL_SECS)
    except KeyboardInterrupt:
        print("\nStopped watching. The shutdown stays in place; `%s shutdown --cancel` lifts it." % DRIVER)
        return 1


def _leftover_agents(repo: str, issue: int) -> str:
    """'' unless the flow has no live driver but still has agents running: resuming it would run beside them."""
    flow = FlowDir.find(repo, issue)
    if flow is None or shutdown.driver_live(flow.path):
        return ""
    note = agents.leftover_note(flow.path / "agents")
    return "not resumed while its old agents run; stop them first. %s" % note if note else ""


def _forget_parked(repo: str, issue: int) -> None:
    """Drop the flow's shutdown entry, if any. A failure is reported and never fails the command."""
    try:
        shutdown.forget(repo, issue)
    except Exception as exc:
        print("warning: could not drop %s #%d from the shutdown record: %s" % (repo, issue, exc), file=sys.stderr)


def _report_parked(entries: Any) -> None:
    """Say what happens to each recorded flow once the shutdown is lifted. Resumes nothing."""
    live: Dict[str, bool] = {}
    for entry in entries:
        name = "%s #%d" % (entry.repo, entry.issue)
        if entry.status == "resumed":
            continue
        if entry.status == "skipped":
            print("  %s: not resumed: %s" % (name, entry.reason))
            continue
        try:
            if FlowDir.find(entry.repo, entry.issue) is None:
                print("  %s: its flow no longer exists, so there is nothing to bring back." % name)
                continue
            holds = hold.holds_for(entry.repo, entry.issue)
            if holds:
                print("  %s stays held: %s" % (name, hold.reason_text(holds)))
                continue
            leftover = _leftover_agents(entry.repo, entry.issue)
            if leftover:
                print("  %s: %s" % (name, leftover))
                continue
        except Exception as exc:  # one broken flow must not stop the report
            print("  %s could not be read: %s: %s" % (name, type(exc).__name__, exc))
            continue
        if entry.repo not in live:
            live[entry.repo] = tower_live(entry.repo)
        if live[entry.repo]:
            print("  %s: waiting for Tower to resume it." % name)
        else:
            print("  %s: no live Tower, so it stays parked. Start Tower live, or run: "
                  "python3 -m scripts.flow3 resume %s %d --auto" % (name, entry.repo, entry.issue))


def _cancel_shutdown(dry_run: bool) -> int:
    try:
        rec = shutdown.load()
    except shutdown.ShutdownError as exc:
        print(str(exc))
        if dry_run:
            print("Would clear the unreadable record. Nothing was changed.")
            return 0
        shutdown.clear()
        print("Cleared the unreadable record. Which flows it had parked is lost: check `%s status` and resume any "
              "that are stopped as held." % DRIVER)
        return 0
    if rec is None:
        print("No shutdown is in progress.")
        return 0
    waiting = [e for e in rec.entries if e.status in ("pending", "sent")]
    if dry_run:
        print("Would lift the shutdown; %d parked flow(s) would be resumed by a live Tower. Nothing was changed."
              % len(waiting))
        return 0
    rec = shutdown.finish() or rec  # reads the entries under the lock, so a flow parked just now is not lost
    print("Shutdown cancelled. A live Tower resumes the parked flows; flows still running carry on.")
    _report_parked(rec.entries)
    return 0


def cmd_shutdown(args: Any) -> int:
    """Start (or lift) a graceful shutdown. It parks flows through the record and signals no process."""
    if args.cancel:
        return _cancel_shutdown(args.dry_run)
    paused = _paused_repos()
    if args.dry_run:
        lines, blocking = _shutdown_scan()
        print("Would start a shutdown%s." % (" (paused repos: %s)" % ", ".join(paused) if paused else ""))
        for line in lines:
            print(line)
        if not blocking:
            print("Nothing is running now.")
        print("Nothing was changed.")
        return 0
    try:
        shutdown.begin(paused)
    except shutdown.ShutdownError as exc:
        raise CliError("%s. No flow can start while it is there; clear it with `%s shutdown --cancel`."
                       % (exc, DRIVER))
    print("Shutting down: nothing new starts, and each running flow parks before its next stage. Nothing is killed.")
    return _watch_shutdown()


# -- startup ---------------------------------------------------------------------------------

def _driverless_running() -> List[shutdown.Entry]:
    """Every flow marked running that has no live driver, as the entry that would record it."""
    found: List[shutdown.Entry] = []
    for flow in FlowDir.all():
        try:
            if flow.flow_state().status != "running" or shutdown.driver_live(flow.path):
                continue
            found.append(shutdown.Entry(repo=flow.path.parent.name, issue=int(flow.get("issue")), flow=flow.name))
        except Exception as exc:  # one broken flow must not stop the start
            print("warning: flow %s/%s could not be read: %s: %s"
                  % (flow.path.parent.name, flow.name, type(exc).__name__, exc), file=sys.stderr)
    return found


def _startup_verdict(entry: shutdown.Entry, build_ctx: BuildCtx) -> Tuple[str, str, str]:
    """What one recorded flow should now be: (entry status, skip reason, text of the human holds on it).
    Reads only; launches and resumes nothing."""
    flow = FlowDir.find(entry.repo, entry.issue)
    if flow is None:
        if entry.status == "resumed":
            return "resumed", "", ""
        return "skipped", "its flow no longer exists", ""
    state = flow.flow_state()
    if state.status == "done":
        return "resumed", "", ""
    held = _is_held_stop(flow)
    live = shutdown.driver_live(flow.path)
    if live and not held:
        return "resumed", "", ""
    holds = [h for h in hold.holds_for(entry.repo, entry.issue) if h.scope != hold.SHUTDOWN_SCOPE]
    held_by = hold.reason_text(holds) if holds else ""
    sent_age = age_secs(entry.sent_at) if entry.status == "sent" else None
    sent_lately = sent_age is not None and sent_age <= watch.LAUNCH_GRACE_SECS
    if live or sent_lately:  # its driver is still parking, or Tower has only just sent the resume
        return entry.status, entry.reason, held_by
    if not held and state.status != "running":
        if entry.status in ("resumed", "skipped"):
            return entry.status, entry.reason, ""
        now = state.status
        if state.status == "stopped" and state.stop is not None:
            now = "stopped (%s)" % state.stop.cls
        return "skipped", "it has moved on and is now %s" % now, ""
    if holds:
        return "pending", "", held_by
    granted = engine.held_release(flow) if held else ()
    event = Event("resume", release=bool(granted), release_paths=granted)
    refusal, _ = engine.resume_refusal(flow, event, build_ctx)
    if refusal is not None:
        return "skipped", " ".join(refusal.split()), ""
    return "pending", "", ""


def _ask_startup(args: Any, build_ctx: BuildCtx) -> int:
    """For `just tower --live`: when a shutdown is draining or a flow was cut off, list them and run
    `startup --recover` on a yes. Without a terminal it only says what to run. A record that is already starting
    was released by the human, so it asks nothing."""
    try:
        rec = shutdown.load()
    except shutdown.ShutdownError as exc:
        print("%s. No flow can start while it is there; clear it with `%s shutdown --cancel`." % (exc, DRIVER))
        return 0
    recorded = {(e.repo, e.issue) for e in rec.entries} if rec else set()
    cut_off = [(e.repo, e.issue) for e in _driverless_running() if (e.repo, e.issue) not in recorded]
    draining = rec is not None and rec.phase == "draining"
    if not draining and not cut_off:
        return 0
    if draining:
        print("A shutdown is in place, so nothing is resumed or started until it is released.")
        for entry in rec.entries if rec else ():
            if entry.status in ("pending", "sent"):
                print("  %s #%d is parked" % (entry.repo, entry.issue))
    if cut_off:
        print("Cut off (marked running, with no live driver):")
        for repo, issue in cut_off:
            print("  %s #%d" % (repo, issue))
    command = "%s startup --recover" % DRIVER
    answer = ""
    if not args.dry_run and sys.stdin.isatty():
        try:
            answer = input("Resume these, and let new work start? [y/N] ")
        except EOFError:
            print()
    if answer.strip().lower() not in ("y", "yes"):
        print("Left as it is. To resume later, run `%s`." % command)
        return 0
    args.ask, args.recover = False, True
    return cmd_startup(args, build_ctx, tower_starting=True)


def cmd_startup(args: Any, build_ctx: BuildCtx, tower_starting: bool = False) -> int:
    """Release a shutdown: move the record to starting and say what Tower will resume. Launches nothing."""
    if args.ask:
        return _ask_startup(args, build_ctx)
    dry_run = bool(args.dry_run)
    try:
        rec = shutdown.load()
    except shutdown.ShutdownError as exc:
        raise CliError("%s. No flow can start while it is there; clear it with `%s shutdown --cancel`."
                       % (exc, DRIVER))
    recorded = {(e.repo, e.issue) for e in rec.entries} if rec else set()
    unrecorded = [e for e in _driverless_running() if (e.repo, e.issue) not in recorded]
    adding = unrecorded if args.recover else []
    if not dry_run:
        if adding:
            # Entries can only be added while draining.
            if rec is None:
                shutdown.begin(_paused_repos())
            else:
                shutdown.set_phase("draining")
            for entry in adding:
                shutdown.add_pending(entry.repo, entry.issue, entry.flow)
        if rec is not None or adding:
            shutdown.set_phase("starting")
        rec = shutdown.load()
        entries = list(rec.entries) if rec else []
    else:
        entries = (list(rec.entries) if rec else []) + adding
    paused = list(rec.paused_repos) if rec else (_paused_repos() if adding else [])

    waiting: List[shutdown.Entry] = []
    held: List[Tuple[shutdown.Entry, str]] = []
    problems: List[Tuple[shutdown.Entry, str]] = []
    changes: List[Tuple[shutdown.Entry, str, str]] = []
    for entry in entries:
        try:
            status, reason, held_by = _startup_verdict(entry, build_ctx)
        except Exception as exc:  # one broken flow must not stop the start; its entry is left as it is
            problems.append((entry, "could not be checked: %s: %s" % (type(exc).__name__, exc)))
            continue
        if status != entry.status or reason != entry.reason:
            changes.append((entry, status, reason))
        if status == "skipped":
            problems.append((entry, "not resumed: %s" % reason))
        elif status in ("pending", "sent"):
            try:
                leftover = _leftover_agents(entry.repo, entry.issue)
            except Exception as exc:
                leftover = "its agents could not be checked: %s: %s" % (type(exc).__name__, exc)
            if leftover:
                problems.append((entry, leftover))  # stays pending: Tower resumes it once they are gone
            elif held_by:
                held.append((entry, held_by))
            else:
                waiting.append(entry)
    if not dry_run:
        # 'resumed' goes last: the record is removed as soon as every entry is resumed.
        for entry, status, reason in sorted(changes, key=lambda c: c[1] == "resumed"):
            shutdown.mark(entry.repo, entry.issue, status, reason)
        if rec is not None and not entries:
            shutdown.finish()
        # Listed under Problems below; a flow that is gone cannot be resumed, so its entry goes.
        for entry in entries:
            try:
                if FlowDir.find(entry.repo, entry.issue) is None:
                    shutdown.forget(entry.repo, entry.issue)
            except Exception as exc:
                print("warning: could not drop %s #%d from the shutdown record: %s"
                      % (entry.repo, entry.issue, exc), file=sys.stderr)

    if dry_run:
        print("Dry run: nothing is changed.")
    if rec is None and not adding:
        print("No shutdown is recorded.")
    elif not dry_run:
        print("The shutdown is released. This command launches nothing; `tower up --live` launches and resumes.")
    if waiting:
        print("To be resumed by a live Tower:")
        for entry in waiting:
            print("  %s #%d" % (entry.repo, entry.issue))
    if held:
        print("Parked under a hold; Tower resumes each after the hold is released:")
        for entry, text in held:
            print("  %s #%d stays held: %s" % (entry.repo, entry.issue, text))
    if problems:
        print("Problems:")
        for entry, text in problems:
            print("  %s #%d: %s" % (entry.repo, entry.issue, text))
    if paused:
        print("Repos that were paused (their recorded flows are still resumed; new tickets there stay unlaunched): %s"
              % ", ".join(paused))
    if unrecorded and not args.recover:
        print("Marked running with no live driver, and not recorded:")
        for entry in unrecorded:
            print("  %s #%d" % (entry.repo, entry.issue))
        print("Record them, so Tower resumes them, with `%s startup --recover`." % DRIVER)
    for repo in sorted({e.repo for e in waiting}):
        if tower_starting or tower_live(repo):
            continue
        print("warning: Tower for %s is not running live, so nothing there is resumed. Start it with "
              "`tower up --live`, or run:" % repo)
        for entry in waiting:
            if entry.repo == repo:
                print("  python3 -m scripts.flow3 resume %s %d --auto" % (repo, entry.issue))
    return 0


def cmd_inbox(args: Any) -> int:
    scope = _scope_repo(args)
    # Every repo: leave out the ones Tower's Default filter hides. Scoped to one repo: show it even so (#1130, #1508).
    skip = tower_view.repo_filter() if scope is None else tower_view.RepoFilter("view")
    data = inbox.collect(scope, skip_repos=skip)
    print(json.dumps(data, indent=2, sort_keys=True) if args.json
          else inbox.render(data, by_default_filter=skip.source == "views").rstrip("\n"))
    if skip.source == "unreadable":  # on stderr with --json, so stdout stays one JSON document
        print("Tower's saved filters can't be used (%s), so no repo is hidden." % skip.error,
              file=sys.stderr if args.json else sys.stdout)
    return 0


def cmd_ticket_costs(args: Any) -> int:
    since = getattr(args, "since", None)
    if since is not None:
        try:
            # Keep the parsed date: strptime accepts 2026-1-5, but finish dates compare as zero-padded text.
            since = datetime.strptime(since, "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise CliError("--since takes a date as YYYY-MM-DD, got %r" % since)
    rows = ticket_metrics.ticket_rows(flow_home(), _scope_repo(args), since)
    if args.json:
        print(json.dumps(ticket_metrics.rows_json(rows), indent=2, sort_keys=True))
    else:
        print(ticket_metrics.render(rows, args.sort), end="")
    return 0


def _open_cards(flow: FlowDir) -> List[Dict[str, Any]]:
    batch = questions.open_batch(flow)
    return [c for c in (batch or {}).get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]


def _apply(flow: FlowDir, text: str, build_ctx: BuildCtx) -> Tuple[str, bool]:
    """Give one flow the human's words. Returns (what to tell them, whether to send `answered`)."""
    if not _open_cards(flow):
        voice.say(flow, text, source="answer")
        return ("%s: nothing was waiting on a question, so your words were kept as a direction that binds "
                "every later step." % flow.name, False)
    try:
        result = questions.apply_reply(build_ctx(flow), text)
    except FlowStop as exc:  # the reply is on file but was not read (#984): say so, release nothing
        record.journal(flow, "Reply saved but not read: %s" % exc.reason)
        return ("%s: your reply was saved but not read (%s), so nothing was answered and the flow stays "
                "parked. Send it again with `%s answer %s`." % (flow.name, exc.reason, DRIVER, flow.get("issue")),
                False)
    msg = "%s:\n%s" % (flow.name, result["summary"])
    if not result["complete"]:
        return (msg + "\nSome questions are still open; answer them with `%s answer %s`."
                % (DRIVER, flow.get("issue")), False)
    if flow.flow_state().status != "waiting_human":
        return (msg + "\nAll answered. The flow is %s, not waiting, so nothing was restarted."
                % flow.flow_state().status, False)
    record.human_answer(flow, "reply")
    return (msg + "\nAll answered.", True)


def cmd_answer(args: Any, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    flow = _find(args, args.issue)
    _refuse_if_parked_on_steps(flow)
    text = _read_stdin("your answer")
    message, send = _apply(flow, text, build_ctx)
    print(message)
    return _drive(flow, Event("answered"), not args.wait, stages, build_ctx) if send else 0


_HEADER = re.compile(r"^#(\d+):[ \t]?(.*)$")


def split_reply(text: str) -> List[Tuple[int, str]]:
    """Split a multi-ticket reply into (issue, text) blocks. Text before the first header is `0`."""
    blocks: List[Tuple[int, List[str]]] = []
    for line in text.splitlines():
        m = _HEADER.match(line)
        if m:
            blocks.append((int(m.group(1)), [m.group(2)]))
        elif blocks:
            blocks[-1][1].append(line)
        elif line.strip():
            blocks.append((0, [line]))
        # blank lines before any header are dropped
    return [(n, "\n".join(lines).strip("\n")) for n, lines in blocks]


def cmd_reply(args: Any, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    text = _read_stdin("your reply")
    blocks = split_reply(text)
    if any(n == 0 for n, _ in blocks):
        if len(blocks) > 1 or any(n != 0 for n, _ in blocks):
            raise CliError("text before the first `#<issue>:` header: start every block with a header")
        waiting = []
        repo = args.repo or repoconfig.repo_name(_root(args))
        for f in FlowDir.all(repo):
            if f.flow_state().status == "waiting_human" and _open_cards(f):
                waiting.append(f)
        if len(waiting) != 1:
            raise CliError("no `#<issue>:` header and %s: head each block with `#<issue>:`"
                           % ("no ticket has an open question" if not waiting else
                              "several tickets have open questions (%s)"
                              % ", ".join("#%s" % f.get("issue") for f in waiting)))
        blocks = [(int(waiting[0].get("issue")), blocks[0][1])]
    seen = set()
    for n, _ in blocks:
        if n in seen:
            raise CliError("issue #%d has two blocks in the reply" % n)
        seen.add(n)
    flows = [(_find(args, n), body) for n, body in blocks]  # find them all before changing any
    for flow, body in flows:  # refuse before changing any flow
        if body.strip():
            _refuse_if_parked_on_steps(flow)
    worst = 0
    for flow, body in flows:
        if not body.strip():
            print("%s: empty block, skipped." % flow.name)
            continue
        message, send = _apply(flow, body, build_ctx)
        print(message)
        if send:
            worst = max(worst, _drive(flow, Event("answered"), not args.wait, stages, build_ctx))
    return worst


def _refuse_if_held(repo: str, issue: int) -> None:
    """Refuse a start of a held ticket: CliError naming the hold and its release command."""
    holds = hold.holds_for(repo, issue)
    if holds:
        raise CliError("#%d is held: %s" % (issue, hold.reason_text(holds)))


def _scope_of(args: Any) -> Tuple[str, Optional[int]]:
    """The one scope a hold or release names: (ticket, N), (epic, N) or (repo, None). CliError unless exactly one."""
    given = [a for a in (args.issue is not None, args.epic is not None, bool(args.whole_repo)) if a]
    if len(given) != 1:
        raise CliError("give exactly one of ISSUE, --epic N or --whole-repo")
    if args.issue is not None:
        return "ticket", int(args.issue)
    if args.epic is not None:
        return "epic", int(args.epic)
    return "repo", None


def _scope_label(scope: str, target: Optional[int]) -> str:
    if scope == "repo":
        return "the whole repo"
    return "epic #%s" % target if scope == "epic" else "#%s" % target


def _scope_release_cmd(scope: str, target: Optional[int]) -> str:
    if scope == "repo":
        return "flow3 release --whole-repo"
    return "flow3 release --epic %s" % target if scope == "epic" else "flow3 release %s" % target


def _is_held_stop(flow: FlowDir) -> bool:
    st = flow.flow_state()
    return st.status == "stopped" and st.stop is not None and st.stop.cls == "held"


def _classify(repo: str, issue: int) -> Tuple[str, Optional[FlowDir]]:
    """One ticket's hold group: running, not_running, already_held, no_flow or unreadable; with its flow when
    there is a readable one."""
    try:
        flow = FlowDir.find(repo, issue)
        if flow is None:
            return "no_flow", None
        if _is_held_stop(flow):
            return "already_held", flow
        if inbox.is_busy(flow):
            return "running", flow
        return "not_running", flow
    except Exception as exc:  # one broken flow must not stop a hold
        print("#%d: its flow could not be read: %s: %s" % (issue, type(exc).__name__, exc), file=sys.stderr)
        return "unreadable", None


def _fan_out_say(repo: str, scope: str, target: Optional[int], issues: List[int],
                 text: str) -> List[Tuple[int, str, str]]:
    """Give one direction to each issue's flow: (issue, outcome, detail), outcome delivered / skipped / failed.

    The fan-out id is a digest of the repo, the scope, its target and the text. A flow whose latest direction
    carries that id is skipped, so a re-run of the same say only reaches the flows that missed it, even when
    the scope's members changed in between. One failing flow does not stop the others.
    """
    fanout_id = hashlib.sha1(("%s:%s:%s:%s" % (repo, scope, target, text)).encode("utf-8")).hexdigest()[:12]
    out: List[Tuple[int, str, str]] = []
    for issue in issues:
        try:
            flow = FlowDir.find(repo, issue)
            if flow is None:
                out.append((issue, "skipped", "no flow"))
                continue
            if flow.flow_state().status == "done":
                out.append((issue, "skipped", "done"))
                continue
            if voice.has_fanout(flow, fanout_id):
                out.append((issue, "skipped", "already sent"))
                continue
            voice.say(flow, text, source="say", fanout_id=fanout_id)
            out.append((issue, "delivered", ""))
        except Exception as exc:  # one bad flow must not stop the rest
            out.append((issue, "failed", "%s: %s" % (type(exc).__name__, exc)))
    return out


def _read_direction(args: Any) -> str:
    return " ".join(args.text).strip() or _read_stdin("the direction")


def cmd_say(args: Any) -> int:
    if args.epic is not None:
        if args.issue is not None:  # a first word of the direction was read as the issue
            args.text = [str(args.issue)] + list(args.text)
        repo = _repo_of(args)
        issues = hold.epic_members(repo, int(args.epic))
        if not issues:
            raise CliError("epic #%d has no sub-tickets in %s" % (args.epic, repo))
        text = _read_direction(args)
        results = _fan_out_say(repo, "epic", int(args.epic), issues, text)
        for issue, outcome, detail in results:
            print("#%d: %s%s" % (issue, outcome, " (%s)" % detail if detail else ""))
        counts = {k: sum(1 for _, o, _ in results if o == k) for k in ("delivered", "skipped", "failed")}
        print("Direction to epic #%d: %d delivered, %d skipped, %d failed." % (args.epic, counts["delivered"],
                                                                             counts["skipped"], counts["failed"]))
        return 1 if counts["failed"] else 0
    if args.issue is None:
        raise CliError("say needs an ISSUE, or --epic N")
    try:
        issue = int(args.issue)
    except ValueError:
        raise CliError("%r is not an issue number (use --epic N for an epic)" % args.issue)
    flow = _find(args, issue)
    text = _read_direction(args)
    voice.say(flow, text, source="say")
    print("%s: direction saved; it binds every step that starts from now on." % flow.name)
    return 0


def _hold_text(groups: Dict[str, List[int]]) -> List[str]:
    """The grouped list a hold shows: running, not running, already held, no flow."""
    lines = []
    labels = (("running", "running (will stop after their current step)"), ("not_running", "not running"),
              ("already_held", "already held"), ("no_flow", "no flow"),
              ("unreadable", "unreadable flow (counted as covered)"))
    for key, label in labels:
        if groups[key]:
            lines.append("  %s: %s" % (label, ", ".join("#%d" % i for i in groups[key])))
    return lines


def cmd_hold(args: Any) -> int:
    scope, target = _scope_of(args)
    repo = _repo_of(args)
    if scope == "epic":
        hold.covered(repo, scope, target)  # a bad epic places nothing
    # The hold goes down first, so no flow can start a new step while the covered tickets are being listed.
    placed, created = (None, False) if args.dry_run else hold.place(
        repo, scope, target, reason=args.reason or "", placed_by=args.by or "human")
    issues = hold.covered(repo, scope, target)
    groups: Dict[str, List[int]] = {"running": [], "not_running": [], "already_held": [], "no_flow": [],
                                    "unreadable": []}
    flows: Dict[int, FlowDir] = {}
    for issue in issues:
        kind, flow = _classify(repo, issue)
        groups[kind].append(issue)
        if flow is not None:
            flows[issue] = flow
    if placed is None:  # --dry-run
        print("Would hold %s: %d ticket(s)." % (_scope_label(scope, target), len(issues)))
        for line in _hold_text(groups):
            print(line)
        return 0
    assert placed is not None  # only a dry run places nothing
    if created:
        for issue in issues:
            if issue in flows:
                try:
                    flows[issue].event("hold_placed", hold=placed.to_dict())
                except Exception as exc:
                    print("#%d: the hold could not be logged: %s" % (issue, exc), file=sys.stderr)
        running = len(groups["running"])
        print("Held %s: %d tickets (%d running, will stop after their current step; %d not running). "
              "Release with: %s" % (_scope_label(scope, target), len(issues), running, len(issues) - running,
                                    _scope_release_cmd(scope, target)))
    else:
        print("%s is already held (id %s). Release with: %s"
              % (_scope_label(scope, target), placed.id, _scope_release_cmd(scope, target)))
    if args.say is not None:
        results = _fan_out_say(repo, scope, target, issues, args.say)
        for issue, outcome, detail in results:
            print("#%d: %s%s" % (issue, outcome, " (%s)" % detail if detail else ""))
        failed = sum(1 for _, outcome, _detail in results if outcome == "failed")
        if failed:
            print("The hold is in place, but %d message deliveries failed." % failed)
            return 1
    return 0


def _resume_just_launched(flow: FlowDir) -> bool:
    """True when a driver was launched for this flow after its stop was written and may still be starting."""
    try:
        ts = float(json.loads((flow.path / watch.LAUNCH_FILE).read_text(encoding="utf-8"))["ts"])
        stopped_at = (flow.path / "stop.json").stat().st_mtime
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return ts > stopped_at and time.time() - ts <= watch.LAUNCH_GRACE_SECS


def _wait_unlocked(flow: FlowDir) -> bool:
    """Wait, bounded, for the driver that wrote the held stop to let go of the flow. False when it does not."""
    for attempt in range(RELEASE_WAIT_TRIES):
        if attempt:
            time.sleep(LOCK_RETRY_SECS)
        if not inbox.is_running(flow):
            return True
    return False


def _resume_held(flow: FlowDir, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> Tuple[str, str]:
    """Resume one flow stopped as held: (outcome, reason), outcome resumed / starting / moved / failed."""
    if _resume_just_launched(flow):
        return "starting", ""
    if not _wait_unlocked(flow):
        return "failed", "another process is still running it"
    if not _is_held_stop(flow):
        return "moved", ""  # the driver saw the release and carried on by itself
    granted = engine.held_release(flow)
    event = Event("resume", release=bool(granted), release_paths=granted)
    refusal, _ = engine.resume_refusal(flow, event, build_ctx)
    if refusal is not None:
        return "failed", refusal
    if _drive(flow, event, True, stages, build_ctx) != 0:
        return "failed", "the background driver did not start"
    return "resumed", ""


def cmd_release(args: Any, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    scope, target = _scope_of(args)
    repo = _repo_of(args)
    label = _scope_label(scope, target)
    mine = [h for h in hold.active(repo) if h.scope == scope and h.target == target]
    try:
        covered = hold.covered(repo, scope, target)  # before anything is lifted: a bad epic changes nothing
    except ValueError as exc:
        if not mine:
            raise
        covered = []  # the hold exists, so it can always be lifted
        print("warning: the tickets under %s could not be worked out (%s); any flow stopped as held that no "
              "other hold covers will still be resumed." % (label, exc), file=sys.stderr)
    # Every held flow of the repo is a candidate: one that left the epic, or that an earlier release could not
    # resume, would otherwise stay stopped with nothing holding it.
    held_flows: Dict[int, FlowDir] = {}
    for flow in FlowDir.all(repo):
        try:
            if _is_held_stop(flow):
                held_flows[int(flow.get("issue"))] = flow
        except Exception as exc:
            print("warning: flow %s could not be read: %s" % (flow.name, exc), file=sys.stderr)
    issues = sorted(set(covered) | set(held_flows))
    if args.dry_run:
        if mine:
            print("Would release %s (%s)." % (label, hold.reason_text(mine)))
        else:
            print("nothing is held at %s" % label)
        for issue in issues:
            try:
                remaining = [h for h in hold.holds_for(repo, issue) if h not in mine]
                if remaining:
                    if mine and issue in covered:
                        print("  #%d stays held: %s" % (issue, hold.reason_text(remaining)))
                elif issue in held_flows and shutdown.waiting_entry(repo, issue) is not None:
                    print("  #%d would be left to Tower to resume after the shutdown" % issue)
                elif issue in held_flows:
                    print("  #%d would resume (detached)" % issue)
            except Exception as exc:
                print("  #%d could not be read: %s" % (issue, exc))
        return 0
    lifted = hold.lift(repo, scope, target) if mine else None
    if lifted is None:
        stranded = [i for i in sorted(held_flows) if not hold.holds_for(repo, i)]
        if not stranded:
            print("nothing is held at %s" % label)
            return 0
        print("nothing is held at %s; resuming flows left stopped by an earlier release" % label)
        covered, issues = [], stranded
    resumed: List[int] = []
    starting: List[int] = []
    for_tower: List[int] = []
    still: List[Tuple[int, str]] = []
    failed = False
    for issue in issues:
        try:
            candidate = held_flows.get(issue) or FlowDir.find(repo, issue)
            if candidate is None:
                continue
            if lifted is not None and issue in covered:
                candidate.event("hold_released", hold=lifted.to_dict())
            remaining = hold.holds_for(repo, issue)
            if remaining:
                if issue in covered:
                    still.append((issue, hold.reason_text(remaining)))
                # Freed from its human hold while a shutdown drains: record it (a no-op in any other phase),
                # or nothing would bring it back.
                if all(h.scope == hold.SHUTDOWN_SCOPE for h in remaining) and _is_held_stop(candidate):
                    shutdown.add_pending(repo, issue, candidate.name)
                continue
            if issue not in held_flows and not _is_held_stop(candidate):
                continue
            if shutdown.waiting_entry(repo, issue) is not None:
                for_tower.append(issue)
                continue
            outcome, why = _resume_held(candidate, stages, build_ctx)
        except Exception as exc:  # one bad flow must not leave the rest stopped
            outcome, why = "failed", "%s: %s" % (type(exc).__name__, exc)
        if outcome == "resumed":
            resumed.append(issue)
        elif outcome == "starting":
            starting.append(issue)
        elif outcome == "failed":
            failed = True
            still.append((issue, "not resumed: %s. Resume with: python3 -m scripts.flow3 resume %s %d"
                          % (why, repo, issue)))
    if lifted is not None:
        print("Released %s." % label)
    if resumed:
        print("Resumed (detached): %s" % ", ".join("#%d" % i for i in resumed))
    for issue in starting:
        print("#%d: a resume was started moments ago. If it does not run: python3 -m scripts.flow3 resume %s %d"
              % (issue, repo, issue))
    if for_tower:
        live = tower_live(repo)
        for issue in for_tower:
            if live:
                print("#%d: left to Tower, which resumes it after the shutdown." % issue)
            else:
                print("#%d: left to Tower, but no live Tower is running. Start it with `tower up --live`, or run: "
                      "python3 -m scripts.flow3 resume %s %d --auto" % (issue, repo, issue))
    for issue, text in still:
        print("Still held: #%d: %s" % (issue, text))
    return 1 if failed else 0


def cmd_gate(args: Any, build_ctx: BuildCtx) -> int:
    flow = _find(args, args.issue)
    try:
        from scripts.flow3 import mergegate
        screen = getattr(mergegate, "screen")
    except (ImportError, AttributeError) as exc:
        raise CliError("the merge gate screen is not available yet (%s)" % exc)
    print(screen(build_ctx(flow)))
    return 0


def _refuse_if_busy(flow: FlowDir) -> None:
    """Raise FlowBusy now, in this process, when another one holds the run lock. The lock is released before returning."""
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            pass
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None


def _merge_hold(flow: FlowDir) -> Optional[str]:
    """The red-sweep hold for the flow's repo (mainsweep.merge_hold), or None. Fails open with one stderr line."""
    if not flow.get("repo_root"):
        return None
    try:
        root = Path(str(flow.get("repo_root")))
        every = repoconfig.load(root).check_sweep_every
    except Exception as exc:
        print("flow3: could not read the repo's flow.yaml, so the merge is not held for a red sweep: %s" % exc,
              file=sys.stderr)
        return None
    hold = mainsweep.current_hold(root, every, sys.stderr)
    if hold is None:
        return None
    red = mainsweep.current_red(root, every) or {}
    try:
        ticket = int(red.get("fix_ticket") or 0)
    except (TypeError, ValueError):
        ticket = 0
    if ticket > 0 and ticket == int(flow.get("issue") or 0):
        return None  # the marked fix ticket may be built, repaired and merged while main is red
    return "%s %s" % (hold, mainsweep.fix_line(red))


def _choices(flow: FlowDir, args: Any) -> Dict[str, str]:
    """The follow-up choices on the command line, checked against the flow's list; CliError before anything happens."""
    try:
        return signoff.parse_choices(flow, args.followup or [], args.followups)
    except ValueError as exc:
        raise CliError(str(exc)) from None


def _signoff_missing(flow: FlowDir, choices: Mapping[str, str], command: str) -> Optional[str]:
    """The refusal when an item has no choice yet: the list, and `command` with the flags that answer it."""
    left = [str(i["id"]) for i in signoff.unanswered(flow) if str(i["id"]) not in choices]
    if not left:
        return None
    return ("%d issue(s) wait for your yes and have no choice yet: %s. Nothing was filed or merged.\n%s\n"
            "Say what happens to each one, for example with the recommended choices:\n  %s\n"
            "or answer every one you do not name with `--followups recommended` or `--followups leave`."
            % (len(left), ", ".join(left), "\n".join("  " + ln for ln in signoff.summary_lines(flow)),
               signoff.command_hint(flow, command)))


def _apply_signoff(flow: FlowDir, choices: Mapping[str, str], build_ctx: BuildCtx) -> List[signoff.Applied]:
    """File, queue or leave by the choices, print a line for each, and return the items that failed. The caller holds
    the run lock."""
    results = signoff.apply(build_ctx(flow), choices)
    for res in results:
        print("%s: %s" % (res.id, res.line))
    return [res for res in results if not res.ok]


def _signoff_before_merge(flow: FlowDir, args: Any, expect: str, build_ctx: BuildCtx) -> None:
    """
    Settle the sign-off list before a merge: refuse while an item has no choice, then file what was chosen, all under
    the run lock. The flow is read again under it, so nothing is filed for a merge that would not happen: the flow must
    still be at its gate and the worktree at the commit the gate showed. A failed filing stops the merge; items already
    settled are passed over when the command is run again. The lock is released on return, because the driver takes it.
    """
    _choices(flow, args)
    if not signoff.open_items(flow):
        return
    command = "%s merge %d --merge%s%s" % (DRIVER, args.issue, " --expect-head %s" % expect if expect else "",
                                           " --while-red" if args.while_red else "")
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            status = flow.flow_state().status
            if status != "merge_gate":
                raise CliError("%s is %s, not at the merge gate; nothing was filed or merged" % (flow.name, status))
            signoff.drop_fixed(flow, mustdo.fixed_finding_ids(flow))
            choices = _choices(flow, args)
            missing = _signoff_missing(flow, choices, command)
            if missing:
                raise CliError(missing)
            judged = expect or repair_record.repaired_head(flow) or record.merge_reference(flow)
            if judged:
                try:
                    head = gitops.head_sha(Path(str(flow.get("worktree") or "")))
                except (GitError, OSError) as exc:
                    raise CliError("the worktree's commit could not be read (%s); nothing was filed or merged"
                                   % exc) from None
                if not head.startswith(judged):
                    raise CliError("the branch is at %s, not at %s, the commit this merge was decided on; nothing was "
                                   "filed or merged. Run `%s resume %d` to ship it again, then decide."
                                   % (head[:12], judged[:12], DRIVER, args.issue))
            failed = _apply_signoff(flow, choices, build_ctx)
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None
    if failed:
        raise CliError("%s; not merged. Run the same command again to retry, or leave %s with `--followup %s=leave`. "
                       "What was already filed is not filed again."
                       % ("; ".join("%s failed: %s" % (r.id, r.line) for r in failed),
                          "it" if len(failed) == 1 else "one", failed[0].id))


def cmd_signoff(args: Any, build_ctx: BuildCtx) -> int:
    """
    Show the issues flow3 wants to file for a ticket and has no yes for, or answer them. With no follow-up flag it only
    prints the list. Otherwise it takes the run lock without waiting (FlowBusy when a driver holds it) and files, queues
    or leaves by the choices. It works for a flow in any status, also a finished one or one whose worktree is gone, and
    never resumes the flow. Items not named stay on the list. Exit 1 when a filing failed.
    """
    flow = _find(args, args.issue)
    if not (args.followup or args.followups):
        lines = signoff.summary_lines(flow)
        if not lines:
            print("%s: no issue waits for your yes." % flow.name)
            return 0
        print("%s: %d issue(s) wait for your yes:" % (flow.name, len(signoff.open_items(flow))))
        print("\n".join("  " + ln for ln in lines))
        command = "%s signoff %d" % (DRIVER, args.issue)
        print("Answer with, for example:\n  %s" % (signoff.command_hint(flow, command) if signoff.unanswered(flow)
                                                   else command + " --followups recommended"))
        return 0
    _choices(flow, args)
    try:
        with nonblocking_flock(flow.path / ".run.lock"):
            signoff.drop_fixed(flow, mustdo.fixed_finding_ids(flow))
            choices = _choices(flow, args)
            if choices:
                record.human_answer(flow, "signoff")
            failed = _apply_signoff(flow, choices, build_ctx)
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None
    except FileNotFoundError:
        raise CliError("no flow for issue %d" % args.issue) from None
    left = signoff.unanswered(flow)
    if failed:
        raise CliError("%s. Run the same command again to retry, or leave it with `--followup %s=leave`."
                       % ("; ".join("%s failed: %s" % (r.id, r.line) for r in failed), failed[0].id))
    print("%s: %s" % (flow.name, "%d issue(s) still wait for your yes: %s." % (
        len(left), ", ".join(str(i["id"]) for i in left)) if left else "no issue waits for your yes."))
    return 0


def _refuse_unsigned(flow: FlowDir, issue: int) -> None:
    """Raise CliError while issues wait for a yes: putting the flow away would lose them."""
    n = len(signoff.open_items(flow))
    if n:
        raise CliError("%d issue(s) flow3 found still wait for your yes on %s. Answer them first with `%s signoff %d` "
                       "(add `--followups leave` to file none), then run this again."
                       % (n, flow.name, DRIVER, issue))


def _dependents_warning(flow: FlowDir, issue: int) -> str:
    """One line naming the queued tickets that wait on this one (read before a command that may change its row), or
    "" when none do. Only ever a warning."""
    try:
        waiting = tickets.waiting_on(str(flow.get("repo")), issue)
    except Exception:
        return "Could not check which tickets wait on this one."
    return tickets.waiting_text(issue, waiting)


def cmd_merge(args: Any, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    flow = _find(args, args.issue)
    status = flow.flow_state().status
    if status != "merge_gate":
        raise CliError("%s is %s, not at the merge gate" % (flow.name, status))
    expect = (args.expect_head or "").lower()
    if args.expect_head is not None and not (args.do_merge and re.fullmatch(r"[0-9a-f]{7,64}", expect)):
        raise CliError("--expect-head goes with --merge and needs a hex commit sha")
    if args.while_red and not args.do_merge:
        raise CliError("--while-red goes with --merge")
    if (args.followup or args.followups) and not args.do_merge:
        raise CliError("--followup and --followups go with --merge; to answer the list without merging, run "
                       "`%s signoff %d`" % (DRIVER, args.issue))
    if args.do_merge:
        _refuse_open_steps(flow)  # not bypassed by --while-red
        _refuse_if_held(str(flow.get("repo")), int(flow.get("issue") or 0))
        red = _merge_hold(flow)
        if red and not args.while_red:
            raise CliError("%s Merges are held. Fix the default branch and run `%s main-check --force --repo-root %s` "
                           "(a green sweep lifts the hold), or merge this one anyway with `--merge --while-red`."
                           % (red, DRIVER, shlex.quote(str(flow.get("repo_root")))))
        # The head is carried on the event and written by the driver under its run lock (see engine._run_flow).
        _refuse_if_busy(flow)
        _signoff_before_merge(flow, args, expect, build_ctx)
        if red:
            record.journal(flow, "The human merged while the default branch was red (--while-red): %s" % red)
        # --while-red rides on the event: the driver writes it under its run lock, with the red it covers.
        event = Event("merge_decision", decision="merge", expect_head=expect, while_red=bool(args.while_red))
        record.human_answer(flow, "merge")
    elif args.send_back is not None:
        notes = args.send_back.strip()
        if not notes:
            raise CliError("--send-back needs notes saying what to change")
        voice.say(flow, notes, source="send_back")
        mustdo.record_sendback(flow, notes)  # one must-do item per point of the note (#1176)
        record.human_answer(flow, "send_back")
        event = Event("merge_decision", decision="send_back", notes=notes)
    elif args.finish == "sonnet":
        _refuse_if_busy(flow)
        flow.set_data("finish", {"model": "sonnet", "done": False})
        record.journal(flow, "The human asked at the merge gate to finish the open fix items with Sonnet.")
        event = Event("merge_decision", decision="finish")
    elif args.finish == "hand":
        _refuse_if_busy(flow)
        wt = str(flow.get("worktree") or "")
        record.journal(flow, "The human chose at the merge gate to finish the open fix items by hand.")
        print("%s: finish it by hand in %s, commit there, then run `%s resume %d --commit` to ship it and "
              "come back to the gate." % (flow.name, wt or "(the ticket's worktree)", DRIVER, args.issue))
        return 0
    elif args.update:
        _refuse_if_busy(flow)
        record.journal(flow, "The human asked at the merge gate to update the branch from the base.")
        event = Event("merge_decision", decision="update")
    else:
        warning = _dependents_warning(flow, args.issue)
        if warning:
            print(warning)
        event = Event("merge_decision", decision="stop", notes=(args.stop or ""))
    return _drive(flow, event, not args.wait, stages, build_ctx)


ABANDONED_DIR = "_abandoned"


def cmd_recheck(args: Any) -> int:
    """
    Run a stopped flow's fast check again (#1398). Refused for a flow that is not stopped, has no worktree, or is held
    (as `resume` is). Under the run lock it runs `check.fast` in the worktree through the check queue, records the
    result on the flow (see recheck.py) and prints it. No model call; the flow is not resumed and its stop is unchanged.
    --detach checks the refusals here, then runs the check in a background child that logs to recheck.log.
    """
    flow = _find(args, args.issue)
    _refuse_if_held(str(flow.get("repo")), int(args.issue))
    try:
        recheck.refuse_unless_ready(flow)
        if args.detach:
            log_path = flow.path / "recheck.log"
            pid = detach.launch_detached(["recheck", str(args.issue), "--repo", str(flow.get("repo"))], log_path)
            print("%s: rechecking in the background (pid %d). Log: %s. The result shows on the stop's card."
                  % (flow.name, pid, log_path))
            return 0
        rec = recheck.run(flow)
    except recheck.RecheckRefused as exc:
        raise CliError(str(exc)) from None
    except recheck.RecheckBusy as exc:
        raise FlowBusy(str(exc)) from None
    print(recheck.describe(rec))
    return 0


def cmd_raise_budget(args: Any) -> int:
    """
    Record a higher hard spending limit for one ticket stopped on its budget (#1398; see budget_raise.py). Refused for
    any other flow, and for an amount that is not above the limit in force. It changes this flow's record only.
    """
    flow = _find(args, args.issue)
    try:
        rec = budget_raise.run(flow, args.usd)
    except budget_raise.RaiseRefused as exc:
        raise CliError(str(exc)) from None
    except budget_raise.RaiseBusy as exc:
        raise FlowBusy(str(exc)) from None
    print(budget_raise.describe(rec))
    return 0


def cmd_read_note(args: Any) -> int:
    """
    Read what a person typed on a stop card into one of the card's actions (#1398; see stop_note.py). Prints one JSON
    object, a proposal to confirm; no action is run. Words that fit no action are saved as a direction, as `say` does.
    """
    flow = _find(args, args.issue)
    text = _read_stdin("the words")
    try:
        out = stop_note.run(flow, text.strip(), from_suggestion=args.from_suggestion)
    except stop_note.NoteRefused as exc:
        raise CliError(str(exc)) from None
    except stop_note.NoteBusy as exc:
        raise FlowBusy(str(exc)) from None
    print(json.dumps(out))
    return 0


def _already_stopped_note(stopped_names: List[str]) -> str:
    """Added to an abandon error once agents were stopped: those processes are gone even though the flow stayed."""
    if not stopped_names:
        return ""
    return " These agents had already been stopped: %s." % ", ".join(stopped_names)


def cmd_abandon(args: Any, build_ctx: BuildCtx = _default_ctx) -> int:
    """
    Put a flow away: its directory is moved, whole, to `<flow home>/_abandoned/<repo>/`, so it leaves `status`
    and the inbox. Nothing is deleted; the worktree and branch stay as they are, and the output says how to
    remove them for a fresh start. The ticket's registry row is marked removed, so Tower does not launch it again.

    Accepted in every status where no driver is live: stopped, waiting for the person, at the merge gate, or
    running with a dead driver. Refused in any status while a driver is live or still starting, and while
    signoff items wait for a yes. Before the move the open questions, the pull request that stays open and the
    open human steps are shown. A flow that is not stopped needs a confirmation: --yes, or a y at the prompt on a
    terminal; without one nothing is moved. --expect TOKEN must match the summary shown; under the run locks the
    summary is read again and a changed flow is refused. Open human steps on a flow that is not stopped refuse the
    put away unless --drop-steps records them as dropped; a Claude session or a flow3 role may not do that, and
    nothing here starts a driver. Agents left running by a dead driver are stopped before the move; a running
    merge command, or an agent that cannot be verified or stopped, refuses it. If the ticket row cannot be marked
    removed, the flow is moved back, as with `remove`.

    --close-issue closes the issue after the move without asking. Otherwise, on a terminal it asks; only a y closes
    it, and the question names the tickets that closing would let start. Without a terminal or the flag the issue
    stays open. A close that fails is printed and the flow stays put away.

    A flow3 role (FLOW3_ROLE set) may not abandon a flow at all, so an agent reading untrusted text cannot put away
    other tickets. A Claude session without a role may still pass --yes.
    """
    if os.environ.get("FLOW3_ROLE"):
        raise CliError("a flow3 role may not abandon a flow")
    flow = _find(args, args.issue)
    try:
        # Only probed when the lock file exists, so none is created. Refused before anything is shown or asked;
        # the locked check below stays.
        if (flow.path / ".run.lock").exists() and inbox.is_running(flow):
            raise _busy_abandon(flow, args.issue)
        _refuse_unless_put_away(flow)
        _refuse_unsigned(flow, args.issue)
        _refuse_unreadable_agents(flow)
        warning = _dependents_warning(flow, args.issue)
        info = put_away.summary(flow)
    except FileNotFoundError:
        # Another abandon moved the directory between the lookup and this first read.
        raise CliError("no flow for issue %d" % args.issue) from None
    expect = str(getattr(args, "expect", "") or "")
    if expect and expect != info["token"]:
        raise CliError(put_away.CHANGED_TEXT)
    drop_steps = bool(getattr(args, "drop_steps", False))
    asked_close = bool(getattr(args, "close_issue", False))
    close_flags = ["--close-issue"] if asked_close else []
    if put_away.blocking_agents(info):
        agents_dir = flow.path / "agents"
        raise CliError(agents.leftover_note(agents_dir, drop=False)
                       or "an agent of %s is still running, so the flow was not moved" % flow.name)
    via: Optional[human_steps.Via] = None
    if drop_steps:
        try:
            via = _via(args, "drop")
        except CliError:
            raise CliError("`abandon --drop-steps` can't run in a Claude session or a flow3 role. Run it "
                           "yourself.") from None
    elif put_away.needs_step_choice(info):
        waiting_on = [human_steps.plain(s["text"] or s["id"]) for s in info["steps"]]
        if info["panel_waiting"]:
            waiting_on.append("a list of steps is waiting for your answer")
        if "steps" in info["unknown"]:
            waiting_on.append("(could not be read)")
        raise CliError("%s has open human steps: %s. Nothing was moved. To record them as dropped and put the flow "
                       "away, you (not a Claude session) run `%s`."
                       % (flow.name, "; ".join(waiting_on),
                          _abandon_command(flow, args.issue, ["--drop-steps"] + close_flags)))
    for line in put_away.lines(info):
        print(line)
    if warning:
        print(warning)
    if info["merged_hint"]:
        print("If its pull request was merged, close the flow with `%s` instead." % _merged_command(flow, args.issue))
    flags = ["--expect", str(info["token"]), "--yes"] + (["--drop-steps"] if drop_steps else []) + close_flags
    if put_away.needs_yes(info) and not args.yes:
        if not sys.stdin.isatty():
            raise CliError("Nothing was moved. Putting this flow away needs a yes: run `%s` to confirm."
                           % _abandon_command(flow, args.issue, flags))
        # No lock is held while asking.
        if not _says_yes("Put this flow away? [y/N] "):
            print("Nothing was moved.")
            return 1
    # Asked before the move, with no lock held; acted on only after it.
    close_issue = asked_close or (sys.stdin.isatty() and sys.stdout.isatty()
                                  and _says_yes(_close_prompt(flow, args.issue)))
    name = flow.name
    worktree = flow.get("worktree")
    worktree_path = str(worktree) if worktree and Path(str(worktree)).exists() else None
    branch = flow.get("branch")
    repo_root = flow.get("repo_root")
    branch_state = _branch_state(repo_root, str(branch)) if branch else "absent"
    stopped_names: List[str] = []
    dropped: Tuple[str, ...] = ()
    try:
        with _put_away_locks(flow):
            # The lock files move with the directory: flock follows the open file, so the held locks stay valid
            # through the rename. Everything is read again here, under the locks, because a resume or a driver may
            # have changed the flow since it was shown.
            _refuse_unless_put_away(flow)
            _refuse_unsigned(flow, args.issue)
            if put_away.summary(flow)["token"] != info["token"]:
                raise CliError(put_away.CHANGED_TEXT)
            _refuse_unreadable_agents(flow)  # before the scan below, which deletes what it cannot read
            agents_dir = flow.path / "agents"
            try:
                verified, unverified = agents.scan(agents_dir)
            except OSError as e:
                raise CliError("could not read the agents of %s, so the flow was not moved: %s" % (name, e)) from None
            if unverified or any(r.role in MERGE_COMMAND_ROLES for r in verified + unverified):
                raise CliError(agents.leftover_note(agents_dir)
                               or "an agent of %s is still running, so the flow was not moved" % name)
            if verified:
                stopped, failures = agents.stop_all(agents_dir)
                stopped_names = ["%s (pid %d)" % (r.role, r.pid) for r in stopped]
                if failures:
                    raise CliError("could not stop these agents, so %s was not moved: %s%s"
                                   % (name, "; ".join(failures), _already_stopped_note(stopped_names)))
            was_not_fit = _is_not_fit(flow)
            dest = _move_aside(flow)
            # The ticket leaves the queue too: a row left as launched is relaunched by Tower once it has no flow.
            try:
                _mark_removed(flow, dest, dest.parent.name, args.issue, warn_missing=was_not_fit)
            except CliError as e:
                raise CliError("%s%s" % (e, _already_stopped_note(stopped_names))) from None
            if drop_steps:
                dropped = _drop_steps_after_move(dest, via, name)
    except FileNotFoundError:
        # Another abandon moved the directory after this process looked it up.
        raise CliError("no flow for issue %d" % args.issue) from None
    except OSError as e:
        raise CliError("could not move %s: %s; the flow was not moved and is still at %s%s"
                       % (flow.path, e, flow.path, _already_stopped_note(stopped_names))) from None
    _forget_parked(dest.parent.name, args.issue)
    print("Abandoned %s. Its record was moved to %s." % (name, dest))
    show_branch = branch_state in ("exists", "unknown")
    if worktree_path or show_branch:
        print("Left in place: the worktree and branch. Running `%s run %d` again reuses them and starts on the "
              "abandoned work. For a fresh start from the base, first run:" % (DRIVER, args.issue))
        if worktree_path:
            print("  git worktree remove %s" % shlex.quote(worktree_path))
        if show_branch:
            print("  git branch -D %s" % shlex.quote(str(branch)))
    if stopped_names:
        print("Agents stopped: %s." % ", ".join(stopped_names))
    if dropped:
        texts = [human_steps.plain(s["text"] or s["id"]) for s in info["steps"] if s["id"] in dropped]
        print("Steps dropped: %s." % "; ".join(texts))
    if info["pr"] is not None:
        print("Pull request #%d stays open." % int(info["pr"]))
    if close_issue:
        try:
            build_ctx(FlowDir(dest)).provider.close_issue(args.issue)
            print("Issue #%d was closed." % args.issue)
        except Exception as exc:  # the flow is already put away; say the issue was not closed
            print("Issue #%d could not be closed and is still open: %s" % (args.issue, exc))
    else:
        print("Issue #%d stays open." % args.issue)
    return 0


def _busy_abandon(flow: FlowDir, issue: int) -> FlowBusy:
    """The refusal when the run lock is held: it may be a driver (which `hold` pauses) or a short command."""
    return FlowBusy("another process is already running %s. If #%d is being worked on, pause it with `%s hold %d "
                    "--repo %s`; it stops after its current step, then run abandon again. Otherwise try again in a "
                    "moment." % (flow.name, issue, DRIVER, issue, shlex.quote(str(flow.get("repo")))))


def _refuse_unreadable_agents(flow: FlowDir) -> None:
    """Refuse while an agent record cannot be read: it may stand for a process that is still running."""
    bad = agents.unreadable_records(flow.path / "agents")
    if bad:
        raise CliError("%s has an agent record that cannot be read, so the flow was not moved: %s. Check that no agent "
                       "of this flow is still running, delete the file, then run this again."
                       % (flow.name, ", ".join(str(p) for p in bad)))


def _close_prompt(flow: FlowDir, issue: int) -> str:
    """The close-the-issue question. A closed issue counts as a met requirement, so it says what closing starts."""
    try:
        waiting = ["#%d" % n for n in tickets.waiting_on(str(flow.get("repo")), issue)]
    except Exception:
        lead = "Could not check which tickets closing #%d would let start. " % issue
    else:
        who = " and ".join([", ".join(waiting[:-1]), waiting[-1]] if len(waiting) > 1 else waiting)
        lead = ("Closing #%d also lets %s start, although this work was not finished. " % (issue, who)
                if waiting else "")
    return "%sAlso close issue #%d? [y/N] " % (lead, issue)


def _says_yes(prompt: str) -> bool:
    """Ask on the terminal; only y or yes is a yes, and end of input is a no."""
    try:
        answer = input(prompt)
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def _move_aside(flow: FlowDir) -> Path:
    """Move the flow's directory to `<flow home>/_abandoned/<repo>/<name>-<timestamp>` (a free path) and return that
    path. The caller holds the flow's run lock; the lock file moves with the directory."""
    dest_dir = flow_home() / ABANDONED_DIR / flow.path.parent.name
    # The timestamp keeps abandoned records of the same issue apart and sortable.
    dest = _free_path(dest_dir / ("%s-%s" % (flow.name, time.strftime("%Y%m%d-%H%M%S"))))
    dest_dir.mkdir(parents=True, exist_ok=True)
    flow.path.rename(dest)
    return dest


def cmd_run_anyway(args: Any) -> int:
    """
    Run a ticket that flow3 stopped as not for flow3, because the person says so. Records an override bound to the
    text that was judged (the record's text_sha, which --text-sha must match when given), journals it, and resumes
    detached, as `run --detach` does. It lifts nothing else: holds, dependencies, budget and shutdown stay as they are.
    Refused unless the flow is a stopped not_fit flow, checked again under the run lock. Sent again while the
    driver it launched is still starting, it launches nothing; a launch whose process has died can be retried.
    Refused (CliError, the flow not changed) when nothing was judged for the flow (no record, still pending, or no
    text hash or verdict), or when --text-sha is not the judged text. Raises FlowBusy when a driver holds the run
    lock, and CliError 'no flow for issue N' when the flow moved away during the command.
    """
    flow = _find(args, args.issue)
    given = str(args.text_sha or "")
    try:
        # Held until the launch is recorded, so two calls at once cannot both launch. The run lock cannot do
        # this: the detached driver needs it, so it is released before the launch.
        with nonblocking_flock(flow.path / ".run-anyway.lock"):
            with _not_fit_guard(flow, args.issue):
                rec = _judged_record(flow, args.issue)
                judged = str(rec["text_sha"])
                if given and given != judged:
                    raise CliError("#%d's ticket text changed since it was checked, so this run anyway was refused; "
                                   "run `%s run %d` to check the new text" % (args.issue, DRIVER, args.issue))
                if (rec.get("state") == "overridden" and _resume_just_launched(flow)
                        and watch.launch_pending(flow)):
                    print("%s: already starting; nothing more was launched." % flow.name)
                    return 0
                _record_override(flow, rec, judged)
            # The run lock is released before the detached driver takes it.
            with _flow_priority(flow):
                return _detach(flow, ["resume"])
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None
    except FileNotFoundError:
        raise CliError("no flow for issue %d" % args.issue) from None


@contextlib.contextmanager
def _not_fit_guard(flow: FlowDir, issue: int) -> Iterator[None]:
    """
    The two-stage guard shared by run-anyway and remove. The caller already holds .run-anyway.lock. This checks
    that the flow is a stopped not_fit flow, takes .run.lock, and checks again under it, so a resume cannot slip in
    between. A flow that moved away is CliError 'no flow for issue N'; a held .run.lock is FlowBusy. The run lock
    is released when the body exits.
    """
    try:
        _refuse_unless_not_fit(flow)
        with nonblocking_flock(flow.path / ".run.lock"):
            _refuse_unless_not_fit(flow)
            yield
    except FileNotFoundError:
        raise CliError("no flow for issue %d" % issue) from None
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None


def _judged_record(flow: FlowDir, issue: int) -> Dict[str, Any]:
    """The stored record an override may bind to. Refused when nothing was judged: no record, still pending, no text
    hash (including the corrupt-record fallback), or a verdict that is not a known one."""
    rec = suitability.read(flow)
    if (rec is None or rec.get("state") == "pending" or not str(rec.get("text_sha") or "")
            or rec.get("verdict") not in suitability.VERDICTS):
        raise CliError("nothing was judged for issue %d; run it again to re-check" % issue)
    return dict(rec)


def _record_override(flow: FlowDir, rec: Mapping[str, Any], judged: str) -> None:
    """Store the override, bound to the judged text hash, and journal it. Called under the run locks."""
    label = "declined" if rec.get("state") == "declined" else (rec.get("ticket_kind") or "declined")
    suitability.write(flow, dict(rec, state="overridden", override_sha=judged))
    record.journal(flow, "Checked: %s; run anyway by you." % label)
    record.human_answer(flow, "run_anyway")


def cmd_remove(args: Any) -> int:
    """
    Take a ticket that flow3 stopped as not for flow3 off the queue: its flow directory is moved aside as `abandon`
    does, and its registry row is marked removed. The GitHub issue is not touched. Refused unless the flow is a
    stopped not_fit flow, checked again under the run lock. Adding the ticket again starts a fresh check.

    Raises CliError when the flow is not a stopped not_fit flow or moved away ('no flow for issue N'); when the
    person's run anyway is still starting its driver (the record is overridden and a launch is pending, so the flow
    is not removed); when the flow directory cannot be moved (the flow is not changed); or when the registry row
    cannot be marked removed (the directory is moved back, so the flow is unchanged). An overridden record whose
    driver never started is removed normally. Raises FlowBusy when a driver holds a lock. A failure to drop the
    shutdown entry is only a warning.
    """
    flow = _find(args, args.issue)
    warning = _dependents_warning(flow, args.issue)
    try:
        repo = str(flow.get("repo"))
        with nonblocking_flock(flow.path / ".run-anyway.lock"):
            with _not_fit_guard(flow, args.issue):
                if ((suitability.read(flow) or {}).get("state") == "overridden"
                        and _resume_just_launched(flow) and watch.launch_pending(flow)):
                    raise CliError("#%d was just run anyway and its driver is still starting, so it cannot be removed "
                                   "yet; it is not for flow3, but the person chose to run it" % args.issue)
                try:
                    dest = _move_aside(flow)
                except FileNotFoundError:
                    raise
                except OSError as e:
                    raise CliError("could not move %s: %s; the flow was not removed and is still at %s"
                                   % (flow.path, e, flow.path)) from None
                _mark_removed(flow, dest, repo, args.issue)
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None
    except FileNotFoundError:
        raise CliError("no flow for issue %d" % args.issue) from None
    _forget_parked(repo, args.issue)
    print("Removed #%d from the queue. Its record was moved to %s." % (args.issue, dest))
    if warning:
        print(warning)
    print("The GitHub issue stays open. Adding it again (`%s run %d`) starts a fresh check."
          % (DRIVER, args.issue))
    return 0


def _mark_removed(flow: FlowDir, dest: Path, repo: str, issue: int, warn_missing: bool = True) -> None:
    """
    Mark the registry row removed after the flow directory was moved to `dest`. A missing row only warns, and only
    with warn_missing (a flow run outside Tower has none). Any other
    failure moves the directory back to flow.path and raises CliError: the row was not marked, and the flow is
    unchanged. If moving it back fails too, the CliError names both paths and the manual fix.
    """
    try:
        tickets.remove(repo, issue)
    except KeyError:
        if warn_missing:
            print("warning: no ticket row for #%d in %s to mark removed" % (issue, repo), file=sys.stderr)
    except Exception as exc:
        try:
            dest.rename(flow.path)
        except OSError as back:
            raise CliError("could not mark #%d removed (%s), and could not move its record back from %s to %s (%s); "
                           "move it back by hand, then run the command again"
                           % (issue, exc, dest, flow.path, back)) from None
        raise CliError("could not mark #%d removed (%s); the row was not marked removed and the flow is unchanged at %s"
                       % (issue, exc, flow.path)) from None


def _refuse_unless_not_fit(flow: FlowDir) -> None:
    """Raise CliError unless the flow is stopped with class not_fit. flow_state raises FileNotFoundError when the
    flow directory has moved away."""
    st = flow.flow_state()
    if st.status != "stopped" or st.stop is None or st.stop.cls != "not_fit":
        raise CliError("#%d is not a flow stopped as not for flow3" % int(flow.get("issue") or 0))


def _branch_state(repo_root: Any, branch: str) -> str:
    """'exists' or 'absent' for refs/heads/<branch> in the repo checkout; 'unknown' when git cannot say."""
    if not repo_root:
        return "unknown"
    try:
        rc = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", "refs/heads/" + branch],
                            capture_output=True, timeout=30, check=False).returncode
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if rc == 0:
        return "exists"
    if rc == 1:
        return "absent"
    return "unknown"


def cmd_merged_elsewhere(args: Any, build_ctx: BuildCtx) -> int:
    """
    Close a flow whose pull request was merged outside flow3 (by hand, or taken over before flow3 opened
    a PR). flow3 does not merge or check the code itself: it asks the flow's provider for the PR's state,
    and closes the flow only when that state is `merged`. The flow's status is re-read under its run lock.

    Outcomes and exit codes:
      0  closed now (prints the PR, the previous status and stage, and the post-merge commands not run);
         or already done (one line, silent under --quiet); or no flow for the issue in that repo, or the
         flow moved away (e.g. abandoned) during the close (one 'no flow' line, silent under --quiet).
         Running it again after a close changes nothing.
      3  left in place, with the reason and the command to run later: no PR is known (pass --pr); the PR
         is not merged (open, closed, ...); the provider could not say (any error); the flow records a
         branch other than --branch; issues flow3 found still wait for a yes (answer them with `signoff`
         first); or a driver holds the run lock after LOCK_TRIES tries.
    A different --branch is accepted only when the flow recorded no PR and --pr is given (a ticket taken
    over and finished on the caller's own branch). Refused for a recorded PR, a mismatch prints no command.
    The printed command keeps --branch.
      1  an error (the flow is not changed).
    A flow left in place is not changed at all. A PR named by --pr is checked, and its number is kept in
    the record next to the flow's recorded PR, if any.
    """
    repo = _repo_of(args)
    quiet = bool(getattr(args, "quiet", False))
    flow = FlowDir.find(repo, args.issue)
    if flow is None:
        if not quiet:
            print("no flow for #%d in %s; nothing to do" % (args.issue, repo))
        return 0
    if flow.flow_state().status == "done":
        if not quiet:
            print("%s is already done; nothing to do" % flow.name)
        return 0

    recorded_branch = str(flow.get("branch") or "")
    recorded_pr = int(flow.get("pr") or flow.data("ship").get("pr") or 0)
    pr = args.pr if args.pr is not None else (recorded_pr or 0)

    def left(reason: str, hint_pr: Optional[int] = None) -> int:
        hint = pr if hint_pr is None else hint_pr
        cmd = "python3 -m scripts.flow3 merged-elsewhere %d --repo %s" % (args.issue, repo)
        # The command must run as printed: no placeholder. With no PR known, the reason says to pass --pr N,
        # and the command runs as it is once that number is added.
        if hint:
            cmd += " --pr %d" % hint
        if args.branch:
            cmd += " --branch %s" % shlex.quote(args.branch)
        print("%s left in place: %s. To close it later: %s" % (flow.name, reason, cmd))
        return MERGED_ELSEWHERE_LEFT

    def wrong_branch(branch: str, flow_pr: int) -> Optional[int]:
        """The exit code when `branch`, the flow's recorded one, rules out closing; else None."""
        if not (args.branch and branch and branch != args.branch):
            return None
        reason = "its branch is %s, not %s" % (branch, args.branch)
        if flow_pr:
            print("%s left in place: %s, and it recorded PR #%d. Check `flow3 status` before closing it."
                  % (flow.name, reason, flow_pr))
            return MERGED_ELSEWHERE_LEFT
        if args.pr is None:
            return left(reason + "; pass --pr if that branch's merged PR finished this ticket")
        return None

    refused = wrong_branch(recorded_branch, recorded_pr)
    if refused is not None:
        return refused

    if pr == 0:
        return left("no pull request is known; pass --pr")

    def unsigned() -> Optional[int]:
        """The exit code while issues wait for a yes; else None. Closing the flow would hide them."""
        n = len(signoff.open_items(flow))
        if not n:
            return None
        return left("%d issue(s) flow3 found still wait for your yes; first run `%s signoff %d --repo %s` and answer "
                    "them" % (n, DRIVER, args.issue, repo))

    refused = unsigned()
    if refused is not None:
        return refused

    ctx = build_ctx(flow)
    try:
        state = ctx.provider.pr_state(pr)
    except Exception as exc:  # any failure to ask the provider leaves the flow alone
        return left("its state is unknown: %s" % exc)
    if state != "merged":
        return left("PR #%d is %s; nothing was merged, so the flow was not closed" % (pr, state))

    try:
        post = list(ctx.cfg.post_merge)
    except Exception:
        post = []

    try:
        with contextlib.ExitStack() as stack:
            locked = False
            for attempt in range(LOCK_TRIES):
                if attempt:
                    time.sleep(LOCK_RETRY_SECS)
                try:
                    stack.enter_context(nonblocking_flock(flow.path / ".run.lock"))
                    locked = True
                    break
                except LockHeld:
                    continue
            if not locked:
                return left("a driver is running")
            # Re-read under the lock: a driver may have finished the flow, or abandon may have moved it.
            state_now = flow.flow_state()
            if state_now.status == "done":
                if not quiet:
                    print("%s is already done; nothing to do" % flow.name)
                return 0
            # A driver may have recorded a branch or PR while this command was asking the provider.
            fresh_branch = str(flow.get("branch") or "")
            recorded_pr = int(flow.get("pr") or flow.data("ship").get("pr") or 0)
            refused = wrong_branch(fresh_branch, recorded_pr)
            if refused is None:
                refused = unsigned()
            if refused is not None:
                return refused
            if args.pr is None and recorded_pr != pr:
                return left("the recorded PR changed while checking", hint_pr=recorded_pr)
            prev_status, prev_stage = state_now.status, state_now.stage
            new_state, _ = driver_mod.step(state_now, Event("merged_elsewhere"), "")
            flow.set_data("merged_elsewhere", {
                "pr": pr,
                "recorded_pr": recorded_pr or None,
                "at": datetime.now(timezone.utc).isoformat(),
                "previous_status": prev_status,
                "previous_stage": prev_stage,
                "checked_by_flow3": False,
                "post_merge_not_run": post,
            })
            flow.set_flow_state(new_state)
            flow.event("merged_elsewhere", pr=pr, recorded_pr=recorded_pr or None,
                       previous_status=prev_status, previous_stage=prev_stage)
            record.journal(flow, "PR #%d was merged outside flow3; flow3 did not merge or check it. "
                                 "Closed from %s at %s." % (pr, prev_status, prev_stage))
    except FileNotFoundError as exc:
        if flow.path.exists():
            # Not the flow moving away: a missing file inside it. Report it as an error, not as a close.
            raise CliError("merged-elsewhere failed on #%d: %s" % (args.issue, exc)) from exc
        # The flow directory was moved away (e.g. abandoned) during the close.
        if not quiet:
            print("no flow for #%d in %s; nothing to do" % (args.issue, repo))
        return 0

    _forget_parked(flow.path.parent.name, args.issue)
    print("%s: PR #%d was merged outside flow3; the flow is now done (was %s at %s). It stays in status as done; "
          "there is no undo command." % (flow.name, pr, prev_status, prev_stage))
    if post:
        print("Post-merge commands flow3 did not run:")
        for command in post:
            print("  %s" % command)
    else:
        print("No post-merge commands are configured.")
    return 0


DROP_REASON = "The ticket was put away"


def _refuse_unless_put_away(flow: FlowDir) -> None:
    """Raise CliError with put_away.refusal's reason when the flow may not be put away. Reads only; the caller holds
    the run locks when it needs them. flow_state raises FileNotFoundError when the flow directory has moved away."""
    why = put_away.refusal(flow, launching=watch.launch_pending(flow), now=datetime.now(timezone.utc))
    if why:
        raise CliError(why)


@contextlib.contextmanager
def _put_away_locks(flow: FlowDir) -> Iterator[None]:
    """Hold `.run-anyway.lock` then `.run.lock` for the body, as `remove` does. Each try takes both or neither; a
    try that finds one held waits LOCK_RETRY_SECS and tries again, LOCK_TRIES times in all. Raises FlowBusy when
    a driver or another command still holds one after the last try."""
    for attempt in range(LOCK_TRIES):
        with contextlib.ExitStack() as stack:
            try:
                stack.enter_context(nonblocking_flock(flow.path / ".run-anyway.lock"))
                stack.enter_context(nonblocking_flock(flow.path / ".run.lock"))
            except LockHeld:
                pass
            else:
                yield
                return
        if attempt + 1 < LOCK_TRIES:
            time.sleep(LOCK_RETRY_SECS)
    raise _busy_abandon(flow, int(flow.get("issue") or 0))


def _abandon_command(flow: FlowDir, issue: int, flags: List[str]) -> str:
    """The `abandon` command for this flow, with its repo named, and the given flags."""
    return " ".join(["%s abandon %d --repo %s" % (DRIVER, issue, shlex.quote(str(flow.get("repo"))))] + flags)


def _merged_command(flow: FlowDir, issue: int) -> str:
    """The `merged-elsewhere` command for this flow, written out in full."""
    return "%s merged-elsewhere %d --repo %s" % (DRIVER, issue, shlex.quote(str(flow.get("repo"))))


def _drop_steps_after_move(moved: Path, via: Optional[human_steps.Via], name: str) -> Tuple[str, ...]:
    """Record the moved flow's open human steps as dropped, for `abandon --drop-steps`. Called under the run locks,
    after the move. It never starts or resumes anything. A failure is printed and does not undo the put away."""
    flow = FlowDir(moved)
    try:
        dropped = human_steps.drop_all(flow, DROP_REASON, now=_step_now(), via=via or "person")
        for sid in dropped:
            _journal_step(flow, "dropped", sid, via or "person", DROP_REASON)
        return dropped
    except (human_steps.StepError, OSError) as exc:
        print("%s was put away, but its steps could not be recorded as dropped: %s" % (name, exc))
        return ()


def _free_path(path: Path) -> Path:
    """`path`, or the first `path-1`, `path-2`, ... that does not exist yet."""
    candidate, n = path, 0
    while candidate.exists():
        n += 1
        candidate = path.with_name("%s-%d" % (path.name, n))
    return candidate


def _overruled_answer(flow: FlowDir, question_id: str) -> Tuple[bool, Optional[str]]:
    """
    The answer an overrule replaces is the ticket's current decision for that question. Returns whether
    the human gave it (only then is there an epic ruling of the ticket's own to replace), and the batch
    it was given in (`stage:created`; None for a decision recorded before batches were kept, which matches
    any batch). Question ids repeat across batches, so without the batch an overrule of a later answer
    could replace an earlier batch's ruling.
    """
    current = next((d for d in record.read_decisions(flow) if d.get("question_id") == question_id), None)
    if current is None:
        return True, None  # nothing on file to say otherwise: the ledger's own row decides
    answer = current.get("answer")
    source = str(answer.get("source") or "") if isinstance(answer, dict) else ""
    batch = current.get("batch")
    return source == "human", str(batch) if isinstance(batch, str) and batch else None


def _warn_superseded_reuse(flow: FlowDir, rid: str) -> None:
    """
    Warn only: list the tickets already answered from the ruling this overrule replaced, with the
    `overrule` command for each. Nothing in those tickets is changed.
    """
    repo = str(flow.get("repo"))
    doc = epic.group_of(repo, int(flow.get("issue") or 0))
    row = next((r for r in epic.read_rulings(repo, str(doc["id"])) if r.get("id") == rid), None) if doc else None
    old_id = str(row.get("supersedes") or "") if row else ""
    if doc is None or not old_id:
        return
    for r in epic.reusers(doc, old_id):
        print("  #%d [%s] was answered from the superseded ruling %s and is unchanged. To change it: "
              "%s overrule %d %s <%s> --repo %s --reason WHY"
              % (r["issue"], r["question_id"], old_id, DRIVER, r["issue"], r["question_id"],
                 "|".join(r["options"]) or "option", repo))


def cmd_overrule(args: Any) -> int:
    flow = _find(args, args.issue)
    if not args.reason.strip():
        raise CliError("--reason is required: say why you are overruling it")
    principles.mark_overruled(str(flow.get("repo")), flow.name, args.question, args.option, args.reason.strip())
    rid = None
    human, batch_id = _overruled_answer(flow, args.question)
    if human:
        rid = epic.note_overrule(flow, args.question, args.option, args.reason.strip(), batch_id)
    if rid:
        print("%s: your epic ruling for this question is now %s; later questions are checked against it."
              % (flow.name, rid))
        _warn_superseded_reuse(flow, rid)
    voice.say(flow, "Overruled question %s: the answer is now %s. Reason: %s"
              % (args.question, args.option, args.reason.strip()), source="overrule")
    print("%s: recorded. Send the flow back from the gate so the change is made: `%s merge %s --send-back NOTES`."
          % (flow.name, DRIVER, flow.get("issue")))
    return 0


def cmd_epic(args: Any, build_ctx: BuildCtx = _default_ctx) -> int:
    """`epic sweep` and `epic rule` for the group one epic ticket defines (epic_rulings.group_doc)."""
    if args.ecommand not in ("sweep", "rule"):
        raise CliError("epic needs a subcommand: sweep or rule")
    doc = epic.group_doc(args.repo, args.epic)
    if doc is None:
        raise CliError("#%d is not a live epic ticket in %s" % (args.epic, args.repo))
    if args.ecommand == "rule":
        text = " ".join(args.text).strip() or _read_stdin("the rule")
        try:
            rid = epic.state_rule(doc, text)
        except epic.RuleError as exc:
            raise CliError(str(exc))
        print("Epic #%d: rule %s recorded. Open questions in its tickets are checked against it." % (args.epic, rid))
        return 0
    where = epic.epic_dir(args.repo, str(doc["id"]))
    if args.detach:
        argv = ["epic", "sweep", args.repo, str(args.epic)] + (["--answer-only"] if args.answer_only else [])
        pid = detach.launch_detached(argv, where / "sweep.log")
        print("Epic #%d: sweep running in the background (pid %d). Log: %s" % (args.epic, pid, where / "sweep.log"))
        return 0
    try:
        with nonblocking_flock(where / "sweep.lock"):
            lines = epic.sweep(doc, build_ctx, lambda a, p: detach.launch_detached(a, p),
                               max_calls=epic.SWEEP_CALLS_PER_PASS, answer_only=args.answer_only)
    except LockHeld:
        print("Epic #%d: a sweep is already running." % args.epic)
        return 0
    for line in lines:
        print(line)
    print("Epic #%d: sweep done (%d change(s))." % (args.epic, len(lines)))
    return 0


def cmd_wait(args: Any) -> int:
    flow = _find(args, args.issue)
    what = watch.wait_flow(flow, timeout=args.timeout, grace=args.grace)
    text = watch.render(flow, what)
    if args.json:
        state = flow.flow_state()
        out = {"verdict": what, "flow": flow.name, "issue": flow.get("issue"), "status": state.status,
               "stage": state.stage, "text": text}
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        print("FLOW %s" % what)
        print(text.rstrip("\n"))
    return 0


def cmd_drive(args: Any, stages: Mapping[str, engine.StageFn], build_ctx: BuildCtx) -> int:
    flow = FlowDir.find(args.repo, args.issue)
    if flow is None:
        raise CliError("no flow for issue %d in %s" % (args.issue, args.repo))
    if args.event == "merge_decision" and args.decision == "merge":
        _refuse_open_steps(flow)
    if args.detach:
        extra = [args.event, "--decision", args.decision, "--notes", args.notes]
        if args.event == "merge_decision":
            extra += ["--while-red"] if args.while_red else []
            extra += ["--expect-head", args.expect_head] if args.expect_head else []
        extra += ["--release"] if args.release else []
        extra += ["--commit"] if args.commit else []
        for path in args.paths:
            extra += ["--path", path]
        return _detach(flow, extra)
    if args.event == "merge_decision":
        event = Event("merge_decision", decision=args.decision, notes=args.notes, expect_head=args.expect_head,
                      while_red=bool(args.while_red))
    elif args.event == "resume":
        event = Event("resume", release=bool(args.release), release_paths=tuple(args.paths), commit=bool(args.commit))
    else:
        event = Event(args.event)
    with _flow_priority(flow):
        return _run(flow, event, stages, build_ctx)


# -- human steps -----------------------------------------------------------------------------

_MARKS = {"open": "[ ]", "done": "[x]", "dropped": "[-]"}
_WHEN_TEXT = {"before_build": "before the build", "before_merge": "before the merge"}


@contextlib.contextmanager
def _steps_refusals() -> Iterator[None]:
    """A human-steps refusal (StepError, the message is safe to show) becomes a one-line CliError."""
    try:
        yield
    except human_steps.StepError as exc:
        raise CliError(str(exc)) from None


def _via(args: Any, action: str) -> human_steps.Via:
    """check_actor for a step command: 'person' or 'claude_session', or a CliError saying what to do."""
    try:
        return human_steps.check_actor(os.environ, action, confirmed=bool(getattr(args, "confirmed", False)))
    except human_steps.StepError as exc:
        raise CliError(str(exc)) from None


def _need_step_id(args: Any) -> str:
    sid = getattr(args, "step_id", None)
    if not sid:
        raise CliError("give the step id: `%s step list %d` shows them" % (DRIVER, args.issue))
    return str(sid)


def _step_for(book: human_steps.Book, sid: str) -> human_steps.Step:
    try:
        return human_steps.find_step(book.steps, sid)
    except human_steps.StepError as exc:
        raise CliError("%s `%s step list` shows the steps." % (exc, DRIVER)) from None


def _journal_step(flow: FlowDir, action: str, sid: str, via: str, detail: str = "") -> None:
    """One journal line for a step change: what, which step, who. Never the result, a reason's text is kept short."""
    who = "from a Claude session after a yes" if via == "claude_session" else "by a person"
    record.journal(flow, "Human step %s %s %s%s" % (sid, action, who, (": " + detail) if detail else ""))


def _step_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _finished(flow: FlowDir) -> bool:
    return flow.flow_state().status == "done"


def _flow_root(flow: FlowDir, args: Any) -> Path:
    root = flow.get("repo_root")
    return Path(str(root)) if root else _root(args)


def _read_issue(flow: FlowDir, args: Any) -> Tuple[Any, Optional[str]]:
    """(the issue, None) or (None, a short reason) when the provider could not read it."""
    try:
        from scripts.flow3 import provider as provider_mod  # lazy, as _title_for does
        root = _flow_root(flow, args)
        cfg = repoconfig.load(root)
        return provider_mod.for_repo(root, cfg).get_issue(int(flow.get("issue"))), None
    except Exception as exc:  # any failed read: the caller changes nothing
        return None, "%s: %s" % (type(exc).__name__, str(exc)[:200])


def _refresh_steps(flow: FlowDir, args: Any) -> Optional[str]:
    """Read the issue and add its new steps. None when done; the reason when the read failed (nothing changed)."""
    fetched_at = time.time()  # before the read, so a slower, older read never overwrites a newer one
    issue, why = _read_issue(flow, args)
    if why is not None:
        return why
    human_steps.sync(flow, issue, fetched_at=fetched_at)
    return None


def _count_line(v: Optional[Dict[str, Any]]) -> str:
    if not v:
        return "No human steps."
    text = "%d of %d done" % (v["done"], v["total"])
    if v["dropped"]:
        text += ", %d dropped" % v["dropped"]
    return text


def _step_lines(v: Dict[str, Any], issue: int) -> List[str]:
    out: List[str] = []
    for s in v["steps"]:
        out.append("%s %s  %s  %s" % (_MARKS[s["status"]], s["id"], _WHEN_TEXT[s["when"]], human_steps.plain(s["text"])))
        if s["asks"]:
            out.append("      Bring back: %s" % human_steps.plain(s["asks"]))
        bits = ["from the check" if s["source"] == "check" else "from the issue"]
        if s["ticked_in_issue"]:
            bits.append("ticked in the issue")
        if not s["in_issue"]:
            bits.append(human_steps.NO_LONGER_IN_ISSUE)
        if s["via"] == "claude_session":
            bits.append("recorded from a Claude session")
        if s["has_result"]:
            bits.append("result recorded")
        out.append("      " + "; ".join(bits))
        if s["stale"]:
            out.append("      The code changed since you did this")
        if s["status"] == "dropped" and s["reason"]:
            out.append("      Dropped: %s" % human_steps.plain(s["reason"]))
        if s["can_reopen"] and s["status"] != "open":
            out.append("      Reopen: %s step reopen %d %s" % (DRIVER, issue, s["id"]))
    return out


def _panel_lines(v: Dict[str, Any], issue: int) -> List[str]:
    p = v["proposal"] or {}
    found = p.get("found", [])
    out = ["The check found these steps:"]
    for f in found:
        out.append("  %s  %s  (%s)" % (f["id"], human_steps.plain(f["text"]),
                                      _WHEN_TEXT.get(f.get("when"), "before the build")))
        if f.get("asks"):
            out.append("      Bring back: %s" % human_steps.plain(f["asks"]))
    if not found:
        out.append("  (none)")
    out += [
        "Is there also something to build?",
        "  --build build        Build it",
        "  --build steps_only   Only these steps",
        "  --build dont_build   Don't build",
        "Confirm with: %s step confirm %d [--keep ID ...] --build build|steps_only|dont_build" % (DRIVER, issue),
    ]
    return out


def _refuse_open_steps(flow: FlowDir) -> None:
    """Refuse a merge while any human step is open, and name them. --while-red does not bypass this."""
    with _steps_refusals():
        open_steps = human_steps.blocking(human_steps.load(flow).steps, "before_merge")
    if not open_steps:
        return
    n = len(open_steps)
    issue = int(flow.get("issue") or 0)
    lines = ["Merge is off: %d step%s left for you:" % (n, "" if n == 1 else "s")]
    for s in open_steps:
        lines.append("  %s  %s" % (s.id, human_steps.plain(s.text)))
    lines.append("Finish one with `%s step done %d <step id>`, or drop it with `%s step drop %d <step id> --reason "
                 "TEXT`. `%s step list %d` shows them all." % (DRIVER, issue, DRIVER, issue, DRIVER, issue))
    raise CliError("\n".join(lines))


def _refuse_if_parked_on_steps(flow: FlowDir) -> None:
    """Refuse an answer to a flow that is parked on open human steps, and point at the step command."""
    with _steps_refusals():
        book = human_steps.load(flow)
        if book.parked is None:
            return
        waiting = human_steps.blocking(book.steps, book.parked, steps_only=book.steps_only)
    if not waiting:
        return
    issue = int(flow.get("issue") or 0)
    raise CliError("%s is waiting on %d human step%s, so this answer can't go in yet. Finish a step with `%s step "
                   "done %d <step id>`, or drop it with `%s step drop %d <step id> --reason TEXT`; `%s step list %d` "
                   "shows them." % (flow.name, len(waiting), "" if len(waiting) == 1 else "s", DRIVER, issue,
                                    DRIVER, issue, DRIVER, issue))


def _start_answered(flow: FlowDir) -> None:
    """Start the 'answered' run detached, once. Under .run-anyway.lock, so two quick commands start one run."""
    try:
        with nonblocking_flock(flow.path / ".run-anyway.lock"):
            if _resume_just_launched(flow) or watch.launch_pending(flow):
                print("%s: already starting; nothing more was launched." % flow.name)
                return
            if inbox.is_busy(flow):
                print("%s: still running; nothing more was launched." % flow.name)
                return
            print("All done, resuming")
            with _flow_priority(flow):
                _detach(flow, ["answered"])
    except LockHeld:
        print("%s: another command is using this flow; nothing more was launched. If it does not start, run `%s`."
              % (flow.name, engine.resume_command(flow)))


def _after_step_change(flow: FlowDir) -> None:
    """After done, drop or confirm: when the ticket waits on the human and no step blocks it, resume it."""
    if not human_steps.resumable(flow):
        return
    if hold.holds_for(str(flow.get("repo")), int(flow.get("issue") or 0)):
        print("%s: the last step is done. The ticket is held, so it resumes when the hold is lifted." % flow.name)
        return
    if flow.flow_state().status != "waiting_human":
        return
    _start_answered(flow)


def _step_result(step: human_steps.Step, book: human_steps.Book) -> str:
    """The result a step asks for: read from stdin when it is not a terminal, else prompted for. On a terminal the
    paste ends at end of input (Ctrl-D), so a blank line inside a pasted result is kept."""
    if not sys.stdin.isatty():
        return _read_stdin("the result")
    print("Bring back: %s" % human_steps.plain(step.asks))
    print("Paste the result, then press Ctrl-D on a new line to finish. Don't paste secrets. %s"
          % human_steps.result_scope(book))
    lines: List[str] = []
    while True:
        try:
            lines.append(input())
        except EOFError:
            break
    if not "".join(lines).strip():
        raise CliError("no result was pasted, so the step was not marked done")
    return "\n".join(lines).strip("\n")


def cmd_step_list(args: Any) -> int:
    flow = _find(args, args.issue)
    with _steps_refusals():
        why = None if (_finished(flow) or getattr(args, "no_refresh", False)) else _refresh_steps(flow, args)
        v = human_steps.view(flow)
        notes = list(v["notes"]) if v else list(human_steps.load(flow).notes)
    if why is not None:
        print("#%d: the issue could not be read (%s), so the steps below are the stored ones. Nothing changed."
              % (args.issue, why))
    if v is None:
        print("No human steps on #%d." % args.issue)
        for note in notes:
            print("Note: %s" % human_steps.plain(note))
        return 0
    for line in _step_lines(v, args.issue):
        print(line)
    if v["proposal"]:
        for line in _panel_lines(v, args.issue):
            print(line)
    for note in notes:
        print("Note: %s" % human_steps.plain(note))
    print(_count_line(v))
    return 0


def cmd_step_sync(args: Any) -> int:
    flow = _find(args, args.issue)
    if _finished(flow):
        print("%s is finished: nothing to sync." % flow.name)
        return 0
    with _steps_refusals():
        why = _refresh_steps(flow, args)
    if why is not None:
        raise CliError("#%d: the issue could not be read, so nothing changed (%s)." % (args.issue, why))
    print("#%d: steps synced. %s" % (args.issue, _count_line(human_steps.view(flow))))
    return 0


def cmd_step_done(args: Any) -> int:
    if not args.repo:  # the copied "Do it with Claude" command names the repo here (human_steps.claude_prompt)
        args.repo = os.environ.get("FLOW3_REPO") or None
    flow = _find(args, args.issue)
    sid = _need_step_id(args)
    via = _via(args, "done")
    with _steps_refusals():
        book = human_steps.load(flow)
        _step_for(book, sid)
        # Every refusal that does not need the result comes first (already done, locked until the build, past the
        # gate), so a refused paste is never read and never lost. complete() checks again under the lock.
        step = human_steps.check_can_complete(book, sid)
        result = _step_result(step, book) if step.asks else None
        head = (flow.data("ship").get("head") or None) if step.when == "before_merge" else None
        book = human_steps.complete(flow, sid, result, now=_step_now(), head=head, via=via)
    _journal_step(flow, "done", sid, via)
    print("step %s done. %s" % (sid, _count_line(human_steps.view(flow))))
    if step.asks:
        print(human_steps.result_scope(book))
    _after_step_change(flow)
    return 0


def _ask_outcome() -> str:
    answer = input("That was the last step. Is the ticket finished or not happening? [finished / not happening]: ")
    word = answer.strip().lower().replace(" ", "_")
    if word in human_steps.OUTCOMES:
        return word
    raise CliError("answer finished or not_happening; nothing was dropped")


def cmd_step_drop(args: Any) -> int:
    flow = _find(args, args.issue)
    sid = _need_step_id(args)
    via = _via(args, "drop")
    reason = (args.reason or "").strip()
    if not reason:
        raise CliError("give a reason with --reason TEXT")
    with _steps_refusals():
        book = human_steps.load(flow)
        _step_for(book, sid)
        last = book.steps_only and not any(s.status in ("open", "done") and s.id != sid for s in book.steps)
    outcome = args.outcome
    if last and outcome is None:
        if not sys.stdin.isatty():
            raise CliError("That was the last step. Say whether the ticket is finished or not happening: add "
                           "--outcome finished or --outcome not_happening.")
        outcome = _ask_outcome()
    with _steps_refusals():
        human_steps.drop(flow, sid, reason, now=_step_now(), outcome=outcome, via=via)
    _journal_step(flow, "dropped", sid, via, human_steps.plain(reason)[:200])
    print("step %s dropped. %s" % (sid, _count_line(human_steps.view(flow))))
    _after_step_change(flow)
    return 0


def cmd_step_reopen(args: Any) -> int:
    flow = _find(args, args.issue)
    sid = _need_step_id(args)
    via = _via(args, "reopen")
    with _steps_refusals():
        human_steps.reopen(flow, sid)
    _journal_step(flow, "reopened", sid, via)
    print("step %s reopened. %s" % (sid, _count_line(human_steps.view(flow))))
    return 0


def cmd_step_confirm(args: Any) -> int:
    flow = _find(args, args.issue)
    _via(args, "confirm")
    if args.build is None:
        raise CliError("choose what to build: --build build, steps_only or dont_build")
    with _steps_refusals():
        human_steps.confirm(flow, list(args.keep or []), args.build)
    record.journal(flow, "Human steps panel answered by a person: build %s, %d found step%s kept"
                   % (args.build, len(args.keep or []), "" if len(args.keep or []) == 1 else "s"))
    print("Recorded: build %s. %s" % (args.build, _count_line(human_steps.view(flow))))
    _after_step_change(flow)
    return 0


def cmd_step_prompt(args: Any) -> int:
    flow = _find(args, args.issue)
    sid = _need_step_id(args)
    with _steps_refusals():
        text = human_steps.claude_prompt(flow, sid)
    print(text)
    return 0


def cmd_step(args: Any) -> int:
    handlers = {
        "list": cmd_step_list, "sync": cmd_step_sync, "done": cmd_step_done, "drop": cmd_step_drop,
        "reopen": cmd_step_reopen, "confirm": cmd_step_confirm, "prompt": cmd_step_prompt,
    }
    handler = handlers.get(getattr(args, "stepcmd", None) or "")
    if handler is None:
        raise CliError("step needs a subcommand: list, sync, done, drop, reopen, confirm or prompt")
    return handler(args)


def main(argv: Optional[List[str]] = None,
         stages: Optional[Mapping[str, engine.StageFn]] = None,
         build_ctx: Optional[BuildCtx] = None) -> int:
    stage_map: Mapping[str, engine.StageFn] = stages if stages is not None else stages_mod.REGISTRY
    ctx_fn: BuildCtx = build_ctx if build_ctx is not None else _default_ctx
    try:
        args = _parser().parse_args(argv)
        cmd = args.command
        if cmd is None:
            raise CliError("no command given (try `%s --help`)" % DRIVER)
        if cmd in awake.HOLDING_COMMANDS:
            awake.hold()
        if cmd == "init":
            return cmd_init(args)
        if cmd == "doctor":
            return cmd_doctor(args)
        if cmd == "main-check":
            return cmd_main_check(args)
        if cmd == "tests-command":
            return cmd_tests_command(args)
        if cmd == "principles":
            return cmd_principles(args)
        if cmd == "profile":
            return cmd_profile(args)
        if cmd in ("run", "start", "resume"):
            # Remove leftover scratch folders from dead runs before work starts (never raises).
            try:
                scratch.sweep(_root(args) if getattr(args, "repo_root", None) else None)
            except Exception:
                pass
        if cmd in ("run", "start"):
            return cmd_run(args, stage_map, ctx_fn)
        if cmd == "resume":
            return cmd_resume(args, stage_map, ctx_fn)
        if cmd == "priority":
            return cmd_priority(args)
        if cmd == "status":
            return cmd_status(args)
        if cmd == "inbox":
            return cmd_inbox(args)
        if cmd == "ticket-costs":
            return cmd_ticket_costs(args)
        if cmd == "answer":
            return cmd_answer(args, stage_map, ctx_fn)
        if cmd == "reply":
            return cmd_reply(args, stage_map, ctx_fn)
        if cmd == "say":
            return cmd_say(args)
        if cmd == "hold":
            return cmd_hold(args)
        if cmd == "release":
            return cmd_release(args, stage_map, ctx_fn)
        if cmd == "shutdown":
            return cmd_shutdown(args)
        if cmd == "startup":
            return cmd_startup(args, ctx_fn)
        if cmd == "gate":
            return cmd_gate(args, ctx_fn)
        if cmd == "merge":
            return cmd_merge(args, stage_map, ctx_fn)
        if cmd == "merged-elsewhere":
            return cmd_merged_elsewhere(args, ctx_fn)
        if cmd == "overrule":
            return cmd_overrule(args)
        if cmd == "signoff":
            return cmd_signoff(args, ctx_fn)
        if cmd == "abandon":
            return cmd_abandon(args, ctx_fn)
        if cmd == "run-anyway":
            return cmd_run_anyway(args)
        if cmd == "remove":
            return cmd_remove(args)
        if cmd == "read-note":
            return cmd_read_note(args)
        if cmd == "raise-budget":
            return cmd_raise_budget(args)
        if cmd == "recheck":
            return cmd_recheck(args)
        if cmd == "wait":
            return cmd_wait(args)
        if cmd == "stop-screen":
            print(record.stop_screen(_find(args, args.issue)))
            return 0
        if cmd == "why":
            print(record.why(_find(args, args.issue), args.query))
            return 0
        if cmd == "step":
            return cmd_step(args)
        if cmd == "drive":
            return cmd_drive(args, stage_map, ctx_fn)
        if cmd == "epic":
            return cmd_epic(args, ctx_fn)
        raise CliError("unknown command %r" % cmd)
    except SystemExit as exc:  # --help
        return int(exc.code or 0) if isinstance(exc.code, int) else 0
    except (CliError, engine.FlowGone, engine.ResumeRefused) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except shutdown.ShutdownError as exc:
        print("%s; clear it with `%s shutdown --cancel`" % (exc, DRIVER), file=sys.stderr)
        return 1
    except (FlowBusy, ConfigError, ProviderError, FileExistsError, GitError, ValueError, RuntimeError) as exc:
        print("%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1
