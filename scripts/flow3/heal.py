"""
Classify every failure and apply its bounded automatic response (PLAN.md section 5).

Every response is bounded exactly as the table says, recorded as a `heal` event plus a journal line, and
ends either in success or in a `FlowStop` that carries the class, a reason, the evidence file and what
was already tried. No module but runner.py launches `claude`; everything here goes through `runner.run`.
"""

import dataclasses
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from scripts.flow3 import (account, budget_raise, check_attempts, check_errors, checks, config, entries, gitops, human_steps,
                           main_red, record, runner, schemas)
from scripts.flow3.context import Ctx
from scripts.flow3.steps.common import API_ERROR_MARKER, OUT_OF_TURNS_MARKER
from scripts.flow3.types import (MAX_FAILING_TESTS, STOP_FOR, CallResult, CallSpec, CheckRun, Failure,
                                 FlowStop)
from scripts.workflow import check_queue

# Replaced in tests so waits do not take real time.
_sleep = time.sleep

_OK_LIMIT_STATUSES = ("allowed", "allowed_warning")
_LIMIT_WORDING = re.compile(r"usage limit|rate limit|overloaded", re.IGNORECASE)
_BACKOFF_FIRST_SECS = 60.0
_BACKOFF_CAP_SECS = 1800.0

# Name-extracting patterns for failed-test lines. checks.FAILED_TEST detects the same runners' failure
# lines without extracting names. A new runner format must be added to both.
_FAILED_TEST_LINES = (
    re.compile(r"^\s*(?:FAILED|FAIL|ERROR)[: ]+(\S.*?)\s*$"),
    re.compile(r"^\s*(?:✗|✘|×|\(fail\))\s*(\S.*?)\s*$"),
    re.compile(r"^test (\S.*?) \.\.\. FAILED\s*$"),
    re.compile(r"^\s*not ok \d+\s*-?\s*(\S.*?)\s*$"),
)
_MAX_NAMES = MAX_FAILING_TESTS
_OUTPUT_READ_CAP = 16 * 1024 * 1024
_DEP_READ_CAP = 200 * 1024
_TIMING = re.compile(r"\s*[\[(]\d+(?:\.\d+)?\s*m?s[\])]\s*$")
_BLOCKED_TEXT_CAP = 300
_MIN_QUOTE = 60  # room kept for the worker's quote in a fixed stop reason, before `what` is sized
# The start of a `remaining` entry for a unit whose worker listed nothing and whose files cannot be enumerated.
# Descriptive only: it states what is unknown and gives no next step, since the right next step depends on the stop.
UNKNOWN_REMAINING = "unknown: the worker did not list what is left"


class Shortfall(Exception):
    """A writing call ran out of turns (`unit-shortfall`). write_call handles it. Raised only when a writing call stops at its turn cap."""

    def __init__(self, result: CallResult) -> None:
        super().__init__("unit shortfall: %s call ran out of turns" % result.role)
        self.result = result


# ---------------------------------------------------------------------------------------------
# Classification (pure)
# ---------------------------------------------------------------------------------------------

def _denied_commands(result: CallResult) -> List[str]:
    names: List[str] = []
    for denial in result.permission_denials:
        tool_input = denial.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if isinstance(command, str) and command.strip():
            names.append(command.strip())
        else:
            names.append(str(denial.get("tool_name") or "unknown tool"))
    return names


def _is_limit(result: CallResult) -> bool:
    info = result.rate_limit
    if isinstance(info, dict) and info.get("status") is not None \
            and info.get("status") not in _OK_LIMIT_STATUSES:
        return True
    if result.api_error_status in (429, 529):
        return True
    return bool(_LIMIT_WORDING.search(result.result_text or "") or _LIMIT_WORDING.search(result.stderr or ""))


def ran_out_of_turns(result: CallResult) -> bool:
    """True when the call stopped at its turn cap."""
    return result.subtype == "error_max_turns" or result.terminal_reason == "max_turns"


def classify_call(result: CallResult, spec: CallSpec) -> Optional[Failure]:
    """The failure a call shows, or None when it is good. Reads is_error and terminal_reason before subtype."""
    if result.ok:
        return None
    if result.permission_denials:
        cmds = _denied_commands(result)
        return Failure("denied", "a step needed a tool outside its allowlist: %s" % "; ".join(cmds),
                       detail={"commands": cmds})
    if _is_limit(result):
        return Failure("limit", "usage or rate limit reached (%s)" % (
            result.api_error_status or (result.rate_limit or {}).get("status") or "limit wording"))
    if not result.parsed and (result.stderr or "").startswith(account.ERROR_PREFIX):
        return Failure("transient", result.stderr.strip(), detail={"no-retry": True})
    if not result.parsed and (result.stderr or "").lstrip().startswith("Error: --"):
        return Failure("transient", "the driver passed a bad argument to claude: %s"
                       % result.stderr.strip()[:200], detail={"no-retry": True})
    status = result.api_error_status
    if status is not None and 400 <= status < 500 and status != 429:
        return Failure("transient", "claude %s %d: %s"
                       % (API_ERROR_MARKER, status, (result.result_text or "").strip()[:200]), detail={"no-retry": True})
    if ran_out_of_turns(result):
        if spec.writes:
            return Failure("unit-shortfall", "the %s call %s" % (spec.role, OUT_OF_TURNS_MARKER))
        return Failure("transient", "the %s call %s" % (spec.role, OUT_OF_TURNS_MARKER))
    if result.timed_out:
        return Failure("transient", "the %s call timed out" % spec.role)
    if result.exit_code < 0 or result.exit_code > 128:
        # `run` marks the stop as about the run, not this call: a resume may succeed (see FlowStop.resumable).
        return Failure("transient", "the claude process was killed (exit %d)" % result.exit_code,
                       detail={"run": True})
    if not result.parsed:
        if "No conversation found" in (result.stderr or ""):
            return Failure("transient", "the session to resume no longer exists")
        return Failure("transient", "claude returned no parseable result (exit %d)" % result.exit_code)
    if status is not None and status >= 500:
        return Failure("transient", "claude reported a server error %d" % status)
    if not result.is_error and result.schema_errors:
        return Failure("schema", "output did not match the schema: %s" % "; ".join(result.schema_errors),
                       detail={"errors": list(result.schema_errors)})
    return Failure("transient", "the %s call failed (%s)" % (result.role, result.subtype or "unknown"))


def _read_last(run: CheckRun, cap: int) -> str:
    """The last `cap` bytes of the run's output, decoded and with colour codes removed."""
    try:
        with open(run.output_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - cap))
            data = fh.read()
        return checks.strip_ansi(data.decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return checks.strip_ansi(run.trimmed)


def _read_output(run: CheckRun) -> str:
    # Colour codes hide line starts from the patterns here, and a big suite prints its failures
    # far above the tail, so the whole log is read (up to a size no real check output reaches).
    return _read_last(run, _OUTPUT_READ_CAP)


def _read_tail(run: CheckRun) -> str:
    """The end of the output, for dependency classification only (never for failing-test names)."""
    return _read_last(run, _DEP_READ_CAP)


# A suite runner's own roll-up. Lines above it are the suites' output, which may hold a self-test's
# failure lines (a test of the runner prints cross-marked lines on purpose); the roll-up names the real reds.
_SUMMARY_MARKER = "AGGREGATE SUMMARY"


# strict (names shown to people): unittest's closing "FAILED (failures=1)" line is not a test, and a line
# starting ERROR is kept only when it looks like a test (a pytest id, a test file path or a unittest name).
_UNITTEST_SUMMARY = re.compile(r"\((?:failures|errors|skipped|expected failures|unexpected successes)=\d+.*\)")
_TEST_FILE = re.compile(r"(?:.*/)?(?:test_[^/]*\.py|[^/]*_test\.[^/]*|[^/]*\.test\.[^/]*|[^/]*\.spec\.[^/]*)")
_UNITTEST_NAME = re.compile(
    r"(?:\S.* \([A-Za-z_]\w*(?:\.\w+)+\)"
    r"|\w+ \([A-Za-z_]\w*(?:\.\w+)+\)(?: \[.*\])?(?: \((?:.*=.*|<subtest>)\))?"
    r"|(?:setUpModule|tearDownModule) \(\w+(?:\.\w+)*\))")


def _looks_like_test(name: str) -> bool:
    if "::" in name:
        return True
    if _TEST_FILE.fullmatch(name.split(None, 1)[0]):
        return True
    return bool(_UNITTEST_NAME.fullmatch(name))


def _failing_tests(output: str, strict: bool = False) -> List[str]:
    names: List[str] = []
    head, marker, tail = output.rpartition(_SUMMARY_MARKER)
    if marker and "Suites failed:" in tail:
        output = tail
    for line in output.splitlines():
        for pattern in _FAILED_TEST_LINES:
            match = pattern.match(line)
            if match:
                name = _TIMING.sub("", match.group(1))[:200]
                if strict and (not name.strip() or _UNITTEST_SUMMARY.fullmatch(name) or (
                        line.lstrip().startswith("ERROR") and not _looks_like_test(name))):
                    break
                if name not in names:
                    names.append(name)
                break
        if len(names) >= _MAX_NAMES:
            break
    return names


def failing_text(run: CheckRun, limit: int = 4) -> str:
    """A sentence naming the tests a red check failed, or "" when the output names none."""
    names = [] if run.ok else _failing_tests(_read_output(run))
    if not names:
        return ""
    more = "" if len(names) <= limit else " and %s%d more" % ("at least " * (len(names) >= _MAX_NAMES), len(names) - limit)
    return "Failing: %s%s." % ("; ".join(n if len(n) <= 100 else n[:100] + "…" for n in names[:limit]), more)


def failure_text(run: CheckRun) -> str:
    """failing_text, else the red output's first error lines: for a message to a human, never a sign that tests failed."""
    return failing_text(run) or ("" if run.ok else check_errors.first_errors(_read_output(run)))


def failing_tests(run: CheckRun) -> List[str]:
    """Names of the failed tests in the whole check log, or [] when the log names none."""
    return _failing_tests(_read_output(run), strict=True)


def classify_check(first: CheckRun, rerun: Optional[CheckRun]) -> Failure:
    """Classify a failed check. `rerun` is the immediate second run, when one was made."""
    if first.timed_out:
        return Failure("environment", "the check timed out", evidence=first.output_path,
                       detail={"kind": "timeout"})
    output = _read_output(first)
    if first.exit_code == 127 or checks.missing_dependency(_read_tail(first)):
        return Failure("environment", "the check could not find a dependency or tool",
                       evidence=first.output_path, detail={"kind": "missing-dependency"})
    if rerun is not None and rerun.ok:
        return Failure("check-flaky", "the check failed once and passed on an immediate re-run",
                       evidence=first.output_path, detail={"tests": _failing_tests(output)})
    return Failure("check-work", "the check fails", evidence=first.output_path,
                   detail={"tests": _failing_tests(output)})


# ---------------------------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------------------------

def _heal(ctx: Ctx, cls: str, action: str, **fields: Any) -> None:
    ctx.flow.event("heal", cls=cls, action=action, **fields)
    record.journal(ctx.flow, "Heal (%s): %s" % (cls, action))


def _call_evidence(ctx: Ctx, result: Optional[CallResult]) -> Optional[str]:
    if result is not None and result.call_dir:
        return str(ctx.flow.path / "calls" / result.call_dir)
    return None


class UnitUnfinished(FlowStop):
    """The unit-shortfall stop: the work so far is committed. `remaining` is what the worker left."""

    remaining: List[str] = []


# What a blocked worker may say it needs -> (stop class, how the stop names the need, how to fix it or "").
# The class routes the stop to who must act, not to the symptom: no worker has a shell, so `shell` is `implement`: its plan or task asked for something outside edit-only work (#699).
# F14: Derived from schemas.BLOCKED_NEEDS with import-time check to prevent drift.
BLOCKED_NEEDS: Dict[str, Tuple[str, str, str]] = {
    "shell": ("implement", "a command run, which it cannot do", "Drop or move that step with `flow3 say <issue>` and resume, or abandon and re-plan; the setup is not at fault."),
    "other_file": ("implement", "a change in a file it may not edit", ""),
    "environment": ("environment", "a change to the environment (a tool, a dependency or a setting)", ""),
    "human": ("human", "a decision from a person", ""),
}

# F14: Import-time check that BLOCKED_NEEDS keys match schemas.BLOCKED_NEEDS
assert set(BLOCKED_NEEDS.keys()) == set(schemas.BLOCKED_NEEDS), (
    "BLOCKED_NEEDS keys %s do not match schemas.BLOCKED_NEEDS %s; they must stay in sync"
    % (sorted(BLOCKED_NEEDS.keys()), sorted(schemas.BLOCKED_NEEDS))
)
assert all(len(v) == 3 and all(isinstance(p, str) for p in v) for v in BLOCKED_NEEDS.values()), "BLOCKED_NEEDS values must be (class, phrase, fix)"

class Blocked(FlowStop):
    """
    A worker reported that it cannot finish from where it is. This is not a shortfall: the same call
    on a stronger model would say the same thing, so nothing is retried. Work it did inside its
    bounds is committed. `needs` is a key of BLOCKED_NEEDS, `what` names the thing needed (may be
    empty) and `worker_reason` is the worker's own sentence, which the stop text quotes. `role` is
    the worker's role (implementer, fixer, etc.) for tracking which role is blocked.
    The stop class records who must act (see BLOCKED_NEEDS), not the symptom.
    """

    needs: str = "human"
    what: str = ""
    worker_reason: str = ""
    role: str = ""


def _fixed_reason(role: str, phrase: str, what: str, fix: str, said: str) -> str:
    """
    The stop reason for a need that has a fix sentence. The fix is never cut: `what` and then the worker's
    quote are cut to the room left under the cap, so a long `what` cannot push the fix out of the reason.
    """
    head = "the %s cannot finish from here: it needs %s." % (role, phrase)
    fixed = "%s %s" % (head, fix)
    tail_open = ' It said: "'
    reserve = min(len(said), _MIN_QUOTE)  # keep room for the worker's quote before sizing `what`
    room_for_what = _BLOCKED_TEXT_CAP - len(fixed) - len(tail_open) - 2 - reserve
    avail = room_for_what - 3  # room for the text inside " (" and ")"
    what_phrase = ""
    if what and avail >= 1:
        what_text = what if len(what) <= avail else what[:max(0, avail - 1)] + "…"
        what_phrase = " (%s)" % what_text
    room_for_said = _BLOCKED_TEXT_CAP - len(fixed) - len(what_phrase) - len(tail_open) - 1
    said_text = said if len(said) <= room_for_said else said[:max(0, room_for_said - 1)] + "…"
    return "the %s cannot finish from here: it needs %s%s. %s%s%s\"" % (
        role, phrase, what_phrase, fix, tail_open, said_text)


def blocked_stop(ctx: Ctx, role: str, output: Dict[str, Any], evidence: Optional[str], tried: List[str]) -> Blocked:
    """Build the stop for a worker whose status is `blocked`. Missing fields fall back to a human need."""
    raw = output.get("blocked")
    info: Dict[str, Any] = raw if isinstance(raw, dict) else {}
    needs = str(info.get("needs") or "human")
    if needs not in BLOCKED_NEEDS:
        needs = "human"

    # F18: Compute formatted strings once and cap their length
    def _cap_text(text: str) -> str:
        if len(text) > _BLOCKED_TEXT_CAP:
            return text[:_BLOCKED_TEXT_CAP] + "…"
        return text

    what = _cap_text(" ".join(str(info.get("what") or "").split()))
    said = _cap_text(" ".join(str(info.get("reason") or output.get("summary") or "").split()) or "(it gave no reason)")
    cls, phrase, fix = BLOCKED_NEEDS[needs]

    # Construct the message once
    what_phrase = " (%s)" % what if what else ""
    fix_phrase = " %s" % fix if fix else ""
    full_reason = "the %s cannot finish from here: it needs %s%s.%s It said: \"%s\"" % (
        role, phrase, what_phrase, fix_phrase, said)
    if fix:
        reason = _fixed_reason(role, phrase, what, fix, said)
    else:
        reason = _cap_text(full_reason)

    stop = Blocked(cls, reason, evidence=evidence, tried=tried)
    stop.needs, stop.what, stop.worker_reason, stop.role = needs, what, said, role
    ctx.flow.event("heal", cls="blocked", action="no retry: the worker is blocked", role=role, needs=needs,
                   what=what, reason=said)
    record.journal(ctx.flow, "A %s reported it is blocked and was not retried on a stronger model. It needs %s%s.%s "
                             "It said: \"%s\"" % (role, phrase, what_phrase, fix_phrase, said))
    return stop


def _stop(ctx: Ctx, failure_cls: str, reason: str, evidence: Optional[str], tried: List[str],
          resumable: bool = False) -> FlowStop:
    kind = UnitUnfinished if failure_cls == "unit-shortfall" else FlowStop
    stop = kind(STOP_FOR[failure_cls], reason, evidence=evidence, tried=tried, resumable=resumable)
    ctx.flow.event("heal", cls=failure_cls, action="stop", stop=stop.cls, reason=stop.reason,
                   resumable=stop.resumable)
    return stop


# ---------------------------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------------------------

def budget_source(cfg: Any) -> str:
    """Where the hard ceiling in force came from, for the budget events and the stop (#940). The config is read again
    for every stage, so an edit to the file changes the ceiling from the next stage on."""
    where = "the repo's .claude/flow.yaml" if getattr(cfg, "source", "external") == "in_repo" \
        else "the flow.yaml outside the repo"
    for key, requested in getattr(cfg, "ignored", ()) or ():
        if key == "budget.hard_usd":
            where += " (it asked for %s; a repo's own file cannot raise the ceiling)" % requested
    return where


def admit_stage(flow: Any, stage: str, hard_usd: float, source: str = "") -> None:
    """Record, as a stage starts, whether the spend was under the hard ceiling. An admitted stage runs to its end,
    including across a park or a resume, unless its spend reaches the ceiling plus STAGE_OVERRUN (#940); the
    ceiling stops the next one. Each decision is
    logged with the ceiling in force and its source (#940). A raise recorded for this flow replaces `hard_usd` when it
    is higher (#1398)."""
    hard_usd, source = budget_raise.effective(flow, hard_usd, source)
    held = flow.data("budget_admitted") or {}
    if held.get("stage") != stage:
        total = flow.total_cost()
        admitted = total < hard_usd
        flow.set_data("budget_admitted", {"stage": stage} if admitted else {})
        flow.event("budget_admit", stage=stage, total_usd=round(total, 4), hard_usd=hard_usd, source=source,
                   admitted=admitted)


def end_stage(flow: Any) -> None:
    """The stage finished: the next one, even the same stage again, must be under the ceiling to start."""
    flow.set_data("budget_admitted", {})


# How far past the hard ceiling a stage that started under it may spend to finish (#940).
STAGE_OVERRUN = 0.25


def _budget_hard(ctx: Ctx) -> None:
    held = ctx.flow.data("budget_admitted") or {}
    total = ctx.flow.total_cost()
    hard, source = budget_raise.effective(ctx.flow, ctx.cfg.hard_usd, budget_source(ctx.cfg))
    # Every check is logged with the ceiling in force and where it came from, so a stop well over the ceiling can be
    # traced to the ceiling each call actually ran under (#940).
    ctx.flow.event("budget_check", total_usd=round(total, 4), hard_usd=hard, source=source,
                   admitted_stage=str(held.get("stage") or ""))
    if held:
        # #940: an admitted stage may finish over the ceiling, but not without limit: past the ceiling plus
        # STAGE_OVERRUN it stops before its next call.
        cap = hard * (1 + STAGE_OVERRUN)
        if total >= cap:
            raise FlowStop("budget", "spend %.2f USD reached %.2f USD, the hard ceiling of %.2f USD plus %d%% that a "
                           "stage already running (%s) may spend to finish; the ceiling is set in %s"
                           % (total, cap, hard, round(STAGE_OVERRUN * 100), held.get("stage") or "?", source),
                           evidence=str(ctx.flow.path / "events.jsonl"), resumable=True)
        return
    if total >= hard:
        raise FlowStop("budget", "spend %.2f USD reached the hard ceiling of %.2f USD, set in %s"
                       % (total, hard, source), evidence=str(ctx.flow.path / "events.jsonl"),
                       resumable=True)


def _budget_soft(ctx: Ctx) -> None:
    total = ctx.flow.total_cost()
    if total >= ctx.cfg.soft_usd and not ctx.flow.get("budget_soft_noted"):
        ctx.flow.set("budget_soft_noted", True)
        ctx.flow.event("budget_soft", total_usd=total, soft_usd=ctx.cfg.soft_usd)
        record.journal(ctx.flow, "Spend reached the soft budget: %.2f of %.2f USD" % (total, ctx.cfg.soft_usd))


# ---------------------------------------------------------------------------------------------
# The healed call
# ---------------------------------------------------------------------------------------------

def _limit_ceiling() -> float:
    raw = os.environ.get("FLOW3_LIMIT_CEILING_SECS")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return float(config.LIMIT_WAIT_CEILING_SECS)


def _limit_wait(result: CallResult, attempt: int) -> float:
    resets = runner.limit_resets_at(result.rate_limit, None, time.time())
    if resets is not None:
        return max(0.0, resets - time.time())
    return min(_BACKOFF_FIRST_SECS * (2 ** attempt), _BACKOFF_CAP_SECS)


def call(ctx: Ctx, spec: CallSpec) -> CallResult:
    """
    One model call with its heal budget: wait out a limit, retry a transient failure once fresh, resume
    once on a schema mismatch. Raises FlowStop, or Shortfall when a writing call stops at its turn cap.
    """
    spent = {"turns": 0, "cost_usd": 0.0}
    try:
        return _call(ctx, spec, spent)
    except FlowStop as stop:
        # What the stopped call used, so a caller that keeps round totals can still count it.
        stop.turns = int(spent["turns"])
        stop.cost_usd = float(spent["cost_usd"])
        raise


def _call(ctx: Ctx, spec: CallSpec, spent: Dict[str, Any]) -> CallResult:
    original_prompt = spec.prompt
    current = spec
    waited = 0.0
    limit_retries = 0
    transient_used = False
    schema_used = False
    while True:
        _budget_hard(ctx)
        result = runner.run(current, ctx.flow, ctx.cfg.models)
        spent["turns"] += int(getattr(result, "num_turns", 0) or 0)
        spent["cost_usd"] += float(getattr(result, "cost_usd", 0.0) or 0.0)
        _budget_soft(ctx)
        failure = classify_call(result, current)
        if failure is None:
            if result.permission_denials:
                cmds = _denied_commands(result)
                ctx.flow.event("denied-tolerated", role=current.role, commands=cmds)
                record.journal(ctx.flow, "A %s call was refused a tool and finished anyway: %s"
                               % (current.role, "; ".join(cmds)))
            return result
        evidence = _call_evidence(ctx, result)

        if failure.cls == "limit":
            wait = _limit_wait(result, limit_retries)
            if waited + wait > _limit_ceiling():
                tried = ["waited %d s over %d retries" % (waited, limit_retries)] if limit_retries else []
                stop = _stop(ctx, "limit", "%s; the wait would pass the %d s ceiling"
                             % (failure.reason, _limit_ceiling()), evidence, tried, resumable=True)
                stop.resets_at = runner.limit_resets_at(result.rate_limit, runner.limit_until(current.cwd), time.time())
                raise stop
            runner.note_limit(time.time() + wait, current.cwd)
            _heal(ctx, "limit", "waiting then retrying the same call", wait_secs=wait, role=current.role)
            _sleep(wait)
            waited += wait
            limit_retries += 1
            continue

        if failure.cls == "transient":
            if failure.detail.get("no-retry"):
                raise _stop(ctx, "transient", failure.reason, evidence, [])
            if transient_used:
                raise _stop(ctx, "transient", failure.reason, evidence,
                            ["retried once in a fresh session"], resumable=bool(failure.detail.get("run")))
            transient_used = True
            _heal(ctx, "transient", "retrying once in a fresh session", role=current.role,
                  reason=failure.reason)
            current = dataclasses.replace(current, resume_session=None)
            continue

        if failure.cls == "schema":
            if schema_used:
                raise _stop(ctx, "schema", failure.reason, evidence,
                            ["resumed once with the validation errors"])
            schema_used = True
            if result.session_id:
                _heal(ctx, "schema", "resuming the same session with the validation errors",
                      role=current.role)
                current = dataclasses.replace(
                    current, resume_session=result.session_id,
                    prompt="Your last output did not match the required schema:\n- %s\n\n"
                           "Return output matching the schema." % "\n- ".join(result.schema_errors))
            else:
                _heal(ctx, "schema", "no session id; retrying once in a fresh session", role=current.role)
                current = dataclasses.replace(current, resume_session=None, prompt=original_prompt)
            continue

        if failure.cls == "denied":
            raise _stop(ctx, "denied", failure.reason, evidence, [])

        if failure.cls == "unit-shortfall":
            raise Shortfall(result)

        raise _stop(ctx, "transient", failure.reason, evidence, [])  # unreachable by classify_call


# ---------------------------------------------------------------------------------------------
# Writing calls: protected and unit-shortfall
# ---------------------------------------------------------------------------------------------

def path_violations(changed: Sequence[str], allowed: Sequence[str], protected: Sequence[str]) -> List[str]:
    """Changed paths that are protected, or (when `allowed` is not empty) not within `allowed`."""
    bad: List[str] = []
    for path in changed:
        if gitops.match_protected(path, protected):
            bad.append(path)
        elif allowed and not gitops.match_any(path, allowed):
            bad.append(path)
    return bad


def _rule_text(paths: List[str], allowed: Sequence[str], protected: Sequence[str]) -> str:
    where = ("You may touch only: %s. " % ", ".join(allowed)) if allowed else "You may touch any file except protected ones. "
    return ("These changes were reverted because they are protected or outside your unit: %s. %s"
            "Never edit protected paths (%s)." % (", ".join(paths), where, ", ".join(protected) or "none"))


def commit(ctx: Ctx, message: str, paths: Optional[List[str]] = None) -> Optional[str]:
    """
    Commit the worktree for the driver. When the repo declares a `format` command it runs first, so a
    commit hook that checks formatting does not reject files a model wrote. A failed format command
    is recorded and the commit is still tried; the hook or the next check then names the problem.
    A repo that sets `commit_hooks: false` has the driver's commits skip its commit hooks.
    """
    wt = ctx.worktree
    cmd = ctx.cfg.format_cmd
    if human_steps.private_hits(ctx.flow, message):
        # A pasted result never reaches a commit: the message is replaced by a plain one, and the log says so.
        message = "Issue #%d: stage work (commit message held back)" % ctx.issue
        ctx.flow.event("private_hit", where="commit")
        record.journal(ctx.flow, "A commit message carried a stored human-step result; a plain message was used.")
    if paths is not None and set(gitops.changed_files(wt)) <= set(paths):
        paths = None  # nothing else is dirty, so what the format command touches belongs to this commit too
    if cmd and not _is_clean(wt):
        out = record.check_output_path(ctx.flow, "format", _tree(wt))
        run = checks.run(cmd, wt, "format", ctx.cfg.check_timeout_secs, out, agents_dir=ctx.flow.path / "agents")
        ctx.flow.event("format", ok=run.ok, exit_code=run.exit_code, timed_out=run.timed_out,
                       duration_secs=round(run.duration_secs, 1))
    return gitops.commit_all(wt, message, paths, hooks=ctx.cfg.commit_hooks)


_LISTED_FILES = 20
# How many saved copies of reverted check changes a flow keeps; the oldest are removed first.
_SAVED_COPIES = 10


def files_summary(files: Sequence[str]) -> str:
    more = len(files) - _LISTED_FILES
    return ", ".join(files[:_LISTED_FILES]) + (" and %d more" % more if more > 0 else "")


def dirty_stop(files: Sequence[str]) -> FlowStop:
    """The question "should I commit this?" as a stop. Nothing is changed or discarded."""
    return FlowStop("human", "the worktree has uncommitted changes; should they be committed? Files: %s"
                    % files_summary(files), tried=["stopped before touching them"], resumable=True)


def require_clean(wt: Path) -> None:
    """
    Stop when the worktree is dirty. Called before anything that could revert or reset files (a writing
    model call, a base merge), so work that was dirty beforehand is never discarded.
    """
    files = gitops.changed_files(wt)
    if files:
        raise dirty_stop(files)


def _keep_partial(ctx: Ctx, message: str) -> Tuple[Optional[str], bool]:
    """
    Commit a stop's partial work. Returns (sha, failed): sha is None when there was nothing to commit, and
    failed is True when the commit raised (a hook rejects it, or git fails). A failure is recorded and never
    replaces the stop that is in flight; the tree then stays dirty and the stop says so.
    """
    try:
        return commit(ctx, message + " (partial)"), False
    except (gitops.GitError, OSError) as exc:
        ctx.flow.event("error", stage="salvage", reason=str(exc)[:300])
        return None, True


def _kept_text(sha: Optional[str], failed: bool) -> str:
    """What a stop's tried list says about its partial work."""
    if failed:
        return "the commit failed; the work is left uncommitted"
    return "kept the partial work (%s)" % (sha or "nothing new to commit")


def _salvage(ctx: Ctx, allowed: Sequence[str], protected: Sequence[str], message: str) -> None:
    """
    A stop is about to leave write_call. The tree was clean when it started, so what is dirty now is the
    driver's own: drop what is out of bounds and commit the rest. Never replaces the stop in flight. When the
    revert fails, out-of-bounds files may still be in the tree, so nothing is committed and the tree stays dirty.
    """
    try:
        violations = path_violations(gitops.changed_files(ctx.worktree), allowed, protected)
        if violations:
            gitops.revert_paths(ctx.worktree, violations)
    except (gitops.GitError, OSError) as exc:
        ctx.flow.event("error", stage="salvage", reason=str(exc)[:300])
    else:
        _keep_partial(ctx, message)


def in_head(wt: Path, path: str, rev: str = "HEAD") -> bool:
    """True when `path` exists in the committed tree of `rev` (HEAD by default). An uncommitted file is not in it."""
    try:
        gitops.git(["cat-file", "-e", "%s:%s" % (rev, path)], wt)
        return True
    except gitops.GitError:
        return False


def _exclude_file(wt: Path) -> str:
    """The repo's local exclude file. In a linked worktree `.git` is a file, so `.git/info/exclude` does not exist
    there; git keeps the file in the common git directory (#915)."""
    out = gitops.git(["rev-parse", "--git-path", "info/exclude"], wt, check=False)
    return str((wt / out).resolve()) if out else ".git/info/exclude"


def allowed_status(wt: Path, allowed: Sequence[str], since: str) -> Tuple[List[str], List[str], bool]:
    """
    What a unit has written so far, as (present, missing, concrete), judged on committed HEAD against `since`
    (the commit the unit started from). Uncommitted worktree files count as missing.
    `concrete` is True when `allowed` is a non-empty list of plain file paths. Then a path is `present` only
    when it is in HEAD and was changed by the commits from `since` to HEAD, so a file that already existed and
    that this unit never edited is `missing`. `missing` is every other allowed path.
    Otherwise (directories, globs, or no list) `present` is the paths changed since `since` that match
    `allowed` (all changed paths when it is empty), and `missing` is always empty: it cannot be enumerated.
    """
    concrete = bool(allowed) and not any(
        entry.endswith("/") or any(ch in entry for ch in "*?[") for entry in allowed)
    changed = [p for p in gitops.git(["diff", "--name-only", since, "HEAD"], wt).splitlines() if p]
    if concrete:
        present: List[str] = []
        missing: List[str] = []
        for path in allowed:
            if path in changed and in_head(wt, path):
                present.append(path)
            else:
                missing.append(path)
        return present, missing, True
    return [p for p in changed if not allowed or gitops.match_any(p, allowed)], [], False


def _progressed(wt: Path, before: str, after: str, allowed: Sequence[str], protected: Sequence[str]) -> bool:
    """True when the commits from `before` to `after` changed at least one allowed, unprotected path."""
    if before == after:
        return False
    for path in gitops.git(["diff", "--name-only", before, after], wt).splitlines():
        if not path or gitops.match_protected(path, protected):
            continue
        if not allowed or gitops.match_any(path, allowed):
            return True
    return False


def _files_text(wt: Path, allowed: Sequence[str], since: str) -> str:
    present, missing, concrete = allowed_status(wt, allowed, since)
    if concrete:
        text = "%d of %d files written" % (len(present), len(present) + len(missing))
        return text + (" (missing: %s)" % ", ".join(missing) if missing else "")
    return "%d files changed" % len(present)


def _remaining_for(wt: Path, allowed: Sequence[str], since: str, result: CallResult) -> List[str]:
    """
    What the worker left: its own `remaining` when it gave one, else the allowed files not yet committed. A
    directory or glob list cannot be enumerated, so it says so rather than reading as nothing left.
    """
    output = result.output if isinstance(result.output, dict) else {}
    given = [str(r) for r in output.get("remaining") or []]
    if given:
        return given
    _present, missing, concrete = allowed_status(wt, allowed, since)
    if concrete:
        return missing
    return ["%s (unit covers %s)" % (UNKNOWN_REMAINING, ", ".join(allowed) or "any file")]


def _continue_note(wt: Path, allowed: Sequence[str], since: str, result: CallResult, rule_note: str) -> str:
    """The text appended to the spec's prompt for a continuation or an escalated retry."""
    note = "\n\nPartial work from an earlier attempt is already committed. Continue from it; do not redo it."
    present, missing, concrete = allowed_status(wt, allowed, since)
    if concrete:
        if present:
            note += " Already written: %s." % ", ".join(present)
        if missing:
            note += " Still missing: %s." % ", ".join(missing)
    elif present:
        note += " Files changed so far: %s." % ", ".join(present)
    output = result.output if isinstance(result.output, dict) else {}
    said = [str(r) for r in output.get("remaining") or []]
    if said:
        note += " The last attempt also said still to do: %s." % "; ".join(said)
    if rule_note:
        note += "\n" + rule_note
    return note


def _unfinished(ctx: Ctx, reason: str, evidence: Optional[str], tried: List[str], wt: Path,
                allowed: Sequence[str], since: str, result: CallResult) -> FlowStop:
    """A `unit-shortfall` stop, with `remaining` filled in."""
    stop = _stop(ctx, "unit-shortfall", reason, evidence, tried)
    if isinstance(stop, UnitUnfinished):
        stop.remaining = _remaining_for(wt, allowed, since, result)
    return stop


def write_call(ctx: Ctx, spec: CallSpec, allowed: Sequence[str], protected: Sequence[str],
               message: str, done_when: Optional[Callable[[], bool]] = None) -> CallResult:
    """
    A healed call that edits files in the worktree. Out-of-bounds changes are reverted and retried once
    with the rule restated. Transitions after a turn cap (`unit-shortfall`); `progress` means the commits
    made by this attempt changed an allowed, unprotected path:
      1. `done_when()` is true (every file is present): return the result for the stage to verify.
      2. progress and continuations < config.SHORTFALL_CONTINUATIONS: continue on the same model.
      3. progress and continuations used up: stop `unit-shortfall`.
      4. no progress and not yet escalated: retry once on config.stronger(model).
      5. no progress after the escalation: stop `unit-shortfall`.
    A self-reported `status: partial` (no turn cap) commits its work, escalates once, and a second partial
    stops `unit-shortfall`; it never uses continuations. A worker that reports `blocked` is not retried:
    its in-bounds work is committed and `Blocked` is raised. Launches per call are bounded at
    1 + SHORTFALL_CONTINUATIONS + 1 escalation + 1 protected retry, and call() checks the hard budget
    before each launch.

    `done_when` is consulted only after a turn-cap stop, and only after that attempt's partial work is
    committed. It must judge HEAD (not the working tree) and must not raise. A directory or glob unit never
    satisfies it, so such a unit always uses its continuations or the escalation.
    """
    wt = ctx.worktree
    require_clean(wt)  # before the call: afterwards every dirty path is the model's, so reverting is safe
    current = spec
    reverted: List[str] = []
    # Kept for the rest of the call: an attempt in a fresh session has not seen the revert it restates.
    rule_note = ""
    protected_used = False
    continuations = 0
    escalated = False
    start = gitops.head_sha(wt)
    while True:
        before = gitops.head_sha(wt)
        shortfall = False
        turn_cap = False
        try:
            result = call(ctx, current)
        except Shortfall as exc:
            result = exc.result
            shortfall = True
            turn_cap = True
        except FlowStop:
            _salvage(ctx, allowed, protected, message)
            raise
        else:
            if isinstance(result.output, dict) and result.output.get("status") == "partial":
                shortfall = True
        evidence = _call_evidence(ctx, result)

        violations = path_violations(gitops.changed_files(wt), allowed, protected)
        if violations:
            gitops.revert_paths(wt, violations)
            if protected_used:
                _salvage(ctx, allowed, protected, message)
                reason = "changed protected or out-of-unit paths twice: %s" % ", ".join(violations)
                if allowed:
                    tracked = gitops.git(["ls-files"], wt, check=False).splitlines()
                    for entry in entries.dead_entries(allowed, tracked + list(violations)):
                        reason += '; allowed entry "%s" matches no file' % entry
                raise _stop(ctx, "protected", reason, evidence,
                            ["reverted %s and retried once with the rule restated" % ", ".join(reverted)])
            protected_used = True
            reverted = list(violations)
            rule_note = _rule_text(violations, allowed, protected)
            _heal(ctx, "protected", "reverted out-of-bounds paths and retrying once", paths=violations)

        if isinstance(result.output, dict) and result.output.get("status") == "blocked" and not shortfall:
            # Not a shortfall: keep what it did inside its bounds and say what it needs. No retry.
            sha, failed = _keep_partial(ctx, message)
            raise blocked_stop(ctx, spec.role, result.output, evidence, [_kept_text(sha, failed)])

        if turn_cap:
            # Order matters: commit first, so done_when (which reads HEAD) sees this attempt's partial work.
            sha, failed = _keep_partial(ctx, message)
            progress = _progressed(wt, before, gitops.head_sha(wt), allowed, protected)
            if done_when is not None and done_when():
                _heal(ctx, "unit-shortfall", "every file present after the turn cap; returning for the stage to verify",
                      role=spec.role, committed=sha)
                return result
            kept = _kept_text(sha, failed)
            if progress and continuations < config.SHORTFALL_CONTINUATIONS:
                continuations += 1
                note = _continue_note(wt, allowed, start, result, rule_note)
                _heal(ctx, "unit-shortfall", "kept partial work, continuing on the same model (%s)" % result.model,
                      model=result.model, committed=sha, continuation=continuations)
                current = dataclasses.replace(spec, model=result.model, resume_session=None, prompt=spec.prompt + note)
                continue
            if progress:
                raise _unfinished(ctx, "the unit ran out of turns %d times (last attempt on %s) and its %d "
                                  "continuations are used up; %s"
                                  % (continuations + 1 + (1 if escalated else 0), result.model,
                                     config.SHORTFALL_CONTINUATIONS, _files_text(wt, allowed, start)),
                                  evidence, [kept, "continued on %s %d times" % (result.model, continuations)],
                                  wt, allowed, start, result)
            if not escalated:
                escalated = True
                stronger = config.stronger(result.model)
                note = _continue_note(wt, allowed, start, result, rule_note)
                _heal(ctx, "unit-shortfall", "kept partial work, retrying once on %s" % stronger,
                      model=stronger, committed=sha)
                current = dataclasses.replace(spec, model=stronger, resume_session=None, prompt=spec.prompt + note)
                continue
            raise _unfinished(ctx, "the unit ran out of turns on %s and made no progress after a retry on a "
                                   "stronger model; %s" % (result.model, _files_text(wt, allowed, start)),
                              evidence, [kept, "retried once on a stronger model"], wt, allowed, start, result)

        if shortfall:
            sha, failed = _keep_partial(ctx, message)
            kept = _kept_text(sha, failed)
            if escalated:
                raise _unfinished(ctx, "the unit is still unfinished after a retry on %s" % result.model,
                                  evidence, [kept, "retried once on a stronger model"], wt, allowed, start, result)
            escalated = True
            stronger = config.stronger(result.model)
            note = _continue_note(wt, allowed, start, result, rule_note)
            _heal(ctx, "unit-shortfall", "kept partial work, retrying once on %s" % stronger,
                  model=stronger, committed=sha)
            current = dataclasses.replace(spec, model=stronger, resume_session=None, prompt=spec.prompt + note)
            continue

        if violations:
            if result.session_id:
                current = dataclasses.replace(current, resume_session=result.session_id, prompt=rule_note)
            else:
                current = dataclasses.replace(current, resume_session=None, prompt=current.prompt + "\n\n" + rule_note)
            continue

        commit(ctx, message)
        return result


# ---------------------------------------------------------------------------------------------
# The driver-owned check
# ---------------------------------------------------------------------------------------------

def _tree(wt: Path) -> str:
    try:
        return gitops.tree_id(wt)
    except (gitops.GitError, OSError):
        return ""


def _is_clean(wt: Path) -> bool:
    return not gitops.changed_files(wt)


def _was_clean(wt: Path) -> bool:
    """Clean before a driver-run command. An unreadable tree counts as not clean, so nothing is settled blind."""
    try:
        return _is_clean(wt)
    except (gitops.GitError, OSError):
        return False


def _save_discarded(ctx: Ctx, files: List[str]) -> str:
    """
    Copy what a revert is about to discard into the flow directory, so it is recoverable: a patch of the tracked
    changes against HEAD, and a copy of each untracked file. Returns the directory. Raises OSError or GitError;
    the caller then reverts nothing.

    The patch is raw bytes from `git diff --binary`: it is not decoded, stripped or re-terminated, so `git apply`
    accepts it on the reverted tree, and binary content and CRLF survive.
    """
    dest = ctx.flow.path / "driver-changes" / ("%d" % time.time_ns())
    dest.mkdir(parents=True, exist_ok=False)
    try:
        # Tracked means in the index or in HEAD: a renamed or staged-only path is in one of them, and a deleted one in HEAD.
        in_index = set(gitops.git(["ls-files", "-z", "--"] + files, ctx.worktree).split('\0'))
        in_head = set(gitops.git(["ls-tree", "-r", "--name-only", "-z", "HEAD", "--"] + files, ctx.worktree).split('\0'))
        tracked = [f for f in files if f in in_index or f in in_head]
        if tracked:
            # Prefixes and colour are fixed here, so a user's diff.noprefix or color.diff setting cannot make the patch
            # unreadable by `git apply`.
            proc = subprocess.run(["git", "diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-color",
                                   "--src-prefix=a/", "--dst-prefix=b/", "HEAD", "--"] + tracked,
                                  cwd=str(ctx.worktree), stdin=subprocess.DEVNULL, capture_output=True)
            if proc.returncode != 0:
                raise gitops.GitError("git diff HEAD failed: %s" % proc.stderr.decode("utf-8", "replace").strip())
            patch = dest / "tracked.patch"
            patch.write_bytes(proc.stdout)
            # Parses the saved patch without applying it: a copy that git cannot read is refused before any revert.
            gitops.git(["apply", "--numstat", str(patch)], ctx.worktree)
        for rel in files:
            if rel in tracked:
                continue
            target = dest / "untracked" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(ctx.worktree / rel), str(target), follow_symlinks=False)
        for old in sorted(dest.parent.iterdir(), key=lambda p: (len(p.name), p.name))[:-_SAVED_COPIES]:
            shutil.rmtree(str(old), ignore_errors=True)
        return str(dest)
    except Exception:
        # On failure, remove the partially-created directory so it doesn't count against retention
        shutil.rmtree(str(dest), ignore_errors=True)
        raise


def _blob_at(wt: Path, rev: str, rel: str) -> str:
    """The blob `rel` has at `rev`, or "" when it is absent there (or the revision cannot be read)."""
    return gitops.git(["rev-parse", "--verify", "-q", "%s:%s" % (rev, rel)], wt, check=False)


def _manifest_state(ctx: Ctx, paths: List[str]) -> Dict[str, Tuple[str, Optional[str]]]:
    """
    For each manifest among `paths`, its blob at HEAD and its blob at the merge-base with the base. Called before the
    driver commits, so HEAD is still the tree the install started from. A merge-base that cannot be read gives None,
    which never equals a blob, so such a file is not treated as the driver's own.
    """
    wt = ctx.worktree
    base_rev = gitops.git(["merge-base", "HEAD", "origin/" + ctx.cfg.base], wt, check=False)
    state: Dict[str, Tuple[str, Optional[str]]] = {}
    for rel in paths:
        if _is_manifest(rel):
            state[rel] = (_blob_at(wt, "HEAD", rel), _blob_at(wt, base_rev, rel) if base_rev else None)
    return state


def _record_driver_install(ctx: Ctx, before: Dict[str, Tuple[str, Optional[str]]], sha: str) -> None:
    """
    F19: remember the blob each manifest or lockfile the driver's install committed has at HEAD, and the driver's
    commit `sha`, so a later check of manifest changes can tell the driver's own commit from a real dependency
    change. A record counts only while the driver's commit is still the last one to touch the file (see
    `_manifests_changed`), so a branch commit that happens to hold the same blob is not taken for the driver's.

    A path is recorded only when the file held the base's blob, or the blob already recorded for it, before the
    install. Otherwise the file already carried a branch change, and any old record for it is dropped, so the
    branch's own change still counts as a manifest change.
    """
    data = ctx.flow.data("driver_install") or {}
    known = dict(data.get("paths") or {})
    commits = dict(data.get("commits") or {})
    for rel, (pre, base) in before.items():
        prior = known.get(rel)
        if pre == base or (prior and pre == prior):
            blob = _blob_at(ctx.worktree, "HEAD", rel)
            if blob:
                known[rel] = blob
                commits[rel] = sha
                continue
        known.pop(rel, None)
        commits.pop(rel, None)
    ctx.flow.set_data("driver_install", {"paths": known, "commits": commits})


class Settled(NamedTuple):
    """
    What _settle_driver_changes did. `files` are the changed names (empty when the tree could not be read; `error`
    then says why). `saved` is the copy's directory, "" when no copy was made. `reverted` is True only once the
    revert has returned. `error` is the failure text, "" when none.
    """

    files: List[str]
    saved: str
    reverted: bool
    error: str


def _settle_driver_changes(ctx: Ctx, source: str, keep: bool) -> Settled:
    """
    Called after a command the driver ran (the install, or a check), when the tree was clean before it. Whatever
    the command left changed is the driver's own, not the model's work, so it does not reach the fixer or the
    stage as a dirty stop. An install keeps what it wrote: only dependency manifests and lockfiles (tracked modifications that no protected path
    covers) are committed, so a rewritten package.json or Cargo.lock is visible in history. Other changed files, untracked files,
    and protected paths stay dirty for a person to judge. A check reverts what it wrote (including any hand edits made during the check),
    after saving a copy: a check must not change the tree. A revert keeps the copy under the flow directory. A revert happens only after its copy exists.

    Precondition: nobody else writes to the worktree between the caller's clean sample and the end of this call.
    The caller samples it when the command starts, so a queue wait is not counted.

    A failure is recorded and leaves the tree dirty, so the dirty stop names the files.
    """
    wt = ctx.worktree
    try:
        files = gitops.changed_files(wt)
    except (gitops.GitError, OSError) as exc:
        ctx.flow.event("error", stage="driver-changes", reason=str(exc)[:300])
        return Settled([], "", False, str(exc)[:300])
    if not files:
        return Settled([], "", False, "")
    if keep:
        left: List[str] = []
        sha: Optional[str] = None
        try:
            from scripts.flow3.steps import work  # local: steps.work imports this module
            guarded = work.guarded_paths(ctx)
            tracked = set(gitops.git(["diff", "--name-only", "HEAD"], wt).splitlines())
            # Only keep dependency manifests and lockfiles
            keep_paths = [f for f in files if f in tracked and not gitops.match_protected(f, guarded) and _is_manifest(f)]
            left = [f for f in files if f not in keep_paths]
            if keep_paths:
                before = _manifest_state(ctx, keep_paths)
                sha = commit(ctx, "Driver: the %s command changed files; kept by the driver" % source, keep_paths)
                if sha:
                    _record_driver_install(ctx, before, sha)
        except (gitops.GitError, OSError) as exc:
            ctx.flow.event("error", stage="driver-changes", reason=str(exc)[:300])
            return Settled(files, "", False, str(exc)[:300])
        action = "committed %s" % sha[:12] if sha else "committed nothing"
        if left:
            action += "; left for a person to judge: %s" % files_summary(left)
        _heal(ctx, "driver-changes", "the %s command changed files; %s" % (source, action),
              source=source, files=files[:_LISTED_FILES], left=left[:_LISTED_FILES], saved="")
        return Settled(files, "", False, "")
    try:
        saved = _save_discarded(ctx, files)
    except (gitops.GitError, OSError) as exc:
        ctx.flow.event("error", stage="driver-changes", reason=str(exc)[:300])
        return Settled(files, "", False, str(exc)[:300])
    try:
        gitops.revert_paths(wt, files)
    except (gitops.GitError, OSError) as exc:
        ctx.flow.event("error", stage="driver-changes", reason=str(exc)[:300])
        return Settled(files, saved, False, str(exc)[:300])
    _heal(ctx, "driver-changes", "the %s command changed files; reverted them (saved at %s)" % (source, saved),
          source=source, files=files[:_LISTED_FILES], left=[], saved=saved)
    return Settled(files, saved, True, "")


_NO_MODULE = re.compile(r"No module named ['\"]?([A-Za-z_][\w.]*)")


def _planned_modules(ctx: Ctx) -> List[str]:
    """Every path component and file stem named by the plan's units' file lists."""
    planned: List[str] = []
    for unit in (ctx.flow.data("plan").get("plan") or {}).get("units") or []:
        if isinstance(unit, dict):
            for f in unit.get("files") or []:
                parts = str(f).split("/")
                planned.extend(parts[:-1] + [parts[-1].rsplit(".", 1)[0]])
    return planned


def _on_disk(ctx: Ctx, top: str) -> bool:
    """True when the worktree has a top-level file or directory named `top`."""
    return (ctx.worktree / top).exists() or (ctx.worktree / (top + ".py")).exists()


def _external_missing(ctx: Ctx, run: CheckRun) -> List[str]:
    """
    Python modules the check could not import that are not this project's own: no top-level file or
    directory in the worktree carries the name and no planned file does. A spec test that imports
    one of these needs a tool the environment lacks; no unit of work will ever make it importable.
    """
    planned = _planned_modules(ctx)
    out: List[str] = []
    for name in _NO_MODULE.findall(_read_tail(run)):
        top = name.split(".")[0]
        local = _on_disk(ctx, top) or top in planned
        if not local and top not in out:
            out.append(top)
    return out


def _planned_files(ctx: Ctx) -> List[str]:
    """Every file path named by the plan's units' file lists."""
    out: List[str] = []
    for unit in (ctx.flow.data("plan").get("plan") or {}).get("units") or []:
        if isinstance(unit, dict):
            out.extend(str(f) for f in unit.get("files") or [])
    return out


def _local_missing_only(ctx: Ctx, run: CheckRun) -> bool:
    """
    True when the check could not import at least one module and every module it could not import is
    this project's own and not yet written: its dotted path is named by a planned unit's file list (as
    a file, or as a directory holding one) and is not on disk in the worktree. Precondition: a module
    the plan does not name, or one already on disk, makes this False, so a genuinely missing dependency
    still reaches the install heal.
    """
    names = _NO_MODULE.findall(_read_tail(run))
    if not names:
        return False
    planned = _planned_files(ctx)
    for name in names:
        rel = name.replace(".", "/")
        if (ctx.worktree / rel).exists() or (ctx.worktree / (rel + ".py")).exists():
            return False
        if not any(f == rel + ".py" or f.startswith(rel + "/") for f in planned):
            return False
    return True


def _run_check(ctx: Ctx, mode: str, command: str,
               priority: int = check_queue.PRIORITY_NORMAL) -> CheckRun:
    wt = ctx.worktree
    out = record.check_output_path(ctx.flow, mode, _tree(wt))
    clean: List[bool] = [False]

    def waiting(position: int, limit: int) -> None:
        ctx.flow.event("check-wait", mode=mode, position=position, limit=limit)

    def started() -> None:
        # Sampled once the check holds its turn, so edits made while it queued are not taken for the check's own.
        clean[0] = _was_clean(wt)

    run = checks.run(command, wt, mode, ctx.cfg.check_timeout_secs, out, on_wait=waiting, priority=priority,
                     on_start=started, agents_dir=ctx.flow.path / "agents", flow=ctx.flow)
    if not clean[0]:
        _check_event(ctx, mode, run)
        return run
    settled = _settle_driver_changes(ctx, "check", keep=False)
    if run.ok and settled.files:
        if settled.reverted and not gitops.git(["ls-files", "--"] + settled.files, wt, check=False) and _was_clean(wt):
            # Only new files, such as a report or a cache: no code change can fix that, so no fixer is called.
            reason = ("the check passed but left new files that git does not ignore: %s. Add them to .gitignore "
                      "(or %s), then resume. They were removed; copies are at %s"
                      % (", ".join(settled.files[:_LISTED_FILES]), _exclude_file(wt), settled.saved))
            _check_event(ctx, mode, dataclasses.replace(run, ok=False, tree=""), rejected="changed-files")
            raise _stop(ctx, "environment", reason, run.output_path, [], resumable=True)
        # The check passed only with edits it made itself. Those are reverted, so this pass is of a tree nobody
        # checked: it is not a pass, and no tree is recorded for it.
        run = _downgraded(run, _changed_note(settled))
        _check_event(ctx, mode, run, rejected="changed-files")
        return run
    if run.ok and settled.error and not settled.files:
        # The tree could not be read, so nothing can say the check changed no files: it is not a pass either.
        run = _downgraded(run, "the check passed, but the tree could not be read (%s), so the check's changes "
                               "are unknown" % settled.error)
        _check_event(ctx, mode, run, rejected="tree-unreadable")
        return run
    _check_event(ctx, mode, run)
    return run


def _check_event(ctx: Ctx, mode: str, run: CheckRun, rejected: str = "") -> None:
    """The `check` event, written from the run's final verdict (after any driver-change settlement)."""
    extra: Dict[str, Any] = {"rejected": rejected} if rejected else {}
    ctx.flow.event("check", mode=mode, ok=run.ok, exit_code=run.exit_code, timed_out=run.timed_out,
                   tree=run.tree, output=run.output_path, command=run.command, **checks.timing_fields(run), **extra)


def _changed_note(settled: Settled) -> str:
    """The note for a check that passed only by changing files, worded from what actually happened to them."""
    listed = ", ".join(settled.files[:_LISTED_FILES])
    if not settled.saved:
        return ("the check passed only by changing files: %s; they were not reverted, because saving a copy failed "
                "(%s); they are still in the worktree" % (listed, settled.error))
    if settled.reverted:
        return ("the check passed only by changing files: %s; those changes were reverted (saved at %s)"
                % (listed, settled.saved))
    return ("the check passed only by changing files: %s; the revert failed (%s); the changes are still in the "
            "worktree (some may have been reverted); copy at %s" % (listed, settled.error, settled.saved))


def _downgraded(run: CheckRun, note: str) -> CheckRun:
    """The run as a failure, with `note` in its output file and its trimmed text. Not a pass, and no tree is recorded."""
    try:
        with open(run.output_path, "a", encoding="utf-8") as fh:
            fh.write("\n" + note + "\n")
    except OSError:
        pass
    return dataclasses.replace(run, ok=False, tree="", trimmed=run.trimmed + "\n" + note + "\n")


def run_once(ctx: Ctx, mode: str, command: str) -> CheckRun:
    """
    Run `command` on the current tree, with no cache and no fixer, and return its result. A red that is
    an environment failure (a timeout, a missing tool) gets its bounded heal first. A red left is re-run
    once when `checks.confirm_red` says so: then only a command that fails again is returned as red, and one
    that passes on the re-run is returned as a pass, so a flaky or infrastructure exit is not a spec
    failure.

    Raises:
        FlowStop: When an environment failure cannot be healed (the same stops `check` raises for one).
    """
    run = _run_check(ctx, mode, command)
    if run.ok:
        return run
    run, _ = _heal_environment(ctx, run, mode, command, [])
    if run.ok or not checks.confirm_red(ctx.flow, ctx.cfg.check_confirm_red, run, mode):
        return run
    rerun = _run_check(ctx, mode, command)
    if rerun.ok:
        _heal(ctx, "check-flaky", "re-ran once and it passed", mode=mode,
              tests=_failing_tests(_read_output(run)))
    return rerun


def _passed(ctx: Ctx, run: CheckRun) -> CheckRun:
    # The recorded tree is HEAD's, so a pass on a dirty worktree must not be recorded against it.
    if _is_clean(ctx.worktree):
        checks.record_pass(ctx.repo, run.tree, run.command)
    return run


def _stop_check(ctx: Ctx, cls: str, run: CheckRun, reason: str, tried: List[str]) -> FlowStop:
    text = failure_text(run)
    if cls == "check-work" and not failing_text(run):
        # The output names no failing test, so the command is not evidence of which check failed: it is not named.
        stop = _stop(ctx, cls, "%s; the output names no failing test%s" % (reason, ". " + text if text else ""), run.output_path, tried)
        stop.failing_tests = failing_tests(run)
        return stop
    stop = _stop(ctx, cls, "%s (%s)%s" % (reason, run.command, ". " + text if text else ""),
                 run.output_path, tried, resumable=cls == "environment")
    if cls == "check-work":
        stop.failing_tests = failing_tests(run)
    return stop


def _measure(ctx: Ctx, mode: str, command: str,
             priority: int = check_queue.PRIORITY_NORMAL) -> CheckRun:
    """
    The result of `command` on the current tree: a recorded one when the worktree is clean and this tree already has a
    result (pass or fail; a full pass also counts for fast), else a fresh run. Each reuse is journalled with its tree.
    """
    wt = ctx.worktree
    tree = _tree(wt)
    if tree and _is_clean(wt):
        if used := checks.pass_on_record(ctx.repo, tree, checks.satisfying_commands(mode, command, ctx.cfg.check_fast, ctx.cfg.check_full)):
            ctx.flow.event("check_reused", mode=mode, tree=tree, ok=True, command=used)
            record.journal(ctx.flow, "Check (%s) not re-run: tree %s already passed `%s`." % (mode, tree[:12], used))
            return CheckRun(ok=True, command=command, mode=mode, exit_code=0, timed_out=False,
                            duration_secs=0.0, tree=tree, output_path="", trimmed="", reused=True)
        red = checks.red_before(ctx.flow.path, tree, command)
        reused = checks.reused_red(red, mode) if red is not None else None
        if reused is not None:
            ctx.flow.event("check_reused", mode=mode, tree=tree, ok=False)
            record.journal(ctx.flow, "Check (%s) not re-run: tree %s already failed `%s`; the recorded "
                                     "result is used." % (mode, tree[:12], command))
            return reused
    return _run_check(ctx, mode, command, priority)


def _record_red(ctx: Ctx, run: CheckRun) -> None:
    # Like a pass, a red is only true of HEAD's tree when the worktree is clean and has not moved.
    if not run.reused and not run.timed_out and run.tree and _is_clean(ctx.worktree) \
            and run.tree == _tree(ctx.worktree):
        checks.record_red(ctx.flow.path, run)


def _heal_environment(ctx: Ctx, run: CheckRun, mode: str, command: str, tried: List[str],
                      priority: int = check_queue.PRIORITY_NORMAL) -> Tuple[CheckRun, bool]:
    """
    F6: Heal an environment failure: re-run after timeout, or run install command once if dependency
    is missing and no external modules are involved. Returns (result, install_was_called) tuple, or raises
    FlowStop if healing is not applicable or fails. install_was_called is True if _install was invoked.
    """
    failure = classify_check(run, None)
    if failure.cls == "environment" and failure.detail.get("kind") == "missing-dependency" \
            and _local_missing_only(ctx, run):
        # Code that cannot import this project's own module is red work (a unit has yet to write it), not a missing tool.
        failure = Failure("check-work", "the check fails", evidence=run.output_path,
                          detail={"tests": _failing_tests(_read_output(run))})
    if failure.cls != "environment":
        return run, False

    kind = failure.detail.get("kind")
    if kind == "timeout":
        tried.append(check_attempts.RERAN_AFTER_TIMEOUT)
        _heal(ctx, "environment", "re-running the check once after a timeout", mode=mode)
        new_run = _run_check(ctx, mode, command, priority)
        if new_run.ok:
            return new_run, False
        raise _stop_check(ctx, "environment", new_run, "the check timed out again", tried)

    if not ctx.cfg.install:
        missing = _external_missing(ctx, run)
        raise _stop_check(ctx, "environment", run,
                          "the check needs a dependency%s and no install command is configured"
                          % (" (%s is not installed)" % ", ".join(missing) if missing else ""), tried)

    irun = _heal_install(ctx, tried)
    if not irun.ok:
        raise _stop_check(ctx, "environment", irun, "the install command failed", tried)
    new_run = _run_check(ctx, mode, command, priority)
    if new_run.ok:
        return new_run, True
    tried.append(check_attempts.RERAN_AFTER_INSTALL)
    # A red that names failing tests is a test red, even when its output mentions a missing tool: the install worked.
    # A timeout is never a test red, whatever its log holds.
    if classify_check(new_run, None).cls == "environment" and (new_run.timed_out or not _failing_tests(_read_output(new_run))):
        raise _stop_check(ctx, "environment", new_run, "the check still fails the same way after install", tried)
    return new_run, True


def _install_for_blocked_fixer(ctx: Ctx, blocked: Blocked, tried: List[str], installed: bool,
                               mode: str, command: str, priority: int) -> Optional[CheckRun]:
    """
    F6, F19: When a fixer reports environment need, attempt install once if not already done and if
    dependency manifests have not changed against the base. After a good install, `command` (the check in `mode`)
    runs again. Returns the passing run when the check is now green, None to raise Blocked unchanged. F19: check
    manifests/lockfiles against base before installing; if they changed, do not install.
    """
    if blocked.needs != "environment" or not ctx.cfg.install or installed:
        return None

    # F19: Check if manifests/lockfiles changed against base; if so, don't install
    if _manifests_changed(ctx):
        return None

    irun = _heal_install(ctx, tried)
    if not irun.ok:
        return None
    current = _run_check(ctx, mode, command, priority)
    if current.ok:
        _heal(ctx, "environment", "check green after the install a blocked fixer asked for", mode=mode)
        return current
    return None


_MANIFEST_NAMES = frozenset([
    "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "setup.py", "setup.cfg", "pyproject.toml", "Gemfile", "Gemfile.lock",
    "Cargo.toml", "Cargo.lock", "go.mod", "go.sum", "pom.xml",
    "pubspec.yaml", "pubspec.lock", ".ruby-version", ".nvmrc", ".python-version",
    "poetry.lock", "uv.lock", "composer.json", "composer.lock", "bun.lock", "bun.lockb",
])


def _is_manifest(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return (name in _MANIFEST_NAMES or name.startswith(("requirements", "Pipfile"))
            or name.startswith("build.gradle"))


def _manifests_changed(ctx: Ctx) -> bool:
    """
    F19: True when a dependency manifest or lockfile differs between the branch and its base.

    A manifest the driver's own install committed (recorded in `driver_install`) does not count while HEAD still
    holds the blob the driver wrote; a later change to it by anyone else does count.

    Fails closed: when the diff cannot be read, it reports True so no install runs unseen.
    """
    try:
        gitops.fetch(ctx.worktree)
        out = gitops.git(["diff", "--name-only", "origin/" + ctx.cfg.base + "...HEAD"], ctx.worktree)
        data = ctx.flow.data("driver_install") or {}
        known = data.get("paths") or {}
        commits = data.get("commits") or {}
        for rel in out.splitlines():
            if not rel or not _is_manifest(rel):
                continue
            blob = gitops.git(["rev-parse", "--verify", "-q", "HEAD:" + rel], ctx.worktree, check=False)
            driver_sha = commits.get(rel) or ""
            # The driver's record holds only while its own commit is still the last to touch the file: a later
            # commit on the branch that restores the same blob is the branch's own change.
            last = gitops.git(["log", "-1", "--format=%H", "HEAD", "--", rel], ctx.worktree, check=False)
            if driver_sha and known.get(rel) and known.get(rel) == blob and last == driver_sha:
                continue
            return True
    except (gitops.GitError, OSError):
        return True
    return False


def fixer_round(ctx: Ctx, mode: str, command: str, current: CheckRun, fixer: Callable[[CheckRun, int], None],
                rnd: int, tried: List[str], priority: int, installed: bool, confirmed: bool,
                verify: Optional[Callable[[], None]] = None) -> Tuple[CheckRun, bool]:
    """
    One fixer round on the red `current`. Returns (the newest run, confirmed). The round is appended to `tried`
    before the fixer runs, so a round that raises still counts. `verify`, when given, runs right after the fixer and
    before any check. A fixer blocked on the environment gets one install, and then the check runs again in `mode`.
    """
    wt = ctx.worktree
    _heal(ctx, "check-work", "fixer round %d" % rnd, mode=mode, round=rnd)
    tried.append(check_attempts.fixer_round(rnd))
    try:
        fixer(current, rnd)
    except Blocked as blocked:
        # F6, F19: the blocked fixer's environment need, installed once; a green check is still verified.
        healed = _install_for_blocked_fixer(ctx, blocked, tried, installed, mode, command, priority)
        if healed is None:
            raise
        if verify is not None:
            verify()
        return healed, confirmed
    if verify is not None:
        verify()
    idle = checks.rerun_after_idle_fixer(current.tree, _tree(wt), _is_clean(wt), confirmed)
    red, confirmed = current, confirmed or idle
    run = _run_check(ctx, mode, command, priority) if idle else _measure(ctx, mode, command, priority)
    if run.ok and idle:
        _heal(ctx, "check-flaky", "the fixer changed nothing and the re-run passed", mode=mode,
              tests=_failing_tests(_read_output(red)))
        return run, confirmed
    if run.ok:
        _heal(ctx, "check-work", "check green after fixer round %d" % rnd, mode=mode, round=rnd)
        return run, confirmed
    _record_red(ctx, run)
    return run, confirmed


# The line a fast check records when the base is not merged in because main is red (#1509).
_MAIN_HELD = "did not merge main in, because main is red"


def check(ctx: Ctx, mode: str = "fast", fixer: Optional[Callable[[CheckRun, int], None]] = None,
          raise_on_fail: bool = True, priority: int = check_queue.PRIORITY_NORMAL,
          tried: Optional[List[str]] = None) -> CheckRun:
    """
    Run the repo's check and heal what the table allows: reuse a recorded result for this tree (pass or fail), install
    a missing dependency once, re-run a timeout once, re-run a failure once (flaky; see `checks.should_confirm_red` for
    when `check.confirm_red` skips it), then two fixer rounds. A round that leaves the tree unchanged gets one fresh run
    per call (`checks.rerun_after_idle_fixer`). A fixer that reports it is blocked ends the rounds: see `Blocked`.
    When `tried` is given, the caller's list is filled in place, so a caller can read what was tried after a red
    result that was not raised.

    Raises:
        Blocked: When a fixer's worker reports it cannot finish. Recorded reds are cleared if an install was run.
        FlowStop: When an unrecoverable check failure occurs (timeout, missing dependency with no install command,
            unresolved base-merge conflicts, or the check still failing after all healing attempts).

    Precondition: the worktree is clean or committable, a valid repository, and the base reference is fetchable.
    """
    command = ctx.cfg.check_fast if mode == "fast" else ctx.cfg.check_full
    wt = ctx.worktree
    if tried is None:
        tried = []
    installed = confirmed = False  # confirmed: a red on the current tree has been re-run fresh in this call
    run = _measure(ctx, mode, command, priority)
    if run.ok:
        return run if run.reused else _passed(ctx, run)

    current = run
    if run.reused:
        # F12: the red is keyed by tree, and the base can move with the tree unchanged. A stale branch
        # can fail for that reason alone, so sync the base before spending fixer rounds on a reused red.
        held = mode == "fast" and main_red.hold_sync(ctx)
        if held:
            tried.append(_MAIN_HELD)
        if not held and _is_clean(wt) and _behind_base(ctx) and sync_base(ctx, red_before=True):
            tried.append(check_attempts.MERGED_BASE)
            rerun = _run_check(ctx, mode, command, priority)
            if rerun.ok:
                return _passed(ctx, rerun)
            # The merge can bring in new dependencies, so the red after it gets the environment heal (#939).
            current, installed = _heal_environment(ctx, rerun, mode, command, tried, priority)
            if current.ok:
                return _passed(ctx, current)
            _record_red(ctx, current)
        else:
            tried.append(check_attempts.USED_RECORDED_RED)
    else:
        # F6: Use helper to handle environment failures
        current, install_called = _heal_environment(ctx, run, mode, command, tried, priority)
        installed = install_called  # Track whether install was actually called
        if current.ok:
            return current if current.reused else _passed(ctx, current)

        # A branch that fell behind the base can fail for that reason alone (some repos' checks refuse a
        # stale branch outright). Bring the base in once before spending re-runs or fixer calls on it.
        held = mode == "fast" and main_red.hold_sync(ctx)
        if held:
            tried.append(_MAIN_HELD)
        synced = bool(not held and _is_clean(wt) and _behind_base(ctx) and sync_base(ctx, red_before=True))
        if synced:
            tried.append(check_attempts.MERGED_BASE)
        if synced or checks.confirm_red(ctx.flow, ctx.cfg.check_confirm_red, current, mode):
            rerun = _run_check(ctx, mode, command, priority)
            if rerun.ok:
                found = classify_check(run, rerun)
                _heal(ctx, "check-flaky", "re-ran once and it passed", mode=mode, tests=found.detail.get("tests", []))
                return _passed(ctx, rerun)
            current, confirmed = rerun, not synced
            tried.append(check_attempts.RERAN_FAILED)
            if synced and not installed:
                # The merge can bring in new dependencies, so the red after it gets the environment heal (#939).
                current, installed = _heal_environment(ctx, rerun, mode, command, tried, priority)
                if current.ok:
                    return _passed(ctx, current)
        _record_red(ctx, current)

    if mode == "fast":
        # #1509: while main is red, a failure main already has pauses this flow before any fixer runs.
        main_red.pause_if_affected(ctx, current, tried)
    if fixer is not None:
        for rnd in (1, 2):
            current, confirmed = fixer_round(ctx, mode, command, current, fixer, rnd, tried, priority, installed,
                                             confirmed)
            if current.ok:
                return current if current.reused else _passed(ctx, current)
    if raise_on_fail:
        raise _stop_check(ctx, "check-work", current, "the %s check still fails" % mode, tried)
    return current


def install(ctx: Ctx, tried: Optional[List[str]] = None) -> CheckRun:
    """
    The install command, run by the driver with its changes settled (see `_settle_driver_changes`). The worktree
    stage calls this for the routine setup install, so it is not a heal: no `heal` event is written and the flow's
    recorded reds are kept. The `tried` parameter is accepted for existing callers but not used.
    """
    return _install(ctx)


def _heal_install(ctx: Ctx, tried: List[str]) -> CheckRun:
    """
    The install a heal runs (a missing dependency, or a blocked fixer's need): journalled as an environment heal,
    recorded in `tried`, and the flow's recorded reds are dropped since the environment changed.
    """
    install = ctx.cfg.install or ""
    _heal(ctx, "environment", "running the install command once", install=install)
    irun = _install(ctx)
    tried.append(check_attempts.ran_exit(install, irun.exit_code))
    checks.clear_reds(ctx.flow.path)
    return irun


def _install(ctx: Ctx) -> CheckRun:
    """Run the install command once and settle what it wrote. It writes no heal event and touches no reds."""
    wt = ctx.worktree
    install = ctx.cfg.install or ""
    ipath = record.check_output_path(ctx.flow, "install", _tree(wt))
    clean = _was_clean(wt)
    irun = checks.run(install, wt, "install", ctx.cfg.check_timeout_secs, ipath, agents_dir=ctx.flow.path / "agents")
    # A failed or killed install may have left half-written files: they are not committed as the driver's
    # change. They stay dirty, so the failure stop or the dirty stop names them.
    if clean and irun.ok:
        _settle_driver_changes(ctx, "install", keep=True)
    if clean:
        # Mark what a failed install left, so the stop and the resume refusal offer to restore it rather than
        # commit it as the human's change; a passing install clears the mark (#915).
        try:
            record.mark_install_leftovers(ctx.flow, [] if irun.ok else gitops.changed_files(wt))
        except (gitops.GitError, OSError):
            pass
    return irun


# ---------------------------------------------------------------------------------------------
# Base moved
# ---------------------------------------------------------------------------------------------

_MARKER = re.compile(r"^(<<<<<<< |>>>>>>> |=======$)", re.MULTILINE)


def _has_markers(wt: Path, files: List[str]) -> bool:
    for rel in files:
        try:
            if _MARKER.search((wt / rel).read_text(encoding="utf-8", errors="replace")):
                return True
        except OSError:
            continue
    return False


def _undo_merge(wt: Path, pre: str) -> None:
    try:
        gitops.abort_merge(wt)
    except gitops.GitError:
        pass
    gitops.git(["reset", "--hard", pre], wt)


def _behind_base(ctx: Ctx) -> bool:
    """True when the base has commits the branch lacks. Fetches; a fetch failure counts as not behind."""
    try:
        gitops.fetch(ctx.worktree)
        return gitops.is_behind(ctx.worktree, "origin/" + ctx.cfg.base)
    except gitops.GitError:
        return False


class Undecided(Exception):
    """The conflict resolver needs the human to choose between the two sides. The merge is already undone."""

    def __init__(self, questions: List[Dict[str, Any]], files: List[str]) -> None:
        super().__init__("%d question(s) about the conflicts in %s" % (len(questions), ", ".join(files)))
        self.questions = questions
        self.files = files


_ASK_TEXT = (
    "\nIf the two sides disagree about behaviour, so that both cannot be kept and choosing one changes what the "
    "product does, do not guess. Return status `needs_answers` and put each such decision in `questions`, with "
    "a question, the context, at least two options (each with an id, a label and a consequence), your "
    "recommended option id, and `impact`: one sentence, in business terms, on what the human gains or risks. "
    "Resolve everything else yourself without asking.\n"
    "An answer in the person's own words is the decision. Follow it. If you disagree, doubt it, or cannot tell what "
    "it means for your work, do not override or ignore it: return a question (status needs_answers, in `questions`) "
    "that quotes their words and says what you would do instead.")


def sync_base(ctx: Ctx, red_before: bool = False, decisions: Optional[str] = None, check_after: bool = True) -> bool:
    """
    Merge base into the branch when it is behind. True when something was merged in, False when not
    behind. Conflicts get one resolver call and a check; otherwise the merge is undone and the flow
    stops with class `conflict`. With `red_before` (the caller's check was already red before the merge),
    a red check after a resolved merge is not the merge's fault: the merge is kept and True is returned,
    so the caller's fixer rounds see the red (#776).

    A caller that can park passes `decisions` (the human's answers so far, "" at first). The resolver may then
    ask instead of guessing: the merge is undone and Undecided carries its questions.

    With `check_after=False` no check runs after resolved conflicts: the merge is kept and True is returned.
    The caller must then prove the merged code itself before it pushes, and a red there keeps the merge.
    """
    wt = ctx.worktree
    gitops.fetch(wt)
    base_ref = "origin/" + ctx.cfg.base
    if not gitops.is_behind(wt, base_ref):
        return False
    require_clean(wt)  # undoing a failed merge resets the tree
    pre = gitops.head_sha(wt)
    clean, conflicted = gitops.merge_in(wt, base_ref)
    if clean:
        _heal(ctx, "base-stale", "merged %s into the branch" % base_ref)
        return True

    names = ", ".join(conflicted)
    prompt = ("The branch is being merged with %s and these files have conflict markers: %s.\n"
              "Resolve every conflict marker, keeping the intent of both sides. Edit only those files. "
              "Do not run git." % (base_ref, "; ".join(conflicted)))
    if decisions is not None:
        prompt += _ASK_TEXT
        if decisions:
            prompt += ("\nThe human has already decided these. Follow them, and ask about one again only to doubt an "
                       "answer in their own words:\n" + decisions)
    rspec = CallSpec(role="conflict_resolver", prompt=prompt, schema=schemas.CONFLICT_RESOLVER, cwd=wt,
                     tools=("Read", "Edit", "Grep", "Glob"), allowed_tools=("Read", "Edit", "Grep", "Glob"),
                     writes=True, label="base-stale")
    _heal(ctx, "base-stale", "conflicts in %s; one resolver call" % names, files=conflicted)
    tried = ["merged %s: conflicts in %s" % (base_ref, names), "one conflict_resolver call"]
    resolved = False
    result: Optional[CallResult] = None
    try:
        result = call(ctx, rspec)
        resolved = (isinstance(result.output, dict) and result.output.get("status") == "done"
                    and not _has_markers(wt, conflicted))
    except Shortfall as exc:
        result = exc.result
    except FlowStop:
        _undo_merge(wt, pre)
        raise
    out: Dict[str, Any] = result.output if result is not None and isinstance(result.output, dict) else {}
    asked = [q for q in out.get("questions") or [] if isinstance(q, dict)]
    if decisions is not None and out.get("status") == "needs_answers" and asked:
        _undo_merge(wt, pre)
        _heal(ctx, "base-stale", "the resolver asked about the conflicts; the merge is undone until answered",
              files=conflicted)
        raise Undecided(asked, list(conflicted))
    evidence = _call_evidence(ctx, result)
    if not resolved:
        _undo_merge(wt, pre)
        raise _stop(ctx, "base-stale", "could not resolve the conflicts in %s" % names, evidence, tried)

    commit(ctx, "Merge %s into the branch (conflicts resolved)" % base_ref)
    if not check_after:
        _record_resolved(ctx, conflicted, str(out.get("summary") or ""))
        _heal(ctx, "base-stale", "conflicts resolved; no check ran here because the caller checks the merged code "
                                 "next", files=conflicted)
        return True
    run = check(ctx, "fast", raise_on_fail=False)
    if run.ok or red_before:
        _record_resolved(ctx, conflicted, str(out.get("summary") or ""))
    if run.ok:
        _heal(ctx, "base-stale", "conflicts resolved and the check is green", files=conflicted)
        return True
    if red_before:
        _heal(ctx, "base-stale", "conflicts resolved; the check was red before the merge too, so the merge is "
                                 "kept and the fixer rounds follow", files=conflicted)
        return True
    tried.append("check after the merge failed")
    _undo_merge(wt, pre)
    raise _stop(ctx, "base-stale", "conflicts in %s were resolved but the check fails" % names,
                run.output_path or evidence, tried)


def _record_resolved(ctx: Ctx, files: List[str], summary: str) -> None:
    """Keep what conflicted and how it was settled, for the merge gate."""
    merges = list(ctx.flow.data("base_conflicts").get("merges") or [])
    merges.append({"files": list(files), "summary": " ".join(summary.split())[:600]})
    ctx.flow.set_data("base_conflicts", {"merges": merges})


# ---------------------------------------------------------------------------------------------
# After the merge
# ---------------------------------------------------------------------------------------------

def after_merge(ctx: Ctx, what: str, fn: Callable[[], None]) -> Optional[str]:
    """
    Run a post-merge step. A failure is retried once; a second failure becomes a warning string. Never
    raises: the flow finishes as merged.
    """
    first_error = ""
    for attempt in (1, 2):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - nothing after a confirmed merge may fail the flow
            if attempt == 1:
                first_error = str(exc) or type(exc).__name__
                _heal(ctx, "cleanup", "%s failed; retrying once" % what, error=first_error)
                continue
            warning = "%s failed after a retry: %s" % (what, str(exc) or type(exc).__name__)
            _heal(ctx, "cleanup", "warning: %s" % warning, warning=warning)
            return warning
        else:
            if attempt == 2:
                _heal(ctx, "cleanup", "%s succeeded on retry" % what, error=first_error)
            return None
    return None  # pragma: no cover

