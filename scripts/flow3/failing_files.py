"""
Name the test files a red full check failed, and say whether each one also fails on main (base).

`name_files` reads the whole check log and returns the failing test files with the failing test names found in each.
`compare` runs those files alone on the branch, then on main in a throwaway detached worktree, and says which
failures are main's and which are the ticket's own. A run on main is never recorded as a pass or a red for the branch.

heal and the other flow modules are imported inside functions only, to avoid an import cycle.
"""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from scripts.flow3 import gitops
from scripts.flow3.context import Ctx

# A token that may be a repo-relative path, as it appears inside a failing-test name.
_TOKEN = re.compile(r"[A-Za-z0-9_@./+-]+")
_SUMMARY_MARKER = "AGGREGATE SUMMARY"
_TAIL_CHARS = 20000
_BASE_MODE = "repair-base"
_BRANCH_MODE = "repair-files"
_TRUNCATED_REASON = "the check log was cut short, so the failing test files may not all be named"
_NO_FILE_REASON = "no failing test file could be named in the check log"


@dataclass(frozen=True)
class Named:
    files: List[str]
    names: Dict[str, List[str]] = field(default_factory=dict)
    reason: str = ""  # non-empty when nothing could be named, or when the log was cut short


@dataclass(frozen=True)
class Comparison:
    verdict: str  # 'base' | 'branch' | 'mixed' | 'not_reproduced' | 'unknown'
    base_files: List[str]
    branch_files: List[str]
    base_names: Dict[str, List[str]]
    branch_only_names: Dict[str, List[str]]
    reason: str
    base_output: str


def _unknown(reason: str) -> Comparison:
    return Comparison("unknown", [], [], {}, {}, reason, "")


def _failed_names(text: str) -> List[str]:
    """Every failing-test name in the log, with no cap. Mirrors heal's patterns and its roll-up rule."""
    from scripts.flow3 import heal

    head, marker, tail = text.rpartition(_SUMMARY_MARKER)
    if marker and "Suites failed:" in tail:
        text = tail
    names: List[str] = []
    for line in text.splitlines():
        for pattern in heal._FAILED_TEST_LINES:
            match = pattern.match(line)
            if match:
                name = heal._TIMING.sub("", match.group(1))[:200]
                if name not in names:
                    names.append(name)
                break
    return names


def _tokens(name: str) -> List[str]:
    out: List[str] = []
    for token in _TOKEN.findall(name):
        if token.startswith("./"):
            token = token[2:]
        out.append(token)
    return out


def _usable(path: str, worktree: Path) -> bool:
    """A repo-relative, tracked, non-symlink test file that has no `..` part and does not start with `-`."""
    from scripts.flow3 import paths

    if not path or path.startswith("-") or os.path.isabs(path):
        return False
    if ".." in PurePosixPath(path).parts:
        return False
    if not paths.is_test_path(path):
        return False
    if (worktree / path).is_symlink():
        return False
    try:
        listed = gitops.git(["ls-files", "--", path], worktree)
    except gitops.GitError:
        return False
    return path in listed.splitlines()


def name_files(output: str, truncated: bool, worktree: Path, cfg: Any) -> Named:
    """
    The failing test files named in a red check's whole log, each with the failing test names found for it.
    `cfg` is accepted for the caller's interface; naming reads no setting. A path is kept only when `_usable`
    accepts it. `reason` is set when nothing could be named or when the log was cut short.
    """
    failing = _failed_names(output)
    files: List[str] = []
    rejected: set = set()
    for name in failing:
        for token in _tokens(name):
            if token in files or token in rejected:
                continue
            if _usable(token, worktree):
                files.append(token)
            else:
                rejected.add(token)
    names: Dict[str, List[str]] = {}
    for f in files:
        names[f] = [n for n in failing if f in _tokens(n)]
    if truncated:
        reason = _TRUNCATED_REASON
    elif not files:
        reason = _NO_FILE_REASON
    else:
        reason = ""
    return Named(files=files, names=names, reason=reason)


def test_key(name: str) -> str:
    """A test's identity: the name before any ' - message', so a changed failure message is the same test."""
    return name.split(" - ", 1)[0].strip()


def _truncated(run: Any) -> bool:
    from scripts.flow3 import heal

    try:
        return os.path.getsize(run.output_path) > heal._OUTPUT_READ_CAP
    except OSError:
        return False


def _text(run: Any) -> str:
    from scripts.flow3 import heal

    return heal._read_output(run)


def _files_on_base(repo_root: Path, base_sha: str, files: List[str]) -> List[str]:
    listed = gitops.git(["ls-tree", "-r", "-z", "--name-only", base_sha, "--"] + files, repo_root)
    present = set(p for p in listed.split("\0") if p)
    return [f for f in files if f in present]


def _run_base(ctx: Ctx, base_sha: str, template: str, files: List[str]) -> Tuple[str, Optional[Named], str]:
    """
    Run `files` on main in a throwaway detached worktree, with the repo's install first. Returns (reason, named,
    text): a non-empty reason means the comparison cannot be made; named is None when main passed the files.
    Nothing is recorded: this is not a pass or a red for the branch.
    """
    from scripts.flow3 import checks, repoconfig, scratch

    cfg = ctx.cfg
    with scratch.scratch_dir("flow3-repair-base-", ctx.repo_root, err=None) as tmp:
        wt = tmp / "base"
        gitops.git(["worktree", "add", "--detach", str(wt), base_sha], ctx.repo_root)
        agents = scratch.agents_dir(tmp)
        if cfg.install:
            inst = checks.run(cfg.install, wt, "install", cfg.check_timeout_secs, tmp / "base-install.log",
                              agents_dir=agents)
            if not inst.ok:
                return ("the install failed on main (exit %d), so the failing files could not be run there"
                        % inst.exit_code, None, "")
        try:
            command = repoconfig.fill_tests_command(template, wt, files)
        except repoconfig.ConfigError as exc:
            return ("the check.tests command could not be filled for main: %s" % exc, None, "")
        seen: List[Tuple[Named, str]] = []
        for log in ("base-repair.log", "base-repair-2.log"):  # a red on main is confirmed by a second run
            run = checks.run(command, wt, _BASE_MODE, cfg.check_timeout_secs, tmp / log, agents_dir=agents)
            if run.ok:
                return ("", None, "")
            if run.timed_out:
                return ("the failing files timed out on main", None, "")
            if run.exit_code == 127:
                return ("a tool needed to run the failing files is missing on main", None, "")
            text = _text(run)
            named = name_files(text, _truncated(run), wt, cfg)
            if named.reason or not named.files:
                return ("main's red names no failing file: %s" % (named.reason or _NO_FILE_REASON), None, text)
            seen.append((named, text))
        (first, _), (second, text) = seen
        return ("", _both_runs(first, second), text)


def _both_runs(first: Named, second: Named) -> Named:
    """
    What failed in both runs on main: a test by its key, and a file when its names match or when a run named no test
    in it.
    """
    files: List[str] = []
    names: Dict[str, List[str]] = {}
    for f in second.files:
        if f not in first.files:
            continue
        one, two = first.names.get(f) or [], second.names.get(f) or []
        keys = set(test_key(n) for n in one)
        common = [n for n in two if test_key(n) in keys]
        if one and two and not common:
            continue
        files.append(f)
        names[f] = common if one and two else []
    return Named(files=files, names=names)


def compare(ctx: Ctx, files: List[str], base_sha: str) -> Comparison:
    """
    Run the failing `files` alone on the branch; when they fail, run the ones that exist on `base_sha` on main and
    sort each failing test name into main's or the ticket's own. A test is main's only when it fails there twice.
    Returns a Comparison. A failed run gives 'unknown' (the caller treats the failure as the ticket's own).

    Raises:
        FlowStop: `environment`, when the branch run hits an environment failure or main cannot be checked out.
    """
    from scripts.flow3 import heal, repoconfig
    from scripts.flow3.types import FlowStop

    cfg = ctx.cfg
    if not files:
        return _unknown("no failing test file was given to compare")
    found = [repoconfig.tests_command_for(cfg, f) for f in files]
    templates = set(t for t in found if t is not None)
    if None in found:
        return _unknown("the repo has no check.tests setting for these files")
    if len(templates) > 1:
        return _unknown("the failing files need different check.tests commands")
    template = templates.pop()
    wt = ctx.worktree
    try:
        command = repoconfig.fill_tests_command(template, wt, files)
    except repoconfig.ConfigError as exc:
        return _unknown("the check.tests command could not be filled: %s" % exc)

    # 1. The files on the branch, alone. A pass means the full check's red was not reproduced.
    try:
        run = heal.run_once(ctx, _BRANCH_MODE, command)
    except FlowStop as exc:
        if exc.cls == "environment":
            raise
        return _unknown("the failing files could not be run on the branch: %s" % exc)
    if run.ok:
        return Comparison("not_reproduced", [], [], {}, {},
                          "the failing files pass when run alone on the branch", "")
    if run.timed_out:
        return _unknown("the failing files timed out on the branch")
    if run.exit_code == 127:
        return _unknown("a tool needed to run the failing files is missing on the branch")
    branch_named = name_files(_text(run), _truncated(run), wt, cfg)
    if branch_named.reason:
        return _unknown(branch_named.reason)
    branch_files = [f for f in branch_named.files if f in files]
    if not branch_files:
        return _unknown("the branch's red names no file of the failing set")
    branch_names = {f: branch_named.names.get(f, []) for f in branch_files}

    # 2. The same files on main, where they exist there. A file that does not exist on main is branch-only.
    base_files: List[str] = []
    base_names: Dict[str, List[str]] = {}
    base_output = ""
    try:
        on_base = _files_on_base(ctx.repo_root, base_sha, branch_files)
        reason, named, text = _run_base(ctx, base_sha, template, on_base) if on_base else ("", None, "")
    except (gitops.GitError, OSError) as exc:
        raise FlowStop("environment", "could not run the failing files on main", evidence=str(exc)[:300],
                       resumable=True)
    if on_base:
        base_output = text[-_TAIL_CHARS:]
        if reason:
            return _unknown(reason)
        if named is not None:
            base_files = [f for f in named.files if f in branch_files]
            base_names = {f: named.names.get(f, []) for f in base_files}

    # 3. Names. A name that fails only on the branch is the ticket's own. Without names on both sides, the file result stands.
    branch_only: Dict[str, List[str]] = {}
    for f in branch_files:
        own_names = branch_names.get(f, [])
        if f not in base_files:
            if own_names:
                branch_only[f] = list(own_names)
            continue
        main_names = base_names.get(f, [])
        if own_names and main_names:
            main_keys = set(test_key(n) for n in main_names)
            extra = [n for n in own_names if test_key(n) not in main_keys]
            if extra:
                branch_only[f] = extra

    own = [f for f in branch_files if f not in base_files or f in branch_only]
    main_own = [f for f in base_files if f not in own]
    if not base_files:
        verdict = "branch"
        reason = "none of the failing files fail on main at %s" % base_sha[:12]
    elif not own:
        verdict = "base"
        reason = "every failing file also fails on main at %s" % base_sha[:12]
    else:
        verdict = "mixed"
        reason = ("%s also fail on main at %s; %s are the ticket's own"
                  % (", ".join(main_own) or "some files", base_sha[:12], ", ".join(own)))
    return Comparison(verdict, base_files, branch_files, base_names, branch_only, reason, base_output)
