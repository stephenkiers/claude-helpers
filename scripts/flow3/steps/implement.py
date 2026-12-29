"""
The implement stage (PLAN.md section 7.4 and the section 12 test-edit rule).

1. Existing-test edits the plan named come first, one write call restricted to those files. An edit that
   weakens a test is reverted and put to the human as a `risk` question; one that keeps or tightens is
   applied and recorded.
2. Units run one by one in dependency order, each through work.run_unit_checked.
3. After the last unit, the spec tests are measured on their own (`check.tests`), and a red goes to the
   judge before any fixer. Only green spec tests lead to the fast check, whose red is the code's fault.

The stage keeps its progress in data.implement and is safe to re-enter. It parks (needs_human) when a
card is open and picks up from the saved phase when the answers arrive.
"""

import re
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

from scripts.flow3 import (check_attempts, config, entries, gitops, heal, human_steps, plan_interfaces, prompts,
                           questions, record, repoconfig, schemas, spec_weaken, voice)
from scripts.flow3.context import Ctx
from scripts.flow3.steps import work
from scripts.flow3.types import Answer, CallResult, CallSpec, CheckRun, FlowStop, StageResult

STAGE = "implement"
MAX_QUESTION_ROUNDS = 3
MAX_JUDGE_ROUNDS = 2
EDITS_UNIT = "test-edits"


# -- plan helpers -----------------------------------------------------------------------------

def ordered_units(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Units in dependency order (`after`), ties broken by plan order."""
    units = [u for u in plan.get("units") or [] if isinstance(u, dict)]
    ids = {str(u["id"]) for u in units}
    done: List[str] = []
    out: List[Dict[str, Any]] = []
    pending = list(units)
    while pending:
        pick = None
        for u in pending:
            after = [str(a) for a in u.get("after") or [] if str(a) in ids]
            if all(a in done for a in after):
                pick = u
                break
        if pick is None:  # a cycle: plan validation forbids it; fall back to plan order
            pick = pending[0]
        pending.remove(pick)
        done.append(str(pick["id"]))
        out.append(pick)
    return out


def is_protected(path: str, ctx: Ctx) -> bool:
    """True when an agent may never edit `path`: always protected, or under the repo's protected_paths."""
    return repoconfig.is_always_protected(path, ctx.cfg) or gitops.match_protected(path, list(ctx.cfg.protected_paths))


def _wanted_for(wanted: List[Dict[str, Any]], path: str) -> List[Dict[str, Any]]:
    """The plan's existing_test_edits entries that name `path` (exactly, as a directory, or by glob with
    gitops.match_any's rules, #1117 F31); all of them when none does."""
    mine = [e for e in wanted if gitops.match_any(path, [str(e.get("file") or "")])]
    return mine or wanted


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text).strip("-").lower() or "x"


def _acceptance_text(plan: Dict[str, Any], unit: Dict[str, Any]) -> str:
    by_id = {str(c.get("id")): str(c.get("text")) for c in plan.get("acceptance_criteria") or []
             if isinstance(c, dict)}
    rows = ["- %s" % by_id.get(str(a), str(a)) for a in unit.get("acceptance") or []]
    return "\n".join(rows) or "(none)"


def _handoffs_text(handoffs: List[Dict[str, Any]], uid: str) -> str:
    """Changes earlier units could not make because the file was not theirs, for a later unit's prompt."""
    rows = [h for h in handoffs if str(h.get("from")) != uid and str(h.get("text") or "").strip()]
    if not rows:
        return ""
    lines = ["## Left for you by earlier units", "",
             "Earlier units needed these changes in files they could not edit. Make each one that falls in "
             "your files; ignore the rest.", ""]
    lines += ["- From %s: %s" % (h["from"], str(h["text"]).strip()) for h in rows]
    return "\n".join(lines)


def _unit_prompt(ctx: Ctx, plan: Dict[str, Any], unit: Dict[str, Any],
                 handoffs: Optional[List[Dict[str, Any]]] = None) -> str:
    return prompts.render(
        "implementer", unit_id=str(unit["id"]), title=str(unit.get("title") or ""),
        files=work.list_text(unit["files"]),
        steps="\n".join("%d. %s" % (n, s) for n, s in enumerate(unit.get("steps") or [], 1)) or "(none)",
        acceptance=_acceptance_text(plan, unit), interfaces=plan_interfaces.interfaces_text(plan),
        protected=work.list_text(work.protected_paths(ctx, role="implementer")), directions=voice.directions_text(ctx.flow),
        handoffs=_handoffs_text(handoffs or [], str(unit["id"])),
        human_results=human_steps.results_block(ctx.flow))


def _heal_count(ctx: Ctx) -> int:
    return len([e for e in ctx.flow.events() if e.get("kind") == "heal"])


def _question(qid: str, text: str, context: str, risk: str, options: List[Tuple[str, str, str]],
              recommended: str) -> Dict[str, Any]:
    return {"id": qid, "question": text, "context": context, "kind": "risk", "reversible": True,
            "risk": risk, "recommended": recommended,
            "options": [{"id": i, "label": label, "consequence": cons} for i, label, cons in options],
            "themes": ["tests"]}


def _judge_question(qid: str, uid: str, row: Dict[str, Any], out: Dict[str, Any]) -> Dict[str, Any]:
    """
    The card for a verdict only a human may rule on. Each field has its own short text from the judge, so none
    is repeated; the judge's long reason stands in as context only when it gave no summary.
    """
    def said(key: str) -> str:
        return " ".join(str(out.get(key) or "").split())

    weakening = row["verdict"] == "test_wrong"
    lead = "The edit to the spec tests would weaken them." if weakening else "The spec itself looks wrong."
    risk = ("The tests would prove less than they do now." if weakening else
            "The spec tests cannot pass as written, and changing them drops what they check now.")
    change = "Only the spec test files are edited; what they checked before is no longer checked."
    keep = "The test is untouched; the code is fixed to satisfy it as written, and the stage measures again."
    return _question(
        qid, "%s %s" % (lead, said("question") or "Should the test be changed?"),
        "Unit %s is finished but its spec tests (%s) are red. %s" % (uid, ", ".join(row["files"]),
                                                                    said("summary") or row["reason"]),
        risk,
        [("apply", "Change the test", ("%s %s" % (said("change_does"), change)).strip()),
         ("keep", "Keep the test as it is", ("%s %s" % (said("keep_does"), keep)).strip())],
        "apply" if out.get("recommend") == "apply" else "keep")


def _edit_question(p: Dict[str, Any]) -> Dict[str, Any]:
    """The card for one reverted test edit: why the plan wanted it, what it did, what is lost, what each answer means."""
    f = p["file"]
    lost = p["no_longer_proven"].rstrip()
    parts = []
    parts.append("Why the plan wants %s changed: %s" % (f, p.get("plan_why") or "(the plan gave no reason)"))
    if p.get("what_changed"):
        parts.append("What the implementer's edit did: %s" % p["what_changed"])
    parts.append("Why it was held back: %s" % p["reason"])
    if p.get("ticket_view"):
        parts.append("Does the ticket justify it: %s" % p["ticket_view"])
    parts.append("The edit was reverted for now; nothing changes until you answer.")
    return _question(
        p["qid"], "%s Should the edit to %s be applied?" % (lost, f), "\n".join(parts), lost,
        [("apply", "Apply the edit",
          "Pick this if the ticket really changes this behaviour, so the old check is now wrong. The test is "
          "rewritten as the implementer wrote it, and this is no longer checked: %s" % lost),
         ("keep", "Keep the test as it is",
          "Pick this if the old behaviour must still hold. The test stays untouched and the code has to pass it. "
          "If the ticket does change that behaviour, the code cannot pass and the flow will stop on a red test.")],
        p.get("recommend") or "keep")


def _test_fix_key(row: Dict[str, Any]) -> Tuple[str, List[str]]:
    """The unit and the sorted files a judge-directed test fix is for: its test_fix_base is keyed by these."""
    return str(row["unit"]), sorted(str(f) for f in row["files"])


def _same_fix(base: Any, unit: str, files: List[str]) -> bool:
    return isinstance(base, dict) and base.get("unit") == unit and base.get("files") == files


def worker_repair(ctx: Ctx, role: str, session: Optional[str], prompt: str, allowed: List[str], message: str,
                  label: str) -> Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """
    A `repair` for questions.resolve when a worker's questions came back without the parts a card needs.
    The same worker is resumed (or the original prompt restated) and asked to restate just those questions
    in full. Used by the implement, spec tests and fix stages, which all ask workers.
    """
    def repair(incomplete: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        notes = "\n".join("- %s lacks: %s" % (i["id"], ", ".join(i["missing"])) for i in incomplete)
        text = ("Some of your questions came back incomplete, so no card can be shown for them:\n%s\n"
                "Restate each of those questions in full: a ticket title and purpose, the decision, why it "
                "has come up, a risk if it matters, an impact (one sentence, in business terms: what the "
                "human gains or risks depending on the answer), and at least two options, each with an id, a label and a "
                "consequence. Put them in the questions field and do not edit any file." % notes)
        result, blocked = work.guard_blocked(work.resume_worker, ctx, role, session, prompt, text, allowed,
                                             message, label)
        if blocked is not None:
            raise blocked
        return [q for q in (cast(Any, result).output or {}).get("questions") or [] if isinstance(q, dict)]
    return repair


def check_revisit(stage: str, answers: Dict[str, Answer]) -> None:
    """
    Stop the flow when a human picked the third option, revisit_plan, on a question. Call it before the
    batch is consumed: the batch stays open, so the stop repeats on every re-run until the human answers again.
    """
    a = questions.revisit_requested(answers)
    if a is not None:
        raise FlowStop("human", "you asked to revisit the plan at question %s (at %s); the flow stays stopped "
                                "until the plan is revised" % (a.question_id, stage))


def _local_repair(qs: List[Dict[str, Any]]) -> Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """
    A `repair` for the questions this stage builds itself, where no worker session is open to restate them.
    The missing parts are defaulted from the question's own text, so the card can still be shown.
    """
    by_id = {str(q.get("id")): q for q in qs}

    def repair(incomplete: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for i in incomplete:
            q = dict(by_id.get(str(i["id"]), {}))
            if not q:
                continue
            q["context"] = str(q.get("context") or q.get("question") or "(none given)")
            q["risk"] = str(q.get("risk") or "The step that asked did not say what would no longer be protected.")
            out.append(q)
        return out
    return repair


# -- the stage --------------------------------------------------------------------------------

class _Stage:
    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self.wt = ctx.worktree
        self.plan: Dict[str, Any] = ctx.flow.data("plan").get("plan") or {}
        d = ctx.flow.data(STAGE)
        for key, default in (("done_units", []), ("test_edits", []), ("judgements", []), ("rounds", 0),
                             ("units", {}), ("pending", {}), ("pending_edits", []), ("handed_to_human", []),
                             ("journaled_drops", []), ("owed_edits", [])):
            d.setdefault(key, default)
        d.setdefault("phase", "start")
        d.setdefault("start_head", gitops.head_sha(self.wt))
        if d.pop("cap_reached", False):
            # The last run stopped at the judge-round cap. Resuming is the human's go-ahead for a fresh
            # budget; without this the first red would hit the cap again and re-raise the same stop at once.
            d["rounds"] = 0
            ctx.flow.set_data(STAGE, d)
        self.d = d
        self.spec_files: List[str] = [str(f) for f in ctx.flow.data("spec_tests").get("files") or []]
        self._red_spec_files: Optional[List[str]] = None
        self._none_left = False  # set by _measure_last: no unit is left to run
        # A protected path is never a unit's to change, and never an "existing test edit". Two kinds are
        # dropped, and they are told apart:
        # - a spec test the spec_tests stage has already written (in flow['protected']). Its work is done, so
        #   a unit left with only these is marked done, not run and not stopped.
        # - any other protected path (the driver config, the principles file, the repo's protected_paths).
        #   A unit left with no files stops the flow once, and the human makes the change by hand.
        # A unit left with no files is never run: an empty allow-list means "any file except protected" to
        # heal, so running it would give the worker the whole repo.
        # The plan filter ignores releases: a released spec file reaches a worker only through
        # `allowed_with_released` for its role.
        guarded = work.guarded_paths(ctx)
        fixed = repoconfig.always_protected(ctx.cfg) + list(ctx.cfg.protected_paths)
        spec_paths = set(self.spec_files) | set(str(p) for p in ctx.flow.get("protected") or [])
        spec_guard = [p for p in guarded if p in spec_paths and not gitops.match_protected(p, fixed)]
        human_guard = [p for p in guarded if p not in spec_guard]
        # Entries are {unit, files, head}: the files the human was asked to change, and the worktree HEAD when
        # the unit was handed over. A bare unit id (an older record) has no files and no head to check against.
        d["handed_to_human"] = [h if isinstance(h, dict) else {"unit": str(h), "files": [], "head": ""}
                                for h in d["handed_to_human"]]
        handed = {str(h["unit"]): h for h in d["handed_to_human"]}
        # Every stored file entry is read against the tree the stage started from, once.
        tracked = entries.tracked_files(self.wt, str(d["start_head"]))
        # Units that need a hand edit and have no files left. They stop in units(), in plan order, once the units
        # before them have run; a unit is not stopped here, so the flow never asks for an edit ahead of its deps.
        self.hand_units: Dict[str, List[str]] = {}
        for unit in self.plan.get("units") or []:
            if not isinstance(unit, dict):
                continue
            uid = str(unit.get("id"))
            paths, rewrites, bad = entries.resolve_all(unit.get("files") or [], tracked)
            if uid in d["done_units"] or uid in handed:
                # Finished or handed over: never stopped, never journaled. An unreadable entry is kept as written.
                files = paths + [b.raw for b in bad]
            else:
                if bad:
                    b = bad[0]
                    part = "" if b.part == b.raw else ' (the part "%s")' % b.part
                    raise FlowStop("implement", 'unit %s file entry "%s"%s %s' % (uid, b.raw, part, b.reason),
                                   tried=["tried the entry as a path, then split it on commas, stripped notes and "
                                          "resolved short names against the repo at the flow start"],
                                   evidence="Each unit file entry must be one repo-relative path or glob. A plain "
                                            "resume reads the same stored plan and stops again: abandon this flow "
                                            "(flow3 abandon %d) and run the ticket again so the plan is rewritten."
                                            % ctx.issue)
                for r in rewrites:
                    key = "resolve|%s|%s" % (uid, r.raw)
                    if key not in d["journaled_drops"]:
                        d["journaled_drops"].append(key)
                        record.journal(ctx.flow, 'Unit %s: read "%s" as %s' % (uid, r.raw, ", ".join(r.paths)))
                        self.save()  # a later entry may stop the flow; this line must not be journaled twice
                files = paths
            dropped = [f for f in files if repoconfig.is_always_protected(f, ctx.cfg) or gitops.match_protected(f, guarded)]
            dropped_human = [f for f in dropped
                             if repoconfig.is_always_protected(f, ctx.cfg) or gitops.match_protected(f, human_guard)]
            dropped_spec = [f for f in dropped if f not in dropped_human]
            unit["files"] = [f for f in files if f not in dropped]
            if uid in d["done_units"]:
                continue  # already done: the filter above is all it needs, no journal and no stop
            if uid in handed:
                # The human made the change by hand and resumed: the unit counts as handled only when a commit in
                # the worktree changes its files. The flow never verifies the content, so the step record says so.
                changed = self._verify_handoff(uid, handed[uid])
                names = [str(f) for f in handed[uid].get("files") or []]
                d["done_units"].append(uid)
                d["units"].setdefault(uid, {"asked": 0})["summary"] = (
                    "handed to the human: %s; not verified by the flow" % (", ".join(names) or "(no file)"))
                self.save()
                record.journal(ctx.flow, "Unit %s: handled by the human on resume (committed: %s)"
                               % (uid, ", ".join(changed)))
                continue
            for f in dropped:
                key = "%s|%s" % (uid, f)
                if key in d["journaled_drops"]:
                    continue
                d["journaled_drops"].append(key)
                if f in dropped_human and unit["files"]:
                    # The unit keeps other files, so it runs and the flow does not stop: nothing to resume.
                    record.journal(ctx.flow, "Unit %s: %s is protected, so the agent will not edit it. The flow does "
                                             "not stop for this; make the change to %s by hand on the branch before "
                                             "merging." % (uid, f, f))
                    self._owe("Unit %s: change %s by hand on the branch before merging; the flow did not stop for it."
                              % (uid, f))
                elif f in dropped_human:
                    record.journal(ctx.flow, "Unit %s: %s is protected, so the agent will not edit it. The human "
                                             "must make that change by hand, then resume." % (uid, f))
                else:
                    record.journal(ctx.flow, "Unit %s: %s is a spec test the spec_tests stage already wrote, so the "
                                             "agent does not edit it." % (uid, f))
            if dropped_spec and not dropped_human and not unit["files"]:
                # Every file left was a spec test, and those are already written: the unit's work is done.
                d["done_units"].append(uid)
                self.save()
                record.journal(ctx.flow, "Unit %s: satisfied by the spec tests the spec_tests stage already wrote "
                                         "(%s)" % (uid, ", ".join(dropped_spec)))
                continue
            if dropped_human and not unit["files"]:
                self.hand_units[uid] = dropped_human
        edits = []
        strict = not d.get("edits_done")
        if strict:
            # Each rewritten existing-test edit entry is journaled once, before the edits are made.
            for e in self.plan.get("existing_test_edits") or []:
                if not isinstance(e, dict):
                    continue
                raw = str(e.get("file") or "")
                res = entries.resolve_entry(raw, tracked, existing=True)
                key = "resolve|edit|%s" % raw
                if isinstance(res, entries.Resolved) and res.rewritten and key not in d["journaled_drops"]:
                    d["journaled_drops"].append(key)
                    record.journal(ctx.flow, 'Existing-test edit: read "%s" as %s' % (raw, ", ".join(res.paths)))
                    self.save()
        # Once the edits are made, a resume never stops on an entry: it is kept as written where it cannot resolve.
        try:
            split = split_edit_entries(self.wt, self.plan.get("existing_test_edits") or [],
                                       rev=str(d["start_head"]), strict=strict)
        except FlowStop as stop:
            # split_edit_entries has no issue number, so its recovery command is completed here.
            ev = stop.evidence.replace("(flow3 abandon)", "(flow3 abandon %d)" % ctx.issue) if stop.evidence else None
            raise FlowStop(stop.cls, stop.reason, evidence=ev, tried=stop.tried,
                           failing_tests=stop.failing_tests) from stop
        for e in split:
            name = str(e.get("file"))
            if repoconfig.is_always_protected(name, ctx.cfg) or gitops.match_protected(name, guarded):
                key = "edit|%s" % name
                if key not in d["journaled_drops"]:
                    d["journaled_drops"].append(key)
                    if repoconfig.is_always_protected(name, ctx.cfg) or gitops.match_protected(name, human_guard):
                        record.journal(ctx.flow, "Existing-test edit to %s is protected, so the agent will not make it. "
                                                 "The flow does not stop for this; make that change by hand on the "
                                                 "branch before merging." % name)
                        self._owe("Existing-test edit to %s: change it by hand on the branch before merging; the flow "
                                  "did not stop for it." % name)
                    else:
                        record.journal(ctx.flow, "Existing-test edit to %s is a spec test the spec_tests stage already "
                                                 "wrote, so the agent does not make it." % name)
                continue
            edits.append(e)
        self.plan["existing_test_edits"] = edits
        self.save()

    def save(self) -> None:
        self.ctx.flow.set_data(STAGE, self.d)

    def park(self, phase: str) -> StageResult:
        self.d["phase"] = phase
        self.save()
        return StageResult("needs_human", {})

    # -- step 1: edits to existing tests -----------------------------------------------------

    def edits(self) -> bool:
        """Handle the plan's existing_test_edits. True when the stage parked for the human."""
        ctx, d, wt = self.ctx, self.d, self.wt
        wanted = [e for e in self.plan.get("existing_test_edits") or [] if isinstance(e, dict)]
        if not wanted or d.get("edits_done"):
            return False
        if d["phase"] == "waiting_edits":
            if questions.put_back_typed(ctx, STAGE, {str(p["qid"]) for p in d["pending_edits"]}.__contains__):
                return True
            answers = questions.take_answers(ctx, STAGE)
            self._settle_edits(answers)
            return False
        files = [str(e["file"]) for e in wanted]
        # The only paths this call may change. The judge, the revert and the record are limited to them, so a
        # commit a human makes between a stop and the re-entry (it falls inside edit_base..HEAD) is never judged.
        scope = work.allowed_with_released(ctx, files, role="implementer")
        # A release lasts one attempt, so a re-entry's fresh scope may no longer name a file a released attempt
        # edited. Every attempt's scope is kept (the union) before its call runs, so no re-entry drops it.
        scope = list(dict.fromkeys([str(f) for f in d.get("edit_scope") or []] + scope))
        if "edit_range" not in d:
            unit = {"id": EDITS_UNIT, "title": "Edit existing tests as the plan says", "files": files,
                    "steps": ["%s: %s" % (e["file"], e.get("why")) for e in wanted], "acceptance": []}
            held = d.get("edit_questions") or {}
            if held.get("questions"):
                # The last run stopped at the question-round cap with these still open: ask them, on a fresh budget.
                held["asked"] = 0
                if self._edit_cards(files, str(held.get("prompt") or ""),
                                    work.held_result("implementer", held.get("session"), held["questions"])):
                    return True
            elif held:
                # #1397: the implementer's questions were put to the human as cards; resume it with the answers.
                if self._edit_answers(files):
                    return True
            else:
                if "edit_base" not in d:
                    # Saved before the call: a stop that leaves the call's partial edit committed must not move
                    # the base to after that edit, or a re-entry would never judge it.
                    d["edit_base"] = gitops.head_sha(wt)
                d["edit_scope"] = scope
                self.save()
                pre = str(d["edit_base"])
                prompt = _unit_prompt(ctx, self.plan, unit)
                spec = work.worker_spec(ctx, "implementer", prompt, EDITS_UNIT)
                result = heal.write_call(ctx, spec, work.allowed_with_released(ctx, files, role="implementer"),
                                         work.protected_paths(ctx, role="implementer"),
                                         "flow3 #%d: edit existing tests" % ctx.issue,
                                         done_when=lambda: work.unit_files_touched(ctx, files, pre))
                if work.needs_answers(result) and self._edit_cards(files, prompt, result):
                    return True
            d.pop("edit_questions", None)
            d["edit_range"] = [str(d["edit_base"]), gitops.head_sha(wt)]
            self.save()
        pre, post = d["edit_range"]
        if pre == post:
            d["edits_done"] = True
            d.pop("edit_base", None)
            d.pop("edit_scope", None)
            self.save()
            return False
        pending: List[Dict[str, Any]] = []
        changed = self._changed(pre, post, scope)
        # #1118: an edit that changed only comments and blank lines is applied with no judge and no card.
        comments = [f for f in changed if self._comment_only(pre, post, f)]
        for f in comments:
            d["test_edits"].append({"file": f, "verdict": "comment_only",
                                    "reason": "only comments or blank lines changed", "applied": True})
        rest = [f for f in changed if f not in comments]
        verdicts = self._judge_edits(pre, post, wanted, rest) if rest else {}
        for f in rest:
            v = verdicts.get(f)
            if v is None:
                # #1118: a file the judge left unclassified is judged once more, alone; only a second miss is carded.
                v = self._judge_edits(pre, post, _wanted_for(wanted, f), [f]).get(f)
            if v is not None and v.get("verdict") == "keeps_or_tightens":
                d["test_edits"].append({"file": f, "verdict": "keeps_or_tightens",
                                        "reason": str(v.get("reason") or ""), "applied": True})
                continue
            reason = str((v or {}).get("reason") or "the edit judge did not classify this edit")
            lost = str((v or {}).get("no_longer_proven") or "").strip() or (
                "Nothing confirms that the edited %s still proves what it did before (%s)." % (f, reason))
            plan_why = "; ".join(str(e.get("why") or "").strip() for e in _wanted_for(wanted, f)
                                 if str(e.get("why") or "").strip())
            pending.append({"file": f, "reason": reason, "no_longer_proven": lost, "edit_commit": post,
                            "plan_why": plan_why, "what_changed": str((v or {}).get("what_changed") or "").strip(),
                            "ticket_view": str((v or {}).get("ticket_view") or "").strip(),
                            "recommend": "apply" if (v or {}).get("recommend") == "apply" else "keep",
                            "qid": "edit-%d-%s" % (len(pending) + 1, _slug(f))})
        if pending:
            for p in pending:
                self._restore(pre, p["file"])
            heal.commit(ctx, "flow3 #%d: revert test edits that may weaken tests" % ctx.issue)
        d["pending_edits"] = pending
        d["edits_done"] = not pending
        d.pop("edit_base", None)
        d.pop("edit_scope", None)
        self.save()
        if not pending:
            return False
        qs = [_edit_question(p) for p in pending]
        auto, cards = questions.resolve(ctx, STAGE, qs, repair=_local_repair(qs), propose=True)
        if cards:
            self.park("waiting_edits")
            return True
        self._settle_edits(auto)
        return False

    def _judge_edits(self, pre: str, post: str, wanted: List[Dict[str, Any]],
                     scope: List[str]) -> Dict[str, Dict[str, Any]]:
        ctx = self.ctx
        diff = work.cap(gitops.git(["diff", pre, post, "--"] + scope, self.wt))
        why = work.list_text(["%s: %s" % (e.get("file"), e.get("why")) for e in wanted])
        spec = CallSpec(role="edit_judge", prompt=prompts.render("edit_judge", edits=why, diff=diff),
                        schema=schemas.EDIT_JUDGE, cwd=self.wt, tools=(), label="edit-judge")
        result = heal.call(ctx, spec)
        if not result.ok or not isinstance(result.output, dict):
            raise FlowStop("runner", "the test-edit judge returned no usable result",
                           evidence=(result.result_text or result.subtype or "")[:300] or None)
        return {str(e.get("file")): e for e in result.output.get("edits") or [] if isinstance(e, dict)}

    def _comment_only(self, pre: str, post: str, path: str) -> bool:
        """True when `path` exists at both commits and the edit changed only comments and blank lines."""
        if not (gitops.git(["ls-tree", pre, "--", path], self.wt) and gitops.git(["ls-tree", post, "--", path], self.wt)):
            return False
        before = gitops.git(["show", "%s:%s" % (pre, path)], self.wt, check=False)
        after = gitops.git(["show", "%s:%s" % (post, path)], self.wt, check=False)
        return spec_weaken.comment_only(before, after, path)

    def _changed(self, ref: str, to: str, paths: List[str]) -> List[str]:
        """Files changed between two commits, limited to `paths`: a commit outside them is not this stage's."""
        if not paths:
            return []
        return [f for f in gitops.git(["diff", "--name-only", ref, to, "--"] + paths, self.wt).splitlines() if f]

    def _restore(self, ref: str, path: str) -> None:
        if gitops.git(["ls-tree", ref, "--", path], self.wt):
            gitops.git(["checkout", ref, "--", path], self.wt)
        else:
            gitops.git(["rm", "-q", "-f", "--", path], self.wt, check=False)

    def _settle_edits(self, answers: Dict[str, Answer]) -> None:
        ctx, d, wt = self.ctx, self.d, self.wt
        for p in d["pending_edits"]:
            ans = answers.get(p["qid"])
            apply = ans is not None and ans.option_id == "apply"
            if apply:
                ref, path = p["edit_commit"], p["file"]
                if gitops.git(["ls-tree", ref, "--", path], wt):
                    gitops.git(["checkout", ref, "--", path], wt)
                else:
                    gitops.git(["rm", "-q", "-f", "--", path], wt, check=False)
                heal.commit(ctx, "flow3 #%d: apply approved edit to %s" % (ctx.issue, path), [path])
            entry = {"file": p["file"], "verdict": "weakens", "reason": p["reason"], "applied": apply}
            if not apply:
                entry["kept"] = True  # the human kept the test: work.protected_paths guards it from now on (#812)
            d["test_edits"].append(entry)
            did = "applied after approval" if apply else "not applied; the test is unchanged"
            if ans is not None and ans.option_id == questions.GO_AHEAD:
                # Agreeing to another plan does not approve this edit; the plan reaches the units as a direction.
                did += ". You agreed to this instead: %s" % ans.plan_instead
            record.journal(ctx.flow, "Edit to %s %s." % (p["file"], did.rstrip(".")))
        d["pending_edits"] = []
        d["edits_done"] = True
        d.pop("edit_base", None)
        d.pop("edit_scope", None)
        d["phase"] = "units"
        self.save()

    # -- step 2: units ----------------------------------------------------------------------

    def units(self) -> bool:
        """Run every unit not yet done. True when the stage parked for the human."""
        order = ordered_units(self.plan)
        if not order:
            raise FlowStop("implement", "the plan has no units to implement")
        # The final unit is the last one still to run: a unit already done (or satisfied by spec tests) must not
        # take the final check away from the unit that actually lands last.
        pending = [str(u["id"]) for u in order if str(u["id"]) not in self.d["done_units"]]
        last = pending[-1] if pending else ""
        for unit in order:
            uid = str(unit["id"])
            if uid in self.d["done_units"]:
                continue
            if uid in self.hand_units:
                # Reached in dependency order, after the units it depends on have run and been committed.
                self._hand_stop(unit, self.hand_units[uid])
            if self.one_unit(unit, final=(uid == last)):
                return True
        if not pending and self.spec_files:
            return self._measure_last(order)
        return False

    def _measure_last(self, order: List[Dict[str, Any]]) -> bool:
        """
        No unit is left to run (each is done, satisfied by the spec tests, or handled by the human), so no unit
        will reach _diagnose. The spec tests are measured here and a red goes to the judge as usual. A fixer may
        edit the files of all units; when there are none, _fix_code stops instead. True when the stage parked.
        """
        self._none_left = True
        pend = self.d["pending"]
        if pend.get("kind") == "judge":
            unit = next((u for u in order if str(u["id"]) == str(pend.get("unit"))), order[-1])
            return self._after_judge_answers(unit)
        run = self._measure_specs()
        if run is not None and not run.ok:
            return self._judge(order[-1], run)
        return False

    def _hand_stop(self, unit: Dict[str, Any], names: List[str]) -> None:
        """
        The unit names only protected files, so an agent cannot do it: stop once and ask for a hand edit. The
        handoff is recorded first, with the worktree HEAD, so the resume can check the commit (_verify_handoff).
        """
        ctx, d = self.ctx, self.d
        uid = str(unit["id"])
        if not any(str(h.get("unit")) == uid for h in d["handed_to_human"]):
            d["handed_to_human"].append({"unit": uid, "files": list(names), "head": gitops.head_sha(self.wt)})
        self.save()
        listed = ", ".join(names)
        raise FlowStop("implement",
                       "unit %s names only protected file(s) (%s); an agent cannot edit them" % (uid, listed),
                       tried=["dropped the protected file(s) from the unit"],
                       evidence="Make the change to %s by hand in the worktree %s and commit it there, then run `%s "
                                "resume %d`: the unit is then marked handled and the flow goes on. Or abandon the "
                                "flow and run the ticket again, so it is replanned."
                                % (listed, self.wt, repoconfig.DRIVER, ctx.issue))

    def _verify_handoff(self, uid: str, entry: Dict[str, Any]) -> List[str]:
        """
        A unit handed to the human is marked handled only when a commit in the worktree changes its files since
        the handoff. Returns the changed files; otherwise raises the stop that asks for the commit.
        """
        wt = self.wt
        names = [str(f) for f in entry.get("files") or []]
        listed = ", ".join(names) or "(no file)"
        again = "then run `%s resume %d`" % (repoconfig.DRIVER, self.ctx.issue)
        dirty = [f for f in gitops.changed_files(wt) if gitops.match_protected(f, names)]
        if dirty:
            raise FlowStop("implement", "the hand edit to %s for unit %s is not committed" % (", ".join(dirty), uid),
                           tried=["checked the worktree for an uncommitted hand edit"],
                           evidence="Commit the change in the worktree %s, not in your main checkout, %s." % (wt, again))
        head = str(entry.get("head") or "")
        changed = [f for f in gitops.git(["diff", "--name-only", head, "HEAD"], wt, check=False).splitlines()
                   if f and gitops.match_protected(f, names)] if head else []
        if not changed:
            raise FlowStop("implement", "unit %s was handed to the human, but no commit in the worktree changes %s "
                           "since then" % (uid, listed),
                           tried=["checked the commits since the handoff"],
                           evidence="Make the change to %s by hand in the worktree %s and commit it there, %s."
                                    % (listed, wt, again))
        return changed

    def _edit_cards(self, files: List[str], prompt: str, result: CallResult) -> bool:
        """
        #1397: the implementer asked questions while editing existing tests. Each becomes an ordinary card
        (its own options, recommendation and consequences); a question settled without a human is answered at
        once. True when the stage parked for the human. More than MAX_QUESTION_ROUNDS rounds stops, with the open
        questions saved for the next resume to ask.
        """
        ctx, d = self.ctx, self.d
        while work.needs_answers(result):
            pend = d.setdefault("edit_questions", {"asked": 0})
            pend["asked"] = int(pend.get("asked") or 0) + 1
            if pend["asked"] > MAX_QUESTION_ROUNDS:
                pend.update(session=result.session_id, prompt=prompt, questions=work.asked_questions(result))
                self.save()
                raise work.question_cap_stop("implement", "the implementer kept asking questions while editing "
                                             "existing tests", pend["questions"], pend["asked"] - 1)
            pend["session"] = result.session_id
            pend["prompt"] = prompt
            self.save()
            qs = [q for q in (result.output or {}).get("questions") or [] if isinstance(q, dict)]
            message = "flow3 #%d: edit existing tests" % ctx.issue
            auto, cards = questions.resolve(
                ctx, STAGE, qs, owner={"unit": EDITS_UNIT, "files": list(files),
                                       "unit_ids": [str(x["id"]) for x in ordered_units(self.plan)]},
                propose=True,
                repair=worker_repair(ctx, "implementer", result.session_id, prompt, list(files), message,
                                     "implement-edits-repair"))
            pend.pop("questions", None)
            if cards:
                self.park("waiting_edit_questions")
                return True
            result = self._resume_edits(files, questions.answers_for_prompt(auto))
        return False

    def _edit_answers(self, files: List[str]) -> bool:
        """Resume the implementer with the answers to its existing-test questions. True when it parked again."""
        ctx = self.ctx
        # Answers kept from a resume that stopped before it returned: taking them again would give nothing.
        text = self.d["edit_questions"].get("answers")
        if text is None:
            check_revisit(STAGE, questions.peek_answers(ctx, STAGE))
            text = questions.answers_for_prompt(questions.take_answers(ctx, STAGE))
        result = self._resume_edits(files, str(text))
        return self._edit_cards(files, str(self.d["edit_questions"].get("prompt") or ""), result)

    def _resume_edits(self, files: List[str], answers_text: str) -> CallResult:
        ctx, d = self.ctx, self.d
        pend = d["edit_questions"]
        pre = str(d["edit_base"])
        pend["answers"] = answers_text
        self.save()
        try:
            result = work.resume_worker(ctx, "implementer", pend.get("session"), str(pend.get("prompt") or ""),
                                        answers_text, files, "flow3 #%d: edit existing tests" % ctx.issue,
                                        "edits-answers", done_when=lambda: work.unit_files_touched(ctx, files, pre))
        except heal.Blocked:
            # The answers are spent; a re-entry after this block runs the edit call afresh, as before #1397.
            d.pop("edit_questions", None)
            self.save()
            raise
        pend.pop("answers", None)
        self.save()
        return result

    def _owe(self, text: str) -> None:
        """A hand edit the flow did not stop for, listed in the step record at the merge gate."""
        if text not in self.d["owed_edits"]:
            self.d["owed_edits"].append(text)

    def one_unit(self, unit: Dict[str, Any], final: bool) -> bool:
        ctx, d = self.ctx, self.d
        uid = str(unit["id"])
        u = d["units"].setdefault(uid, {"asked": 0})
        pend = d["pending"]
        prompt = _unit_prompt(ctx, self.plan, unit, d.get("handoffs"))
        message = "flow3 #%d unit %s: %s" % (ctx.issue, uid, unit.get("title"))
        if pend.get("kind") == "judge" and pend.get("unit") == uid:
            return self._after_judge_answers(unit)
        if pend.get("kind") == "worker" and pend.get("unit") == uid and pend.get("questions"):
            # The last run stopped at the question-round cap with these still open: ask them, on a fresh budget.
            u["asked"] = 0
            result = work.held_result("implementer", pend.get("session"), pend["questions"])
        elif pend.get("kind") == "worker" and pend.get("unit") == uid:
            check_revisit(STAGE, questions.peek_answers(ctx, STAGE))
            answers = questions.take_answers(ctx, STAGE)
            answered, blocked = work.guard_blocked(
                work.resume_worker, ctx, "implementer", pend.get("session"), prompt,
                questions.answers_for_prompt(answers), unit["files"], message, "unit-%s-answers" % uid,
                # done_when reads u['base']; it is set by `u['base'] = gitops.head_sha(self.wt)`
                # before any park, so it is never empty here.
                done_when=lambda: work.unit_files_touched(ctx, unit["files"], str(u.get("base") or "")))
            if blocked:
                return self._blocked(unit, blocked, final)
            result = cast(CallResult, answered)
            d["pending"] = {}
        else:
            u["base"] = gitops.head_sha(self.wt)
            u["heals_before"] = _heal_count(ctx)
            d["phase"] = "units"
            self.save()
            try:
                result = work.run_unit_checked(ctx, unit, "implementer", prompt, message, check=False)[0]
            except heal.Blocked as stop:
                return self._blocked(unit, stop, final)
        while work.needs_answers(result):
            u["asked"] += 1
            qs = work.asked_questions(result)
            if u["asked"] > MAX_QUESTION_ROUNDS:
                d["pending"] = {"kind": "worker", "unit": uid, "session": result.session_id, "questions": qs}
                self.save()
                raise work.question_cap_stop("implement", "unit %s kept asking questions instead of finishing" % uid,
                                             qs, u["asked"] - 1)
            auto, cards = questions.resolve(
                ctx, STAGE, qs, owner=self._owner(unit), propose=True,
                repair=worker_repair(ctx, "implementer", result.session_id, prompt, [str(f) for f in unit["files"]],
                                     message, "implement-unit-%s-repair" % uid))
            if cards:
                d["pending"] = {"kind": "worker", "unit": uid, "session": result.session_id}
                self.park("waiting_unit")
                return True
            d["pending"] = {}
            result_new, blocked = work.guard_blocked(
                work.resume_worker, ctx, "implementer", result.session_id, prompt,
                questions.answers_for_prompt(auto), unit["files"], message, "unit-%s-answers" % uid,
                done_when=lambda: work.unit_files_touched(ctx, unit["files"], str(u.get("base") or "")))
            if blocked:
                return self._blocked(unit, blocked, final)
            result = cast(CallResult, result_new)
        u["summary"] = str((result.output or {}).get("summary") or "")
        self._note_handoffs(uid, result.output)
        return self._check_after(unit, final)

    def _check_after(self, unit: Dict[str, Any], final: bool) -> bool:
        """
        The check after a unit. By default only the last unit is checked: the units before it are
        marked done unmeasured, and the last one runs `_diagnose` with fixers allowed in every unit's
        files. With `check.per_unit` a non-final unit is also checked as it lands, but only when the flow
        has no spec tests: with spec tests, the tests of later units are red by design, so a check there
        would tell the driver nothing and is not run.
        """
        if final:
            return self._diagnose(unit)
        if not self.ctx.cfg.check_per_unit or self.spec_files:
            return self._green(unit)
        return self._fast(unit, final=False)

    def _diagnose(self, unit: Dict[str, Any]) -> bool:
        """
        Measure, then fix. With spec tests, they are measured first and a red goes to the judge before any
        fixer touches the code; the fast check runs (with fixers) only once they are green. True when the
        stage parked for the human.
        """
        run = self._measure_specs()
        if run is not None and not run.ok:
            return self._judge(unit, run)
        return self._fast(unit, final=True)

    def _measure_specs(self) -> Optional[CheckRun]:
        """The spec tests' own run (`check.tests`), else the fast check without a fixer; None with no spec tests."""
        if not self.spec_files:
            return None
        if repoconfig.has_tests(self.ctx.cfg):
            run, files = work.run_spec_tests_grouped(self.ctx, self.spec_files)
            self._red_spec_files = files
            return run
        # Without `check.tests` the fast check stands in, and it runs the spec tests too. Its red goes to the
        # judge as a spec-test red, lint included: a lint-only red is a code problem, which the judge sends
        # to a fixer (code_wrong), so no lint-specific route is needed and no config key is added.
        return heal.check(self.ctx, "fast", fixer=None, raise_on_fail=False)

    def _failing_specs(self, run: CheckRun) -> List[str]:
        """
        The spec test files that were actually run. If _red_spec_files is set (from run_spec_tests_grouped),
        return those; otherwise return all spec files. A runner may name a failing file by path, basename,
        module stem or dotted module name, or name only some of them, so the output is not trusted to narrow
        the scope: narrowing could leave the file that really failed out of the judge's and the test fixer's reach.
        """
        if self._red_spec_files is not None:
            return list(self._red_spec_files)
        return list(self.spec_files)

    def _names_spec(self, run: CheckRun) -> bool:
        """True when the run's output mentions a spec test file by path, basename or stem."""
        text = "%s\n%s" % (run.trimmed or "", work.read_text(run.output_path) if run.output_path else "")
        for f in self.spec_files:
            base = f.rsplit("/", 1)[-1]
            stem = base.rsplit(".", 1)[0]
            if f in text or base in text or stem in text:
                return True
        return False

    def _fast(self, unit: Dict[str, Any], final: bool) -> bool:
        """
        The fast check with fixer rounds. A red here is the code's, and a blocked fixer is a plain stop.
        `check.tests` is its own command, not part of the fast check, so when the fixers committed, the spec
        tests are measured again before the unit is green. A red there goes to the judge, which spends a round
        (bounded by MAX_JUDGE_ROUNDS).
        """
        before = gitops.head_sha(self.wt)
        self._check_with_fixer(self._fix_files(unit, final))
        if self.spec_files and gitops.head_sha(self.wt) != before:
            run = self._measure_specs()
            if run is not None and not run.ok:
                return self._judge(unit, run)
        return self._green(unit)

    def _fix_files(self, unit: Dict[str, Any], final: bool) -> List[str]:
        """Files a check fixer may edit: the unit's, or every unit's when one check covers the stage."""
        if not final or (self.ctx.cfg.check_per_unit and not self._none_left):
            return [str(f) for f in unit["files"]]
        out: List[str] = []
        for other in ordered_units(self.plan):
            out += [str(f) for f in other["files"] if str(f) not in out]
        return out

    def _owner(self, unit: Dict[str, Any]) -> Dict[str, Any]:
        """What questions.resolve needs to settle bookkeeping questions from this unit without a card."""
        uid = str(unit["id"])
        return {"unit": uid, "files": [str(f) for f in unit["files"]],
                "unit_ids": [str(x["id"]) for x in ordered_units(self.plan)]}

    def _blocked(self, unit: Dict[str, Any], stop: "heal.Blocked", final: bool = False) -> bool:
        """
        Route a blocked unit. A file another unit still has to work on is a handoff: that unit sees
        the need in its prompt and this one is finished. A unit blocked only because it cannot run the
        project's check is finished too: its edits are committed and the driver runs the check (#778).
        Anything else is the stop the worker described.
        """
        import os
        uid = str(unit["id"])
        if _check_only_need(self.ctx, stop):
            self.d["units"][uid]["summary"] = "finished; it could not run the check, which the driver runs"
            record.journal(self.ctx.flow, "Unit %s reported it is blocked only because it cannot run the check (%s). "
                                          "Its edits are kept and the driver runs the check." % (uid, stop.what))
            self.ctx.flow.event("heal", cls="blocked", action="check-only block: the driver runs the check",
                                unit=uid, what=stop.what)
            return self._check_after(unit, final)
        if stop.needs != "other_file" or not stop.what:
            raise stop
        later: List[str] = []
        seen = False
        for other in ordered_units(self.plan):
            if seen and str(other["id"]) not in self.d["done_units"]:
                later += [str(f) for f in other["files"]]
            seen = seen or str(other["id"]) == uid
        # Normalize paths for equality comparison, not substring matching
        needed_norm = os.path.normpath(stop.what)
        if not any(f and os.path.normpath(f) == needed_norm for f in later):
            raise stop
        self.d["units"][uid]["summary"] = "blocked: " + stop.worker_reason
        self._note_handoffs(uid, {"elsewhere": ["%s: %s" % (stop.what, stop.worker_reason)]})
        self.ctx.flow.event("heal", cls="blocked", action="handed to the unit that owns the file", unit=uid,
                            what=stop.what)
        return self._green(unit)

    def _note_handoffs(self, uid: str, output: Any) -> None:
        """Keep what a unit left for the owner of another file; later units see it in their prompt."""
        rows = [str(t).strip() for t in ((output or {}).get("elsewhere") or []) if str(t).strip()]
        if not rows:
            return
        kept = self.d.setdefault("handoffs", [])
        for text in rows:
            if {"from": uid, "text": text} not in kept:
                kept.append({"from": uid, "text": text})
        # #923: a change no later unit owns would be silently dropped, leaving code nothing calls. It is
        # owed by hand and listed at the merge gate.
        later: List[str] = []
        seen = False
        for other in ordered_units(self.plan):
            if seen and str(other["id"]) not in self.d["done_units"]:
                later += [str(f) for f in other["files"]]
            seen = seen or str(other["id"]) == uid
        orphans = [t for t in rows if not any(f and re.search(r"(?<![\w./-])%s(?![\w/-])" % re.escape(f), t)
                                              for f in later)]
        for text in orphans:
            self._owe("unit %s needs a change no later unit owns: %s" % (uid, text))
        self.save()
        record.journal(self.ctx.flow, "Unit %s left %d change(s) for the unit that owns the file: %s"
                       % (uid, len(rows), "; ".join(rows)))
        if orphans:
            record.journal(self.ctx.flow, "No later unit owns the file for %d of them; they are owed by hand and "
                                          "listed at the merge gate: %s" % (len(orphans), "; ".join(orphans)))

    def _judge(self, unit: Dict[str, Any], run: CheckRun) -> bool:
        """
        One judge round on a red measurement of the spec tests. The verdict decides who edits: the code
        (one fixer call), the test (the judge's edit, unless it weakens), or a person. Then the stage
        measures again. Two rounds at most.
        """
        ctx, d, wt = self.ctx, self.d, self.wt
        uid = str(unit["id"])
        if d["rounds"] >= MAX_JUDGE_ROUNDS:
            last = d["judgements"][-1] if d["judgements"] else {"verdict": "none", "reason": ""}
            named = heal.failure_text(run)
            d["cap_reached"] = True
            self.save()
            raise FlowStop("check", "after %d judge rounds, each fix the judge called for was applied and re-measured, "
                           "and the checks (%s) are still red: the spec tests still fail. The judge's last verdict: "
                           "%s, because %s%s" % (d["rounds"], run.command, last["verdict"], last["reason"],
                                                 ". " + named if named else ""),
                           evidence=run.output_path or None,
                           tried=[check_attempts.judge_rounds(d["rounds"]), check_attempts.JUDGE_FIXES],
                           failing_tests=heal.failing_tests(run))
        failure = work.cap(run.trimmed or work.read_text(run.output_path), 8000)
        # The names come from the whole log, not from the capped prompt text above.
        names = heal.failing_tests(run)
        if not repoconfig.has_tests(ctx.cfg) and not self._names_spec(run):
            # The fast check stands in for the spec run and its red names no spec test file: it is a lint or
            # type problem in the code, so a fixer takes it directly and no judge call is spent on it.
            record.journal(ctx.flow, "Unit %s: the fast check is red and names no spec test file; "
                                     "the code fixer takes it without a judge" % uid)
            self._fix_code(unit, failure, "The fast check is red and its output names no spec test file, so the "
                                          "code is what to fix.", names)
            return self._diagnose(unit)
        diff = work.cap(gitops.git(["diff", d["start_head"], "HEAD"], wt))
        spec_rows = [str(t.get("behaviour")) for t in self.plan.get("test_spec") or [] if isinstance(t, dict)]
        measured = ("the spec tests on their own" if repoconfig.has_tests(ctx.cfg) else "the fast check, which runs them")
        files = self._failing_specs(run)
        prompt = prompts.render("judge", spec=work.list_text(spec_rows), test_files=work.list_text(files),
                                measured=measured, failure=failure, diff=diff, directions=voice.directions_text(ctx.flow))
        spec = CallSpec(role="judge", prompt=prompt, schema=schemas.JUDGE, cwd=wt, tools=work.READ_TOOLS,
                        allowed_tools=work.READ_TOOLS, label="judge-%s" % uid)
        result = heal.call(ctx, spec)
        if not result.ok or not isinstance(result.output, dict):
            raise FlowStop("runner", "the judge returned no usable result for unit %s" % uid,
                           evidence=(result.result_text or result.subtype or "")[:300] or None)
        out = result.output
        verdict = str(out["verdict"])
        weakens = bool(out.get("edit_weakens"))
        # The judge may name which spec test files its verdict is about. Only files in `files` count, and a
        # verdict that names none of them (or none at all) is about all of them.
        named_files = [str(f) for f in out.get("test_files") or [] if str(f) in files]
        row = {"unit": uid, "verdict": verdict, "reason": str(out.get("reason") or ""), "files": named_files or list(files),
               "edit_weakens": weakens, "test_edit": str(out.get("test_edit") or ""), "round": d["rounds"],
               "failing_tests": names}
        last_row = d["judgements"][-1] if d["judgements"] else None
        if (last_row and last_row.get("unit") == uid and last_row.get("round") == d["rounds"]
                and not d["pending"]):
            # A crash after the last verdict was saved and before its action committed: this is the same
            # round judged again, so it replaces that row rather than adding a second one.
            d["judgements"][-1] = row
        else:
            d["judgements"].append(row)
        # The round is spent only after the action this verdict leads to has committed (see _spend_round).
        # A crash between the verdict and that action re-judges on resume instead of losing the verdict.
        self.save()
        record.journal(ctx.flow, "Judge on unit %s (round %d): %s. %s" % (uid, d["rounds"] + 1, verdict, row["reason"]))
        if verdict == "tests_cannot_run":
            # Not a spec failure at all: the command did not run these tests. No fixer may touch code or
            # tests over it, and no judge round is spent, so a resume after the config is fixed measures again.
            hints = work.tests_command_hint(files, ctx.repo_root)
            hint_lines = "\n".join("`" + h + "`" for h in hints)
            reason = str(row.get("reason") or "").rstrip()
            if reason and not reason.endswith((".", "!", "?")):
                reason += "."
            raise FlowStop(
                "config",
                "the spec tests could not be run, so their red result says nothing about the code. The judge "
                "said: %s The command was `%s`. No code or test was changed over it. If that command is wrong "
                "for these files (%s), save the right one with:\n\n%s\n\nIf the command is right and the test files "
                "are not part of any test target, tell the flow what to do with `%s say <issue> TEXT` and resume."
                % (reason, run.command, ", ".join(files), hint_lines, repoconfig.DRIVER),
                evidence=run.output_path or None, tried=["one judge call; no fixer"])
        if verdict == "code_wrong":
            self._fix_code(unit, failure, "The spec tests are red. A judge found the tests are right and the code is "
                                          "wrong: %s" % row["reason"], names)
            return self._diagnose(unit)
        if verdict == "test_wrong" and not weakens:
            self._edit_tests(row)
            self._spend_round()
            return self._diagnose(unit)
        qid = "judge-%s" % _slug(uid) + ("" if d["rounds"] == 0 else "-%d" % (d["rounds"] + 1))
        q = _judge_question(qid, uid, row, out)
        auto, cards = questions.resolve(ctx, STAGE, [q], repair=_local_repair([q]), propose=True)
        d["pending"] = {"kind": "judge", "unit": uid, "row": row, "qid": q["id"], "failure": failure}
        if cards:
            self.park("waiting_judge")
            return True
        return self._apply_judge_answers(unit, auto)

    def _after_judge_answers(self, unit: Dict[str, Any]) -> bool:
        qid = str(self.d["pending"]["qid"])
        if questions.put_back_typed(self.ctx, STAGE, lambda q: q == qid):
            return True
        # A human answered the judge's card, so this resume begins a fresh attempt. The budget counts the
        # automatic rounds since the last human ruling; a stop at the cap is not a dead end for a human
        # who resumes the flow after it. (Nothing is parked at a cap stop, so that resume goes through run().)
        self.d["rounds"] = 0
        return self._apply_judge_answers(unit, questions.take_answers(self.ctx, STAGE))

    def _apply_judge_answers(self, unit: Dict[str, Any], answers: Dict[str, Answer]) -> bool:
        """
        Act on the judge's verdict once the card is answered. "apply" makes the judge's test edit; anything
        else keeps the test and the code is fixed to satisfy it as written. The pending marker stays until the
        action has committed, so a resume redoes the action rather than losing it.
        """
        d = self.d
        pend = d["pending"]
        row = pend["row"]
        ans = answers.get(str(pend["qid"]))
        if ans is not None and ans.option_id == "apply":
            try:
                self._edit_tests(row)
            except FlowStop:
                # The answer is consumed. Record that the edit did not land (or did, for what was committed
                # before the stop) and spend the round, so a resume does not replay the same apply and stop the
                # same way.
                partial = self._abandon_test_fix(row)
                for f in row["files"]:
                    d["test_edits"].append({"file": f, "verdict": "weakens", "reason": row["reason"],
                                            "applied": str(f) in partial})
                d["pending"] = {}
                self._spend_round()
                raise
            self._spend_round()
        else:
            partial = self._abandon_test_fix(row)
            for f in row["files"]:
                d["test_edits"].append({"file": f, "verdict": "weakens", "reason": row["reason"],
                                        "applied": str(f) in partial})
            if ans is not None and ans.option_id == questions.GO_AHEAD:
                lead = ('The spec tests are red. Asked about the test, the person said: "%s". They agreed to this plan: '
                        "%s\nCarry that plan out in the code. The test files stay as they are. What the judge said of the "
                        "test: %s" % (ans.text, ans.plan_instead, row["reason"]))
            else:
                lead = ("The spec tests are red. The human ruled the test right, so the code must satisfy it as "
                        "written: %s" % row["reason"])
            self._fix_code(unit, str(pend.get("failure") or "(none)"), lead, row.get("failing_tests") or [])
        d["pending"] = {}
        d["phase"] = "units"
        self.save()
        return self._diagnose(unit)

    def _fix_code(self, unit: Dict[str, Any], failure: str, lead: str, failing: Optional[List[str]] = None) -> None:
        """
        One fixer call on the code, scoped to the stage's fix files and run on the stronger model. The round is
        spent once the fixer has committed. Shared by the judge's code_wrong verdict and a human's "keep the test".
        """
        ctx = self.ctx
        uid = str(unit["id"])
        base = config.model_for("fixer", ctx.cfg.models)
        task = "%s\n\nCheck output (trimmed):\n%s" % (lead, failure or "(none)")
        allowed = work.allowed_with_released(ctx, self._fix_files(unit, final=True), role="fixer")
        protected = work.protected_paths(ctx, role="fixer")
        if not allowed:
            # An empty allow-list would mean "any file except protected" to heal. The pending card is dropped,
            # so the resume after the hand fix measures again instead of replaying this.
            self.d["pending"] = {}
            self.save()
            raise FlowStop("check", "%s\n\nNo file is left that an agent may change, so no fixer is started. Fix it by "
                           "hand in the worktree %s, commit it there, then run `%s resume %d`."
                           % (lead, self.wt, repoconfig.DRIVER, ctx.issue),
                           evidence=failure or None, tried=[check_attempts.SPEC_TESTS_NO_FIXER],
                           failing_tests=list(failing or []))
        fspec =work.worker_spec(ctx, "fixer", work.fixer_prompt(ctx, task, allowed, protected),
                                 "fix-judged-%s-r%d" % (uid, self.d["rounds"] + 1), model=config.stronger(base))
        _, blocked = work.guard_blocked(heal.write_call, ctx, fspec, allowed, protected,
                                        "flow3 #%d: fix code the judge found wrong" % ctx.issue)
        if blocked is not None:
            raise blocked
        self._spend_round()

    def _spend_round(self) -> None:
        """Count one judge round, after its action has committed."""
        self.d["rounds"] += 1
        self.save()

    def _edit_tests(self, row: Dict[str, Any]) -> None:
        """Make the judge's test edit with a fixer allowed only in the spec test files, and record what changed."""
        ctx = self.ctx
        files = [str(f) for f in row["files"]]
        task = ("The spec test file(s) %s are wrong, not the code. Make this change to the test and nothing else: %s\n"
                "Why: %s" % (", ".join(files), row["test_edit"] or "correct the test so it matches the ticket",
                             row["reason"]))
        protected = [p for p in work.protected_paths(ctx, role="fixer") if p not in files]
        spec = work.worker_spec(ctx, "fixer", work.fixer_prompt(ctx, task, files, protected),
                                "fix-test-%s" % row["unit"])
        d = self.d
        unit, key = _test_fix_key(row)
        self._adopt_legacy_fix_base(unit, key)
        if not _same_fix(d.get("test_fix_base"), unit, key):
            # Saved before the call, for the same reason as edit_base: a stop that leaves this fixer's partial
            # edit committed must not hide that edit from the record of what changed. Keyed to the unit and
            # files, so a base saved for another row is never reused here.
            d["test_fix_base"] = {"unit": unit, "files": key, "sha": gitops.head_sha(self.wt)}
            self.save()
        before = str(d["test_fix_base"]["sha"])
        _, blocked = work.guard_blocked(heal.write_call, ctx, spec, files, protected,
                                        "flow3 #%d: correct the spec test the judge found wrong" % ctx.issue)
        if blocked is not None:
            raise blocked
        d.pop("test_fix_base", None)
        self.save()
        changed = self._changed(before, "HEAD", files)
        if not changed:
            raise FlowStop("check", "the judge directed an edit to %s, but the fixer made no change to it. The "
                           "judge said: %s" % (", ".join(files), row["reason"]), tried=[check_attempts.JUDGE_TEST_EDIT],
                           failing_tests=list(row.get("failing_tests") or []))
        verdict = "keeps_or_tightens" if (not row["edit_weakens"] and row["verdict"] == "test_wrong") else "weakens"
        for f in changed:
            self.d["test_edits"].append({"file": f, "verdict": verdict, "reason": row["reason"], "applied": True})
        self.save()

    def _adopt_legacy_fix_base(self, unit: str, key: List[str]) -> None:
        """
        A test_fix_base saved as a bare sha (the shape before it was keyed by unit and files) is the base of the
        row in flight: key it to that row, so its partial commit is still recorded rather than re-based on HEAD.
        """
        base = self.d.get("test_fix_base")
        if isinstance(base, str):
            self.d["test_fix_base"] = {"unit": unit, "files": key, "sha": base}
            self.save()

    def _abandon_test_fix(self, row: Dict[str, Any]) -> List[str]:
        """
        The row's test fix is abandoned: drop its base and return the files it committed before it stopped. A
        base saved for another unit or set of files is not this row's, so it is left alone.
        """
        d = self.d
        unit, key = _test_fix_key(row)
        self._adopt_legacy_fix_base(unit, key)
        base = d.get("test_fix_base")
        if base is None or not _same_fix(base, unit, key):
            return []
        d.pop("test_fix_base", None)
        self.save()
        return self._changed(str(base["sha"]), "HEAD", key)

    def _green(self, unit: Dict[str, Any]) -> bool:
        ctx, d, wt = self.ctx, self.d, self.wt
        uid = str(unit["id"])
        if uid in d["done_units"]:
            return False  # measured with no unit left to run: its record stays as it was
        u = d["units"][uid]
        head = gitops.head_sha(wt)
        base = str(u.get("base") or d["start_head"])
        u["commit"] = head if head != base else None
        u["files"] = [f for f in gitops.git(["diff", "--name-only", base, head], wt).splitlines() if f]
        u["heals"] = _heal_count(ctx) - int(u.get("heals_before") or 0)
        d["done_units"].append(uid)
        self.save()
        return False

    def _check_with_fixer(self, allowed: List[str]) -> None:
        """
        The fast check, with fixers limited to `allowed`. An empty allow-list would mean "any file except
        protected" to heal, so then no fixer is built and a red check stops the flow with its output.
        """
        if allowed:
            _, blocked = work.check_unit_or_blocked(self.ctx, allowed)
            if blocked is not None:
                raise blocked
            return
        run = heal.check(self.ctx, "fast", fixer=None, raise_on_fail=False)
        if not run.ok:
            output = work.cap(run.trimmed or work.read_text(run.output_path or ""), 1500)
            raise FlowStop("check", "no file is left that an agent may change, and the fast check is red, so no "
                           "fixer is started. Fix it by hand in the worktree %s, commit it there, then run `%s "
                           "resume %d`." % (self.wt, repoconfig.DRIVER, self.ctx.issue),
                           tried=[check_attempts.FAST_CHECK_NO_FIXER], evidence=output or run.output_path or None,
                           failing_tests=heal.failing_tests(run))

    # -- step 5: wrap up --------------------------------------------------------------------

    def finish(self) -> None:
        ctx, d = self.ctx, self.d
        allowed: List[str] = []
        for u in ordered_units(self.plan):
            allowed += [str(f) for f in u["files"] if str(f) not in allowed]
        # A recorded pass for an unchanged tree is reused, so this only runs when something changed.
        self._check_with_fixer(allowed)
        d["phase"] = "done"
        self.save()
        sections: List[Tuple[str, str]] = []
        for unit in ordered_units(self.plan):
            uid = str(unit["id"])
            u = d["units"].get(uid, {})
            sections.append(("Unit %s: %s" % (uid, unit.get("title")),
                             "Questions asked: %d. Commit: %s. Heals: %s. Files: %s. %s" % (
                                 u.get("asked", 0), u.get("commit") or "(none)", u.get("heals", 0),
                                 ", ".join(u.get("files") or []) or "(none)", u.get("summary", ""))))
        edits = ["%s: %s (%s). %s" % (e["file"], e["verdict"], "applied" if e["applied"] else "not applied",
                                      e["reason"]) for e in d["test_edits"]]
        sections.append(("Test edits", work.list_text(edits, "(none)")))
        sections.append(("Judgements", work.list_text(
            ["unit %s: %s. %s" % (j["unit"], j["verdict"], j["reason"]) for j in d["judgements"]], "(none)")))
        sections.append(("Hand edits owed", work.list_text(list(d["owed_edits"]), "(none)")))
        record.write_step_record(ctx.flow, STAGE, sections)
        handed_ids = [str(h.get("unit")) for h in d["handed_to_human"]]
        handed_done = [u for u in d["done_units"] if u in handed_ids]
        record.journal(ctx.flow, "Implemented %d unit(s); %d handed to the human and not verified by the flow."
                       % (len(d["done_units"]) - len(handed_done), len(handed_done)))


_CHECK_WORD = re.compile(r"\bchecks?\b", re.IGNORECASE)


def _check_only_need(ctx: Ctx, stop: "heal.Blocked") -> bool:
    """A `needs: shell` block whose command is the project's check, which the driver runs anyway (#778)."""
    if stop.needs != "shell" or not stop.what:
        return False
    what = " ".join(stop.what.split())
    commands = [" ".join(str(c).split()) for c in (ctx.cfg.check_fast, ctx.cfg.check_full) if c]
    return any(c and c in what for c in commands) or bool(_CHECK_WORD.search(what))


def split_edit_entries(wt: Path, entries_list: List[Any], rev: str = "HEAD",
                       strict: bool = True) -> List[Dict[str, Any]]:
    """
    #937: a plan's existing_test_edits entry may name several files in one string, with notes and short
    names ("pkg/a.rs, b.rs (test mod)"). Each becomes one entry per repo-relative path or glob, read against
    the tree at `rev`, so the path guard and the protected filter see real paths. A short name is resolved
    to the one tracked file it ends. An entry that cannot be resolved is a stop naming it when `strict`, and
    is kept as written when not.
    """
    tracked = entries.tracked_files(wt, rev)
    out: List[Dict[str, Any]] = []
    for e in entries_list:
        if not isinstance(e, dict):
            continue
        raw = str(e.get("file") or "")
        r = entries.resolve_entry(raw, tracked, existing=True)
        if isinstance(r, entries.Unresolved):
            if not strict:
                out.append(e)
                continue
            raise FlowStop("implement", "the plan's existing-test edit entry %r names %r, which %s"
                           % (raw, r.part, r.reason),
                           tried=["tried the entry as a path, then split it on commas, stripped notes and resolved "
                                  "short names against the repo at the flow start"],
                           evidence="Each existing_test_edits entry should be one repo-relative path or glob. A plain "
                                    "resume reads the same stored plan: abandon this flow (flow3 abandon) and run the "
                                    "ticket again so the plan is rewritten.")
        for p in r.paths:
            out.append(dict(e, file=p))
    return out


BLOCKED_QID = "blocked-spec-files"
BLOCKED_SOURCE_QID = "blocked-other-files"


def _rebuilt_stop(pend: Dict[str, Any], prefix: str = "") -> "heal.Blocked":
    """The stop the card replaced, for an answer that leaves it standing. Its recorded block is kept as it was."""
    stop = heal.Blocked(str(pend["cls"]), prefix + str(pend["reason"]), evidence=pend.get("evidence"),
                        tried=list(pend.get("tried") or []))
    rec = dict(pend["record"])
    stop.needs, stop.what, stop.worker_reason, stop.role = (
        str(rec.get("needs") or ""), str(rec.get("what") or ""), str(rec.get("said") or ""), str(rec.get("role") or ""))
    setattr(stop, "preset_record", rec)
    return stop


def _fingerprint(ctx: Ctx) -> List[str]:
    try:
        return [gitops.head_sha(ctx.worktree), gitops.worktree_fingerprint(ctx.worktree)]
    except (gitops.GitError, OSError):
        return []


def _source_files_named(ctx: Ctx, what: str, spec: List[str]) -> Optional[List[str]]:
    """
    #923: the existing, unprotected, non-test source files a blocked worker names in `what`, other than the
    spec files. None when `what` also names a path a release cannot answer: one that does not exist (a new
    file), a test file, or a protected path. Each of those stays the stop it was.
    """
    known = set(spec) | {PurePosixPath(f).name for f in spec}
    protected = work.protected_paths(ctx)
    out: List[str] = []
    for token in re.findall(r"[\w.\-]+(?:/[\w.\-]+)+|[\w\-]+\.[A-Za-z]{1,5}\b", what or ""):
        token = token[2:] if token.startswith("./") else token
        token = token.rstrip(".")
        if token in known or token in out:
            continue
        if (work.is_test_path(token) or gitops.match_protected(token, protected)
                or repoconfig.is_always_protected(token, ctx.cfg) or not (ctx.worktree / token).is_file()
                or not gitops.git(["ls-files", "--", token], ctx.worktree, check=False).strip()):
            return None
        out.append(token)
    return out


def _blocked_card(ctx: Ctx, stage: "_Stage", stop: "heal.Blocked") -> Tuple[Optional[StageResult], bool]:
    """
    #716 item 4: a worker blocked on `other_file` whose block names spec test files becomes a card, not a
    dead stop. #923: one that names only existing source files outside its list gets them for one attempt,
    through the same release, without a card; they are listed at the merge gate. A block naming both kinds
    is one card. Any other block stays the stop it was. A path from flow.yaml `protected_paths`, an always-protected path, a test that is not a spec test,
    and a file that does not exist are never offered for release.
    """
    if getattr(stop, "needs", "") != "other_file":
        raise stop
    rec = work.blocked_record(ctx, stop)
    spec = [str(f) for f in ctx.flow.get("protected") or []]
    # Only what the worker itself named counts: a red check that merely mentions a spec file is not a request
    # to edit it. And if it named anything a release cannot answer (a protected path, a new file), it stays a stop.
    what = str(rec.get("what") or "")
    named = work.blocked_files(what, "", spec, ctx.cfg.protected_paths)
    spec_files = [f for f in rec.get("files") or [] if f in named]
    source = _source_files_named(ctx, what, spec)
    if source is None:
        raise stop
    files = spec_files + source
    if not files:
        raise stop
    if not spec_files:
        # #923: existing source files alone are added for one attempt without asking, and listed at the merge
        # gate. A second block in that attempt is the stop it was.
        role = str(rec.get("role") or "")
        work.set_released(ctx.flow, source, owner="resume", role=role or None)
        stage.d.setdefault("widened", []).append({"role": role or "worker", "files": source,
                                                  "reason": str(rec.get("said") or "")})
        stage.save()
        ctx.flow.event("release", paths=source, stage=STAGE, via="widened")
        record.journal(ctx.flow, "The %s needed file(s) outside its list; added for one attempt: %s."
                       % (role or "worker", ", ".join(source)))
        return None, True
    said = str(rec.get("said") or "")
    tail = str(rec.get("log_tail") or "")[-1500:]
    listed = ", ".join(files)
    qid = BLOCKED_SOURCE_QID if source else BLOCKED_QID
    if source:
        text = "The %s cannot finish without editing file(s) outside its list: %s. What should happen?" % (
            rec.get("role") or "worker", listed)
        risk = ("The worker would change file(s) the plan did not give it%s." % (
            "; a released spec test can be edited so that it passes" if spec_files else ""))
    else:
        text = "The %s cannot finish without editing protected spec test file(s): %s. What should happen?" % (
            rec.get("role") or "worker", listed)
        risk = "A released spec test can be edited so that it passes; what it checked before may no longer be checked."
    q = _question(
        qid, text,
        "The %s reported it is blocked: %s%s" % (rec.get("role") or "worker", said,
                                                  ("\n\nLast red check output:\n" + tail) if tail else ""),
        risk,
        [("release", "Let the worker edit them for one attempt",
          "%s become editable for this attempt only, then %s." % (
              listed, "outside its list again" if source else "protected again; a weaker test is possible")),
         ("fixed", "I fixed it, continue",
          "Make the edit AND commit it in the worktree first; the stage runs again on your change. If nothing "
          "changed it stops, and an uncommitted edit stops to ask about committing."),
         ("stop", "Leave it stopped", "The flow stops with this reason, as before; resume from Tower or the CLI later.")],
        "release")
    auto, cards = questions.resolve(ctx, STAGE, [q], repair=_local_repair([q]), propose=True)
    stage.d["blocked_card"] = {"cls": stop.cls, "reason": stop.reason, "evidence": stop.evidence,
                               "tried": list(stop.tried), "record": rec, "files": files,
                               "fingerprint": _fingerprint(ctx), "qid": qid}
    ctx.flow.event("heal", cls="blocked", action="blocked %s put to the human as a card"
                   % ("files outside the list" if source else "spec files"), files=files)
    if cards:
        return stage.park("waiting_blocked"), False
    stage.save()
    return None, _settle_blocked_card(ctx, stage, auto)


def _settle_blocked_card(ctx: Ctx, stage: "_Stage", answers: Optional[Dict[str, Answer]] = None) -> bool:
    """Act on the answer to the blocked-files card. True when a release was granted; raises the stop otherwise."""
    pend = stage.d.pop("blocked_card")
    stage.save()
    if answers is None:
        check_revisit(STAGE, questions.peek_answers(ctx, STAGE))
        answers = questions.take_answers(ctx, STAGE)
    ans = answers.get(str(pend.get("qid")))
    choice = ans.option_id if ans is not None else "stop"
    if choice == "fixed":
        now = _fingerprint(ctx)
        if not now or now == pend.get("fingerprint"):
            raise _rebuilt_stop(pend, "you said you fixed it, but nothing changed in the worktree. ")
        record.journal(ctx.flow, "The human fixed the blocked file(s) by hand; the stage continues.")
        return False
    if choice == "release":
        files = [str(f) for f in pend["files"] if not gitops.match_protected(str(f), ctx.cfg.protected_paths)]
        if files:
            work.set_released(ctx.flow, files, owner="resume", role=str(pend["record"].get("role") or "") or None)
            # The stop built if this attempt blocks again records it, so a repeat --release is refused (#716).
            ctx.flow.set_data("card_release", {"files": files})
            ctx.flow.event("release", paths=files, stage=STAGE, via="card")
            record.journal(ctx.flow, "Released for one attempt (card): %s." % ", ".join(files))
            return True
    if ans is not None and choice == questions.GO_AHEAD:
        # Nothing is released. The agreed plan is a direction, so the attempt that starts now is told it.
        record.journal(ctx.flow, "Nothing was released for the blocked file(s). The stage tries again with the plan you "
                                 "agreed to: %s" % ans.plan_instead)
        return False
    raise _rebuilt_stop(pend)


def _body(stage: "_Stage") -> StageResult:
    if stage.edits():
        return StageResult("needs_human", {})
    if stage.units():
        return StageResult("needs_human", {})
    stage.finish()
    return StageResult("done", {})


def run(ctx: Ctx) -> StageResult:
    """Run the implement stage. Safe to re-enter; returns needs_human when a card is open."""
    stage = _Stage(ctx)
    if stage.d.get("phase") == "done":
        return StageResult("done", {})
    # An active resume release at entry belongs to this attempt: the engine clears leftovers of a killed
    # attempt before a new one starts, and a card release is written with owner "resume".
    released = work.resume_release_active(ctx.flow)
    result: Optional[StageResult] = None
    try:
        if stage.d.get("blocked_card"):
            qid = str(stage.d["blocked_card"].get("qid"))
            if questions.put_back_typed(ctx, STAGE, lambda q: q == qid):
                result = StageResult("needs_human", {})
                return result
            released = _settle_blocked_card(ctx, stage) or released
        try:
            result = _body(stage)
        except heal.Blocked as stop:
            # The one released attempt, whether granted by the card or by `resume --release`, is spent even
            # across a park: a further spec-file block is a stop, not a new card. A swept leftover from a
            # killed attempt does not count.
            if released:
                raise
            parked, released = _blocked_card(ctx, stage, stop)
            result = parked if parked is not None else _body(stage)
        return result
    finally:
        # The card's release lasts the stage attempt it was granted for; a park keeps it for the answer.
        if released and (result is None or result.kind != "needs_human"):
            work.set_released(ctx.flow, [], owner="resume")
