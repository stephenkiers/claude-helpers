"""Tower flow3 gateway: the only place a flow3 command is run.

Every method builds an argv list (never a shell string), runs it through an injectable
runner, and returns a result dict. With dry_run (the default) nothing is run and the
argv is returned with exit None. No method adds --wait, so flow3 never drives a flow
inside a gateway call.
"""
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

PREFIX = ["python3", "-m", "scripts.flow3"]
TIMEOUT_EXIT = 124
# scripts/tower/flow3cli.py -> the claude-helpers root, where `-m scripts.flow3` resolves.
HELPERS_ROOT = str(Path(__file__).resolve().parent.parent.parent)

Runner = Callable[[List[str], Optional[bytes], Dict[str, str], float, Optional[str]], Tuple[int, str, str]]


def default_runner(argv: List[str], stdin_bytes: Optional[bytes], env: Dict[str, str],
                   timeout: float, cwd: Optional[str]) -> Tuple[int, str, str]:
    """Run argv with no shell; stdin is passed as bytes and output decoded as utf-8."""
    proc = subprocess.run(
        argv, input=stdin_bytes if stdin_bytes is not None else b"", capture_output=True,
        env=env, timeout=timeout, cwd=cwd, check=False)
    return (proc.returncode, proc.stdout.decode("utf-8", errors="replace"),
            proc.stderr.decode("utf-8", errors="replace"))


class Gateway:
    def __init__(self, dry_run: bool = True, runner: Optional[Runner] = None,
                 timeout: float = 120.0, cwd: Optional[str] = HELPERS_ROOT) -> None:
        self.dry_run = dry_run
        self.runner: Runner = runner if runner is not None else default_runner
        self.timeout = timeout
        self.cwd = cwd

    def _go(self, args: List[str], stdin_bytes: Optional[bytes] = None,
            env_extra: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        argv = PREFIX + args
        result: Dict[str, Any] = {"argv": argv, "exit": None, "stdout": "", "stderr": "",
                                  "dry_run": self.dry_run, "stdin": stdin_bytes}
        if self.dry_run:
            return result
        env = dict(os.environ)
        env.update(env_extra or {})
        try:
            code, out, err = self.runner(argv, stdin_bytes, env, self.timeout, self.cwd)
        except subprocess.TimeoutExpired:
            code, out, err = TIMEOUT_EXIT, "", "timed out after %s seconds" % self.timeout
        result.update(exit=code, stdout=out, stderr=err)
        return result

    def run_detached(self, repo_root: str, issue: int, title: str, priority: str,
                     repo: Optional[str] = None) -> Dict[str, Any]:
        name = repo if repo is not None else Path(str(repo_root)).name
        return self._go(["run", str(issue), "--repo", name, "--repo-root", str(repo_root),
                         "--title", title, "--detach"],
                        env_extra={"FLOW3_PRIORITY": str(priority)})

    def resume(self, repo: str, issue: int) -> Dict[str, Any]:
        return self._go(["resume", repo, str(issue), "--detach"])

    def reply(self, repo: str, issue: int, text: str) -> Dict[str, Any]:
        stdin = ("#%d:\n" % issue).encode() + text.encode("utf-8")
        return self._go(["reply", "--repo", repo], stdin_bytes=stdin)

    def answer_option(self, repo: str, issue: int, card: str, option: str) -> Dict[str, Any]:
        return self._go(["answer", str(issue), "--repo", repo],
                        stdin_bytes=("%s: %s\n" % (card, option)).encode())

    def merge(self, repo: str, issue: int, action: str, notes: str) -> Dict[str, Any]:
        if action == "merge":
            decision = ["--merge"]
        elif action == "send_back":
            decision = ["--send-back", notes]
        elif action == "stop":
            decision = ["--stop"] + ([notes] if notes else [])
        else:
            raise ValueError("unknown merge action: %r" % (action,))
        return self._go(["merge", str(issue), "--repo", repo] + decision)
