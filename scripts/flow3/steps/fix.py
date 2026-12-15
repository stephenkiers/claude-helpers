"""
The fix stage (PLAN.md section 7.6).

Input: the latest review round's `doing_it` findings that no earlier fix round fixed (the last review
round's too: its fix round is not reviewed again, the flow goes on to ship), plus unhandled
send-back notes from the merge gate. Findings that share a file are fixed together as one unit; a finding
with no file is a unit of its own with no file limit (protected paths still hold). Send-back notes become
one more unit with no file limit, because a human's free-text note rarely names files reliably.

Each unit is one `fixer` write call through work.run_unit_checked. The fast check runs once per attempt,
after that attempt's last unit (healed by the fixer rounds in work.check_fixer), or after every unit when
the repo sets `check.per_unit`. The once-per-attempt check is followed by the flow's spec tests run alone
(work.check_spec_tests), so `check.fast` may be a cheap lint and type check.

A finding that names some of the flow's own spec tests releases those files to its unit's fixer (#1067),
whether or not it also names source files; a path the repo's flow.yaml protects is never released. Unless
the human answered `fix` on it, the release is automatic: once the fixer is done, a released file whose edit
would weaken the test (spec_weaken.weakened) is put back and the finding is left open with that reason.

A fixer that reports it is blocked is not retried: its finding is left
open for the merge gate with the fixer's own reason. Then ONE read-only `fix_verify` call rules on every
finding. Findings it does not call addressed get one more round (units rebuilt from just those, then one
more verify). A finding still unaddressed is left out of `fixed`, which is what review.open_findings reads
to list it at the merge gate.

Done carries {"after_last_review": bool}: true when the review round it fixed was the last one (its
`last_round`) and no send-back drove this fix, so the driver ships instead of reviewing again (#945).

The stage writes data.fix = {"rounds": [{review_round, fixed, open, head}]}, one entry per run. Its
working state lives in data.fix_progress, which is empty between runs, so a resumed run does not redo a
finished unit or a finished verify.
"""

import dataclasses
import json
import posixpath
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

from scripts.flow3 import gitops, heal, plan_interfaces, prompts, questions, record, schemas, spec_weaken, voice
from scripts.flow3.context import Ctx
from scripts.flow3.steps import implement as implement_stage
from scripts.flow3.steps import review as review_stage
from scripts.flow3.steps import work
from scripts.flow3.types import CallResult, CallSpec, FlowStop, StageResult

STAGE = "fix"
PROGRESS = "fix_progress"
SENDBACK_UNIT = "sendback"
MAX_ATTEMPTS = 2
MAX_QUESTION_ROUNDS = 3

Doc = Dict[str, Any]


# -- reading what to fix ----------------------------------------------------------------------

def fixed_ids(ctx: Ctx) -> List[str]:
    """Finding ids an earlier fix round fixed."""
    out: List[str] = []
    for r in ctx.flow.data(STAGE).get("rounds") or []:
        out.extend(str(i) for i in r.get("fixed") or [])
    return out


def _norm_path(p: Any) -> str:
    """A repo-relative path in one form: forward slashes, normalised, no leading './'."""
    s = posixpath.normpath(str(p).strip().replace("\\", "/"))
    return s[2:] if s.startswith("./") else s


def _clean_files(files: Any) -> List[str]:
    out: List[str] = []
    for f in files or []:
        s = _norm_path(f) if str(f).strip() else ""
        if s and s not in out:
            out.append(s)
    return out


_PATH_IN_TEXT = re.compile(r"[A-Za-z0-9_./-]+\.[A-Za-z0-9]+")


def _text_files(ctx: Ctx, text: str) -> List[str]:
    """Repo files the finding's text names (an existing file in the worktree, by its repo-relative path)."""
    out: List[str] = []
    for token in _PATH_IN_TEXT.findall(text):
        path = _norm_path(token.rstrip("."))
        if (not path.startswith(("/", "../")) and path not in out
                and (Path(ctx.worktree) / path).is_file()):
            out.append(path)
    return out


def candidates(ctx: Ctx, all_rounds: bool = False) -> Tuple[int, List[Doc], List[str]]:
    """
    The latest review round's number and its doing_it findings not yet fixed, as items:
    {id, title, detail, file, line, severity, fix, files}. `fix` and `files` come from the triage item
    (what review stored), falling back to the finding's own suggestion and file.
    `all_rounds` (the merge gate's "finish": #1176) takes every review round's open doing-it findings, not
    only the latest round's.
    """
    rounds = ctx.flow.data("review").get("rounds") or []
    if not rounds:
        return 0, [], []
    done = set(fixed_ids(ctx))
    items: List[Doc] = []
    blocked: List[str] = []
    seen: set = set()
    for rnd in (reversed(rounds) if all_rounds else [rounds[-1]]):
        triage_items = {str(i.get("finding_id")): i for i in (rnd.get("triage") or {}).get("doing_it") or []
                        if isinstance(i, dict)}
        # Every round, the last review round included, takes all its doing-it findings.
        human_fix = set(review_stage.human_fix_ids(rnd))
        for f in rnd.get("findings") or []:
            fid = str(f.get("id"))
            if f.get("bucket") != "doing_it" or fid in done or fid in seen:
                continue
            seen.add(fid)
            t = triage_items.get(fid, {})
            named = _clean_files(t.get("files")) or _clean_files([f.get("file")])
            # A protected path is never a fixer's to change, except this flow's own spec tests the finding names
            # (spec_weaken.release_for): released for its unit only, automatically unless the human answered `fix`,
            # and never a path the repo's flow.yaml protects. A finding left with no file to edit stays open.
            guarded = work.protected_paths(ctx)
            spec = {_norm_path(x) for x in ctx.flow.get("protected") or [] if str(x).strip()}
            release, auto = spec_weaken.release_for(
                named, spec, lambda x: gitops.match_protected(x, list(ctx.cfg.protected_paths)), fid in human_fix)
            files = [x for x in named if x in release or not gitops.match_protected(x, guarded)]
            if named and not files:
                blocked.append(fid)
                continue
            # A file the finding's own text names as part of the fix may be edited too (#767): a finding filed
            # against one file whose fix lies in another was otherwise blocked by the fixer's file list.
            fix_text = str(t.get("fix") or f.get("suggestion") or "")
            for extra in _text_files(ctx, " ".join([str(f.get("title") or ""), str(f.get("detail") or ""), fix_text])):
                if files and extra not in files and not gitops.match_protected(extra, guarded):
                    files.append(extra)
            items.append({"id": fid, "title": str(f.get("title") or ""), "detail": str(f.get("detail") or ""),
                          "file": str(f.get("file") or ""), "line": f.get("line"),
                          "severity": str(f.get("severity") or ""),
                          "fix": str(t.get("fix") or f.get("suggestion") or ""), "files": files, "release": release,
                          "auto_release": auto})
    return int(rounds[-1].get("round", len(rounds) - 1)), items, blocked


def group_units(items: List[Doc], prefix: str) -> List[Doc]:
    """
    Fix units: findings that touch a common file go together (transitively); a finding with no file is its
    own unit with files []. Unit order follows the first finding in each group.
    """
    groups: List[Doc] = []
    for item in items:
        files = list(item["files"])
        if not files:
            groups.append({"files": [], "items": [item]})
            continue
        hits = [g for g in groups if g["files"] and set(g["files"]) & set(files)]
        if not hits:
            groups.append({"files": files, "items": [item]})
            continue
        first = hits[0]
        for other in hits[1:]:
            first["files"].extend(f for f in other["files"] if f not in first["files"])
            first["items"].extend(other["items"])
            groups.remove(other)
        first["files"].extend(f for f in files if f not in first["files"])
        first["items"].append(item)
    return [{"id": "%s-%d" % (prefix, n), "files": g["files"], "ids": [i["id"] for i in g["items"]],
             "release": sorted({r for i in g["items"] for r in i.get("release") or []}),
             "auto_release": sorted({r for i in g["items"] for r in i.get("auto_release") or []})}
            for n, g in enumerate(groups, 1)]


# -- the stage --------------------------------------------------------------------------------

def _item_text(item: Doc, note: str) -> str:
    where = item["file"] + (":%s" % item["line"] if item.get("line") else "") if item["file"] else "(no file)"
    rows = ["- Finding %s [%s] %s at %s" % (item["id"], item.get("severity"), item["title"], where),
            "  Problem: %s" % item["detail"], "  Fix: %s" % item["fix"]]
    if note:
        rows.append("  An earlier attempt did not fix this. The checker said: %s" % note)
    return "\n".join(rows)


class _Stage:
    def __init__(self, ctx: Ctx, p: Doc) -> None:
        self.ctx = ctx
        self.wt = ctx.worktree
        self.p = p

    def save(self) -> None:
        # All release keys (work.RELEASE_KEYS), including the resume release's role, come only from the stored
        # record, which work.set_released writes. Whatever release keys this stage's in-memory progress holds
        # are dropped here, so a stale copy never overwrites the stored release.
        stored = self.ctx.flow.data(PROGRESS)
        base = {k: v for k, v in self.p.items() if k not in work.RELEASE_KEYS}
        kept: Dict[str, Any] = {"released": list(stored.get("released") or [])}
        for k in work.RELEASE_KEYS:
            if k != "released" and stored.get(k) is not None:
                kept[k] = stored.get(k)
        self.ctx.flow.set_data(PROGRESS, {**base, **kept})

    def _release(self, paths: List[str]) -> None:
        """Set (or, with []), end the spec-test release. Written at once so protected_paths sees it."""
        work.set_released(self.ctx.flow, paths)

    def log(self, text: str) -> None:
        self.p["log"].append(text)

    # -- units ------------------------------------------------------------------------------

    def units(self) -> List[Doc]:
        p = self.p
        out = group_units([p["items"][i] for i in p["todo"]], "a%d" % p["attempt"])
        if p["sendback"] and p["attempt"] == 1:
            out.append({"id": SENDBACK_UNIT, "files": [], "ids": []})
        return out

    def prompt(self, unit: Doc) -> str:
        p = self.p
        if unit["id"] == SENDBACK_UNIT:
            body = ("- Notes from the human reviewing this change before merge. Act on them:\n%s"
                    % work.cap(p["sendback"], 8000))
        else:
            body = "\n".join(_item_text(p["items"][i], p["evidence"].get(i, "") if p["attempt"] > 1 else "")
                             for i in unit["ids"])
        allowed = work.list_text(unit["files"], "Any file except the protected paths below.")
        return prompts.render("fix_unit", items=body, allowed=allowed,
                              protected=work.list_text(work.protected_paths(self.ctx, role="fixer")),
                              interfaces=plan_interfaces.interfaces_text(plan_interfaces.plan_of(self.ctx)),
                              directions=voice.directions_text(self.ctx.flow))

    def run_unit(self, unit: Doc) -> bool:
        """Run one unit. True when the stage parked for the human."""
        uid = str(unit["id"])
        # Spec test files released for this unit's findings (spec_weaken.release_for) stop being protected while the
        # unit's fixer runs (work.protected_paths reads this). The release ends when the unit ends, on every
        # exit except a park: the finally below clears it, so a stop or a crash cannot leave it set.
        released = list(unit.get("release") or [])
        auto = list(unit.get("auto_release") or [])
        if released:
            self.log("Fix %s may edit spec test file(s) released %s: %s." % (
                uid, "automatically" if auto else "by the human", ", ".join(released)))
        self._release(released)
        parked = False
        try:
            parked = self._run_unit_body(unit, uid)
        finally:
            if not parked:
                self._release([])
        return parked

    def _run_unit_body(self, unit: Doc, uid: str) -> bool:
        ctx, p = self.ctx, self.p
        u = p["units"].setdefault(uid, {"asked": 0})
        try:
            result = self._work_unit(unit, u)
        except heal.UnitUnfinished as stop:
            # A fixer that could not finish is not a stop: its work so far is committed, the
            # verifier rules on each finding, and what it left stays open for the merge gate.
            left = "; ".join(stop.remaining) or "(not stated)"
            self.log("Fix %s was left unfinished. Left: %s" % (uid, left))
            ctx.flow.event("heal", cls="unit-shortfall", action="fix left open for the merge gate", unit=uid)
            p["pending"] = {}
            self._release([])  # the unit's fixer is done: its check fixer must not edit released files
            if ctx.cfg.check_per_unit:
                work.check_unit(ctx, unit["files"])
            u["unfinished"] = True
            summary = "unfinished: " + left
        except heal.Blocked as stop:
            # The fixer said what it needs and that it cannot get it. Nothing is retried; the
            # finding stays open and the merge gate shows the fixer's reason.
            self.log("Fix %s was not finished: %s" % (uid, stop.reason))
            ctx.flow.event("heal", cls="blocked", action="fix left open for the merge gate", unit=uid,
                           needs=stop.needs)
            p["pending"] = {}
            u["unfinished"] = True
            summary = "blocked: " + stop.reason
        else:
            if result is None:
                return True
            summary = str((result.output or {}).get("summary") or "")
        self._release([])
        self.guard_spec(unit, u)
        head = gitops.head_sha(self.wt)
        u["done"] = True
        u["commit"] = head if head != u.get("base") else None
        u["summary"] = summary
        p["phase"] = "units"
        if uid == SENDBACK_UNIT:
            ctx.flow.set_data("sendback", {"notes": p["sendback"], "handled": True})
            p["sendback_done"] = True
        self.save()
        return False

    def guard_spec(self, unit: Doc, u: Doc) -> None:
        """
        Check each automatically released spec test file once the unit's fixer is done. An edit that would
        weaken the test (spec_weaken.weakened) is put back to the file's content at the unit's start, keeping
        the unit's other edits, and the unit's findings on that file are left open with the reason.
        """
        base, p = str(u.get("base") or ""), self.p
        for path in unit.get("auto_release") or [] if base else []:
            before = gitops.git(["show", "%s:%s" % (base, path)], self.wt, check=False)
            f = Path(self.wt) / path
            after = f.read_text(errors="replace") if f.is_file() else ""
            if before.strip() == after.strip():
                continue
            reasons = spec_weaken.weakened(before, after, path)
            if not reasons:
                p.setdefault("auto_edited", []).append(path)
                self.log("Fix %s edited spec test %s under an automatic release." % (unit["id"], path))
                continue
            gitops.git(["checkout", base, "--", path], self.wt)
            gitops.commit_all(self.wt, "flow3 #%d fix %s: put back spec test %s" % (self.ctx.issue, unit["id"], path),
                              paths=[path])
            why = "spec test edit reverted: it would weaken the test (%s)" % "; ".join(reasons)
            self.log("Fix %s: %s." % (unit["id"], why))
            for i in unit["ids"]:
                if path in p["items"][i].get("auto_release") or []:
                    p.setdefault("reverted", {})[i] = why

    def _work_unit(self, unit: Doc, u: Doc) -> Optional[CallResult]:
        """The fixer call, its question rounds and the check. None when the stage parked for the human."""
        ctx, p = self.ctx, self.p
        uid = str(unit["id"])
        prompt = self.prompt(unit)
        message = "flow3 #%d fix %s: %s" % (ctx.issue, uid, ", ".join(unit["ids"]) or "notes from the merge gate")
        pend = p["pending"]
        if pend.get("unit") == uid:
            implement_stage.check_revisit(STAGE, questions.peek_answers(ctx, STAGE))
            answers = questions.take_answers(ctx, STAGE)
            result, blocked = work.guard_blocked(
                work.resume_worker, ctx, "fixer", pend.get("session"), prompt,
                questions.answers_for_prompt(answers), unit["files"], message, "unit-%s-answers" % uid,
                done_when=lambda: work.unit_files_touched(ctx, unit["files"], str(u.get("base") or "")))
            if blocked:
                raise blocked
            result = cast(CallResult, result)
            p["pending"] = {}
        else:
            u["base"] = gitops.head_sha(self.wt)
            self.save()
            result = work.run_unit_checked(ctx, unit, "fixer", prompt, message, check=False)[0]
        while work.needs_answers(result):
            u["asked"] += 1
            if u["asked"] > MAX_QUESTION_ROUNDS:
                raise FlowStop("implement", "the fix for %s kept asking questions instead of finishing" % uid,
                               tried=["answered %d rounds of questions" % (u["asked"] - 1)])
            qs = [q for q in (result.output or {}).get("questions") or [] if isinstance(q, dict)]
            auto, cards = questions.resolve(ctx, STAGE, qs, owner={
                "unit": uid, "files": [str(f) for f in unit["files"]], "unit_ids": [uid]}, propose=True,
                repair=implement_stage.worker_repair(ctx, "fixer", result.session_id, prompt,
                                                     [str(f) for f in unit["files"]], message, "fix-unit-%s-repair" % uid))
            if cards:
                p["pending"] = {"unit": uid, "session": result.session_id}
                p["phase"] = "waiting_unit"
                self.save()
                return None
            result_new, blocked = work.guard_blocked(
                work.resume_worker, ctx, "fixer", result.session_id, prompt,
                questions.answers_for_prompt(auto), unit["files"], message, "unit-%s-answers" % uid,
                done_when=lambda: work.unit_files_touched(ctx, unit["files"], str(u.get("base") or "")))
            if blocked:
                raise blocked
            result = cast(CallResult, result_new)
        self._release([])  # the unit's fixer is finished: the per-unit check fixer must not see the release
        if ctx.cfg.check_per_unit:
            work.check_unit_or_blocked(ctx, unit["files"])  # a blocked fixer leaves the red for the merge gate
        return result

    def check_attempt(self, units: List[Doc]) -> None:
        """The one fast check for an attempt's units. A fixer for it may edit any of their files."""
        p = self.p
        attempt = str(p["attempt"])
        if self.ctx.cfg.check_per_unit or not units or attempt in p.setdefault("checked", []):
            return
        allowed: List[str] = []
        for unit in units:
            if not unit["files"]:  # a unit with no file limit: the fixer has none either
                allowed = []
                break
            allowed += [str(f) for f in unit["files"] if str(f) not in allowed]
        work.check_unit_or_blocked(self.ctx, allowed)  # a blocked fixer leaves the red for the merge gate
        work.check_spec_tests(self.ctx, allowed)  # the ticket's own tests, so check.fast need not run them
        p["checked"].append(attempt)
        self.save()

    # -- verify -----------------------------------------------------------------------------

    def verify(self, ids: List[str]) -> Dict[str, Tuple[bool, str]]:
        ctx, p = self.ctx, self.p
        diff = work.cap(gitops.git(["diff", p["start_head"], "HEAD"], self.wt))
        files = [f for f in gitops.git(["diff", "--name-only", p["start_head"], "HEAD"], self.wt).splitlines() if f]
        view = [{k: p["items"][i][k] for k in ("id", "title", "detail", "file", "line", "fix")} for i in ids]
        prompt = prompts.render("fix_verify", findings=json.dumps(view, indent=2),
                                files=work.list_text(files, "(the fixers changed no files)"), diff=diff or "(empty diff)")
        spec = CallSpec(role="fix_verify", prompt=prompt, schema=schemas.FIX_VERIFY, cwd=self.wt,
                        tools=work.READ_TOOLS, allowed_tools=work.READ_TOOLS, label="fix-verify-%d" % p["attempt"])
        result = heal.call(ctx, spec)
        if not result.ok or not isinstance(result.output, dict):
            raise FlowStop("runner", "the fix verifier returned no usable result",
                           evidence=(result.result_text or result.subtype or "")[:300] or None)
        out: Dict[str, Tuple[bool, str]] = {}
        for r in result.output.get("results") or []:
            if isinstance(r, dict) and str(r.get("finding_id")) in ids:
                out.setdefault(str(r["finding_id"]), (r.get("addressed") is True, str(r.get("evidence") or "")))
        return out

    # -- the loop ---------------------------------------------------------------------------

    def run(self) -> StageResult:
        p = self.p
        while True:
            units = self.units()
            for unit in units:
                if p["units"].get(str(unit["id"]), {}).get("done"):
                    continue
                if self.run_unit(unit):
                    return StageResult("needs_human", {})
            self.check_attempt(units)
            attempt = str(p["attempt"])
            p["todo"] = [i for i in p["todo"] if i not in (p.get("reverted") or {})]
            if p["todo"]:
                if attempt not in p["verified"]:
                    p["verified"][attempt] = {i: list(v) for i, v in self.verify(list(p["todo"])).items()}
                    self.save()
                results = p["verified"][attempt]
                missed: List[str] = []
                for i in p["todo"]:
                    ok, ev = results.get(i, [False, "the verifier did not rule on this finding"])
                    p["evidence"][i] = ev
                    if ok:
                        p["fixed"].append(i)
                    else:
                        missed.append(i)
                good = [i for i in p["todo"] if i not in missed]
                self.log("Attempt %s: addressed %s; not addressed %s." % (
                    attempt, ", ".join(good) or "none", ", ".join(missed) or "none"))
                p["todo"] = missed
            if p["todo"] and p["attempt"] < MAX_ATTEMPTS:
                p["attempt"] += 1
                self.save()
                continue
            return self.finish()

    def finish(self) -> StageResult:
        ctx, p = self.ctx, self.p
        reverted = dict(p.get("reverted") or {})
        entry = {"review_round": p["review_round"], "fixed": list(p["fixed"]),
                 "open": list(p["todo"]) + list(p.get("blocked") or []) + list(reverted),
                 "head": gitops.head_sha(self.wt), "reasons": reverted, "spec_auto_edited": sorted(set(p.get("auto_edited") or []))}
        if p.get("finish"):
            entry["finished_by"] = p["finish"]
        p["result"] = entry
        self.save()
        return publish(ctx, p)


def publish(ctx: Ctx, p: Doc) -> StageResult:
    """Append the round entry (once), write the record, and clear the working state."""
    flow = ctx.flow
    data = flow.data(STAGE)
    rounds = list(data.get("rounds") or [])
    entry = p["result"]
    if len(rounds) == p["stage_run"]:
        data["rounds"] = rounds + [entry]
        flow.set_data(STAGE, data)
    given = [_item_text(i, "") for i in p["items"].values()]
    if p["sendback"]:
        given.append("- Send-back notes from the merge gate:\n%s" % work.cap(p["sendback"], 2000))
    units = ["%s: commit %s. %s" % (uid, u.get("commit") or "(no change)", u.get("summary", ""))
             for uid, u in p["units"].items()]
    sections = [("Given", "\n".join(given) or "(nothing to fix)"),
                ("Did", "%s\n\n%s" % (work.list_text(units, "(no units ran)"), work.list_text(p["log"], ""))),
                ("Fixed", work.list_text(entry["fixed"])),
                ("Left open", work.list_text(entry["open"]))]
    record.write_step_record(flow, STAGE, sections)
    record.journal(flow, "Fix round for review round %d: %d fixed, %d left open%s." % (
        entry["review_round"], len(entry["fixed"]), len(entry["open"]),
        "; send-back notes handled" if p["sendback"] else ""))
    flow.set_data(PROGRESS, {})
    # The review round this fixed was the last one (light path or round cap) and no send-back drove it.
    reviews = flow.data("review").get("rounds") or []
    after_last = bool(reviews and reviews[-1].get("last_round")) and not p.get("sendback")
    if p.get("finish"):  # a finish round is the last: it ships without a review (#1176)
        after_last = True
        flow.set_data("finish", {"model": p["finish"], "done": True})
        record.journal(flow, "Finished by %s, not reviewed." % p["finish"])
    return StageResult("done", {"after_last_review": after_last})


def _fresh(ctx: Ctx) -> Doc:
    """The working state for a new run; it carries its own result when there is nothing to fix."""
    flow = ctx.flow
    fin = flow.data("finish")
    finish = str(fin.get("model") or "") if fin and not fin.get("done") else ""
    rnd, items, blocked = candidates(ctx, all_rounds=bool(finish))
    sb = flow.data("sendback")
    notes = str(sb.get("notes") or "").strip() if sb and not sb.get("handled") else ""
    p: Doc = {"review_round": rnd, "stage_run": len(flow.data(STAGE).get("rounds") or []),
              "start_head": gitops.head_sha(ctx.worktree), "attempt": 1, "phase": "start",
              "items": {i["id"]: i for i in items}, "todo": [i["id"] for i in items], "sendback": notes, "finish": finish,
              "units": {}, "pending": {}, "verified": {}, "evidence": {}, "fixed": [], "blocked": blocked,
              "log": ["Left open, the finding is in a protected file a fixer may not edit: %s." % ", ".join(blocked)]
              if blocked else []}
    if not items and not notes:
        p["result"] = {"review_round": rnd, "fixed": [], "open": list(blocked), "head": p["start_head"]}
        if finish:
            p["result"]["finished_by"] = finish
        return p
    return p


def run(ctx: Ctx) -> StageResult:
    """Run the fix stage. Safe to re-enter; returns needs_human when a fixer's question needs the human."""
    p = ctx.flow.data(PROGRESS)
    # Started only when the progress holds a key that is not a release key. A record of release keys alone
    # (a resume release on a stage that has not started) starts fresh, keeping those release keys.
    if not any(k not in work.RELEASE_KEYS for k in p):
        fresh = _fresh(ctx)
        for k in work.RELEASE_KEYS:
            if k in p:
                fresh[k] = p[k]
        ctx.flow.set_data(PROGRESS, fresh)
        p = fresh
    if p.get("result"):
        return publish(ctx, p)
    if p.get("finish"):
        # "Finish with <model>" (#1176): this round's fixers run on the model the human chose at the merge gate.
        models = {**ctx.cfg.models, "fixer": str(p["finish"])}
        ctx = dataclasses.replace(ctx, cfg=dataclasses.replace(ctx.cfg, models=models))
    return _Stage(ctx, p).run()
