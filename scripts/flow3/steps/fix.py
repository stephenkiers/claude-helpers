"""
The fix stage (PLAN.md section 7.6).

Input: the latest review round's `doing_it` findings that no earlier fix round fixed (the last review
round's too: its fix round is not reviewed again, the flow goes on to ship), plus unhandled
send-back notes from the merge gate. Findings that share a file are fixed together as one unit; a finding
with no file is a unit of its own with no file limit (protected paths still hold). Send-back notes become
one more unit with no file limit, because a human's free-text note rarely names files reliably; each point of
the note (mustdo.split_sendback) is a must-do item the verifier rules on like a finding.

Each unit is one `fixer` write call through work.run_unit_checked. The fast check runs once per attempt,
after that attempt's last unit (healed by the fixer rounds in work.check_fixer), or after every unit when
the repo sets `check.per_unit`. Either way the ticket's own tests run alone once per attempt, after its last
unit (work.check_ticket_tests, with `check.tests`), so `check.fast` may be a cheap lint and type check.

A finding that names some of the flow's own spec tests releases those files to its unit's fixer (#1067),
whether or not it also names source files; a path the repo's flow.yaml protects is never released. Unless
the human answered `fix` on it, the release is automatic: once the fixer is done, a released file whose edit
would weaken the test (spec_weaken.weakened) is put back and the finding is left open with that reason.

A fixer may also ask to edit one of the flow's own spec tests (#624). Only the human's answer releases it, to the unit
that asked until it ends, and to a later attempt at the same findings. An answer that names no file is read by one
small call; when that cannot tell, one follow-up card asks. After the fixer, one judge call compares the edit with
what was approved: an edit that goes beyond it is put back like a weakened one (_Stage.check_approved).

A fixer that reports it is blocked is not retried: its finding is left
open for the merge gate with the fixer's own reason. Then ONE read-only `fix_verify` call rules on every
finding. Findings it does not call addressed get one more round (units rebuilt from just those, then one
more verify). A finding still unaddressed is left out of `fixed`, which is what review.open_findings reads
to list it at the merge gate.

The must-do list (mustdo.py, #1176): after a round that fixed the last review round, a round a send-back drove,
or a retry, the pre-ship gate asks one card while any must-do item is open (try again, file a follow-up blocked by
this ticket or for later, leave as-is with a reason, take over by hand). Every answer but try again records a
disposition on each open item. A filing that fails records none: the gate asks again and names the draft (#1290).

"Do this first, then rebase" is for items that must land in their own pull request before this one (a migration, say),
which no fixer can do. It files (or links) an issue for them and saves it in the gate's `prereq`; the stage then stops
with class `dependency` until that issue is closed by a merge, and only then records the items as `first`. The ship
stage merges the updated base in before it pushes. Tower resumes the stop once the issue is closed.

Done carries {"after_last_review": bool}: true when the review round it fixed was the last one (its
`last_round`) and no send-back drove this fix, so the driver ships instead of reviewing again (#945).

The stage writes data.fix = {"rounds": [{review_round, fixed, open, sendback_fixed, sendback_open, head, evidence, not_landed,
spec_approved_edited}]}, one entry per run; `not_landed` is the findings the fix check ruled not addressed (a later review round raises them again). Its
working state lives in data.fix_progress, which is empty between runs, so a resumed run does not redo a
finished unit or a finished verify.
"""

import dataclasses
import json
import posixpath
import re
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple, cast

from scripts.flow3 import (config, entries, flow_rulings, followups, gitops, heal, human_steps, mustdo, plan_interfaces, prompts, questions,
                           record, repoconfig, schemas, signoff, spec_weaken, tickets, voice)
from scripts.flow3.context import Ctx
from scripts.flow3.followup_match import Marker, finding_key, render_marker
from scripts.flow3.provider import ProviderError
from scripts.flow3.steps import common
from scripts.flow3.steps import implement as implement_stage
from scripts.flow3.steps import review as review_stage
from scripts.flow3.steps import repeats, work
from scripts.flow3.types import Answer, CallResult, CallSpec, FlowStop, StageResult

STAGE = "fix"
PROGRESS = "fix_progress"
SENDBACK_UNIT = "sendback"
MAX_ATTEMPTS = 2
MAX_QUESTION_ROUNDS = 3
GATE_RETRY = "retry"
GATE_HAND = "hand"
# Words that say an item needs a pull request of its own, which a fixer cannot make.
_OWN_PR = re.compile(r"\b(?:own|separate)\s+(?:pull request|PR)s?\b|\bsplit\w*\b[^.\n]{0,60}\b(?:pull request|PR)s?\b",
                     re.IGNORECASE)

Doc = Dict[str, Any]


class FixScan(NamedTuple):
    round: int
    items: List[Doc]
    blocked: List[str]
    unresolved: List[Doc]  # {'id', 'entry', 'reason'}: a finding with an entry the driver cannot turn into a path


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
    sc = scan(ctx, all_rounds)
    return sc.round, sc.items, sc.blocked


def scan(ctx: Ctx, all_rounds: bool = False) -> FixScan:
    """
    candidates, plus the findings whose file entries the driver cannot resolve (`unresolved`): those are left
    open for the merge gate, with no fallback to the finding's own file.
    """
    rounds = ctx.flow.data("review").get("rounds") or []
    if not rounds:
        return FixScan(0, [], [], [])
    done = set(fixed_ids(ctx))
    tracked = entries.tracked_files(ctx.worktree, "HEAD")
    items: List[Doc] = []
    blocked: List[str] = []
    unresolved: List[Doc] = []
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
            raws = [x for x in (t.get("files") or []) if str(x).strip()]
            if not raws and str(f.get("file") or "").strip():
                raws = [f.get("file")]
            stored, bad = entries.resolve_all_stored(raws, tracked)
            if bad:
                unresolved.append({"id": fid, "entry": bad[0].raw, "reason": bad[0].reason})
                continue
            # `named` is the canonical repo path of each entry (what git reports); `files` keeps each entry in the
            # stored form, so a root-level './NAME' is not read as a short name when the item is resolved again.
            named = [entries.canonical(s) for s in stored]
            # A protected path is never a fixer's to change, except this flow's own spec tests the finding names
            # (spec_weaken.release_for): released for its unit only, automatically unless the human answered `fix`,
            # and never a path the repo's flow.yaml protects. A finding left with no file to edit stays open.
            guarded = work.protected_paths(ctx)
            spec = {_norm_path(x) for x in ctx.flow.get("protected") or [] if str(x).strip()}
            release, auto = spec_weaken.release_for(
                named, spec, lambda x: gitops.match_protected(x, list(ctx.cfg.protected_paths)), fid in human_fix)
            keep = [x for x in named if x in release or not gitops.match_protected(x, guarded)]
            files = [s for s, x in zip(stored, named) if x in keep]
            if named and not files:
                blocked.append(fid)
                continue
            # A file the finding's own text names as part of the fix may be edited too (#767): a finding filed
            # against one file whose fix lies in another was otherwise blocked by the fixer's file list.
            fix_text = str(t.get("fix") or f.get("suggestion") or "")
            have = {entries.canonical(x) for x in files}
            for extra in _text_files(ctx, " ".join([str(f.get("title") or ""), str(f.get("detail") or ""), fix_text])):
                if files and extra not in have and not gitops.match_protected(extra, guarded):
                    files.append(extra)
                    have.add(extra)
            items.append({"id": fid, "title": str(f.get("title") or ""), "detail": str(f.get("detail") or ""),
                          "file": str(f.get("file") or ""), "line": f.get("line"),
                          "severity": str(f.get("severity") or ""),
                          "fix": str(t.get("fix") or f.get("suggestion") or ""), "files": files, "release": release,
                          "auto_release": auto})
    return FixScan(int(rounds[-1].get("round", len(rounds) - 1)), items, blocked, unresolved)


def group_units(items: List[Doc], prefix: str) -> List[Doc]:
    """
    Fix units: findings that touch a common file go together (transitively); a finding with no file is its
    own unit with files []. Unit order follows the first finding in each group.
    """
    groups: List[Doc] = []
    for item in items:
        files: List[str] = []
        for f in item["files"]:
            c = entries.canonical(str(f))
            if c and c not in files:
                files.append(c)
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


def _note_text(item: Doc, note: str) -> str:
    rows = ["- Point %s: %s" % (item["id"], item["fix"])]
    if note:
        rows.append("  An earlier attempt did not do this. The checker said: %s" % note)
    return "\n".join(rows)


def _unresolved_text(fid: str, entry: str, reason: str) -> str:
    return 'Left open, the review named a file the driver could not turn into a path: finding %s, entry "%s" %s.' % (
        fid, entry, reason)


def _save(ctx: Ctx, p: Doc) -> None:
    # All release keys (work.RELEASE_KEYS), including the resume release's role, come only from the stored
    # record, which work.set_released writes. Whatever release keys this stage's in-memory progress holds
    # are dropped here, so a stale copy never overwrites the stored release.
    stored = ctx.flow.data(PROGRESS)
    base = {k: v for k, v in p.items() if k not in work.RELEASE_KEYS}
    kept: Dict[str, Any] = {"released": list(stored.get("released") or [])}
    for k in work.RELEASE_KEYS:
        if k != "released" and stored.get(k) is not None:
            kept[k] = stored.get(k)
    ctx.flow.set_data(PROGRESS, {**base, **kept})


# A small call that stopped with one of these gave nothing usable. Any other stop (budget, limit) stops the flow.
FAILED_CALL = ("transient", "schema", "denied", "runner")


def _approved_text(a: Answer, options: List[Doc]) -> str:
    """What the human answered: the chosen option in full and whatever they said in their own words."""
    chosen = next((o for o in options if a.option_id and str(o.get("id") or "") == a.option_id), None)
    parts = []
    if chosen is not None:
        parts.append("%s: %s" % (chosen.get("label"), questions.without_release_words(chosen)))
    said = [str(t).strip() for t in (a.words, a.text, a.reason) if t and str(t).strip()]
    said = [t for t in dict.fromkeys(said) if chosen is None or t != str(chosen.get("label") or "")]
    if said:
        parts.append('in their words: "%s"' % "; ".join(said))
    if a.plan_instead:
        parts.append("they agreed to this plan: %s" % a.plan_instead)
    return "; ".join(parts)


def _load_answers(raw: Dict[str, Doc]) -> Dict[str, Answer]:
    known = {f.name for f in dataclasses.fields(Answer)}
    return {str(q): Answer(**{k: v for k, v in a.items() if k in known}) for q, a in raw.items()}


class _Stage:
    def __init__(self, ctx: Ctx, p: Doc) -> None:
        self.ctx = ctx
        self.wt = ctx.worktree
        self.p = p

    def save(self) -> None:
        _save(self.ctx, self.p)

    def _release(self, paths: List[str]) -> None:
        """Set (or, with []), end the spec-test release. Written at once so protected_paths sees it."""
        work.set_released(self.ctx.flow, paths)

    def log(self, text: str) -> None:
        self.p["log"].append(text)

    # -- units ------------------------------------------------------------------------------

    def resolve_stored(self) -> Dict[str, Any]:
        """
        Re-resolve the stored file entries of the todo items against the stage's start_head, in the stored form
        (a root-level './NAME' stays anchored). Returns the todo items whose entry no longer resolves, id to
        Unresolved. Nothing is dropped here: units() drops them after it has numbered the units.
        """
        p = self.p
        bad: Dict[str, Any] = {}
        tracked: Optional[List[str]] = None
        for i in p["todo"]:
            item = p["items"][i]
            if item.get("sendback") or not item.get("files"):
                continue
            if tracked is None:
                tracked = entries.tracked_files(self.ctx.worktree, str(p["start_head"]))
            paths, unresolved = entries.resolve_all_stored(item["files"], tracked)
            if unresolved:
                bad[i] = unresolved[0]
            elif paths:
                item["files"] = paths
        return bad

    def units(self) -> List[Doc]:
        p = self.p
        bad = self.resolve_stored()
        if (p.get("unit_plan") or {}).get("attempt") != p["attempt"]:
            # Numbered once per attempt, over the whole todo and before any unresolved item is dropped. Later calls
            # use this numbering, so a unit keeps its a<attempt>-<n> id (done flags and pending answers are keyed by it).
            # An unresolved item is numbered as a unit with no file, so it forms its own group and no other group moves.
            numbered = [dict(p["items"][i], files=[]) if i in bad else p["items"][i]
                        for i in p["todo"] if not p["items"][i].get("sendback")]
            p["unit_plan"] = {"attempt": p["attempt"], "groups": group_units(numbered, "a%d" % p["attempt"])}
        groups = p["unit_plan"]["groups"]
        changed = False
        for i, miss in bad.items():
            gid = next((g["id"] for g in groups if i in g["ids"]), "")
            if p["units"].get(gid, {}).get("done"):
                continue  # its unit is already done: left as it is
            p["todo"] = [t for t in p["todo"] if t != i]
            p.setdefault("unresolved", []).append({"id": i, "entry": miss.raw, "reason": miss.reason})
            self.log(_unresolved_text(i, miss.raw, miss.reason))
            changed = True
        if changed:
            self.save()
        todo = set(p["todo"])
        out: List[Doc] = []
        for g in groups:
            ids = [i for i in g["ids"] if i in todo]
            if ids:
                files = list(g["files"])
                if files:  # an empty list means no file limit, which a grant must not turn into one
                    files += [f for f in self._granted(ids) if f not in files]
                out.append(self._with_answer_release(dict(g, ids=ids, files=files)))
        notes = [i for i in p["todo"] if p["items"][i].get("sendback")]
        if notes:
            # A send-back note's points are one unit with no file limit: a human's note rarely names files reliably.
            out.append(self._with_answer_release({
                "id": SENDBACK_UNIT if p["attempt"] == 1 else "%s-a%d" % (SENDBACK_UNIT, p["attempt"]),
                "files": [], "ids": notes}))
        return out

    # -- files an answered option adds to a unit ----------------------------------------------

    def _granted(self, ids: List[str]) -> List[str]:
        """The files already added for these items. Kept by item, so a park, a stop and a second attempt keep them."""
        granted = self.p.get("granted") or {}
        return list(dict.fromkeys(str(f) for i in ids for f in granted.get(i) or []))

    def _answer_rows(self, ids: List[str]) -> List[Doc]:
        """The spec test edits the human approved for these items: {file, question, approved}, each once."""
        stored = self.p.get("answer_release") or {}
        rows: List[Doc] = []
        for i in ids:
            rows += [r for r in stored.get(i) or [] if r not in rows]
        return rows

    def _with_answer_release(self, unit: Doc) -> Doc:
        """The unit with the spec tests an answer released for its items, so a resume or a second attempt has them."""
        rows = self._answer_rows(unit["ids"])
        if rows:
            files = list(dict.fromkeys(str(r["file"]) for r in rows))
            unit["release"] = list(dict.fromkeys(list(unit.get("release") or []) + files))
            unit["answer_release"] = rows
            if unit["files"]:
                unit["files"] = list(dict.fromkeys(list(unit["files"]) + files))
        return unit

    def releasable(self, path: str) -> bool:
        """
        True for one of this flow's own spec tests, which the human's answer may release. Never a path that
        flow.yaml protects, or one that is always protected.
        """
        return (path in {_norm_path(str(f)) for f in self.ctx.flow.get("protected") or []}
                and not gitops.match_protected(path, list(self.ctx.cfg.protected_paths))
                and not repoconfig.is_always_protected(path, self.ctx.cfg))

    def _approve(self, unit: Doc, qid: str, files: List[str], approved: str) -> None:
        """
        Release spec tests to the unit because the human approved the edit. Kept by item with what was approved, so
        a park, a crash and a second attempt keep it, and the edit can be compared with it. Safe to repeat.
        """
        rows = [{"file": f, "question": qid, "approved": approved} for f in files]
        new = [r for r in rows if r not in self._answer_rows(unit["ids"])]
        for i in unit["ids"]:
            mine = self.p.setdefault("answer_release", {}).setdefault(i, [])
            mine += [r for r in rows if r not in mine]
        self._with_answer_release(unit)
        self._release(unit["release"])
        if new:
            names = [str(r["file"]) for r in new]
            self.log("Fix %s may edit spec test %s: you approved it at question %s (%s)." % (
                unit["id"], ", ".join(names), qid, approved))
            self.ctx.flow.event("release", paths=names, stage=STAGE, via="answer", unit=str(unit["id"]), question=qid)
        self.save()

    def cannot_add(self, path: str) -> str:
        """Why the driver cannot add this file to a unit's list, or "" when it can. The file need not exist yet."""
        parts = path.split("/")
        if not path or path != _norm_path(path) or path.startswith(("/", "~")) or ".." in parts or path == ".":
            return "not a plain path inside the repository"
        why = entries.shape_error(path, [])
        if why:
            return why
        if entries.has_glob(path):  # the path guard reads a listed entry as a pattern, so this could cover more files
            return "has characters the file list reads as a pattern"
        if ".git" in (part.lower() for part in parts):
            return "is inside .git"
        if gitops.match_protected(path, work.protected_paths(self.ctx, role="fixer")) and not self.releasable(path):
            return "is a protected path, which needs a release"
        target = self.wt / path
        if target.is_dir():
            return "is a directory: name one file"
        if self.wt.resolve() not in target.resolve().parents:
            return "is outside the repository"
        if gitops.git(["check-ignore", "--", path], self.wt, check=False):
            return "is ignored by git, so it would never be committed"
        return ""

    def grant(self, unit: Doc, answers: Dict[str, Answer], asked: Optional[Dict[str, Doc]] = None) -> Dict[str, Answer]:
        """
        Add the files the chosen options promise to the unit's list, and return the answers as the worker should
        read them. Each file is checked again: one that became protected since the card was shown is not added, and
        the answer says so. Nothing is added to a unit with no file limit.
        One of this flow's spec tests is released to the unit, and only by the human's answer. `asked` is what each
        question asked (questions.answered_questions), for the record of what was approved.
        """
        out: Dict[str, Answer] = {}
        for qid, a in answers.items():
            if not a.adds_files:
                out[qid] = a
                continue
            refused = {f: why for f, why in ((f, self.cannot_add(f)) for f in a.adds_files) if why}
            if a.source != "human":
                refused.update({f: "is a protected spec test, and only the person can release it" for f in a.adds_files
                                if f not in refused and self.releasable(f) and f not in (unit.get("release") or [])})
            good = [f for f in a.adds_files if f not in refused]
            approved = [f for f in good if a.source == "human" and self.releasable(f)]
            if approved:
                self._approve(unit, qid, approved, _approved_text(a, ((asked or {}).get(qid) or {}).get("options") or []))
            new = [f for f in good if f not in approved and unit["files"] and not gitops.match_any(f, unit["files"])]
            if new:
                unit["files"] = list(unit["files"]) + new
                for i in unit["ids"]:
                    rows = self.p.setdefault("granted", {}).setdefault(i, [])
                    rows += [f for f in new if f not in rows]
                self.log("Fix %s may also change %s: option %s of question %s (answered by: %s)." % (
                    unit["id"], ", ".join(new), a.option_id, qid, a.source))
                if a.source != "human":  # the merge gate lists what was added without asking
                    listed = list(self.ctx.flow.data("fix_widened").get("rows") or [])
                    listed.append({"role": "fixer", "files": new, "reason": "%s: %s" % (qid, a.text)})
                    self.ctx.flow.set_data("fix_widened", {"rows": listed})
                self.save()
                self.ctx.flow.event("release", paths=new, stage=STAGE, via="answer", unit=str(unit["id"]), question=qid)
            note = "".join(" The driver could not add %s: %s. Do not change it." % r for r in refused.items())
            if note:
                self.log("Fix %s:%s" % (unit["id"], note))
            out[qid] = dataclasses.replace(a, adds_files=tuple(good), reason=(a.reason + note).strip())
        return out

    # -- an answer that names no file: what did the human approve? ------------------------------

    def _small_call(self, role: str, schema: Doc, label: str, **values: str) -> Doc:
        """One tool-less model call. {} when it gave nothing usable; a budget or limit stop still stops the flow."""
        spec = CallSpec(role=role, prompt=prompts.render(role, **values), schema=schema, cwd=self.wt, tools=(),
                        label=label)
        try:
            result = heal.call(self.ctx, spec)
        except FlowStop as exc:
            if exc.cls not in FAILED_CALL:
                raise
            return {}
        return result.output if result.ok and isinstance(result.output, dict) else {}

    def _named_tests(self, asked: Doc) -> List[str]:
        """The releasable spec tests a question or its options name, spelled as the repository spells them."""
        tests = {f.lower(): f for f in (_norm_path(str(x)) for x in self.ctx.flow.get("protected") or [])
                 if self.releasable(f)}
        said = [_norm_path(f) for f in questions.protected_named(self.ctx, asked)]
        said += [str(f) for o in asked.get("options") or [] for f in o.get("adds_files") or []]
        return list(dict.fromkeys(tests[f.lower()] for f in said if f.lower() in tests))

    def _read_approval(self, qid: str, asked: Doc, a: Answer, files: List[str]) -> Dict[str, Tuple[str, str]]:
        """Per file, (verdict, the change in one sentence) from one small call; `unclear` where it said nothing usable."""
        options = "\n".join("- %s: %s. %s" % (o.get("id"), o.get("label"), o.get("consequence"))
                            for o in asked.get("options") or [])
        out = self._small_call(
            "approval_reader", schemas.APPROVAL_READER, "approval-%s" % qid,
            question=str(asked.get("question") or ""), options=options or "(none)",
            answer=_approved_text(a, asked.get("options") or []), files=work.list_text(files))
        read = {f: ("unclear", "") for f in files}
        for row in out.get("files") or []:
            f, verdict, change = str(row.get("file")), str(row.get("verdict")), str(row.get("change") or "").strip()
            if f in read:
                # An approval that cannot say what was approved gives the later check nothing to compare with.
                read[f] = ("unclear" if verdict == "approved" and not change else verdict, change)
        return read

    def _read_answers(self, unit: Doc, answers: Dict[str, Answer], asked: Dict[str, Doc]) -> Dict[str, Answer]:
        """
        The answers with each approval that names no file worked out. A human answer to a question about one of this
        flow's spec tests, which released none, is read by a small call. Where that cannot tell, one follow-up card
        per question and file is saved in `pending` (`asks`, `cards`) for _park_asks.
        """
        out = dict(answers)
        asks: Dict[str, Doc] = {}
        cards: List[Doc] = []
        for qid, a in answers.items():
            files = self._named_tests(asked[qid]) if a.source == "human" and qid in asked else []
            if not files or any(self.releasable(f) for f in a.adds_files):
                continue
            for n, (f, (verdict, change)) in enumerate(self._read_approval(qid, asked[qid], a, files).items(), 1):
                if verdict == "unclear":
                    cid = "%s-edit-%d" % (qid, n)
                    asks[cid] = {"question": qid, "file": f, "change": change}
                    cards.append(self._ask_card(unit, cid, f, change, asked[qid], a))
                else:
                    out[qid] = self._ruled(unit, qid, out[qid], f, verdict == "approved",
                                           "%s (%s)" % (change, _approved_text(a, asked[qid].get("options") or [])))
        if asks:
            self.p["pending"].update(answers={q: dataclasses.asdict(a) for q, a in out.items()}, asks=asks, cards=cards)
        return out

    def _ruled(self, unit: Doc, qid: str, a: Answer, path: str, yes: bool, approved: str) -> Answer:
        """The answer once it is known whether it approved an edit to `path`; a yes releases the file."""
        yes = yes and not self.cannot_add(path)
        if yes:
            self._approve(unit, qid, [path], approved)
            note = "The person approved this edit to %s: %s" % (path, approved)
        else:
            self.log("Fix %s may not edit spec test %s: question %s did not approve it." % (unit["id"], path, qid))
            note = "The person did not approve an edit to %s. Do not change it." % path
        return dataclasses.replace(a, adds_files=a.adds_files + ((path,) if yes else ()),
                                   reason=("%s %s" % (a.reason, note)).strip())

    def _ask_card(self, unit: Doc, cid: str, path: str, change: str, asked: Doc, a: Answer) -> Doc:
        """The one follow-up question about a spec test edit whose approval was unclear."""
        what = change or "make the change that question describes"
        rec = "allow" if change else "leave"
        question = {
            "id": cid, "question": "May the fixer edit %s to %s?" % (path, what[:1].lower() + what[1:].rstrip(".")),
            "context": "You were asked: %s You answered: %s It was not clear whether that lets the fixer edit this "
                       "protected test." % (asked.get("question"), _approved_text(a, asked.get("options") or [])),
            "impact": "The test says what this ticket must do, so a changed test can let a wrong result pass.",
            "options": [
                {"id": "allow", "label": "Allow this edit", "adds_files": [path],
                 "consequence": "The fixer may make this one change. The driver then compares the edit with it, and "
                                "puts the test back if it drops a check you did not approve."},
                {"id": "leave", "label": "Leave the test alone",
                 "consequence": "The test stays as it is. A finding that needs the edit may stay open, and is then "
                                "listed at the merge gate."}],
            "recommended": rec, "kind": "risk", "reversible": True, "must_ask": True, "themes": ["tests"],
            "expert_views": [{"expert": "The driver", "favours": rec, "why":
                              "The change is stated and will be checked against what you approve." if change else
                              "Nothing says exactly what the edit would be, so leaving the test alone is safer."}]}
        owner = {"unit": str(unit["id"]), "cannot_add": self.cannot_add, "releasable": self.releasable}
        card = questions.build_card(self.ctx, STAGE, questions.check_adds(question, owner))
        card["unit"] = str(unit["id"])
        card["about"] = {"findings": [str(i) for i in unit["ids"]], "files": [path]}
        return card

    def _about(self, unit: Doc, q: Doc) -> Dict[str, List[str]]:
        """
        What a worker's question concerns: the unit's findings, and the files its options add or protected files it
        names, else the files the unit may change.
        """
        files = [str(f) for o in q.get("options") or [] if isinstance(o, dict) for f in o.get("adds_files") or []]
        files += questions.protected_named(self.ctx, q)
        return {"findings": [str(i) for i in unit["ids"]],
                "files": list(dict.fromkeys(_norm_path(f) for f in files or unit["files"]))}

    def _park_asks(self) -> None:
        """Park on the follow-up cards. The progress is saved first, so a crash in between puts the same cards again."""
        self.p["phase"] = "waiting_unit"
        self.save()
        questions.save_human_cards(self.ctx, STAGE, self.p["pending"]["cards"])

    def _settle_asks(self, unit: Doc, peeked: Dict[str, Answer]) -> bool:
        """
        Fold the answered follow-up cards into the held answers. False when they are not all answered (the stage
        stays parked). Nothing is asked twice: words that are still unclear count as not approved.
        """
        pend = self.p["pending"]
        if any(cid not in peeked for cid in pend["asks"]):
            batch = questions.open_batch(self.ctx.flow)
            if batch is None or not {str(c.get("id")) for c in batch["cards"]} & set(pend["asks"]):
                self._park_asks()
            return False
        held = _load_answers(pend["answers"])
        for cid, ask in pend["asks"].items():
            a, path, qid = peeked[cid], str(ask["file"]), str(ask["question"])
            card = next(c for c in pend["cards"] if c["id"] == cid)
            asked = {"question": card["decision"], "options": card["options"]}
            change, yes = str(ask["change"]), a.option_id == "allow"
            if a.source == "human" and a.option_id not in ("allow", "leave"):
                verdict, said = self._read_approval(cid, asked, a, [path])[path]
                change, yes = said, verdict == "approved"
            said = _approved_text(a, asked["options"])
            held[qid] = self._ruled(unit, qid, held[qid], path, yes and a.source == "human",
                                    "%s (%s)" % (change, said) if change else said)
        self.p["pending"] = {**{k: pend[k] for k in ("remind", "told") if k in pend},
                             "unit": pend["unit"], "session": pend.get("session"),
                             "answers": {q: dataclasses.asdict(a) for q, a in held.items()}}
        self.save()
        return True

    def _answers(self, unit: Doc) -> Optional[Dict[str, Answer]]:
        """
        The answers the parked unit was waiting for, with every file they add granted. None when the stage has to
        park again on a follow-up card. Everything is saved before the batch is consumed, so a crash cannot lose it.
        """
        peeked = questions.peek_answers(self.ctx, STAGE)
        implement_stage.check_revisit(STAGE, peeked)
        if self.p["pending"].get("asks") and not self._settle_asks(unit, peeked):
            return None
        if self.p["pending"].get("answers") is not None:
            held = _load_answers(self.p["pending"]["answers"])
            questions.take_answers(self.ctx, STAGE)
            return held
        asked = questions.answered_questions(self.ctx, STAGE)
        granted = self._read_answers(unit, self.grant(unit, peeked, asked), asked)
        if self.p["pending"].get("asks"):
            self._park_asks()
            return None
        # A resume after a crash tells the worker again what was approved, or what comes with a reminder.
        if granted and (unit.get("answer_release") or self.p["pending"].get("remind")):
            self.p["pending"]["answers"] = {q: dataclasses.asdict(a) for q, a in granted.items()}
            self.save()
        return {**questions.take_answers(self.ctx, STAGE), **granted}

    def prompt(self, unit: Doc) -> str:
        p = self.p
        if str(unit["id"]).startswith(SENDBACK_UNIT):
            body = ("- Notes from the human reviewing this change before merge. Act on each point:\n%s"
                    % work.cap("\n".join(_note_text(p["items"][i], p["evidence"].get(i, "") if p["attempt"] > 1 else "")
                                         for i in unit["ids"]), 8000))
        else:
            body = "\n".join(_item_text(p["items"][i], p["evidence"].get(i, "") if p["attempt"] > 1 else "")
                             for i in unit["ids"])
        allowed = work.list_text(unit["files"], "Any file except the protected paths below.")
        return prompts.render("fix_unit", items=body, allowed=allowed,
                              protected=work.list_text(work.protected_paths(self.ctx, role="fixer")),
                              interfaces=plan_interfaces.interfaces_text(plan_interfaces.plan_of(self.ctx)),
                              directions=voice.directions_text(self.ctx.flow),
                              human_results=human_steps.results_block(self.ctx.flow),
                              earlier_answers=repeats.block(self._earlier(unit)))

    # -- questions the human already answered (#1553) ----------------------------------------

    def _earlier(self, unit: Doc, q: Optional[Doc] = None) -> List[Doc]:
        """The human's answers in this flow about this unit's findings or files (or what `q` concerns), newest first."""
        files = [*unit["files"], *(unit.get("release") or []), *(str(r["file"]) for r in unit.get("answer_release") or [])]
        files += self._about(unit, q)["files"] if q is not None else []
        return flow_rulings.relevant(self.ctx.flow, self.ctx.repo, [str(i) for i in unit["ids"]],
                                     [_norm_path(f) for f in files])

    def _sort_repeats(self, unit: Doc, u: Doc, qs: List[Doc], stopped: bool) -> Tuple[List[Doc], Dict[str, Doc]]:
        """
        The questions to remind the worker about, as {question, earlier}, and by id those it was reminded of already and
        asks again, as the card shows them. Every other question is a new one. The worker is reminded once per
        question and once per earlier answer, so the reminders end. `stopped`: these questions were held when a run
        stopped after the reminder, before the worker replied.
        """
        remind: List[Doc] = []
        again: Dict[str, Doc] = {}
        done = u.get("reminded") or {}
        for q in qs:
            rows = self._earlier(unit, q)
            mark = done.get(repeats.same_id(q.get("id")))
            if mark is not None:  # its latest form, when the answer was changed since
                earlier = next((r for r in rows if r["id"] == mark["earlier"]["id"]), mark["earlier"])
            else:
                earlier = repeats.find(self.ctx, q, rows)
            if not earlier:
                continue
            if mark is None and all(m["earlier"]["id"] != earlier["id"] for m in done.values()):
                remind.append({"question": q, "earlier": earlier})
                continue
            again[str(q.get("id"))] = repeats.asked_again(
                q, earlier, "the run stopped before the worker replied to the reminder" if stopped else "")
        return remind, again

    def _note(self, text: str) -> None:
        """Say it in the fix step's record and, at once, in the journal."""
        self.log(text)
        record.journal(self.ctx.flow, text)

    def _reminder_ended(self, unit: Doc, u: Doc, outcome: str, only: Optional[List[str]] = None) -> None:
        """Record how each open reminder (or those of the earlier answers in `only`) ended: once per reminder."""
        said = {"carried_out": "carried on without asking again", "asked_again": "asked again; the question is yours",
                "stopped": "stopped without finishing"}[outcome]
        for mark in (u.get("reminded") or {}).values():
            if mark["outcome"] or (only is not None and mark["earlier"]["id"] not in only):
                continue
            mark["outcome"] = outcome
            self._note("Fix %s: reminded that you answered question %s (as %s), the worker %s." % (
                unit["id"], mark["asked"], mark["earlier"]["id"], said))
            self.ctx.flow.event("repeat_question", unit=str(unit["id"]), question=mark["asked"],
                                earlier=mark["earlier"]["id"], outcome=outcome)

    def _resume(self, unit: Doc, u: Doc, session: Optional[str], answers: Dict[str, Answer], remind: List[Doc],
                message: str) -> CallResult:
        """
        Resume the worker with the answers and the reminders. A reminder is marked given, and the questions and the
        answers sent with it are held, before the call: a run that stops here asks the human next, not the worker.
        """
        p, uid = self.p, str(unit["id"])
        text = questions.answers_for_prompt(answers)
        if remind:
            for pair in remind:
                q, earlier = pair["question"], pair["earlier"]
                u.setdefault("reminded", {})[repeats.same_id(q.get("id"))] = {
                    "asked": str(q.get("id")), "outcome": "",
                    "earlier": {k: earlier[k] for k in ("id", "question", "answer", "answer_text")}}
            p["pending"] = {"unit": uid, "session": session, "questions": [r["question"] for r in remind],
                            "reminded": True, "told": {q: dataclasses.asdict(a) for q, a in answers.items()}}
            self.save()
            for pair in remind:
                qid, eid = str(pair["question"].get("id")), str(pair["earlier"]["id"])
                self._note("Fix %s asked question %s, which you answered as %s. The worker was reminded once." % (uid, qid, eid))
                self.ctx.flow.event("repeat_question", unit=uid, question=qid, earlier=eid, outcome="reminded")
            text = "\n\n".join(t for t in (text, repeats.reminder_text(remind)) if t)
        result, blocked = work.guard_blocked(
            work.resume_worker, self.ctx, "fixer", session, self.prompt(unit), text, unit["files"], message,
            "unit-%s-answers" % uid,
            done_when=lambda: work.unit_files_touched(self.ctx, unit["files"], str(u.get("base") or "")))
        if blocked:
            raise blocked
        p["pending"] = {}
        if remind:
            self.save()
        return cast(CallResult, result)

    def run_unit(self, unit: Doc) -> bool:
        """Run one unit. True when the stage parked for the human."""
        uid = str(unit["id"])
        # Spec test files released for this unit's findings (spec_weaken.release_for) stop being protected while the
        # unit's fixer runs (work.protected_paths reads this). The release ends when the unit ends, on every
        # exit except a park: the finally below clears it, so a stop or a crash cannot leave it set.
        released = list(unit.get("release") or [])
        auto = list(unit.get("auto_release") or [])
        approved = {str(r["file"]) for r in unit.get("answer_release") or []}  # logged when the answer released them
        other = [f for f in released if f in auto or f not in approved]
        if other:
            self.log("Fix %s may edit spec test file(s) released %s: %s." % (
                uid, "automatically" if auto else "by the human", ", ".join(other)))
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
        if u.get("worked"):  # stopped while the approved edits were being checked: the fixer is not run again
            return self._end_unit(unit, u, str(u.get("summary") or ""))
        try:
            result = self._work_unit(unit, u)
        except heal.UnitUnfinished as stop:
            # A fixer that could not finish is not a stop: its work so far is committed, the
            # verifier rules on each finding, and what it left stays open for the merge gate.
            left = "; ".join(stop.remaining) or "(not stated)"
            self.log("Fix %s was left unfinished. Left: %s" % (uid, left))
            ctx.flow.event("heal", cls="unit-shortfall", action="fix left open for the merge gate", unit=uid)
            p["pending"] = {}
            self._reminder_ended(unit, u, "stopped")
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
            self._reminder_ended(unit, u, "stopped")
            u["unfinished"] = True
            summary = "blocked: " + stop.reason
        else:
            if result is None:
                return True
            self._reminder_ended(unit, u, "carried_out")
            summary = str((result.output or {}).get("summary") or "")
        return self._end_unit(unit, u, summary)

    def _end_unit(self, unit: Doc, u: Doc, summary: str) -> bool:
        """End the release, check the spec tests the unit edited, and mark it done. Always False: nothing parks here."""
        p = self.p
        self._release([])
        if unit.get("answer_release"):
            u["worked"], u["summary"] = True, summary
            self.save()
            self.check_approved(unit, u)
        self.guard_spec(unit, u)
        head = gitops.head_sha(self.wt)
        u["done"] = True
        u["commit"] = head if head != u.get("base") else None
        u["summary"] = summary
        p["phase"] = "units"
        self.save()
        return False

    def guard_spec(self, unit: Doc, u: Doc) -> None:
        """
        Check each automatically released spec test file once the unit's fixer is done. An edit that would
        weaken the test (spec_weaken.weakened) is put back to the file's content at the unit's start, keeping
        the unit's other edits, and the unit's findings on that file are left open with the reason. A file the
        human's answer also released is left to check_approved.
        """
        base, p = str(u.get("base") or ""), self.p
        approved = {str(r["file"]) for r in unit.get("answer_release") or []}
        for path in unit.get("auto_release") or [] if base else []:
            if path in approved:
                continue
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

    def check_approved(self, unit: Doc, u: Doc) -> None:
        """
        Compare each edit to a spec test the human's answer released with what they approved. An edit within the
        approval stays, also when it drops a check they agreed to drop. One that goes beyond it is put back to the
        file's content at the unit's start, keeping the unit's other edits, and the findings stay open with the reason.
        """
        base, p = str(u.get("base") or ""), self.p
        rows: Dict[str, List[Doc]] = {}
        for r in unit.get("answer_release") or [] if base else []:
            rows.setdefault(str(r["file"]), []).append(r)
        ruled = u.setdefault("approved_checks", {})  # kept, so a stop between two files does not judge one twice
        for path, mine in rows.items():
            if path not in ruled:
                diff = gitops.git(["diff", base, "--", path], self.wt, check=False)
                if not diff.strip():
                    continue
                lost = self._beyond_approval(unit, base, path, mine, diff)
                ruled[path] = lost
                qids = ", ".join(dict.fromkeys(str(r["question"]) for r in mine))
                why = "spec test edit put back: it goes beyond what you approved at question %s (%s)" % (qids, lost)
                p.setdefault("approved_edits", []).extend(dict(r, kept=not lost, why=lost) for r in mine)
                if lost:
                    self.log("Fix %s: %s: %s." % (unit["id"], path, why))
                    for i in unit["ids"]:
                        p.setdefault("reverted", {})[i] = why
                else:
                    self.log("Fix %s edited spec test %s as you approved at question %s." % (unit["id"], path, qids))
                self.save()
            if ruled[path]:
                if gitops.git(["ls-tree", base, "--", path], self.wt, check=False).strip():
                    gitops.git(["checkout", base, "--", path], self.wt)
                else:
                    gitops.git(["rm", "-q", "--cached", "--ignore-unmatch", "--", path], self.wt)
                    (Path(self.wt) / path).unlink(missing_ok=True)
                gitops.commit_all(self.wt, "flow3 #%d fix %s: put back spec test %s" % (
                    self.ctx.issue, unit["id"], path), paths=[path])

    def _beyond_approval(self, unit: Doc, base: str, path: str, rows: List[Doc], diff: str) -> str:
        """What the edit stops proving that the human did not approve, or "" when it stays within the approval."""
        before = gitops.git(["show", "%s:%s" % (base, path)], self.wt, check=False)
        f = Path(self.wt) / path
        reasons = spec_weaken.weakened(before, f.read_text(errors="replace"), path) if f.is_file() \
            else ["the test file was deleted"]
        out = self._small_call(
            "approval_judge", schemas.APPROVAL_JUDGE, "unit-%s-approved-edit" % unit["id"], file=path,
            approved="\n".join("- Question %s: %s" % (r["question"], r["approved"]) for r in rows),
            reasons=work.list_text(reasons, "(nothing found)"), diff=work.cap(diff))
        if out.get("verdict") == "within_approval":
            return ""
        if out.get("verdict") == "beyond_approval":
            return str(out.get("no_longer_proven") or "").strip() or "; ".join(reasons) or "it was not what you approved"
        # No ruling: an edit that drops nothing is kept, any other is not.
        return "it could not be checked against your approval, and %s" % "; ".join(reasons) if reasons else ""

    def _work_unit(self, unit: Doc, u: Doc) -> Optional[CallResult]:
        """The fixer call, its question rounds and the check. None when the stage parked for the human."""
        ctx, p = self.ctx, self.p
        uid = str(unit["id"])
        message = "flow3 #%d fix %s: %s" % (ctx.issue, uid, ", ".join(unit["ids"]) or "notes from the merge gate")
        pend = p["pending"]
        told: Dict[str, Answer] = {}  # answers a stopped run may not have delivered, sent with the next ones
        stopped = False
        if pend.get("unit") == uid and pend.get("questions"):
            stopped = bool(pend.get("reminded"))
            told = _load_answers(pend.get("told") or {})
            if not stopped:
                # The last run stopped at the question-round cap with these still open: ask them, on a fresh budget.
                u["asked"] = 0
            result = work.held_result("fixer", pend.get("session"), pend["questions"])
        elif pend.get("unit") == uid:
            answers = self._answers(unit)
            if answers is None:
                return None
            result = self._resume(unit, u, pend.get("session"), {**_load_answers(pend.get("told") or {}), **answers},
                                  list(pend.get("remind") or []), message)
        else:
            u["base"] = gitops.head_sha(self.wt)
            self.save()
            result = work.run_unit_checked(ctx, unit, "fixer", self.prompt(unit), message, check=False)[0]
        while work.needs_answers(result):
            qs = work.asked_questions(result)
            remind, again = self._sort_repeats(unit, u, qs, stopped)
            stopped = False
            left = [q for q in qs if not any(q is r["question"] for r in remind)]
            if remind and not left:  # only repeats: a reminder is not a question round
                result, told = self._resume(unit, u, result.session_id, told, remind, message), {}
                continue
            u["asked"] += 1
            held = {"told": {q: dataclasses.asdict(a) for q, a in told.items()}} if told else {}
            if u["asked"] > MAX_QUESTION_ROUNDS:
                p["pending"] = {"unit": uid, "session": result.session_id, "questions": qs, **held}
                self.save()
                raise work.question_cap_stop("implement", "the fix for %s kept asking questions instead of finishing"
                                             % uid, qs, u["asked"] - 1)
            auto, cards = questions.resolve(ctx, STAGE, left, owner={
                "unit": uid, "files": [str(f) for f in unit["files"]], "unit_ids": [uid],
                "cannot_add": self.cannot_add, "releasable": self.releasable,
                "about": lambda q: self._about(unit, q), "asked_again": again}, propose=True,
                repair=implement_stage.worker_repair(ctx, "fixer", result.session_id, self.prompt(unit),
                                                     [str(f) for f in unit["files"]], message, "fix-unit-%s-repair" % uid))
            self._reminder_ended(unit, u, "asked_again", [a["id"] for a in again.values()])
            if cards:
                p["pending"] = {"unit": uid, "session": result.session_id, **held, **({"remind": remind} if remind else {})}
                p["phase"] = "waiting_unit"
                self.save()
                return None
            p["pending"] = {}
            result, told = self._resume(unit, u, result.session_id, {**told, **self.grant(unit, auto)}, remind, message), {}
        self._release([])  # the unit's fixer is finished: the per-unit check fixer must not see the release
        if ctx.cfg.check_per_unit:
            work.check_unit_or_blocked(ctx, unit["files"])  # a blocked fixer leaves the red for the merge gate
        return result

    def check_attempt(self, units: List[Doc]) -> None:
        """
        The checks after an attempt's last unit: the fast check, unless `check.per_unit` ran it after each unit,
        then the ticket's own tests. A fixer for either may edit any of the units' files. The attempt counts as
        checked only when both returned, so a resume after a stop runs them again.
        """
        p = self.p
        attempt = str(p["attempt"])
        if not units or attempt in p.setdefault("checked", []):
            return
        # A missing check.tests stops here, before a check or a check fixer is paid for.
        work.require_tests_command(self.ctx, work.ticket_test_files(self.ctx))
        allowed: List[str] = []
        for unit in units:
            if not unit["files"]:  # a unit with no file limit: the fixer has none either
                allowed = []
                break
            allowed += [str(f) for f in unit["files"] if str(f) not in allowed]
        if not self.ctx.cfg.check_per_unit:
            work.check_unit_or_blocked(self.ctx, allowed)  # a blocked fixer leaves the red for the merge gate
        work.check_ticket_tests(self.ctx, allowed)  # the ticket's own tests, so check.fast need not run them
        p["checked"].append(attempt)
        self.save()

    # -- verify -----------------------------------------------------------------------------

    def verify(self, ids: List[str]) -> Dict[str, Tuple[bool, str]]:
        ctx, p = self.ctx, self.p
        diff = work.cap(gitops.git(["diff", p["start_head"], "HEAD"], self.wt))
        files = [f for f in gitops.git(["diff", "--name-only", p["start_head"], "HEAD"], self.wt).splitlines() if f]
        view = [{k: p["items"][i][k] for k in ("id", "title", "detail", "file", "line", "fix")} for i in ids]
        wanted = self.regressions_wanted()
        prompt = prompts.render("fix_verify", findings=json.dumps(view, indent=2),
                                files=work.list_text(files, "(the fixers changed no files)"), diff=diff or "(empty diff)",
                                regressions=REGRESSIONS_TEXT if wanted else "")
        spec = CallSpec(role="fix_verify", prompt=prompt, schema=schemas.FIX_VERIFY, cwd=self.wt,
                        tools=work.READ_TOOLS, allowed_tools=work.READ_TOOLS, label="fix-verify-%d" % p["attempt"])
        result = heal.call(ctx, spec)
        if not result.ok or not isinstance(result.output, dict):
            raise FlowStop("runner", "the fix verifier returned no usable result",
                           evidence=(result.result_text or result.subtype or "")[:300] or None)
        if wanted:  # the latest verify's list wins: it read the fix as it is now
            p["regressions"] = _regressions(result.output.get("regressions"), p["review_round"])
        out: Dict[str, Tuple[bool, str]] = {}
        for r in result.output.get("results") or []:
            if isinstance(r, dict) and str(r.get("finding_id")) in ids:
                out.setdefault(str(r["finding_id"]), (r.get("addressed") is True, str(r.get("evidence") or "")))
        return out

    def regressions_wanted(self) -> bool:
        """True when no review round will read this fix: the round it fixes was the last one (light path or
        the round cap), and no send-back drove it. Then the fix check also looks for regressions."""
        if self.p.get("sendback"):
            return False
        reviews = self.ctx.flow.data("review").get("rounds") or []
        last = bool(reviews and isinstance(reviews[-1], dict) and reviews[-1].get("last_round"))
        return last or int(self.p.get("review_round") or 0) >= config.MAX_REVIEW_ROUNDS - 1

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
        notes = {i for i, item in p["items"].items() if item.get("sendback")}
        entry = {"review_round": p["review_round"], "fixed": [i for i in p["fixed"] if i not in notes],
                 "open": [i for i in p["todo"] if i not in notes] + list(p.get("blocked") or [])
                         + [str(u["id"]) for u in p.get("unresolved") or []] + [i for i in reverted if i not in notes],
                 "sendback_fixed": [i for i in p["fixed"] if i in notes],
                 "sendback_open": [i for i in p["todo"] if i in notes] + [i for i in reverted if i in notes],
                 "head": gitops.head_sha(self.wt), "reasons": reverted, "spec_auto_edited": sorted(set(p.get("auto_edited") or [])),
                 # each spec test edit the human approved: {file, question, approved, kept, why it was put back}
                 "spec_approved_edited": list(p.get("approved_edits") or []),
                 # the fix check's evidence per finding, and the fixes it ruled not addressed: the next review
                 # round raises those again (#1117)
                 "evidence": dict(p.get("evidence") or {}), "not_landed": list(p["todo"]),
                 # defects the last fix check found the fix introduced; no review reads them, so the merge
                 # gate lists them as open
                 "regressions": list(p.get("regressions") or [])}
        if p.get("finish"):
            entry["finished_by"] = p["finish"]
        p["result"] = entry
        self.save()
        return publish(ctx, p)


REGRESSIONS_TEXT = """## Regressions

No review round reads this fix after you, so also list, under `regressions`, each defect the fix itself
introduced in the code it touches or the code that calls it: a real bug, a broken caller, a lost check.
Use the reviewers' finding shape (id, lens, file, line, severity, title, detail, suggestion). Do not
re-raise the findings above, and do not report problems the fix did not cause. Leave `regressions`
empty when you find none.
"""


def _regressions(raw: Any, review_round: int) -> List[Doc]:
    """The verifier's regressions, renumbered g<round>-<k> under the lens "Fix check"."""
    out: List[Doc] = []
    for f in raw if isinstance(raw, list) else []:
        if isinstance(f, dict) and str(f.get("title") or "").strip():
            out.append(dict(f, id="g%d-%d" % (review_round, len(out) + 1), lens="Fix check", source="fix_check"))
    return out


def publish(ctx: Ctx, p: Doc) -> StageResult:
    """
    Append the round entry (once), write the record, update the must-do list, run the pre-ship gate, and clear
    the working state. Safe to re-enter: a gate waiting for the human returns needs_human again.
    """
    flow = ctx.flow
    data = flow.data(STAGE)
    rounds = list(data.get("rounds") or [])
    entry = p["result"]
    if len(rounds) == p["stage_run"]:
        data["rounds"] = rounds + [entry]
        flow.set_data(STAGE, data)
    if not p.get("recorded"):
        _write_record(ctx, p, entry)
        # The review round this fixed was the last one (light path or round cap) and no send-back drove it. A retry
        # from the pre-ship gate goes where the round it retries was going.
        reviews = flow.data("review").get("rounds") or []
        after_last = bool(reviews and reviews[-1].get("last_round")) and not p.get("sendback")
        if p.get("finish"):  # a finish round is the last: it ships without a review (#1176)
            after_last = True
            flow.set_data("finish", {"model": p["finish"], "done": True})
            record.journal(flow, "Finished by %s, not reviewed." % p["finish"])
        if "after_last" in p:
            after_last = bool(p["after_last"])
        p["after_last"] = after_last
        mustdo.mark_fixed(flow, mustdo.fixed_finding_ids(flow) + list(entry.get("sendback_fixed") or []))
        signoff.drop_fixed(flow, mustdo.fixed_finding_ids(flow))
        if after_last:
            added = mustdo.add_cap(flow)
            if added:
                record.journal(flow, "Serious findings still open at the review cap, added to the must-do list: %s."
                               % ", ".join(added))
        # The gate runs before ship, and after any round a send-back drove (so a send-back cannot loop through
        # review and fix unseen).
        p["gating"] = bool(after_last or p.get("sendback") or p.get("retry"))
        p["recorded"] = True
        _save(ctx, p)
    if p.get("gating"):
        held = _gate(ctx, p)
        if held is not None:
            return held
    flow.set_data(PROGRESS, {})
    return StageResult("done", {"after_last_review": bool(p["after_last"])})


def _write_record(ctx: Ctx, p: Doc, entry: Doc) -> None:
    flow = ctx.flow
    given = [_item_text(i, "") for i in p["items"].values() if not i.get("sendback")]
    if p["sendback"]:
        given.append("- Send-back points from the merge gate:\n%s" % work.cap(p["sendback"], 2000))
    units = ["%s: commit %s. %s" % (uid, u.get("commit") or "(no change)", u.get("summary", ""))
             for uid, u in p["units"].items()]
    sections = [("Given", "\n".join(given) or "(nothing to fix)"),
                ("Did", "%s\n\n%s" % (work.list_text(units, "(no units ran)"), work.list_text(p["log"], ""))),
                ("Fixed", work.list_text(list(entry["fixed"]) + list(entry.get("sendback_fixed") or []))),
                ("Left open", work.list_text(list(entry["open"]) + list(entry.get("sendback_open") or [])))]
    record.write_step_record(flow, STAGE, sections)
    record.journal(flow, "Fix round for review round %d: %d fixed, %d left open%s." % (
        entry["review_round"], len(entry["fixed"]), len(entry["open"]),
        "; send-back points done %d, not done %d" % (len(entry.get("sendback_fixed") or []),
                                                     len(entry.get("sendback_open") or [])) if p["sendback"] else ""))


# -- the pre-ship gate (#1176) ------------------------------------------------------------------

def _wants_own_pr(p: Doc, ids: List[str]) -> bool:
    """True when an open item, its fix, or a fixer that worked on it says the work needs its own pull request."""
    items = [p["items"][i] for i in ids if i in p.get("items", {})]
    words = [str(x.get(k) or "") for x in items for k in ("title", "detail", "fix")]
    words += [str(u.get("summary") or "") for u in (p.get("units") or {}).values()
              if str(u.get("summary") or "").startswith("blocked")]
    return any(_OWN_PR.search(w) for w in words)


def gate_question(card_id: str, rows: List[Doc], retried: bool, note: str = "", unresolved: Any = (),
                  own_pr: bool = False) -> Doc:
    """
    The one card that lists the open must-do items and asks what to do before this ships. `unresolved` holds the
    _unresolved_text lines of the items whose file entry the driver could not turn into a path: for those a bare
    retry would not work, so the card says so and does not recommend one. `own_pr` says the items need a pull request
    of their own, so the card recommends doing them first.
    """
    listing = ["%d. %s" % (k, mustdo.plain(r)) for k, r in enumerate(rows, 1)]
    if note:
        listing.append(note)
    lines = [str(x) for x in unresolved or []]
    if lines:
        listing += lines
        listing.append("The file entry for these items cannot be turned into a path, so another fix round cannot close "
                       "them, with or without a note. File them, leave them with a reason, or take them over by hand.")
    opts = [
        {"id": GATE_RETRY, "label": "Try again",
         "consequence": "One more fix round on just these items, with any note you add; then this question "
                        "comes back for whatever is still open."},
        {"id": common.DO_FIRST_OPTION, "label": "Do this first, then rebase",
         "consequence": "One issue for just these items is filed (or name an existing one as #N) and queued in Tower "
                        "to start now, in its own pull request. This ticket waits until that is merged, then brings "
                        "the merged work into its branch and goes on."},
        {"id": common.FILE_BLOCKED_OPTION, "label": "File it, blocked by this ticket",
         "consequence": "One issue listing these items is filed (or name an existing one as #N) and queued in Tower "
                        "to start once this ticket is done; this goes on without them."},
        {"id": common.FILE_OPTION, "label": "File it for later",
         "consequence": "One issue listing these items is filed (or name an existing one as #N) and not queued; "
                        "this goes on without them."},
        {"id": common.LEAVE_OPTION, "label": "Leave as-is (say why)",
         "consequence": "This goes on without them; your reason is shown at the merge gate. A reason is required."},
        {"id": GATE_HAND, "label": "Take over by hand",
         "consequence": "The flow stops; you finish them in the worktree, commit, and resume the flow."},
    ]
    # A bare retry does not help an item whose entry cannot resolve, so the card does not recommend one for it.
    rec = common.DO_FIRST_OPTION if own_pr else common.FILE_BLOCKED_OPTION if (retried or lines) else GATE_RETRY
    return {"id": card_id,
            "question": "%d item%s this ticket must not ship without %s still open. What should happen?"
                        % (len(rows), "" if len(rows) == 1 else "s", "is" if len(rows) == 1 else "are"),
            "context": "\n".join(listing), "options": opts, "recommended": rec, "kind": "behaviour",
            "reversible": True, "must_ask": True, "themes": ["must-do"],
            "outcome": next(o["consequence"] for o in opts if o["id"] == rec),
            "expert_views": [{"expert": "The must-do rule", "favours": rec,
                              "why": "A fix you asked for, a send-back point, or a serious finding at the review cap "
                                     "does not ship open without your decision."
                                     + (" A retry already ran." if retried else "")
                                     + (" These need a pull request of their own, which a fix round cannot make."
                                        if own_pr else "")}]}


def _human_words(a: Any) -> str:
    """What the human said beyond picking the option: the reason, or text that is not just the option label."""
    reason = str(a.reason or "").strip()
    if reason:
        return reason
    text = str(a.text or "").strip()
    labels = {"try again", "file a follow-up issue", "file it for later", "file it, blocked by this ticket",
              "leave as-is (say why)", "take over by hand", "leave", "retry", "hand", common.FILE_OPTION,
              common.FILE_BLOCKED_OPTION, common.FILE_START_OPTION, common.DO_FIRST_OPTION,
              "do this first, then rebase"}
    return "" if text.lower() in labels else text


def _gate(ctx: Ctx, p: Doc) -> Optional[StageResult]:
    """The pre-ship gate: None when nothing on the must-do list is open, else the stage parks (or stops)."""
    flow = ctx.flow
    g = p.setdefault("gate", {"card": "", "asks": 0, "note": ""})
    if g.get("applying"):  # an earlier run stopped while acting on this answer
        done = _act_on(ctx, p)
        if done is not None:
            return done
    elif g.get("card"):
        if not questions.peek_answers(ctx, STAGE):
            return StageResult("needs_human", {})
        if questions.put_back_typed(ctx, STAGE, lambda qid: qid == g["card"]):
            return StageResult("needs_human", {})  # typed words decide nothing here; the follow-up card does (#1232)
        a = questions.peek_answers(ctx, STAGE).get(g["card"])
        if a is None:
            questions.take_answers(ctx, STAGE)
            g["card"] = ""
            _save(ctx, p)
        else:
            g["applying"] = {"card": g["card"], "ids": list(g.get("ids") or []), "answer": dataclasses.asdict(a)}
            _save(ctx, p)
            done = _act_on(ctx, p)
            if done is not None:
                return done
    if g.get("prereq"):
        _await_prereq(ctx, p)
    rows = mustdo.open_items(flow)
    if not rows:
        return None
    g["asks"] = int(g.get("asks") or 0) + 1
    card_id = "mustdo-%d-%d" % (p["stage_run"], g["asks"])
    open_ids = {str(r["id"]) for r in rows}
    stuck = [_unresolved_text(str(u["id"]), str(u["entry"]), str(u["reason"])) for u in p.get("unresolved") or []
             if str(u["id"]) in open_ids]
    q = gate_question(card_id, rows, bool(p.get("retry")), str(g.get("note") or ""), stuck,
                      _wants_own_pr(p, [str(r["id"]) for r in rows]))
    g.update({"card": card_id, "ids": [str(r["id"]) for r in rows], "note": ""})
    _save(ctx, p)
    auto, cards = questions.resolve(ctx, STAGE, [q])
    record.journal(flow, "Must-do items still open before ship: %s. Asked you what to do."
                   % ", ".join(g["ids"]))
    if not cards:  # a must_ask card always reaches the human; this is only a guard
        raise FlowStop("human", "the must-do gate could not ask: %s are still open" % ", ".join(g["ids"]))
    return StageResult("needs_human", {})


def _act_on(ctx: Ctx, p: Doc) -> Optional[StageResult]:
    """Consume and act on the answer saved in g["applying"], and clear it once acted on, so a run that stops halfway
    finishes it on resume."""
    g = p["gate"]
    now = g["applying"]
    if now["card"] in questions.peek_answers(ctx, STAGE):
        questions.take_answers(ctx, STAGE)
    done = _apply_gate(ctx, p, review_stage._saved_answer(now["answer"]), list(now["ids"]))
    if done is None:
        g.pop("applying", None)
        g["card"] = ""
        _save(ctx, p)
    return done


def _await_prereq(ctx: Ctx, p: Doc) -> None:
    """Stop with class `dependency` until the issue that goes first is closed by a merge, then record its items. An
    issue closed with nothing to show it was merged ends the wait with nothing recorded, so the gate asks again."""
    g = p["gate"]
    pre = g["prereq"]
    n = int(pre["issue"])
    tried = ["read issue #%d from the provider" % n] + ([str(pre["line"])] if pre.get("line") else [])
    try:
        state = str(ctx.provider.get_issue(n).state or "")
        # The wording is the worktree stage's: stop_copy.waiting_on reads the issue number out of it.
        if state.lower() not in ("closed", "merged"):
            raise FlowStop("dependency", "issue #%d depends on #%d, which is not merged yet (state: %s)"
                           % (ctx.issue, n, state or "unknown"), tried=tried)
        closure = None if pre.get("accepted") else ctx.provider.issue_closures([n]).get(n)
    except ProviderError as exc:
        raise FlowStop("dependency", "issue #%d depends on #%d, which could not be read (%s)" % (ctx.issue, n, exc),
                       tried=tried)
    g.pop("prereq")
    if pre.get("accepted") or (closure is not None and closure.kind in ("pr", "commit")):
        # Recorded before the wait is dropped: a crash between the two repeats this and changes nothing.
        mustdo.dispose(ctx.flow, pre["ids"], "first", "", n)
        record.journal(ctx.flow, "#%d is merged, so this ticket goes on; the updated base is merged in before it ships."
                       % n)
    else:
        g["unproven"] = sorted({*(g.get("unproven") or []), n})
        g["note"] = ("#%d was closed, but nothing shows a merge closed it. If its work is on %s, pick \"Do this first, "
                     "then rebase\" again and name #%d." % (n, ctx.cfg.base, n))
        record.journal(ctx.flow, "#%d was closed with no merge to show for it; asking again." % n)
    _save(ctx, p)


def _do_first(ctx: Ctx, p: Doc, a: Any, ids: List[str], named: Optional[int]) -> None:
    """File or link the issue that must merge before this ticket, and save the wait on it. When that cannot be done,
    leave a note for the next card instead."""
    g = p["gate"]
    refused = ""
    if a.source != "human":
        refused = "only you can put other work ahead of this ticket"
    elif named == ctx.issue:
        refused = "#%d is this ticket" % ctx.issue
    elif named is not None:
        loop = tickets.waits_on(ctx.repo, ctx.issue, named)
        if loop:
            refused = "#%d already waits on this ticket (%s)" % (named, loop)
    if not refused:
        try:
            got = _file_items(ctx, p, ids, "now", named, first=True)
            if got.issue is not None:
                g["prereq"] = {"issue": got.issue, "ids": ids, "line": got.line,
                               "accepted": named is not None and named in (g.get("unproven") or [])}
                record.journal(ctx.flow, "This ticket now waits for #%d to merge: %s." % (got.issue, got.line))
                return
            refused = got.line
        except FlowStop as exc:  # its text is refused: ask again, or the saved answer is replayed forever
            refused = exc.reason
    g["note"] = "This ticket is not waiting on anything yet: %s. Nothing was recorded; pick again." % refused
    record.journal(ctx.flow, "Do this first was not set up (%s); asking again." % refused)


def _file_items(ctx: Ctx, p: Doc, ids: List[str], timing: common.Timing, named: Optional[int],
                human: bool = True, first: bool = False) -> followups.Outcome:
    """File one issue for the must-do items `ids`, or link the issue the human named, and queue it by `timing`.
    A filing that failed on an earlier card for the same items is picked up again under its own key. An answer that is
    not the human's own (`human` off) goes on the sign-off list instead: ok, with no issue yet. `first` words the
    issue as work that lands before this ticket."""
    g = p["gate"]
    card = str((g.get("applying") or {}).get("card") or g.get("card") or "mustdo")
    filed: Dict[str, Doc] = g.setdefault("filed", {})
    if card not in filed:
        filed[card] = next((x for x in filed.values() if x.get("ids") == ids and not x.get("issue")
                                  and bool(x.get("first")) == first), {"ids": ids})
        if first:
            filed[card]["first"] = True
    rec = filed[card]
    if named is not None and not rec.get("issue"):
        rec.update(issue=named, named=True)
    rows = {str(x["id"]): x for x in mustdo.items(ctx.flow)}
    listing = "\n".join("- %s" % common.sanitize_body(mustdo.plain(rows[i])) for i in ids if i in rows)
    title = "Follow-up to #%d: items left open" % ctx.issue
    key = str(rec.get("key") or finding_key("", "%s %s %s" % (ctx.flow.path.name, card, " ".join(ids))))
    body = "Left open when #%d shipped:\n\n%s" % (ctx.issue, listing)
    if first:
        title = "Land first, before #%d: %s" % (ctx.issue, _short(rows, ids))
        fixes = [common.sanitize_body(str(p["items"][i]["fix"])) for i in ids if p["items"].get(i, {}).get("fix")]
        body = ("#%d waits until this is merged. Land only this work, in its own pull request:\n\n%s\n\n%s"
                "The code may already be written on #%d's local branch, at commit %s. Take only the part named here "
                "and leave out everything that uses it; #%d brings the rest."
                % (ctx.issue, listing, "What was asked for:\n\n%s\n\n" % "\n\n".join(fixes) if fixes else "",
                   ctx.issue, gitops.head_sha(ctx.worktree), ctx.issue))
    marker = render_marker(Marker(key=key, flow=ctx.flow.path.name, pr=None, severity="", files=()))
    finding = followups.Finding(fid="mustdo-%s" % "-".join(ids)[:60], key=key, title=title, body=body, marker=marker,
                                what="the open must-do items", find=lambda: followups.NO_MATCH)
    if not human and not rec.get("issue") and signoff.enabled(ctx.cfg):
        words = signoff.add(ctx, rec, finding, lambda: _save(ctx, p), source="settled", recommended=timing,
                            own_change=True, why="left open on this ticket's must-do list", finding_ids=ids, gate=True)
        return followups.Outcome(True, rec.get("issue"), words)
    return followups.file_and_queue(ctx, rec, finding, timing, lambda: _save(ctx, p))


def _short(rows: Dict[str, Doc], ids: List[str]) -> str:
    """The first item's text cut to title length, with a count of the others."""
    text = common.sanitize_body(" ".join(str(rows[ids[0]].get("text") or "").split())) if ids and ids[0] in rows else ""
    cut = text if len(text) <= 80 else text[:79].rstrip() + "\u2026"
    return (cut or "the open items") + (" (and %d more)" % (len(ids) - 1) if len(ids) > 1 else "")


def _apply_gate(ctx: Ctx, p: Doc, a: Any, ids: List[str]) -> Optional[StageResult]:
    """Act on the gate answer. Every option records a disposition, or (retry) a new fix round."""
    flow = ctx.flow
    words = _human_words(a)
    g = p["gate"]
    if a.option_id == common.LEAVE_OPTION:
        if not words:
            g["note"] = "You chose to leave these as-is without saying why. Leaving them needs a reason."
            record.journal(flow, "Leave as-is was chosen without a reason; asking again.")
            return None
        mustdo.dispose(flow, ids, "left", words)
        record.journal(flow, "Must-do items left as-is by you: %s. Reason: %s" % (", ".join(ids), words))
    elif a.option_id == common.DO_FIRST_OPTION:
        hit = re.search(r"#(\d+)", words)
        _do_first(ctx, p, a, ids, int(hit.group(1)) if hit else None)
    elif a.option_id in common.FILING_OPTIONS:
        # These items are this ticket's own, so an old or typed "start now" waits for this ticket too.
        timing = common.timing_of(common.safe_timing(a.option_id, True)) or "later"
        found = re.search(r"#(\d+)", words)
        named = int(found.group(1)) if found else None
        try:
            got = _file_items(ctx, p, ids, timing, named, a.source == "human")
        except FlowStop as exc:  # its text is refused: ask again, or the saved answer is replayed forever
            got = followups.Outcome(False, None, exc.reason)
        if got.issue is None and not got.ok:
            g["note"] = "The follow-up was not filed: %s. Nothing was recorded; pick again to retry." % got.line
            record.journal(flow, "The must-do follow-up was not filed; asking again.")
            return None
        why = got.line if named is None else got.line.replace(
            "filed as #%d" % named, "tracked in #%d, which you named" % named, 1)
        mustdo.dispose(flow, ids, "followup", (words + "; " if words and named is None else "") + why, got.issue,
                       unfiled=got.issue is None)
    elif a.option_id == GATE_HAND:
        mustdo.dispose(flow, ids, "hand", words or "you took these over by hand")
        g.pop("applying", None)
        g["card"] = ""
        _save(ctx, p)
        raise FlowStop("human", "you chose to finish the open must-do items by hand: %s. Finish them in %s, commit "
                       "there, then resume this flow (`flow3 resume %d --commit`); it goes on without driving them."
                       % (", ".join(ids), ctx.worktree, ctx.issue))
    elif a.option_id in (GATE_RETRY, questions.GO_AHEAD):
        if a.option_id == questions.GO_AHEAD:  # the plan the person agreed to after answering in their own words
            words = "%s (agreed plan: %s)" % (words, a.plan_instead)
        if words and not g.get("noted"):
            added = mustdo.record_sendback(flow, words)
            g["noted"] = True
            _save(ctx, p)
            record.journal(flow, "Your note at the must-do gate became send-back points: %s." % ", ".join(added))
        record.journal(flow, "Trying the open must-do items once more, as you asked.")
        fresh = _fresh(ctx, retry=True)
        fresh["after_last"] = bool(p["after_last"])
        for k in work.RELEASE_KEYS:
            if k in p:
                fresh[k] = p[k]
        ctx.flow.set_data(PROGRESS, fresh)
        if fresh.get("result"):
            return publish(ctx, fresh)
        return _Stage(ctx, fresh).run()
    else:
        g["note"] = "Your answer did not pick one of the options; pick one."
    return None


def _note_items(flow: Any) -> List[Doc]:
    """The open send-back points as fix items: no file limit, the point's text is both the title and the fix."""
    wanted = mustdo.ensure_sendback(flow)  # first: it may split a legacy send-back into items
    rows = {str(r["id"]): r for r in mustdo.items(flow)}
    return [{"id": i, "title": rows[i]["text"], "detail": "", "file": "", "line": None, "severity": "",
             "fix": rows[i]["text"], "files": [], "release": [], "auto_release": [], "sendback": True}
            for i in wanted if i in rows]


def _finish_model(ctx: Ctx, retry: bool) -> str:
    """The model of a "Finish with <model>" the human chose and that has not run yet; "" for none or a retry."""
    fin = ctx.flow.data("finish")
    return str(fin.get("model") or "") if fin and not fin.get("done") and not retry else ""


def _selection(ctx: Ctx, retry: bool, finish: str) -> FixScan:
    """What a new run takes on, send-back notes aside: a scan, cut to the open must-do items on a `retry`. Read-only."""
    sc = scan(ctx, all_rounds=bool(finish) or retry)
    if not retry:
        return sc
    wanted = {str(r["id"]) for r in mustdo.open_items(ctx.flow)}
    return sc._replace(items=[i for i in sc.items if i["id"] in wanted],
                       blocked=[b for b in sc.blocked if b in wanted],
                       unresolved=[u for u in sc.unresolved if u["id"] in wanted])


def sendback_candidates(ctx: Ctx) -> List[str]:
    """
    The finding ids a fix run started by a send-back would take, in fix order, without the send-back's own
    points. Read-only: the merge gate may call it while it draws a card, so it saves and syncs nothing.
    """
    return [str(i["id"]) for i in _selection(ctx, retry=False, finish=_finish_model(ctx, retry=False)).items]


def _fresh(ctx: Ctx, retry: bool = False) -> Doc:
    """
    The working state for a new run; it carries its own result when there is nothing to fix. `retry` (the
    pre-ship gate's "try again") takes only the open must-do findings, from every review round.
    """
    flow = ctx.flow
    finish = _finish_model(ctx, retry)
    mustdo.sync_answers(flow)
    sc = _selection(ctx, retry, finish)
    rnd, items, blocked, unresolved = sc.round, sc.items, sc.blocked, sc.unresolved
    notes = _note_items(flow)
    sendback = "\n".join("- %s: %s" % (n["id"], n["fix"]) for n in notes) if notes else ""
    every = items + notes
    log: List[str] = []
    if blocked:
        log.append("Left open, the finding is in a protected file a fixer may not edit: %s." % ", ".join(blocked))
    log += [_unresolved_text(str(u["id"]), str(u["entry"]), str(u["reason"])) for u in unresolved]
    p: Doc = {"review_round": rnd, "stage_run": len(flow.data(STAGE).get("rounds") or []),
              "start_head": gitops.head_sha(ctx.worktree), "attempt": 1, "phase": "start",
              "items": {i["id"]: i for i in every}, "todo": [i["id"] for i in every], "sendback": sendback,
              "finish": finish, "retry": retry,
              "units": {}, "pending": {}, "verified": {}, "evidence": {}, "fixed": [], "blocked": blocked,
              "unresolved": unresolved, "log": log}
    if not every:
        p["result"] = {"review_round": rnd, "fixed": [],
                       "open": list(blocked) + [str(u["id"]) for u in unresolved], "head": p["start_head"]}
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
