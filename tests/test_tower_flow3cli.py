#!/usr/bin/env python3
"""Tower T06: the flow3 gateway, the only place a flow3 command is run.

No real flow3 process is ever started: every test injects a fake runner or uses dry_run.

Assumed interface (the implementer must conform; this file is fixed):

Module: scripts/tower/flow3cli.py

  class Gateway(dry_run: bool = True, runner=None, timeout: float = 120.0)
      Keyword use is guaranteed (Gateway(dry_run=False, runner=fake, timeout=7)). dry_run defaults
      to True. runner=None means default_runner (real subprocess). Attributes `dry_run`,
      `timeout` and `runner` may exist but are not tested.

  Every method returns a result dict with at least these keys:
      argv     list[str]   the full argv, starting with ["python3", "-m", "scripts.flow3"]
      exit     int | None  runner's exit code; None in dry-run (nothing ran)
      stdout   str         runner's stdout ("" in dry-run)
      stderr   str         runner's stderr ("" in dry-run)
      dry_run  bool        True when nothing was run because of dry_run, else False
  The result may carry extra keys (e.g. "stdin"). argv is always a list of str, never a shell string.

  Injected runner signature, called POSITIONALLY exactly once per real command:
      runner(argv: list[str], stdin_bytes: bytes | None, env: dict[str, str], timeout: float,
             cwd: str | None) -> tuple[int, str, str]          # (exit, stdout, stderr)
  `env` is the full child environment (os.environ copy plus overrides). `timeout` is the
  gateway's timeout, passed on every call, except reply and answer_option, which get the longer
  `answer_timeout` (default 900 s: flow3 may make a synchronous model call first). A timeout
  becomes exit 124 with "timed_out": True. In dry_run the runner is never called.
  If the runner raises subprocess.TimeoutExpired the gateway returns a result (not an
  exception) with exit == 124 and dry_run False. Other runner exceptions propagate.

  default_runner(argv, stdin_bytes, env, timeout, cwd) -> (exit, stdout, stderr)
      The real subprocess runner (no shell, stdin passed as bytes, output decoded as utf-8).
      Tested here only with a harmless python -c child, never with flow3.

  Methods (argv shapes follow the real CLI in scripts/flow3/cli.py):

  run_detached(repo_root, issue, title, priority, repo=None)
      argv = [python3, -m, scripts.flow3, "run", str(issue), "--repo", repo, "--repo-root",
              str(repo_root), "--title=" + title, "--detach"]
      repo defaults to the final path component of repo_root. Env gets FLOW3_PRIORITY=str(priority).
      stdin_bytes is None (or b""); cwd is the repo root (str) or None. `title` is a single argv
      element in the --title=<title> form, never split or shell-quoted (a title starting with '-'
      is never read as an option).
  resume / reply / answer_option / merge take an optional keyword priority; when given, the child
  env gets FLOW3_PRIORITY=str(priority) (the ticket's priority reaches the running flow).

  resume(repo, issue)
      The real `resume` takes positional targets and has no --repo flag:
      argv = [python3, -m, scripts.flow3, "resume", repo, str(issue), "--detach"]
      (repo is carried as the positional immediately before the issue number.)

  reply(repo, issue, text)
      argv = [python3, -m, scripts.flow3, "reply", "--repo", repo]
      stdin_bytes = ("#%d:\\n" % issue).encode() + text.encode("utf-8")  (header line, then the
      text verbatim). text is never in argv. The block therefore round-trips through flow3's own
      split_reply to (issue, text with outer newlines stripped).

  answer_option(repo, issue, card, option)
      argv = [python3, -m, scripts.flow3, "answer", str(issue), "--repo", repo]
      stdin_bytes = ("%s: %s\\n" % (card, option)).encode()  (flow3's fast-path line "card: option").

  merge(repo, issue, action, notes)
      argv = [python3, -m, scripts.flow3, "merge", str(issue), "--repo", repo, <decision>]
      action "merge"      -> decision "--merge"             (notes ignored)
      action "send_back"  -> "--send-back=<notes>"          (one element; empty notes raise ValueError)
      action "update"     -> decision "--update"           (notes ignored)
      action "stop"       -> "--stop=<notes>", or plain "--stop" when notes is empty
      any other action raises ValueError and runs nothing.
      Nothing is written to stdin.

  Every argv carries the repo (as "--repo <repo>", or for resume as the positional before the issue).
  None of the methods adds --wait (flow3 would then drive the flow inside the gateway call).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-flow3cli-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import flow3cli  # noqa: E402

H = Harness("Tower T06: flow3 gateway")

PREFIX = ["python3", "-m", "scripts.flow3"]
NASTY = 'He said "no" \\ then $HOME and `uname` and $(rm -rf x)\nline two\n\ttabbed \\n literal\n\nend\u00e9 \u2603'


class Fake:
    """A recording runner; never starts a process."""

    def __init__(self, result: Tuple[int, str, str] = (0, "out", "err")) -> None:
        self.calls: List[Tuple[Any, ...]] = []
        self.result = result

    def __call__(self, argv: Any, stdin_bytes: Any, env: Any, timeout: Any, cwd: Any) -> Tuple[int, str, str]:
        self.calls.append((argv, stdin_bytes, env, timeout, cwd))
        return self.result


def live(timeout: float = 120.0, result: Tuple[int, str, str] = (0, "out", "err")) -> Tuple[Any, Fake]:
    fake = Fake(result)
    return flow3cli.Gateway(dry_run=False, runner=fake, timeout=timeout), fake


def check(name: str, fn: Any) -> None:
    try:
        ok = fn()
        H.test_result(name, ok is not False)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def all_calls() -> List[Tuple[str, Any]]:
    """One real-mode call of every method, as (name, fn(gateway))."""
    return [
        ("run_detached", lambda g: g.run_detached(str(TMP / "alpha"), 12, "A title", 3)),
        ("resume", lambda g: g.resume("alpha", 12)),
        ("reply", lambda g: g.reply("alpha", 12, "text")),
        ("answer_option", lambda g: g.answer_option("alpha", 12, "q1", "opt-a")),
        ("merge", lambda g: g.merge("alpha", 12, "merge", "")),
    ]


def repo_flag(argv: List[str]) -> Optional[str]:
    return argv[argv.index("--repo") + 1] if "--repo" in argv else None


# -- acceptance: reply text reaches stdin byte for byte ------------------------------------

def t_reply_stdin_byte_for_byte() -> bool:
    g, fake = live()
    g.reply("alpha", 7, NASTY)
    assert len(fake.calls) == 1
    stdin = fake.calls[0][1]
    assert isinstance(stdin, bytes)
    assert stdin == ("#7:\n" + NASTY).encode("utf-8"), repr(stdin)
    return True


def t_reply_text_not_in_argv() -> bool:
    g, fake = live()
    res = g.reply("alpha", 7, NASTY)
    for argv in (fake.calls[0][0], res["argv"]):
        assert not any(NASTY in a or "$HOME" in a or "rm -rf" in a for a in argv), argv
    return True


def t_reply_each_nasty_piece_exact() -> bool:
    for piece in ['"', "\\", "$", "$(x)", "`x`", "a\nb", "\\n", "'", "a  b ", "\t"]:
        g, fake = live()
        g.reply("alpha", 7, piece)
        assert fake.calls[0][1] == ("#7:\n" + piece).encode(), (piece, fake.calls[0][1])
    return True


def t_reply_roundtrips_through_flow3_split_reply() -> bool:
    from scripts.flow3 import cli as flow3_cli
    g, fake = live()
    text = 'quote " backslash \\ dollar $x\nsecond line'
    g.reply("alpha", 7, text)
    blocks = flow3_cli.split_reply(fake.calls[0][1].decode("utf-8"))
    assert blocks == [(7, text)], blocks
    return True


def t_reply_argv_shape() -> bool:
    g, fake = live()
    res = g.reply("alpha", 7, "hello")
    assert res["argv"][:4] == PREFIX + ["reply"], res["argv"]
    assert repo_flag(res["argv"]) == "alpha"
    assert "--wait" not in res["argv"]
    return True


def t_answer_option_stdin_is_fast_path_line() -> bool:
    g, fake = live()
    res = g.answer_option("alpha", 12, "q-7", "opt-b")
    assert fake.calls[0][1] == b"q-7: opt-b\n", fake.calls[0][1]
    assert res["argv"][:5] == PREFIX + ["answer", "12"], res["argv"]
    assert repo_flag(res["argv"]) == "alpha"
    assert "q-7" not in res["argv"] and "opt-b" not in res["argv"]
    return True


# -- acceptance: dry_run runs nothing -------------------------------------------------------

def t_dry_run_default_is_true_and_runs_nothing() -> bool:
    fake = Fake()
    g = flow3cli.Gateway(runner=fake)  # dry_run not passed: must default to True
    for _name, fn in all_calls():
        res = fn(g)
        assert res["dry_run"] is True
    assert fake.calls == [], fake.calls
    return True


def t_dry_run_explicit_runs_nothing_and_returns_argv() -> bool:
    fake = Fake()
    g = flow3cli.Gateway(dry_run=True, runner=fake)
    for name, fn in all_calls():
        res = fn(g)
        assert res["argv"][:3] == PREFIX, (name, res["argv"])
        assert res["exit"] is None, (name, res["exit"])
        assert res["stdout"] == "" and res["stderr"] == ""
    assert fake.calls == []
    return True


def t_dry_run_does_not_spawn_a_process() -> bool:
    # No runner injected: dry_run must not reach the default runner or subprocess at all.
    from unittest import mock
    g = flow3cli.Gateway(dry_run=True)
    with mock.patch.object(subprocess, "run", side_effect=AssertionError("ran")), \
            mock.patch.object(subprocess, "Popen", side_effect=AssertionError("spawned")):
        for _name, fn in all_calls():
            fn(g)
    return True


def t_dry_run_argv_matches_real_run_argv() -> bool:
    dry = flow3cli.Gateway(dry_run=True)
    live_g, _fake = live()
    for name, fn in all_calls():
        assert fn(dry)["argv"] == fn(live_g)["argv"], name
    return True


def t_real_run_calls_runner_once_and_returns_its_result() -> bool:
    g, fake = live(result=(3, "so", "se"))
    res = g.resume("alpha", 12)
    assert len(fake.calls) == 1
    assert (res["exit"], res["stdout"], res["stderr"], res["dry_run"]) == (3, "so", "se", False)
    assert res["argv"] == fake.calls[0][0]
    return True


# -- acceptance: every argv carries --repo --------------------------------------------------

def t_every_argv_carries_the_repo() -> bool:
    for repo in ("alpha", "beta"):
        g, _fake = live()
        for name, fn in [
            ("run_detached", lambda g, r=repo: g.run_detached(str(TMP / r), 12, "T", 1, repo=r)),
            ("reply", lambda g, r=repo: g.reply(r, 12, "x")),
            ("answer_option", lambda g, r=repo: g.answer_option(r, 12, "q", "o")),
            ("merge", lambda g, r=repo: g.merge(r, 12, "merge", "")),
        ]:
            argv = fn(g)["argv"]
            assert repo_flag(argv) == repo, (name, argv)
    return True


def t_resume_carries_repo_before_issue() -> bool:
    g, _fake = live()
    argv = g.resume("beta", 31)["argv"]
    assert argv == PREFIX + ["resume", "beta", "31", "--detach"], argv
    return True


def t_one_repos_command_never_names_another() -> bool:
    g, _fake = live()
    for _name, fn in [
        ("reply", lambda: g.reply("alpha", 5, "x")),
        ("answer", lambda: g.answer_option("alpha", 5, "q", "o")),
        ("merge", lambda: g.merge("alpha", 5, "stop", "")),
        ("resume", lambda: g.resume("alpha", 5)),
    ]:
        argv = fn()["argv"]
        assert "beta" not in argv and "alpha" in argv, argv
    return True


# -- scope: run_detached --------------------------------------------------------------------

def t_run_detached_argv_and_priority_env() -> bool:
    g, fake = live()
    root = str(TMP / "alpha")
    res = g.run_detached(root, 12, "Fix the thing", 4)
    argv, _stdin, env, _timeout, _cwd = fake.calls[0]
    assert argv == PREFIX + ["run", "12", "--repo", "alpha", "--repo-root", root,
                             "--title=Fix the thing", "--detach"], argv
    assert env["FLOW3_PRIORITY"] == "4", env.get("FLOW3_PRIORITY")
    assert res["argv"] == argv
    return True


def t_run_detached_priority_varies() -> bool:
    for pr in (1, 2, 9):
        g, fake = live()
        g.run_detached(str(TMP / "alpha"), 1, "t", pr)
        assert fake.calls[0][2]["FLOW3_PRIORITY"] == str(pr)
    return True


def t_run_detached_repo_override() -> bool:
    g, fake = live()
    g.run_detached(str(TMP / "alpha" / "worktrees" / "main"), 1, "t", 1, repo="alpha")
    assert repo_flag(fake.calls[0][0]) == "alpha"
    return True


def t_run_detached_title_is_one_argv_element() -> bool:
    title = 'Quote " and $HOME; rm -rf / `x` and spaces'
    g, fake = live()
    g.run_detached(str(TMP / "alpha"), 1, title, 1)
    argv = fake.calls[0][0]
    assert "--title=" + title in argv
    g.run_detached(str(TMP / "alpha"), 1, "--merge", 1)
    assert "--title=--merge" in fake.calls[1][0], fake.calls[1][0]
    return True


def t_env_is_inherited_plus_priority() -> bool:
    os.environ["TOWER_T06_MARKER"] = "present"
    try:
        g, fake = live()
        g.run_detached(str(TMP / "alpha"), 1, "t", 2)
        env = fake.calls[0][2]
        assert env.get("TOWER_T06_MARKER") == "present"
        assert all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    finally:
        del os.environ["TOWER_T06_MARKER"]
    return True


def t_priority_does_not_leak_into_parent_environment() -> bool:
    os.environ.pop("FLOW3_PRIORITY", None)
    g, _fake = live()
    g.run_detached(str(TMP / "alpha"), 1, "t", 5)
    assert "FLOW3_PRIORITY" not in os.environ
    return True


# -- scope: merge ---------------------------------------------------------------------------

def t_merge_action_merge() -> bool:
    g, fake = live()
    argv = g.merge("alpha", 12, "merge", "ignored notes")["argv"]
    assert argv == PREFIX + ["merge", "12", "--repo", "alpha", "--merge"], argv
    return True


def t_merge_action_finish() -> bool:
    g, _fake = live()
    a = g.merge("alpha", 12, "finish_sonnet", "")["argv"]
    b = g.merge("alpha", 12, "finish_hand", "")["argv"]
    assert a == PREFIX + ["merge", "12", "--repo", "alpha", "--finish=sonnet"], a
    assert b == PREFIX + ["merge", "12", "--repo", "alpha", "--finish=hand"], b
    return True


def t_merge_action_update() -> bool:
    g, _fake = live()
    argv = g.merge("alpha", 12, "update", "")["argv"]
    assert argv == PREFIX + ["merge", "12", "--repo", "alpha", "--update"], argv
    return True


def t_merge_action_send_back_carries_notes_verbatim() -> bool:
    notes = 'Please "fix" $x\nand more'
    g, _fake = live()
    argv = g.merge("alpha", 12, "send_back", notes)["argv"]
    assert argv == PREFIX + ["merge", "12", "--repo", "alpha", "--send-back=" + notes], argv
    dash = g.merge("alpha", 12, "send_back", "--merge")["argv"]
    assert dash[-1] == "--send-back=--merge", dash
    for empty in ("", "   "):
        try:
            g.merge("alpha", 12, "send_back", empty)
        except ValueError:
            continue
        raise AssertionError("empty send_back notes accepted")
    return True


def t_merge_action_stop_with_and_without_notes() -> bool:
    g, _fake = live()
    with_notes = g.merge("alpha", 12, "stop", "too risky")["argv"]
    assert with_notes == PREFIX + ["merge", "12", "--repo", "alpha", "--stop=too risky"], with_notes
    dash = g.merge("alpha", 12, "stop", "-x")["argv"]
    assert dash[-1] == "--stop=-x", dash
    bare = g.merge("alpha", 12, "stop", "")["argv"]
    assert bare == PREFIX + ["merge", "12", "--repo", "alpha", "--stop"], bare
    return True


def t_merge_unknown_action_raises_and_runs_nothing() -> bool:
    g, fake = live()
    for bad in ("", "approve", "MERGE", "--merge"):
        try:
            g.merge("alpha", 12, bad, "")
        except ValueError:
            continue
        raise AssertionError("no ValueError for action %r" % bad)
    assert fake.calls == []
    return True


def t_merge_and_others_send_no_stdin() -> bool:
    g, fake = live()
    g.merge("alpha", 12, "merge", "")
    g.resume("alpha", 12)
    g.run_detached(str(TMP / "alpha"), 12, "t", 1)
    for call in fake.calls:
        assert not call[1], call[1]
    return True


# -- scope: argv hygiene, timeout, errors ---------------------------------------------------

def t_argv_is_a_list_of_str_starting_with_module_prefix() -> bool:
    for dry in (True, False):
        g = flow3cli.Gateway(dry_run=dry, runner=Fake())
        for name, fn in all_calls():
            argv = fn(g)["argv"]
            assert isinstance(argv, list) and all(isinstance(a, str) for a in argv), (name, argv)
            assert argv[:3] == PREFIX, (name, argv)
    return True


def t_runner_gets_list_argv_not_string() -> bool:
    g, fake = live()
    for _name, fn in all_calls():
        fn(g)
    assert all(isinstance(c[0], list) for c in fake.calls)
    return True


def t_timeout_is_passed_to_runner() -> bool:
    g, fake = live(timeout=7.5)
    for _name, fn in all_calls():
        fn(g)
    assert [c[3] for c in fake.calls] == [7.5, 7.5, 900.0, 900.0, 7.5], [c[3] for c in fake.calls]
    g2 = flow3cli.Gateway(dry_run=False, runner=fake, timeout=7.5, answer_timeout=33.0)
    g2.reply("alpha", 1, "x")
    assert fake.calls[-1][3] == 33.0
    return True


def t_priority_reaches_every_driving_call() -> bool:
    g, fake = live()
    g.resume("alpha", 12, priority="urgent")
    g.reply("alpha", 12, "text", priority="high")
    g.answer_option("alpha", 12, "q1", "a", priority="low")
    g.merge("alpha", 12, "merge", "", priority="normal")
    assert [c[2].get("FLOW3_PRIORITY") for c in fake.calls] == ["urgent", "high", "low", "normal"], fake.calls
    os.environ.pop("FLOW3_PRIORITY", None)
    g.resume("alpha", 12)
    assert "FLOW3_PRIORITY" not in fake.calls[-1][2]
    return True


def t_runner_timeout_becomes_exit_124() -> bool:
    def boom(argv: Any, stdin_bytes: Any, env: Any, timeout: Any, cwd: Any) -> Tuple[int, str, str]:
        raise subprocess.TimeoutExpired(argv, timeout)

    g = flow3cli.Gateway(dry_run=False, runner=boom, timeout=1)
    res = g.resume("alpha", 3)
    assert res["exit"] == 124 and res["dry_run"] is False and res["timed_out"] is True, res
    assert res["argv"][:3] == PREFIX
    return True


def t_nonzero_exit_is_returned_not_raised() -> bool:
    g, _fake = live(result=(2, "", "boom"))
    res = g.merge("alpha", 3, "merge", "")
    assert res["exit"] == 2 and res["stderr"] == "boom"
    return True


def t_default_runner_passes_stdin_bytes_exactly() -> bool:
    code = "import sys; sys.stdout.write(sys.stdin.buffer.read().decode('utf-8'))"
    payload = NASTY.encode("utf-8")
    exit_code, out, err = flow3cli.default_runner(
        [sys.executable, "-c", code], payload, dict(os.environ), 20, None)
    assert exit_code == 0, err
    assert out == NASTY, repr(out)
    return True


def t_default_runner_reports_exit_and_stderr() -> bool:
    code = "import sys; sys.stderr.write('bad'); sys.exit(5)"
    exit_code, out, err = flow3cli.default_runner(
        [sys.executable, "-c", code], None, dict(os.environ), 20, None)
    assert (exit_code, out, err) == (5, "", "bad"), (exit_code, out, err)
    return True


def t_default_runner_uses_no_shell() -> bool:
    marker = TMP / "should-not-exist"
    exit_code, out, _err = flow3cli.default_runner(
        [sys.executable, "-c", "import sys; print(sys.argv[1])", "a; touch %s" % marker],
        None, dict(os.environ), 20, None)
    assert exit_code == 0 and not marker.exists()
    assert out.strip() == "a; touch %s" % marker
    return True


TESTS = [
    ("Reply text with quotes, backslashes, $ and newlines reaches stdin byte for byte", t_reply_stdin_byte_for_byte),
    ("Reply text never appears in argv", t_reply_text_not_in_argv),
    ("Each awkward character in a reply reaches stdin exactly", t_reply_each_nasty_piece_exact),
    ("A reply block round-trips through flow3's own split_reply", t_reply_roundtrips_through_flow3_split_reply),
    ("reply argv is `reply --repo <repo>` with no --wait", t_reply_argv_shape),
    ("answer_option writes the fast-path line `card: option` on stdin", t_answer_option_stdin_is_fast_path_line),
    ("dry_run defaults to true and runs nothing", t_dry_run_default_is_true_and_runs_nothing),
    ("dry_run=True returns the argv, exit None, and never calls the runner", t_dry_run_explicit_runs_nothing_and_returns_argv),
    ("dry_run never reaches subprocess even with the default runner", t_dry_run_does_not_spawn_a_process),
    ("The dry-run argv equals the argv a real run would use", t_dry_run_argv_matches_real_run_argv),
    ("A real run calls the runner once and returns its exit, stdout, stderr", t_real_run_calls_runner_once_and_returns_its_result),
    ("Every argv carries --repo <repo> for that repo", t_every_argv_carries_the_repo),
    ("resume carries the repo as the positional before the issue", t_resume_carries_repo_before_issue),
    ("One repo's command never names another repo", t_one_repos_command_never_names_another),
    ("run_detached builds the run argv and sets FLOW3_PRIORITY in the child env", t_run_detached_argv_and_priority_env),
    ("FLOW3_PRIORITY follows the priority argument", t_run_detached_priority_varies),
    ("run_detached honours an explicit repo name", t_run_detached_repo_override),
    ("run_detached passes the title as one argv element", t_run_detached_title_is_one_argv_element),
    ("The child env inherits the parent env", t_env_is_inherited_plus_priority),
    ("FLOW3_PRIORITY is not leaked into the parent environment", t_priority_does_not_leak_into_parent_environment),
    ("merge action merge maps to --merge", t_merge_action_merge),
    ("merge action update runs --update", t_merge_action_update),
    ("merge actions finish_sonnet and finish_hand run --finish", t_merge_action_finish),
    ("merge action send_back passes the notes as one argv element", t_merge_action_send_back_carries_notes_verbatim),
    ("merge action stop adds notes only when non-empty", t_merge_action_stop_with_and_without_notes),
    ("merge with an unknown action raises ValueError and runs nothing", t_merge_unknown_action_raises_and_runs_nothing),
    ("run_detached, resume and merge send no stdin", t_merge_and_others_send_no_stdin),
    ("Every argv is a list of str starting with python3 -m scripts.flow3", t_argv_is_a_list_of_str_starting_with_module_prefix),
    ("The runner receives a list argv, never a shell string", t_runner_gets_list_argv_not_string),
    ("The timeout is passed to the runner on every call", t_timeout_is_passed_to_runner),
    ("A runner timeout becomes an exit 124 result", t_runner_timeout_becomes_exit_124),
    ("Every driving call passes the given priority as FLOW3_PRIORITY", t_priority_reaches_every_driving_call),
    ("A non-zero exit is returned, not raised", t_nonzero_exit_is_returned_not_raised),
    ("default_runner passes stdin bytes exactly", t_default_runner_passes_stdin_bytes_exactly),
    ("default_runner reports exit code and stderr", t_default_runner_reports_exit_and_stderr),
    ("default_runner uses no shell", t_default_runner_uses_no_shell),
]

for _name, _fn in TESTS:
    check(_name, _fn)

# -- #716: release_resume gateway call (spec-blind round 2) ------------------------------------------
_rr716 = flow3cli.Gateway(dry_run=True).release_resume("r", 7)
H.test_result("716-33 release_resume runs resume with --release --detach and never --path",
              _rr716.get("argv") == ["python3", "-m", "scripts.flow3", "resume", "r", "7", "--release", "--detach"]
              and not any("--path" in str(a) for a in _rr716.get("argv", [])), repr(_rr716))

# -- commit_release_resume: Tower's dirty-tree button at implement stage ------------------------------
def t_commit_release_resume_argv() -> bool:
    g = flow3cli.Gateway(dry_run=True)
    res = g.commit_release_resume("alpha", 12)
    return res["argv"] == ["python3", "-m", "scripts.flow3", "resume", "alpha", "12", "--commit", "--release", "--detach"]

def t_commit_release_resume_priority() -> bool:
    g, fake = live()
    g.commit_release_resume("alpha", 12, priority="2")
    assert len(fake.calls) == 1
    return "FLOW3_PRIORITY" in fake.calls[0][2] and fake.calls[0][2]["FLOW3_PRIORITY"] == "2"

def t_commit_release_resume_no_stdin() -> bool:
    g, fake = live()
    g.commit_release_resume("alpha", 12)
    assert len(fake.calls) == 1
    stdin = fake.calls[0][1]
    return stdin is None or stdin == b""

COMMIT_RELEASE_TESTS = [
    ("commit_release_resume builds resume --commit --release --detach", t_commit_release_resume_argv),
    ("commit_release_resume passes priority as FLOW3_PRIORITY", t_commit_release_resume_priority),
    ("commit_release_resume sends no stdin", t_commit_release_resume_no_stdin),
]

for _name, _fn in COMMIT_RELEASE_TESTS:
    check(_name, _fn)


H.summarize_and_exit()
