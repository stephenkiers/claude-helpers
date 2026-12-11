#!/usr/bin/env python3
"""
Unattended sequential benchmark runner for /implement-with-haiku.

Each run executes `claude -p "/implement-with-haiku <plan>"` in a fresh
worktree on its own throwaway branch at the fixture's base SHA, times it with a monotonic clock
(wall_seconds, the total), and reads per-stage timing from the telemetry
events appended during the run. Two runs per side (before/after).

The "before" batch must run at a SHA that contains this PR's stage markers,
so "before" means "before the optimizations", not "before the PR".
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Tuple

try:
    import fcntl
except ImportError:  # non-POSIX: fall back to O_EXCL in bench_lock
    fcntl = None  # type: ignore[assignment]

SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")

# Metric keys named in proposals.json 'stages' that are not stage names.
METRIC_NAMES = frozenset({"ledger_calls_seconds", "serial_test_loop_seconds", "judge_opus_count"})

COMMAND_NAME = "implement-with-haiku"

# Appended to the system prompt of every run. Without it the orchestrator may judge the small
# fixture "too small for the pipeline" and implement it directly (seen 2026-12-06 on code that
# ran the pipeline 8/8 two days earlier), which measures nothing. Both sides of a comparison get
# the same text, and it is part of claude_flags, so the fingerprint keeps old and new runs apart.
BENCH_STEER = (
    "This is a benchmark run of /implement-with-haiku. Run the command's full pipeline exactly as "
    "written, whatever the plan's size: Haiku units, every round, every telemetry stage marker, the "
    "ledger, and finish. Do not implement the plan directly or skip any step."
)

# Flags passed to every `claude -p` call; recorded verbatim in each run record. The
# orchestrator model is pinned so a settings.json change cannot move it between batches.
CLAUDE_FLAGS = ("--output-format", "json", "--permission-mode", "bypassPermissions", "--model", "sonnet",
                "--append-system-prompt", BENCH_STEER)

# A push URL no git transport can reach, so an accidental push fails. This stops accidental
# publishing only; it is not a sandbox (a run can still reach GitHub with other credentials).
BLOCKED_PUSH_URL = "file:///dev/null/bench-push-blocked"

# Fixture choices: name -> directory under benchmarks/implement-with-haiku/ ("" is the top level).
FIXTURES = {"small": "", "medium": "medium"}

# Record fields that must match across every run that report compares.
FINGERPRINT_KEYS = ("claude_version", "fixture_version", "base_sha", "claude_flags", "plan_sha256")

SWEPT_REASON = "swept/interrupted stage"

# The command's final message may carry a receipt-style `UNITS: <n>` line.
UNITS_LINE = re.compile(r"^UNITS:\s*(\d+)\s*$", re.MULTILINE)
ROUND1_UNITS_LINE = re.compile(r"Round 1 \(implement\):[^\n\[]*\[(\d+) units?\b")
SUMMARY_UNITS_LINE = re.compile(r"^\s*Units:\s*(\d+)\b", re.MULTILINE)


def default_fixture_dir() -> Path:
    """Return the benchmark fixture directory, resolved relative to this script."""
    return Path(__file__).resolve().parent.parent / "benchmarks" / "implement-with-haiku"


def fixture_dir_for(name: str) -> Path:
    """Return the directory of a named fixture (see FIXTURES); raises ValueError for an unknown name."""
    if name not in FIXTURES:
        raise ValueError(f"unknown fixture {name!r}; choose one of {', '.join(sorted(FIXTURES))}")
    sub = FIXTURES[name]
    return default_fixture_dir() / sub if sub else default_fixture_dir()


def default_proposals_path() -> Path:
    """Return the default proposals.json location (inside the fixture directory)."""
    return default_fixture_dir() / "proposals.json"


def is_sha(value: Any) -> bool:
    """Return True if value is exactly 40 lowercase hex characters."""
    return isinstance(value, str) and SHA_PATTERN.match(value) is not None


def is_int(value: Any) -> bool:
    """Return True for ints, rejecting bool (a subclass of int)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _git_ok(repo: Path, args: List[str]) -> bool:
    """Run a git command in repo with an argument list; True if it exits 0."""
    result = subprocess.run(
        ["git", "-C", str(repo)] + args,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def verify_fixture(fixture_dir: Path, repo: Path) -> Dict[str, Any]:
    """Verify fixture.json and plan.md, return fixture dict.

    Raises ValueError with substrings:
    - "plan_sha256 mismatch" if plan.md SHA256 doesn't match
    - "base_sha not found" if base_sha cannot be resolved in git
    - "base_sha is not a 40-character SHA" if base_sha is malformed
    """
    fixture_path = fixture_dir / "fixture.json"
    plan_path = fixture_dir / "plan.md"

    if not fixture_path.exists():
        raise ValueError(f"fixture.json not found at {fixture_path}")

    with open(fixture_path) as f:
        fixture = json.load(f)

    if not isinstance(fixture, dict):
        raise ValueError("fixture.json must contain a JSON object")

    # Verify required keys
    for key in ("fixture_version", "base_sha", "plan_sha256", "expected_units", "target_config"):
        if key not in fixture:
            raise ValueError(f"fixture.json missing required key: {key}")

    target_config = fixture["target_config"]
    if not (
        isinstance(target_config, dict)
        and isinstance(target_config.get("repo_cache"), dict)
        and isinstance(target_config.get("project_yaml"), str)
    ):
        raise ValueError("fixture.json target_config needs a repo_cache object and a project_yaml string")

    # Verify plan.md exists and matches SHA256
    if not plan_path.exists():
        raise ValueError(f"plan.md not found at {plan_path}")

    with open(plan_path, "rb") as f:
        plan_bytes = f.read()

    actual_sha = hashlib.sha256(plan_bytes).hexdigest()
    expected_sha = fixture.get("plan_sha256", "")

    if actual_sha != expected_sha:
        raise ValueError(
            f"plan_sha256 mismatch: expected {expected_sha}, got {actual_sha}"
        )

    # Verify base_sha is a full SHA and resolves in git
    base_sha = fixture["base_sha"]
    if not is_sha(base_sha):
        raise ValueError(f"base_sha is not a 40-character SHA: {base_sha!r}")

    if not _git_ok(repo, ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{base_sha}^{{commit}}"]):
        raise ValueError(
            f"base_sha not found: {base_sha} does not resolve in git"
        )

    return fixture


def check_preconditions(
    fixture_dir: Path,
    repo: Path,
    batch: str,
    tooling_sha: str,
    proposals_path: Optional[Path] = None,
) -> None:
    """Check preconditions that do not need the benchmark lock: proposals.json.

    The caller holds the benchmark lock (see bench_lock) around this check.

    Raises ValueError with substrings:
    - "proposals.json" if proposals.json is missing or not committed
    - "tooling_sha" if tooling_sha is not a 40-character SHA
    """
    if not is_sha(tooling_sha):
        raise ValueError(f"tooling_sha is not a 40-character SHA: {tooling_sha!r}")

    if proposals_path is None:
        proposals_path = fixture_dir / "proposals.json"
    suffix = " for 'before' batch" if batch == "before" else ""

    if not proposals_path.exists():
        raise ValueError(f"proposals.json not found{suffix}")

    # Committed-ness is checked against the git repo that holds the fixture
    if not _git_ok(proposals_path.parent, ["ls-files", "--error-unmatch", "--", proposals_path.name]):
        raise ValueError(f"proposals.json not committed{suffix}")


def _open_flocked(lock_path: Path) -> int:
    """Open lock_path and take LOCK_EX|LOCK_NB on it; return the locked fd.

    The kernel drops the lock when the owning process dies, so a SIGKILL or
    power loss cannot leave a stale lock. If the lock file was unlinked by its
    previous holder between our open and our flock, the fd is for a dead inode;
    that case is detected by comparing inodes and retried on the new file.
    Raises ValueError if another run holds the lock.
    """
    assert fcntl is not None
    while True:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise ValueError(f"Another bench run is in progress (lock held: {lock_path})")
        try:
            same_file = os.fstat(fd).st_ino == os.stat(str(lock_path)).st_ino
        except FileNotFoundError:
            same_file = False
        if same_file:
            return fd
        os.close(fd)


@contextmanager
def bench_lock(bench_dir: Optional[Path] = None) -> Iterator[Path]:
    """Hold the exclusive benchmark lock for the duration of the block.

    On POSIX the lock is an flock held for the process lifetime; the lock file
    records the owning PID and is unlinked on a clean exit, even when the block
    raises. Without fcntl the lock falls back to O_CREAT|O_EXCL. Raises
    ValueError if another run holds the lock.
    """
    if bench_dir is None:
        bench_dir = Path.home() / ".claude" / "bench"
    bench_dir.mkdir(parents=True, exist_ok=True)

    lock_path = bench_dir / "bench.lock"

    if fcntl is None:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ValueError(f"Another bench run is in progress (lock held: {lock_path})")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(f"{os.getpid()}\n")
            yield lock_path
        finally:
            try:
                os.unlink(str(lock_path))
            except FileNotFoundError:
                pass
        return

    fd = _open_flocked(lock_path)
    try:
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        yield lock_path
    finally:
        # Unlink while still holding the lock, then release it.
        try:
            os.unlink(str(lock_path))
        except FileNotFoundError:
            pass
        os.close(fd)


def stage_names_from_proposals(proposals: Dict[str, Any]) -> List[str]:
    """Return the sorted real stage names targeted by non-already-done proposals.

    Metric names (see METRIC_NAMES) are excluded: they are not stages.
    """
    names: Set[str] = set()
    for proposal in proposals.get("proposals", []):
        if proposal.get("status") == "already-done":
            continue
        for name in proposal.get("stages", []):
            if name not in METRIC_NAMES:
                names.add(name)
    return sorted(names)


def claude_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The environment for a measured claude run: the caller's, pinned and unable to publish.

    The auto-updater is off so the CLI cannot change version mid-batch, and the
    GitHub tokens are replaced so a stray `gh` call fails fast instead of
    touching the real repository. Pushes are blocked separately by block_push,
    in the clone's own config: a GIT_CONFIG_* override here would also reach
    the fixture's test suite, whose tests push to throwaway local remotes.
    """
    env = dict(os.environ if base is None else base)
    env["DISABLE_AUTOUPDATER"] = "1"
    env["GH_TOKEN"] = "bench-disabled"
    env["GITHUB_TOKEN"] = "bench-disabled"
    return env


def block_push(repo: Path) -> None:
    """Point the clone's origin push URL at BLOCKED_PUSH_URL so no run can publish.

    Sets remote.origin.pushurl in the repository's local config (shared by its
    worktrees); fetching still uses remote.origin.url. Persistent by design: the
    benchmark runs from a dedicated clone. Raises ValueError if git fails.
    """
    _git(repo, ["config", "--local", "remote.origin.pushurl", BLOCKED_PUSH_URL])


def push_blocked(repo: Path) -> bool:
    """True when the clone's origin push URL is BLOCKED_PUSH_URL."""
    result = subprocess.run(
        ["git", "-C", str(repo), "config", "--get", "remote.origin.pushurl"],
        capture_output=True, text=True, check=False,
    )
    return result.returncode == 0 and result.stdout.strip() == BLOCKED_PUSH_URL


def claude_version(runner: "Runner") -> Optional[str]:
    """The `claude --version` output, stripped, or None if it cannot be read."""
    try:
        result = runner(["claude", "--version"], capture_output=True, text=True, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    out = (result.stdout or "").strip()
    return out if result.returncode == 0 and out else None


def default_telemetry_log() -> Path:
    """Return the default telemetry log path (the append-only events.jsonl)."""
    return Path.home() / ".claude" / "telemetry" / "events.jsonl"


def build_claude_command(plan_path: Path) -> List[str]:
    """Return the argument list that runs /implement-with-haiku on plan_path headlessly."""
    return ["claude", "-p", f"/implement-with-haiku {plan_path}"] + list(CLAUDE_FLAGS)


def telemetry_offset(log_path: Path) -> int:
    """Return the current byte size of the telemetry log, or 0 if it does not exist yet."""
    try:
        return log_path.stat().st_size
    except FileNotFoundError:
        return 0


def read_new_events(log_path: Path, offset: int) -> List[Dict[str, Any]]:
    """Return the JSON-object events appended to log_path after byte offset.

    If the log is now shorter than offset (it was rotated or truncated), the
    whole file is read. Lines that are not JSON objects are skipped.
    """
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            if f.tell() < offset:
                offset = 0
            f.seek(offset)
            data = f.read()
    except FileNotFoundError:
        return []
    events: List[Dict[str, Any]] = []
    for raw in data.splitlines():
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _cwd_in(cwd: Any, worktree: Path) -> bool:
    """True if the event cwd is worktree or a directory inside it (symlinks resolved)."""
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        resolved = Path(cwd).resolve()
        root = worktree.resolve()
    except OSError:
        return False
    return resolved == root or root in resolved.parents


def _epoch(value: Any) -> Optional[float]:
    """Seconds since the epoch for an ISO-8601 timestamp (a trailing Z is accepted), or None."""
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def summarize_run_telemetry(events: List[Dict[str, Any]], worktree: Path) -> Dict[str, Any]:
    """Reduce one run's newly appended telemetry events to stage timings.

    The run's command is the first command.begin for "implement-with-haiku"
    whose cwd is worktree (or inside it). Its stage.end events (matched by
    command_id) give stages[name] = sum of numeric elapsed_seconds. A stage.end
    with outcome.status "interrupted" or a truthy "swept" field makes the run
    invalid. Returns command_id, session_id, stages, command_status (the
    command.end outcome status, or None if there was no command.end),
    stage_windows (name -> list of [start, end] epoch seconds, one per
    stage.end with a timestamp; start is end - elapsed_seconds) and
    invalid_reasons.
    """
    summary: Dict[str, Any] = {
        "command_id": None,
        "session_id": None,
        "stages": {},
        "command_status": None,
        "stage_windows": {},
        "invalid_reasons": [],
    }
    begin = next(
        (
            e for e in events
            if e.get("event_type") == "command.begin"
            and e.get("command") == COMMAND_NAME
            and _cwd_in(e.get("cwd"), worktree)
        ),
        None,
    )
    if begin is None or not isinstance(begin.get("command_id"), str):
        summary["invalid_reasons"].append("no command.begin for implement-with-haiku in the run worktree")
        return summary

    command_id = begin["command_id"]
    summary["command_id"] = command_id
    summary["session_id"] = begin.get("session_id")
    stages: Dict[str, float] = {}
    windows: Dict[str, List[List[float]]] = {}
    swept = False
    for event in events:
        if event.get("command_id") != command_id:
            continue
        event_type = event.get("event_type")
        outcome = event.get("outcome")
        status = outcome.get("status") if isinstance(outcome, dict) else None
        if event_type == "command.end":
            summary["command_status"] = status
            continue
        if event_type != "stage.end":
            continue
        if status == "interrupted" or event.get("swept"):
            swept = True
        name = event.get("stage")
        elapsed = event.get("elapsed_seconds")
        if isinstance(name, str) and isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool):
            stages[name] = stages.get(name, 0.0) + float(elapsed)
            end = _epoch(event.get("timestamp"))
            if end is not None:
                windows.setdefault(name, []).append([end - float(elapsed), end])
    summary["stages"] = stages
    summary["stage_windows"] = windows
    if swept:
        summary["invalid_reasons"].append(SWEPT_REASON)
    return summary


def parse_claude_output(stdout: str) -> Dict[str, Any]:
    """Best-effort parse of `claude -p --output-format json` stdout.

    Returns is_error (bool or None), result (str or None) and session_id
    (str or None); unparseable output yields all None.
    """
    info: Dict[str, Any] = {"is_error": None, "result": None, "session_id": None}
    try:
        data = json.loads(stdout)
    except (TypeError, ValueError):
        return info
    if not isinstance(data, dict):
        return info
    if isinstance(data.get("is_error"), bool):
        info["is_error"] = data["is_error"]
    if isinstance(data.get("result"), str):
        info["result"] = data["result"]
    if isinstance(data.get("session_id"), str):
        info["session_id"] = data["session_id"]
    return info


UNIT_ID_LINE = re.compile(r"^Unit-Id:[ \t]*(\S+)[ \t]*$", re.MULTILINE)


def units_from_commits(worktree: Path, base_sha: str) -> Optional[int]:
    """Count distinct `Unit-Id:` lines on the worktree's commits since base_sha, or None.

    The command commits each round-1 unit with a `Unit-Id: <id>` trailer, so this
    count does not depend on how the model words its final summary. The whole
    message body is scanned, not just git's trailer block: a model that commits
    with `-m "$M" -m "Unit-Id: $U" -m "Co-Authored-By: ..."` puts the id in its
    own paragraph, where git does not parse it as a trailer. None when git fails
    or no commit carries the line.
    """
    proc = subprocess.run(
        ["git", "-C", str(worktree), "log", "--format=%B", f"{base_sha}..HEAD"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return None
    ids = {m.group(1) for m in UNIT_ID_LINE.finditer(proc.stdout)}
    return len(ids) or None


def units_from_result_line(text: Optional[str]) -> Optional[int]:
    """The last `UNITS: <n>` receipt line in the final message, or None."""
    matches = UNITS_LINE.findall(text or "")
    return int(matches[-1]) if matches else None


def units_from_result(text: Optional[str]) -> Optional[int]:
    """Return the unit count from the command's final message, or None.

    Prefers the last `UNITS: <n>` line (flow receipt shape). Outside a flow the
    final summary carries no receipt, so fall back to the TIMING block's
    `Round 1 (implement): <mm:ss>  [<n> units ...]` line, and then to the
    round-1 section's `Units: <n>` line (the model sometimes omits TIMING).
    """
    if not text:
        return None
    matches = UNITS_LINE.findall(text)
    if matches:
        return int(matches[-1])
    timing = ROUND1_UNITS_LINE.findall(text)
    if timing:
        return int(timing[-1])
    summary = SUMMARY_UNITS_LINE.findall(text)
    return int(summary[-1]) if summary else None


def default_projects_root() -> Path:
    """Where Claude Code keeps session transcripts (~/.claude/projects)."""
    return Path.home() / ".claude" / "projects"


def find_transcript(session_id: Optional[str], projects_root: Path) -> Optional[Path]:
    """Return the main transcript <projects_root>/<slug>/<session_id>.jsonl, or None."""
    if not session_id or not re.fullmatch(r"[A-Za-z0-9._-]+", session_id):
        return None
    matches = sorted(projects_root.glob(f"*/{session_id}.jsonl"))
    return matches[0] if matches else None


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    """The JSON-object lines of a jsonl file; unreadable files and junk lines yield nothing."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def _timestamps(entries: List[Dict[str, Any]]) -> List[float]:
    return [t for t in (_epoch(e.get("timestamp")) for e in entries) if t is not None]


TEST_FILE = re.compile(r"tests/test_[A-Za-z0-9_-]+\.py")
TEST_LOOP = re.compile(r"\bfor\s+\w+\s+in\s+[^;]*tests/test_")


def is_serial_test_loop(command: str) -> bool:
    """Heuristic: a Bash command that runs test files one after another.

    True for a shell `for` loop over tests/test_* paths, or a command naming two
    or more distinct tests/test_*.py files (run back to back). The full-suite
    runner (run_all.py) runs suites in parallel and does not count.
    """
    if "run_all.py" in command:
        return False
    return bool(TEST_LOOP.search(command)) or len(set(TEST_FILE.findall(command))) >= 2


def parse_subagents(directory: Path) -> List[Dict[str, Any]]:
    """One entry per subagent transcript in directory (agent-<id>.jsonl plus .meta.json).

    Each entry has id, type, model, description, tool_use_id, start, end and
    seconds (last minus first timestamp in its transcript; None when it has none).
    """
    agents: List[Dict[str, Any]] = []
    if not directory.is_dir():
        return agents
    for meta_path in sorted(directory.glob("*.meta.json")):
        try:
            meta = json.loads(meta_path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        stem = meta_path.name[: -len(".meta.json")]
        times = _timestamps(_read_jsonl(directory / f"{stem}.jsonl"))
        start = min(times) if times else None
        end = max(times) if times else None
        agents.append({
            "id": stem,
            "type": meta.get("agentType"),
            "model": meta.get("model"),
            "description": meta.get("description"),
            "tool_use_id": meta.get("toolUseId"),
            "start": start,
            "end": end,
            "seconds": (end - start) if start is not None and end is not None else None,
        })
    return agents


def parse_transcript(path: Path) -> Dict[str, Any]:
    """Measure one run from its main transcript and its subagent transcripts.

    Tool uses are taken from the first timestamped entry that carries them
    (transcripts repeat some entries without a timestamp). A foreground tool's
    duration is its tool_result time minus its tool_use time; background Bash
    calls have no measurable duration here. Returns:
    - tool_calls: tool uses in the main transcript (the orchestrator's own calls)
    - ledger_calls / ledger_calls_seconds: Bash calls running implement-ledger.py
    - serial_test_loop_seconds: foreground Bash calls that is_serial_test_loop matches
    - judge_opus_count: distinct Opus agents (Agent input model "opus", or an Opus subagent)
    - asks: AskUserQuestion calls; gate_scans: Bash calls running anti-cheat-scan.py
    - agents: parse_subagents of <dir>/<session_id>/subagents
    """
    uses: Dict[str, Tuple[float, str, Dict[str, Any]]] = {}
    results: Dict[str, float] = {}
    for entry in _read_jsonl(path):
        ts = _epoch(entry.get("timestamp"))
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if ts is None or not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                inp = block.get("input")
                uses.setdefault(block["id"], (ts, str(block.get("name")), inp if isinstance(inp, dict) else {}))
            elif block.get("type") == "tool_result" and isinstance(block.get("tool_use_id"), str):
                results.setdefault(block["tool_use_id"], ts)

    ledger_calls = 0
    ledger_seconds = 0.0
    serial_seconds = 0.0
    asks = 0
    gate_scans = 0
    opus_ids: Set[str] = set()
    for use_id, (ts, name, inp) in uses.items():
        if name == "Bash":
            command = str(inp.get("command", ""))
            done = results.get(use_id)
            duration = done - ts if done is not None and inp.get("run_in_background") is not True else 0.0
            if "implement-ledger.py" in command:
                ledger_calls += 1
                ledger_seconds += max(0.0, duration)
            if is_serial_test_loop(command):
                serial_seconds += max(0.0, duration)
            if "anti-cheat-scan.py" in command:
                gate_scans += 1
        elif name == "AskUserQuestion":
            asks += 1
        elif name in ("Agent", "Task") and inp.get("model") == "opus":
            opus_ids.add(use_id)

    agents = parse_subagents(path.parent / path.stem / "subagents")
    for agent in agents:
        if model_family(agent["model"]) == "opus":
            opus_ids.add(agent["tool_use_id"] or agent["id"])
    return {
        "tool_calls": len(uses),
        "ledger_calls": ledger_calls,
        "ledger_calls_seconds": ledger_seconds,
        "serial_test_loop_seconds": serial_seconds,
        "judge_opus_count": len(opus_ids),
        "asks": asks,
        "gate_scans": gate_scans,
        "agents": agents,
    }


def _window_bounds(windows: Dict[str, List[List[float]]], name: str) -> Optional[Tuple[float, float]]:
    spans = windows.get(name) or []
    if not spans:
        return None
    return min(w[0] for w in spans), max(w[1] for w in spans)


def derived_metrics(
    stages: Dict[str, float],
    windows: Dict[str, List[List[float]]],
    agents: Optional[List[Dict[str, Any]]],
) -> Dict[str, Optional[float]]:
    """Recoverable-time metrics that need more than one stage sum; None when unmeasurable.

    p6_seconds (pre-warm during Round 1): plan-sizing plus the idle gap between
    the end of round1-join and the start of fanout, capped at round1-join
    itself, since only work that fits inside the Round 1 wait can be hidden.

    sweep_share_seconds (earlier sweeps): among agents that start inside the
    fanout window, how long the sweep agents (description contains "sweep") run
    past the last non-sweep agent (or past the fanout start when there is none).
    """
    out: Dict[str, Optional[float]] = {"p6_seconds": None, "sweep_share_seconds": None}
    join = _window_bounds(windows, "round1-join")
    fanout = _window_bounds(windows, "fanout")
    if join is not None and fanout is not None and "plan-sizing" in stages and "round1-join" in stages:
        hideable = stages["plan-sizing"] + max(0.0, fanout[0] - join[1])
        out["p6_seconds"] = min(hideable, stages["round1-join"])
    if fanout is not None and agents is not None:
        inside = [a for a in agents if a.get("start") is not None and a.get("end") is not None
                  and fanout[0] <= a["start"] <= fanout[1]]
        sweeps = [a["end"] for a in inside if "sweep" in str(a.get("description") or "").lower()]
        others = [a["end"] for a in inside if "sweep" not in str(a.get("description") or "").lower()]
        if sweeps:
            out["sweep_share_seconds"] = max(0.0, max(sweeps) - (max(others) if others else fanout[0]))
        elif inside:
            out["sweep_share_seconds"] = 0.0
    return out


MODEL_FAMILIES = ("haiku", "sonnet", "opus", "fable")


def model_family(model: Any) -> Any:
    """Map a model alias or full ID to its family ("claude-haiku-4-5-2025..." -> "haiku").

    Subagent metadata records either form for the same model, so routes and the
    Opus-judge check compare families. Values with no known family pass through.
    """
    if isinstance(model, str):
        low = model.lower()
        for family in MODEL_FAMILIES:
            if family in low:
                return family
    return model


def path_signature(units: Optional[int], transcript: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The route a run took, so runs that did different work are not averaged together.

    None when the transcript was not read. agents counts subagents by "type:model family".
    """
    if transcript is None:
        return None
    counts: Dict[str, int] = {}
    for agent in transcript["agents"]:
        key = f"{agent.get('type')}:{model_family(agent.get('model'))}"
        counts[key] = counts.get(key, 0) + 1
    return {
        "units": units,
        "opus_judge": transcript["judge_opus_count"] > 0,
        "asked": transcript["asks"] > 0,
        "gate_rescanned": transcript["gate_scans"] > 1,
        "agents": dict(sorted(counts.items())),
    }


def path_key(record: Dict[str, Any]) -> Optional[str]:
    """A comparable string for a record's path signature, or None if it has none.

    Agent keys are re-normalized to "type:model family", so records written
    before model_family existed compare equal when only the model's spelling differs.
    """
    path = record.get("path")
    if not isinstance(path, dict):
        return None
    agents = path.get("agents")
    if isinstance(agents, dict):
        merged: Dict[str, Any] = {}
        for key, n in agents.items():
            kind, _, model = str(key).rpartition(":")
            norm = f"{kind}:{model_family(model)}" if kind else str(key)
            merged[norm] = merged.get(norm, 0) + n
        path = dict(path, agents=dict(sorted(merged.items())))
    return json.dumps(path, sort_keys=True)


def determine_outcome(returncode: int, is_error: Optional[bool], command_status: Optional[str]) -> str:
    """Combine the claude exit code, its is_error flag and the command.end status into one outcome.

    "success" needs exit 0, is_error not true, and a command.end with status
    success; otherwise a short reason naming what failed.
    """
    if returncode != 0:
        return f"claude exit {returncode}"
    if is_error:
        return "claude reported is_error"
    if command_status is None:
        return "no command.end"
    if command_status != "success":
        return f"command.end {command_status}"
    return "success"


def build_run_record(
    *,
    batch: str,
    run_index: int,
    base_sha: str,
    fixture_version: int,
    expected_units: Optional[int],
    tooling_sha: str,
    started_at: str,
    ended_at: str,
    wall_seconds: float,
    outcome: str,
    units: Optional[int],
    stages: Dict[str, float],
    claude_command: List[str],
    claude_exit_code: int,
    telemetry_path: Path,
    command_id: Optional[str] = None,
    session_id: Optional[str] = None,
    telemetry_reasons: Optional[List[str]] = None,
    load: Optional[Dict[str, Optional[float]]] = None,
    required_stages: Optional[List[str]] = None,
    plan_sha256: Optional[str] = None,
    claude_version_text: Optional[str] = None,
    is_push_blocked: Optional[bool] = None,
    stage_windows: Optional[Dict[str, List[List[float]]]] = None,
    transcript: Optional[Dict[str, Any]] = None,
    transcript_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Build a run record and set valid/invalid_reasons from validate_record.

    wall_seconds is the real elapsed time of the claude process (the total that
    select and report use); stages are per-stage sums from telemetry and may
    overlap. units is None when the run did not report a unit count, which
    validate_record flags. The transcript metrics (tool calls, ledger calls,
    the serial test loop, Opus judge count) come from parse_transcript and are
    null, not zero, when the transcript was not found. metrics holds every
    metric select can target; path is the run's path_signature.
    """
    record: Dict[str, Any] = {
        "batch": batch,
        "run_index": run_index,
        "tooling_sha": tooling_sha,
        "base_sha": base_sha,
        "fixture_version": fixture_version,
        "expected_units": expected_units,
        "started_at": started_at,
        "ended_at": ended_at,
        "wall_seconds": wall_seconds,
        "job_count": os.cpu_count() or 1,
        "load": load if load is not None else {},
        "machine": {"cpu_count": os.cpu_count(), "platform": sys.platform},
        "outcome": outcome,
        "units": units,
        "stages": dict(stages),
        "claude_command": list(claude_command),
        "claude_flags": list(CLAUDE_FLAGS),
        "claude_exit_code": claude_exit_code,
        "command_id": command_id,
        "session_id": session_id,
        "tool_calls": transcript["tool_calls"] if transcript else None,
        "ledger_calls": transcript["ledger_calls"] if transcript else None,
        "serial_test_loop_seconds": transcript["serial_test_loop_seconds"] if transcript else None,
        "judge_opus_count": transcript["judge_opus_count"] if transcript else None,
        "telemetry_path": str(telemetry_path),
        "plan_sha256": plan_sha256,
        "claude_version": claude_version_text,
        "push_blocked": is_push_blocked,
        "stage_windows": dict(stage_windows or {}),
        "transcript_path": str(transcript_path) if transcript_path else None,
        "agents": transcript["agents"] if transcript else None,
        "metrics": {},
        "path": path_signature(units, transcript),
        "valid": True,
        "invalid_reasons": [],
    }
    metrics: Dict[str, Optional[float]] = {
        key: (transcript[key] if transcript else None)
        for key in ("ledger_calls_seconds", "serial_test_loop_seconds", "judge_opus_count")
    }
    metrics.update(derived_metrics(stages, record["stage_windows"], transcript["agents"] if transcript else None))
    record["metrics"] = metrics
    _, reasons = validate_record(record, required_stages)
    reasons = list(telemetry_reasons or []) + reasons
    record["valid"] = not reasons
    record["invalid_reasons"] = reasons
    return record


def _git(repo: Path, args: List[str]) -> None:
    """Run a git command in repo with an argument list; raise ValueError on failure."""
    result = subprocess.run(
        ["git", "-C", str(repo)] + args,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed: {result.stderr.strip()}")


def _loadavg() -> Optional[float]:
    """Return the 1-minute load average, or None where it is unavailable."""
    try:
        return os.getloadavg()[0]
    except (AttributeError, OSError):
        return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def run_once(
    *,
    repo: Path,
    fixture: Dict[str, Any],
    plan_text: str,
    batch: str,
    run_index: int,
    tooling_sha: str,
    telemetry_log: Path,
    runner: Runner = subprocess.run,
    required_stages: Optional[List[str]] = None,
    claude_version_text: Optional[str] = None,
    projects_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run /implement-with-haiku once in a fresh worktree at base_sha; return its record.

    The worktree is on its own throwaway branch (the command refuses a
    detached HEAD). The worktree and the copied plan live in a new temp
    directory that is removed afterwards, even on failure. Two branches at most
    are deleted: the run's own throwaway bench-run-* branch, and the branch the
    worktree ends on if it did not exist before the run. If the branches cannot
    be listed beforehand, only the bench-run-* branch is deleted.
    runner is called once, for claude, with an argument list, cwd=<worktree>,
    capture_output, text and env=claude_env().
    The session transcript is then read from projects_root (default
    ~/.claude/projects) for the transcript metrics.
    """
    base_sha = fixture["base_sha"]
    target_config = fixture["target_config"]
    root = Path(tempfile.mkdtemp(prefix="bench-implement-")).resolve()
    worktree = root / "worktree"
    plan_path = root / "plan.md"
    run_branch = "bench-run-" + root.name[len("bench-implement-"):]
    added = False
    listed = subprocess.run(
        ["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads"],
        capture_output=True, text=True, check=False,
    )
    # None when the listing failed: no branch can then be shown to be new, so only run_branch is deleted.
    branches_before = set(listed.stdout.split()) if listed.returncode == 0 else None
    try:
        _git(repo, ["worktree", "add", "-b", run_branch, str(worktree), base_sha])
        added = True
        claude_dir = worktree / ".claude"
        claude_dir.mkdir(exist_ok=True)
        (claude_dir / "repo-cache.json").write_text(json.dumps(target_config["repo_cache"], indent=2) + "\n")
        (claude_dir / "project.yaml").write_text(target_config["project_yaml"])
        plan_path.write_text(plan_text)

        command = build_claude_command(plan_path)
        offset = telemetry_offset(telemetry_log)
        load_before = _loadavg()
        started_at = _utc_now()
        t0 = time.monotonic()
        result = runner(command, cwd=str(worktree), capture_output=True, text=True, check=False, env=claude_env())
        wall_seconds = time.monotonic() - t0
        ended_at = _utc_now()
        load_after = _loadavg()

        summary = summarize_run_telemetry(read_new_events(telemetry_log, offset), worktree)
        claude_info = parse_claude_output(result.stdout)
        outcome = determine_outcome(result.returncode, claude_info["is_error"], summary["command_status"])
        units = units_from_result_line(claude_info["result"])
        if units is None:
            units = units_from_commits(worktree, base_sha)
        if units is None:
            units = units_from_result(claude_info["result"])
        session_id = claude_info["session_id"] or summary["session_id"]
        transcript_path = find_transcript(session_id, projects_root or default_projects_root())
        transcript = parse_transcript(transcript_path) if transcript_path else None
        return build_run_record(
            batch=batch,
            run_index=run_index,
            base_sha=base_sha,
            fixture_version=fixture["fixture_version"],
            expected_units=fixture["expected_units"],
            tooling_sha=tooling_sha,
            started_at=started_at,
            ended_at=ended_at,
            wall_seconds=wall_seconds,
            outcome=outcome,
            units=units,
            stages=summary["stages"],
            claude_command=command,
            claude_exit_code=result.returncode,
            telemetry_path=telemetry_log,
            command_id=summary["command_id"],
            session_id=session_id,
            telemetry_reasons=summary["invalid_reasons"],
            load={"before": load_before, "after": load_after},
            required_stages=required_stages,
            plan_sha256=hashlib.sha256(plan_text.encode()).hexdigest(),
            claude_version_text=claude_version_text,
            is_push_blocked=push_blocked(repo),
            stage_windows=summary["stage_windows"],
            transcript=transcript,
            transcript_path=transcript_path,
        )
    finally:
        # The command makes its own feature branch in the worktree. Note it before the
        # worktree goes, and delete it after, only if this run created it.
        command_branch = None
        if added:
            head = subprocess.run(
                ["git", "-C", str(worktree), "symbolic-ref", "-q", "--short", "HEAD"],
                capture_output=True, text=True, check=False,
            )
            name = head.stdout.strip() if head.returncode == 0 else ""
            if name and name != run_branch and branches_before is not None and name not in branches_before:
                command_branch = name
        if added:
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        shutil.rmtree(str(root), ignore_errors=True)
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "prune"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if added:
            subprocess.run(
                ["git", "-C", str(repo), "branch", "-D", run_branch],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        if command_branch:
            subprocess.run(
                ["git", "-C", str(repo), "branch", "-D", command_branch],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


def run_batch(
    *,
    repo: Path,
    fixture_dir: Path,
    batch: str,
    runs: int,
    out_dir: Path,
    tooling_sha: str,
    telemetry_log: Path,
    runner: Runner = subprocess.run,
    bench_dir: Optional[Path] = None,
    proposals_path: Optional[Path] = None,
    projects_root: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Run the batch sequentially under the benchmark lock; write <out>/<batch>-<n>.json per run.

    Refuses to start if any output file already exists. Blocks pushes from the
    clone (block_push) and records `claude --version` once for the batch.
    proposals_path defaults to the fixture's own proposals.json, else the
    top-level one, which the medium fixture shares. Returns the records.
    """
    if runs < 1:
        raise ValueError(f"--runs must be at least 1, got {runs}")
    if not is_sha(tooling_sha):
        raise ValueError(f"--tooling-sha is not a 40-character SHA: {tooling_sha!r}")
    fixture = verify_fixture(fixture_dir, repo)
    plan_text = (fixture_dir / "plan.md").read_text()
    targets = [out_dir / f"{batch}-{n}.json" for n in range(1, runs + 1)]
    existing = [str(t) for t in targets if t.exists()]
    if existing:
        raise ValueError(f"refusing to overwrite existing run records: {', '.join(existing)}")

    records: List[Dict[str, Any]] = []
    with bench_lock(bench_dir):
        if proposals_path is None:
            local = fixture_dir / "proposals.json"
            proposals_path = local if local.exists() else default_proposals_path()
        check_preconditions(fixture_dir, repo, batch, tooling_sha, proposals_path)
        required_stages = stage_names_from_proposals(load_proposals(proposals_path))
        block_push(repo)
        version = claude_version(runner)
        out_dir.mkdir(parents=True, exist_ok=True)
        for n, target in enumerate(targets, start=1):
            record = run_once(
                repo=repo,
                fixture=fixture,
                plan_text=plan_text,
                batch=batch,
                run_index=n,
                tooling_sha=tooling_sha,
                telemetry_log=telemetry_log,
                runner=runner,
                required_stages=required_stages,
                claude_version_text=version,
                projects_root=projects_root,
            )
            target.write_text(json.dumps(record, indent=2) + "\n")
            records.append(record)
    return records


def validate_record(
    record: Dict[str, Any],
    required_stages: Optional[List[str]] = None,
) -> Tuple[bool, List[str]]:
    """Validate a run record for comparison use.

    A record is valid only if it has the required keys with the right types,
    a positive numeric wall_seconds, numeric stages including every stage in
    required_stages, a known unit count equal to expected_units (when
    expected_units is not null; the medium fixture leaves it null), outcome "success", and,
    when it carries them, valid true and no invalid_reasons.

    required_stages defaults to the stage names targeted by the default
    proposals.json.

    Returns (is_valid, reasons) where reasons is a list of validation errors.
    """
    required_keys = {
        "tooling_sha": str,
        "base_sha": str,
        "fixture_version": int,
        "job_count": int,
        "outcome": str,
        "units": int,
        "stages": dict,
    }

    if required_stages is None:
        required_stages = stage_names_from_proposals(load_proposals(default_proposals_path()))

    reasons: List[str] = []

    for key, key_type in required_keys.items():
        if key not in record:
            reasons.append(f"missing key: {key}")
        elif key_type is int:
            if not is_int(record[key]):
                reasons.append(f"{key} has wrong type: {type(record[key]).__name__}, expected int")
        elif not isinstance(record[key], key_type):
            reasons.append(f"{key} has wrong type: {type(record[key]).__name__}, expected {key_type.__name__}")

    wall = record.get("wall_seconds")
    if "wall_seconds" not in record:
        reasons.append("missing key: wall_seconds")
    elif not (isinstance(wall, (int, float)) and not isinstance(wall, bool) and wall > 0):
        reasons.append(f"wall_seconds must be a positive number, got {wall!r}")

    stages = record.get("stages")
    if isinstance(stages, dict):
        if not stages:
            reasons.append("no stage telemetry recorded")
        for name, value in stages.items():
            if not _is_number(value):
                reasons.append(f"stage {name} is not a number: {value!r}")
        for stage_name in required_stages:
            if stage_name not in stages:
                reasons.append(f"missing stage: {stage_name}")

    units = record.get("units")
    expected = record.get("expected_units")
    if "expected_units" not in record:
        reasons.append("missing key: expected_units")
    elif expected is not None and not is_int(expected):
        reasons.append(f"expected_units has wrong type: {type(expected).__name__}, expected int or null")
    if units is None:
        reasons.append("unit count unknown")
    elif is_int(expected) and units != expected:
        reasons.append(f"unit count: expected {expected}, got {units}")

    outcome = record.get("outcome")
    if isinstance(outcome, str) and outcome != "success":
        reasons.append(f"outcome: {outcome}")

    if "valid" in record and record["valid"] is not True:
        reasons.append("record marked invalid")
    prior = record.get("invalid_reasons")
    if prior:
        reasons.append(f"record has invalid_reasons: {prior}")

    return len(reasons) == 0, reasons


def load_proposals(proposals_path: Path) -> Dict[str, Any]:
    """Load proposals.json, raising ValueError on a missing file or bad content."""
    if not proposals_path.exists():
        raise ValueError(f"proposals.json not found at {proposals_path}")

    try:
        with open(proposals_path) as f:
            proposals = json.load(f)
    except json.JSONDecodeError as e:
        raise ValueError(f"proposals.json is not valid JSON ({proposals_path}): {e}")

    if not isinstance(proposals, dict):
        raise ValueError(f"proposals.json must contain a JSON object: {proposals_path}")

    defaults = proposals.get("defaults", {})
    entries = proposals.get("proposals", [])
    if not isinstance(defaults, dict):
        raise ValueError(f"proposals.json 'defaults' must be an object: {proposals_path}")
    if not isinstance(entries, list) or not all(isinstance(p, dict) for p in entries):
        raise ValueError(f"proposals.json 'proposals' must be a list of objects: {proposals_path}")
    for p in entries:
        stages = p.get("stages", [])
        if not isinstance(stages, list) or not all(isinstance(s, str) for s in stages):
            raise ValueError(
                f"proposals.json proposal {p.get('id', '?')!r} has a 'stages' that is not a list of strings: {proposals_path}"
            )
        if "metric" in p and not isinstance(p["metric"], str):
            raise ValueError(
                f"proposals.json proposal {p.get('id', '?')!r} has a 'metric' that is not a string: {proposals_path}"
            )
        if p.get("combine", "sum") not in ("sum", "min"):
            raise ValueError(
                f"proposals.json proposal {p.get('id', '?')!r} has a 'combine' other than sum or min: {proposals_path}"
            )
        for key in ("min_share_pct", "min_seconds"):
            if key in p and not _is_number(p[key]):
                raise ValueError(
                    f"proposals.json proposal {p.get('id', '?')!r} has a non-numeric {key}: {proposals_path}"
                )
    return proposals


def _is_number(value: Any) -> bool:
    """Return True for ints and floats, rejecting bool."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_run_files(run_dir: Path, pattern: str) -> List[Tuple[str, Optional[Dict[str, Any]]]]:
    """Read run records matching pattern in run_dir, sorted by file name.

    Returns (path, record) pairs. A file that is unreadable, malformed JSON, or
    not a JSON object yields (path, None) instead of raising.
    """
    entries: List[Tuple[str, Optional[Dict[str, Any]]]] = []
    if not run_dir.exists():
        return entries

    for file_path in sorted(run_dir.glob(pattern)):
        try:
            with open(file_path) as f:
                run = json.load(f)
        except (OSError, ValueError):
            entries.append((str(file_path), None))
            continue
        entries.append((str(file_path), run if isinstance(run, dict) else None))
    return entries


def partition_runs(
    run_dir: Path,
    pattern: str,
    required_stages: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Split the run records in run_dir into (valid records, invalid file paths).

    Every record is checked with validate_record; malformed files are invalid.
    """
    valid: List[Dict[str, Any]] = []
    invalid: List[str] = []
    for path, run in load_run_files(run_dir, pattern):
        if run is None or not validate_record(run, required_stages)[0]:
            invalid.append(path)
        else:
            valid.append(run)
    return valid, invalid


def mean_wall_seconds(runs: List[Dict[str, Any]]) -> float:
    """Mean of the runs' wall_seconds (the real total; stage sums overlap and are not a total)."""
    if not runs:
        return 0.0
    return sum(run["wall_seconds"] for run in runs) / len(runs)


def run_measure(run: Dict[str, Any], name: str) -> Optional[float]:
    """One named measure of a run: a metric from run["metrics"], else a stage; None when absent."""
    metrics = run.get("metrics")
    if isinstance(metrics, dict) and _is_number(metrics.get(name)):
        return float(metrics[name])
    stages = run.get("stages")
    if isinstance(stages, dict) and _is_number(stages.get(name)):
        return float(stages[name])
    return None


def recoverable_seconds(run: Dict[str, Any], proposal: Dict[str, Any]) -> Optional[float]:
    """A proposal's recoverable time in one run, or None when that run did not measure it.

    With a "metric" key it is that one measure. Otherwise its stages are
    combined by "combine": "sum" (default) adds the stages the run has, "min"
    takes the smallest (the overlap of two windows can be no longer than
    either). None when the run has none of them.
    """
    metric = proposal.get("metric")
    if isinstance(metric, str):
        return run_measure(run, metric)
    values = [v for v in (run_measure(run, n) for n in proposal.get("stages", [])) if v is not None]
    if not values:
        return None
    return min(values) if proposal.get("combine") == "min" else sum(values)


def modal_path(runs: List[Dict[str, Any]], minimum: int) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Keep the runs that took the most common path, when at least `minimum` of them did.

    Runs that took different routes (another unit count, an Opus judge, a
    question asked) did different work and are not averaged together. Returns
    (kept runs, info), info naming the path counts and whether it filtered.
    Without a path on any run, or with too few on the modal path, every run is
    kept and info says why.
    """
    counts: Dict[str, int] = {}
    for run in runs:
        key = path_key(run)
        if key is not None:
            counts[key] = counts.get(key, 0) + 1
    info: Dict[str, Any] = {"paths": [{"path": json.loads(k), "runs": n} for k, n in sorted(counts.items(), key=lambda kv: -kv[1])],
                            "unrecorded": sum(1 for r in runs if path_key(r) is None),
                            "filtered": False}
    if not counts:
        info["note"] = "no run recorded a path; all runs kept"
        return runs, info
    modal, n = max(counts.items(), key=lambda kv: kv[1])
    if n < minimum:
        info["note"] = f"modal path has {n} runs (< {minimum}); all runs kept, paths diverge"
        return runs, info
    kept = [r for r in runs if path_key(r) == modal]
    info["filtered"] = len(kept) != len(runs)
    if info["filtered"]:
        info["note"] = f"kept {len(kept)} of {len(runs)} runs on the modal path"
    return kept, info


def fingerprint(runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The FINGERPRINT_KEYS shared by runs; raises ValueError if any of them differ.

    Runs made with another CLI version, fixture, base, flag set or plan are
    not comparable. A key no run records is reported as None.
    """
    out: Dict[str, Any] = {}
    for key in FINGERPRINT_KEYS:
        seen = {json.dumps(r.get(key), sort_keys=True) for r in runs}
        if len(seen) > 1:
            raise ValueError(f"runs are not comparable: {key} differs ({', '.join(sorted(seen))})")
        out[key] = runs[0].get(key) if runs else None
    return out


def select(before_dir: Path, proposals_path: Path) -> Dict[str, Any]:
    """Qualify proposals against the valid before-runs.

    Reads proposals.json and the before-*.json run records in before_dir.
    Every record is checked with validate_record against the stages that
    proposals.json targets; invalid and malformed files are skipped and named.
    The valid runs must share a fingerprint (see fingerprint) and are narrowed
    to the modal path when at least two runs took it (see modal_path).

    Each proposal's recoverable time per run is recoverable_seconds; runs that
    did not measure it are left out of its mean, and a proposal no run
    measured is "unmeasured", never a 0-second "does-not-qualify". It is
    qualified when that time (averaged over the runs that measured it) is at least min_share_pct of
    the mean wall_seconds or at least min_seconds (either bar suffices; the
    effective threshold is the lower of the two). Already-done proposals
    never qualify.

    Writes nothing; the caller writes the returned selection. Raises ValueError
    if fewer than two valid before-runs exist, naming the invalid files.
    """
    proposals = load_proposals(proposals_path)

    before_runs, invalid_paths = partition_runs(
        before_dir, "before-*.json", stage_names_from_proposals(proposals)
    )

    if len(before_runs) < 2:
        raise ValueError(
            f"fewer than 2 valid before-runs (found {len(before_runs)} valid): "
            f"{', '.join(invalid_paths)}"
        )
    prints = fingerprint(before_runs)
    before_runs, path_info = modal_path(before_runs, 2)

    # Build selection based on proposals
    defaults = proposals.get("defaults", {"min_share_pct": 5, "min_seconds": 180})
    min_share = defaults.get("min_share_pct", 5)
    min_seconds = defaults.get("min_seconds", 180)

    mean_total = mean_wall_seconds(before_runs)

    selection: Dict[str, Any] = {
        "fixture_version": prints["fixture_version"],
        "fingerprint": prints,
        "path": path_info,
        "runs": {"valid": len(before_runs), "invalid": len(invalid_paths), "invalid_files": invalid_paths},
        "proposals": [],
    }

    for proposal in proposals.get("proposals", []):
        prop_id = proposal.get("id", "unknown")
        status = proposal.get("status", "candidate")

        if status == "already-done":
            selection["proposals"].append({
                "id": prop_id,
                "status": "does-not-qualify",
                "reason": "already-done entries never qualify",
            })
        elif status == "dropped":
            selection["proposals"].append({
                "id": prop_id,
                "status": "does-not-qualify",
                "reason": f"dropped after measurement: {proposal.get('dropped_ref', 'no reference')}",
            })
        else:
            proposal_min_share_pct = proposal.get("min_share_pct", min_share)
            proposal_min_seconds = proposal.get("min_seconds", min_seconds)

            recoverable_times = [
                t for t in (recoverable_seconds(run, proposal) for run in before_runs) if t is not None
            ]
            if not recoverable_times:
                selection["proposals"].append({
                    "id": prop_id,
                    "status": "unmeasured",
                    "reason": "no valid before-run measured "
                    + (proposal["metric"] if isinstance(proposal.get("metric"), str) else ", ".join(proposal.get("stages", []))),
                })
                continue
            mean_recoverable = sum(recoverable_times) / len(recoverable_times)

            # Compute thresholds. The win rule is OR: either bar suffices, so the
            # effective threshold is the lower of the share bar and the seconds bar.
            min_share_seconds = mean_total * (proposal_min_share_pct / 100)
            threshold = min(min_share_seconds, proposal_min_seconds)

            # Qualifies if mean_recoverable >= threshold (i.e. meets either bar)
            if mean_recoverable >= threshold:
                selection["proposals"].append({
                    "id": prop_id,
                    "status": "qualifies",
                    "numbers": {
                        "mean_total_wall": mean_total,
                        "mean_recoverable": mean_recoverable,
                        "measured_runs": len(recoverable_times),
                        "threshold": threshold,
                        "min_share_pct": proposal_min_share_pct,
                        "min_seconds": proposal_min_seconds,
                    },
                })
            else:
                selection["proposals"].append({
                    "id": prop_id,
                    "status": "does-not-qualify",
                    "reason": f"recoverable {mean_recoverable:.1f}s < threshold {threshold:.1f}s",
                    "numbers": {"mean_recoverable": mean_recoverable, "measured_runs": len(recoverable_times),
                                "threshold": threshold},
                })

    return selection


def compare_values(before_values: List[float], after_values: List[float]) -> Dict[str, Any]:
    """Mean, range, delta and verdict for one measure across two non-empty batches.

    The verdict is "real" if |delta| exceeds the larger of the two ranges,
    else "within-noise".
    """
    before_mean = sum(before_values) / len(before_values)
    after_mean = sum(after_values) / len(after_values)
    before_range = max(before_values) - min(before_values)
    after_range = max(after_values) - min(after_values)
    delta = after_mean - before_mean
    verdict = "real" if abs(delta) > max(before_range, after_range) else "within-noise"
    return {
        "before_mean": before_mean,
        "before_range": before_range,
        "after_mean": after_mean,
        "after_range": after_range,
        "delta": delta,
        "verdict": verdict,
    }


def report(
    before_dir: Path,
    after_dir: Path,
    required_stages: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Compare valid before and after run records, compute deltas and verdicts.

    Every record is checked with validate_record (against the stages the
    default proposals.json targets); invalid and malformed files are skipped
    and counted. A stage missing from a run is absent for that run (it is not
    counted as 0 seconds). The total is the mean wall_seconds, not a sum of
    stages, which overlap.

    Raises ValueError when the valid runs (both sides together) differ in any
    FINGERPRINT_KEYS. Each side is narrowed to its modal path when at least 3
    of its runs took it; otherwise all runs are kept and a limitation says so.
    """
    before_runs, before_invalid = partition_runs(before_dir, "before-*.json", required_stages)
    after_runs, after_invalid = partition_runs(after_dir, "after-*.json", required_stages)
    prints = fingerprint(before_runs + after_runs)
    before_runs, before_path = modal_path(before_runs, 3)
    after_runs, after_path = modal_path(after_runs, 3)

    report_data: Dict[str, Any] = {
        "runs": {
            "before": {"valid": len(before_runs), "invalid": len(before_invalid)},
            "after": {"valid": len(after_runs), "invalid": len(after_invalid)},
        },
        "fingerprint": prints,
        "path": {"before": before_path, "after": after_path},
        "total": None,
        "stages": {},
        "limitations": [
            "time-of-day/API speed drift between batches can affect results",
            "model-driven stages are noisy and show variance not covered by this analysis",
        ],
    }
    for side, info in (("before", before_path), ("after", after_path)):
        if not info["filtered"] and len(info["paths"]) > 1:
            report_data["limitations"].append(f"{side}: {info.get('note', 'runs took different paths')}")

    def stage_values(runs: List[Dict[str, Any]], name: str) -> List[float]:
        values = []
        for run in runs:
            stages = run.get("stages", {})
            if isinstance(stages, dict) and name in stages:
                values.append(stages[name])
        return values

    # Collect all stage names
    all_stages: Set[str] = set()
    for run in before_runs + after_runs:
        stages = run.get("stages", {})
        if isinstance(stages, dict):
            all_stages.update(stages.keys())

    for stage_name in sorted(all_stages):
        before_values = stage_values(before_runs, stage_name)
        after_values = stage_values(after_runs, stage_name)
        if before_values and after_values:
            report_data["stages"][stage_name] = compare_values(before_values, after_values)

    if before_runs and after_runs:
        report_data["total"] = compare_values(
            [run["wall_seconds"] for run in before_runs],
            [run["wall_seconds"] for run in after_runs],
        )

    return report_data


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Unattended sequential benchmark runner for /implement-with-haiku"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # run command
    run_parser = subparsers.add_parser("run", help="Run the benchmark batch (calls the claude CLI)")
    run_parser.add_argument("--tooling-sha", required=True, help="Full 40-character git SHA of tooling to test")
    run_parser.add_argument("--batch", required=True, choices=["before", "after"], help="Batch type")
    run_parser.add_argument("--runs", type=int, default=2, help="Number of runs")
    run_parser.add_argument(
        "--fixture", choices=sorted(FIXTURES), default="small",
        help="Which fixture to run (small: 3 units; medium: 6 independent modules)",
    )
    run_parser.add_argument("--out", type=Path, required=True, help="Output directory")
    run_parser.add_argument(
        "--telemetry-log",
        type=Path,
        default=None,
        help="Telemetry event log to read stage timings from (default: ~/.claude/telemetry/events.jsonl)",
    )

    # select command
    select_parser = subparsers.add_parser("select", help="Select candidates from proposals")
    select_parser.add_argument("--before", type=Path, required=True, help="Before runs directory")
    select_parser.add_argument(
        "--proposals",
        type=Path,
        default=None,
        help="Path to proposals.json (default: benchmarks/implement-with-haiku/proposals.json in this checkout)",
    )

    # report command
    report_parser = subparsers.add_parser("report", help="Report on before/after results")
    report_parser.add_argument("--before", type=Path, required=True, help="Before runs directory")
    report_parser.add_argument("--after", type=Path, required=True, help="After runs directory")

    args = parser.parse_args()

    try:
        if args.command == "run":
            records = run_batch(
                repo=Path(__file__).resolve().parent.parent,
                fixture_dir=fixture_dir_for(args.fixture),
                batch=args.batch,
                runs=args.runs,
                out_dir=args.out,
                tooling_sha=args.tooling_sha,
                telemetry_log=args.telemetry_log if args.telemetry_log is not None else default_telemetry_log(),
            )
            invalid = 0
            for record in records:
                name = f"{record['batch']}-{record['run_index']}.json"
                if record["valid"]:
                    print(f"{name}: valid, wall {record['wall_seconds']:.1f}s")
                else:
                    invalid += 1
                    print(f"{name}: INVALID ({'; '.join(record['invalid_reasons'])})")
            if invalid:
                print(f"Error: {invalid} of {len(records)} runs invalid", file=sys.stderr)
                return 1

        elif args.command == "select":
            proposals_path = args.proposals if args.proposals is not None else default_proposals_path()
            selection = select(args.before, proposals_path)

            selection_path = args.before / "selection.json"
            with open(selection_path, "w") as f:
                json.dump(selection, f, indent=2)

            print(f"Selection written to {selection_path}")

        elif args.command == "report":
            report_data = report(args.before, args.after)

            # Print report
            print("Benchmark Report")
            print("================")
            print("\nLimitations:")
            for limitation in report_data.get("limitations", []):
                print(f"  - {limitation}")

            runs = report_data["runs"]
            print(
                f"\nRuns: before {runs['before']['valid']} valid / {runs['before']['invalid']} invalid, "
                f"after {runs['after']['valid']} valid / {runs['after']['invalid']} invalid"
            )
            total = report_data.get("total")
            if total is not None:
                print("\nTotal (wall_seconds):")
                print(f"  Before: mean={total['before_mean']:.1f}s, range={total['before_range']:.1f}s")
                print(f"  After:  mean={total['after_mean']:.1f}s, range={total['after_range']:.1f}s")
                print(f"  Delta: {total['delta']:.1f}s, Verdict: {total['verdict']}")

            print("\nStage Results:")
            for stage_name, stats in report_data.get("stages", {}).items():
                print(f"\n{stage_name}:")
                print(f"  Before: mean={stats['before_mean']:.1f}s, range={stats['before_range']:.1f}s")
                print(f"  After:  mean={stats['after_mean']:.1f}s, range={stats['after_range']:.1f}s")
                print(f"  Delta: {stats['delta']:.1f}s, Verdict: {stats['verdict']}")

        return 0

    except (ValueError, OSError, subprocess.SubprocessError) as e:
        print(f"Error: {str(e)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
