"""
The audit record of a flow: journal, step records, verbatim human input, decision records, check
output paths, and the stop screen. Everything here is written by the driver, never by a model.
"""

import dataclasses
import hashlib
import json
import re
import shlex
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from scripts.flow3 import check_attempts, consensus, gitops
from scripts.flow3.state import FlowDir
from scripts.flow3.types import HUMAN_ANSWER, STAGES, Answer, StopInfo
from scripts.workflow.fsutil import atomic_write_text, read_json_object


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp() -> str:
    return _now().strftime("%Y%m%dT%H%M%S%fZ")


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "x"


def _append(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(text)


# -- journal ---------------------------------------------------------------------------------

def journal(flow: FlowDir, text: str) -> None:
    """Append a timestamped entry to journal.md."""
    _append(flow.path / "journal.md", f"## {_now().isoformat()}\n\n{text}\n\n")


# -- human answers ---------------------------------------------------------------------------

HUMAN_ANSWER_VIA = ("reply", "resume", "release", "commit_resume", "merge", "send_back", "run_anyway",
                    "signoff")


def human_answer(flow: FlowDir, via: str) -> None:
    """Append one `human_answer` event: a human CLI command answered this flow (#1130). The Needs You score reads
    it to give the next card a quick-return bonus. A write failure is logged and swallowed: a missing answer only
    costs that bonus."""
    try:
        st = flow.flow_state()
        flow.event(HUMAN_ANSWER, via=via, stage=st.stage, status=st.status)
    except (OSError, KeyError, ValueError) as exc:
        try:
            journal(flow, f"Could not record the human answer ({via}): {exc}")
        except OSError:
            pass


# -- step records ----------------------------------------------------------------------------

FOLLOWUP_ALERT = "followup_alert"
_ALERT_HOW = {"filed": "filed", "matched": "already tracked", "likely": "likely already tracked", "failed": "NOT FILED",
              "pending": "waiting for your yes, not filed yet", "declined": "you chose to leave it"}


def followup_alerts(events: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The `followup_alert` events of one flow (#1117): a high or critical review finding filed as a follow-up issue,
    matched to an open one, waiting for a yes (#1290), or that could not be filed. Once a waiting one is settled only
    its outcome is listed, and nothing when the finding was fixed after all."""
    alerts = [ev for ev in events if ev.get("kind") == FOLLOWUP_ALERT]
    last = {str(ev.get("finding")): n for n, ev in enumerate(alerts)}
    return [ev for n, ev in enumerate(alerts) if ev.get("how") != "dropped"
            and (ev.get("how") != "pending" or last[str(ev.get("finding"))] == n)]


def alert_line(flow_issue: Any, flow_name: str, ev: Dict[str, Any]) -> str:
    """One alert line: `#<flow issue> <flow name>: [<severity>] <title> -> #<follow-up> (<how>)`."""
    issue = ev.get("issue") if ev.get("issue") is not None else ev.get("followup")
    how = str(ev.get("how") or "filed")
    target = "#%s" % issue if issue else "(no issue)"
    return "  #%s %s: [%s] %s -> %s (%s)" % (flow_issue, flow_name, ev.get("severity") or "?", ev.get("title") or "",
                                             target, _ALERT_HOW.get(how, how))


def write_step_record(flow: FlowDir, stage: str, sections: List[Tuple[str, str]]) -> Path:
    """steps/<nn>-<stage>.md. A second call for the same stage appends its sections."""
    position = STAGES.index(stage) + 1 if stage in STAGES else len(STAGES) + 1
    path = flow.path / "steps" / f"{position:02d}-{stage}.md"
    body = "".join(f"## {heading}\n\n{text}\n\n" for heading, text in sections)
    if path.exists():
        _append(path, body)
    else:
        _append(path, f"# {stage}\n\n{body}")
    return path


# -- human input -----------------------------------------------------------------------------

def save_human(flow: FlowDir, text: str, kind: str = "reply") -> str:
    """Write the human's text verbatim to human/<ts>-<kind>.md. Returns the path relative to the flow."""
    rel = f"human/{_stamp()}-{_safe(kind)}.md"
    path = flow.path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return rel


def save_interpretation(flow: FlowDir, human_rel: str, interpretation: Dict[str, Any]) -> None:
    """Write the interpretation beside the verbatim reply it came from."""
    src = flow.path / human_rel
    target = src.with_name(src.stem + ".interpretation.json")
    atomic_write_text(target, json.dumps(interpretation, indent=2, sort_keys=True) + "\n")


def read_interpretation(flow: FlowDir, human_rel: str) -> Dict[str, Any]:
    """The interpretation saved beside a reply; {} when there is none or it cannot be read."""
    src = flow.path / human_rel
    try:
        doc = json.loads(src.with_name(src.stem + ".interpretation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# -- free-text telemetry ---------------------------------------------------------------------

FREE_TEXT_FILE = "free_text_answers.jsonl"
# The outcomes a free-text answer can have; `read_as:<option>` is the one that carries a value.
FREE_TEXT_OUTCOMES = ("sent_back", "followup", "fact_provided", "context_only", "unplaced", "reposed")
_READ_AS = "read_as:"


def read_free_text_rows(flow: FlowDir) -> List[Dict[str, Any]]:
    """
    Every row of free_text_answers.jsonl, oldest first; [] when nothing was typed. A row's `kind` is `answer` or
    `outcome`, and the two are joined by `key`. A line that is not a JSON object (a torn write) is skipped.
    """
    try:
        text = (flow.path / FREE_TEXT_FILE).read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    rows: List[Dict[str, Any]] = []
    for line in text.splitlines():
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            rows.append(doc)
    return rows


def _append_free_text(flow: FlowDir, doc: Dict[str, Any]) -> None:
    """Append `doc` unless a row of the same kind and key is on file. Checked and written under the flow lock."""
    with flow._locked():
        if any(r.get("kind") == doc["kind"] and r.get("key") == doc["key"] for r in read_free_text_rows(flow)):
            return
        _append(flow.path / FREE_TEXT_FILE, json.dumps(doc, sort_keys=True) + "\n")


def note_free_text(flow: FlowDir, row: Dict[str, Any]) -> str:
    """
    Keep one typed or dictated answer for analysis. `row` carries stage, batch, question_id ('' when no card was
    meant), entry (`own` for `<id>: words`, `split` for words the voice call took out of a reply), text, human (the
    saved reply file), and optionally reading (structured data, stored as given), confidence, and note (why the
    words could not be placed). Returns the row's key, a hash of batch, question_id and text; a second call for the
    same key appends nothing.
    """
    batch, qid, text = (str(row.get(k) or "") for k in ("batch", "question_id", "text"))
    key = hashlib.sha256(json.dumps([batch, qid, text]).encode("utf-8")).hexdigest()[:16]
    _append_free_text(flow, {
        "kind": "answer", "key": key, "ts": _now().isoformat(), "stage": str(row.get("stage") or ""),
        "batch": batch, "question_id": qid, "entry": str(row.get("entry") or ""), "text": text,
        "human": str(row.get("human") or ""), "reading": row.get("reading") or None,
        "confidence": row.get("confidence") or None, "note": str(row.get("note") or "")})
    return key


def note_free_text_outcome(flow: FlowDir, key: str, outcome: str,
                           reading: Optional[Mapping[str, Any]] = None) -> None:
    """
    Append what became of a kept answer: `read_as:<option>` or one of FREE_TEXT_OUTCOMES (ValueError otherwise).
    `reading` is what a later model call made of the words; the answer's own row was written before it.
    Only the first outcome for a key is written.
    """
    if outcome not in FREE_TEXT_OUTCOMES and not (outcome.startswith(_READ_AS) and outcome != _READ_AS):
        raise ValueError("unknown free-text outcome %r" % outcome)
    doc: Dict[str, Any] = {"kind": "outcome", "key": key, "ts": _now().isoformat(), "outcome": outcome}
    if reading is not None:
        doc["reading"] = dict(reading)
    _append_free_text(flow, doc)


# -- human steps ----------------------------------------------------------------------------

def human_steps_section(flow: FlowDir) -> str:
    """The human-steps part of the audit record: each step's text, status, time, drop reason and who finished it
    (via). A pasted result is never written here; it stays in the flow's own store. '' when there are no steps."""
    from scripts.flow3 import human_steps  # lazy: human_steps loads the flow store, which this module need not
    try:
        steps = human_steps.load(flow).steps
    except human_steps.StepError:
        return ""
    if not steps:
        return ""
    lines = ["## Human steps", ""]
    for step in steps:
        bits: List[str] = [step.status]
        if step.at:
            bits.append(step.at)
        if step.via:
            bits.append("via %s" % step.via)
        if step.status == "dropped" and step.reason:
            bits.append("dropped: %s" % step.reason)
        lines.append("- %s (%s)" % (step.text, ", ".join(bits)))
    return "\n".join(lines) + "\n"


def human_steps_sections(flow: FlowDir) -> List[Tuple[str, str]]:
    """human_steps_section as write_step_record sections (it writes the heading itself); [] when no steps."""
    text = human_steps_section(flow)
    return [("Human steps", text.split("\n", 2)[2].rstrip("\n"))] if text else []


# -- decisions -------------------------------------------------------------------------------

def _decision_path(flow: FlowDir, question_id: str) -> Path:
    return flow.path / "decisions" / f"{_safe(question_id)}.json"


def write_decision(flow: FlowDir, card: Dict[str, Any], answer: Answer, stage: str, batch: str = "") -> str:
    """
    decisions/<question id>.json. Returns the path relative to the flow. `batch` is the question batch's
    `stage:created` identity ('' when the answer was reached before a batch existed).
    """
    path = _decision_path(flow, answer.question_id)
    doc: Dict[str, Any] = {
        "question_id": answer.question_id,
        "card": card,
        "answer": dataclasses.asdict(answer),
        "stage": stage,
        "batch": batch,
        "ts": _now().isoformat(),
        "downstream": "",
    }
    atomic_write_text(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return f"decisions/{path.name}"


def note_downstream(flow: FlowDir, question_id: str, text: str) -> None:
    """Record what a decision changed. Appends when a note already exists."""
    path = _decision_path(flow, question_id)
    doc = read_json_object(path)
    if doc is None:
        raise FileNotFoundError(f"no decision recorded for {question_id}")
    existing = str(doc.get("downstream") or "")
    doc["downstream"] = f"{existing}\n{text}" if existing else text
    atomic_write_text(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")


def read_decisions(flow: FlowDir) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for path in sorted((flow.path / "decisions").glob("*.json")):
        doc = read_json_object(path)
        if doc is not None:
            out.append(doc)
    return out


# -- checks ----------------------------------------------------------------------------------

def check_output_path(flow: FlowDir, mode: str, tree: str) -> Path:
    """checks/<nnn>-<mode>-<tree12>.log, reserved (created empty) with the next free number."""
    checks = flow.path / "checks"
    checks.mkdir(parents=True, exist_ok=True)
    tree12 = _safe(tree[:12]) if tree else "notree"
    with flow._locked():
        highest = 0
        for child in checks.iterdir():
            match = re.match(r"^(\d+)-", child.name)
            if match:
                highest = max(highest, int(match.group(1)))
        path = checks / f"{highest + 1:03d}-{_safe(mode)}-{tree12}.log"
        path.touch()
    return path


# -- stop ------------------------------------------------------------------------------------

def write_stop(flow: FlowDir, stop: StopInfo) -> None:
    atomic_write_text(flow.path / "stop.json", json.dumps(dataclasses.asdict(stop), indent=2, sort_keys=True) + "\n")


def attach_stop_card(flow: FlowDir, stop: StopInfo, card: Mapping[str, Any]) -> bool:
    """Add a card's `headline`, `actions` and `card` to the stop on disk (see stop_card.py for the shape).

    False, with nothing written, when the file is missing or holds another stop. `write_stop` replaces the whole
    file, so the next stop drops the card."""
    raw = read_stop(flow)
    if raw is None or any(raw.get(k) != getattr(stop, k) for k in ("cls", "reason", "stage")):
        return False
    raw.update({k: card[k] for k in ("headline", "actions", "card")})
    atomic_write_text(flow.path / "stop.json", json.dumps(raw, indent=2, sort_keys=True) + "\n")
    return True


def read_stop(flow: FlowDir) -> Optional[Dict[str, Any]]:
    return read_json_object(flow.path / "stop.json")


def clear_stop(flow: FlowDir) -> None:
    try:
        (flow.path / "stop.json").unlink()
    except FileNotFoundError:
        pass


REFUSAL_PREFIX = check_attempts.REFUSAL_PREFIX
STALE_NOTE = "the branch has new commits since this stop, so the evidence may describe an earlier state"


def parse_ts(ts: Any) -> Optional[datetime]:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def head_moved_since(flow: FlowDir, since: Optional[datetime]) -> bool:
    """True when the flow's worktree has a HEAD commit made after `since` (the stop). False when unknown."""
    wt = str(flow.get("worktree") or "")
    if not wt or since is None:
        return False
    try:
        out = gitops.git(["log", "-1", "--format=%cI", "HEAD"], Path(wt), check=False)
    except (gitops.GitError, OSError):
        return False
    committed = parse_ts(out)
    return committed is not None and committed > since


_SHA_RE = re.compile(r"[0-9a-f]{7,64}")


def commits_since_stop(flow: FlowDir, stop: Dict[str, Any], since: Optional[datetime]) -> Optional[int]:
    """How many commits the flow's worktree HEAD has that the stop did not (#1395), or None when unknown.
    Counts the commits after the HEAD recorded in stop.json (`head`); when that is missing or no longer
    reachable, counts the commits made after `since` (the stop time) instead. Read-only: never fetches."""
    wt = str(stop.get("worktree") or flow.get("worktree") or "")
    if not wt or not Path(wt).is_dir():
        return None
    head = str(stop.get("head") or "")
    if _SHA_RE.fullmatch(head):
        try:
            out = gitops.git(["rev-list", "--count", "%s..HEAD" % head], Path(wt), check=True)
            return int(out)
        except (gitops.GitError, OSError, ValueError):
            pass  # an unknown or unreachable head: fall back to the stop time
    if since is None:
        return None
    try:
        out = gitops.git(["rev-list", "--count", "--since=%s" % since.isoformat(), "HEAD"], Path(wt), check=True)
        return int(out)
    except (gitops.GitError, OSError, ValueError):
        return None


def uncommitted(worktree: str) -> List[str]:
    """The uncommitted paths in a worktree; empty when there is none or git cannot say.
    Intentionally empty when `git status` fails: callers that would revert or reset files still go through
    heal.require_clean, which does raise, so a git error never lets a revert past a dirty tree."""
    if not worktree or not Path(worktree).is_dir():
        return []
    try:
        return gitops.changed_files(Path(worktree))
    except (gitops.GitError, OSError):
        return []


def uncommitted_strict(worktree: str) -> List[str]:
    """The uncommitted paths in a worktree; empty when there is no worktree. Unlike uncommitted, a failing
    `git status` raises gitops.GitError, so a caller that must not act on an unknown state fails closed."""
    if not worktree or not Path(worktree).is_dir():
        return []
    return gitops.changed_files(Path(worktree))


def git_in_progress_strict(flow: FlowDir) -> str:
    """The in-progress phrase for the flow's worktree ('' when clean). With no worktree recorded it says so
    rather than reporting clean; a git failure comes back as a 'git could not say' phrase."""
    wt = str(flow.get("worktree") or "")
    if not wt:
        return "no worktree is recorded for this flow, so git cannot say whether an operation is in progress"
    if not Path(wt).is_dir():
        return ("git could not say whether an operation is in progress: the worktree %s does not exist" % wt)
    return gitops.in_progress(Path(wt), str(flow.get("branch") or ""), strict=True)


def _blob(wt: Path, path: str) -> str:
    """The git blob id of a worktree file's current bytes, or "" when the file is gone."""
    return gitops.git(["hash-object", "--", path], wt) if (wt / path).is_file() else ""


def mark_install_leftovers(flow: FlowDir, files: Sequence[str]) -> None:
    """Record the files a failed install left in a tree that was clean before it, with their bytes, so a later
    stop and resume refusal can tell them apart from the human's own edits (#915). An empty list clears it."""
    wt = Path(str(flow.get("worktree") or ""))
    marks: Dict[str, Dict[str, Any]] = {}
    for f in files:
        tracked = gitops._git_rc(["cat-file", "-e", "HEAD:" + f], wt)[0] == 0
        marks[f] = {"blob": _blob(wt, f), "tracked": tracked}
    flow.set_data("install_leftovers", {"paths": marks})


def install_leftovers_restore(flow: FlowDir, files: Sequence[str]) -> str:
    """The git commands that restore `files`, when every one of them is still exactly what a failed install left;
    otherwise "" (a file the human has touched since is theirs, so nothing is offered). Never raises."""
    try:
        marks = (flow.data("install_leftovers") or {}).get("paths") or {}
        wt = Path(str(flow.get("worktree") or ""))
        if not files or not marks or any(f not in marks or _blob(wt, f) != marks[f].get("blob") for f in files):
            return ""
    except (gitops.GitError, OSError, AttributeError):
        return ""

    tracked = [f for f in files if marks[f].get("tracked")]
    untracked = [f for f in files if not marks[f].get("tracked")]
    cmds = []
    if tracked:
        cmds.append("git -C %s checkout HEAD -- %s" % (shlex.quote(str(wt)), " ".join(shlex.quote(f) for f in tracked)))
    if untracked:
        cmds.append("git -C %s clean -f -- %s" % (shlex.quote(str(wt)), " ".join(shlex.quote(f) for f in untracked)))
    return " && ".join(cmds)


def git_in_progress(flow: FlowDir) -> str:
    """What is unfinished in the flow's worktree (a merge, a rebase, a conflict, a detached HEAD), or "" when
    nothing is or git cannot say. Read-only."""
    wt = str(flow.get("worktree") or "")
    if not wt or not Path(wt).is_dir():
        return ""
    try:
        return gitops.in_progress(Path(wt), str(flow.get("branch") or ""))
    except (gitops.GitError, OSError):
        return ""


def note_stop_tried(flow: FlowDir, text: str) -> None:
    """Record why a resume was refused on the stop's `tried` list, so the stop screen and Tower say it. A refusal
    replaces the earlier refusal line(s), so repeated refused resumes do not pile up. No stop, no change."""
    def kept(items: Any) -> List[str]:
        return [str(t) for t in items or [] if not str(t).startswith(REFUSAL_PREFIX)] + [text]

    doc = read_stop(flow)
    if doc is None:
        return
    doc["tried"] = kept(doc.get("tried"))
    atomic_write_text(flow.path / "stop.json", json.dumps(doc, indent=2, sort_keys=True) + "\n")
    # The flow's own state keeps a copy of the stop, and that copy is what the stop screen and Tower read.
    state = flow.flow_state()
    if state.stop is not None:
        stop = dataclasses.replace(state.stop, tried=tuple(kept(state.stop.tried)))
        flow.set_flow_state(dataclasses.replace(state, stop=stop))


def merge_reference(flow: FlowDir) -> str:
    """The commit the merge gate last judged: merge.head when the merge stage recorded it after this ship, else
    the ship head. Empty when nothing was shipped."""
    ship = flow.data("ship") or {}
    shipped = str(ship.get("head") or "")
    if not shipped:
        return ""
    merge = flow.data("merge") or {}
    # merge.head counts only when the merge stage recorded it after this ship, so a re-ship never compares
    # against a head from an earlier round.
    recorded = str(merge.get("head") or "")
    return recorded if recorded and str(merge.get("ship_head") or "") == shipped else shipped


def commit_refused_protected(flow: FlowDir, files: Sequence[str]) -> bool:
    """True when a --commit of `files` is certain to be refused for protected files: the dead_driver_edits marker is
    set and some of `files` is protected (engine.protected_commit_refusal). Then no Commit action is offered, and the
    protected files are to be committed or reverted by hand."""
    return bool(protected_dirty(flow, files)) and bool(flow.data("dead_driver_edits"))


def protected_dirty(flow: FlowDir, files: Sequence[str]) -> List[str]:
    """The subset of `files` that is protected: the flow's spec tests, the repo's flow.yaml `protected_paths`,
    and the always-protected paths an agent may never edit (the driver's flow.yaml and the principles file,
    matched ignoring case as repoconfig.is_always_protected does; #922). Never raises: when flow.yaml cannot be
    read, the spec tests and the driver's own flow.yaml are still matched."""
    # Lazy import: repoconfig is not needed by the rest of this module.
    from scripts.flow3 import repoconfig
    patterns: List[str] = []
    always: List[str] = [repoconfig.CONFIG_RELPATH]
    try:
        patterns = [str(p) for p in flow.get("protected") or []]
    except Exception:
        pass  # fall back to whatever could be determined
    try:
        cfg = repoconfig.load(Path(str(flow.get("repo_root"))))
        patterns += list(cfg.protected_paths)
        always = repoconfig.always_protected(cfg)
    except Exception:
        pass  # fall back to whatever could be determined
    folded = [p.casefold() for p in always]
    return [
        f for f in files
        if gitops.match_protected(str(f), patterns) or gitops.match_any(str(f).casefold(), folded)
    ]


def not_fit_view(flow: FlowDir) -> Optional[Dict[str, Any]]:
    """What a "not for flow3" stop or row shows: the stored check record, reduced to plain values. The copy prompt
    is built in code from the repo and issue number only (suitability.copy_prompt), never from model or ticket
    text. looks_like and suggestion are None when the ticket was declined. None when the flow was never checked."""
    from scripts.flow3 import suitability  # lazy: suitability loads the model layer, which loads this module's peers
    rec = suitability.read(flow)
    if rec is None:
        return None
    state = str(rec.get("state") or "")
    kind = rec.get("ticket_kind") if rec.get("ticket_kind") in suitability.NOT_FIT_KINDS else None
    shown = kind if state != "declined" else None
    return {
        "state": state,
        "verdict": rec.get("verdict"),
        "ticket_kind": rec.get("ticket_kind"),
        "looks_like": suitability.LOOKS_LIKE.get(shown) if shown else None,
        "reason": suitability.clean_text(str(rec.get("reason") or ""), suitability.REASON_MAX),
        "suggestion": suitability.SUGGESTION.get(shown) if shown else None,
        "copy_prompt": suitability.copy_prompt(kind, str(flow.get("repo") or ""), int(flow.get("issue") or 0)),
        "text_sha": str(rec.get("text_sha") or ""),
    }


def _issue_of(flow: FlowDir) -> int:
    try:
        return int(flow.get("issue") or 0)
    except (TypeError, ValueError):
        return 0


def not_fit_lines(view: Optional[Mapping[str, Any]], issue: int, driver: str) -> List[str]:
    """The lines a "not for flow3" stop shows in place of a resume command: what it looks like, why, what to try
    instead, the run-anyway and remove commands, and how to check an edited ticket again. Plain text only."""
    view = view or {}
    lines: List[str] = []
    if view.get("looks_like"):
        lines.append("Looks like: %s" % view["looks_like"])
    lines.append("Why: %s" % (view.get("reason") or "no reason recorded"))
    if view.get("state") == "declined":
        lines.append("You chose not to build this.")
    elif view.get("suggestion"):
        lines.append("Try instead: %s" % view["suggestion"])
    lines.append("Run anyway: %s run-anyway %d" % (driver, issue))
    lines.append("Remove from queue: %s remove %d" % (driver, issue))
    lines.append("")
    lines.append("Edited the ticket? Run `%s run %d` to check it again." % (driver, issue))
    return lines


def stop_screen(flow: FlowDir) -> str:
    """One screen for a stop: class, what failed, where, evidence, what was tried, how to resume."""
    stop = read_stop(flow)
    if stop is None:
        return f"{flow.name}: no stop recorded."
    tried = [str(t) for t in stop.get("tried") or []]
    tried_text = "\n".join(f"  - {t}" for t in tried) if tried else "  nothing"
    evidence = stop.get("evidence") or "none recorded"
    # Lines for the fields added with the blocked-fixer record; an old stop.json adds none of them.
    extra = ""
    worktree = str(stop.get("worktree") or "")
    if worktree:
        extra += f"Worktree:  {worktree}\n"
    dirty = uncommitted(str(flow.get("worktree") or ""))
    # An unfinished merge, rebase or conflict refuses every resume, so the resume command goes in the Git line instead.
    busy = git_in_progress(flow)
    resume_cmd = str(stop.get("resume_command", "") or "")
    not_fit = stop.get("cls") == "not_fit"
    blocked = stop.get("blocked")
    if isinstance(blocked, dict):
        needs = str(blocked.get("needs") or "")
        what = str(blocked.get("what") or "")
        files = [f for f in blocked.get("files") or [] if isinstance(f, str)]
        extra += f"Blocked:   needs {needs}" + (f": {what}" if what else "") + "\n"
        extra += f"Files:     {', '.join(files) if files else 'none found'}\n"
        released = {str(f) for f in stop.get("released") or []}
        if needs == "other_file" and files and stop.get("stage") == "implement" and not busy:
            if set(files) <= released:
                extra += "Release:   already applied for these files; edit them in the worktree, then resume\n"
            else:
                # A dirty tree needs the commit too, or the release command stops again to ask about it.
                commit_flag = " --commit" if dirty else ""
                extra += f"Release:   {stop.get('resume_command', '')} --release{commit_flag}\n"
    if busy:
        # The command stays on screen as the last step, after the git state is put right.
        if busy == "HEAD is detached" or busy.startswith("HEAD is on "):
            branch = str(flow.get("branch") or "")
            fix = f"Check out {branch}" if branch else "Check out the flow's branch"
        else:
            fix = "Finish or abort it"
        extra += f"Git:       {busy}. {fix}, then run: {resume_cmd}\n"
    # While the dead_driver_edits marker is set, --commit refuses the protected files, so no Commit line is offered for
    # them: they are to be committed or reverted by hand (engine.protected_commit_refusal).
    refused_protected = False
    if dirty:
        protected = set(protected_dirty(flow, dirty))
        refused_protected = commit_refused_protected(flow, dirty)
        # The Commit line is left out under an unfinished git operation, so the header says only that the files are
        # uncommitted; "commit these?" is asked only when a Commit line follows.
        header = "Uncommitted:" if busy else "Uncommitted (commit these?):"
        extra += header + "\n" + "".join(
            f"  {f}{' (protected)' if f in protected else ''}\n" for f in dirty)
        if refused_protected and not busy:
            extra += ("By hand: a dead driver's agent may have written the protected files above, so --commit is "
                      "refused for them. Commit or revert them in the worktree, then resume.\n")
        if not busy and not refused_protected:
            # Under an unfinished git operation --commit is refused, so the Git line above replaces this one.
            merge_note = (" This pushes the commit and the merge gate will ask again."
                          if stop.get("stage") in ("merge", "merge_gate") else "")
            restore = install_leftovers_restore(flow, dirty)
            if restore:
                extra += f"Restore:   left by the failed install, not by you: {restore} && {resume_cmd}\n"
            extra += f"Commit:    {resume_cmd} --commit{merge_note}\n"
    stopped_at = next((str(r["ts"]) for r in reversed(flow.events()) if r.get("kind") == "stop" and r.get("ts")), "")
    if head_moved_since(flow, parse_ts(stopped_at)):
        extra += f"Note:      {STALE_NOTE}\n"
    # Under an unfinished git operation no resume is offered, so the Resume line is left out with the Git line.
    resume_line = "" if busy else f"Resume:    {resume_cmd}{' --commit' if dirty and not refused_protected else ''}\n"
    if not_fit:
        # A not-for-flow3 stop has no resume command: the human chooses run anyway, remove, or edits the ticket.
        from scripts.flow3.inbox import DRIVER  # lazy: inbox imports this module
        resume_line = "".join(f"{line}\n" for line in not_fit_lines(not_fit_view(flow), _issue_of(flow), DRIVER))
    return (
        f"STOPPED  {flow.name}\n"
        f"\n"
        f"Class:     {stop.get('cls', '')}\n"
        f"What failed: {stop.get('reason', '')}\n"
        f"Where:     stage {stop.get('stage', '')}\n"
        f"{extra}"
        f"Evidence:  {evidence}\n"
        f"Already tried:\n{tried_text}\n"
        f"\n"
        # On a dirty tree the last line carries --commit, since the plain command is refused there.
        f"{resume_line}"
    )


# -- why -------------------------------------------------------------------------------------

def _explain(doc: Dict[str, Any]) -> str:
    card = doc.get("card") or {}
    answer = doc.get("answer") or {}
    options = card.get("options") or []
    chosen = str(answer.get("option_id") or "")
    lines = [f"Decision {doc.get('question_id', '')} (stage {doc.get('stage', '')}, {doc.get('ts', '')})", ""]
    lines.append(f"Question: {card.get('decision') or card.get('question') or ''}")
    lines.append("Options:")
    for opt in options:
        if isinstance(opt, dict):
            mark = " (chosen)" if chosen and opt.get("id") == chosen else ""
            lines.append(f"  - {opt.get('id', '')}: {opt.get('label', '')}{mark}")
    lines.append(f"Chosen: {chosen or '(free text)'}: {answer.get('text', '')}")
    source = str(answer.get("source", ""))
    if source == "principle":
        source += f" ({answer.get('principle_id', '')})"
    elif source == "epic":
        source = f"your earlier answer in this epic (ruling {answer.get('ruling_id', '')})"
    elif source == "reused":
        source = f"your earlier answer in this flow (question {answer.get('ruling_id', '')})"
    elif source == "consensus":
        source = consensus.panel_label(answer.get("consensus_experts") or [])
    lines.append(f"Decided by: {source}")
    lines.append(f"Reason: {answer.get('reason', '')}")
    if answer.get("verbatim_path"):
        lines.append(f"Human's words: {answer['verbatim_path']}")
    lines.append(f"Downstream: {doc.get('downstream') or '(none recorded)'}")
    return "\n".join(lines) + "\n"


def why(flow: FlowDir, query: str) -> str:
    """Explain a decision by id, or list what in the record mentions a file path."""
    if query and "/" not in query:
        direct = _decision_path(flow, query)
        doc = read_json_object(direct)
        if doc is not None:
            return _explain(doc)
    parts: List[str] = []
    for doc in read_decisions(flow):
        haystack = str(doc.get("downstream") or "") + "\n" + json.dumps(doc.get("card") or {})
        if query and query in haystack:
            parts.append(_explain(doc))
    steps = sorted((flow.path / "steps").glob("*.md"))
    mentioned = [p for p in steps if query and query in p.read_text(encoding="utf-8", errors="replace")]
    if mentioned:
        parts.append("Step records mentioning it:\n" + "\n".join(f"  - steps/{p.name}" for p in mentioned) + "\n")
    if not parts:
        return f"No decision is recorded for {query!r} in {flow.name}.\n"
    return "\n".join(parts)
