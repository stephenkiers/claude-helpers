"""
The regression sweep of the default branch (#792): after a flow3 merge the default branch is assumed green, and
once `check.sweep_every` merges (default 5) have landed since the last green sweep, the repo's full check runs on
the branch's tip in a throwaway worktree, in the background. A red sweep is recorded with the merges since the last
green sweep as suspects, and the inbox shows it.

No counter is stored. The only state is one small JSON file per repo in the config home, beside the check queue's
`<owner>.<name>.repo.json`: `<owner>.<name>.sweep.json`, holding the last green sweep's commit (`last_green`),
`checked_at`, and `red` while the newest sweep is red. "Merges since" is the first-parent count from `last_green`
to the tip, and the suspects are that same range. A repo with no origin has no file and no sweep.

The sweep runs the full check in a throwaway worktree whose folder is always `scratch.SWEEP_CHECKOUT`
(`0000-driver-merge-test`); a red records that folder name (`red.folder`) and the report names it, since a test may
match a word against the path. A red is cleared only by a run: a recorded pass elsewhere is not reused while the
sweep is red.

While the newest sweep is red, flow3's merge decision is held (`merge_hold`, read through `current_hold`) until a
sweep is green or the human passes `merge --merge --while-red` for one merge; `check.sweep_every: 0` never holds.

The rules (`decide`, `sweep_due`, `next_state`, `red_report`, `merge_hold`) are pure. `run` is what `main-check` runs;
`start_if_due` is the one call the merge stage makes after a merge; `start_if_due_at` is the same
trigger for a caller with only a repo root and a config (`main-check --start-if-due`, run by `/cleanup`).
"""

import contextlib
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from scripts.flow3 import checks, detach, gitops, record, scratch
from scripts.flow3.paths import repo_dir
from scripts.workflow import repo_identity
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock, read_json_object

DEFAULT_EVERY = 5
MODE = "sweep"
SUSPECTS_SHOWN = 50
# The short write lock on the state file: retried every WRITE_TRY_SECS for at most WRITE_WAIT_SECS.
WRITE_TRY_SECS = 0.1
WRITE_WAIT_SECS = 10.0

# What `decide` returns.
OFF, FIRST, LOST, DUE, NOT_DUE = "off", "first", "lost", "due", "not-due"

# The process `start_if_due` starts: (args after `python3 -m scripts.flow3`, log path) -> pid. Tests replace it.
Spawner = Callable[[List[str], Path], int]


# ---------------------------------------------------------------------------------------------
# Pure rules
# ---------------------------------------------------------------------------------------------

def sweep_due(merges_since: Optional[int], every: int) -> bool:
    """True when `every` is above 0 and at least `every` merges have landed since the last green sweep. Pure."""
    return every > 0 and merges_since is not None and merges_since >= every


def decide(last_green: str, is_ancestor: bool, merges_since: Optional[int], every: int, force: bool = False) -> str:
    """
    What a sweep does now. `off` when `every` is 0 (unless forced); `first` when no last green sweep is recorded
    (the tip becomes the starting point, since the default branch is assumed green; forced, it is checked instead);
    `lost` when the recorded commit is no longer an ancestor of the tip (history was rewritten), which is due;
    `due` when `sweep_due` holds or `force` is set; else `not-due`. Pure.
    """
    if not last_green:
        return DUE if force else FIRST
    if not is_ancestor:
        return LOST
    if force or sweep_due(merges_since, every):
        return DUE
    return OFF if every <= 0 else NOT_DUE


def next_state(prev: Dict[str, Any], tip: str, outcome: str, suspects: List[str], now: str,
               output_path: str = "", merges: Optional[int] = None) -> Dict[str, Any]:
    """
    The state file after a sweep. `green` and `first` set `last_green` to the tip and clear `red`; `red` keeps
    `last_green` and records the tip, the suspects, the output and when; `lost` keeps everything and notes the
    unreachable anchor in `lost_anchor` (the sweep that follows writes green or red). `checked_at` is always `now`.
    Other keys of `prev` are kept. Pure.
    """
    state = dict(prev)
    state["checked_at"] = now
    if outcome in ("green", "first"):
        state["last_green"] = tip
        state.pop("red", None)
        state.pop("lost_anchor", None)
    elif outcome == "red":
        red = {"tip": tip, "suspects": list(suspects), "output_path": output_path, "at": now,
               "merges": len(suspects) if merges is None else merges}
        old = prev.get("red")
        if isinstance(old, dict) and old.get("fix_ticket"):
            red["fix_ticket"] = old["fix_ticket"]  # the ticket fixing main stays marked while main is red
        state["red"] = red
    elif outcome == "lost":
        state["lost_anchor"] = str(prev.get("last_green") or "")
    else:
        raise ValueError("unknown sweep outcome %r" % (outcome,))
    return state


def red_report(base: str, red: Dict[str, Any]) -> str:
    """The loud text for a red sweep: the tip, how many merges since the last green sweep, the suspects, the log."""
    suspects = [str(s) for s in red.get("suspects") or []]
    raw = red.get("merges")
    merges = int(raw) if raw is not None else len(suspects)
    lines = ["%s is RED: the full check failed on %s (%d merge(s) since the last green sweep)."
             % (base, str(red.get("tip") or "")[:12] or "(unknown)", merges)]
    lines.append("Suspects:" if suspects else "Suspects: none recorded")
    lines += ["  " + s for s in suspects[:SUSPECTS_SHOWN]]
    if len(suspects) > SUSPECTS_SHOWN:
        lines.append("  ... and %d more" % (len(suspects) - SUSPECTS_SHOWN))
    folder = red.get("folder")
    if folder:
        lines.append("Folder: %s" % folder)
        lines.append("  If this fails only here, suspect a test that matches a word against a path. To reproduce, "
                     "run the full check in a detached worktree of the tip whose folder is named %s." % folder)
    lines.append("Output: %s" % (red.get("output_path") or "(not recorded)"))
    return "\n".join(lines)


def fix_line(red: Dict[str, Any]) -> str:
    """
    The line that says main is frozen and which ticket is fixing it (`red.fix_ticket`), or that none is marked.
    The base branch name is `red.base` (default main). Pure.
    """
    base = str(red.get("base") or "main")
    name = base[:1].upper() + base[1:]
    try:
        ticket = int(red.get("fix_ticket") or 0)
    except (TypeError, ValueError):
        ticket = 0
    recheck = ("Once main is fixed, `python3 -m scripts.flow3 main-check --force` checks it again and lifts the "
               "freeze.")
    if ticket > 0:
        return "%s is frozen: no merges until #%d has merged and a check of %s is green. %s" % (name, ticket, base,
                                                                                              recheck)
    return ("%s is frozen: no merges until it is green. No ticket is marked as fixing it; mark one with "
            "`python3 -m scripts.flow3 main-check --fix-ticket N`. %s" % (name, recheck))


def inbox_line(state: Dict[str, Any]) -> Optional[str]:
    """The one inbox line for a repo whose newest sweep is red, else None. Pure."""
    red = state.get("red")
    if not isinstance(red, dict):
        return None
    suspects = red.get("suspects") or []
    merges = red.get("merges") if red.get("merges") is not None else len(suspects)
    return ("%s%s is red since the sweep at %s: %s suspect merge(s); see `python3 -m scripts.flow3 main-check "
            "--status`" % ("%s: " % state["repo"] if state.get("repo") else "", state.get("base") or "main",
                           str(red.get("tip") or "")[:12], merges))


def merge_hold(state: Dict[str, Any], every: int = DEFAULT_EVERY) -> Optional[str]:
    """
    The sentence that holds flow3's merge decision while the newest sweep is red, else None. None when the
    state has no `red`, or when `every` is 0 or less (sweeps are off, so an old red in the file is ignored). Pure.
    """
    red = state.get("red")
    if every <= 0 or not isinstance(red, dict):
        return None
    raw_suspects = red.get("suspects")
    suspects: List[Any] = raw_suspects if isinstance(raw_suspects, list) else []
    raw = red.get("merges")
    try:
        merges = int(raw) if raw is not None else len(suspects)
    except (TypeError, ValueError):
        merges = len(suspects)
    return ("The default branch is red: the full check failed on %s (%d merges since the last green sweep)."
            % (str(red.get("tip") or "")[:12] or "(unknown)", merges))


# ---------------------------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------------------------

def _key(repo_root: Path) -> Optional[str]:
    return repo_identity.repo_key(Path(repo_root), strict=True)


def state_path(repo_root: Path) -> Optional[Path]:
    """`<config home>/<owner>.<name>.sweep.json`, beside the check queue's repo.json; None with no origin."""
    key = _key(repo_root)
    return repo_identity.config_home() / ("%s.sweep.json" % key) if key else None


def _lock_path(state: Path) -> Path:
    return state.with_name(state.name[:-len(".json")] + ".lock")


def read_state(repo_root: Path) -> Dict[str, Any]:
    path = state_path(repo_root)
    return (read_json_object(path) or {}) if path else {}


def write_state(path: Path, state: Dict[str, Any]) -> None:
    """Atomic: a temp file in the same directory, then os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(state, indent=1, sort_keys=True) + "\n")


class StateBusy(RuntimeError):
    """The state's short write lock could not be taken within WRITE_WAIT_SECS."""


def _write_lock_path(state: Path) -> Path:
    return state.with_name(state.name[:-len(".json")] + ".write.lock")


@contextlib.contextmanager
def _write_lock(path: Path) -> Any:
    """
    The short lock that every state write takes. It is retried every WRITE_TRY_SECS for at most WRITE_WAIT_SECS,
    then StateBusy. It is held only around the read and the write of the state, never while a check runs.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = _write_lock_path(path)
    deadline = time.monotonic() + WRITE_WAIT_SECS
    while True:
        cm = nonblocking_flock(lock)
        try:
            cm.__enter__()
        except LockHeld:
            if time.monotonic() >= deadline:
                raise StateBusy("the default-branch sweep state is locked by another process; try again") from None
            time.sleep(WRITE_TRY_SECS)
            continue
        break
    try:
        yield
    finally:
        cm.__exit__(None, None, None)


def _update_state(path: Path, change: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]
                  ) -> Optional[Dict[str, Any]]:
    """
    Read the state file again under the write lock, apply `change` to what was just read, and write the result.
    `change` returns the new state, or None for no write. Returns the state written, or None.
    """
    with _write_lock(path):
        state = change(read_json_object(path) or {})
        if state is None:
            return None
        write_state(path, state)
        return state


def _outcome_state(repo_root: Path, prev: Dict[str, Any], tip: str, outcome: str, suspects: List[str], now: str,
                   output_path: str = "", merges: Optional[int] = None,
                   extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    The state after a sweep result, applied to `prev` (what was just read). A green, first or red result for a tip
    that is an ancestor of the saved red's tip keeps the saved red: a green or first one only moves `last_green`.
    Otherwise `next_state` applies, and `extra` is merged into a new red. Other outcomes are `next_state`'s.
    """
    red = prev.get("red")
    if (outcome in ("green", "first", "red") and isinstance(red, dict) and red.get("tip")
            and red["tip"] != tip and _is_ancestor(repo_root, tip, str(red["tip"]))):
        state = dict(prev)
        state["checked_at"] = now
        if outcome in ("green", "first"):
            state["last_green"] = tip
        return state
    state = next_state(prev, tip, outcome, suspects, now, output_path, merges)
    if outcome == "red" and extra:
        state["red"].update(extra)
    if outcome == "red" and isinstance(red, dict) and not state["red"].get("files"):
        # A red that names nothing does not erase what is already known to fail on main.
        for key in ("files", "names", "base"):
            if red.get(key) and not state["red"].get(key):
                state["red"][key] = red[key]
    return state


def _record(repo_root: Path, path: Path, base: str, tip: str, outcome: str, suspects: List[str],
            output_path: str = "", merges: Optional[int] = None, extra: Optional[Dict[str, Any]] = None
            ) -> Dict[str, Any]:
    """Every sweep state write: `_outcome_state` on the state read again under the write lock."""
    now = _now()
    ident = _identity(repo_root, base)
    written = _update_state(path, lambda cur: _outcome_state(
        repo_root, {**cur, **ident}, tip, outcome, suspects, now, output_path, merges, extra))
    return written or {}


def _merged_list(old: Any, new: List[str]) -> List[str]:
    out = [str(x) for x in old] if isinstance(old, list) else []
    for item in new:
        if item not in out:
            out.append(item)
    return out


def _merged_names(old: Any, new: Dict[str, List[str]]) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    if isinstance(old, dict):
        out = {str(k): [str(x) for x in v] for k, v in old.items() if isinstance(v, list)}
    for key, values in new.items():
        merged = out.setdefault(key, [])
        merged.extend(v for v in values if v not in merged)
    return out


def report_red(repo_root: Path, base: str, tip: str, files: List[str], names: Dict[str, List[str]],
               output_path: str, by: str) -> bool:
    """
    Save that main's full check failed on `tip`, from any flow, without the sweep's run lock. A red already saved
    is kept with its `fix_ticket`, and the new files and names are merged into it. True only once the file is written.
    False, never raising, with no origin, when the write lock wait ran out, or on a file error.
    """
    try:
        path = state_path(Path(repo_root))
        if path is None:
            return False
        ident = _identity(repo_root, base)
        now = _now()

        def change(cur: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            state = {**cur, **ident}
            old = state.get("red")
            if isinstance(old, dict) and old.get("tip"):
                red = dict(old)
                if old["tip"] != tip and _is_ancestor(Path(repo_root), str(old["tip"]), tip):
                    red["tip"] = tip  # main is still red on a newer commit
            else:
                green = str(state.get("last_green") or "")
                if green and green != tip and _is_ancestor(Path(repo_root), tip, green):
                    return None  # a later commit has already passed: this report is stale
                _decision, _merges, suspects = _position(Path(repo_root), state, tip, DEFAULT_EVERY, False)
                red = {"tip": tip, "suspects": list(suspects), "output_path": output_path, "at": now,
                       "merges": len(suspects), "by": by}
            red["base"] = base
            red["files"] = _merged_list(red.get("files"), list(files))
            red["names"] = _merged_names(red.get("names"), dict(names))
            state["red"] = red
            return state

        return _update_state(path, change) is not None
    except Exception:
        return False


def current_red(repo_root: Path, every: int) -> Optional[Dict[str, Any]]:
    """The saved red (with `fix_ticket` when marked), or None: when `every` is 0 or less, when there is no red,
    or when the state cannot be read."""
    try:
        if every <= 0:
            return None
        path = state_path(Path(repo_root))
        if path is None or not path.exists():
            return None
        state = read_json_object(path)
        if state is None:
            return None
        red = state.get("red")
        return dict(red) if isinstance(red, dict) else None
    except Exception:
        return None


def set_fix_ticket(repo_root: Path, issue: int) -> bool:
    """
    Mark ticket `issue` as the one fixing main's red (`red.fix_ticket`); 0 clears the mark. False when main is not
    recorded red, when `issue` is negative, or when the save failed. Never raises.
    """
    try:
        if issue < 0:
            return False
        path = state_path(Path(repo_root))
        if path is None:
            return False

        def change(cur: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            red = cur.get("red")
            if not isinstance(red, dict):
                return None
            red = dict(red)
            if issue:
                red["fix_ticket"] = int(issue)
            else:
                red.pop("fix_ticket", None)
            return {**cur, "red": red}

        return _update_state(path, change) is not None
    except Exception:
        return False


def current_hold(repo_root: Path, every: int, err: Any = None) -> Optional[str]:
    """
    `merge_hold` for this repo's sweep state file. Fails open: a state that cannot be read never holds a merge,
    and the fault is one line on `err` when one is given. No file (no sweep yet, or no origin) never holds.
    """
    try:
        if every <= 0:
            return None
        path = state_path(Path(repo_root))
        if path is None or not path.exists():
            return None
        state = read_json_object(path)
        if state is None:
            raise ValueError("%s is not a readable JSON object" % path)
        return merge_hold(state, every)
    except Exception as exc:
        if err is not None:
            print("flow3: the default branch sweep state could not be read, so the merge is not held: %s" % exc,
                  file=err)
        return None


def is_running(repo_root: Path) -> bool:
    """True while a sweep of this repo holds its lock. Never creates the lock file."""
    path = state_path(repo_root)
    if path is None or not _lock_path(path).exists():
        return False
    try:
        with nonblocking_flock(_lock_path(path)):
            return False
    except LockHeld:
        return True
    except OSError:
        return False


def red_lines(repo: Optional[str] = None) -> List[str]:
    """One inbox entry (two lines of text) per repo, or only `repo` by name, whose newest sweep is red."""
    home = repo_identity.config_home()
    lines: List[str] = []
    try:
        files = sorted(home.glob("*.sweep.json")) if home.is_dir() else []
    except OSError:
        return lines
    for path in files:
        state = read_json_object(path) or {}
        if repo is not None and state.get("repo") != repo:
            continue
        line = inbox_line(state)
        if line:
            lines.append("%s\n    %s" % (line, fix_line(state["red"])))  # one entry per repo: the inbox counts them
    return lines


# ---------------------------------------------------------------------------------------------
# Git reads
# ---------------------------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _tip(repo_root: Path, base: str) -> str:
    return gitops.git(["rev-parse", "origin/%s^{commit}" % base], repo_root)


def _is_ancestor(repo_root: Path, anc: str, tip: str) -> bool:
    """True when `anc` is a commit in `tip`'s history. An unknown commit (rewritten and pruned) is False."""
    try:
        proc = subprocess.run(["git", "merge-base", "--is-ancestor", anc, tip], cwd=str(repo_root),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              check=False)
    except OSError:
        return False
    return proc.returncode == 0


def _since(repo_root: Path, last_green: str, tip: str) -> Tuple[int, List[str]]:
    """First-parent merges in last_green..tip: the count and `<short sha> <subject>` lines, newest first."""
    out = gitops.git(["log", "--first-parent", "--format=%h %s", "%s..%s" % (last_green, tip)], repo_root)
    rows = [ln for ln in out.splitlines() if ln.strip()]
    return len(rows), rows


def _position(repo_root: Path, state: Dict[str, Any], tip: str, every: int, force: bool
              ) -> Tuple[str, Optional[int], List[str]]:
    """(decision, merges since, suspects) for the tip against the recorded last green sweep."""
    last = str(state.get("last_green") or "")
    ancestor = _is_ancestor(repo_root, last, tip) if last else False
    merges: Optional[int] = None
    suspects: List[str] = []
    if last and ancestor:
        merges, suspects = _since(repo_root, last, tip)
    elif last:
        # Lost anchor: the suspects are the merges since the newest commit both histories share, if any.
        base = gitops.git(["merge-base", last, tip], repo_root, check=False)
        if base:
            merges, suspects = _since(repo_root, base, tip)
    red = state.get("red")
    if isinstance(red, dict) and every > 0 and not force:
        red_tip = str(red.get("tip") or "")
        if red_tip and tip != red_tip:
            return DUE, merges, suspects  # main is red and has moved past the red commit
        if red.get("by"):
            # A flow measured this commit red (`report_red`): it is not due again (`--force` checks it).
            return NOT_DUE, merges, suspects
    # A red with no recorded green sweep is due, not a starting point: FIRST would clear the red with no run.
    if isinstance(red, dict) and not last:
        return DUE, merges, suspects
    return decide(last, ancestor, merges, every, force), merges, suspects


def _identity(repo_root: Path, base: str) -> Dict[str, Any]:
    return {"repo": repo_identity.repo_name(repo_root) or "repo", "base": base}


# ---------------------------------------------------------------------------------------------
# The trigger: the merge stage after a merge, and `/cleanup` through `main-check --start-if-due`
# ---------------------------------------------------------------------------------------------

def _spawn(args: List[str], log: Path) -> int:
    return detach.launch_detached(args, log)


# What `start_if_due_at` returns as `outcome`.
STARTED, RUNNING, FAULT, NO_ORIGIN = "started", "running", "fault", "no-origin"


class StartResult(NamedTuple):
    """
    What `start_if_due_at` did. `outcome` is `started`, `not-due`, `off`, `running`, `fault` or `no-origin`.
    `merges` is the count since the last green sweep when known; `log` the spawn log when started; `why` says why
    it started; `first_tip` the tip recorded as the starting point (outcome `not-due`); `detail` the fault text.
    """
    outcome: str
    every: int = DEFAULT_EVERY
    merges: Optional[int] = None
    log: Optional[Path] = None
    why: str = ""
    first_tip: str = ""
    detail: str = ""


def spawn_log(repo_root: Path, base: str) -> Path:
    """Where a started sweep's own output goes."""
    return repo_dir(_identity(repo_root, base)["repo"]) / "main-check" / "spawn.log"


def start_if_due_at(repo_root: Path, cfg: Any, spawner: Optional[Spawner] = None) -> StartResult:
    """
    Decide from a local count (the caller has just fetched) and, when a sweep is due and none is running, start
    `main-check` as a detached process. With no last green sweep recorded, the tip is recorded as the starting
    point (`not-due`, `first_tip` set). Never waits, never raises: any fault is outcome `fault` with `detail`.
    """
    every = DEFAULT_EVERY
    try:
        root = Path(repo_root)
        every = int(getattr(cfg, "check_sweep_every", DEFAULT_EVERY))
        if every <= 0:
            return StartResult(OFF, every)
        path = state_path(root)
        if path is None:
            return StartResult(NO_ORIGIN, every)
        state = read_state(root)
        tip = _tip(root, cfg.base)
        decision, merges, _suspects = _position(root, state, tip, every, False)
        if decision == FIRST:
            _record(root, path, cfg.base, tip, "first", [])
            return StartResult(NOT_DUE, every, 0, first_tip=tip)
        if decision not in (DUE, LOST):
            return StartResult(NOT_DUE, every, merges)
        if is_running(root):
            return StartResult(RUNNING, every, merges)
        log = spawn_log(root, cfg.base)
        (spawner or _spawn)(["main-check", "--repo-root", str(root)], log)
        if decision == LOST:
            why = "the last green sweep %s is no longer in its history" % str(state.get("last_green"))[:12]
        elif not state.get("last_green"):
            why = "the newest sweep is red and no green sweep is recorded"
        else:
            why = "%d merges since the last green sweep" % (merges or 0)
        return StartResult(STARTED, every, merges, log=log, why=why)
    except Exception as exc:  # the caller's merge already happened; a sweep fault must never fail it
        return StartResult(FAULT, every, detail=str(exc) or type(exc).__name__)


def start_if_due(ctx: Any, spawner: Optional[Spawner] = None) -> None:
    """
    After a merge: `start_if_due_at` for the merge stage's repo, then one journal line for what it did (the
    starting point recorded, a sweep started, or a fault). Never waits, never raises.
    """
    try:
        cfg = ctx.cfg
        res = start_if_due_at(Path(ctx.repo_root), cfg, spawner)
        if res.first_tip:
            record.journal(ctx.flow, "Recorded %s at %s as the starting point for full checks of %s."
                           % (cfg.base, res.first_tip[:12], cfg.base))
        elif res.outcome == STARTED:
            record.journal(ctx.flow, "Started a full check of %s: %s." % (cfg.base, res.why))
        elif res.outcome == FAULT:
            record.journal(ctx.flow, "The full check of the default branch was not started: %s." % res.detail)
    except Exception as exc:  # the merge already happened; a sweep fault must never fail the stage
        try:
            record.journal(ctx.flow, "The full check of the default branch was not started: %s." % exc)
        except Exception:
            pass


def start_line(res: StartResult) -> Optional[str]:
    """The one line `main-check --start-if-due` prints for `res`; None for no origin and for a fault. Pure."""
    head = "Default-branch sweep: "
    if res.outcome == STARTED:
        return head + "started in the background (log: %s)." % res.log
    if res.outcome == NOT_DUE:
        return head + "not due (%s of %d merges since the last green sweep)." % (
            0 if res.merges is None else res.merges, res.every)
    if res.outcome == OFF:
        return head + "off (check.sweep_every is 0)."
    if res.outcome == RUNNING:
        return head + "already running."
    return None


# ---------------------------------------------------------------------------------------------
# The runner (`main-check`)
# ---------------------------------------------------------------------------------------------

class SweepFault(Exception):
    """A git or filesystem fault: `main-check` prints one line and exits 2."""


def _say(out: Any, text: str) -> None:
    print(text, file=out)


def _name_red(result: Any, wt: Path, cfg: Any) -> Tuple[List[str], Dict[str, List[str]]]:
    """The failing test files and their test names of a red full check, read while the worktree still exists."""
    if result.ok:
        return [], {}
    from scripts.flow3 import failing_files  # imported here: failing_files imports the flow modules
    try:
        named = failing_files.name_files(failing_files._text(result), failing_files._truncated(result), wt, cfg)
    except Exception:  # naming is a help for the repair, never a reason to lose the red
        return [], {}
    return list(named.files), {k: list(v) for k, v in named.names.items()}


def _check_tip(repo_root: Path, cfg: Any, tip: str, out_dir: Path, err: Any) -> Tuple[Any, List[str], Dict[str, List[str]]]:
    """
    Run the install (if any) and the full check on a throwaway detached worktree of the tip. Returns the check's
    result and, when it is red, the failing files and names found in its log (`_name_red`).
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with scratch.scratch_dir("flow3-main-check-", repo_root, err=err) as tmp:
        wt = tmp / scratch.SWEEP_CHECKOUT
        gitops.git(["worktree", "add", "--detach", str(wt), tip], repo_root)
        if cfg.install:
            inst = checks.run(cfg.install, wt, "install", cfg.check_timeout_secs, out_dir / ("%s-install.log" % stamp),
                              agents_dir=scratch.agents_dir(tmp))
            if not inst.ok:
                raise SweepFault("the install command failed on the tip in %s (exit %d); see %s"
                                 % (scratch.SWEEP_CHECKOUT, inst.exit_code, inst.output_path))
        result = checks.run(cfg.check_full, wt, MODE, cfg.check_timeout_secs, out_dir / ("%s-full.log" % stamp),
                            agents_dir=scratch.agents_dir(tmp))
        files, names = _name_red(result, wt, cfg)
        return result, files, names


def run(repo_root: Path, cfg: Any, force: bool = False, out: Any = None, err: Any = None) -> int:
    """
    One sweep. 0: not due, the starting point recorded, already running, or green. 1: red (the red report goes
    to stderr). 2: a git or filesystem fault (one line). Never raises.
    """
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        return _run(Path(repo_root), cfg, force, out, err)
    except SweepFault as exc:
        _say(err, "main-check: %s" % exc)
    except (gitops.GitError, OSError, ValueError, RuntimeError) as exc:
        _say(err, "main-check: %s" % exc)
    return 2


def _run(repo_root: Path, cfg: Any, force: bool, out: Any, err: Any) -> int:
    path = state_path(repo_root)
    if path is None:
        _say(out, "No sweep: this repo has no origin remote.")
        return 0
    every = int(getattr(cfg, "check_sweep_every", DEFAULT_EVERY))
    if every <= 0 and not force:
        _say(out, "No sweep: check.sweep_every is 0 (off).")
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with nonblocking_flock(_lock_path(path)):
            return _locked(repo_root, cfg, path, every, force, out, err)
    except LockHeld:
        _say(out, "A full check of %s is already running for this repo." % cfg.base)
        return 0


def _locked(repo_root: Path, cfg: Any, path: Path, every: int, force: bool, out: Any, err: Any) -> int:
    base = cfg.base
    gitops.git(["fetch", "--quiet", "origin", base], repo_root)
    tip = _tip(repo_root, base)
    state = {**(read_json_object(path) or {}), **_identity(repo_root, base)}
    decision, merges, suspects = _position(repo_root, state, tip, every, force)
    if decision == FIRST:
        _record(repo_root, path, base, tip, "first", [])
        _say(out, "No green sweep recorded yet: %s at %s is the starting point (assumed green)." % (base, tip[:12]))
        return 0
    if decision in (OFF, NOT_DUE):
        _say(out, "Not due: %s merge(s) since the last green sweep %s; a sweep runs every %d."
             % (merges, str(state.get("last_green"))[:12], every))
        return 0
    if decision == LOST:
        state = _record(repo_root, path, base, tip, "lost", [])
        _say(out, "The last green sweep %s is no longer in %s's history; checking the tip."
             % (state["lost_anchor"][:12], base))
    repo = state["repo"]
    tree = gitops.tree_id(repo_root, tip)
    # A recorded pass is keyed by tree and command, not by checkout folder, so it cannot clear a red the folder
    # name may have caused. Only a run clears a red.
    if not isinstance(state.get("red"), dict) and checks.pass_on_record(repo, tree, [cfg.check_full]):
        _record(repo_root, path, base, tip, "green", [])
        _say(out, "Green: the full check already passed on %s's tree at %s (recorded pass reused; nothing run)."
             % (base, tip[:12]))
        return 0
    out_dir = repo_dir(repo) / "main-check"
    result, files, names = _check_tip(repo_root, cfg, tip, out_dir, err)
    if result.ok:
        checks.record_pass(repo, result.tree or tree, cfg.check_full)
        _record(repo_root, path, base, tip, "green", [])
        _say(out, "Green: the full check passed on %s at %s." % (base, tip[:12]))
        return 0
    extra: Dict[str, Any] = {"base": base, "folder": scratch.SWEEP_CHECKOUT}
    if files:
        extra["files"] = files
    if names:
        extra["names"] = names
    if result.timed_out:
        extra["timed_out"] = True
    red_state = _record(repo_root, path, base, tip, "red", suspects, output_path=result.output_path,
                        merges=merges if merges is not None else len(suspects), extra=extra)
    _say(err, red_report(base, red_state["red"]))
    return 1


def status(repo_root: Path, cfg: Any, out: Any = None) -> int:
    """What `main-check --status` prints. Runs nothing and fetches nothing. 2 on a git fault."""
    out = out or sys.stdout
    every = int(getattr(cfg, "check_sweep_every", DEFAULT_EVERY))
    path = state_path(repo_root)
    if path is None:
        _say(out, "No sweep: this repo has no origin remote.")
        return 0
    state = read_json_object(path) or {}
    last = str(state.get("last_green") or "")
    try:
        tip = _tip(repo_root, cfg.base)
        decision, merges, _s = _position(Path(repo_root), state, tip, every, False)
    except (gitops.GitError, OSError) as exc:
        _say(out, "main-check: %s" % exc)
        return 2
    _say(out, "Default branch: %s at %s" % (cfg.base, tip[:12]))
    _say(out, "Last green sweep: %s%s" % (last[:12] or "none recorded yet",
                                          " (checked %s)" % state["checked_at"] if state.get("checked_at") else ""))
    _say(out, "Merges since: %s" % ("unknown" if merges is None else merges))
    _say(out, "check.sweep_every: %d%s" % (every, " (off)" if every <= 0 else ""))
    due = "no" if every <= 0 else {DUE: "yes", LOST: "yes (the last green sweep is no longer in the history)",
                                   FIRST: "no (the next merge records the starting point)"}.get(decision, "no")
    _say(out, "Due: %s" % due)
    _say(out, "Running: %s" % ("yes" if is_running(Path(repo_root)) else "no"))
    if isinstance(state.get("red"), dict):
        _say(out, "")
        _say(out, red_report(cfg.base, state["red"]))
        _say(out, fix_line(state["red"]))
    return 0


def doctor_line(repo_root: Path, every: int) -> str:
    """The doctor note: the effective setting and the last green sweep (or none recorded yet)."""
    if every <= 0:
        return "note check.sweep_every is 0: the full check of the default branch after merges is off"
    try:
        last = str(read_state(repo_root).get("last_green") or "")
    except Exception:
        last = ""
    return ("note check.sweep_every is %d: after every %d merges the full check runs on the default branch's tip "
            "(`main-check`); last green sweep: %s" % (every, every, last[:12] or "none recorded yet"))


__all__ = ["sweep_due", "decide", "next_state", "red_report", "inbox_line", "merge_hold", "current_hold",
           "start_if_due", "start_if_due_at", "start_line", "StartResult", "spawn_log", "run", "status",
           "doctor_line", "red_lines", "state_path", "is_running", "DEFAULT_EVERY", "MODE",
           "fix_line", "report_red", "current_red", "set_fix_ticket", "StateBusy"]
