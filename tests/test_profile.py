#!/usr/bin/env python3
"""Tests for scripts/flow3/profile.py: rollback after a failed link, source-mode rows, leftovers,
the profile path check, evidence header checks, the personal link and the fallback mode.

No network and no real home: HOME and FLOW3_CONFIG_HOME point into a temp directory.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-profile-test-")).resolve()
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

h = Harness("Flow v3 profile: rollback, source rows, leftovers")

KEY = "owner.repo"
QUOTE = "please keep the change as small as you can"
SESSION = "sess-1"
DATE = "2026-01-02"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def sandbox(name, mode=None):
    """Fresh HOME and config home, and a committed profile repo. Returns (root, home)."""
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
    return root, home


def principle(pid="P-keep-it-small", scope="project"):
    return principles.Principle(pid, "Keep it small", "Prefer the narrowest change.",
                                "Small changes are easy to review.", "The ticket needs more.", scope)


def evidence(session=SESSION, date=DATE):
    return profile.Evidence(quote=QUOTE, session=session, date=date)


def error_of(fn):
    try:
        fn()
    except profile.ProfileError as exc:
        return str(exc)
    return None


def status(root):
    return git(root, "status", "--porcelain")


# -- r1-1, r1-4, r1-8, r1-13, r1-16, r1-22, r1-27, r1-35, r1-38, r1-42, r1-46 ---------------

def t_link_failure_rolls_back():
    root, home = sandbox("rollback", "include")
    evid = root / "evidence" / KEY / "P-keep-it-small.md"
    link = profile.project_link_path(KEY)
    head_before = git(root, "rev-parse", "HEAD")
    real_link_project = profile.link_project

    def boom(root_, key):
        raise profile.ProfileError("simulated link failure")

    profile.link_project = boom
    try:
        err = error_of(lambda: profile.add_principle(root, principle(), "project", KEY, evidence=evidence()))
    finally:
        profile.link_project = real_link_project
    h.test_result("a failed project link is reported", err is not None and "simulated" in err, repr(err))
    h.test_result("HEAD is unchanged after a failed link", git(root, "rev-parse", "HEAD") == head_before)
    h.test_result("working tree matches HEAD after a failed link", status(root) == "", repr(status(root)))
    h.test_result("no link is left behind", not link.is_symlink())
    h.test_result("no evidence file is left behind", not evid.exists())
    retry = profile.add_principle(root, principle(), "project", KEY, evidence=evidence())
    h.test_result("a retry after the failed link commits", retry.committed is True, repr(retry))
    h.test_result("the retry writes exactly one quote block", evid.read_text().count("## ") == 1)


def t_failed_link_keeps_existing_link():
    root, home = sandbox("keep-link", "include")
    link = profile.project_link_path(KEY)
    # An existing link the add has to repoint (inside the profile, wrong file), so linking really runs.
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(str(root / "principles.md"), link)
    head_before = git(root, "rev-parse", "HEAD")
    real_commit = profile._commit
    repointed = []

    def boom(root_, paths, message):  # fails after the link has been repointed
        repointed.append(os.readlink(link))
        raise profile.ProfileError("simulated commit failure")

    profile._commit = boom
    try:
        err = error_of(lambda: profile.add_principle(root, principle(), "project", KEY, evidence=evidence()))
    finally:
        profile._commit = real_commit
    h.test_result("the add fails after repointing the link",
                  err is not None and "simulated" in err
                  and repointed == [str(root / "projects" / (KEY + ".md"))], repr((err, repointed)))
    h.test_result("a failed add keeps an existing link",
                  link.is_symlink() and os.readlink(link) == str(root / "principles.md"), str(link))
    h.test_result("HEAD unchanged when the link existed", git(root, "rev-parse", "HEAD") == head_before)


# -- r1-2, r1-9, r1-12, r1-26, r1-41, r1-48: malformed rows are overridden by a mode change -----

def t_malformed_row_is_overridden():
    for i, line in enumerate(("owner.repo include", "owner.repo=include")):
        root, home = sandbox("row%d" % i)
        (root / "sources.yaml").write_text("# header\n%s\n" % line)
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "malformed row")
        profile.set_source_mode(root, KEY, "include")
        got = profile.source_mode(root, KEY)
        h.test_result("malformed row %r: mode include takes effect" % line, got == "include", repr(got))
        rows = [ln for ln in (root / "sources.yaml").read_text().splitlines() if ln.startswith("owner.repo")]
        h.test_result("malformed row %r: one row left" % line, rows == ["owner.repo: include"], repr(rows))


# -- r1-10: quoted keys read as the key they name; an invalid key row fails closed -----------

def t_quoted_keys_and_invalid_rows():
    for i, line in enumerate(('"owner.repo": exclude', "'owner.repo': exclude")):
        root, home = sandbox("quoted%d" % i)
        (root / "sources.yaml").write_text(line + "\n")
        got = profile.source_mode(root, KEY)
        h.test_result("quoted key %s reads as exclude" % line, got == "exclude", repr(got))
    root, home = sandbox("invalid-row")
    (root / "sources.yaml").write_text("not a key: include\n")
    got = profile.source_mode(root, "other.repo")
    h.test_result("an invalid key row makes any source exclude", got == "exclude", repr(got))


# -- r1-11, r1-25, r1-45: profile path round trip ----------------------------------------------

def t_profile_path_round_trip():
    prefs = TMP / "prefs" / "preferences.yaml"
    prefs.parent.mkdir(parents=True, exist_ok=True)
    profile.set_profile_path(Path("/tmp/notes1/profile"), prefs)
    h.test_result("a normal profile path reads back", profile.profile_path(prefs) == Path("/tmp/notes1/profile"))
    err = error_of(lambda: profile.set_profile_path(Path("/tmp/notes #1/profile"), prefs))
    h.test_result("a path with ' #' is refused", err is not None and "cannot be recorded" in err, repr(err))


# -- r1-51: evidence header fields are checked before any write -----------------------------

def t_evidence_header_checked():
    root, home = sandbox("badsession", "include")
    err = error_of(lambda: profile.add_principle(
        root, principle(), "project", KEY, evidence=evidence(session="abc\nsource: other.repo")))
    h.test_result("a newline in the session is refused", err is not None and "session" in err, repr(err))
    h.test_result("nothing is written for a refused session", status(root) == "", repr(status(root)))
    err = error_of(lambda: profile.add_principle(
        root, principle(), "project", KEY, evidence=evidence(date="2026-1-2")))
    h.test_result("a malformed date is refused", err is not None and "date" in err, repr(err))


# -- r1-5, r1-6, r1-29, r1-40: leftovers are listed by block ---------------------------------

def t_leftovers_listed():
    root, home = sandbox("leftovers", "include")
    profile.add_principle(root, principle(), "project", KEY, evidence=evidence())
    found = profile.leftovers_for(root, KEY, "principles-only")
    h.test_result("principles-only lists the quote block",
                  any(p.name == "P-keep-it-small.md" and what == "## 2026-01-02 sess-1" for p, what in found),
                  repr(found))
    found_ex = profile.leftovers_for(root, KEY, "exclude")
    h.test_result("exclude also lists the project principles file",
                  any(p == root / "projects" / (KEY + ".md") for p, _ in found_ex), repr(found_ex))
    h.test_result("include lists nothing", profile.leftovers_for(root, KEY, "include") == [])
    # A file that also holds another source's block is flagged so nobody deletes it whole.
    shared = root / "evidence" / KEY / "P-keep-it-small.md"
    shared.write_text(shared.read_text() + "\n## 2026-01-03 sess-2\nsource: other.repo\n\n> other\n")
    found = profile.leftovers_for(root, KEY, "principles-only")
    h.test_result("a shared file is flagged in the listing",
                  any("also holds evidence from other repos" in what for _, what in found), repr(found))


# -- r1-50: evidence from different repos is kept in separate files ----------------------------

def t_evidence_per_source():
    root, home = sandbox("per-source", "include")
    (root / "sources.yaml").write_text("%s: include\nother.repo: include\n" % KEY)
    git(root, "commit", "-q", "-am", "two sources")
    profile.add_principle(root, principle(), "project", KEY, evidence=evidence())
    profile.add_principle(root, principle(), "project", "other.repo", evidence=evidence(session="sess-2"))
    first = (root / "evidence" / KEY / "P-keep-it-small.md").read_text()
    second = root / "evidence" / "other.repo" / "P-keep-it-small.md"
    h.test_result("the first repo's file holds only its quotes", "other.repo" not in first, repr(first))
    h.test_result("the second repo gets its own file",
                  second.is_file() and "source: other.repo" in second.read_text())
    found = profile.leftovers_for(root, "other.repo", "principles-only")
    h.test_result("the listing names the second repo's own file, unflagged",
                  found == [(second, "## 2026-01-02 sess-2")], repr(found))
    h.test_result("both adds are committed", status(root) == "", repr(status(root)))


# -- r1-19, r1-39: a personal add must be in force --------------------------------------------

def t_personal_real_file_refused():
    root, home = sandbox("personal-real", "include")
    local = home / ".claude" / "principles.md"
    local.write_text("local only\n")
    err = error_of(lambda: profile.add_principle(root, principle(scope="personal"), "personal", KEY))
    h.test_result("a personal add is refused over a real file", err is not None and "setup --adopt" in err,
                  repr(err))
    h.test_result("nothing is written for a refused personal add",
                  status(root) == "" and (root / "principles.md").read_text() == "")


def t_personal_missing_link_created():
    root, home = sandbox("personal-missing", "include")
    res = profile.add_principle(root, principle(scope="personal"), "personal", KEY)
    link = home / ".claude" / "principles.md"
    h.test_result("a personal add creates the missing link",
                  link.is_symlink() and os.readlink(link) == str(root / "principles.md"))
    h.test_result("the personal add is committed", res.committed is True, repr(res))


# -- r1-43, r1-47: an 'exclude' answer that cannot be recorded stays exclude ------------------

def t_exclude_answer_not_downgraded():
    root, home = sandbox("fallback")
    real_write = profile._write_source_mode

    def boom(root_, key, mode):
        raise profile.ProfileError("simulated write failure")

    profile._write_source_mode = boom
    try:
        mode = profile.resolve_mode(root, KEY, True, "exclude")
        result = profile.add_principle(root, principle(), "project", KEY, evidence=evidence(),
                                       interactive=True, ask=lambda prompt: "exclude")
    finally:
        profile._write_source_mode = real_write
    h.test_result("a failed exclude recording resolves to exclude", mode == "exclude", repr(mode))
    h.test_result("an exclude answer that cannot be recorded writes nothing",
                  result.mode == "exclude" and result.written == [] and status(root) == "",
                  repr(result))


def main():
    t_link_failure_rolls_back()
    t_failed_link_keeps_existing_link()
    t_malformed_row_is_overridden()
    t_quoted_keys_and_invalid_rows()
    t_profile_path_round_trip()
    t_evidence_header_checked()
    t_leftovers_listed()
    t_evidence_per_source()
    t_personal_real_file_refused()
    t_personal_missing_link_created()
    t_exclude_answer_not_downgraded()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
