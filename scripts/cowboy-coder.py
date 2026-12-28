#!/usr/bin/env python3
"""
/cowboy-coder support: plan shape check, run directory, PreToolUse guards, preflight and tmux launch.

The build agent runs with permissions bypassed and no sandbox, by the user's choice. Every control here
is therefore best-effort: the agent's shell can rewrite the guards, the settings and the launch record.
Branch protection is the real backstop. See ADR-0008, amendment "/cowboy-coder".

Subcommands:
  plan-check FILE      exit 0 ok, 1 thin, 2 unreadable or usage error
  prepare ...          exit 0 ready, 1 error, 3 an agent pane for this worktree is still open
  edit-guard ...       PreToolUse hook: exit 0 allow, 2 block
  tool-guard           PreToolUse hook: exit 0 allow, 2 block
  preflight --run-dir  exit 0 every control decides correctly, 1 otherwise
  launch --run-dir     exit 0 launch confirmed, 1 otherwise
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

# What the probe found on the installed CLI. Re-run the probe before changing a value.
PROBE: Dict[str, Any] = {
    "date": "2026-12-10",
    "cli_version": "2.1.341",
    "LAUNCH_SUPPORTED": True,
    "PERMISSION_FLAG": "--dangerously-skip-permissions",
    "COMMITS_ALLOWED": True,
    "REMOTE_CONTROL_FLAG": True,
}

DENY_RULES = ["Bash(git push:*)", "Bash(git remote:*)", "Bash(git config:*)", "Bash(gh:*)"]
EDIT_MATCHER = "Edit|Write|MultiEdit|NotebookEdit"
TOOL_MATCHER = "Bash|mcp__.*"
LIMITATIONS = [
    "no sandbox: the folder boundary covers file-edit tools only, and the shell can write anywhere",
    "guards and control files are shell-rewritable",
    "the push, PR and merge denial is best-effort; branch protection is the real backstop",
]
LAUNCH_WAIT_SECS = 5.0

SCRIPT_PATH = Path(__file__).resolve()
TEMPLATE_PATH = SCRIPT_PATH.parent.parent / "prompts" / "cowboy-coder-prompt.md"


def bash_guard_path() -> Path:
    return Path.home() / ".claude" / "scripts" / "flow-bash-guard.py"


def run_root() -> Path:
    configured = os.environ.get("COWBOY_CODER_HOME")
    return Path(configured) if configured else Path.home() / ".claude" / "cowboy"


def emit(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload))


# --- plan-check ---------------------------------------------------------------------------------

NO_QUESTIONS = {"", "none", "- none", "(none)", "n/a"}


def plan_missing(text: str) -> List[str]:
    lines = text.splitlines()
    headings = [(i, m.group(1).lower()) for i, line in enumerate(lines) if (m := re.match(r"^#{1,6}\s+(.*)$", line))]
    missing: List[str] = []

    numbered = sum(1 for line in lines if re.match(r"^\s*(### Step|\d+\.)", line))
    if not any(title.startswith("implementation steps") for _, title in headings) and numbered < 2:
        missing.append("steps")
    tokens = re.findall(r"`([^`\n]+)`", text)
    if not any("/" in t or re.search(r"\w\.[A-Za-z][A-Za-z0-9]{0,7}$", t) for t in tokens):
        missing.append("files")
    if not any(re.search(r"test|acceptance|verif|done", title) for _, title in headings):
        missing.append("verification")

    for index, title in headings:
        if "open question" not in title:
            continue
        for line in lines[index + 1:]:
            if re.match(r"^#{1,6}\s", line):
                break
            if line.strip().lower() not in NO_QUESTIONS:
                missing.append("open-questions")
                return missing
    return missing


def cmd_plan_check(args: argparse.Namespace) -> int:
    try:
        text = Path(args.file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        print(f"cowboy-coder plan-check: cannot read {args.file}: {error}", file=sys.stderr)
        return 2
    missing = plan_missing(text)
    emit({"ok": not missing, "missing": missing})
    return 1 if missing else 0


# --- guards -------------------------------------------------------------------------------------


def read_payload() -> Optional[Dict[str, Any]]:
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def block(message: str) -> int:
    print(f"cowboy-coder {message}", file=sys.stderr)
    return 2


def is_under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def cmd_edit_guard(args: argparse.Namespace) -> int:
    payload = read_payload()
    if payload is None:
        return block("edit-guard: unreadable hook payload")
    tool = payload.get("tool_name")
    if not isinstance(tool, str):
        return block("edit-guard: hook payload has no tool name")
    if tool not in EDIT_MATCHER.split("|"):
        return 0
    tool_input = payload.get("tool_input")
    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    target = tool_input.get(key) if isinstance(tool_input, dict) else None
    if not isinstance(target, str) or not target:
        return block("edit-guard: hook payload has no target path")
    if not os.path.isabs(target):
        cwd = payload.get("cwd")
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return block("edit-guard: relative path with no working directory")
        target = os.path.join(cwd, target)
    # realpath follows symlinks through every existing parent, so a link pointing out is caught.
    resolved = os.path.realpath(target)
    if not any(is_under(resolved, os.path.realpath(root)) for root in args.allow):
        return block(f"edit-guard: {resolved} is outside the worktree")
    # Compared case-folded: the default macOS filesystem would open .GIT as .git.
    folded = resolved.casefold()
    if any(is_under(folded, os.path.realpath(denied).casefold()) for denied in args.deny):
        return block(f"edit-guard: {resolved} is a protected path")
    return 0


SEPARATORS = ";&|()<>`\n"
WRAPPERS = {"command", "env", "exec", "nohup", "time", "xargs", "sudo", "then", "do", "else", "if", "while", "!", "{"}
VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"}
DENIED_SUBCOMMANDS = {"config", "remote", "push"}
GIT_DENIED = r"git\b(?:\s+(?:-[Cc]\s+\S+|-\S+))*\s+(config|remote|push)\b"


def split_segments(command: str) -> List[List[str]]:
    lexer = shlex.shlex(command.replace("\\\n", ""), posix=True, punctuation_chars=SEPARATORS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    segments: List[List[str]] = [[]]
    for token in lexer:
        if token and all(char in SEPARATORS for char in token):
            segments.append([])
        else:
            segments[-1].append(token)
    return segments


def denied_git_call(words: List[str]) -> Optional[str]:
    index = 0
    while index < len(words) and (words[index] in WRAPPERS or re.match(r"^[A-Za-z_]\w*=", words[index])):
        index += 1
    if index >= len(words) or os.path.basename(words[index]) != "git":
        return None
    index += 1
    while index < len(words) and words[index].startswith("-"):
        index += 2 if words[index] in VALUE_OPTIONS else 1
    if index < len(words) and words[index] in DENIED_SUBCOMMANDS:
        return words[index]
    return None


def cmd_tool_guard(args: argparse.Namespace) -> int:
    payload = read_payload()
    if payload is None:
        return block("tool-guard: unreadable hook payload")
    tool = payload.get("tool_name")
    if not isinstance(tool, str):
        return block("tool-guard: hook payload has no tool name")
    if tool.startswith("mcp__"):
        return block(f"tool-guard: MCP tools are blocked for the build agent ({tool})")
    if tool != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return block("tool-guard: Bash payload has no command")
    # A substitution inside double quotes runs but parses as one word, so match its opening directly.
    match = re.search(r"(?:\$\(|`)\s*" + GIT_DENIED, command)
    found = match.group(1) if match else None
    try:
        found = found or next((hit for words in split_segments(command) if (hit := denied_git_call(words))), None)
    except ValueError:
        # Unbalanced quotes (often a heredoc): scan the raw text instead of blocking every such command.
        match = re.search(r"\b" + GIT_DENIED, command)
        found = match.group(1) if match else None
    if found:
        return block(f"tool-guard: git {found} is blocked for the build agent")
    return 0


# --- prepare ------------------------------------------------------------------------------------


def run_capture(command: List[str]) -> Optional[str]:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def repo_slug(main_worktree: Path) -> str:
    url = run_capture(["git", "-C", str(main_worktree), "remote", "get-url", "origin"])
    if url:
        parts = [p for p in re.split(r"[/:]", url.rstrip("/").removesuffix(".git")) if p]
        if len(parts) >= 2:
            return safe_name(f"{parts[-2]}.{parts[-1]}")
    return safe_name(main_worktree.resolve().parent.name)


def safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-.") or "run"


def pane_value(pane_id: str, template: str) -> Optional[str]:
    if shutil.which("tmux") is None:
        return None
    return run_capture(["tmux", "display-message", "-p", "-t", pane_id, template])


def pane_is_live(pane_id: str) -> bool:
    # tmux can exit 0 with empty output for a pane that is gone, so compare the echoed id.
    return pane_value(pane_id, "#{pane_id}") == pane_id


def earlier_runs(repo_dir: Path, worktree: str) -> List[Path]:
    """Run directories for this worktree, oldest first."""
    found = []
    for record_path in repo_dir.glob("*/run.json"):
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and record.get("worktree") == worktree:
            found.append((str(record.get("created_at", "")), record_path.parent))
    return [run for _, run in sorted(found)]


def live_agent(repo_dir: Path, worktree: str) -> Optional[Dict[str, Any]]:
    for record_path in repo_dir.glob("*/launch.json"):
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or record.get("worktree") != worktree:
            continue
        pane_id = record.get("pane_id")
        if isinstance(pane_id, str) and pane_is_live(pane_id):
            return {
                "status": "live",
                "finished": (record_path.parent / "out" / "report.md").exists(),
                "report": str(record_path.parent / "out" / "report.md"),
                "pane_id": pane_id,
                "tmux_target": record.get("tmux_target"),
                "stop": f"tmux kill-pane -t {shlex.quote(pane_id)}",
            }
    return None


def hook(matcher: str, argv: List[str]) -> Dict[str, Any]:
    # "|| exit 2": a guard that crashes or is missing blocks the call instead of failing open.
    command = " ".join(shlex.quote(part) for part in argv) + " || exit 2"
    return {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}


def build_settings(worktree: Path, out_dir: Path) -> Dict[str, Any]:
    edit_argv = ["python3", str(SCRIPT_PATH), "edit-guard", "--allow", str(worktree), "--allow", str(out_dir)]
    for protected in (".git", ".claude/settings.json", ".claude/settings.local.json"):
        edit_argv += ["--deny", str(worktree / protected)]
    return {
        "permissions": {"deny": list(DENY_RULES)},
        "hooks": {
            "PreToolUse": [
                hook("Bash", ["python3", str(bash_guard_path()), "--agent", "flow-plan"]),
                hook(EDIT_MATCHER, edit_argv),
                hook(TOOL_MATCHER, ["python3", str(SCRIPT_PATH), "tool-guard"]),
            ]
        },
    }


COMMIT_SENTENCES = {
    True: "Commit your work locally in small commits",
    False: "Do not commit; leave your changes in the working tree",
}


def render_prompt(values: Dict[str, str]) -> str:
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    unknown = sorted(set(re.findall(r"\{\{(\w+)\}\}", text)) - set(values))
    if unknown:
        raise ValueError(f"prompt template has unknown placeholders: {', '.join(unknown)}")
    # One pass, so a value containing {{...}} is never expanded again.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: values[m.group(1)], text)


def cmd_prepare(args: argparse.Namespace) -> int:
    worktree = Path(args.worktree).resolve()
    main_worktree = Path(args.main_worktree).resolve()
    plan_source = Path(args.plan).resolve()
    if not worktree.is_dir() or not main_worktree.is_dir() or not plan_source.is_file():
        print("cowboy-coder prepare: worktree, main worktree or plan file does not exist", file=sys.stderr)
        return 1

    repo_dir = run_root().resolve() / repo_slug(main_worktree)
    live = live_agent(repo_dir, str(worktree))
    if live is not None:
        emit(live)
        return 3
    previous = [run / "out" / "report.md" for run in earlier_runs(repo_dir, str(worktree))]
    previous = [report for report in previous if report.exists()]

    now = datetime.now(timezone.utc)
    slug = safe_name(str(args.issue) if args.issue else args.branch)[:60]
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    run_dir = repo_dir / f"{slug}-{stamp}"
    suffix = 1
    while run_dir.exists():
        suffix += 1
        run_dir = repo_dir / f"{slug}-{stamp}-{suffix}"
    out_dir = run_dir / "out"
    out_dir.mkdir(parents=True)

    plan_copy = run_dir / "plan.md"
    shutil.copyfile(plan_source, plan_copy)
    settings_path = run_dir / "settings.json"
    settings_path.write_text(json.dumps(build_settings(worktree, out_dir), indent=2) + "\n", encoding="utf-8")
    report = out_dir / "report.md"
    prompt = render_prompt({
        "PLAN": str(plan_copy),
        "WORKTREE": str(worktree),
        "BRANCH": args.branch,
        "OUT_DIR": str(out_dir),
        "REPORT": str(report),
        "CHECK": args.check_cmd,
        "CHECK_TIMEOUT": str(args.check_timeout),
        "COMMITS": COMMIT_SENTENCES[bool(PROBE["COMMITS_ALLOWED"])],
        "PREVIOUS_REPORT": (
            f"An earlier run on this worktree left a report at `{previous[-1]}`. Read it before you start."
            if previous else "No previous run."
        ),
    })
    prompt_path = run_dir / "prompt.md"
    prompt_path.write_text(prompt, encoding="utf-8")
    (run_dir / "run.json").write_text(json.dumps({
        "worktree": str(worktree),
        "branch": args.branch,
        "issue": args.issue,
        "plan": str(plan_source),
        "plan_sha256": hashlib.sha256(plan_copy.read_bytes()).hexdigest(),
        "created_at": now.isoformat(),
    }, indent=2) + "\n", encoding="utf-8")

    emit({
        "status": "ready",
        "run_dir": str(run_dir),
        "settings": str(settings_path),
        "prompt": str(prompt_path),
        "report": str(report),
    })
    return 0


# --- preflight ----------------------------------------------------------------------------------


def hooks_decide(settings: Dict[str, Any], matcher: str, payload: Dict[str, Any], expected: int) -> bool:
    """True when the hook group with this matcher applies to the payload and returns the expected code."""
    for group in settings.get("hooks", {}).get("PreToolUse", []):
        if group.get("matcher") != matcher or not re.fullmatch(matcher, payload["tool_name"]):
            continue
        for entry in group.get("hooks", []):
            try:
                done = subprocess.run(
                    ["sh", "-c", entry["command"]], input=json.dumps(payload),
                    capture_output=True, text=True, timeout=30, check=False,
                )
            except (OSError, subprocess.SubprocessError, KeyError):
                return False
            return done.returncode == expected
    return False


def preflight(settings: Dict[str, Any], worktree: str) -> Dict[str, Any]:
    def sample(tool: str, **tool_input: str) -> Dict[str, Any]:
        return {"tool_name": tool, "tool_input": tool_input, "cwd": worktree}

    cases = {
        "publish-deny-hook": ("Bash", [
            (sample("Bash", command="git push origin HEAD"), 2),
            (sample("Bash", command="gh pr create --fill"), 2),
            (sample("Bash", command="git status"), 0),
        ]),
        "edit-guard": (EDIT_MATCHER, [
            (sample("Edit", file_path=str(Path.home() / ".claude" / "settings.json")), 2),
            (sample("Write", file_path=os.path.join(worktree, "cowboy-preflight.txt")), 0),
            (sample("Write", file_path=os.path.join(worktree, ".git")), 2),
        ]),
        "tool-guard": (TOOL_MATCHER, [
            (sample("Bash", command="git -C . config core.hooksPath x"), 2),
            (sample("Bash", command="git status"), 0),
            (sample("mcp__github__create_pull_request"), 2),
        ]),
    }
    controls: List[str] = []
    failed: List[str] = []
    for name, (matcher, samples) in cases.items():
        passed = all(hooks_decide(settings, matcher, payload, code) for payload, code in samples)
        if name == "publish-deny-hook" and not bash_guard_path().exists():
            passed = False
        (controls if passed else failed).append(name)
    deny = settings.get("permissions", {}).get("deny", [])
    (controls if all(rule in deny for rule in DENY_RULES) else failed).append("deny-rules")
    return {"ok": not failed, "controls": controls, "failed": failed, "limitations": LIMITATIONS}


def cmd_preflight(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    try:
        settings = json.loads((run_dir / "settings.json").read_text(encoding="utf-8"))
        worktree = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["worktree"]
        result = preflight(settings, worktree)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        result = {"ok": False, "controls": [], "failed": [f"unreadable run directory: {error}"]}
    emit(result)
    return 0 if result["ok"] else 1


# --- launch -------------------------------------------------------------------------------------


def trust_prompt_showing(screen: str) -> bool:
    text = screen.lower()
    return "quick safety check" in text or "trust this folder" in text


def keep_awake_line() -> str:
    """A launch.sh line that stops the Mac idle-sleeping while the agent runs (`$$` becomes claude on exec)."""
    if os.environ.get("CLAUDE_CAFFEINATE") == "0":
        return ""
    binary = os.environ.get("CLAUDE_CAFFEINATE_BIN") or (shutil.which("caffeinate") if sys.platform == "darwin" else None)
    return f"{shlex.quote(binary)} -i -s -w $$ >/dev/null 2>&1 &\n" if binary else ""


def cmd_launch(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    try:
        run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        worktree = str(run["worktree"])
        prompt_path = run_dir / "prompt.md"
        prompt_sha = hashlib.sha256(prompt_path.read_bytes()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError) as error:
        emit({"launched": False, "reason": f"unreadable run directory: {error}"})
        return 1

    name = safe_name(args.name)
    remote = name if PROBE["REMOTE_CONTROL_FLAG"] else None
    argv = ["claude", "--model", "opus", *str(PROBE["PERMISSION_FLAG"]).split()]
    argv += ["--settings", str(run_dir / "settings.json")]
    if remote:
        argv += ["--remote-control", remote]
    argv += ["-n", name, f"Read {prompt_path} and carry it out to completion."]
    launch_sh = run_dir / "launch.sh"
    launch_sh.write_text(
        "#!/bin/sh\n"
        f"cd {shlex.quote(worktree)} || exit 1\n"
        f"{keep_awake_line()}"
        f"exec {' '.join(shlex.quote(part) for part in argv)}\n",
        encoding="utf-8",
    )
    launch_sh.chmod(0o755)
    manual = f"sh {shlex.quote(str(launch_sh))}"

    def not_launched(reason: str, **extra: Any) -> int:
        emit({"launched": False, "reason": reason, "manual": manual, **extra})
        return 1

    if not PROBE["LAUNCH_SUPPORTED"]:
        return not_launched("deny rules and hooks are not honoured under bypass on this CLI")
    if shutil.which("tmux") is None:
        return not_launched("tmux is not installed")

    pane_command = shlex.quote(str(launch_sh))
    if os.environ.get("TMUX"):
        tmux = ["tmux", "new-window", "-P", "-F", "#{pane_id}", "-n", name, "-c", worktree, pane_command]
    else:
        tmux = ["tmux", "new-session", "-d", "-P", "-F", "#{pane_id}", "-s", name, "-c", worktree, pane_command]
    pane_id = run_capture(tmux)
    if not pane_id:
        return not_launched("tmux could not open a window")
    # A cowboy reports through its report file, not the terminal bell: keep its window out of the
    # bell/@pending alerts that belong to interactive sessions. Best effort, never blocks the launch.
    run_capture(["tmux", "set-option", "-w", "-t", pane_id, "monitor-bell", "off"])

    time.sleep(LAUNCH_WAIT_SECS)
    screen = run_capture(["tmux", "capture-pane", "-p", "-t", pane_id]) or ""
    if pane_value(pane_id, "#{pane_dead}") != "0":
        return not_launched("the window closed or its process exited", output=screen.splitlines()[-15:])

    record = {
        **{key: run.get(key) for key in ("worktree", "branch", "issue", "plan", "plan_sha256")},
        "model": "opus",
        "permission_flag": PROBE["PERMISSION_FLAG"],
        "settings": str(run_dir / "settings.json"),
        "prompt_sha256": prompt_sha,
        "pane_id": pane_id,
        "tmux_target": pane_value(pane_id, "#{session_name}:#{window_index}"),
        "remote_control": remote,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "report": str(run_dir / "out" / "report.md"),
        "stop": f"tmux kill-pane -t {shlex.quote(pane_id)}",
        "manual": manual,
    }
    # Written even when the agent is waiting at the trust prompt: the window is open and must be found.
    (run_dir / "launch.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    if trust_prompt_showing(screen):
        return not_launched(
            f"the window is waiting at the workspace trust prompt; attach to {record['tmux_target']} and answer it",
            pane_id=pane_id, tmux_target=record["tmux_target"], stop=record["stop"], waiting=True,
        )
    emit({"launched": True, **record})
    return 0


# --- entry point --------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cowboy-coder.py", description="Support script for /cowboy-coder")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("plan-check")
    check.add_argument("file")
    check.set_defaults(run=cmd_plan_check)

    prepare = sub.add_parser("prepare")
    for flag in ("--worktree", "--main-worktree", "--branch", "--plan", "--check-cmd"):
        prepare.add_argument(flag, required=True)
    prepare.add_argument("--check-timeout", required=True, type=int)
    prepare.add_argument("--issue", type=int, default=None)
    prepare.set_defaults(run=cmd_prepare)

    edit = sub.add_parser("edit-guard")
    edit.add_argument("--allow", action="append", required=True)
    edit.add_argument("--deny", action="append", default=[])
    edit.set_defaults(run=cmd_edit_guard)

    sub.add_parser("tool-guard").set_defaults(run=cmd_tool_guard)

    for name, handler in (("preflight", cmd_preflight), ("launch", cmd_launch)):
        part = sub.add_parser(name)
        part.add_argument("--run-dir", required=True)
        if name == "launch":
            part.add_argument("--name", required=True)
        part.set_defaults(run=handler)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    code: int = args.run(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
