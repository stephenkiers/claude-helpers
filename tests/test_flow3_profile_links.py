#!/usr/bin/env python3
"""Tests for scripts/flow3/profile.py: planning, applying, adopting and reporting the profile links."""

import os
import subprocess
import sys
import traceback
from pathlib import Path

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
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import principles, profile  # noqa: E402

h = Harness("Flow v3 profile links")

KEY = "o.n"
TEXT = principles.starter("Be useful.", principles.SEED_THEMES[:2])


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout


def sandbox(name, project=True):
    """Fresh HOME, config home and committed profile repo. Returns (root, personal link, project link)."""
    base = TMP / name
    home, config, root = base / "userhome", base / "config", base / "profile"
    for d in (home / ".claude", config, root):
        d.mkdir(parents=True)
    os.environ["HOME"] = str(home)
    os.environ["FLOW3_CONFIG_HOME"] = str(config)
    git(root, "init", "-q")
    profile.init_layout(root)
    (root / "principles.md").write_text("")
    (root / "projects").mkdir(exist_ok=True)
    if project:
        (root / "projects" / (KEY + ".md")).write_text(TEXT)
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "seed")
    return root, home / ".claude" / "principles.md", config / (KEY + ".principles.md")


def links_to(link, target):
    return link.is_symlink() and link.resolve() == target.resolve()


def snapshot(base):
    """Every path under base with its mtime and link target, not following links."""
    out = {}
    for dirpath, dirs, files in os.walk(str(base)):
        for p in [dirpath] + [os.path.join(dirpath, n) for n in dirs + files]:
            out[p] = (os.lstat(p).st_mtime_ns, os.readlink(p) if os.path.islink(p) else None)
    return out


def configure(root):
    prefs = Path.home() / ".claude" / "preferences.yaml"
    prefs.write_text("profile_repo: %s\n" % root)


def t4():
    root, personal, project = sandbox("t4")
    profile.apply_links(root)
    h.test_result("T4 personal link created", links_to(personal, root / "principles.md"))
    h.test_result("T4 project link created", links_to(project, root / "projects" / (KEY + ".md")))
    before = snapshot(TMP / "t4" / "userhome"), snapshot(TMP / "t4" / "config"), git(root, "rev-parse", "HEAD")
    again = profile.apply_links(root)
    after = snapshot(TMP / "t4" / "userhome"), snapshot(TMP / "t4" / "config"), git(root, "rev-parse", "HEAD")
    h.test_result("T4 second call is all ok", len(again) == 2 and all(s.state == "ok" for s in again), repr(again))
    h.test_result("T4 second call changes nothing", before == after)


def t5():
    root, personal, _ = sandbox("t5")
    original = TEXT.encode("utf-8")
    personal.write_bytes(original)
    try:
        profile.apply_links(root)
        raised = False
    except profile.ProfileError:
        raised = True
    h.test_result("T5 real file raises ProfileError", raised)
    h.test_result("T5 real file is left byte-identical",
                  not personal.is_symlink() and personal.read_bytes() == original)
    profile.apply_links(root, adopt=True)
    h.test_result("T5 adopt moves content into the profile", (root / "principles.md").read_bytes() == original)
    h.test_result("T5 adopt commits it", git(root, "show", "HEAD:principles.md") == TEXT)
    h.test_result("T5 adopt replaces the file with a link", links_to(personal, root / "principles.md"))


def t6_unconfigured():
    sandbox("t6-none")
    report = profile.check_report()
    h.test_result("T6 no profile configured", report == ([], False), repr(report))


def t6_missing_path():
    sandbox("t6-gone")
    configure(TMP / "t6-gone" / "no-such-profile")
    lines, drift = profile.check_report()
    h.test_result("T6 configured but missing path",
                  drift is True and any(x.startswith("profile-missing:") for x in lines), repr(lines))


def t6_broken(name, prefix, damage):
    root, personal, project = sandbox("t6-" + name)
    configure(root)
    profile.apply_links(root)
    damage(root, personal, project)
    before = snapshot(TMP / ("t6-" + name))
    lines, drift = profile.check_report()
    h.test_result("T6 %s reports %s" % (name, prefix),
                  drift is True and len(lines) == 1 and lines[0].startswith(prefix), repr(lines))
    h.test_result("T6 %s report writes nothing" % name, snapshot(TMP / ("t6-" + name)) == before)


def _deleted(root, personal, project):
    project.unlink()


def _elsewhere(root, personal, project):
    other = root.parent / "other.md"
    other.write_text("other\n")
    project.unlink()
    project.symlink_to(other)


def _dangling(root, personal, project):
    (root / "principles.md").unlink()


def _real_file(root, personal, project):
    project.unlink()
    project.write_text("mine\n")


def t7():
    root, _, project = sandbox("t7")
    outside = TMP / "t7" / "outside.md"
    outside.write_text(TEXT)
    (root / "projects" / "o.evil.md").symlink_to(outside)
    links = [Path(link) for link, _target in profile.plan_links(root)]
    h.test_result("T7 ordinary project is planned", project in links, repr(links))
    h.test_result("T7 symlink out of the profile is not linked",
                  project.parent / "o.evil.principles.md" not in links, repr(links))


def t8_adopt():
    root, _, project = sandbox("t8", project=False)
    project.write_text(TEXT)
    states = [s.state for s in profile.check_links(root) if s.link == project]
    h.test_result("T8 real project file is not-a-link", states == ["not-a-link"], repr(states))
    profile.apply_links(root, adopt=True)
    stored = root / "projects" / (KEY + ".md")
    h.test_result("T8 adopt moves content to projects/", stored.is_file() and stored.read_text() == TEXT)
    h.test_result("T8 adopt commits it", git(root, "show", "HEAD:projects/%s.md" % KEY) == TEXT)
    h.test_result("T8 adopt replaces the file with a link", links_to(project, stored))


def t8_excluded():
    root, _, project = sandbox("t8-exclude", project=False)
    project.write_text(TEXT)
    (root / "sources.yaml").write_text("%s: exclude\n" % KEY)
    links = [Path(link) for link, _target in profile.plan_links(root)]
    h.test_result("T8 excluded file is not planned", project not in links, repr(links))
    profile.apply_links(root, adopt=True)
    h.test_result("T8 excluded file is untouched", not project.is_symlink() and project.read_text() == TEXT
                  and not (root / "projects" / (KEY + ".md")).exists())


def t8_adopt_same_content():
    root, _, project = sandbox("t8-same")
    stored = root / "projects" / (KEY + ".md")
    project.write_text(TEXT)
    profile.apply_links(root, adopt=True)
    h.test_result("T8 same content: link is created", links_to(project, stored))
    h.test_result("T8 same content: target is unchanged",
                  stored.is_file() and not stored.is_symlink() and stored.read_text() == TEXT)


def t8_adopt_differing_content():
    root, _, project = sandbox("t8-differ")
    stored = root / "projects" / (KEY + ".md")
    local = "mine\n"
    project.write_text(local)
    stored_before = stored.read_bytes()
    raised = False
    try:
        profile.apply_links(root, adopt=True)
    except profile.ProfileError:
        raised = True
    h.test_result("T8 differing content raises ProfileError", raised)
    h.test_result("T8 differing content: local file is byte-identical",
                  not project.is_symlink() and project.read_bytes() == local.encode("utf-8"))
    h.test_result("T8 differing content: target is byte-identical",
                  not stored.is_symlink() and stored.read_bytes() == stored_before)


CASES = [
    ("T4", t4),
    ("T5", t5),
    ("T6 unconfigured", t6_unconfigured),
    ("T6 missing path", t6_missing_path),
    ("T6 deleted", lambda: t6_broken("deleted", "profile-missing:", _deleted)),
    ("T6 elsewhere", lambda: t6_broken("elsewhere", "profile-wrong-link:", _elsewhere)),
    ("T6 dangling", lambda: t6_broken("dangling", "profile-dangling:", _dangling)),
    ("T6 real file", lambda: t6_broken("real-file", "profile-not-a-link:", _real_file)),
    ("T7", t7),
    ("T8 adopt", t8_adopt),
    ("T8 excluded", t8_excluded),
    ("T8 adopt same content", t8_adopt_same_content),
    ("T8 adopt differing content", t8_adopt_differing_content),
]

for case_name, case in CASES:
    try:
        case()
    except Exception:
        h.test_result("%s ran without error" % case_name, False, traceback.format_exc())

h.summarize_and_exit()
