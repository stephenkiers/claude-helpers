"""
The review stage (PLAN.md 7.5): sweep every review lens with cheap scouts, promote the lenses that found
something to full blind reviewers, verify every finding, triage into four buckets, ask the human only
what needs a human, and run the read-only measurements the driver can run safely.

A round's progress is saved in state.json `data.review` after each phase, so re-entry (after a park,
a stop or a crash) never redoes a finished phase:

    data.review = {"rounds": [<finished round>...], "phase": <last saved phase>, "current": {...} or absent}

`current` is the round in progress: {"round", "from", "to", then, as phases finish, "sweep", "findings",
"verified", "triage", "answers_in" (answers taken), "measurements"}. When cards were asked, `current` also holds
"groups" (card id -> the finding ids its answer covers; a missing map means one card per finding),
"cards_before_merge" and "cards_after_merge" (counts of cards), and "split" (merged card ids the human split).
"""

import json
import re
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple, TypedDict, cast

from scripts.flow3 import (config, gitops, heal, light_path, north_star, plan_interfaces, principles, prompts,
                           questions, record, schemas, voice)
from scripts.flow3.context import Ctx
from scripts.flow3.state import FlowDir
from scripts.flow3.steps import common, review_dedupe, review_merge, review_route
from scripts.flow3.retry import MAX_RESUMABLE_ATTEMPTS, counts_as_attempt
from scripts.flow3.types import (ABSENT_CALL, ABSENT_NO_OUTPUT, ABSENT_NO_POSITIONS, ABSENT_PROMPT, ABSENT_ROSTER,
                                 ABSENT_SKIPS, ABSENT_WITHDRAWN, AbsentCode, Answer, CallSpec, FlowStop, StageResult,
                                 absent_code)

STAGE = "review"
READ_TOOLS = ("Read", "Grep", "Glob")
DIFF_CAP = 60000
MAX_PARALLEL = 6
SWEEP_GROUPS = 6
VERIFY_BATCH_LIMIT = 12
# Full reviewers every first round gets, whatever the scouts found. These are the reviewers the older
# review always ran (Code Rot Cody, the Consistency Checker, North Star Nick) plus Security Sage.
ALWAYS_PROMOTED = ("Code Rot Cody", "Consistency Checker", "Security Sage", "North Star Nick")
# A small follow-up diff (a fix round) is read by these only; the fix verifier has ruled on each fix.
FOLLOW_UP_ALWAYS = ("Security Sage", "North Star Nick")
# Contrarian Carl is not a lens in the sweep: he runs after the others, every round, with their findings.
CARL = "Contrarian Carl"
# How Carl is listed in a round's `promoted`: written by `run` and stripped by `_stance_seats`.
CARL_AFTER_SUFFIX = " (after the others)"
# Mechanical roles that are promoted but hold no judgment on a decision, so they get no stance call.
NO_STANCE_SEATS = ("Code Rot Cody", "Consistency Checker")
NICK = "North Star Nick"
# Deferred findings put to the human as cards in one round, worst first. The rest stay deferred and say so.
MAX_DEFER_CARDS = 8
_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
# A diff of at most this many changed lines is small: its panel is capped (see `panel`).
SMALL_DIFF_LINES = 60
# Full reviewers a small first-round diff gets beyond the always-on ones.
SMALL_PANEL = 3
BUCKETS = ("needs_you", "doing_it", "needs_measurement", "deferred")
MEASURE_TIMEOUT_SECS = 120
MEASURE_OUTPUT_CHARS = 4000
# A stance call's retry policy (MAX_RESUMABLE_ATTEMPTS, and stops about the run that never count) is shared with
# plan's rounds: scripts/flow3/retry.py.

Doc = Dict[str, Any]


class ReviewRebuttalState(TypedDict):
    """cur['rebuttal']: the review rebuttal round on the split needs_you questions (kept apart from cur['stances'])."""
    split: List[str]  # question ids the stance pass split
    unanimous: List[str]  # question ids with live views that are not split
    fp: Dict[str, str]  # split id -> stance_fingerprint when the round started
    asked: Dict[str, List[str]]  # seat -> the split ids it holds a live view on
    sent: List[str]  # seats whose call was submitted (charged once)
    answers: Dict[str, Doc]  # seat -> its raw reply (positions are checked when the views are built)
    failed: Dict[str, AbsentCode]  # seat -> why it did not answer (or was skipped)
    attempts: Dict[str, int]  # seat -> counted resumable stops
    turns: int
    cost: float
    done: bool
    summary: str  # the round summary line, once done (also shown in the review report)


# ---------------------------------------------------------------------------------------------
# Lenses
# ---------------------------------------------------------------------------------------------

def lens_groups(entries: List[Doc], groups: int = SWEEP_GROUPS) -> List[List[Doc]]:
    """
    Split lens entries into about `groups` groups of near-equal size, keeping their order. Every entry
    is in exactly one group; there are never more groups than entries, and never an empty group.
    """
    if not entries:
        return []
    count = max(1, min(groups, len(entries)))
    base, extra = divmod(len(entries), count)
    out: List[List[Doc]] = []
    start = 0
    for i in range(count):
        size = base + (1 if i < extra else 0)
        out.append(list(entries[start:start + size]))
        start += size
    return out


def changed_lines(diff: str) -> int:
    """Added plus removed lines in a unified diff (file headers are not counted)."""
    return len([ln for ln in diff.splitlines()
                if (ln.startswith("+") and not ln.startswith("+++")) or (ln.startswith("-") and not ln.startswith("---"))])


def panel(lenses: List[Doc], sweep: Dict[str, List[Doc]], small: bool,
          always: Tuple[str, ...] = ALWAYS_PROMOTED) -> List[str]:
    """
    The lenses that get a full reviewer, in lens order. The always-on lenses are always in. A diff that
    is not small adds every lens whose scout found a candidate. A small diff adds only the SMALL_PANEL
    lenses with the most candidates (ties keep lens order); `_direct` turns the other lenses' candidates
    into findings, so nothing a scout raised is dropped.
    """
    names = [str(e["name"]) for e in lenses]
    with_cands = [n for n in names if sweep.get(n) and n not in always]
    if small:
        ranked = sorted(with_cands, key=lambda n: -len(sweep[n]))  # stable: ties keep lens order
        with_cands = ranked[:SMALL_PANEL]
    return [n for n in names if n in always or n in with_cands]


def _lens_text(entry: Doc) -> str:
    return "- %s: %s" % (entry.get("name"), str(entry.get("useWhen") or "general review").strip())


# ---------------------------------------------------------------------------------------------
# Read-only measurement commands
# ---------------------------------------------------------------------------------------------

_FORBIDDEN_CHARS = (";", "&", "|", ">", "<", "`", "$(", "\n", "\r", "\0")
_GIT_READ = ("diff", "log", "show", "status", "grep", "ls-files", "rev-parse", "blame")
_PLAIN_READ = ("grep", "ls", "cat", "wc", "head", "tail")
_BAD_FIND = ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls")


def _escapes_worktree(arg: str) -> bool:
    return arg.startswith("/") or arg.startswith("~") or ".." in arg.replace("\\", "/").split("/")


def is_read_only_command(cmd: str) -> bool:
    """
    Conservative check that a command only reads and stays inside the worktree. True only when it has
    no shell metacharacter (; & | > < backtick $( newline), parses with shlex, starts with an allowlisted
    program (git with diff/log/show/status/grep/ls-files/rev-parse/blame, grep, rg, ls, cat, wc, head,
    tail, find), and carries no argument that writes (--output, find -delete/-exec, ...), runs another
    program (--pre, --ext-diff), or reaches outside the worktree (absolute path, ~, ..). Test runners
    (pytest) are not allowed: tests can write. Never raises.
    """
    if not isinstance(cmd, str) or not cmd.strip():
        return False
    if any(ch in cmd for ch in _FORBIDDEN_CHARS):
        return False
    try:
        words = shlex.split(cmd)
    except ValueError:
        return False
    if not words:
        return False
    prog, args = words[0], words[1:]
    if prog == "git":
        if not args or args[0] not in _GIT_READ:
            return False
        if any(a.startswith(("--output", "--ext-diff", "--textconv", "--open-files-in-pager", "--exec-path"))
               or (args[0] == "grep" and a.startswith("-O")) for a in args):
            return False
    elif prog == "find":
        if any(a in _BAD_FIND or a.startswith("-fprint") for a in args):
            return False
    elif prog == "rg":
        if any(a == "-z" or a.startswith(("--pre", "--search-zip")) for a in args):
            return False
    elif prog == "tail":
        if any(a.startswith("--follow") or (a.startswith("-") and not a.startswith("--") and "f" in a.lower())
               for a in args):
            return False
    elif prog not in _PLAIN_READ:
        return False
    return not any(_escapes_worktree(a) for a in args)


def _run_measurement(ctx: Ctx, item: Doc) -> Doc:
    fid = str(item.get("finding_id") or "")
    cmd = str(item.get("command") or "")
    if not (item.get("read_only") is True and is_read_only_command(cmd)):
        return {"finding_id": fid, "command": cmd, "exit_code": None, "output": "", "ran": False,
                "confirms_if": str(item.get("confirms_if") or "")}
    try:
        proc = subprocess.run(shlex.split(cmd), cwd=str(ctx.worktree), timeout=MEASURE_TIMEOUT_SECS,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        code: Optional[int] = proc.returncode
        out = proc.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired as exc:
        code, out = None, "timed out after %d s\n%s" % (MEASURE_TIMEOUT_SECS, (exc.stdout or b"").decode("utf-8", "replace"))
    except OSError as exc:
        code, out = None, "could not run: %s" % exc
    if len(out) > MEASURE_OUTPUT_CHARS:
        out = out[:MEASURE_OUTPUT_CHARS] + "\n[output cut at %d characters]" % MEASURE_OUTPUT_CHARS
    return {"finding_id": fid, "command": cmd, "exit_code": code, "output": out, "ran": True,
            "confirms_if": str(item.get("confirms_if") or "")}


# ---------------------------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------------------------

def _save(flow: FlowDir, current: Optional[Doc], phase: str) -> None:
    data = dict(flow.data(STAGE))
    data.setdefault("rounds", [])
    if current is None:
        data.pop("current", None)
    else:
        data["current"] = current
    data["phase"] = phase
    flow.set_data(STAGE, data)


def human_fix_ids(rnd: Doc) -> List[str]:
    """Findings of a review round the human answered `fix`."""
    answers = rnd.get("answers") or {}
    return [str(k) for k, a in answers.items()
            if isinstance(a, dict) and a.get("source") == "human" and a.get("option_id") == "fix"]


def _unhandled_sendback(flow: FlowDir) -> bool:
    sb = flow.data("sendback")
    return bool(sb) and bool(str(sb.get("notes") or "").strip()) and not sb.get("handled")


def _file_blocks(diff: str) -> List[Tuple[str, str]]:
    """The diff split per file: (path, the file's block). Text before the first header is its own block."""
    out: List[Tuple[str, str]] = []
    for block in re.split(r"(?m)^(?=diff --git )", diff):
        if block:
            m = re.match(r"diff --git a/\S+ b/(\S+)", block)
            out.append((m.group(1) if m else "", block))
    return out


def _cut_diff(diff: str) -> Tuple[str, List[str]]:
    """
    (the diff text for a prompt, the files not shown in it). Whole files are kept in git's order while
    they fit under DIFF_CAP; a file that does not fit is left out and named, so no file is cut in half
    without saying so (#938). If not even the first file fits, its start is shown and it is named.
    """
    if len(diff) <= DIFF_CAP:
        return diff, []
    kept: List[str] = []
    left_out: List[str] = []
    size = 0
    for path, block in _file_blocks(diff):
        if size + len(block) <= DIFF_CAP:
            kept.append(block)
            size += len(block)
        else:
            left_out.append(path or "(diff header)")
    if not kept:
        return diff[:DIFF_CAP], left_out
    return "".join(kept), left_out


def _cap_diff(diff: str) -> Tuple[str, str]:
    """(diff text for a prompt, a note about the cut or "")."""
    text, left_out = _cut_diff(diff)
    if not left_out:
        return text, ""
    return text, ("NOTE: the diff is long (%d characters), so it holds only the files that fit in %d. These "
                  "changed files are not shown in it; read their changes (Read, Grep, Glob) before you rule "
                  "on them:\n%s" % (len(diff), DIFF_CAP, "\n".join("- " + f for f in left_out)))


def _call_all(ctx: Ctx, specs: List[CallSpec]) -> List[Doc]:
    """Run read-only calls in parallel; the outputs, in the order of the specs. A failed call raises."""
    if not specs:
        return []
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
        results = list(pool.map(lambda s: heal.call(ctx, s), specs))
    return [r.output or {} for r in results]


def _spec(ctx: Ctx, role: str, prompt: str, schema: Doc, label: str) -> CallSpec:
    return CallSpec(role=role, prompt=prompt, schema=schema, cwd=ctx.worktree, tools=READ_TOOLS,
                    allowed_tools=READ_TOOLS, label=label)


# ---------------------------------------------------------------------------------------------
# Phases
# ---------------------------------------------------------------------------------------------

def _sweep(ctx: Ctx, lenses: List[Doc], diff: str, files: List[str]) -> Dict[str, List[Doc]]:
    """One scout call per lens group. Returns candidates per lens name (a key for every lens)."""
    text, note = _cap_diff(diff)
    groups = lens_groups(lenses)
    specs = [
        _spec(ctx, "review_scout",
              prompts.render("review_scout", lenses="\n".join(_lens_text(e) for e in g), files="\n".join(files),
                             diff=text, note=note),
              schemas.REVIEW_SCOUT, "sweep-%d" % i)
        for i, g in enumerate(groups)
    ]
    outputs = _call_all(ctx, specs)
    found: Dict[str, List[Doc]] = {str(e["name"]): [] for e in lenses}
    for group, out in zip(groups, outputs):
        names = {str(e["name"]).casefold(): str(e["name"]) for e in group}
        for entry in out.get("lenses") or []:
            if not isinstance(entry, dict):
                continue
            name = names.get(str(entry.get("lens") or "").casefold())
            if name is None:
                continue
            for cand in entry.get("candidates") or []:
                if isinstance(cand, dict):
                    found[name].append(cand)
    return found


def _promote(ctx: Ctx, n: int, lenses: List[Doc], sweep: Dict[str, List[Doc]], diff: str,
             files: List[str], small: bool = False, extra: Optional[Dict[str, Callable[[], str]]] = None
             ) -> Tuple[List[Doc], List[str]]:
    """
    Full blind reviewers for the lenses `panel` picks. Returns the driver-numbered findings and the names
    of the reviewers that ran. On a small diff, the candidates of a lens that got no reviewer become
    findings as they stand, for the verifier to rule on. `extra` maps a reviewer name to a builder of its
    extra prompt text; a builder runs only when that reviewer is in the panel.
    """
    text, note = _cap_diff(diff)
    names = panel(lenses, sweep, small, FOLLOW_UP_ALWAYS if small and n > 0 else ALWAYS_PROMOTED)
    chosen = [e for e in lenses if str(e["name"]) in names]
    directions = voice.directions_text(ctx.flow)
    specs = []
    for e in chosen:
        name = str(e["name"])
        cands = sweep.get(name) or []
        leads = "\n".join(
            "- %s%s: %s" % (c.get("file") or "(no file)", (":%s" % c["line"]) if c.get("line") else "", c.get("note"))
            for c in cands) or "(none: the pre-pass found nothing for your lens; review the diff yourself)"
        builder = (extra or {}).get(name)
        prompt = prompts.render("reviewer", reviewer_name=name, persona=common.persona_text(e), candidates=leads,
                                files="\n".join(files), diff=text, note=note, directions=directions,
                                interfaces=plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)),
                                extra=builder() if builder else "")
        # A reviewer the index marks as mechanical (model: haiku) runs on the cheap role.
        role = "reviewer_mech" if str(e.get("model") or "") == "haiku" else "reviewer"
        specs.append(_spec(ctx, role, prompt, schemas.REVIEWER, name))
    outputs = _call_all(ctx, specs)
    findings: List[Doc] = []
    for e, out in zip(chosen, outputs):
        for raw in out.get("findings") or []:
            if not isinstance(raw, dict):
                continue
            f = dict(raw)
            f["id"] = "r%d-%d" % (n, len(findings) + 1)
            f["lens"] = str(e["name"])
            if f.get("severity") not in ("critical", "high", "medium", "low"):
                f["severity"] = "medium"
            findings.append(f)
    for e in lenses:
        name = str(e["name"])
        if name in names:
            continue
        for c in sweep.get(name) or []:
            note_text = str(c.get("note") or "").strip()
            if not note_text:
                continue
            f = {"id": "r%d-%d" % (n, len(findings) + 1), "lens": name, "file": str(c.get("file") or ""),
                 "severity": "medium", "title": note_text[:120], "source": "scout",
                 "detail": "%s (A scout's note; the diff was small, so this lens got no full reviewer.)" % note_text}
            if c.get("line"):
                f["line"] = c["line"]
            findings.append(f)
    return findings, names


def _carl(ctx: Ctx, n: int, findings: List[Doc], diff: str, files: List[str]) -> Tuple[int, List[List[str]]]:
    """
    Contrarian Carl, after the others, with every finding so far in front of him. His own findings are
    appended (numbered on from the others); a finding he disputes carries his reason in `challenge`, which
    the verifier and the Triage Chief both read. Returns (how many he disputed, the duplicate groups he proposed).
    """
    entry = next((e for e in common.reviewers("review") if str(e.get("name")) == CARL), None)
    if entry is None:
        record.journal(ctx.flow, "Contrarian Carl is not in the roster; skipping his pass.")
        return 0, []
    text, note = _cap_diff(diff)
    prompt = prompts.render(
        "review_carl", persona=common.persona_text(entry),
        findings=json.dumps([review_dedupe.finding_view(f) for f in findings], indent=2)
        if findings else "(the others found nothing)",
        files="\n".join(files), diff=text, note=note, directions=voice.directions_text(ctx.flow))
    out = _call_all(ctx, [_spec(ctx, "review_carl", prompt, schemas.REVIEW_CARL, "carl-%d" % n)])[0]
    by_id = {str(f["id"]): f for f in findings}
    disputed = 0
    for c in out.get("challenges") or []:
        f = by_id.get(str(c.get("finding_id"))) if isinstance(c, dict) else None
        if f is not None and str(c.get("why") or "").strip() and "challenge" not in f:
            f["challenge"] = "%s disputes this: %s" % (CARL, str(c["why"]).strip())
            disputed += 1
    for raw in out.get("findings") or []:
        if not isinstance(raw, dict):
            continue
        f = dict(raw)
        f["id"] = "r%d-%d" % (n, len(findings) + 1)
        f["lens"] = CARL
        if f.get("severity") not in ("critical", "high", "medium", "low"):
            f["severity"] = "medium"
        findings.append(f)
    return disputed, review_dedupe.parse_groups(out.get("duplicates"), by_id)


def _verify(ctx: Ctx, findings: List[Doc], diff: str, files: List[str]) -> None:
    """Rule on every finding in place: status, evidence, command. An unruled finding is confirmed."""
    text, note = _cap_diff(diff)
    half = (len(findings) + 1) // 2
    batches = [findings[:half], findings[half:]] if len(findings) > VERIFY_BATCH_LIMIT else [findings]
    specs = [
        _spec(ctx, "verifier",
              prompts.render("verifier", findings=json.dumps([review_dedupe.finding_view(f) for f in b], indent=2),
                             files="\n".join(files), diff=text, note=note),
              schemas.VERIFIER, "verify-%d" % i)
        for i, b in enumerate(batches)
    ]
    ruled: Dict[str, Doc] = {}
    for out in _call_all(ctx, specs):
        for v in out.get("verdicts") or []:
            if isinstance(v, dict):
                ruled.setdefault(str(v.get("finding_id")), v)
    for f in findings:
        v = review_dedupe.group_verdict(f, ruled)
        if v is None:
            f["status"], f["evidence"] = "confirmed", "the verifier did not rule on this finding; counted as confirmed"
            continue
        f["status"] = str(v.get("verdict"))
        f["evidence"], f["member_verdicts"] = str(v.get("evidence") or ""), v.get("member_verdicts") or {}
        if v.get("command"):
            f["command"] = str(v["command"])


_fix_text = review_route.fix_text


def _normalize(triage: Doc, findings: List[Doc]) -> Doc:
    """
    Every non-refuted finding in exactly one bucket. Unknown ids are dropped; a duplicate keeps its first
    bucket (needs_you, doing_it, needs_measurement, deferred); an omitted one goes to doing_it when
    critical or high, else to deferred with the reason "not triaged".
    """
    live = {str(f["id"]): f for f in findings if f.get("status") != "refuted"}
    out: Doc = {b: [] for b in BUCKETS}
    out["gut_check"] = str(triage.get("gut_check") or "")
    seen: Set[str] = set()
    for bucket in BUCKETS:
        for item in triage.get(bucket) or []:
            if not isinstance(item, dict):
                continue
            fid = str(item.get("finding_id") or "")
            if fid not in live or fid in seen:
                continue
            seen.add(fid)
            out[bucket].append(dict(item))
    for fid, f in live.items():
        if fid in seen:
            continue
        if f.get("severity") in ("critical", "high"):
            out["doing_it"].append({"finding_id": fid, "fix": _fix_text(f), "files": [str(f.get("file") or "")]})
        else:
            out["deferred"].append({"finding_id": fid, "reason": "not triaged"})
    return out


def _triage(ctx: Ctx, n: int, findings: List[Doc], last: bool) -> Doc:
    live = [f for f in findings if f.get("status") != "refuted"]
    plan = dict(ctx.flow.data("plan").get("plan") or {})
    goal, plist = principles.load_for(ctx)
    last_text = ("This is the last review round: its doing_it fixes are made but not reviewed again, so keep "
                 "doing_it to what is worth fixing unreviewed.") if last else ""
    views = []
    for f in live:
        v = review_dedupe.finding_view(f)
        v["status"] = f.get("status")
        v["evidence"] = f.get("evidence", "")
        if f.get("command"):
            v["command"] = f["command"]
        views.append(v)
    prompt = prompts.render(
        "triage", goal=str(plan.get("goal") or "(no plan goal recorded)"),
        non_goals="\n".join("- N%d: %s" % (i + 1, g) for i, g in enumerate(plan.get("non_goals") or [])) or "(none)",
        principles=principles.as_text(goal, plist) or "(none recorded)",
        directions=voice.directions_text(ctx.flow), last_round=last_text,
        interfaces=plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)),
        findings=json.dumps(views, indent=2))
    spec = CallSpec(role="triage", prompt=prompt, schema=schemas.TRIAGE, cwd=ctx.worktree, tools=READ_TOOLS,
                    allowed_tools=READ_TOOLS, label="triage-%d" % n)
    out = _call_all(ctx, [spec])[0]
    return _normalize(out, findings)


_named_files = review_route.named_files


def _spec_test_items(ctx: Ctx, triage: Doc, by_id: Dict[str, Doc]) -> None:
    """
    Give a finding against the flow's own spec tests an owner. A fixer may not edit a spec test, so a
    `doing_it` item that names only spec test files would be left open with nobody deciding. It moves
    to `needs_you` as a risk question: the human either lets one fixer edit those test files for this
    finding, or leaves it as it is.
    """
    spec = {str(x) for x in ctx.flow.get("protected") or []}
    if not spec:
        return
    for item in list(triage["doing_it"]):
        f = by_id.get(str(item.get("finding_id")))
        if f is None:
            continue
        named = _named_files(item, f)
        if not named or any(x not in spec for x in named):
            continue
        triage["doing_it"].remove(item)
        where = ", ".join(named)
        triage["needs_you"].append({"finding_id": str(f["id"]), "files": named, "question": {
            "question": "Let a fixer edit the spec test to fix this review finding: %s?" % f.get("title"),
            "context": ("A reviewer (%s) reported a problem in %s, a test written for this ticket before the "
                        "code. Fixers may not edit those tests, so this needs your say. The finding: %s"
                        % (f.get("lens"), where, f.get("detail"))),
            "options": [
                {"id": "fix", "label": "Let a fixer edit the test",
                 "consequence": "One fixer may edit %s for this finding only: %s A checker then reads the "
                                "change. It can be undone by reverting the commit." % (where, _fix_text(f)),
                 "impact": ("You get this finding fixed in this ticket, but the test that proves the ticket "
                            "works on its own may end up proving less.")},
                {"id": "leave", "label": "Leave as-is",
                 "consequence": "The test stays as written; the finding is deferred and listed at the merge gate.",
                 "impact": ("You keep that independent proof as it is, and the ticket ships with this finding "
                            "open.")},
            ],
            "recommended": "fix", "kind": "risk", "reversible": True,
            "risk": ("The test was written before the code so that it proves the code independently. A fixer "
                     "that edits it could also make it prove less."),
            "impact": ("Yes gets the finding fixed now but loosens the independent proof that the ticket works; "
                       "no keeps that proof and ships with the finding open."),
            "expert_views": [{"expert": str(f.get("lens")), "favours": "fix", "why": str(f.get("title"))}],
            "recommendation_reason": {
                "why_this": ("The finding is about the spec test itself, and only a fixer you allow can change "
                             "it; a checker reads the edit afterwards."),
                "relied_on": [{"expert": str(f.get("lens")), "part": "argument", "option": "fix"}],
                "accepted_costs": ["The spec test may prove less after the edit."],
                "dissent": "",
                "would_change_if": "The fix would remove or loosen an assertion instead of correcting it."},
            "themes": ["review", "spec-tests"]}})


# -- deferrals -------------------------------------------------------------------------------

def _deferral_question(item: Doc, f: Doc) -> Doc:
    """The card for a finding the Triage Chief would defer: fix it here, file it, or leave it."""
    rec = item.get("recommended") if item.get("recommended") in schemas.DEFER_OPTIONS else common.FILE_OPTION
    reason = str(item.get("reason") or "").strip() or "no reason given"
    why = str(item.get("recommended_why") or "").strip() or reason
    where = "%s%s" % (f.get("file") or "(no file)", (":%s" % f["line"]) if f.get("line") else "")
    return {
        "question": "A reviewer found this and it would not be fixed in this change: %s. What should happen to it?"
                    % str(f.get("title") or "").rstrip("."),
        "context": ("%s reported it in %s (severity %s): %s The checker's ruling: %s. The Triage Chief would "
                    "defer it because: %s" % (f.get("lens"), where, f.get("severity"), f.get("detail"),
                                              f.get("evidence") or f.get("status") or "confirmed", reason)),
        "options": [
            {"id": common.FIX_OPTION, "label": "Fix it in this change",
             "consequence": "A fixer makes the change now: %s %s" % (
                 _fix_text(f), str(item.get("fix_cost") or "It adds to this pull request.").strip())},
            {"id": common.FILE_OPTION, "label": "File it as its own issue",
             "consequence": "The driver files an issue now, so it is tracked, and this change goes on without it. "
                            "Until that issue is done: %s" % (str(item.get("leave_risk") or reason).strip())},
            {"id": common.LEAVE_OPTION, "label": "Leave it",
             "consequence": "Nothing is fixed and nothing is filed. It is listed at the merge gate and in the pull "
                            "request text. %s" % str(item.get("leave_risk") or "").strip()},
        ],
        "recommended": rec, "kind": "behaviour", "reversible": True, "must_ask": True,
        "outcome": why,
        "expert_views": [{"expert": str(f.get("lens")), "favours": common.FIX_OPTION, "why": str(f.get("title"))},
                         {"expert": "Triage Chief", "favours": rec, "why": why}],
        "themes": ["review", "deferral"],
    }


def _apply_non_goal_checks(triage: Doc, non_goals: List[str], by_id: Dict[str, Doc]) -> None:
    """
    Validate and apply non-goal deferrals. A deferral may skip its card as a `non_goal` only when it names
    one of the plan's own non-goals by its number (`non_goal: "N2"`). The driver checks that here, so the
    label cannot be used to bury a finding: one that names no real non-goal becomes an ordinary deferral
    and is asked like the rest. A real one has the non-goal's own words put in its reason, so the record
    shows what the human had agreed to. High/critical findings cannot be non-goal-deferred; they are shown
    to the human. Modifies triage in place.
    """
    for item in triage["deferred"]:
        if item.get("kind") != "non_goal":
            continue
        m = re.fullmatch(r"\s*N?(\d+)\s*", str(item.get("non_goal") or ""))
        pos = int(m.group(1)) if m else 0
        if 1 <= pos <= len(non_goals):
            # Check severity: high/critical findings require human approval, not non-goal deferral
            fid = str(item.get("finding_id") or "")
            f = by_id.get(fid) if fid else None
            severity = str(f.get("severity") or "").lower() if f else ""
            if severity in ("high", "critical"):
                item["kind"] = "not_worth_it"
                item["reason"] = ("%s (this is a %s-severity finding; it cannot be deferred as a non-goal)"
                                  % (item.get("reason"), severity))
            else:
                item["reason"] = 'the plan\'s non-goal "%s": %s' % (non_goals[pos - 1], item.get("reason"))
        else:
            item["kind"] = "not_worth_it"
            item["reason"] = "%s (the triage called this a non-goal, but it names no non-goal in the plan)" % item.get("reason")


def _deferral_cards(triage: Doc, by_id: Dict[str, Doc], non_goals: List[str]) -> None:
    """
    No finding is deferred silently. Every deferred item that is not a non-goal the human already agreed to
    in the plan moves to `needs_you` as a card nothing but the human may answer, worst severity first, at
    most MAX_DEFER_CARDS a round. What is over the cap stays deferred and its reason says it was not asked.
    """
    _apply_non_goal_checks(triage, non_goals, by_id)
    wanted = [i for i in triage["deferred"] if i.get("kind") != "non_goal" and str(i.get("finding_id")) in by_id]
    wanted.sort(key=lambda i: _SEVERITY_ORDER.get(str(by_id[str(i["finding_id"])].get("severity")), 2))
    for pos, item in enumerate(wanted):
        if pos >= MAX_DEFER_CARDS:
            item["reason"] = "%s (not put to you: more than %d findings were deferred this round)" % (
                item.get("reason"), MAX_DEFER_CARDS)
            continue
        f = by_id[str(item["finding_id"])]
        triage["deferred"].remove(item)
        triage["needs_you"].append({"finding_id": str(f["id"]), "deferral": dict(item),
                                    "question": _deferral_question(item, f)})


def _file_deferral(ctx: Ctx, cur: Doc, item: Doc, f: Doc) -> str:
    """
    File the issue for a deferral the human chose to track. Returns the reason line for the record.
    Records intent first (before filing) so a crash does not lose the choice.
    """
    filed: Doc = cur.setdefault("filed", {})
    fid = str(f["id"])
    if fid not in filed:
        d = item.get("deferral") or {}
        title = str(d.get("issue_title") or "").strip() or str(f.get("title") or "")[:80]
        where = "%s%s" % (f.get("file") or "", (":%s" % f["line"]) if f.get("line") else "")
        raw_body = str(d.get("issue_body") or "").strip() or "%s\n\n%s" % (f.get("detail"), _fix_text(f))
        body = "%s\n\nFound by %s while reviewing the change for #%s%s. Filed because the human chose to track it separately." % (
            common.sanitize_body(raw_body), f.get("lens"), ctx.issue, " (%s)" % where if where else "")
        # Record intent first, before filing, so a crash does not lose the choice
        filed[fid] = {"intent": "file", "title": title}
        _save(ctx.flow, cur, "filing")
        # Now make the call and record the result
        result = common.file_issue(ctx, fid, title, body, "review finding %s" % fid)
        filed[fid] = result
        _save(ctx.flow, cur, "filing")
    got = filed[fid]
    if got.get("issue"):
        return "you chose to file it: filed as #%s" % got["issue"]
    return "you chose to file it, but it could NOT be filed (%s); the draft is at %s" % (got.get("error"), got.get("draft"))


# -- needs_you -------------------------------------------------------------------------------

def _build_question(item: Doc, f: Doc, views: Optional[Mapping[str, List[Doc]]] = None,
                    dropped: Optional[List[str]] = None,
                    rebutted: Optional[Mapping[str, List[Doc]]] = None) -> Doc:
    """
    A complete QUESTION for a needs_you item; options always include `fix` and `leave`. `views` (given only when
    the stance pass ran) maps a finding id to its stance views; when the finding has at least one live view, they
    are the card's expert views in place of the model's views and the single-lens fallback, re-checked against the
    options of the question built here (questions.reattach_stance_views; what that drops is added to `dropped`).
    With no live stance view the card keeps the views it would have with the stance pass off. `rebutted` maps a
    finding id to its views after the rebuttal round: such a card is a panel card, its views are the rebuttal's, and
    its outcome and reasoning are driver-built (_panel_reason).
    """
    raw = item.get("question") if isinstance(item.get("question"), dict) else {}
    q: Doc = dict(raw or {})
    if not item.get("deferral"):
        q.pop("must_ask", None)  # only the driver's own deferral cards are must-ask
    q["id"] = str(f["id"])
    q["question"] = str(q.get("question") or "").strip() or "Fix this finding: %s?" % f.get("title")
    q["context"] = str(q.get("context") or "").strip() or (
        "A reviewer (%s) reported this in %s: %s" % (f.get("lens"), f.get("file"), f.get("detail")))
    q.pop("covers", None)
    # `split` is reserved for merged cards (#639); a model-supplied one on a single finding is dropped.
    options = [{k: o[k] for k in ("id", "label", "consequence", "impact", "needs_text") if k in o}
               for o in q.get("options") or []
               if isinstance(o, dict) and o.get("id") and o.get("id") != questions.SPLIT_OPTION]
    have = {str(o["id"]) for o in options}
    if "fix" not in have:
        options.insert(0, {"id": "fix", "label": "Fix it",
                           "consequence": "The suggested fix is made: %s" % _fix_text(f)})
    if "leave" not in have:
        options.append({"id": "leave", "label": "Leave as-is",
                        "consequence": "Nothing changes; the finding is deferred and listed at the merge gate."})
    for o in options:
        o["label"] = str(o.get("label") or o["id"])
        o["consequence"] = str(o.get("consequence") or "(no consequence given)")
        if not str(o.get("impact") or "").strip():
            o["impact"] = _fallback_impact(str(o["id"]), f)
    q["options"] = options
    ids = [str(o["id"]) for o in options]
    q["recommended"] = q.get("recommended") if q.get("recommended") in ids else "fix"
    q["kind"] = q.get("kind") if q.get("kind") in ("purpose", "architecture", "behaviour", "risk", "detail", "fact") \
        else "behaviour"
    q["reversible"] = bool(q.get("reversible", True))
    q.pop("panel", None)  # the driver owns `panel`; set below only for a question the rebuttal round split
    supplied = (views or {}).get(str(f["id"]))
    after = (rebutted or {}).get(str(f["id"]))
    if after is not None:
        q["panel"] = True
        q["expert_views"] = [dict(v) for v in after]  # the card's views are the rebuttal's
        q = questions.reattach_stance_views(q, list(supplied or []), dropped)
    elif supplied and questions.live_views({"expert_views": supplied}):
        q["expert_views"] = questions.reattach_stance_views(q, supplied, dropped)["expert_views"]
    else:
        own = [v for v in q.get("expert_views") or [] if isinstance(v, dict) and v.get("expert") and v.get("why")]
        if not own:
            own = [{"expert": str(f.get("lens")), "favours": "fix", "why": str(f.get("title"))}]
        q["expert_views"] = [{"expert": str(v["expert"]), "favours": str(v.get("favours") or ""),
                              "why": str(v["why"])} for v in own]
    if q["kind"] == "risk" and not str(q.get("risk") or "").strip():
        q["risk"] = str(f.get("detail"))
    q.setdefault("themes", ["review"])
    if after is not None:
        # The triage's outcome and reasoning were written before the rebuttal round; the panel's own replace them.
        reason = _panel_reason(q)
        q["outcome"] = reason["outcome"]
        q["recommendation_reason"] = reason["recommendation_reason"]
        q.pop("open_point", None)
        if reason.get("open_point"):
            q["open_point"] = reason["open_point"]
    else:
        q["recommendation_reason"] = _reason(q.get("recommendation_reason"), q)
    return q


def _fallback_impact(option_id: str, f: Doc) -> str:
    if option_id == "fix":
        return "You get this finding fixed in this ticket: %s." % f.get("title")
    if option_id == "leave":
        return "You ship with this finding open; it is listed at the merge gate."
    return "No business impact was given for this option; see what changes below."


def _dissent(q: Doc) -> str:
    """The first expert view that favours another option than the recommended one, or empty."""
    rec = str(q.get("recommended"))
    other = next((v for v in q.get("expert_views") or [] if v.get("favours") != rec), None)
    return "%s favours %s: %s" % (other["expert"], other["favours"], other["why"]) if other else ""


def _reason(given: Any, q: Doc) -> Doc:
    """The model's recommendation reasoning when complete, else one built from the expert views."""
    r = given if isinstance(given, dict) else {}
    relied = r.get("relied_on")
    if (str(r.get("why_this") or "").strip() and str(r.get("would_change_if") or "").strip()
            and isinstance(relied, list) and relied):
        out = dict(r)
        if not str(out.get("dissent") or "").strip():
            out["dissent"] = _dissent(q)
        return out
    views = q["expert_views"]
    first = views[0]
    rec = str(q["recommended"])
    other = next((v for v in views if v["favours"] != rec), None)
    dissent = str(r["dissent"]) if isinstance(r.get("dissent"), str) else (
        "%s favours %s: %s" % (other["expert"], other["favours"], other["why"]) if other else "")
    return {"why_this": "The reviewer (%s) recommends this: %s" % (first["expert"], first["why"]),
            "relied_on": [{"expert": first["expert"], "part": "argument", "option": rec}],
            "accepted_costs": [], "dissent": dissent,
            "would_change_if": "A reviewer shows the finding is wrong, or that fixing it costs more than leaving it."}


def _claim(v: Dict[str, Any]) -> str:
    """
    One expert's view as a card states it, worded by what the rebuttal round did to it. A hold or move is a view
    after reading the others; an absent view is the earlier one, which the round never tested.
    """
    expert, favours, why = str(v.get("expert") or ""), str(v.get("favours") or ""), str(v.get("why") or "")
    if v.get("stance") in ("hold", "moved"):
        return "%s favours `%s` after reading the others: %s" % (expert, favours, why)
    if v.get("stance") == "absent":
        return ("%s favoured `%s` before the round and did not answer it (their earlier view stands): %s"
                % (expert, favours, why))
    return "%s favours `%s`: %s" % (expert, favours, why)


def _triage_reason(q: Dict[str, Any]) -> str:
    """Triage's own reason for its recommendation, as written before the rebuttal round, or ""."""
    rr = q.get("recommendation_reason")
    return " ".join(str(rr.get("why_this") or "").split()) if isinstance(rr, dict) else ""


def _panel_reason(q: Dict[str, Any]) -> Dict[str, Any]:
    """
    The outcome, reasoning and (when hold or moved views still favour two or more options) open point of a card the
    rebuttal round split, from its expert views after the round. The outcome is the recommended option's consequence.
    The backer is the first hold or moved view favouring triage's recommendation, else any live view favouring it (an
    absent view is worded as one the round did not test). When no live view favours it, the card says no expert backs
    it and the strongest live view for another option goes to `dissent`. When every expert withdrew, the reasoning cites a
    withdrawn expert's argument with no option; when no view survived at all, it says so.
    """
    views = [v for v in q.get("expert_views") or [] if isinstance(v, dict)]
    live = questions.live_views(q)
    would_change = "An expert gives a new argument for another option, or a finding changes."
    recommended = str(q.get("recommended") or "")
    rec_option = next((o for o in q.get("options") or [] if isinstance(o, dict) and str(o.get("id") or "") == recommended),
                      {})
    consequence = " ".join(str(rec_option.get("consequence") or "").split())
    tail = consequence or " ".join(str(q.get("outcome") or "").split())
    if not live:
        gone = [v for v in views if v.get("absent_reason") == ABSENT_WITHDRAWN]
        first = gone[0] if gone else (views[0] if views else {"expert": ""})
        cited = {"expert": str(first.get("expert") or ""), "part": "argument", "option": "",
                 "why": " ".join(str(first.get("why") or "").split()) or "(no reason given)"}
        reason = _triage_reason(q)
        if gone:
            # Seats that never gave a stance (`no_stance`, never asked) are not withdrawals; they do not block this card.
            names = ", ".join(str(v.get("expert") or "") for v in gone)
            everyone = len(gone) == len(views)
            head = "Every expert withdrew: %s." % names if everyone else "Every expert who gave a view withdrew: %s." % names
            why = ("Every expert withdrew their earlier view in the rebuttal round" if everyone else
                   "Every expert who gave a view withdrew it in the rebuttal round")
            return {"outcome": head + (" " + tail if tail else ""),
                    "recommendation_reason": {
                        "why_this": ("%s, so no expert backs any option; `%s` is triage's own recommendation.%s"
                                     % (why, recommended, (" " + reason) if reason else "")),
                        "relied_on": [cited], "accepted_costs": [], "dissent": "", "would_change_if": would_change}}
        return {"outcome": "No expert's view survived on this card's options." + (" " + tail if tail else ""),
                "recommendation_reason": {
                    "why_this": ("No expert's view on this card's options survived the rebuttal round, so no expert "
                                 "backs `%s`; it is triage's own recommendation.%s"
                                 % (recommended, (" " + reason) if reason else "")),
                    "relied_on": [cited], "accepted_costs": [], "dissent": "", "would_change_if": would_change}}
    backing = [v for v in live if str(v.get("favours") or "") == recommended]
    backer = next((v for v in backing if v.get("stance") in ("hold", "moved")), None) or (
        backing[0] if backing else None)
    against = [v for v in live if str(v.get("favours") or "") != recommended]
    opposing = next((v for v in against if v.get("stance") in ("hold", "moved")), None) or (
        against[0] if against else None)
    holders = [v for v in views if v.get("stance") in ("hold", "moved")]
    held_options = list(dict.fromkeys(str(v.get("favours") or "") for v in holders))
    if backer is not None:
        why_this = _claim(backer)
        relied = [{"expert": str(backer.get("expert") or ""), "part": "argument", "option": recommended}]
    else:
        # No live view backs the recommendation: the card does not give another option's argument as its reason.
        reason = _triage_reason(q)
        why_this = "No expert backs `%s` after the rebuttal round; it is triage's own recommendation.%s" % (
            recommended, (" " + reason) if reason else "")
        assert opposing is not None  # live is non-empty and none favours the recommendation
        # A criticism names the option it rejects (never the expert's own favoured option), so cite one that exists.
        usable = [c for c in opposing.get("criticisms") or []
                  if isinstance(c, dict) and str(c.get("option") or "").strip() and str(c.get("problem") or "").strip()]
        crit = next((c for c in usable if str(c.get("option")) == recommended), None) or (usable[0] if usable else None)
        if crit is not None:
            relied = [{"expert": str(opposing.get("expert") or ""), "part": "criticism",
                       "option": str(crit.get("option"))}]
        else:
            relied = [{"expert": str(opposing.get("expert") or ""), "part": "argument",
                       "option": str(opposing.get("favours") or "")}]
    out: Dict[str, Any] = {
        "outcome": tail or "After the rebuttal round, see the views below.",
        "recommendation_reason": {
            "why_this": why_this,
            "relied_on": relied,
            "accepted_costs": [],
            "dissent": _claim(opposing) if opposing is not None else "",
            "would_change_if": would_change}}
    if len(held_options) >= 2:
        crit = next((c for h in holders for c in h.get("criticisms") or []
                     if isinstance(c, dict) and str(c.get("problem") or "").strip()), None)
        open_point = "The options still contested: %s." % ", ".join("`%s`" % f for f in held_options)
        if crit is not None:
            open_point += " The criticism that divides them: `%s`: %s" % (
                str(crit.get("option") or ""), " ".join(str(crit["problem"]).split()))
        out["open_point"] = open_point
    return out


def _repair_item(item: Doc, f: Doc) -> Doc:
    """The triage item a repaired card is rebuilt from: a deferral card keeps its deferral, others start clean."""
    return {"deferral": item["deferral"], "question": _deferral_question(item["deferral"], f)} \
        if item.get("deferral") else {}


def _ask(ctx: Ctx, n: int, triage: Doc, by_id: Dict[str, Doc], views: Optional[Dict[str, List[Doc]]] = None,
         merge: bool = True, rebutted: Optional[Dict[str, List[Doc]]] = None
         ) -> Tuple[Dict[str, Answer], bool, Dict[str, List[str]]]:
    """
    Resolve the needs_you questions. (answers reached, whether cards now wait for the human, card id ->
    the finding ids that card covers). Compatible findings share one card when `merge` is true. `views` is the
    stance views by finding id (None when the stance pass did not run); `rebutted` is the views after the rebuttal
    round, by finding id, for the questions it split (None when it did not run). Both the first build and the repair
    get them.
    """
    items = {str(item["finding_id"]): item for item in triage["needs_you"]}
    dropped: List[str] = []
    built = [(_build_question(item, by_id[fid], views, dropped, rebutted), by_id[fid], _named_files(item, by_id[fid]))
             for fid, item in items.items()]
    _journal_dropped(ctx, dropped)
    if views:
        for q, _, _ in built:
            supplied = views.get(str(q["id"]))
            if supplied and not questions.live_views({"expert_views": supplied}):
                record.journal(ctx.flow, "Review stance pass fell back on `%s`: no expert gave a usable stance, so "
                                         "the card keeps the views it has with the stance pass off." % q["id"])
                continue
            mismatch = questions.panel_mismatch(q) if supplied else None
            if mismatch:
                record.journal(ctx.flow, "Review question %s: %s" % (q["id"], mismatch))
    if merge:
        qs, groups = review_merge.group(ctx, n, built)
    else:
        qs, groups = [q for q, _, _ in built], review_merge.identity(list(items))

    def repair(incomplete: List[Doc]) -> List[Doc]:
        wanted = [str(i["id"]) for i in incomplete]
        out: List[Doc] = []
        lost: List[str] = []
        for cid in dict.fromkeys(wanted):
            members = groups.get(cid) or ([cid] if cid in by_id else [])
            if len(members) >= 2:
                out.append(review_merge.merge_question(
                    [(_build_question(_repair_item(items.get(m, {}), by_id[m]), by_id[m], views, lost, rebutted),
                      by_id[m], _named_files(items.get(m, {}), by_id[m]))
                     for m in members if m in by_id]))
            elif cid in by_id:
                out.append(_build_question(_repair_item(items.get(cid, {}), by_id[cid]), by_id[cid], views, lost,
                                           rebutted))
        _journal_dropped(ctx, lost)
        return out

    auto, cards = questions.resolve(ctx, STAGE, qs, repair=repair)
    return auto, bool(cards), groups


def _journal_dropped(ctx: Ctx, dropped: List[str]) -> None:
    for line in dropped:
        record.journal(ctx.flow, "Review stance pass: dropped %s." % line)


def _stance_seats(cur: Doc) -> List[str]:
    """
    The reviewers promoted this round (CARL_AFTER_SUFFIX stripped), Carl included when he ran. The mechanical roles
    in NO_STANCE_SEATS are left out.
    """
    seats: List[str] = []
    seen: Set[str] = set()
    skip = {questions.normalise_name(n) for n in NO_STANCE_SEATS}
    for raw in cur.get("promoted") or []:
        name = str(raw)
        if name.endswith(CARL_AFTER_SUFFIX):
            name = name[:-len(CARL_AFTER_SUFFIX)]
        name = name.strip()
        key = questions.normalise_name(name)
        if name and key not in seen and key not in skip:
            seen.add(key)
            seats.append(name)
    return seats


def _stance_prompt(ctx: Ctx, entry: Doc, name: str, qs: List[Doc], by_id: Dict[str, Doc]) -> str:
    """
    One expert's stance prompt: the open questions and the findings behind them (detail, suggestion and the
    verifier's status and evidence), with no other expert's view and no recommendation. The expert's own advice is
    the findings its own lens reported this round.
    """
    found = json.dumps([review_dedupe.found_view(by_id[str(q["id"])]) for q in qs], indent=2)
    context = "Ticket: %s\n\nThe findings behind the questions:\n%s" % (ctx.flow.get("title") or "", found)
    shown = [{"id": str(q["id"]), "question": q.get("question"), "context": q.get("context"),
              "options": q.get("options") or []} for q in qs]
    me = questions.normalise_name(name)
    mine = [review_dedupe.found_view(f) for f in by_id.values()
            if me in {questions.normalise_name(x) for x in review_dedupe.lenses_of(f)}]
    own = json.dumps(mine, indent=2) if mine else "(you reported no findings this round)"
    return prompts.render("panel_stances", expert=name, persona=common.persona_text(entry), stage_context=context,
                          own_advice=own, directions=voice.directions_text(ctx.flow), questions=json.dumps(shown, indent=2))


def _stances(ctx: Ctx, cur: Doc, triage: Doc, by_id: Dict[str, Doc]) -> None:
    """
    The stance pass: one isolated call per seat (the promoted reviewers and Carl) on every needs_you question.
    The roster is the bound: one call per seat, never repeated on resume, so there is no cap check. State is
    `cur["stances"]`, saved before the calls are submitted and after each reply (raw output), so a resume calls only
    the seats with no answer yet. A stance is turned into a view by questions.stance_views, never here.
    """
    flow = ctx.flow
    st = cur.get("stances")
    if not isinstance(st, dict):
        st = {"seats": _stance_seats(cur), "sent": [], "answers": {}, "failed": {}, "attempts": {}, "turns": 0,
              "cost_usd": 0.0, "complete": False}
        cur["stances"] = st
    failed: Dict[str, AbsentCode] = {str(n): absent_code(c) or ABSENT_CALL for n, c in (st.get("failed") or {}).items()}
    st["failed"] = failed  # a saved free-text value reads as a failed call
    entries = {str(e["name"]): e for e in common.reviewers("review")}
    qs = [_build_question(item, by_id[str(item["finding_id"])]) for item in triage["needs_you"]]
    specs: Dict[str, CallSpec] = {}
    for name in st["seats"]:
        if name in st["answers"] or name in st["failed"]:
            continue
        if name not in entries:
            st["failed"][name] = ABSENT_ROSTER
            continue
        try:
            text = _stance_prompt(ctx, entries[name], name, qs, by_id)
            specs[name] = CallSpec(role="review_stances", prompt=text, schema=schemas.BY_ROLE["review_stances"],
                                   cwd=ctx.worktree, tools=(), allowed_tools=(), label="stances:%s" % name)
        except Exception as exc:  # noqa: BLE001 - one expert's prompt failure does not end the pass
            st["failed"][name] = ABSENT_PROMPT
            record.journal(flow, "Review stance pass: %s's request could not be prepared (%s)."
                           % (name, " ".join(str(exc).split())[:300]))
    st["sent"] = sorted(set(st["sent"]) | set(specs))
    _save(flow, cur, "triaged")
    stop: Optional[FlowStop] = None
    attempts: Dict[str, int] = st["attempts"]
    if specs:
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
            futures = {pool.submit(heal.call, ctx, spec): name for name, spec in specs.items()}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    result = future.result()
                except FlowStop as exc:
                    st["turns"] += int(getattr(exc, "turns", 0) or 0)
                    st["cost_usd"] += float(getattr(exc, "cost_usd", 0.0) or 0.0)
                    if exc.resumable:
                        if counts_as_attempt(exc):
                            attempts[name] = attempts.get(name, 0) + 1
                            if attempts[name] >= MAX_RESUMABLE_ATTEMPTS:
                                st["failed"][name] = ABSENT_CALL
                        if name not in st["failed"] and stop is None:
                            stop = exc
                    else:
                        st["failed"][name] = ABSENT_CALL
                    record.journal(flow, "Review stance pass: %s's call stopped (%s, attempt %d)%s."
                                   % (name, exc.cls, attempts.get(name, 0),
                                      "; marked absent" if name in st["failed"] else "; will retry on resume"))
                    _save(flow, cur, "triaged")
                    continue
                except Exception as exc:  # noqa: BLE001 - one expert's failure does not end the pass
                    st["failed"][name] = ABSENT_CALL
                    record.journal(flow, "Review stance pass: %s's call raised (%s)."
                                   % (name, " ".join(str(exc).split())[:300]))
                    _save(flow, cur, "triaged")
                    continue
                st["turns"] += result.num_turns
                st["cost_usd"] += result.cost_usd
                if result.ok and isinstance(result.output, dict):
                    st["answers"][name] = result.output
                else:
                    st["failed"][name] = ABSENT_NO_OUTPUT
                _save(flow, cur, "triaged")
    if stop is not None:
        raise stop
    st["complete"] = True
    _save(flow, cur, "triaged")
    skipped = sum(1 for c in st["failed"].values() if c in ABSENT_SKIPS)
    made = len(set(st["sent"]) | set(st["answers"]))
    record.journal(flow, "Review stance pass: %d call(s) made, %d not answered, %d skipped, %d turns, $%.4f."
                   % (made, len(st["failed"]) - skipped, skipped, st["turns"], st["cost_usd"]))
    for name, out in st["answers"].items():
        for stance in out.get("stances") or []:
            human = stance.get("needs_human") if isinstance(stance, dict) else None
            reason = str(human.get("reason") or "").strip() if isinstance(human, dict) else ""
            if reason:
                record.journal(flow, "Review stance pass: %s asks for a human decision on `%s`: %s."
                               % (name, str(stance.get("question_id")).replace("`", "'"), " ".join(reason.split())[:300]))
    dropped: List[str] = []
    for item in triage["needs_you"]:
        questions.stance_views(_build_question(item, by_id[str(item["finding_id"])]), st["answers"], st["failed"],
                               list(st["seats"]), dropped)
    _journal_dropped(ctx, dropped)


def _stance_view_map(cur: Doc, triage: Doc, by_id: Dict[str, Doc]) -> Dict[str, List[Doc]]:
    """The saved stance answers as views by finding id, one per seat, absent ones typed (never invented)."""
    st = cur["stances"]
    out: Dict[str, List[Doc]] = {}
    for item in triage["needs_you"]:
        f = by_id[str(item["finding_id"])]
        q = _build_question(item, f)
        failed: Dict[str, AbsentCode] = {str(n): absent_code(c) or ABSENT_CALL for n, c in st["failed"].items()}
        out[str(f["id"])] = cast(List[Doc], questions.stance_views(q, st["answers"], failed, list(st["seats"])))
    return out


def _card_views(cur: Doc, triage: Doc, by_id: Dict[str, Doc]) -> Optional[Dict[str, List[Doc]]]:
    """The stance views the cards are built from (None when the stance pass is not complete)."""
    st = cur.get("stances")
    if not (isinstance(st, dict) and st.get("complete")):
        return None
    return _stance_view_map(cur, triage, by_id)


def _card_rebutted(cur: Doc, triage: Doc, by_id: Dict[str, Doc], views: Mapping[str, List[Doc]]
                   ) -> Optional[Dict[str, List[Doc]]]:
    """The views after the saved rebuttal round, for the split questions (None when the round is not done)."""
    rb = cur.get("rebuttal")
    if not (isinstance(rb, dict) and rb.get("done")):
        return None
    return _rebutted_map(cast(ReviewRebuttalState, rb), _stance_questions(triage, by_id, views))


# -- review rebuttal round -------------------------------------------------------------------

def _stance_questions(triage: Doc, by_id: Dict[str, Doc], views: Mapping[str, List[Doc]]) -> Dict[str, Doc]:
    """Each needs_you question, with its stance-pass views as `expert_views`: the rebuttal round's input."""
    out: Dict[str, Doc] = {}
    for item in triage["needs_you"]:
        fid = str(item["finding_id"])
        out[fid] = dict(_build_question(item, by_id[fid]), expert_views=list(views.get(fid) or []))
    return out


def _usable_position(pos: Any, asked: List[str]) -> bool:
    """A rebuttal position on one of the questions the expert was asked, with a non-blank reason."""
    return (isinstance(pos, dict) and str(pos.get("question_id") or "") in asked
            and isinstance(pos.get("why"), str) and bool(pos["why"].strip()))


def _positions_for(rb: ReviewRebuttalState, fid: str) -> Dict[str, Dict[str, Any]]:
    """The usable rebuttal positions on question `fid`, keyed by normalise_name(seat). Pure: nothing is journaled."""
    out: Dict[str, Dict[str, Any]] = {}
    for seat, reply in rb["answers"].items():
        if fid not in (rb["asked"].get(seat) or []):
            continue
        for pos in reply.get("positions") or []:
            key = questions.normalise_name(seat)
            if _usable_position(pos, [fid]) and key not in out:
                out[key] = pos
    return out


def _failed_by_key(failed: Mapping[str, AbsentCode]) -> Dict[str, AbsentCode]:
    """A failed map keyed by normalise_name(seat), as questions.rebuttal_views reads it."""
    return {questions.normalise_name(str(k)): v for k, v in failed.items()}


def _rebutted_map(rb: ReviewRebuttalState, qs: Mapping[str, Doc]) -> Dict[str, List[Doc]]:
    """
    The views after the rebuttal round, by finding id, for the split questions only. A split question whose stance
    fingerprint still matches the saved one has its rebuttal views; any other is left out (it keeps its stance views).
    Pure: it makes no calls and journals nothing.
    """
    out: Dict[str, List[Doc]] = {}
    failed = _failed_by_key(rb.get("failed") or {})
    for fid in rb.get("split") or []:
        q = qs.get(fid)
        if q is None or (rb.get("fp") or {}).get(fid) != questions.stance_fingerprint(q):
            continue
        out[fid] = questions.rebuttal_views(cast(Dict[str, Any], q), _positions_for(rb, fid), failed)
    return out


def _unanswered_seats(rb: ReviewRebuttalState, rview: Mapping[str, List[Doc]]) -> List[str]:
    """
    The seats that were called and got a reply, but whose every asked question came out `absent` with no-positions
    (rebuttal_views cases e and f: an unknown option, or no usable criticism). They count as not answered, as the
    cards show them.
    """
    out: List[str] = []
    for seat, fids in rb["asked"].items():
        if seat in rb["failed"] or not fids:
            continue
        key = questions.normalise_name(seat)
        got = [v for fid in fids for v in rview.get(fid) or []
               if questions.normalise_name(str(v.get("expert") or "")) == key]
        if len(got) == len(fids) and all(v.get("stance") == "absent" and v.get("absent_reason") == ABSENT_NO_POSITIONS
                                         for v in got):
            out.append(seat)
    return out


def _rebuttal_prompt(ctx: Ctx, entry: Doc, name: str, fids: List[str], qs: Mapping[str, Doc], by_id: Dict[str, Doc]) -> str:
    """
    One expert's rebuttal prompt: its persona and the human's directions, its own stance and the other experts' stances
    and criticisms on each split question it holds a view on, with the findings behind them. The triage recommendation
    is never shown.
    """
    me = questions.normalise_name(name)
    own: List[Doc] = []
    others: List[Doc] = []
    for fid in fids:
        q = qs[fid]
        views = questions.live_views(q)
        mine = [v for v in views if questions.normalise_name(str(v.get("expert") or "")) == me]
        theirs = [v for v in views if questions.normalise_name(str(v.get("expert") or "")) != me]
        own.append({"id": fid, "question": q.get("question"), "options": q.get("options") or [],
                    "your_stance": ({"favours": mine[0].get("favours"), "why": mine[0].get("why"),
                                     "criticisms": mine[0].get("criticisms") or []} if mine else None)})
        others.append({"id": fid, "views": [{"expert": v.get("expert"), "favours": v.get("favours"),
                                              "why": v.get("why"), "criticisms": v.get("criticisms") or []}
                                             for v in theirs]})
    found = [review_dedupe.found_view(by_id[fid]) for fid in fids]
    return prompts.render(
        "review_rebuttal", expert=name, persona=common.persona_text(entry), directions=voice.directions_text(ctx.flow),
        title=str(ctx.flow.get("title") or ""),
        body="Goal: %s" % str((ctx.flow.data("plan").get("plan") or {}).get("goal") or "(no goal recorded)"),
        findings=json.dumps(found, indent=2),
        own=json.dumps({"you": name, "questions": own}, indent=2),
        others=json.dumps(others, indent=2))


def _rebuttal(ctx: Ctx, cur: Doc, triage: Doc, by_id: Dict[str, Doc], views: Mapping[str, List[Doc]]
              ) -> ReviewRebuttalState:
    """
    The review rebuttal round, run after the stance pass on the needs_you questions it split: each seat with a live view
    on a split question is called once, on all of its split questions. State is `cur["rebuttal"]`, saved before the calls
    go out and after each reply; a resume calls only the seats with no answer and no failure. A seat stopped by a
    resumable stop is called again on resume until its attempts run out, then it is absent with code `call`. The
    journal gets one stop line per stopped seat, the round summary, and the dropped lines.
    """
    flow = ctx.flow
    n = int(cur["round"])
    saved = cur.get("rebuttal")
    if isinstance(saved, dict) and saved.get("done"):
        return cast(ReviewRebuttalState, saved)
    qs = _stance_questions(triage, by_id, views)
    if isinstance(saved, dict):
        rb = cast(ReviewRebuttalState, saved)
    else:
        split = [fid for fid, q in qs.items() if questions.stance_split(q)]
        asked: Dict[str, List[str]] = {}
        for fid in split:
            for v in questions.live_views(qs[fid]):
                asked.setdefault(str(v.get("expert") or ""), []).append(fid)
        rb = {"split": split, "unanimous": [fid for fid, q in qs.items() if fid not in split and questions.live_views(q)],
              "fp": {fid: questions.stance_fingerprint(qs[fid]) for fid in split}, "asked": asked, "sent": [],
              "answers": {}, "failed": {}, "attempts": {}, "turns": 0, "cost": 0.0, "done": False, "summary": ""}
        cur["rebuttal"] = rb
        if not split:
            rb["done"] = True
            rb["summary"] = "no split question; no call made."
            _save(flow, cur, "rebutted")
            record.journal(flow, "Review rebuttal round %d: no split question; no call made." % n)
            return rb
        _save(flow, cur, "rebutting")

    entries = {str(e["name"]): e for e in common.reviewers("review")}
    specs: Dict[str, CallSpec] = {}
    for name, fids in rb["asked"].items():
        if name in rb["answers"] or name in rb["failed"]:
            continue
        if name not in entries:
            rb["failed"][name] = ABSENT_ROSTER
            continue
        try:
            text = _rebuttal_prompt(ctx, entries[name], name, fids, qs, by_id)
            specs[name] = CallSpec(role="review_rebuttal", prompt=text, schema=schemas.BY_ROLE["review_rebuttal"],
                                   cwd=ctx.worktree, tools=(), allowed_tools=(), label="rebuttal:%s" % name)
        except Exception as exc:  # noqa: BLE001 - one expert's prompt failure does not end the round
            rb["failed"][name] = ABSENT_PROMPT
            record.journal(flow, "Review rebuttal round %d: %s's request could not be prepared (%s)."
                           % (n, name, " ".join(str(exc).split())[:300]))
    rb["sent"] = sorted(set(rb["sent"]) | set(specs))
    _save(flow, cur, "rebutting")

    stopped: List[Tuple[str, FlowStop]] = []
    attempts: Dict[str, int] = rb["attempts"]
    if specs:
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
            futures = {pool.submit(heal.call, ctx, spec): name for name, spec in specs.items()}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    result = future.result()
                except FlowStop as exc:
                    rb["turns"] += int(getattr(exc, "turns", 0) or 0)
                    rb["cost"] += float(getattr(exc, "cost_usd", 0.0) or 0.0)
                    stopped.append((name, exc))
                    if not exc.resumable:
                        rb["failed"][name] = ABSENT_CALL
                    elif counts_as_attempt(exc):
                        attempts[name] = attempts.get(name, 0) + 1
                        if attempts[name] >= MAX_RESUMABLE_ATTEMPTS:
                            rb["failed"][name] = ABSENT_CALL
                    _save(flow, cur, "rebutting")
                    continue
                except Exception as exc:  # noqa: BLE001 - one expert's failure does not end the round
                    rb["failed"][name] = ABSENT_CALL
                    record.journal(flow, "Review rebuttal round %d: %s's call raised (%s)."
                                   % (n, name, " ".join(str(exc).split())[:300]))
                    _save(flow, cur, "rebutting")
                    continue
                rb["turns"] += result.num_turns
                rb["cost"] += result.cost_usd
                if not (result.ok and isinstance(result.output, dict)):
                    rb["failed"][name] = ABSENT_NO_OUTPUT
                else:
                    # Kept even with no usable position, so its dropped positions are journaled (also after a resume).
                    rb["answers"][name] = result.output
                    if not any(_usable_position(p, rb["asked"].get(name) or [])
                               for p in result.output.get("positions") or []):
                        rb["failed"][name] = ABSENT_NO_POSITIONS
                _save(flow, cur, "rebutting")

    for name, stop_err in stopped:
        record.journal(flow, "Review rebuttal round %d: %s's call stopped (%s, attempt %d)%s."
                       % (n, name, stop_err.cls, attempts.get(name, 0),
                          "; marked absent" if name in rb["failed"] else "; will retry on resume"))
    retry = [stop_err for name, stop_err in stopped if name not in rb["failed"]]
    if retry:
        raise retry[0]

    rb["done"] = True
    dropped: List[str] = []
    for fid in rb["split"]:
        questions.rebuttal_views(cast(Dict[str, Any], qs[fid]), _positions_for(rb, fid), _failed_by_key(rb["failed"]),
                                 dropped)
    for seat, reply in rb["answers"].items():
        for pos in reply.get("positions") or []:
            if not _usable_position(pos, rb["asked"].get(seat) or []):
                qid = pos.get("question_id") if isinstance(pos, dict) else None
                dropped.append("%s's position on `%s` (not a question this expert was asked, or no reason given)"
                               % (seat, str(qid).replace("`", "'")))
    rview = _rebutted_map(rb, qs)
    moved: List[str] = []
    withdrawn: List[str] = []
    for fid in rb["split"]:
        for v in rview.get(fid) or []:
            label = "%s (`%s`)" % (v.get("expert"), fid)
            if v.get("stance") == "moved":
                moved.append(label)
            elif v.get("absent_reason") == ABSENT_WITHDRAWN:
                withdrawn.append(label)
    skipped = sum(1 for c in rb["failed"].values() if c in ABSENT_SKIPS)
    made = len(set(rb["sent"]) | set(rb["answers"]))
    unanswered = len(_unanswered_seats(rb, rview))
    rb["summary"] = ("%d split, %d unanimous; %d call(s) made, %d not answered, %d skipped, %d turns, $%.4f; "
                     "moved: %s; withdrawn: %s." % (
                         len(rb["split"]), len(rb["unanimous"]), made, len(rb["failed"]) - skipped + unanswered,
                         skipped, rb["turns"], rb["cost"], ", ".join(moved) or "none", ", ".join(withdrawn) or "none"))
    _save(flow, cur, "rebutted")
    record.journal(flow, "Review rebuttal round %d: %s" % (n, rb["summary"]))
    for line in dropped:
        record.journal(flow, "Review rebuttal round %d: dropped %s." % (n, line))
    return rb


def _apply_answers(ctx: Ctx, cur: Doc, triage: Doc, answers: Dict[str, Answer], by_id: Dict[str, Doc],
                   groups: Optional[Dict[str, List[str]]] = None) -> Tuple[Doc, List[str]]:
    """
    Move each needs_you item by its answer: `fix` to doing_it, anything else to deferred. `file_it` on a
    deferral card files the issue first, and the deferred reason carries its number. One answer covers
    every finding in its card's group (a card with no group covers itself). `split` decides nothing: the
    card's findings stay in needs_you. Only a card that covers more than one finding can be split. Each answer
    is stored before the item is moved, and deferred items are added before removing from needs_you, so a crash
    does not lose an item. Returns (answers stored per finding, split card ids).
    """
    if groups is None:
        groups = review_merge.identity([str(i["finding_id"]) for i in triage["needs_you"]])
    stored: Doc = {}
    split: List[str] = []
    for cid, a in answers.items():
        if a.option_id == questions.SPLIT_OPTION and len(groups.get(cid, [cid])) > 1:
            split.append(cid)
            continue
        for fid in groups.get(cid, [cid]):
            item = next((i for i in triage["needs_you"] if str(i["finding_id"]) == fid), None)
            if item is None:
                continue
            f = by_id[fid]
            stored[fid] = {"option_id": a.option_id, "text": a.text, "source": a.source, "card": cid}
            if any(str(x.get("finding_id")) == fid for x in triage["doing_it"] + triage["deferred"]):
                # A crash after the item reached its bucket but before it left needs_you: do not add it (or file
                # its issue) a second time, only finish the move.
                triage["needs_you"].remove(item)
                continue
            if a.option_id == "fix":
                note = _fix_text(f)
                if a.source == "human" and a.text.strip() and a.text.strip() != "Fix it":
                    note += " Human note: %s" % a.text.strip()
                triage["doing_it"].append({"finding_id": fid, "fix": note,
                                           "files": _named_files(item, f) or [str(f.get("file") or "")]})
            elif a.option_id == "file_it" and item.get("deferral"):
                triage["deferred"].append({"finding_id": fid, "reason": _file_deferral(ctx, cur, item, f),
                                           "kind": (item["deferral"] or {}).get("kind") or "beyond_ticket"})
            else:
                triage["deferred"].append({"finding_id": fid,
                                           "reason": "you answered: %s" % (a.text or a.option_id)})
            # Save the item in its destination bucket durably before removing from needs_you, so a crash does not
            # lose it
            _save(ctx.flow, cur, "filing")
            triage["needs_you"].remove(item)
    return stored, split


# ---------------------------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------------------------

def _bucket_map(triage: Doc) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for b in BUCKETS:
        for item in triage.get(b) or []:
            out.setdefault(str(item.get("finding_id")), b)
    return out


def _sections(rnd: Doc, lens_count: int, promoted: List[str], last: bool) -> List[Tuple[str, str]]:
    triage = rnd["triage"]
    sweep = rnd.get("sweep") or {}
    with_cands = sorted(k for k, v in sweep.items() if v)
    size = rnd.get("size") or {}
    if not size.get("small"):
        how = "%d lenses swept by scouts." % lens_count
    elif rnd["round"] == 0:
        how = ("%d lenses swept by scouts. The diff is small (%d changed lines, %d or fewer), so beyond the always-on "
               "reviewers only the %d lenses with the most candidates got a full reviewer; the other lenses' scout notes "
               "went to the verifier as findings." % (lens_count, size.get("lines", 0), config.LIGHT_DIFF_LINES, SMALL_PANEL))
        how += (" " + light_path.summary_line(size.get("lines", 0))) if size.get("light") else ""
    else:
        how = ("no scout sweep. This follow-up diff is small (%d changed lines, %d or fewer), so only the always-on "
               "reviewers read it." % (size.get("lines", 0), SMALL_DIFF_LINES))
    out: List[Tuple[str, str]] = [
        ("Round %d: what was reviewed" % rnd["round"], "Diff %s..%s; %s%s" % (
            rnd["from"][:10], rnd["to"][:10], how,
            (" The diff was too long to show whole; these files were not in it, and reviewers were told to read "
             "them: %s." % ", ".join(size["not_inline"])) if size.get("not_inline") else "")),
        ("Round %d: lenses with candidates" % rnd["round"], ", ".join(with_cands) or "none"),
        ("Round %d: promoted to a full reviewer" % rnd["round"], ", ".join(promoted) or "none"),
    ]
    ns = rnd.get("north_star_blind") or {}
    raised = {str(lens) for lens, _ in ns.get("raised") or []}
    ns_lines = ["North Star Nick reviewed with the %s lens blind (%s)%s" % (
        lens, reason, "; raised after two failed attempts" if str(lens) in raised else "")
        for lens, reason in ns.get("lenses") or []]
    if ns.get("snapshot"):
        ns_lines.append("North Star Nick reviewed with the open issues and pull requests snapshot blind (%s)"
                        % ns["snapshot"])
    if ns_lines:
        out.append(("Round %d: North Star" % rnd["round"], "\n".join(ns_lines)))
    lines = ["- %s [%s, %s] %s:%s %s (%s)%s%s" % (
        f["id"], f.get("severity"), f.get("status"), f.get("file"), f.get("line", ""), f.get("title"),
        f.get("lens"), (". %s" % f["challenge"]) if f.get("challenge") else "",
        (" (%s%s)" % (review_dedupe.SUFFIX, ", ".join(f["merged"]))) if f.get("merged") else "") for f in rnd["findings"]]
    head = review_dedupe.count_text(rnd)
    out.append(("Round %d: findings" % rnd["round"], (head + "\n" if head else "") + ("\n".join(lines) or "none")))
    st = rnd.get("stances")
    if isinstance(st, dict):
        out.append(("Round %d: stance pass" % rnd["round"],
                    "%d seat(s); %d answered, %d not answering; turns: %d; cost_usd: %.4f." % (
                        len(st.get("seats") or []), len(st.get("answers") or {}), len(st.get("failed") or {}),
                        st.get("turns") or 0, float(st.get("cost_usd") or 0.0))))
    rb = rnd.get("rebuttal")
    if isinstance(rb, dict) and rb.get("summary"):
        out.append(("Round %d: rebuttal" % rnd["round"], str(rb["summary"])))
    for b in BUCKETS:
        items = triage.get(b) or []
        text = "\n".join("- %s: %s" % (i.get("finding_id"), i.get("fix") or i.get("reason") or i.get("command") or "")
                         for i in items) or "none"
        out.append(("Round %d: %s" % (rnd["round"], b.replace("_", " ")), text))
    if last and triage.get("doing_it"):
        out.append(("Round %d: last round" % rnd["round"], "This was the last review round; these fixes are made "
                    "and then go to the merge gate without another review."))
    out.append(("Round %d: gut check" % rnd["round"], str(rnd.get("gut_check") or "none")))
    ms = rnd["measurements"]
    out.append(("Round %d: measurements" % rnd["round"], "\n".join(
        "- %s: `%s` %s" % (m["finding_id"], m["command"],
                          ("exit %s" % m["exit_code"]) if m["ran"] else "not run (listed at the merge gate)")
        for m in ms) or "none"))
    ans = rnd["answers"]
    out.append(("Round %d: questions and answers" % rnd["round"], "\n".join(
        "- %s: %s (%s)" % (k, v["text"], v["source"]) for k, v in ans.items()) or "none"))
    before = int(rnd.get("cards_before_merge") or 0)
    if before:
        lines = ["%d findings needed you; they were asked as %d cards." % (before, int(rnd.get("cards_after_merge") or 0))]
        lines += ["- %s covers %s" % (cid, ", ".join(ids)) for cid, ids in (rnd.get("groups") or {}).items()
                  if len(ids) >= 2]
        lines += ["- %s was split at your request" % cid for cid in rnd.get("split") or []]
        text = "\n".join(lines)
    else:
        text = "none"
    out.append(("Round %d: cards asked" % rnd["round"], text))
    return out


def _finish(ctx: Ctx, cur: Doc, lens_count: int, last: bool) -> StageResult:
    flow = ctx.flow
    triage = cur["triage"]
    buckets = _bucket_map(triage)
    findings = []
    for f in cur["findings"]:
        g = dict(f)
        if str(f["id"]) in buckets:
            g["bucket"] = buckets[str(f["id"])]
        findings.append(g)
    rnd: Doc = {"round": cur["round"], "from": cur["from"], "to": cur["to"], "findings": findings,
                "triage": triage, "measurements": cur.get("measurements", []), **review_dedupe.record_fields(cur),
                "gut_check": triage.get("gut_check", ""), "answers": cur.get("answers", {}),
                "sweep": cur.get("sweep", {}), "promoted": list(cur.get("promoted") or []), "last_round": last,
                "size": dict(cur.get("size") or {}), "groups": dict(cur.get("groups") or {}),
                "cards_before_merge": int(cur.get("cards_before_merge") or 0),
                "cards_after_merge": int(cur.get("cards_after_merge") or 0), "split": list(cur.get("split") or []),
                "split_groups": dict(cur.get("split_groups") or {}),
                "north_star_blind": dict(cur.get("north_star_blind") or {}), "filed": dict(cur.get("filed") or {})}
    if "stances" in cur:
        rnd["stances"] = cur["stances"]
    if "rebuttal" in cur:
        rnd["rebuttal"] = cur["rebuttal"]
    data = dict(flow.data(STAGE))
    data["rounds"] = list(data.get("rounds") or []) + [rnd]
    data.pop("current", None)
    data["phase"] = "done"
    flow.set_data(STAGE, data)
    record.write_step_record(flow, STAGE, _sections(rnd, lens_count, list(cur.get("promoted") or []), last))
    doing = len(triage.get("doing_it") or [])
    record.journal(flow, "Review round %d: %d findings (%d confirmed or to measure), %d to fix, %d for you, "
                         "%d to measure, %d deferred%s." % (
                             rnd["round"], len(findings), len([f for f in findings if f.get("status") != "refuted"]),
                             doing, len(triage.get("needs_you") or []), len(triage.get("needs_measurement") or []),
                             len(triage.get("deferred") or []),
                             "; last round, so the fixes are not reviewed again" if last and doing else "")
                   + ((" You were asked %d cards for %d findings." % (rnd["cards_after_merge"], rnd["cards_before_merge"]))
                      if rnd["cards_before_merge"] > 0 else "")
                   + ((" " + review_dedupe.count_text(rnd) + ".") if review_dedupe.count_text(rnd) else ""))
    return StageResult("done", {"fix_needed": bool(doing or _unhandled_sendback(flow)), "last_round": last})


def _empty_round(ctx: Ctx, cur: Doc) -> StageResult:
    flow = ctx.flow
    rnd: Doc = {"round": cur["round"], "from": cur["from"], "to": cur["to"], "findings": [],
                "triage": {"doing_it": [], "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""},
                "measurements": [], "gut_check": "", "answers": {}, "sweep": {}, "last_round": False}
    data = dict(flow.data(STAGE))
    data["rounds"] = list(data.get("rounds") or []) + [rnd]
    data.pop("current", None)
    data["phase"] = "done"
    flow.set_data(STAGE, data)
    record.write_step_record(flow, STAGE, [("Round %d: what was reviewed" % cur["round"],
                                            "Nothing: the diff %s..%s is empty." % (cur["from"][:10], cur["to"][:10]))])
    record.journal(flow, "Review round %d: the diff was empty, so there was nothing to review." % cur["round"])
    return StageResult("done", {"fix_needed": _unhandled_sendback(flow)})


# ---------------------------------------------------------------------------------------------
# The stage
# ---------------------------------------------------------------------------------------------

_NS_SUBJECT_CAP = 6000


def _north_star_subject(ctx: Ctx) -> str:
    """The review subject for the scouts: the ticket, the goal, the units and interfaces, and the files this
    branch changed against the merge-base, so a rerun is asked about the change (r0-20, r0-31)."""
    plan = plan_interfaces.plan_of(ctx) or {}
    issue = ctx.flow.get("issue")
    lines = ["#%s %s" % (issue, str(ctx.flow.get("title") or "")), "", str(plan.get("goal") or "")]
    units = [u for u in plan.get("units") or [] if isinstance(u, dict)]
    if units:
        lines += ["", "Units:"]
        for u in units:
            files = ", ".join(str(f) for f in u.get("files") or [])
            lines.append("- %s: %s (files: %s)" % (u.get("id"), u.get("title"), files))
    interfaces = plan_interfaces.interfaces_text(plan).strip()
    if interfaces:
        lines += ["", "Interfaces:", interfaces]
    for key in ("nonGoals", "non_goals"):
        non_goals = plan.get(key)
        if isinstance(non_goals, list) and non_goals:
            lines += ["", "Non-goals:"] + ["- %s" % str(g) for g in non_goals]
            break
    mb = north_star.merge_base(ctx)
    changed = gitops.diff_names(ctx.worktree, mb) if mb else []
    if changed:
        lines += ["", "Files changed by this branch:"] + ["- %s" % f for f in changed]
    return "\n".join(lines)[:_NS_SUBJECT_CAP]


def _north_star_extra(ctx: Ctx, cur: Doc) -> str:
    """
    Nick's North Star text for this round. The scouts are reused from the plan stage, or rerun when the merge-base
    or the final plan changed (north_star.ensure). Records the blind and raised lenses in `cur`.
    """
    state = north_star.ensure(ctx, stage="review", subject=_north_star_subject(ctx))
    snap = north_star.current_snapshot(ctx, state)
    cur["north_star_blind"] = {
        "lenses": [[lens, reason] for lens, reason in north_star.blind_lenses(state)],
        "raised": [[lens, reason] for lens, reason in north_star.raised_lenses(state)],
        "snapshot": snap.blind,
    }
    return north_star.render(state, stage="review", snap=snap)


def round_change(ctx: Ctx, cur: Doc) -> Tuple[str, List[str]]:
    """
    The diff and file list one review round reads: the ticket's own change, never what a merge from
    the base branch brought in (gitops.own_change). Round 0 reads everything since the merge base;
    a later round reads what the branch did after the previous round's head (`cur["from"]`).
    A flow with no base branch on record keeps the plain three-dot diff of from...to.
    """
    frm, to = str(cur["from"]), str(cur["to"])
    base = str(ctx.flow.get("base") or ctx.cfg.base or "").strip()
    if not base:
        return gitops.diff(ctx.worktree, frm, to), gitops.diff_names(ctx.worktree, frm, to)
    since = frm if int(cur["round"]) > 0 else None
    return gitops.own_change(ctx.worktree, "origin/" + base, since, to)


def run(ctx: Ctx) -> StageResult:
    """
    Run one review round, or resume it. Returns done with info {"fix_needed", "last_round"}, or needs_human when
    needs_you questions wait for the human (re-enter after they are answered).
    """
    flow = ctx.flow
    data = flow.data(STAGE)
    rounds: List[Doc] = list(data.get("rounds") or [])
    cur: Optional[Doc] = data.get("current")
    if cur is None:
        n = len(rounds)
        frm = str(rounds[-1]["to"]) if rounds else str(flow.data("worktree").get("base_sha") or "")
        cur = {"round": n, "from": frm, "to": gitops.head_sha(ctx.worktree)}
        _save(flow, cur, "start")
    n = int(cur["round"])
    diff, files = round_change(ctx, cur)
    if not diff.strip():
        return _empty_round(ctx, cur)
    lenses = [e for e in common.reviewers("review") if str(e.get("name")) != CARL]

    # A small diff gets a smaller panel; a small follow-up diff skips the scouts too (the fix verifier has
    # ruled on each finding). Round 0 records the light-path decision once (light_path, #945).
    if "size" not in cur:
        lines = changed_lines(diff)
        cur["size"] = {"lines": lines, "small": light_path.small_panel(lines, n, SMALL_DIFF_LINES),
                       "not_inline": _cut_diff(diff)[1], **({"light": light_path.is_light(lines)} if n == 0 else {})}
    small, last = bool(cur["size"].get("small")), light_path.is_last_round(n, light_path.light_of(rounds, cur))
    if "sweep" not in cur:
        cur["sweep"] = {} if small and n > 0 else _sweep(ctx, lenses, diff, files)
        _save(flow, cur, "swept")
    if "findings" not in cur:
        cur["findings"], cur["promoted"] = _promote(ctx, n, lenses, cur["sweep"], diff, files, small,
                                                    {NICK: lambda: _north_star_extra(ctx, cur)})
        _save(flow, cur, "promoted")
    findings: List[Doc] = cur["findings"]
    if "carl" not in cur and cur.get("phase") not in ("verified", "triaged", "waiting_answers", "answered", "measured"):
        d, dupes = _carl(ctx, n, findings, diff, files)
        cur["carl"] = {"disputed": d, "ran": True, "duplicates": dupes}
        cur["promoted"] = list(cur.get("promoted") or []) + [CARL + CARL_AFTER_SUFFIX]
        _save(flow, cur, "carl")
    if "raw_count" not in cur and "verified" not in cur:
        cur["raw_count"], cur["findings"] = len(findings), review_dedupe.collapse(
            findings, (cur.get("carl") or {}).get("duplicates"))
        findings = cur["findings"]
        _save(flow, cur, "merged")
    if "verified" not in cur:
        if findings:
            _verify(ctx, findings, diff, files)
        cur["verified"] = True
        _save(flow, cur, "verified")
    by_id = {str(f["id"]): f for f in findings}
    if "triage" not in cur:  # kept out of cur until carded, so a stop while filing re-triages; filed records dedupe
        t = _triage(ctx, n, findings, last) if [f for f in findings if f.get("status") != "refuted"] else {
            "doing_it": [], "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
        cur["answers"] = {}
        _spec_test_items(ctx, t, by_id)
        done = review_route.settle(ctx, cur, t, by_id, files, lambda phase: _save(flow, cur, phase))
        _deferral_cards(t, {k: v for k, v in by_id.items() if k not in done},
                        [str(g) for g in (ctx.flow.data("plan").get("plan") or {}).get("non_goals") or []])
        cur["triage"] = t
        _save(flow, cur, "triaged")
    triage: Doc = cur["triage"]

    if triage["needs_you"] and not cur.get("asked"):
        views: Optional[Dict[str, List[Doc]]] = None
        rebutted: Optional[Dict[str, List[Doc]]] = None
        if ctx.cfg.questions_panel_stances:
            st = cur.get("stances")
            if not (isinstance(st, dict) and st.get("complete")):
                _stances(ctx, cur, triage, by_id)
            views = _stance_view_map(cur, triage, by_id)
            rb = _rebuttal(ctx, cur, triage, by_id, views)
            rebutted = _rebutted_map(rb, _stance_questions(triage, by_id, views))
        auto, waiting, groups = _ask(ctx, n, triage, by_id, views, rebutted=rebutted)
        cur["asked"] = True
        cur["groups"] = groups
        cur["cards_before_merge"] = len(triage["needs_you"])
        cur["cards_after_merge"] = len(groups)
        if waiting:
            _save(flow, cur, "waiting_answers")
            return StageResult("needs_human")
        cur["answers"] = _apply_answers(ctx, cur, triage, auto, by_id, groups)[0]
        _save(flow, cur, "answered")
    elif triage["needs_you"] and cur.get("asked"):
        pending = [str(i["finding_id"]) for i in triage["needs_you"]]
        groups = cur.get("groups") or review_merge.identity(pending)
        if "cards_before_merge" not in cur:
            cur["cards_before_merge"] = cur["cards_after_merge"] = len(pending)
        if not cur.get("split_pending"):
            taken = questions.take_answers(ctx, STAGE)
            stored, split = _apply_answers(ctx, cur, triage, taken, by_id, groups)
            cur["answers"] = {**cur.get("answers", {}), **stored}
            if split:
                regrouped: Dict[str, List[str]] = {}
                for cid, members in groups.items():
                    if cid in split:
                        regrouped.update({m: [m] for m in members})
                        cur["cards_after_merge"] = int(cur["cards_after_merge"]) + len(members) - 1
                    else:
                        regrouped[cid] = members
                cur["groups"] = regrouped
                cur["split"] = list(cur.get("split") or []) + split
                cur["split_groups"] = {**(cur.get("split_groups") or {}),
                                       **{cid: list(groups[cid]) for cid in split if cid in groups}}
                # Saved before the re-ask: the batch is already consumed, so a stop during the re-ask
                # must not lose the answers just applied or the findings waiting to be asked again.
                cur["split_pending"] = True
                _save(flow, cur, "split")
        if cur.get("split_pending"):
            views = _card_views(cur, triage, by_id)
            rebutted = _card_rebutted(cur, triage, by_id, views) if views is not None else None
            auto, waiting, _ = _ask(ctx, n, triage, by_id, views, merge=False, rebutted=rebutted)
            cur.pop("split_pending", None)
            if waiting:
                _save(flow, cur, "waiting_answers")
                return StageResult("needs_human")
            cur["answers"] = {**cur["answers"],
                              **_apply_answers(ctx, cur, triage, auto, by_id, cur.get("groups") or groups)[0]}
        _save(flow, cur, "answered")

    if "measurements" not in cur:
        cur["measurements"] = [_run_measurement(ctx, item) for item in triage["needs_measurement"]]
        _save(flow, cur, "measured")
    return _finish(ctx, cur, len(lenses), last)


# ---------------------------------------------------------------------------------------------
# Readers for the fix stage and the merge gate
# ---------------------------------------------------------------------------------------------

def _fixed_ids(flow: FlowDir) -> Set[str]:
    out: Set[str] = set()
    for r in flow.data("fix").get("rounds") or []:
        out.update(str(i) for i in r.get("fixed") or [])
    return out


def open_findings(flow: FlowDir) -> List[Doc]:
    """
    Findings still unresolved across all finished review rounds. Each is the finding dict (id, lens, file,
    line, severity, title, detail, suggestion, status, evidence, bucket) plus:
      "round": the review round that found it,
      "reason": why it is open: "not fixed" (a doing_it item no fix round fixed) or "measurement not run"
        (a needs_measurement item the driver could not or did not run, with "command" and "confirms_if" set).
    Deferred findings, refuted findings, fixed findings and measurements that ran are not open.
    """
    fixed = _fixed_ids(flow)
    out: List[Doc] = []
    for rnd in flow.data(STAGE).get("rounds") or []:
        ran = {str(m.get("finding_id")): m for m in rnd.get("measurements") or [] if m.get("ran")}
        measure = {str(i.get("finding_id")): i for i in rnd.get("triage", {}).get("needs_measurement") or []}
        for f in rnd.get("findings") or []:
            fid, bucket = str(f["id"]), f.get("bucket")
            g = dict(f)
            g["round"] = rnd["round"]
            if bucket == "doing_it" and fid not in fixed:
                g["reason"] = "not fixed"
            elif bucket == "needs_measurement" and fid not in ran:
                g["reason"] = "measurement not run"
                g["command"] = str(measure.get(fid, {}).get("command") or g.get("command") or "")
                g["confirms_if"] = str(measure.get(fid, {}).get("confirms_if") or "")
            else:
                continue
            out.append(g)
    return out


def summary(flow: FlowDir) -> Doc:
    """
    Counts across all finished rounds:
      {"rounds": n, "findings": non-refuted total, "refuted": n, "fixed": doing_it findings a fix round
       fixed, "open": len(open_findings), "deferred": n, "needs_measurement": n found,
       "measurements_not_run": n, "needs_you_pending": 0}
    "needs_you_pending" is always 0 once a round is finished (every needs_you item is answered).
    """
    rounds = flow.data(STAGE).get("rounds") or []
    fixed = _fixed_ids(flow)
    live = [f for r in rounds for f in r.get("findings") or [] if f.get("status") != "refuted"]
    refuted = [f for r in rounds for f in r.get("findings") or [] if f.get("status") == "refuted"]
    opened = open_findings(flow)
    return {
        "rounds": len(rounds),
        "findings": len(live),
        "refuted": len(refuted),
        "fixed": len([f for f in live if f.get("bucket") == "doing_it" and str(f["id"]) in fixed]),
        "open": len(opened),
        "deferred": len([f for f in live if f.get("bucket") == "deferred"]),
        "needs_measurement": len([f for f in live if f.get("bucket") == "needs_measurement"]),
        "measurements_not_run": len([f for f in opened if f.get("reason") == "measurement not run"]),
        "needs_you_pending": 0,
    }
