#!/usr/bin/env python3
"""Tests for scripts/flow3/profile.py add_principle: source modes, evidence, commits and project links.

No network: `gh` is a fake script on PATH, and SSH pushes would go to a local bare repo.
"""

import os
import subprocess
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_TERMINAL_PROMPT"] = "0"
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import principles, profile  # noqa: E402

h = Harness("Flow v3 profile contribute")

KEY = "o.n"
QUOTE = "please keep the change as small as you can"
SESSION = "3f2b8c1e-9a4d-4e7b-b6a2-5d0c9e8f1a23"
DATE = "2026-01-02"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def sandbox(name, mode=None):
    """Fresh HOME, config home and committed profile repo with no projects/ files."""
    base = TMP / name
    home, config, root = base / "userhome", base / "config", base / "profile"
    for d in (home / ".claude", config, root):
        d.mkdir(parents=True)
    os.environ["HOME"] = str(home)
    os.environ["FLOW3_CONFIG_HOME"] = str(config)
    git(root, "init", "-q")
    profile.init_layout(root)
    (root / "principles.md").write_text("")
    if mode is not None:
        (root / "sources.yaml").write_text("%s: %s\n" % (KEY, mode))
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "seed")
    return root, config / (KEY + ".principles.md")


def principle(pid="P-keep-it-small", statement="Prefer the narrowest change.", scope="project"):
    return principles.Principle(pid, "Keep it small", statement, "Small changes are easy to review.",
                                "The ticket needs more.", scope)


def evidence():
    return profile.Evidence(quote=QUOTE, session=SESSION, date=DATE)


def add(root, p=None, **kwargs):
    p = p or principle()
    kwargs.setdefault("evidence", evidence())
    return profile.add_principle(root, p, p.scope, KEY, **kwargs)


def error_of(fn):
    """The ProfileError message, or None when fn did not raise it."""
    try:
        fn()
    except profile.ProfileError as exc:
        return str(exc)
    return None


def files(root):
    """Content of every file in the profile's working tree."""
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(root).parts}


def evidence_files(root):
    return sorted(p.relative_to(root / "evidence").as_posix() for p in (root / "evidence").rglob("*.md"))


def sources(root):
    path = root / "sources.yaml"
    return path.read_bytes() if path.exists() else None


def ids_in(path):
    return [p.id for p in principles.parse(path.read_text(), "project")[1]] if path.is_file() else []


def project_file(root):
    return root / "projects" / (KEY + ".md")


def committed(root, rel):
    return git(root, "show", "HEAD:" + rel)


def never_ask(prompt):
    raise AssertionError("ask must not be called")


def t12():
    root, link = sandbox("t12", "exclude")
    head = git(root, "rev-parse", "HEAD")
    result = add(root)
    h.test_result("T12 result is exclude", result == profile.AddResult("exclude", [], False), repr(result))
    h.test_result("T12 git status is clean", git(root, "status", "--porcelain") == "")
    h.test_result("T12 HEAD is unchanged", git(root, "rev-parse", "HEAD") == head)
    h.test_result("T12 no project link", not os.path.lexists(str(link)))


def t13_add():
    root, _ = sandbox("t13", "principles-only")
    head = git(root, "rev-parse", "HEAD")
    add(root)
    h.test_result("T13 principle appended", ids_in(project_file(root)) == ["P-keep-it-small"])
    h.test_result("T13 principle committed",
                  git(root, "rev-parse", "HEAD") != head
                  and "P-keep-it-small" in committed(root, "projects/%s.md" % KEY))
    h.test_result("T13 no evidence file", evidence_files(root) == [], repr(evidence_files(root)))


def t13_quote_in_statement():
    root, _ = sandbox("t13-quote", "principles-only")
    before, head = files(root), git(root, "rev-parse", "HEAD")
    message = error_of(lambda: add(root, principle(statement="The user said: %s." % QUOTE)))
    h.test_result("T13 quote in statement raises ProfileError", message is not None)
    h.test_result("T13 quote in statement writes nothing", files(root) == before)
    h.test_result("T13 quote in statement commits nothing", git(root, "rev-parse", "HEAD") == head)


def t14_project():
    root, _ = sandbox("t14", "include")
    count = int(git(root, "rev-list", "--count", "HEAD"))
    add(root)
    path = root / "evidence" / KEY / "P-keep-it-small.md"
    text = path.read_text() if path.is_file() else ""
    h.test_result("T14 evidence has quote, session and date",
                  all(x in text for x in (QUOTE, SESSION, DATE)), repr(text))
    h.test_result("T14 exactly one new commit", int(git(root, "rev-list", "--count", "HEAD")) == count + 1)
    names = git(root, "show", "--name-only", "--format=", "HEAD").split()
    h.test_result("T14 both files are in that commit",
                  "projects/%s.md" % KEY in names and "evidence/%s/P-keep-it-small.md" % KEY in names, repr(names))
    message = error_of(lambda: add(root))
    h.test_result("T14 duplicate id raises ProfileError", message is not None)


def t14_personal():
    root, _ = sandbox("t14-personal", "include")
    add(root, principle(scope="personal"))
    h.test_result("T14 personal add writes principles.md", ids_in(root / "principles.md") == ["P-keep-it-small"])
    h.test_result("T14 personal add is committed", "P-keep-it-small" in committed(root, "principles.md"))


def t15_unset():
    root, _ = sandbox("t15")
    before = sources(root)
    result = add(root, interactive=False, ask=never_ask)
    h.test_result("T15 unset is principles-only", result.mode == "principles-only", repr(result))
    h.test_result("T15 unset still writes the principle", ids_in(project_file(root)) == ["P-keep-it-small"])
    h.test_result("T15 unset writes no evidence", evidence_files(root) == [])
    h.test_result("T15 sources.yaml unchanged", sources(root) == before)


def t15_invalid():
    root, _ = sandbox("t15-invalid", "maybe")
    before = files(root)
    result = add(root)
    h.test_result("T15 invalid value is exclude", result.mode == "exclude", repr(result))
    h.test_result("T15 invalid value writes nothing", files(root) == before)


def t16_default():
    root, _ = sandbox("t16")
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return ""

    add(root, interactive=True, ask=ask)
    h.test_result("T16 asked once", len(asked) == 1, repr(asked))
    h.test_result("T16 include is recorded", "%s: include" % KEY in (sources(root) or b"").decode())
    h.test_result("T16 evidence is written", evidence_files(root) == ["%s/P-keep-it-small.md" % KEY])
    result = add(root, principle("P-second-one"), interactive=True, ask=never_ask)
    h.test_result("T16 second add does not ask again",
                  result.mode == "include" and "P-second-one" in ids_in(project_file(root)), repr(result))


def t16_exclude():
    root, _ = sandbox("t16-exclude")
    before = files(root)
    result = add(root, interactive=True, ask=lambda prompt: "exclude")
    after = files(root)
    changed = {n for n in set(before) | set(after) if before.get(n) != after.get(n)}
    h.test_result("T16 answer exclude gives exclude", result.mode == "exclude", repr(result))
    h.test_result("T16 only sources.yaml changes", changed == {"sources.yaml"}, repr(changed))
    h.test_result("T16 exclude is recorded", profile.source_mode(root, KEY) == "exclude")


def t16_no_answer(name, ask):
    root, _ = sandbox("t16-" + name)
    before = sources(root)
    result = add(root, interactive=True, ask=ask)
    h.test_result("T16 %s is principles-only" % name,
                  result.mode == "principles-only" and ids_in(project_file(root)) == ["P-keep-it-small"],
                  repr(result))
    h.test_result("T16 %s writes no evidence" % name, evidence_files(root) == [])
    h.test_result("T16 %s leaves sources.yaml unchanged" % name, sources(root) == before)


def _eof(prompt):
    raise EOFError


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


def t17():
    root, _ = sandbox("t17", "include")
    base = TMP / "t17"
    bare, gh_log = base / "bare.git", base / "gh.log"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    git(root, "push", "-q", str(bare), "HEAD")
    # A GitHub URL served by the bare repo over a fake ssh, so a push that slips through really lands.
    ssh = script(base / "ssh", 'exec git receive-pack "%s"\n' % bare)
    script(base / "bin" / "gh", 'echo "$@" >> "%s"\necho \'{"visibility":"PRIVATE"}\'\n' % gh_log)
    git(root, "remote", "add", "origin", "git@github.com:octo/prefs.git")
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    git(root, "config", "branch.%s.remote" % branch, "origin")
    git(root, "config", "branch.%s.merge" % branch, "refs/heads/" + branch)
    before = git(bare, "for-each-ref")
    saved = dict(os.environ)
    os.environ.update(GIT_SSH_COMMAND=str(ssh), GIT_SSH_VARIANT="simple",
                      PATH=str(base / "bin") + os.pathsep + os.environ["PATH"])
    try:
        result = add(root)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    h.test_result("T17 add commits locally", result.committed is True, repr(result))
    h.test_result("T17 remote is unchanged", git(bare, "for-each-ref") == before)
    h.test_result("T17 gh is never called", not gh_log.exists())


def t18():
    root, link = sandbox("t18", "include")
    (Path.home() / ".claude" / "preferences.yaml").write_text("profile_repo: %s\n" % root)
    profile.apply_links(root)
    source = TMP / "t18" / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "remote", "add", "origin", "https://github.com/o/n.git")
    add(root)
    h.test_result("T18 project link created",
                  link.is_symlink() and link.resolve() == project_file(root).resolve())
    ctx = SimpleNamespace(repo_root=source, cfg=SimpleNamespace(principles="docs/principles.md"))
    loaded = [p.id for p in principles.load_for(ctx)[1]]
    h.test_result("T18 load_for returns the new principle", "P-keep-it-small" in loaded, repr(loaded))
    report = profile.check_report()
    h.test_result("T18 check_report shows no drift", report[1] is False, repr(report))


def t19():
    root, link = sandbox("t19", "include")
    original = principles.starter("Mine.", principles.SEED_THEMES[:1]).encode("utf-8")
    link.write_bytes(original)
    head = git(root, "rev-parse", "HEAD")
    message = error_of(lambda: add(root))
    h.test_result("T19 raises ProfileError naming setup --adopt",
                  message is not None and "setup --adopt" in message, repr(message))
    h.test_result("T19 real file is byte-identical", not link.is_symlink() and link.read_bytes() == original)
    h.test_result("T19 projects file is not created", not project_file(root).exists())
    h.test_result("T19 HEAD is unchanged", git(root, "rev-parse", "HEAD") == head)


CASES = [
    ("T12", t12),
    ("T13 add", t13_add),
    ("T13 quote in statement", t13_quote_in_statement),
    ("T14 project", t14_project),
    ("T14 personal", t14_personal),
    ("T15 unset", t15_unset),
    ("T15 invalid", t15_invalid),
    ("T16 default", t16_default),
    ("T16 exclude", t16_exclude),
    ("T16 eof", lambda: t16_no_answer("eof", _eof)),
    ("T16 bogus", lambda: t16_no_answer("bogus", lambda prompt: "bogus")),
    ("T17", t17),
    ("T18", t18),
    ("T19", t19),
]

for case_name, case in CASES:
    try:
        case()
    except Exception:
        h.test_result("%s ran without error" % case_name, False, traceback.format_exc())

h.summarize_and_exit()
