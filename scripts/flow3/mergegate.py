"""
The merge gate (PLAN.md section 7.8): the screen the human sees, and the merge stage that runs after
the human chose merge.

The merge runs in the repo's shared merge line (merge_line, under <git-common-dir>/merge-queue) so merges
happen one at a time. Base is merged into the branch,
never rebased, so there is no force push anywhere. The exact tree that will merge gets the full check;
the provider's own report, not a command's exit code, says whether it merged.
"""

import contextlib
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from scripts.flow3 import (
    check_attempts, checks, config, finding_dedupe, finding_summary, gate_checks, gitops, heal, human_steps, main_red,
    mainsweep, mustdo, north_star, panel_decided, record, repair_record, repoconfig, signoff, suite_scan, ticket_metrics,
)
from scripts.flow3 import testpaths
from scripts.flow3.context import Ctx
from scripts.flow3.provider import BaseMoved, ProviderError
from scripts.flow3.steps import common
from scripts.flow3.types import FlowStop, StageResult
from scripts.testctl import guard as test_guard
from scripts.workflow import check_queue, merge_line

def _d(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


# Replaced in tests so waits do not take real time.
_sleep = time.sleep

LOCK_POLL_SECS = 5.0
LOCK_WAIT_SECS = 30 * 60.0
CONFIRM_TRIES = 5
CONFIRM_POLL_SECS = 2.0


# ---------------------------------------------------------------------------------------------
# The screen
# ---------------------------------------------------------------------------------------------

def _section(title: str, lines: List[str]) -> List[str]:
    return ["", title] + (lines if lines else ["  (nothing recorded)"])


def _plan_units(ctx: Ctx) -> List[str]:
    plan = ctx.flow.data("plan").get("plan")
    units = plan.get("units") if isinstance(plan, dict) else None
    return ["  - %s" % (u.get("title") or u.get("id")) for u in units or [] if isinstance(u, dict)]


def _diff_stat(ctx: Ctx) -> List[str]:
    try:
        text = gitops.git(["diff", "--stat", "origin/%s...HEAD" % ctx.cfg.base], ctx.worktree)
    except (gitops.GitError, RuntimeError, OSError):
        return ["  (diff stat unavailable)"]
    return ["  " + ln for ln in text.splitlines()] or ["  (no changes against %s)" % ctx.cfg.base]


def shown_tree(flow: Any) -> str:
    """
    The tree of the pull request's head as the gate shows it: the commit a merge would approve (a finished
    repair's head, else the commit last judged). "" when it cannot be read. Never raises.
    """
    try:
        head = repair_record.repaired_head(flow) or record.merge_reference(flow)
        evidence = _d(flow.data("gate_checks"))
        if head and evidence.get("tree") and evidence.get("head") == head:
            return str(evidence["tree"])
        for where in (flow.get("worktree"), flow.get("repo_root") if head else None):
            if where and Path(str(where)).is_dir():
                return gitops.tree_id(Path(str(where)), head or "HEAD")
    except Exception:  # noqa: BLE001 - an unreadable tree is said on the screen, it never hides the screen
        pass
    return ""


CHECK_UNREADABLE = "the record could not be read"


def check_section(flow: Any, *, repo: str, has_tests_command: bool, full_command: str) -> List[str]:
    """
    The `Check` section: what ran on the shown tree, and what did not. A read error shows `not run on this tree`
    for the checks, never an exception.
    """
    try:
        tree = shown_tree(flow)
        try:
            full_on_record = bool(checks.pass_on_record(repo, tree, [full_command])) if tree else False
        except Exception:  # noqa: BLE001 - an unreadable record is no pass
            full_on_record = False
        return gate_checks.check_lines(flow.events(), shown_tree=tree,
                                       evidence=_d(flow.data("gate_checks")),
                                       ticket_tests=_d(flow.data("ticket_tests")),
                                       full_on_record=full_on_record,
                                       has_spec_files=bool(_d(flow.data("spec_tests")).get("files")),
                                       has_tests_command=has_tests_command, full_command=full_command)
    except Exception as exc:  # noqa: BLE001 - the screen still shows, with the checks marked as not run
        return ["  %s the full suite (`%s`) has no green result on this tree." % (gate_checks.BANNER, full_command),
                "  check not run on this tree (%s: %s)" % (CHECK_UNREADABLE, type(exc).__name__)]


TEST_BUDGET_FILE = "test_budget.json"


def _tests_added(ctx: Ctx) -> List[str]:
    """
    The `Tests added (inform only)` section: the test guard against the ticket's base, with reasons from
    <flow dir>/test_budget.json. Records one `test_guard` event per (base, head) with the numbers. Any fault
    prints one line and never stops the gate.
    """
    try:
        base = str(ctx.flow.get("base") or ctx.cfg.base or "").strip() or "main"
        cfg = test_guard.parse_config(getattr(ctx.cfg, "tests_guard", None) or None)
        budget = Path(ctx.flow.path) / TEST_BUDGET_FILE
        report = test_guard.run_guard(Path(ctx.worktree), "origin/%s" % base, config=cfg,
                                      reasons_path=budget if budget.exists() else None)
    except Exception as exc:  # the guard informs; it must never stop the gate
        return gate_checks.test_guard_lines(None, error="%s: %s" % (type(exc).__name__, exc))
    numbers = test_guard.json_numbers(report)
    try:
        seen = any(ev.get("kind") == "test_guard" and ev.get("base") == numbers["base"]
                   and ev.get("head") == numbers["head"] for ev in ctx.flow.events())
        if not seen:
            ctx.flow.event("test_guard", **numbers)
    except (OSError, ValueError):
        pass  # a torn events file must not hide the numbers
    return gate_checks.test_guard_lines(report)


def _finding_titles(ctx: Ctx) -> Dict[str, str]:
    titles: Dict[str, str] = {}
    for rnd in ctx.flow.data("review").get("rounds") or []:
        for f in (rnd.get("findings") or []) if isinstance(rnd, dict) else []:
            if isinstance(f, dict):
                titles[str(f.get("id"))] = str(f.get("title") or "")
    return titles


def _merged(ctx: Ctx) -> Dict[str, Dict[str, Any]]:
    """Keeper id -> the keeper finding a review round merged duplicates into (finding_dedupe, #1053)."""
    return {str(f.get("id")): f for rnd in ctx.flow.data("review").get("rounds") or []
            for f in (_d(rnd).get("findings") or []) if isinstance(f, dict) and f.get("merged")}


def _named(ids: List[Any], titles: Dict[str, str], also: Optional[Dict[str, str]] = None) -> str:
    return ", ".join(((("%s (%s)" % (i, titles[str(i)])) if titles.get(str(i)) else str(i))
                      + (also or {}).get(str(i), "")) for i in ids)


def approved_spec_edits(rounds: List[Any]) -> List[str]:
    """One line per spec test edit the human approved, kept or put back, with the question and what was approved."""
    lines = []
    for e in [e for r in rounds if isinstance(r, dict) for e in r.get("spec_approved_edited") or []]:
        lines.append("Spec test %s %s you approved at question %s (%s)%s" % (
            e.get("file"), "edited as" if e.get("kept") else "put back: the edit went beyond what", e.get("question"),
            e.get("approved"), "" if e.get("kept") else ": %s" % e.get("why")))
    return list(dict.fromkeys(lines))


def _send_back_lines(ctx: Ctx, open_ids: List[str], titles: Dict[str, str]) -> List[str]:
    """
    Which open findings a send-back would take without the notes naming them (fix.sendback_candidates, the fix
    step's own selection), which it would not, and the command. Read-only.
    """
    from scripts.flow3.steps import fix  # lazy: the fix step is not needed to merge
    command = "  Send back with: %s merge %s --repo %s --send-back \"NOTES\"" % (
        repoconfig.DRIVER, ctx.flow.get("issue"), ctx.repo)
    try:
        taken = fix.sendback_candidates(ctx)
    except Exception as exc:  # noqa: BLE001 - said on the screen; it must not hide the findings
        return ["  Which findings a send-back takes could not be worked out (%s), so name each one in your notes."
                % type(exc).__name__, command]
    if not taken:
        lines = ["  A send-back takes no finding by itself: it needs notes that say what to change."]
    else:
        lines = ["  A send-back takes, besides what your notes say: " + _named(list(taken), titles)]
    left = [i for i in open_ids if i not in taken]
    if left:
        lines.append("  A send-back does not take, unless your notes ask for it: " + _named(left, titles))
    return lines + [command]


def _findings(ctx: Ctx) -> List[str]:
    """
    Fixed and open findings. Open is every *doing it* finding no fix round fixed, from every review round, plus
    every regression a fix check found that no fix round fixed (gate_open, from every fix round, so a send-back
    fix round does not hide them). Each open line says why when the fix record knows (open_reason). A finding the
    human answered `fix` that is still open is marked, because the human was told it was recorded.
    """
    titles, merged = _finding_titles(ctx), _merged(ctx)
    also = {k: finding_dedupe.also_text(v) for k, v in merged.items()}
    rounds = [r for r in ctx.flow.data("fix").get("rounds") or [] if isinstance(r, dict)]
    review = [r for r in ctx.flow.data("review").get("rounds") or [] if isinstance(r, dict)]
    lines: List[str] = []
    gone = {str(i) for v in merged.values() for i in v["merged"]}  # a merged id is shown only beside its keeper
    fixed: List[Any] = [i for r in rounds for i in r.get("fixed") or [] if str(i) not in gone]
    if fixed:
        lines.append("  Fixed: " + _named(fixed, titles, also))
    auto = sorted({str(p) for r in rounds for p in r.get("spec_auto_edited") or []})
    if auto:
        lines.append("  Spec test files a fixer edited under an automatic release: " + ", ".join(auto))
    lines += ["  " + ln for ln in approved_spec_edits(rounds)]
    if not rounds and not review:
        return lines
    items = finding_summary.still_open(ctx.flow)
    if not items:
        lines.append("  Open: none")
        return lines + _send_back_lines(ctx, [], titles)
    lines.append("  Open (%d), not fixed:" % len(items))
    grouped = finding_summary.problems(ctx.flow, items)
    for n, p in enumerate(grouped, 1):
        lines.append("  %d. %s" % (n, p["headline"]))
        lines += ["       %s" % point for point in p["points"]]
    if grouped:
        lines.append("  Each finding:")
    for i in items:
        why = i["why"]
        lines.append("  - %s (%s)%s%s%s" % (i["id"], i["title"], also.get(i["id"], ""), (": " + why) if why else "",
                                          ": YOU ANSWERED `fix`, and it was not done" if i["asked"] else ""))
    # A regression has no review title, so the open list's own title is used too.
    return lines + _send_back_lines(ctx, [i["id"] for i in items],
                                    {**titles, **{i["id"]: i["title"] for i in items}})


def _deferred(ctx: Ctx) -> List[str]:
    lines: List[str] = []
    titles = _finding_titles(ctx)
    for rnd in ctx.flow.data("review").get("rounds") or []:
        for d in _d(_d(rnd).get("triage")).get("deferred") or []:
            if isinstance(d, dict):
                lines.append("  - %s: %s" % (_named([d.get("finding_id")], titles),
                                           signoff.refresh(ctx.flow, str(d.get("reason")))))
    return lines


def _north_star_read(rnd: Dict[str, Any], lens: str) -> bool:
    """True when a saved review round had a North Star state and did not list the lens as blind."""
    ns = rnd.get("north_star_blind")
    if not isinstance(ns, dict) or "lenses" not in ns:
        return False
    blind = {str(item[0]) for item in ns.get("lenses") or [] if isinstance(item, (list, tuple)) and item}
    return lens not in blind


def _north_star_unread(ctx: Ctx) -> List[str]:
    """Lenses Nick could not read: raised in an earlier review round (named with that round) and in the latest one."""
    state = north_star.load_state(ctx)
    lines: List[str] = []
    rounds = [r for r in (ctx.flow.data("review").get("rounds") or []) if isinstance(r, dict)]
    for idx, rnd in enumerate(rounds):
        ns = rnd.get("north_star_blind") or {}
        for item in ns.get("raised") or []:
            if not (isinstance(item, (list, tuple)) and len(item) == 2):
                continue
            lens, reason = str(item[0]), str(item[1] or "no reason recorded")
            later = any(_north_star_read(r, lens) for r in rounds[idx + 1:])
            note = "; a later round read it" if later else ""
            lines.append("- %s: blind in review round %d (%s)%s. Nick judged that round's change without it."
                         % (lens, idx + 1, reason, note))
    for lens, reason in north_star.raised_lenses(state):
        row = (state.get("lenses") or {}).get(lens) or {}
        attempts = int(row.get("attempts") or 0)
        tried = "after %d attempts" % attempts if attempts else "without a scout call"
        lines.append("- %s: blind %s in review (%s). Nick judged the change without it."
                     % (lens, tried, reason or "no reason recorded"))
    return lines


def _scope_inferred(ctx: Ctx) -> List[str]:
    """
    Every review item whose scope the driver inferred from the files it names (#1117, review_route.infer_scopes), in
    any bucket of any round, with what became of it: fixed, still open, filed, deferred, or asked you.
    """
    titles = _finding_titles(ctx)
    files_of = {str(f.get("id")): str(f.get("file") or "") for r in ctx.flow.data("review").get("rounds") or []
                for f in _d(r).get("findings") or [] if isinstance(f, dict)}
    fixed = {str(i) for r in ctx.flow.data("fix").get("rounds") or [] for i in _d(r).get("fixed") or []}
    lines: List[str] = []
    for rnd in ctx.flow.data("review").get("rounds") or []:
        triage, filed = _d(_d(rnd).get("triage")), _d(_d(rnd).get("filed"))
        for bucket in ("doing_it", "deferred", "needs_you"):
            for item in triage.get(bucket) or []:
                if not (isinstance(item, dict) and item.get("scope_inferred")):
                    continue
                fid = str(item.get("finding_id"))
                if bucket == "doing_it":
                    what = "fixed" if fid in fixed else "still open"
                elif bucket == "needs_you":
                    what = "asked you"
                elif isinstance(_d(filed.get(fid)).get("issue"), int):
                    what = "filed as #%d" % _d(filed.get(fid))["issue"]
                else:
                    what = "deferred: %s" % signoff.refresh(ctx.flow, str(item.get("reason")))
                named = [str(x) for x in item.get("files") or [] if x] or [files_of.get(fid) or "no file"]
                lines.append("  - %s: inferred %s from the files it names (%s); %s"
                             % (_named([fid], titles), item.get("scope"), ", ".join(named), what))
    return lines


def _measurements(ctx: Ctx) -> List[str]:
    lines: List[str] = []
    for rnd in ctx.flow.data("review").get("rounds") or []:
        for m in (rnd.get("measurements") or []) if isinstance(rnd, dict) else []:
            if isinstance(m, dict) and not m.get("ran"):
                lines.append("  - %s: `%s`" % (m.get("finding_id"), m.get("command")))
    return lines


def _test_edits(ctx: Ctx) -> List[str]:
    edits = list(ctx.flow.data("implement").get("test_edits") or [])
    edits += ctx.flow.data("fixer_test_edits").get("edits") or []  # a check fixer's judged edits (#928)
    return ["  - %s (%s): %s" % (e.get("file"), e.get("verdict"), e.get("reason"))
            for e in edits if isinstance(e, dict) and e.get("applied")]


def _widened(ctx: Ctx) -> List[str]:
    """Files a worker was given outside its list for one attempt without asking (#923), and files an option the human did not
    pick added to a fixer's list (#1473)."""
    rows = list(ctx.flow.data("implement").get("widened") or []) + list(ctx.flow.data("fix_widened").get("rows") or [])
    return ["  - %s (%s): %s" % (", ".join(str(f) for f in w.get("files") or []), w.get("role"), w.get("reason") or "")
            for w in rows if isinstance(w, dict)]


def _panel_decided(ctx: Ctx) -> Tuple[List[panel_decided.PanelDecision], List[str]]:
    """The panel's standing answers (consensus source, overrules excluded) and the lines the gate shows for them."""
    rows, note = panel_decided.decided(ctx.flow, ctx.repo)
    lines: List[str] = []
    issue, repo = ctx.flow.get("issue"), ctx.flow.get("repo") or ctx.repo
    for r in rows:
        lines.append("  - [%s] %s -> %s (the panel: %s). Reason: %s" % (
            r.question_id, r.decision, r.option_id or "option", ", ".join(r.voters), r.reason or "none given"))
        lines.append("    wrong? python3 -m scripts.flow3 overrule %s %s %s --repo %s --reason WHY"
                     % (issue, r.question_id, "|".join(r.other_options) or "option", repo))
    if note:
        lines.append("  Note: %s" % note)
    return rows, lines


def _decisions(ctx: Ctx) -> List[str]:
    lines: List[str] = []
    for doc in record.read_decisions(ctx.flow):
        ans = _d(doc.get("answer"))
        source = str(ans.get("source") or "")
        if source not in ("assumed", "principle", "fact", "driver", "epic", "reused"):
            continue
        who = "principle %s" % ans.get("principle_id") if source == "principle" else source
        if source == "epic":
            who = "your earlier answer in this epic, ruling %s" % ans.get("ruling_id")
        if source == "reused":
            who = "your earlier answer in this flow (%s)" % ans.get("ruling_id")
        card = _d(doc.get("card"))
        why = "(%s). Reason: %s" % (who, ans.get("reason") or "none given")
        if source == "driver" and ans.get("settled") == "low_stakes":
            # A low-stakes question settled without the human (#1117): shown with the basis the driver checked.
            why = "(settled without you (low stakes)) because: %s" % (
                "; ".join(str(b) for b in ans.get("basis") or []) or "none recorded")
        lines.append("  - [%s] %s -> %s %s" % (
            doc.get("question_id"), card.get("decision") or card.get("question") or "", ans.get("text")
            or ans.get("option_id") or "", why))
    if lines:
        lines.append("  To overrule one: choose \"send back with notes\" and name its id in the notes.")
    return lines


def _elapsed(ctx: Ctx) -> str:
    try:
        start = datetime.fromisoformat(str(ctx.flow.get("created")).replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        secs = int((datetime.now(timezone.utc) - start).total_seconds())
    except (TypeError, ValueError):
        return "unknown"
    return "%dh %02dm" % (secs // 3600, secs % 3600 // 60)


def _sweep_hold(ctx: Ctx) -> Optional[str]:
    """The red-sweep hold (mainsweep.merge_hold): the screen's one read outside the record. A fault shows nothing."""
    try:
        return mainsweep.current_hold(Path(ctx.repo_root), int(ctx.cfg.check_sweep_every))
    except Exception:
        return None


def _base_conflicts(ctx: Ctx) -> List[str]:
    """One line per base merge that had conflicts: the files, then how the resolver settled them."""
    lines = []
    for m in ctx.flow.data("base_conflicts").get("merges") or []:
        files = ", ".join(str(f) for f in m.get("files") or [])
        lines.append("  %s: %s" % (files or "(files not recorded)", m.get("summary") or "(no summary given)"))
    return lines


def screen(ctx: Ctx) -> str:
    """
    The merge gate text, rendered from the record. Missing records show as `(nothing recorded)`. Two reads sit
    outside the record: the red-sweep hold and the test guard (which also records its numbers as an event).
    """
    ship = ctx.flow.data("ship")
    out = ["MERGE GATE  #%s  %s" % (ctx.flow.get("issue"), ctx.flow.get("title")),
           "Pull request: %s" % (ship.get("url") or "(none recorded)")]
    repair = repair_record.view(ctx.flow, ctx.worktree, ctx.cfg) if ctx.flow.get("worktree") else None
    if repair is not None:
        out += [""] + repair_record.lines(repair)
    alerts = record.followup_alerts(ctx.flow.events())
    if alerts:
        out += _section("ALERTS: high/critical findings filed as follow-up issues",
                        [record.alert_line(ctx.flow.get("issue"), ctx.flow.name, ev) for ev in alerts])
    hold = _sweep_hold(ctx)
    if hold:
        fix_ticket = main_red.is_fix_ticket(ctx)
        branch_lines = ["  " + hold]
        if not fix_ticket:
            branch_lines.append("  Merges are held until a sweep is green, or use --while-red.")
            branch_lines.append("  --while-red skips only the hold on merges: the full check must still pass.")
        fix = main_red.frozen_line(ctx)
        if fix:
            branch_lines.append("  " + fix)
        if fix_ticket:
            branch_lines.append("  This ticket is marked as the fix, so it may merge.")
        out += _section("Default branch", branch_lines)
    waiting = signoff.open_items(ctx.flow)
    if waiting:  # #1290: nothing on this list is filed until the merge decision says what happens to it
        lines = ["  " + ln for ln in signoff.summary_lines(ctx.flow)]
        if signoff.unanswered(ctx.flow):
            lines.append("  Answer with the merge, for example: " + signoff.command_hint(
                ctx.flow, "merge %s --merge" % ctx.flow.get("issue")))
        out += _section("Issues waiting for your yes (%d)" % len(waiting), lines)
    out += _section("What changed", _plan_units(ctx) + _diff_stat(ctx))
    check = check_section(ctx.flow, repo=ctx.repo, has_tests_command=repoconfig.has_tests(ctx.cfg),
                          full_command=ctx.cfg.check_full)
    if check and check[0].strip().startswith(gate_checks.BANNER):  # the banner sits under the Pull request line
        out.append(check[0].strip())
        check = check[1:]
    out += _section("Check", check)
    conflicts = _base_conflicts(ctx)
    if conflicts:
        out += _section("Conflicts settled when the base branch was merged in", conflicts)
    out += _section("Tests added (inform only)", _tests_added(ctx))
    out += _section("Findings", _findings(ctx))
    if mustdo.items(ctx.flow):  # #1176: what this ticket must not ship without, one line per item
        out += _section("Must-do list", mustdo.lines(ctx.flow))
    unread = _north_star_unread(ctx)
    if unread:
        out += _section("North Star lenses Nick could not read", unread)
    out += _section("Deferred, with reasons", _deferred(ctx))
    out += _section("Measurements not run", _measurements(ctx))
    inferred = _scope_inferred(ctx)
    if inferred:
        out += _section("Scope inferred by the driver (%d)" % len(inferred), inferred)
    out += _section("Existing tests edited without asking you", _test_edits(ctx))
    widened = _widened(ctx)
    if widened:
        out += _section("Files added to a worker's list without asking you", widened)
    panel_rows, panel_lines = _panel_decided(ctx)
    if panel_lines:
        out += _section("Decided by the panel (%d)" % len(panel_rows), panel_lines)
    out += _section("Decisions made without you (assumed, by principle, or by a checked fact)", _decisions(ctx))
    out += ["", "Cost: %.2f USD    Elapsed: %s" % (ctx.flow.total_cost(), _elapsed(ctx)), "",
            "Choose one:  merge  |  send back with notes  |  stop"]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------------------------
# The merge line (shared with the merge queue and the direct route)
# ---------------------------------------------------------------------------------------------

def _who(info: Dict[str, Any]) -> str:
    """Who holds or is ahead on the merge line, from its ticket metadata."""
    if info.get("flow"):
        return "flow %s" % info["flow"]
    if info.get("pr"):
        return "PR #%s via %s" % (info["pr"], info.get("kind") or "unknown")
    return "unknown"


def _record_line_wait(ctx: Ctx, secs: float, got: bool) -> None:
    """How long the merge stage waited for the merge line, and whether it got it. Never fails the merge."""
    try:
        ctx.flow.event('merge_line_wait', secs=round(float(secs), 1), got=got)
    except Exception:
        pass


@contextlib.contextmanager
def _line(ctx: Ctx) -> Iterator[Tuple[Path, merge_line.Turn]]:
    """Hold the shared merge line for this repo for the whole merge stage. Waits are bounded by LOCK_WAIT_SECS."""
    try:
        state_dir = merge_line.state_dir_for(ctx.repo_root)
    except RuntimeError as exc:
        raise FlowStop("merge", "the repo root %s is not a git repository, so the merge line cannot be taken"
                       % ctx.repo_root) from exc
    pr = int(ctx.flow.get("pr") or ctx.flow.data("ship").get("pr") or 0)
    branch = str(ctx.flow.get("branch"))
    waited = 0.0
    journaled = False
    start = time.monotonic()

    def sleep(secs: float) -> None:
        nonlocal waited
        _sleep(secs)
        waited += secs

    def clock() -> float:
        # The deadline is the larger of the summed poll sleeps (so tests can patch _sleep to a no-op and
        # still reach it) and the real elapsed time (which also counts scans and alloc.lock waits).
        return max(waited, time.monotonic() - start)

    def on_wait(ahead: Dict[str, Any], _waited: float) -> None:
        nonlocal journaled
        if journaled:
            return
        journaled = True
        record.journal(ctx.flow, "Waiting for the merge line held by %s (pid %s)."
                       % (_who(ahead), ahead.get("pid") or "unknown"))

    def on_reap(data: Dict[str, Any]) -> None:
        if data.get("pid"):
            record.journal(ctx.flow, "Took over the merge line from a dead process (pid %s, flow %s)."
                           % (data.get("pid"), data.get("flow")))

    with contextlib.ExitStack() as stack:
        try:
            turn = stack.enter_context(merge_line.hold(
                state_dir, pr=pr, branch=branch, worktree=str(ctx.worktree), kind="flow3",
                flow=ctx.flow.name, max_wait_secs=LOCK_WAIT_SECS, poll_secs=LOCK_POLL_SECS,
                sleep=sleep, clock=clock, on_wait=on_wait, on_reap=on_reap))
            _record_line_wait(ctx, clock(), True)
        except merge_line.LineTimeout as exc:
            _record_line_wait(ctx, max(float(exc.waited_secs or 0), clock()), False)
            raise FlowStop("merge-contended",
                           "another merge held the merge line for %d s (%s)" % (int(exc.waited_secs), _who(exc.ahead)),
                           evidence=str(state_dir / "tickets"),
                           tried=["waited %d s for the merge line" % int(exc.waited_secs)]) from exc
        except merge_line.LineReentry as exc:
            raise FlowStop("merge",
                           "the merge line is already held by this process (CLAUDE_MERGE_LINE_HELD is set); "
                           "if no merge is running, unset it or run from a fresh shell",
                           evidence=str(state_dir),
                           tried=["entered the merge line on %s while this process already held it" % state_dir]
                           ) from exc
        except merge_line.DuplicateTicket as exc:
            raise FlowStop("merge-contended",
                           "PR #%d is already in the merge line (another merge of it is running)" % pr,
                           evidence=str(state_dir / "tickets"),
                           tried=["refused a second ticket for PR #%d" % pr]) from exc
        yield state_dir, turn


# ---------------------------------------------------------------------------------------------
# The merge
# ---------------------------------------------------------------------------------------------

def _run_command(ctx: Ctx, command: str, cwd: Path, mode: str, env: Optional[Dict[str, str]] = None) -> Any:
    out = record.check_output_path(ctx.flow, mode, "")

    def on_wait_callback(position: int, limit: int) -> None:
        ctx.flow.event("check-wait", mode=mode, position=position, limit=limit)

    run = checks.run(command, cwd, mode, ctx.cfg.check_timeout_secs, out, env=env, on_wait=on_wait_callback,
                     agents_dir=ctx.flow.path / "agents", flow=ctx.flow)
    ctx.flow.event("check", mode=mode, ok=run.ok, exit_code=run.exit_code, timed_out=run.timed_out,
                   tree=run.tree, output=run.output_path, command=command, **checks.timing_fields(run))
    return run


def _expand(command: str, values: Dict[str, str]) -> str:
    for key, value in values.items():
        command = command.replace("{%s}" % key, value)
    return command


def _base_moved(ctx: Ctx) -> bool:
    gitops.fetch(ctx.worktree)
    return gitops.is_behind(ctx.worktree, "origin/" + ctx.cfg.base)


def _merge_once(ctx: Ctx, pr: int, branch: str, head: str, title: str) -> bool:
    """Hand the PR to the provider or the repo's command. False when base moved (go round again)."""
    if ctx.cfg.merge_method == "command":
        values = {"pr": str(pr), "branch": branch, "base": ctx.cfg.base, "head": head}
        env = {"FLOW3_PR": values["pr"], "FLOW3_BRANCH": branch, "FLOW3_BASE": ctx.cfg.base,
               "FLOW3_HEAD": head}
        command = _expand(ctx.cfg.merge_command or "", values)
        run = _run_command(ctx, command, ctx.worktree, "merge", env=env)
        if not run.ok:
            raise FlowStop("merge", "the repo's merge command failed (exit %d): %s" % (run.exit_code, command),
                           evidence=run.output_path, tried=["ran the merge command in the merge line"])
        return True
    try:
        ctx.provider.merge_pr(pr, head, title)
    except BaseMoved as exc:
        ctx.flow.event("merge_base_moved", reason=str(exc)[:300])
        return False
    except ProviderError as exc:
        raise FlowStop("merge", "the provider refused the merge: %s" % exc,
                       tried=["asked the provider to squash-merge PR #%d pinned to %s" % (pr, head[:12])])
    return True


def _confirm_merged(ctx: Ctx, pr: int) -> None:
    said = "nothing"
    for attempt in range(CONFIRM_TRIES):
        try:
            said = ctx.provider.pr_state(pr)
        except ProviderError as exc:
            said = "an error: %s" % exc
        else:
            if said == "merged":
                return
        if attempt < CONFIRM_TRIES - 1:
            _sleep(CONFIRM_POLL_SECS)
    raise FlowStop("merge", "the provider does not report PR #%d as merged; it said %s" % (pr, said),
                   tried=["asked the provider %d times" % CONFIRM_TRIES])


def _already_merged(ctx: Ctx, pr: int) -> bool:
    try:
        return ctx.provider.pr_state(pr) == "merged"
    except ProviderError:
        return False


def _head_moved(ctx: Ctx) -> Optional[str]:
    """The worktree HEAD when it is no longer the commit the human approved, else None."""
    expect = str(ctx.flow.data("merge_expect").get("head") or "")
    if not expect:
        return None
    head = gitops.head_sha(ctx.worktree)
    return None if head.startswith(expect) else head


def _approve_head(ctx: Ctx) -> None:
    """After the driver itself moved HEAD (base merged in), the approval follows it."""
    if ctx.flow.data("merge_expect").get("head"):
        ctx.flow.set_data("merge_expect", {"head": gitops.head_sha(ctx.worktree)})


class _StepsOpen(Exception):
    """Raised inside the merge line when a before-merge human step is open. run turns it into a stage result."""


class _RepairNeeded(Exception):
    """Raised inside the merge line when the full check is red at merge. run turns it into the repair stage."""

    def __init__(self, run: Any, tried: List[str]) -> None:
        super().__init__("the full check failed before merge")
        self.run = run
        self.tried = tried


def _frozen_stop(ctx: Ctx) -> None:
    """Stop the merge with the base-red stop while main is red and this flow may not merge. Nothing is merged."""
    text = main_red.merge_block(ctx)
    if text:
        raise FlowStop("base-red", "%s Nothing was merged; a resume tries the merge again once main is green."
                       % text, tried=["refused the merge while main is red"])


def _steps_gate(ctx: Ctx, *, final: bool = True) -> None:
    """
    Read the issue again, sync its checklist, and park on the before-merge gate. Raises _StepsOpen when any step is
    open. A failed issue read stops the merge as a resumable environment stop; a corrupt record stops it too, but
    waits for a person to fix the record (a resume would repeat it).

    With final=False the gate is only read: it parks when something blocks, and never records the gate as passed,
    so a step added during the long check stays answerable. The call just before the merge (final=True) records it.
    """
    fetched_at = time.time()  # before the read, as the CLI does: the stale-read guard compares against it
    try:
        issue = ctx.provider.get_issue(ctx.issue)
    except Exception as exc:
        raise FlowStop("environment", "could not check the checklist: issue #%d could not be read (%s); nothing was "
                       "merged" % (ctx.issue, exc), tried=["read issue #%d from the provider" % ctx.issue],
                       resumable=True)
    common.guard(human_steps.sync, ctx.flow, issue, fetched_at=fetched_at)
    if not final:
        book = common.guard(human_steps.load, ctx.flow)
        if not human_steps.blocking(book.steps, "before_merge", steps_only=book.steps_only) and book.proposal is None:
            return
    blocks = common.guard(human_steps.enter_gate, ctx.flow, "before_merge")
    if blocks:
        record.journal(ctx.flow, "Merge is off: %d step(s) left for you: %s." % (
            len(blocks), "; ".join(s.text for s in blocks)))
        raise _StepsOpen()


def _clear_merge_passed(ctx: Ctx) -> None:
    """A merge attempt that did not end in a merge re-opens the before-merge gate, so a step can be reopened, and
    the flow no longer waits on that gate's steps."""
    def apply(doc: Dict[str, Any]) -> None:
        data = doc.get("data")
        rec = data.get(human_steps.KEY) if isinstance(data, dict) else None
        if isinstance(rec, dict) and "before_merge" in (rec.get("passed") or []):
            rec["passed"] = [g for g in rec["passed"] if g != "before_merge"]
    ctx.flow.update(apply)
    human_steps.leave_gate(ctx.flow, "before_merge")


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _known_uncollected(ctx: Ctx) -> List[str]:
    """Test files the flow knows the runner does not collect: the ship's list, and the ticket tests' collection record."""
    names = [str(f) for f in _as_list(_d(ctx.flow.data("gate_checks")).get("uncollected"))]
    collection = _d(_d(ctx.flow.data("ticket_tests")).get("collection"))
    for row in _as_list(collection.get("uncollected")):
        path = row.get("path") if isinstance(row, dict) else row
        if path:
            names.append(str(path))
    return sorted(set(names))


def _names_a_test(ctx: Ctx, work: Any, path: str) -> bool:
    """A candidate the suite's output should name: it still exists, it is not a helper, and it holds tests."""
    return ((ctx.worktree / path).is_file() and not testpaths.is_support_path(path)
            and not work._holds_no_tests(ctx, path))


def _scan_suite(ctx: Ctx, full: Any) -> Optional[suite_scan.Scan]:
    """
    Whether the green full run's output names the ticket's test files (suite_scan). None when there are no candidates
    or the scan itself fails (journaled). It never stops the merge.
    """
    try:
        from scripts.flow3.steps import work  # lazy: the work step is not needed to merge
        files = [f for f in work.collection_candidates(ctx) if _names_a_test(ctx, work, f)]
        if not files:
            return None
        tests = _d(_d(_d(ctx.flow.data("gate_checks")).get("checks")).get("tests"))
        return suite_scan.scan_run(files, full, ctx.flow.events(), uncollected=_known_uncollected(ctx),
                                   skipped=[str(f) for f in _as_list(tests.get("skipped_files"))])
    except Exception as exc:  # noqa: BLE001 - the scan informs; it must never stop the merge
        record.journal(ctx.flow, "The full suite's output could not be checked for the ticket's test files: %s."
                       % type(exc).__name__)
        return None


def _saved_scan(flow: Any, head: str) -> Optional[suite_scan.Scan]:
    """The scan saved by the merge step, only when it was taken on the head that merged (else None)."""
    saved = _d(flow.data("suite_scan"))
    if not saved or not head or str(saved.get("head") or "") != head:
        return None
    state = str(saved.get("state") or "")
    if state not in ("seen", "missing", "skipped", "assumed", "unchecked"):
        return None
    return suite_scan.Scan(state, [str(f) for f in saved.get("files") or []],
                           [str(f) for f in saved.get("missing") or []], str(saved.get("why") or ""),
                           skipped=[str(f) for f in saved.get("skipped") or []])


def _merge_locked(ctx: Ctx) -> Optional[Dict[str, Any]]:
    """Merge the PR. None means nothing was merged because the branch left the approved head."""
    _clear_merge_passed(ctx)  # a merge run that was killed may have left the gate marked passed
    _steps_gate(ctx, final=False)  # read-only: the gate is recorded passed only just before the merge
    wt = ctx.worktree
    branch = str(ctx.flow.get("branch"))
    ship = ctx.flow.data("ship")
    pr = int(ctx.flow.get("pr") or ship.get("pr") or 0)
    if not pr:
        raise FlowStop("merge", "no pull request is recorded for this flow; ship first")
    title = str(ship.get("title") or ctx.flow.get("title") or "Issue #%d" % ctx.issue)
    attempts = 0
    for attempts in range(1, config.MAX_MERGE_ATTEMPTS + 1):
        if attempts > 1:
            _clear_merge_passed(ctx)  # the last attempt's pass does not cover this attempt's check
        _frozen_stop(ctx)
        if _head_moved(ctx):  # before sync_base, which moves HEAD itself
            return None
        if heal.sync_base(ctx):
            _approve_head(ctx)
            record.journal(ctx.flow, "Merge attempt %d: base had moved and was merged into the branch." % attempts)
        tried: List[str] = []
        full = heal.check(ctx, "full", raise_on_fail=False, priority=check_queue.PRIORITY_GATE, tried=tried)
        if not full.ok:
            raise _RepairNeeded(full, tried)
        suite = _scan_suite(ctx, full)  # the green run's output, for the ticket's test files; never stops the merge
        for command in ctx.cfg.pre_merge:
            clean = heal._was_clean(wt)
            run = _run_command(ctx, command, wt, "pre_merge")
            if clean:  # what the command left changed is the driver's, not a person's: revert it, keeping a copy
                heal._settle_driver_changes(ctx, "pre_merge", keep=False)
            if not run.ok:
                raise FlowStop("check", "the pre-merge command failed (exit %d): %s" % (run.exit_code, command),
                               evidence=run.output_path, tried=[check_attempts.RAN_ON_MERGE_TREE],
                               failing_tests=heal.failing_tests(run))
        if _head_moved(ctx):  # a commit made while the check ran is not approved either
            return None
        # The commit the full check and the pre-merge commands judged is the one pushed and merged. Recorded in the
        # merge run, so the engine records it as the merge head only if the branch still sits on it at the end.
        head = gitops.head_sha(wt)
        ctx.flow.set_data("suite_scan", {**suite.data(), "head": head} if suite is not None else {})
        ctx.flow.set_data("merge_run", {**(ctx.flow.data("merge_run") or {}), "judged": head})
        ticket_metrics.record_changed_lines(ctx.flow, wt, 'origin/%s' % ctx.cfg.base, head, 'merge')
        gitops.push(wt, branch)
        if _base_moved(ctx):  # moved during the check
            record.journal(ctx.flow, "Merge attempt %d: base moved during the check; going round again." % attempts)
            continue
        _frozen_stop(ctx)  # main may have turned red during the check
        _steps_gate(ctx)  # a step added or ticked since the start of this attempt still holds the merge
        _frozen_stop(ctx)
        if _merge_once(ctx, pr, branch, head, title):
            return {"attempts": attempts, "head": head, "suite_scan": suite}
        record.journal(ctx.flow, "Merge attempt %d: the provider reported base moved; going round again." % attempts)
    raise FlowStop("merge-contended", "base moved during the check %d times" % config.MAX_MERGE_ATTEMPTS,
                   evidence=str(ctx.flow.path / "events.jsonl"),
                   tried=["merged base in and re-ran the full check %d times" % attempts])


def _judged_head(flow: Any) -> str:
    """The commit the merge gate last judged: the merge head recorded after this ship, else the ship head."""
    return record.merge_reference(flow)


def _branch_exists(ctx: Ctx, branch: str) -> bool:
    return bool(branch) and bool(gitops.git(["rev-parse", "-q", "--verify", "refs/heads/%s" % branch], ctx.repo_root,
                                            check=False))


def _unjudged(ctx: Ctx, judged: str, branch: str = "") -> List[str]:
    """The commits the worktree holds past the commit the merge gate judged. Removing the worktree and deleting the
    branch would lose them. When the worktree is already gone, the branch is what is left to lose, so its commits
    are listed from the main checkout (#915). An unreadable history counts as unjudged, so nothing is removed
    unseen."""
    if not judged:
        return []
    try:
        if Path(ctx.worktree).is_dir():
            out = gitops.git(["log", "--oneline", "%s..HEAD" % judged], ctx.worktree)
        elif _branch_exists(ctx, branch):
            out = gitops.git(["log", "--oneline", "%s..refs/heads/%s" % (judged, branch)], ctx.repo_root)
        else:
            return []  # neither the worktree nor the branch is left: nothing to lose
        return [line for line in out.splitlines() if line]
    except (gitops.GitError, OSError) as exc:
        return ["could not list the commits past %s: %s" % (judged[:12], exc)]


def _post_merge(ctx: Ctx, wt: Path, branch: str, judged_head: str) -> List[str]:
    warnings: List[str] = []

    def add(what: str, fn: Any) -> None:
        warning = heal.after_merge(ctx, what, fn)
        if warning:
            warnings.append(warning)

    for command in ctx.cfg.post_merge:
        def hook(command: str = command) -> None:
            run = _run_command(ctx, command, ctx.repo_root, "post_merge")
            if not run.ok:
                raise RuntimeError("exit %d (output: %s)" % (run.exit_code, run.output_path))
        add("post-merge command `%s`" % command, hook)
    # Recompute unjudged commits just before removal, as they may have changed during post-merge commands.
    unjudged = _unjudged(ctx, judged_head, branch)
    if unjudged:
        # Kept, not removed: the commits are in the branch and the worktree, and nothing has judged them.
        kept = ("the worktree %s and the branch %s: they hold" % (wt, branch) if Path(wt).is_dir()
                else "the branch %s (the worktree %s is already gone): it holds" % (branch, wt))
        warnings.append("kept %s commits the merge gate never judged (%s); move them to a new branch, or remove "
                        "them by hand" % (kept, "; ".join(unjudged[:5])))
        return warnings
    if Path(wt).is_dir():
        try:
            dirty = not heal._is_clean(Path(wt))
        except (gitops.GitError, OSError):
            dirty = True  # an unreadable tree is kept, not removed unseen
        if dirty:
            warnings.append("kept the worktree %s and the branch %s: they hold uncommitted edits the merge gate never "
                            "judged; commit or remove them by hand" % (wt, branch))
            return warnings
    add("removing the worktree", lambda: gitops.remove_worktree(ctx.repo_root, wt))
    if _branch_exists(ctx, branch):
        add("deleting the local branch", lambda: gitops.git(["branch", "-D", branch], ctx.repo_root))
    return warnings


def _start_repair(ctx: Ctx, exc: _RepairNeeded) -> StageResult:
    """The full check was red at merge: the merge is not made, the line is already free, and the repair stage runs."""
    _clear_merge_passed(ctx)  # the before-merge steps are asked again after a repair
    md = dict(ctx.flow.data("merge_run") or {})
    md.pop("judged", None)  # nothing was judged for this merge, so the repaired head is not judged either
    ctx.flow.set_data("merge_run", md)
    approved = str(ctx.flow.data("merge_expect").get("head") or "") or gitops.head_sha(ctx.worktree)
    what = "the full check (`%s`) failed before the merge (exit %d)" % (ctx.cfg.check_full, exc.run.exit_code)
    repair_record.start(ctx.flow, approved, what, list(exc.tried), str(exc.run.output_path or ""))
    record.journal(ctx.flow, "Not merged: the full check failed at merge; a repair runs, then the merge gate asks again.")
    return StageResult("done", {"repair": True})


def run(ctx: Ctx) -> StageResult:
    """The merge stage: runs only after the human chose merge."""
    try:
        return _run_in_line(ctx)
    except _RepairNeeded as exc:
        # Raised out of the merge line, so the line is free before the repair stage starts.
        return _start_repair(ctx, exc)


def _run_in_line(ctx: Ctx) -> StageResult:
    with _line(ctx) as (state_dir, _turn):
        wt = ctx.worktree
        branch = str(ctx.flow.get("branch"))
        pr = int(ctx.flow.get("pr") or ctx.flow.data("ship").get("pr") or 0)
        resumed = bool(pr and _already_merged(ctx, pr))
        if resumed:
            # a resumed merge stage: never hand an already merged PR to the merge command again
            record.journal(ctx.flow, "PR #%d was already merged; the merge was not run again." % pr)
            # The head the gate last judged, not the head now: a hand commit since then must not pass as judged.
            won: Dict[str, Any] = {"attempts": 0, "head": _judged_head(ctx.flow) or gitops.head_sha(wt)}
            suite = _saved_scan(ctx.flow, str(won["head"]))  # only when it was taken on the head that merged
        else:
            try:
                result = _merge_locked(ctx)
            except _StepsOpen:
                _clear_merge_passed(ctx)
                return StageResult("done", {"human_steps": True})
            except Exception:
                _clear_merge_passed(ctx)
                raise
            if result is None:
                _clear_merge_passed(ctx)
                record.journal(ctx.flow, "Not merged: the branch is at %s, not the approved commit. Shipping it "
                                         "again, then asking again." % gitops.head_sha(wt)[:12])
                return StageResult("done", {"reship": True})
            won = result
            suite = won.get("suite_scan")
            _confirm_merged(ctx, pr)
        merged_sha = ""
        try:
            gitops.fetch(wt)
            merged_sha = gitops.git(["rev-parse", "origin/" + ctx.cfg.base], wt)
        except (gitops.GitError, OSError):
            pass
        if not resumed:
            # Record the new main sha as base-verified: this flow's full check passed on the tip that merged;
            # see ADR-0021, 2026-12-03 amendment.
            if merged_sha:
                try:
                    merge_line.record_base_verified(state_dir, merged_sha, {
                        "flow": ctx.flow.name, "pr": pr, "head": won["head"], "method": ctx.cfg.merge_method})
                    record.journal(ctx.flow, "Marked base %s verified." % merged_sha[:12])
                except (OSError, ValueError) as exc:
                    record.journal(ctx.flow, "Main was not marked verified: %s." % exc)
            else:
                record.journal(ctx.flow, "Main was not marked verified: the new base sha is unknown.")
        try:
            from scripts.flow3.steps import plan_split_step  # lazy: the split step is not needed to merge
            if plan_split_step.purge_results(ctx.repo, ctx.issue):
                record.journal(ctx.flow, "The parent's pasted results kept for this ticket were deleted after the merge.")
        except Exception:  # noqa: BLE001 - housekeeping never fails a merge
            pass
        mainsweep.start_if_due(ctx)  # the regression sweep every check.sweep_every merges; never raises (#792)
        warnings = _post_merge(ctx, wt, branch, str(won["head"]))
        scan_did: List[str] = []
        if suite is not None:
            if suite.state in ("missing", "skipped"):  # a warning; the merge was not stopped by it
                warnings.append(suite.line())
            elif suite.state in ("assumed", "unchecked"):  # not a warning; with what it rests on and the hint
                scan_did = ["- " + suite.line(), "  " + suite.tooltip(), "  " + suite.hint()]
            else:
                scan_did = ["- " + suite.line()]
        ctx.flow.set_data("merge", {"attempts": won["attempts"], "merged": True, "merged_sha": merged_sha,
                                    "warnings": warnings, "suite_scan": suite.data() if suite is not None else None})
        record.write_step_record(ctx.flow, "merge", [
            ("Given", "PR #%d from `%s` into `%s`, merge method `%s`." % (
                pr, branch, ctx.cfg.base, ctx.cfg.merge_method)),
            ("Did", "\n".join([
                "- Took the merge line (shared with the merge queue); attempts: %d." % won["attempts"],
                "- Full check on the exact tree, pre-merge commands: %d." % len(ctx.cfg.pre_merge),
                "- Merged head `%s`; the provider reports the PR merged." % won["head"][:12],
                "- Base is now at `%s`." % (merged_sha[:12] or "unknown"),
            ] + scan_did + ["- Warning: " + w for w in warnings])),
        ] + record.human_steps_sections(ctx.flow))
        record.journal(ctx.flow, "Merged PR #%d after %d attempt(s)%s." % (
            pr, won["attempts"], " with %d warning(s)" % len(warnings) if warnings else ""))
        return StageResult("done", {"warnings": warnings})
