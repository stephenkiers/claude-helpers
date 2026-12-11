#!/usr/bin/env python3
"""
commands/merge-and-cleanup.md keys its state directory by repository as well as PR number:
/tmp/merge-and-cleanup.<MC_REPO_SLUG>.pr-<PR_NUM>, derived once in Phase 1, printed, and
substituted as a literal in every later Bash call.

The behavioural cases run the bash that actually ships: the whole Phase 1 block (with the
`merge plan` CLI stubbed) and the final rm blocks.

Run with: python3 tests/test_merge_and_cleanup_repo_scoped_state.py
"""

import os
import random
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from _test_harness import REPO_ROOT, Harness
from _tempdirs import temp_dir  # noqa: E402

DOC = (REPO_ROOT / "commands" / "merge-and-cleanup.md").read_text()
BLOCKS = re.findall(r"```bash\n(.*?)```", DOC, re.DOTALL)
PROSE = re.sub(r"```bash\n.*?```", "", DOC, flags=re.DOTALL)

PLACEHOLDER = "<state dir printed in Phase 1>"
NAMES_STATE_DIR = re.compile(r"state dir(ectory)? printed in Phase 1|MC_STATE_DIR", re.IGNORECASE)
PHASE1 = next((b for b in BLOCKS if "merge plan --cwd" in b), "")

# A PR number no real run will use, so the /tmp directories created here are ours to delete.
PR_NUM = random.randint(900_000_000, 999_999_999)

STUB_CLI = """\
import json, os
print(json.dumps({
    "pr_number": int(os.environ["STUB_PR"]),
    "head_ref": "feature/x",
    "target_worktree": os.environ["STUB_WT"],
    "blocking_failures": [],
    "queue": {"detection": {"state": "configured"}},
}))
"""


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", **extra)
    return env


def git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd, env=clean_env(), check=True, capture_output=True)


def make_repo(path, origin=None):
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "commit", "-q", "--allow-empty", "-m", "init")
    if origin:
        git(path, "remote", "add", "origin", origin)
    return path


def make_fake_home(root):
    helpers = root / "helpers"
    pkg = helpers / "scripts" / "workflow"
    pkg.mkdir(parents=True)
    (helpers / "scripts" / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text("")
    (pkg / "cli.py").write_text(STUB_CLI)
    home = root / "home"
    (home / ".claude" / "scripts").mkdir(parents=True)
    (home / ".claude" / "scripts" / "resolve-claude-helpers-dir.sh").write_text(
        f'CLAUDE_HELPERS_DIR="{helpers}"\n')
    return home


def run_phase1(home, repo, path_prefix=None):
    """Run the shipped Phase 1 block from `repo`; return (returncode, printed state dir, output)."""
    path = os.environ["PATH"]
    if path_prefix:
        path = f"{path_prefix}{os.pathsep}{path}"
    env = clean_env(HOME=str(home), PATH=path, ARGUMENTS="",
                    STUB_PR=str(PR_NUM), STUB_WT=str(repo))
    r = subprocess.run(["bash", "-c", PHASE1], cwd=repo, env=env,
                       capture_output=True, text=True, timeout=60)
    m = re.search(r"^MC_STATE_DIR=[\"']?([^\"'\n]*)", r.stdout, re.MULTILINE)
    return r.returncode, m.group(1) if m else None, r.stdout + r.stderr


def slug_of(state_dir):
    m = re.fullmatch(rf"/tmp/merge-and-cleanup\.([A-Za-z0-9._-]+)\.pr-{PR_NUM}", state_dir or "")
    return m.group(1) if m else None


def remove_test_state_dirs():
    for d in Path("/tmp").glob(f"merge-and-cleanup*pr-{PR_NUM}"):
        shutil.rmtree(d, ignore_errors=True)


def static_checks(t):
    print("[a] MC_REPO_SLUG is derived once, in Phase 1")
    deriving = [b for b in BLOCKS if re.search(r"^\s*MC_REPO_SLUG=", b, re.MULTILINE)]
    t("exactly one block assigns MC_REPO_SLUG, and it is Phase 1",
      deriving == [PHASE1], f"{len(deriving)} block(s) assign it")
    t("Phase 1 validates the slug",
      bool(re.search(r'case\s+"?\$\{?MC_REPO_SLUG|MC_REPO_SLUG\}?"?\s*=~|'
                     r'-[zn]\s+"?\$\{?MC_REPO_SLUG|\$\{?MC_REPO_SLUG\}?"?\s*\|\s*grep', PHASE1)),
      "no case/test/grep on $MC_REPO_SLUG")
    t("Phase 1 prints MC_STATE_DIR=",
      bool(re.search(r"^\s*(echo|printf)\b.*MC_STATE_DIR=", PHASE1, re.MULTILINE)))

    print("[b] later blocks substitute the literal state dir and guard it")
    assignments = []
    for block in BLOCKS:
        if block == PHASE1:
            continue
        lines = block.split("\n")
        for i, line in enumerate(lines):
            if re.match(r"\s*MC_STATE_DIR=", line):
                code = [ln for ln in lines[i + 1:] if ln.strip() and not ln.strip().startswith("#")]
                assignments.append((line.strip(), "\n".join(code[:6])))
    t("later blocks assign MC_STATE_DIR", len(assignments) >= 5, f"found {len(assignments)}")
    literal = re.compile(rf"""MC_STATE_DIR=(["']?){re.escape(PLACEHOLDER)}\1(\s+#.*)?""")
    for n, (line, after) in enumerate(assignments, start=1):
        t(f"assignment {n} uses the placeholder", bool(literal.fullmatch(line)), line)
        guarded = (re.search(r'(case\s+|\[\[\s*(!\s*)?)"?\$\{?MC_STATE_DIR', after)
                   and "/tmp/merge-and-cleanup" in after.replace("\\", "")
                   and "exit" in after)
        t(f"assignment {n} is followed by the path-pattern guard", bool(guarded), after)
        code = re.sub(r"#.*", "", line + "\n" + after.split("exit")[0])
        t(f"assignment {n} makes no git call", not re.search(r"\bgit\s", code), code)

    print("[c] prose and wait arguments name the Phase 1 state dir")
    exists = re.findall(r'--exists\s+"apply=([^"]*)/phase3_exit"', DOC)
    t("--exists names the Phase 1 state dir",
      bool(exists) and all(NAMES_STATE_DIR.search(e) for e in exists), str(exists))
    stop = [ln for ln in PROSE.split("\n") if ln.startswith("On **Stop**")]
    t("the Stop text names the Phase 1 state dir",
      bool(stop) and bool(NAMES_STATE_DIR.search(stop[0])), str(stop))
    route = [ln for ln in PROSE.split("\n") if re.search(r"/route`", ln)]
    t("route-marker prose names the Phase 1 state dir",
      bool(route) and all(NAMES_STATE_DIR.search(ln) for ln in route), str(route))

    print("[d] no PR-only state path remains")
    t("no bare /tmp/merge-and-cleanup.pr-", "/tmp/merge-and-cleanup.pr-" not in DOC)


def slug_checks(t):
    print("[Phase 1 slug, executed]")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        home = make_fake_home(root)

        slugs = []
        for name, origin in (("ssh", "git@github.com:acme/alpha.git"),
                             ("https", "https://github.com/acme/beta.git")):
            rc, state_dir, out = run_phase1(home, make_repo(root / name, origin))
            t(f"{name} remote gives a valid slug", rc == 0 and slug_of(state_dir) is not None,
              f"rc={rc} state_dir={state_dir} {out}")
            slugs.append(slug_of(state_dir))
        t("different repos give different slugs",
          None not in slugs and slugs[0] != slugs[1], str(slugs))

        # Userinfo must be stripped before the slug, the /tmp name and the output are built.
        secret = "SECRET123"
        rc, state_dir, out = run_phase1(
            home, make_repo(root / "token", f"https://x-access-token:{secret}@github.com/acme/alpha.git"))
        t("a token in the origin URL gives a valid slug",
          rc == 0 and slug_of(state_dir) is not None, f"rc={rc} state_dir={state_dir} {out}")
        t("a token in the origin URL reaches neither the state dir nor the output",
          secret not in (state_dir or "") and secret not in out, f"state_dir={state_dir} {out}")

        # With a single path segment, the owner/repo keep-last-two-segments rule would reach the
        # userinfo without stripping: "SECRET123@host/alpha" would become the slug. Only the
        # userinfo stripping keeps the token out, so this case fails if that stripping is removed.
        rc, state_dir, out = run_phase1(
            home, make_repo(root / "token-single", f"https://user:{secret}@host.example.invalid/alpha.git"))
        t("a token in a single-segment origin URL gives a valid slug",
          rc == 0 and slug_of(state_dir) is not None, f"rc={rc} state_dir={state_dir} {out}")
        t("a token in a single-segment origin URL reaches neither the state dir nor the output",
          secret not in (state_dir or "") and secret not in out, f"state_dir={state_dir} {out}")

        # The same owner/repo on two hosts must not share a slug (the hash separates them).
        hosts = []
        for name, origin in (("github-host", "https://github.com/acme/alpha.git"),
                             ("other-host", "https://gitlab.example.invalid/acme/alpha.git")):
            rc, state_dir, out = run_phase1(home, make_repo(root / name, origin))
            t(f"{name} remote gives a valid slug", rc == 0 and slug_of(state_dir) is not None,
              f"rc={rc} state_dir={state_dir} {out}")
            hosts.append(slug_of(state_dir))
        t("the same owner/repo on two hosts gives different slugs",
          None not in hosts and hosts[0] != hosts[1], str(hosts))

        # a-b/c and a/b-c must not be confused with each other.
        splits = []
        for name, origin in (("dash-first", "https://github.com/acme/a-b/c.git"),
                             ("slash-first", "https://github.com/acme/a/b-c.git")):
            rc, state_dir, out = run_phase1(home, make_repo(root / name, origin))
            t(f"{name} remote gives a valid slug", rc == 0 and slug_of(state_dir) is not None,
              f"rc={rc} state_dir={state_dir} {out}")
            splits.append(slug_of(state_dir))
        t("a-b/c and a/b-c give different slugs",
          None not in splits and splits[0] != splits[1], str(splits))

        # a.b/c and a/b.c have the same readable part ("a.b.c"), so only the hash separates them:
        # this case fails if the hash is dropped from the slug (#922 r2-1).
        dotted = []
        for name, origin in (("dot-first", "https://github.com/acme/a.b/c.git"),
                             ("dot-last", "https://github.com/acme/a/b.c.git")):
            rc, state_dir, out = run_phase1(home, make_repo(root / name, origin))
            t(f"{name} remote gives a valid slug", rc == 0 and slug_of(state_dir) is not None,
              f"rc={rc} state_dir={state_dir} {out}")
            dotted.append(slug_of(state_dir))
        t("a.b/c and a/b.c give different slugs (the hash separates them)",
          None not in dotted and dotted[0] != dotted[1], str(dotted))

        main = make_repo(root / "noorigin" / "main")
        linked = root / "noorigin" / "linked"
        git(main, "worktree", "add", "-q", str(linked), "-b", "side")
        main_slug = slug_of(run_phase1(home, main)[1])
        linked_slug = slug_of(run_phase1(home, linked)[1])
        t("with no origin, main checkout and linked worktree share a slug",
          main_slug is not None and main_slug == linked_slug,
          f"main={main_slug} linked={linked_slug}")

        # A git that succeeds but prints nothing leaves the derivation with an empty result.
        fake_bin = root / "bin"
        fake_bin.mkdir()
        (fake_bin / "git").write_text("#!/bin/sh\nexit 0\n")
        (fake_bin / "git").chmod(0o755)
        rc, state_dir, out = run_phase1(home, main, path_prefix=fake_bin)
        t("an empty slug result exits non-zero and prints no state dir",
          rc != 0 and state_dir is None, f"rc={rc} state_dir={state_dir} {out}")


def final_rm_checks(t):
    print("[final rm blocks, executed from a deleted cwd]")
    finals = [b for b in BLOCKS if "State directory removed" in b]
    t("both routes have a final rm block", len(finals) == 2, f"found {len(finals)}")
    for n, block in enumerate(finals, start=1):
        state_dir = Path(f"/tmp/merge-and-cleanup.acme-alpha.pr-{PR_NUM}")
        state_dir.mkdir(mode=0o700, exist_ok=True)
        (state_dir / "pr_num").write_text(f"{PR_NUM}\n")
        gone = temp_dir()
        script = 'cd "$1" && rmdir "$1" || exit 99\n' + block.replace(PLACEHOLDER, str(state_dir))
        r = subprocess.run(["bash", "-c", script, "bash", gone], env=clean_env(),
                           capture_output=True, text=True, timeout=60)
        t(f"final rm block {n} removes the state dir",
          PLACEHOLDER in block and r.returncode == 0 and not state_dir.exists(),
          f"rc={r.returncode} exists={state_dir.exists()} {r.stderr}")
        shutil.rmtree(state_dir, ignore_errors=True)


if __name__ == "__main__":
    h = Harness("MERGE-AND-CLEANUP REPO-SCOPED STATE DIR")
    try:
        static_checks(h.test_result)
        slug_checks(h.test_result)
        final_rm_checks(h.test_result)
    finally:
        remove_test_state_dirs()
    h.summarize_and_exit()
