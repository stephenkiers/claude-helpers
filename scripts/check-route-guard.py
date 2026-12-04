#!/usr/bin/env python3
"""
PreToolUse hook: send raw heavy check commands (npm test, pytest, cargo test, ...) through the
per-repo check queue (check-queue.py) instead of letting them run unqueued.

This is a convenience hook, not a guardrail. It is advisory routing: a command it does not
recognise, or one it cannot parse or resolve, is allowed. It fails open, so any internal error
allows the command. The off switch is the environment variable CLAUDE_CHECK_ROUTE=0.

Design and rationale: ADR-0008 and ADR-0021 (docs/adr/).

Classification only: this module decides whether a Bash command is a heavy check that should be
routed, and builds the deny message with the exact rerun command. It does not run anything.
"""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from shell_split import (  # noqa: E402
        UnparseableCommand,
        split_segments,
        strip_command_prefix,
        tokenize_segment,
    )
    _PARSER_OK = True
except Exception:  # the parser is unavailable: main() checks _PARSER_OK and allows every command (fail open)
    _PARSER_OK = False

# Python interpreter names accepted as a prefix: python, python3, python3.N (matched on basename).
PYTHON_RE = re.compile(r"^python(3(\.\d+)?)?$")

# Entrypoints of the merge queue. A segment that runs one of these is not a raw check.
MERGE_QUEUE_ENTRYPOINTS = ("merge-queue",)

# Names of the checks entrypoint, in any path form. Only `checks validate` is wrapped.
CHECKS_ENTRYPOINT_NAMES = ("checks", "checks.py")

# Suffixes that make a positional token a test file.
TEST_FILE_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".rs")

# Flags that take a value in the next token. That value is not a positional test target.
VALUE_TAKING_FLAGS = frozenset({"-k", "-m", "-p", "--cov", "-c", "--maxfail", "--rootdir", "-t"})

# Heavy rules whose file-targeted form is allowed (a named test file or test id runs fast).
EXEMPT_RULES = frozenset({
    "npm test", "npm t", "npm run test",
    "pytest", "uv run pytest", "python -m pytest",
    "bun test",
})
NPM_TEST_RULES = frozenset({"npm test", "npm t", "npm run test"})


# `<<WORD`, `<<-WORD`, `<< 'WORD'` (not the here-string `<<<`).
HEREDOC_RE = re.compile(r"(?<!<)<<(?!<)-?\s*[\\'\"]?[A-Za-z_]")


class Route(NamedTuple):
    dir: str
    label: str
    command: str


def _words(*words: str) -> Callable[[List[str]], Optional[int]]:
    """Matcher for a literal leading word sequence. Returns how many tokens it consumed, or None."""
    expected = list(words)

    def match(tokens: List[str]) -> Optional[int]:
        return len(expected) if tokens[:len(expected)] == expected else None

    return match


def _python_m_pytest(tokens: List[str]) -> Optional[int]:
    """Matcher for `python -m pytest` with python or python3 (optional version)."""
    if len(tokens) >= 3 and PYTHON_RE.match(os.path.basename(tokens[0])) and tokens[1] == "-m" and tokens[2] == "pytest":
        return 3
    return None


# Heavy rules: (name, matcher). A matcher takes the prefix-stripped tokens and returns the number
# of tool-word tokens it consumed, or None when the rule does not apply.
HEAVY: Tuple[Tuple[str, Callable[[List[str]], Optional[int]]], ...] = (
    ("npm test", _words("npm", "test")),
    ("npm t", _words("npm", "t")),
    ("npm ci", _words("npm", "ci")),
    ("npm run check", _words("npm", "run", "check")),
    ("npm run typecheck", _words("npm", "run", "typecheck")),
    ("npm run test", _words("npm", "run", "test")),
    ("npx tsc", _words("npx", "tsc")),
    ("just check", _words("just", "check")),
    ("just test", _words("just", "test")),
    ("pytest", _words("pytest")),
    ("uv run pytest", _words("uv", "run", "pytest")),
    ("python -m pytest", _python_m_pytest),
    ("cargo test", _words("cargo", "test")),
    ("cargo clippy", _words("cargo", "clippy")),
    ("bun test", _words("bun", "test")),
)


def _looks_like_test_target(token: str) -> bool:
    """True for a token that names a test file or test id. A directory (trailing slash) never does.

    Any source-file token counts as a targeted run, on purpose: a named-file run is usually fast.
    This is an accepted bypass; it also lets multi-file runs and non-test files through.
    """
    if token.endswith("/"):
        return False
    return (
        token.endswith(TEST_FILE_SUFFIXES)
        or "::" in token
        or ".test." in token
        or ".spec." in token
    )


def is_test_targeting_files(argv: Sequence[str]) -> bool:
    """True when the arguments after the tool words name a test file or test id.

    `argv` is the tail after the tool words. Flags are skipped, and so is the value of a
    value-taking flag (-k, -m, -p, --cov, -c, --maxfail, --rootdir, -t).
    """
    i = 0
    while i < len(argv):
        token = argv[i]
        if token in VALUE_TAKING_FLAGS:
            i += 2
            continue
        if token.startswith("-"):
            i += 1
            continue
        if _looks_like_test_target(token):
            return True
        i += 1
    return False


def _strip_runner(tokens: List[str]) -> List[str]:
    """Strip transparent prefixes, then a leading python / python3.N / `uv run` (and `uv run python`)."""
    tokens = strip_command_prefix(list(tokens))
    while tokens:
        if PYTHON_RE.match(os.path.basename(tokens[0])):
            tokens = strip_command_prefix(tokens[1:])
        elif len(tokens) >= 2 and tokens[0] == "uv" and tokens[1] == "run":
            tokens = strip_command_prefix(tokens[2:])
        else:
            break
    return tokens


def is_wrapped_segment(tokens: List[str]) -> bool:
    """True when the segment already goes through the queue or is not a raw check.

    Wrapped means: check-queue.py run (any path form, under any python or uv run), a `checks
    validate` pair, or a merge-queue entrypoint.
    """
    tokens = _strip_runner(tokens)
    if not tokens:
        return False
    if os.path.basename(tokens[0]) == "check-queue.py" and len(tokens) >= 2 and tokens[1] == "run":
        return True
    for i in range(len(tokens) - 1):
        if os.path.basename(tokens[i]) in CHECKS_ENTRYPOINT_NAMES and tokens[i + 1] == "validate":
            return True
    return os.path.basename(tokens[0]) in MERGE_QUEUE_ENTRYPOINTS


def _matches_repo_command(tokens: List[str], repo_commands: Sequence[str]) -> bool:
    """True when the tokens equal a repo's resolved check, test, typecheck or install command.

    Each repo command must be a single segment. Anything that does not split or tokenize is skipped.
    """
    for command in repo_commands:
        try:
            segments = split_segments(command)
        except UnparseableCommand:
            continue
        if len(segments) != 1:
            continue
        command_tokens = tokenize_segment(segments[0])
        if command_tokens is None:
            continue
        if strip_command_prefix(command_tokens) == tokens:
            return True
    return False


def is_heavy_segment(tokens: List[str], repo_commands: Sequence[str] = ()) -> bool:
    """True when one simple-command segment is a heavy check that must be routed."""
    tokens = strip_command_prefix(list(tokens))
    if not tokens:
        return False
    if is_wrapped_segment(tokens):
        return False
    for name, matcher in HEAVY:
        consumed = matcher(tokens)
        if consumed is None:
            continue
        if name in EXEMPT_RULES:
            tail = tokens[consumed:]
            if name in NPM_TEST_RULES:
                # npm passes its arguments after `--`; only those count as test targets.
                tail = tail[tail.index("--") + 1:] if "--" in tail else []
            if is_test_targeting_files(tail):
                continue
        return True
    return _matches_repo_command(tokens, repo_commands)


def label_for(directory: str) -> str:
    """Basename of the nearest ancestor (inclusive) that holds a .git entry, else basename(dir).

    Filesystem only: no git call.
    """
    start = Path(directory)
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate.name
    return start.name


def _resolve_cd(current: str, tokens: List[str]) -> Optional[str]:
    """Resolve `cd <literal path>` against the current dir. None when it cannot be resolved statically."""
    if len(tokens) != 2:
        return None
    arg = tokens[1]
    if "$" in arg or "`" in arg:
        return None
    if arg.startswith("~") and not arg.startswith("~/"):
        return None
    if arg.startswith("~/"):
        target = os.path.expanduser(arg)
    elif os.path.isabs(arg):
        target = arg
    else:
        target = os.path.join(current, arg)
    target = os.path.normpath(target)
    return target if os.path.isdir(target) else None


def classify(command: str, cwd: str, repo_commands: Sequence[str] = ()) -> Optional[Route]:
    """Return a Route when the command runs a heavy check, else None (allow).

    Never raises for parse faults. A cd the hook cannot resolve statically makes the whole
    command allowed, so the rerun never names a wrong directory.
    """
    # A heredoc body is not shell syntax the splitter can follow, so allow the command.
    if HEREDOC_RE.search(command):
        return None
    try:
        segments = split_segments(command)
    except UnparseableCommand:
        return None
    current = cwd
    unresolved = False
    for segment in segments:
        tokens = tokenize_segment(segment)
        if tokens is None:
            return None
        if tokens and tokens[0] == "cd":
            target = _resolve_cd(current, tokens)
            if target is None:
                unresolved = True
            else:
                current = target
            continue
        if is_heavy_segment(tokens, repo_commands):
            if unresolved:
                return None
            return Route(current, label_for(current), command)
    return None


def rerun_command(route: Route) -> str:
    """The exact command that runs the original through the queue."""
    return (
        "cd " + shlex.quote(route.dir)
        + " && python3 ~/.claude/scripts/check-queue.py run --label " + shlex.quote(route.label)
        + " -- " + shlex.quote(route.command)
    )


def deny_message(route: Route, limit: int) -> str:
    """Plain-text deny message, prefixed `check-route:` so it is told apart from flow-bash-guard denies.

    `limit` is the value main() already got from check_queue.limit_for(), the same one the decision used.
    """
    lines = [
        "check-route: this command is a heavy check, and this repo runs at most "
        f"{limit} at once, so it must go through the check queue.",
        "Rerun exactly this command, in the background (run_in_background), and wait for it to finish. "
        "The queue wait can outlast the Bash tool timeout, so do not run it in the foreground:",
        "  " + rerun_command(route),
        "To change this repo's limit, set CLAUDE_CHECK_MAX_CONCURRENT (0 disables queuing) "
        "or check.max_concurrent in .claude/flow.yaml.",
        "To turn this hook off, set CLAUDE_CHECK_ROUTE=0.",
    ]
    return "\n".join(lines) + "\n"


CACHE_ENV = "CLAUDE_CHECK_ROUTE_CACHE_DIR"
# Files whose change invalidates the cached repo commands, in the worktree and the main worktree.
REPO_CACHE_FILES = (".claude/repo-cache.json", ".claude/project.yaml", "justfile")
RESOLVE_KEYS = ("check", "test", "typecheck", "install")
# The hook's latency budget per Bash call, chosen as a bound on how long a cache miss may delay one call.
# It is not measured from a benchmark. On a timeout only the static HEAVY table applies, and the
# failure is cached as a negative entry for NEGATIVE_CACHE_TTL_S, so a slow resolver costs at most one
# RESOLVE_DEADLINE_S wait per NEGATIVE_CACHE_TTL_S per repo, not one per Bash call.
RESOLVE_DEADLINE_S = 3
NEGATIVE_CACHE_TTL_S = 60


def _cache_dir() -> Path:
    override = os.environ.get(CACHE_ENV)
    if override:
        return Path(override)
    from scripts.workflow import check_queue

    return check_queue.queue_root() / "route-cache"


def _worktree_root(start: Path) -> Optional[Path]:
    """Nearest ancestor (inclusive) holding a .git entry."""
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _main_worktree_root(worktree: Path) -> Optional[Path]:
    """Root of the main worktree. Reads the .git file's gitdir and its commondir; git only as fallback."""
    git_entry = worktree / ".git"
    if git_entry.is_dir():
        return worktree
    try:
        text = git_entry.read_text().strip()
        if not text.startswith("gitdir:"):
            raise ValueError("not a gitdir file")
        gitdir = (worktree / text[len("gitdir:"):].strip()).resolve()
        common = (gitdir / (gitdir / "commondir").read_text().strip()).resolve()
        return common.parent
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(worktree), capture_output=True, text=True, timeout=3, check=True,
        ).stdout.strip()
        return (worktree / out).resolve().parent
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _mtimes(worktree: Path, main: Optional[Path]) -> dict:
    roots = [worktree]
    if main is not None and main != worktree:
        roots.append(main)
    out = {}
    for root in roots:
        for rel in REPO_CACHE_FILES:
            path = root / rel
            try:
                out[str(path)] = os.stat(path).st_mtime
            except OSError:
                out[str(path)] = None
    return out


def _read_cache(path: Path, worktree: str, mtimes: dict) -> Optional[List[str]]:
    """Cached commands when the entry matches the worktree and mtimes. None on a miss or corrupt file."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("worktree") != worktree or data.get("mtimes") != mtimes:
        return None
    if "failed_at" in data:
        # Negative entry: the resolve timed out or failed. Honoured for NEGATIVE_CACHE_TTL_S, then a miss.
        failed_at = data["failed_at"]
        if isinstance(failed_at, bool) or not isinstance(failed_at, (int, float)):
            return None
        # A future or NaN failed_at gives an age that fails this test, so it is a miss.
        age = time.time() - failed_at
        if not (0 <= age < NEGATIVE_CACHE_TTL_S):
            return None
        return []
    commands = data.get("commands")
    if not isinstance(commands, list) or not all(isinstance(c, str) for c in commands):
        return None
    return commands


def _resolve_commands(worktree: Path, main: Optional[Path]) -> Optional[List[str]]:
    """Resolve the repo's check, test, typecheck and install commands within a deadline. None on timeout or error.

    The worker thread is deliberately abandoned on timeout. It is a daemon thread and dies when the
    hook process exits, which happens right after the hook answers.
    """
    from scripts.workflow import checks

    result = {}

    def run() -> None:
        try:
            found = []
            for key in RESOLVE_KEYS:
                value = checks.resolve_named_command(worktree, main, key)
                if isinstance(value, str) and value.strip():
                    found.append(value)
            result["commands"] = found
        except BaseException:  # noqa: BLE001 - fail open to the static list
            pass

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(RESOLVE_DEADLINE_S)
    if worker.is_alive():
        return None
    return result.get("commands")


def _write_cache(
    path: Path, worktree: str, mtimes: dict, commands: List[str], failed_at: Optional[float] = None,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    entry = {"worktree": worktree, "mtimes": mtimes, "commands": commands}
    if failed_at is not None:
        entry["failed_at"] = failed_at
    try:
        tmp.write_text(json.dumps(entry))
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def repo_commands_for(directory: str) -> List[str]:
    """The repo's resolved check commands, cached per worktree. [] on any failure (static list only)."""
    try:
        worktree = _worktree_root(Path(directory).resolve())
        if worktree is None:
            return []
        main = _main_worktree_root(worktree)
        mtimes = _mtimes(worktree, main)
        cache_file = _cache_dir() / (hashlib.sha1(str(worktree).encode("utf-8")).hexdigest() + ".json")
        cached = _read_cache(cache_file, str(worktree), mtimes)
        if cached is not None:
            return cached
        commands = _resolve_commands(worktree, main)
        if commands is None:
            # Timeout or worker error: negative-cache it so later calls do not re-pay the deadline.
            # A failed write must not change the result: still [] (fail open).
            try:
                _write_cache(cache_file, str(worktree), mtimes, [], failed_at=time.time())
            except Exception:  # noqa: BLE001
                pass
            return []
        # A failed write must not discard a successful resolve.
        try:
            _write_cache(cache_file, str(worktree), mtimes, commands)
        except Exception:  # noqa: BLE001
            pass
        return commands
    except Exception:  # noqa: BLE001 - the hook must fail open
        return []


def main() -> None:
    deny = False
    try:
        if not _PARSER_OK:
            return  # the shell_split import failed: advisory hook, so allow
        if os.environ.get("CLAUDE_CHECK_ROUTE") == "0":
            return
        if os.environ.get("CLAUDE_CHECK_QUEUE_HELD"):
            return
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
            return
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str) or not command:
            return
        cwd = payload.get("cwd")
        if not isinstance(cwd, str):
            cwd = os.getcwd()

        script_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = str(Path(__file__).resolve().parents[1])
        for entry in (script_dir, repo_root):
            if entry not in sys.path:
                sys.path.insert(0, entry)
        import shell_split  # noqa: F401

        # Static pass first: the common path does no repo resolution and imports no queue code.
        route = classify(command, cwd)
        if route is None:
            repo_commands = repo_commands_for(cwd)
            if not repo_commands:
                return
            route = classify(command, cwd, repo_commands)
            if route is None:
                return
        from scripts.workflow import check_queue

        limit = check_queue.limit_for(Path(route.dir))
        if limit is None:
            return
        message = deny_message(route, limit)
        deny = True
        sys.stderr.write(message)
    except BaseException:  # noqa: BLE001 - fail open on every other path
        pass
    if deny:
        sys.exit(2)


if __name__ == "__main__":
    main()
    sys.exit(0)
