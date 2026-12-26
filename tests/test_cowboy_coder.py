#!/usr/bin/env python3
"""Spec tests for scripts/cowboy-coder.py, its prompt template and its command doc (#912).

Nothing here starts a real `claude` or touches a real tmux server: every subprocess runs with a
temporary HOME and a PATH built from scratch, where `tmux` is absent or a recording stub.
"""

import contextlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import REPO_ROOT, Harness  # noqa: E402

SCRIPT = REPO_ROOT / "scripts" / "cowboy-coder.py"  # scripts/cowboy-coder.py
TEMPLATE = REPO_ROOT / "prompts" / "cowboy-coder-prompt.md"
COMMAND_DOC = REPO_ROOT / "commands" / "cowboy-coder.md"

DENY = ["Bash(git push:*)", "Bash(git remote:*)", "Bash(git config:*)", "Bash(gh:*)"]
CONTROLS = {"publish-deny-hook", "edit-guard", "tool-guard", "deny-rules"}
EDIT_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
MCP_MATCHER = "Bash|mcp__.*"
CHECK_CMD = "PYTHONPATH=/opt/helpers python3 -m scripts.workflow.cli checks validate --mode minimum"

GOOD_PLAN = """# Plan

## Implementation Steps

### Step 1: x
Change `src/a.py`.

## Testing Strategy
Run the tests.
"""

TMUX_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$TMUX_STUB_LOG"
case "$1" in
  new-window|new-session)
    [ "$TMUX_STUB_MODE" = "fail" ] && exit 1
    echo '%7' ;;
  display-message)
    case "$*" in
      *%99*) echo "can't find pane" >&2; exit 1 ;;
      *pane_dead*) if [ "$TMUX_STUB_MODE" = "dead" ]; then echo 1; else echo 0; fi ;;
      *session_name*) echo 'stub:1' ;;
      *pane_id*) echo '%7' ;;
      *) echo 'stub:1' ;;
    esac ;;
  capture-pane) echo 'stub pane output' ;;
esac
exit 0
"""

h = Harness("cowboy-coder")


@contextlib.contextmanager
def case(name):
    """Record one test; any assertion or error inside the block is a failure."""
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - a missing implementation must not stop the suite
        h.test_result(name, False, f"{type(exc).__name__}: {exc}"[:600])
    else:
        h.test_result(name, True)


def expect(condition, message="condition failed"):
    if not condition:
        raise AssertionError(message)


class Fixture:
    """A temp HOME, tool dirs, and a main repo with one linked worktree."""

    def __init__(self, base, worktree_name="912-wt", origin=True):
        self.base = Path(os.path.realpath(base))
        self.home = self.base / "home"
        self.cowboy = self.base / "cowboy-home"
        scripts = self.home / ".claude" / "scripts"
        scripts.mkdir(parents=True)
        for name in ("flow-bash-guard.py", "shell_split.py"):
            (scripts / name).symlink_to(REPO_ROOT / "scripts" / name)

        self.bin = self.base / "bin"
        self.bin.mkdir()
        for name, target in (("git", shutil.which("git")), ("sh", shutil.which("sh")),
                             ("python3", sys.executable)):
            assert target is not None
            (self.bin / name).symlink_to(target)
        # A claude stub that only records: nothing here may start the real one.
        self.claude_log = self.base / "claude-called"
        self._executable(self.bin / "claude",
                         f"#!/bin/sh\necho called >> {shlex.quote(str(self.claude_log))}\n")
        self.stub_bin = self.base / "stub-bin"
        self.stub_bin.mkdir()
        self._executable(self.stub_bin / "tmux", TMUX_STUB)
        self.tmux_log = self.base / "tmux.log"

        self.main = self.base / "proj" / "main"
        self.main.mkdir(parents=True)
        self.worktree = self.base / "proj" / worktree_name
        self.branch = "feature/912-thing"
        self.git("init", "-q", "-b", "main")
        if origin:
            self.git("remote", "add", "origin", "https://github.com/o/n.git")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.com",
                 "commit", "-q", "--allow-empty", "-m", "init")
        self.git("worktree", "add", "-q", "-b", self.branch, str(self.worktree))

        self.plan = self.base / "plan-input.md"
        self.plan.write_bytes(GOOD_PLAN.encode())

    @staticmethod
    def _executable(path, text):
        path.write_text(text)
        path.chmod(0o755)

    def env(self, tmux=False, inside=False, mode="ok"):
        path = [str(self.bin)]
        if tmux:
            path.insert(0, str(self.stub_bin))
        env = {
            "HOME": str(self.home),
            "PATH": os.pathsep.join(path),
            "COWBOY_CODER_HOME": str(self.cowboy),
            "TMUX_STUB_LOG": str(self.tmux_log),
            "TMUX_STUB_MODE": mode,
        }
        if inside:
            env["TMUX"] = "/nonexistent/tmux-socket,1,0"
        return env

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.main), *args], check=True, capture_output=True,
                       env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "")})

    def run(self, *args, stdin=None, env=None):
        command = [sys.executable, str(SCRIPT)]
        if args[0] == "launch":
            command = [sys.executable, "-c", _SHORT_WAIT, str(SCRIPT), "LAUNCH_WAIT_SECS", "0.1"]
        return subprocess.run([*command, *args], input=stdin, capture_output=True,
                              text=True, env=env or self.env(), cwd=str(self.base), timeout=60)

    def prepare_args(self):
        return ["prepare", "--worktree", str(self.worktree), "--main-worktree", str(self.main),
                "--branch", self.branch, "--plan", str(self.plan), "--check-cmd", CHECK_CMD,
                "--check-timeout", "900", "--issue", "912"]

    def prepare(self, **env_kwargs):
        """Run prepare, require success, and return its JSON."""
        result = self.run(*self.prepare_args(), env=self.env(**env_kwargs))
        expect(result.returncode == 0, f"prepare exit {result.returncode}: {result.stderr}")
        return last_json(result.stdout)


# Runs a script with one of its wait constants lowered, so a test does not sit out the real wait.
_SHORT_WAIT = (
    "import importlib.util, sys\n"
    "path, name, secs = sys.argv[1:4]\n"
    "spec = importlib.util.spec_from_file_location('under_test', path)\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "sys.modules[spec.name] = mod\n"
    "spec.loader.exec_module(mod)\n"
    "assert hasattr(mod, name), name\n"
    "setattr(mod, name, float(secs))\n"
    "sys.argv = [path] + sys.argv[4:]\n"
    "sys.exit(mod.main())\n"
)


def last_json(text):
    """The JSON object a subcommand printed (the whole output, or its last line)."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        lines = [line for line in text.splitlines() if line.strip()]
        expect(bool(lines), "no output")
        return json.loads(lines[-1])


@contextlib.contextmanager
def fixture(**kwargs):
    with tempfile.TemporaryDirectory() as tmp:
        yield Fixture(tmp, **kwargs)


def load_settings(run_dir):
    return json.loads((Path(run_dir) / "settings.json").read_text())


def hook_command(settings, matcher):
    groups = [g for g in settings["hooks"]["PreToolUse"] if g.get("matcher") == matcher]
    expect(len(groups) == 1, f"expected one {matcher!r} group, got {len(groups)}")
    expect(len(groups[0]["hooks"]) == 1, "expected one hook in the group")
    return groups[0]["hooks"][0]["command"]


def run_hook(fx, command, payload):
    return subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload), capture_output=True,
                          text=True, env=fx.env(), cwd=str(fx.base), timeout=60)


# --------------------------------------------------------------------------- PROBE

with case("script exists"):
    expect(SCRIPT.is_file(), f"{SCRIPT.name} is missing")

with case("PROBE records the probe results, with no sandbox"):
    spec = importlib.util.spec_from_file_location("_cowboy_coder_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    probe = module.PROBE
    expect(probe["LAUNCH_SUPPORTED"] is True, "LAUNCH_SUPPORTED")
    expect(probe["PERMISSION_FLAG"] == "--dangerously-skip-permissions", "PERMISSION_FLAG")
    expect(probe["REMOTE_CONTROL_FLAG"] is True, "REMOTE_CONTROL_FLAG")
    expect(probe["COMMITS_ALLOWED"] is True, "COMMITS_ALLOWED")
    expect(bool(probe.get("date")), "date")

# --------------------------------------------------------------------------- plan-check


def plan_check(text):
    with fixture() as fx:
        path = fx.base / "p.md"
        path.write_text(text)
        result = fx.run("plan-check", str(path))
        return result.returncode, last_json(result.stdout)


def plan_case(name, text, missing):
    with case(f"plan-check: {name}"):
        code, out = plan_check(text)
        expect(out["missing"] == missing, f"missing={out['missing']}")
        expect(out["ok"] is (not missing), f"ok={out['ok']}")
        expect(code == (1 if missing else 0), f"exit {code}")


plan_case("a complete plan passes", GOOD_PLAN, [])
plan_case("a thin plan lists every gap in order", "Make it faster.\n",
          ["steps", "files", "verification"])
plan_case("open questions with content fail", GOOD_PLAN + "\n## Open Questions\n- decide the API shape\n",
          ["open-questions"])
plan_case("Open Items is not an open question",
          GOOD_PLAN + "\n## Open Items\n- watch the probe results later\n", [])
for filler in ("None", "none", "- none", "(none)", "n/a", ""):
    plan_case(f"open questions answered by {filler!r} pass",
              GOOD_PLAN + f"\n## Open Questions\n\n{filler}\n\n## Risks\n- some risk\n", [])
plan_case("two numbered lines count as steps",
          "1. edit `a.py`\n2. edit `b.py`\n\n## Acceptance\nok\n", [])
plan_case("one numbered line is not steps", "1. edit `a.py`\n\n## Verify\nok\n", ["steps"])
plan_case("a plan naming no file fails", "1. do it\n2. do more\n\n## Done when\nok\n", ["files"])
plan_case("a path with a slash counts as a file",
          "1. edit `src/thing`\n2. more\n\n## How to verify\nok\n", [])
plan_case("a plan with no verification heading fails", "1. edit `a.py`\n2. more\n", ["verification"])

with case("plan-check: a nonexistent file exits 2"):
    with fixture() as fx:
        expect(SCRIPT.is_file(), "script missing")
        code = fx.run("plan-check", str(fx.base / "nope.md")).returncode
        expect(code == 2, f"exit {code}")

# --------------------------------------------------------------------------- edit-guard

with fixture() as fx:
    wt = fx.base / "g" / "wt"
    out = fx.base / "g" / "run" / "out"
    elsewhere = fx.base / "g" / "elsewhere"
    for directory in (wt, out, elsewhere, fx.base / "g" / "wt2", wt / ".git"):
        directory.mkdir(parents=True, exist_ok=True)
    (wt / "link").symlink_to(elsewhere)
    guard = ["edit-guard", "--allow", str(wt), "--allow", str(out), "--deny", str(wt / ".git")]

    def edit(path, tool="Edit", key="file_path"):
        return json.dumps({"tool_name": tool, "tool_input": {key: str(path)}, "cwd": str(wt)})

    def guard_case(name, stdin, code, stderr=None):
        with case(f"edit-guard: {name}"):
            expect(SCRIPT.is_file(), "script missing")
            result = fx.run(*guard, stdin=stdin)
            expect(result.returncode == code, f"exit {result.returncode}: {result.stderr}")
            if stderr:
                expect(stderr in result.stderr, f"stderr={result.stderr!r}")

    guard_case("a file in the worktree is allowed", edit(wt / "a.py"), 0)
    guard_case("an outside file is blocked", edit(elsewhere / "a.py"), 2, "outside the worktree")
    guard_case("a relative path inside is allowed", edit("a.py"), 0)
    guard_case("a relative path escaping is blocked", edit("../elsewhere/a.py"), 2)
    guard_case("a symlink pointing out is blocked", edit(wt / "link" / "x.py"), 2)
    guard_case("a not-yet-existing path inside is allowed", edit(wt / "new" / "dir" / "f.py"), 0)
    guard_case("the denied .git is protected", edit(wt / ".git", tool="Write"), 2, "protected path")
    guard_case("a file under .git is protected", edit(wt / ".git" / "hooks" / "pre-commit"), 2,
               "protected path")
    guard_case("the run out dir is allowed", edit(out / "report.md", tool="Write"), 0)
    guard_case("NotebookEdit outside is blocked",
               edit(elsewhere / "n.ipynb", tool="NotebookEdit", key="notebook_path"), 2)
    guard_case("MultiEdit outside is blocked", edit(elsewhere / "a.py", tool="MultiEdit"), 2)
    guard_case("a Bash call is not its business",
               json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(wt)}), 0)
    guard_case("non-JSON input is blocked", "not json", 2)
    guard_case("a non-dict payload is blocked", "[1]", 2)
    guard_case("a payload with no path is blocked",
               json.dumps({"tool_name": "Edit", "tool_input": {}, "cwd": str(wt)}), 2)
    guard_case("a prefix sibling is blocked", edit(fx.base / "g" / "wt2" / "a.py"), 2)

# --------------------------------------------------------------------------- tool-guard

with fixture() as fx:
    def bash(command):
        return json.dumps({"tool_name": "Bash", "tool_input": {"command": command},
                           "cwd": str(fx.worktree)})

    def tool_case(name, stdin, code):
        with case(f"tool-guard: {name}"):
            expect(SCRIPT.is_file(), "script missing")
            result = fx.run("tool-guard", stdin=stdin)
            expect(result.returncode == code, f"exit {result.returncode}: {result.stderr}")

    for command in ("git -C /x config core.hooksPath y", "git -c a=b push", "git push origin HEAD",
                    "git remote add x y", "cd /x && git push", "ls; git config user.name x"):
        tool_case(f"blocks {command!r}", bash(command), 2)
    for command in ("git status", "git commit -m x", "git -C /x log", "ls -la"):
        tool_case(f"allows {command!r}", bash(command), 0)
    tool_case("blocks an MCP tool",
              json.dumps({"tool_name": "mcp__github__create_pull_request", "tool_input": {}}), 2)
    tool_case("blocks non-JSON input", "not json", 2)

# --------------------------------------------------------------------------- prepare

with fixture() as fx:
    try:
        ready = fx.prepare()
        run_dir = Path(ready["run_dir"])
    except Exception as exc:  # noqa: BLE001
        h.test_result("prepare: a fresh run succeeds", False, str(exc)[:600])
    else:
        with case("prepare: a fresh run succeeds"):
            expect(ready["status"] == "ready", f"status={ready['status']}")
            expect(run_dir.parent == fx.cowboy / "o.n", f"run_dir={run_dir}")
            expect(re.search(r"912.*-\d{8}T\d{6}Z$", run_dir.name), f"name={run_dir.name}")
            expect(Path(ready["settings"]) == run_dir / "settings.json", "settings path")
            expect(Path(ready["prompt"]) == run_dir / "prompt.md", "prompt path")
            expect(Path(ready["report"]) == run_dir / "out" / "report.md", "report path")
        with case("prepare: copies the plan and makes an empty out/"):
            expect((run_dir / "plan.md").read_bytes() == fx.plan.read_bytes(), "plan.md differs")
            expect((run_dir / "out").is_dir() and not list((run_dir / "out").iterdir()), "out/")
        with case("prepare: writes run.json"):
            expect(isinstance(json.loads((run_dir / "run.json").read_text()), dict), "run.json")
        with case("prepare: the deny list is exact"):
            deny = load_settings(run_dir)["permissions"]["deny"]
            expect(deny == DENY, f"deny={deny}")
        with case("prepare: settings have no sandbox block"):
            expect("sandbox" not in load_settings(run_dir), "sandbox present")
        with case("prepare: three PreToolUse groups, each failing closed"):
            settings = load_settings(run_dir)
            expect(len(settings["hooks"]["PreToolUse"]) == 3, "group count")
            publish = hook_command(settings, "Bash")
            expect("flow-bash-guard.py" in publish and "--agent flow-plan" in publish, publish)
            edits = hook_command(settings, EDIT_MATCHER)
            expect("edit-guard" in edits, edits)
            tools = hook_command(settings, MCP_MATCHER)
            expect("tool-guard" in tools, tools)
            for command in (publish, edits, tools):
                expect(command.rstrip().endswith("|| exit 2"), command)
        with case("prepare: the edit hook protects git and Claude settings files"):
            command = hook_command(load_settings(run_dir), EDIT_MATCHER)

            def decide(path):
                return run_hook(fx, command, {"tool_name": "Write", "cwd": str(fx.worktree),
                                              "tool_input": {"file_path": str(path)}}).returncode

            expect(decide(fx.worktree / "a.py") == 0, "worktree file blocked")
            expect(decide(run_dir / "out" / "report.md") == 0, "report blocked")
            for path in (fx.worktree / ".git", fx.worktree / ".claude" / "settings.json",
                         fx.worktree / ".claude" / "settings.local.json", run_dir / "settings.json",
                         run_dir / "plan.md", fx.main / "a.py"):
                expect(decide(path) == 2, f"allowed {path}")
        with case("prepare: the prompt is fully rendered"):
            prompt = (run_dir / "prompt.md").read_text()
            for needle in (str(fx.worktree), fx.branch, str(run_dir / "plan.md"),
                           str(run_dir / "out" / "report.md"), CHECK_CMD, "900", "No previous run."):
                expect(needle in prompt, f"prompt lacks {needle!r}")
            expect("{{" not in prompt, "unrendered placeholder")

        with case("prepare: a later run names the earlier report"):
            first_report = run_dir / "out" / "report.md"
            first_report.write_text("DONE\n")
            time.sleep(1.1)  # run directory names have one-second resolution
            second = fx.prepare()
            expect(second["run_dir"] != str(run_dir), "run dir reused")
            expect(str(first_report) in Path(second["prompt"]).read_text(), "earlier report not named")

for option, value in (("--allow-domain", "example.com"), ("--allow-write", "/nonexistent")):
    with case(f"prepare: {option} is not an argument"):
        with fixture() as fx:
            expect(SCRIPT.is_file(), "script missing")
            result = fx.run(*fx.prepare_args(), option, value)
            expect(result.returncode != 0, "accepted")

with case("prepare: with no origin the repo is the main worktree's parent name"):
    with fixture(origin=False) as fx:
        expect(Path(fx.prepare()["run_dir"]).parent == fx.cowboy / "proj", "repo dir")

with case("prepare: a missing plan file exits 1"):
    with fixture() as fx:
        fx.plan.unlink()
        code = fx.run(*fx.prepare_args()).returncode
        expect(code == 1, f"exit {code}")

with case("prepare: a worktree path with a space is quoted in the hooks"):
    with fixture(worktree_name="912 wt dir") as fx:
        command = hook_command(load_settings(fx.prepare()["run_dir"]), EDIT_MATCHER)
        result = run_hook(fx, command, {"tool_name": "Edit", "cwd": str(fx.worktree),
                                        "tool_input": {"file_path": str(fx.worktree / "a.py")}})
        expect(result.returncode == 0, f"exit {result.returncode}: {result.stderr}")


def fake_launch_record(fx, pane_id):
    record_dir = fx.cowboy / "o.n" / "912-20200101T000000Z"
    (record_dir / "out").mkdir(parents=True)
    (record_dir / "launch.json").write_text(json.dumps({
        "worktree": str(fx.worktree), "pane_id": pane_id, "tmux_target": "stub:1",
        "stop": f"tmux kill-pane -t {pane_id}", "report": str(record_dir / "out" / "report.md")}))
    return record_dir


for finished in (False, True):
    with case(f"prepare: a live pane for the worktree exits 3 (finished={finished})"):
        with fixture() as fx:
            record = fake_launch_record(fx, "%7")
            if finished:
                (record / "out" / "report.md").write_text("DONE\n")
            result = fx.run(*fx.prepare_args(), env=fx.env(tmux=True, inside=True))
            expect(result.returncode == 3, f"exit {result.returncode}: {result.stderr}")
            out_json = last_json(result.stdout)
            expect(out_json["status"] == "live", str(out_json))
            expect(out_json["finished"] is finished, str(out_json))
            expect(out_json["pane_id"] == "%7", str(out_json))
            expect("kill-pane" in out_json["stop"] and out_json["tmux_target"], str(out_json))
            expect(len(list((fx.cowboy / "o.n").iterdir())) == 1, "a new run dir was made")

with case("prepare: a dead pane does not block a new run"):
    with fixture() as fx:
        fake_launch_record(fx, "%99")
        fx.prepare(tmux=True, inside=True)

# --------------------------------------------------------------------------- preflight


def preflight(fx, run_dir):
    result = fx.run("preflight", "--run-dir", str(run_dir))
    return result.returncode, last_json(result.stdout)


with case("preflight: a fresh run passes with exactly the four controls"):
    with fixture() as fx:
        run_dir = fx.prepare()["run_dir"]
        code, report = preflight(fx, run_dir)
        expect(code == 0 and report["ok"] is True, f"exit {code}: {report}")
        expect(sorted(report["controls"]) == sorted(CONTROLS), f"controls={report['controls']}")
        expect(report["failed"] == [], f"failed={report['failed']}")
        expect(isinstance(report["limitations"], list), "limitations")
        expect(not (fx.worktree / "cowboy-preflight.txt").exists(), "preflight wrote a file")


def drop_group(matcher):
    def mutate(settings):
        settings["hooks"]["PreToolUse"] = [
            g for g in settings["hooks"]["PreToolUse"] if g.get("matcher") != matcher]
    return mutate


def use_auto_agent(settings):
    for group in settings["hooks"]["PreToolUse"]:
        for hook in group["hooks"]:
            hook["command"] = hook["command"].replace("--agent flow-plan", "--agent auto")


def drop_push_deny(settings):
    settings["permissions"]["deny"].remove("Bash(git push:*)")


for name, mutate, control in (
        ("no mcp group", drop_group(MCP_MATCHER), "tool-guard"),
        ("no edit group", drop_group(EDIT_MATCHER), "edit-guard"),
        ("guard switched to --agent auto", use_auto_agent, "publish-deny-hook"),
        ("push deny rule removed", drop_push_deny, "deny-rules")):
    with case(f"preflight: {name} fails {control}"):
        with fixture() as fx:
            run_dir = Path(fx.prepare()["run_dir"])
            settings = load_settings(run_dir)
            mutate(settings)
            (run_dir / "settings.json").write_text(json.dumps(settings))
            code, report = preflight(fx, run_dir)
            expect(code == 1 and report["ok"] is False, f"exit {code}: {report}")
            expect(control in report["failed"], f"failed={report['failed']}")
            expect(control not in report["controls"], f"controls={report['controls']}")

with case("preflight: a missing publish guard script fails"):
    with fixture() as fx:
        run_dir = fx.prepare()["run_dir"]
        (fx.home / ".claude" / "scripts" / "flow-bash-guard.py").unlink()
        code, report = preflight(fx, run_dir)
        expect(code == 1 and report["ok"] is False, f"exit {code}: {report}")

# --------------------------------------------------------------------------- launch


def launch(fx, run_dir, **env_kwargs):
    result = fx.run("launch", "--run-dir", str(run_dir), "--name", "cowboy-abc",
                    env=fx.env(**env_kwargs))
    return result, last_json(result.stdout)


with fixture(worktree_name="912 wt dir") as fx:
    try:
        run_dir = Path(fx.prepare()["run_dir"])
        result, out_json = launch(fx, run_dir)
        script_path = run_dir / "launch.sh"
    except Exception as exc:  # noqa: BLE001
        h.test_result("launch: with no tmux", False, str(exc)[:600])
    else:
        with case("launch: with no tmux it exits 1 and gives the manual command"):
            expect(result.returncode == 1, f"exit {result.returncode}")
            expect(out_json["launched"] is False, str(out_json))
            expect(shlex.split(out_json["manual"]) == ["sh", str(script_path)], out_json["manual"])
        with case("launch: with no pane no launch.json is written"):
            expect(not (run_dir / "launch.json").exists(), "launch.json written")
        with case("launch: launch.sh runs opus in the worktree with the run's settings"):
            lines = script_path.read_text().splitlines()
            expect(lines[0] == "#!/bin/sh", lines[0])
            expect(os.access(script_path, os.X_OK), "not executable")
            cd_line = next(x for x in lines if x.startswith("cd "))
            expect(shlex.split(cd_line)[:2] == ["cd", str(fx.worktree)], cd_line)
            argv = shlex.split(next(x for x in lines if x.startswith("exec ")))
            expect(argv[:2] == ["exec", "claude"], str(argv))
            expect(argv[argv.index("--model") + 1] == "opus", str(argv))
            expect("--dangerously-skip-permissions" in argv, str(argv))
            expect(argv[argv.index("--settings") + 1] == str(run_dir / "settings.json"), str(argv))
            expect(argv[argv.index("--remote-control") + 1] == "cowboy-abc", str(argv))
            expect(argv[argv.index("-n") + 1] == "cowboy-abc", str(argv))
            expect(argv[-1] == f"Read {run_dir / 'prompt.md'} and carry it out to completion.",
                   argv[-1])

for inside, verb in ((True, "new-window"), (False, "new-session")):
    with case(f"launch: a live pane is confirmed and recorded ({verb})"):
        with fixture() as fx:
            run_dir = Path(fx.prepare()["run_dir"])
            result, out_json = launch(fx, run_dir, tmux=True, inside=inside)
            expect(result.returncode == 0, f"exit {result.returncode}: {result.stdout}{result.stderr}")
            expect(out_json["launched"] is True, str(out_json))
            expect(any(line.startswith(verb) for line in fx.tmux_log.read_text().splitlines()),
                   f"no {verb} call")
            expect("set-option -w -t %7 monitor-bell off" in fx.tmux_log.read_text(),
                   "cowboy window left with monitor-bell on")
            record = json.loads((run_dir / "launch.json").read_text())
            for key in ("worktree", "branch", "issue", "plan", "plan_sha256", "model",
                        "permission_flag", "settings", "prompt_sha256", "pane_id", "tmux_target",
                        "remote_control", "started_at", "report", "stop", "manual"):
                expect(key in record, f"launch.json lacks {key}")
            expect(record["worktree"] == str(fx.worktree), record["worktree"])
            expect(record["branch"] == fx.branch, record["branch"])
            expect(str(record["issue"]) == "912", str(record["issue"]))
            expect(record["model"] == "opus", record["model"])
            expect(record["pane_id"] == "%7", record["pane_id"])
            expect(record["remote_control"] == "cowboy-abc", str(record["remote_control"]))
            expect(record["stop"] == "tmux kill-pane -t %7" or
                   shlex.split(record["stop"]) == ["tmux", "kill-pane", "-t", "%7"], record["stop"])
            expect(not fx.claude_log.exists(), "claude was called")

with fixture(worktree_name="913 awake") as fx:
    with case("launch: launch.sh holds the Mac awake before claude starts"):
        run_dir = Path(fx.prepare()["run_dir"])
        env = fx.env()
        env["CLAUDE_CAFFEINATE_BIN"] = "/usr/bin/caffeinate"
        fx.run("launch", "--run-dir", str(run_dir), "--name", "cowboy-abc", env=env)
        lines = (run_dir / "launch.sh").read_text().splitlines()
        held = [x for x in lines if x.startswith("/usr/bin/caffeinate -i -s -w $$ ")]
        expect(held and lines.index(held[0]) < next(i for i, x in enumerate(lines) if x.startswith("exec claude")),
               str(lines))

with case("launch: a pane that died is not reported as launched"):
    with fixture() as fx:
        run_dir = fx.prepare()["run_dir"]
        result, out_json = launch(fx, run_dir, tmux=True, inside=True, mode="dead")
        expect(result.returncode == 1, f"exit {result.returncode}")
        expect(out_json["launched"] is False, str(out_json))
        expect("stub pane output" in result.stdout, "pane output not shown")

with case("launch: a failed tmux call writes no launch.json"):
    with fixture() as fx:
        run_dir = Path(fx.prepare()["run_dir"])
        result, out_json = launch(fx, run_dir, tmux=True, inside=True, mode="fail")
        expect(result.returncode == 1, f"exit {result.returncode}")
        expect(out_json["launched"] is False, str(out_json))
        expect(not (run_dir / "launch.json").exists(), "launch.json written")

# --------------------------------------------------------------------------- prompt template

with case("prompt template: has every placeholder"):
    text = TEMPLATE.read_text()
    for name in ("PLAN", "WORKTREE", "BRANCH", "OUT_DIR", "REPORT", "CHECK", "CHECK_TIMEOUT",
                 "COMMITS", "PREVIOUS_REPORT"):
        expect("{{" + name + "}}" in text, f"missing {name}")

with case("prompt template: states the unattended contract"):
    text = TEMPLATE.read_text()
    for needle in ("DONE", "BLOCKED", "INCOMPLETE", "AskUserQuestion", "three distinct attempts",
                   "wait-files.py"):
        expect(needle in text, f"missing {needle!r}")

with case("prompt template: report sections are in order"):
    text = TEMPLATE.read_text()
    positions = [text.find(s) for s in ("## Needs you", "## Done and verified",
                                        "## Deviations from the plan", "## Not done", "## Next")]
    expect(-1 not in positions and positions == sorted(positions), f"positions={positions}")

# --------------------------------------------------------------------------- command doc

with case("command doc: prints both launch outcomes"):
    text = COMMAND_DOC.read_text()
    expect("NOT LAUNCHED" in text, "no NOT LAUNCHED")
    expect(re.search(r"(?<!NOT )LAUNCHED", text), "no LAUNCHED")

with case("command doc: no bare positional tokens"):
    found = re.findall(r"\$[0-9]", COMMAND_DOC.read_text())
    expect(not found, f"found {found}")

h.summarize_and_exit()
