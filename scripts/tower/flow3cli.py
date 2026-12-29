"""Tower flow3 gateway: the only place a flow3 command is run.

Every method builds an argv list (never a shell string), runs it through an injectable
runner, and returns a result dict. With dry_run (the default) nothing is run and the
argv is returned with exit None. No method adds --wait, so flow3 never drives a flow
inside a gateway call.

``reply`` and ``answer_option`` may make a synchronous voice-model call inside flow3 before they
detach (up to about 300 s), so they run with ``answer_timeout`` (default 900 s) instead of the
general ``timeout``. A timed-out call returns exit 124 with ``timed_out`` True. Every call that
drives a flow passes the ticket's priority as ``FLOW3_PRIORITY``. Option values are passed in the
``--opt=value`` form so text that starts with ``-`` is never read as an option.
"""
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

PREFIX = ["python3", "-m", "scripts.flow3"]
# A step command is a person's click in Tower, even when Tower was started from a Claude session: flow3 must
# not see CLAUDECODE, or it would treat the click as a Claude session (and refuse drop, reopen and confirm).
STEP_UNSET_ENV: Tuple[str, ...] = ("CLAUDECODE",)
TIMEOUT_EXIT = 124
ANSWER_TIMEOUT = 900.0
# scripts/tower/flow3cli.py -> the claude-helpers root, where `-m scripts.flow3` resolves.
HELPERS_ROOT = str(Path(__file__).resolve().parent.parent.parent)

Runner = Callable[[List[str], Optional[bytes], Dict[str, str], float, Optional[str]], Tuple[int, str, str]]


def default_runner(argv: List[str], stdin_bytes: Optional[bytes], env: Dict[str, str],
                   timeout: float, cwd: Optional[str]) -> Tuple[int, str, str]:
    """Run argv with no shell; stdin is passed as bytes and output decoded as utf-8."""
    proc = subprocess.run(
        argv, input=stdin_bytes if stdin_bytes is not None else b"", capture_output=True,
        env=env, timeout=timeout, cwd=cwd, check=False)
    return (proc.returncode, proc.stdout.decode("utf-8", errors="replace"),
            proc.stderr.decode("utf-8", errors="replace"))


class Gateway:
    def __init__(self, dry_run: bool = True, runner: Optional[Runner] = None,
                 timeout: float = 120.0, cwd: Optional[str] = HELPERS_ROOT,
                 answer_timeout: float = ANSWER_TIMEOUT) -> None:
        self.dry_run = dry_run
        self.runner: Runner = runner if runner is not None else default_runner
        self.timeout = timeout
        self.answer_timeout = answer_timeout
        self.cwd = cwd

    def _go(self, args: List[str], stdin_bytes: Optional[bytes] = None,
            env_extra: Optional[Dict[str, str]] = None, timeout: Optional[float] = None,
            unset_env: Tuple[str, ...] = ()) -> Dict[str, Any]:
        argv = PREFIX + args
        limit = self.timeout if timeout is None else timeout
        result: Dict[str, Any] = {"argv": argv, "exit": None, "stdout": "", "stderr": "",
                                  "dry_run": self.dry_run, "stdin": stdin_bytes, "timed_out": False,
                                  "env": dict(env_extra or {})}
        if self.dry_run:
            return result
        env = dict(os.environ)
        env.update(env_extra or {})
        for name in unset_env:  # a child variable removed on purpose (see STEP_UNSET_ENV)
            env.pop(name, None)
        try:
            code, out, err = self.runner(argv, stdin_bytes, env, limit, self.cwd)
        except subprocess.TimeoutExpired:
            code, out, err = TIMEOUT_EXIT, "", "timed out after %s seconds" % limit
            result["timed_out"] = True
        result.update(exit=code, stdout=out, stderr=err)
        return result

    @staticmethod
    def _prio(priority: Optional[int]) -> Dict[str, str]:
        # 0 is a real priority: only None (not given) passes no FLOW3_PRIORITY.
        return {"FLOW3_PRIORITY": str(priority)} if priority is not None else {}

    def run_detached(self, repo_root: str, issue: int, title: str, priority: int,
                     repo: Optional[str] = None) -> Dict[str, Any]:
        name = repo if repo is not None else Path(str(repo_root)).name
        return self._go(["run", str(issue), "--repo", name, "--repo-root", str(repo_root),
                         "--title=%s" % title, "--detach"], env_extra=self._prio(priority))

    def resume(self, repo: str, issue: int, priority: Optional[int] = None, *, auto: bool = False) -> Dict[str, Any]:
        """A detached `flow3 resume`. ``auto`` marks Tower's own heal resume (``--auto``), which is not recorded
        as a human answer (#1130)."""
        return self._go(["resume", repo, str(issue), "--detach"] + (["--auto"] if auto else []),
                        env_extra=self._prio(priority))

    def resume_check(self, repo: str, issue: int) -> Dict[str, Any]:
        """`flow3 resume --check-only`: exit 0 when a resume would be accepted now. It starts nothing."""
        return self._go(["resume", repo, str(issue), "--check-only"])

    def abandon(self, repo: str, issue: int, *, yes: bool = False, expect: str = "",
                drop_steps: bool = False, close_issue: bool = False) -> Dict[str, Any]:
        """`flow3 abandon`: put a flow away (Tower's confirmed Put away, #1394). flow3 refuses a live driver, a
        changed flow and an unconfirmed one. ``yes`` confirms, ``expect`` is the token the person saw,
        ``drop_steps`` drops open human steps (never starts a driver) and ``close_issue`` also closes the issue;
        that calls GitHub, so it gets the long limit."""
        args = ["abandon", str(issue), "--repo", repo]
        if yes:
            args.append("--yes")
        if expect:
            args += ["--expect", expect]
        if drop_steps:
            args.append("--drop-steps")
        if close_issue:
            args.append("--close-issue")
        return self._go(args, timeout=self.answer_timeout if close_issue else None,
                        unset_env=STEP_UNSET_ENV if drop_steps else ())

    @staticmethod
    def _followup_args(followups: Mapping[str, str]) -> List[str]:
        return ["--followup=%s=%s" % (key, choice) for key, choice in followups.items()]

    def signoff(self, repo: str, issue: int, followups: Mapping[str, str]) -> Dict[str, Any]:
        """`flow3 signoff`: answer the issues flow3 wants to file (#1290). It never resumes the flow. Filing calls
        GitHub, so it gets the long limit."""
        return self._go(["signoff", str(issue), "--repo", repo] + self._followup_args(followups),
                        timeout=self.answer_timeout)

    def recheck(self, repo: str, issue: int) -> Dict[str, Any]:
        """A detached `flow3 recheck`: run a stopped flow's fast check again, no model call, no resume (#1398).
        flow3 refuses a flow that is not stopped, has no worktree or is held."""
        return self._go(["recheck", str(issue), "--repo", repo, "--detach"])

    def raise_budget(self, repo: str, issue: int, usd: float) -> Dict[str, Any]:
        """`flow3 raise-budget`: a higher hard limit for one budget-stopped flow (#1398). flow3 refuses any other flow
        and an amount not above the limit in force; the flow is not resumed."""
        return self._go(["raise-budget", str(issue), "--repo", repo, "--usd=%s" % usd])

    def read_note(self, repo: str, issue: int, text: str, from_suggestion: bool = False) -> Dict[str, Any]:
        """`flow3 read-note`: read words typed on a stop card (stdin) into a proposed action, printed as JSON. It may
        make one model call, so it gets the long limit; it runs no action."""
        flag = ["--from-suggestion"] if from_suggestion else []
        return self._go(["read-note", str(issue), "--repo", repo] + flag, stdin_bytes=text.encode("utf-8"),
                        timeout=self.answer_timeout)

    def say(self, repo: str, issue: int, text: str) -> Dict[str, Any]:
        """`flow3 say`: give one flow a direction that binds its later steps (the text goes on stdin)."""
        return self._go(["say", str(issue), "--repo", repo], stdin_bytes=text.encode("utf-8"))

    def commit_resume(self, repo: str, issue: int, priority: Optional[int] = None) -> Dict[str, Any]:
        return self._go(["resume", repo, str(issue), "--commit", "--detach"],
                        env_extra=self._prio(priority))

    def drive_answered(self, repo: str, issue: int, priority: Optional[int] = None) -> Dict[str, Any]:
        """Send on a parked flow whose questions are all answered (a detached `drive ... answered`)."""
        return self._go(["drive", repo, str(issue), "answered", "--detach"], env_extra=self._prio(priority))

    def epic_sweep(self, repo: str, epic: int) -> Dict[str, Any]:
        """Start one detached sweep of an epic group's open cards against its rulings."""
        return self._go(["epic", "sweep", repo, str(epic), "--answer-only", "--detach"])

    def epic_rule(self, repo: str, epic: int, text: str) -> Dict[str, Any]:
        """Add a stated rule to an epic group's ledger (the text goes on stdin, never as an option)."""
        return self._go(["epic", "rule", repo, str(epic)], stdin_bytes=text.encode("utf-8"))

    @staticmethod
    def _scope_args(scope: str, target: Optional[int]) -> List[str]:
        """The flow3 scope words: an issue number, --epic N, or --whole-repo."""
        if scope == "ticket":
            return [str(target)]
        if scope == "epic":
            return ["--epic", str(target)]
        if scope == "repo":
            return ["--whole-repo"]
        raise ValueError("unknown hold scope: %r" % (scope,))

    def hold(self, repo: str, scope: str, target: Optional[int], reason: str,
             say: Optional[str] = None) -> Dict[str, Any]:
        """Hold a ticket, an epic group or the whole repo (flow3 parks each flow at its next stage boundary)."""
        # --opt=value keeps text that starts with "-" from being read as an option (see the module docstring).
        args = ["hold"] + self._scope_args(scope, target) + ["--repo", repo, "--reason=%s" % reason, "--by", "tower"]
        if say:
            args.append("--say=%s" % say)
        return self._go(args)

    def release(self, repo: str, scope: str, target: Optional[int]) -> Dict[str, Any]:
        """Lift a hold on a ticket, an epic group or the whole repo."""
        # A release resumes every held flow in turn and may wait for each one to let go, so it gets the long limit:
        # a kill part-way would leave flows lifted but not resumed.
        return self._go(["release"] + self._scope_args(scope, target) + ["--repo", repo],
                        timeout=self.answer_timeout)


    def release_resume(self, repo: str, issue: int, priority: Optional[int] = None) -> Dict[str, Any]:
        return self._go(["resume", repo, str(issue), "--release", "--detach"],
                        env_extra=self._prio(priority))

    def commit_release_resume(self, repo: str, issue: int, priority: Optional[int] = None) -> Dict[str, Any]:
        return self._go(["resume", repo, str(issue), "--commit", "--release", "--detach"],
                        env_extra=self._prio(priority))

    def reply(self, repo: str, issue: int, text: str, priority: Optional[int] = None) -> Dict[str, Any]:
        stdin = ("#%d:\n" % issue).encode() + text.encode("utf-8")
        return self._go(["reply", "--repo", repo], stdin_bytes=stdin, env_extra=self._prio(priority),
                        timeout=self.answer_timeout)

    def answer_option(self, repo: str, issue: int, card: str, option: str,
                      priority: Optional[int] = None) -> Dict[str, Any]:
        return self._go(["answer", str(issue), "--repo", repo],
                        stdin_bytes=("%s: %s\n" % (card, option)).encode(), env_extra=self._prio(priority),
                        timeout=self.answer_timeout)

    def run_anyway(self, repo: str, issue: int, text_sha: str, priority: Optional[int] = None) -> Dict[str, Any]:
        """Record an override for a not_fit flow bound to the judged text hash, then resume it (flow3 refuses a stale hash)."""
        return self._go(["run-anyway", str(issue), "--text-sha", text_sha], env_extra=self._prio(priority))

    def remove_not_fit(self, repo: str, issue: int) -> Dict[str, Any]:
        """Move a stopped not_fit flow aside (flow3 refuses any other flow)."""
        return self._go(["remove", str(issue)])

    def merge(self, repo: str, issue: int, action: str, notes: str,
              priority: Optional[int] = None, expect_head: Optional[str] = None,
              followups: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
        if followups and action != "merge":
            raise ValueError("followups go only with the action merge")
        if action == "merge":
            decision = ["--merge"]
            if expect_head:
                decision.append("--expect-head=%s" % expect_head)
            decision += self._followup_args(followups or {})
        elif action == "send_back":
            if not notes.strip():
                raise ValueError("send_back needs notes")
            decision = ["--send-back=%s" % notes]
        elif action == "finish_sonnet":
            decision = ["--finish=sonnet"]
        elif action == "finish_hand":
            decision = ["--finish=hand"]
        elif action == "update":
            decision = ["--update"]
        elif action == "stop":
            decision = ["--stop=%s" % notes] if notes else ["--stop"]
        else:
            raise ValueError("unknown merge action: %r" % (action,))
        # Filing the answered follow-ups calls GitHub before the merge starts, so a merge with them gets the long limit.
        return self._go(["merge", str(issue), "--repo", repo] + decision, env_extra=self._prio(priority),
                        timeout=self.answer_timeout if followups else None)


    # ---- human steps: the result is only ever sent on stdin --------------------------------------
    def _step(self, args: List[str], stdin_bytes: Optional[bytes] = None,
              timeout: Optional[float] = None) -> Dict[str, Any]:
        return self._go(["step"] + args, stdin_bytes=stdin_bytes, unset_env=STEP_UNSET_ENV, timeout=timeout)

    def step_done(self, repo: str, issue: int, step: str, result: Optional[str] = None) -> Dict[str, Any]:
        """Mark a step done. A pasted result goes on stdin; it is never an argument, so it is never in argv."""
        stdin = result.encode("utf-8") if result is not None else None
        return self._step(["done", str(issue), step, "--repo", repo], stdin_bytes=stdin)

    def step_drop(self, repo: str, issue: int, step: str, reason: str,
                  outcome: Optional[str] = None) -> Dict[str, Any]:
        args = ["drop", str(issue), step, "--repo", repo, "--reason=%s" % reason]
        if outcome:
            args.append("--outcome=%s" % outcome)
        return self._step(args)

    def step_reopen(self, repo: str, issue: int, step: str) -> Dict[str, Any]:
        return self._step(["reopen", str(issue), step, "--repo", repo])

    def step_confirm(self, repo: str, issue: int, keep: Sequence[str], build: str) -> Dict[str, Any]:
        args = ["confirm", str(issue), "--repo", repo]
        if keep:
            args += ["--keep"] + list(keep)  # step ids are plain hex, so none can read as an option
        return self._step(args + ["--build=%s" % build])

    def step_prompt(self, repo: str, issue: int, step: str) -> Dict[str, Any]:
        return self._step(["prompt", "--repo", repo, "--", str(issue), step])

    def step_sync(self, repo: str, issue: int) -> Dict[str, Any]:
        # Run inside the orchestrator tick, so it gets a short limit.
        return self._step(["sync", str(issue), "--repo", repo], timeout=20.0)
