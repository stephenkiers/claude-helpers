#!/usr/bin/env python3
"""Profile repo follow-ups to #700: invalid rows, blocked links, adopt, rollback, leftovers and CLI text.

No network and no real home: HOME and FLOW3_CONFIG_HOME point into a temp directory, and `gh` is a
fake script on PATH that logs each call.
"""

import argparse
import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, principles, profile  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-followups-")).resolve()
GH_LOG = TMP / "gh.log"
(TMP / "bin").mkdir()
(TMP / "bin" / "gh").write_text('#!/bin/sh\necho called >> "%s"\necho \'{"visibility":"PUBLIC"}\'\n' % GH_LOG)
(TMP / "bin" / "gh").chmod(0o755)
os.environ["PATH"] = "%s%s%s" % (TMP / "bin", os.pathsep, os.environ["PATH"])
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_TERMINAL_PROMPT"] = "0"
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"

h = Harness("Flow v3 profile: review follow-ups")
KEY = "owner.repo"
PID = "P-keep-it-small"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def sandbox(name, mode=None):
    """Fresh HOME and config home, and a committed, recorded profile. Returns (root, home, config)."""
    base = TMP / name
    home, config, root = base / "userhome", base / "config", base / "profile"
    for d in (home / ".claude", config):
        d.mkdir(parents=True)
    os.environ["HOME"] = str(home)
    os.environ["FLOW3_CONFIG_HOME"] = str(config)
    profile.init_layout(root)
    if mode is not None:
        profile.set_source_mode(root, KEY, mode)
    profile.set_profile_path(root)
    return root, home, config


def principle(scope="project"):
    return principles.Principle(PID, "Keep it small", "Prefer the narrowest change.",
                                "Small changes are easy to review.", "The ticket needs more.", scope)


def evidence():
    return profile.Evidence(quote="please keep the change as small as you can", session="s1", date="2026-01-02")


def error_of(fn):
    try:
        fn()
    except (profile.ProfileError, cli.CliError) as exc:
        return str(exc)
    return None


def captured(fn):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        result = fn()
    return result, out.getvalue(), err.getvalue()


def setup_args(**kwargs):
    values = dict(skip=False, path=None, create=False, adopt=False, relink=False)
    values.update(kwargs)
    return argparse.Namespace(**values)


def t_invalid_row_makes_mode_fail():
    root, _, _ = sandbox("invalid-row")
    (root / "sources.yaml").write_text("owner/repo: include\n")
    err = error_of(lambda: captured(lambda: profile.set_source_mode(root, KEY, "include")))
    h.test_result("a mode change that has no effect is an error naming the row",
                  err is not None and "no effect" in err and "owner/repo: include" in err, repr(err))
    h.test_result("the invalid row is left for the human",
                  "owner/repo: include" in (root / "sources.yaml").read_text())


def t_commit_failure_restores_sources():
    root, _, _ = sandbox("restore", "exclude")
    before = (root / "sources.yaml").read_bytes()
    real_commit = profile._commit

    def boom(root_, paths, message):
        git(root_, "add", "--", *paths)
        raise profile.ProfileError("simulated commit failure")

    profile._commit = boom
    try:
        err = error_of(lambda: profile.set_source_mode(root, KEY, "include"))
    finally:
        profile._commit = real_commit
    h.test_result("a failed mode commit is reported", err is not None and "simulated" in err, repr(err))
    h.test_result("sources.yaml has its previous bytes", (root / "sources.yaml").read_bytes() == before)
    h.test_result("the work tree and index are clean", git(root, "status", "--porcelain") == "")


def t_unrecordable_path_changes_nothing():
    _, home, _ = sandbox("recordable")
    profile.set_profile_path(None)
    local = home / ".claude" / "principles.md"
    local.write_text("mine\n")
    bad = TMP / "recordable" / "notes #1"
    err = error_of(lambda: captured(lambda: cli._profile_setup(
        setup_args(path=str(bad), create=True, adopt=True))))
    h.test_result("an unrecordable path is refused", err is not None and "cannot be recorded" in err, repr(err))
    h.test_result("nothing is created or moved for it",
                  not bad.exists() and not local.is_symlink() and local.read_text() == "mine\n")


def t_blockers_are_all_reported_before_changes():
    root, home, config = sandbox("preflight")
    (root / "projects" / (KEY + ".md")).write_text("")
    (root / "projects" / "free.repo.md").write_text("")
    (home / ".claude" / "principles.md").write_text("mine\n")
    (config / (KEY + ".principles.md")).write_text("also mine\n")
    err = error_of(lambda: profile.apply_links(root))
    h.test_result("every blocker is listed at once",
                  err is not None and str(home / ".claude" / "principles.md") in err
                  and str(config / (KEY + ".principles.md")) in err, repr(err))
    h.test_result("the message names a runnable adopt command",
                  err is not None and "python3 -m scripts.flow3 profile setup --adopt --path" in err)
    h.test_result("a strict run changes no link", not (config / "free.repo.principles.md").is_symlink())


def t_relink_is_offline_and_warns():
    root, home, config = sandbox("relink")
    git(root, "remote", "add", "origin", "https://github.com/o/n")
    (root / "projects" / "free.repo.md").write_text("")
    local = home / ".claude" / "principles.md"
    local.write_text("mine\n")
    rc, out, err = captured(lambda: cli._profile_setup(setup_args(relink=True)))
    h.test_result("relink succeeds over a real file", rc == 0 and "real file" in err, repr((rc, out, err)))
    h.test_result("relink links everything else", (config / "free.repo.principles.md").is_symlink())
    h.test_result("relink leaves the real file", not local.is_symlink() and local.read_text() == "mine\n")
    h.test_result("relink never calls gh", not GH_LOG.exists())


def t_adopt_identical_content_commits():
    root, home, _ = sandbox("adopt-same")
    local = home / ".claude" / "principles.md"
    local.write_text("same\n")
    (root / "principles.md").write_text("same\n")
    profile.apply_links(root, adopt=True)
    h.test_result("identical adopt links the file", local.is_symlink())
    h.test_result("identical adopt commits the target", git(root, "show", "HEAD:principles.md") == "same")


def t_failed_adopt_keeps_the_file():
    root, home, _ = sandbox("adopt-fail")
    local = home / ".claude" / "principles.md"
    local.write_text("mine\n")
    real_copy = profile.shutil.copy2

    def partial(src, dst):
        Path(dst).write_text("mi")
        raise OSError("disk full")

    profile.shutil.copy2 = partial
    try:
        err = error_of(lambda: profile.apply_links(root, adopt=True))
    finally:
        profile.shutil.copy2 = real_copy
    h.test_result("a failed copy is reported", err is not None and "disk full" in err, repr(err))
    h.test_result("the local file survives", not local.is_symlink() and local.read_text() == "mine\n")
    h.test_result("no partial target or temp file is left",
                  (root / "principles.md").read_text() == "" and git(root, "status", "--porcelain") == "")


def t_evidence_folder_and_flat_leftovers():
    root, _, _ = sandbox("flat", "include")
    profile.add_principle(root, principle(), "project", KEY, evidence=evidence())
    new = root / "evidence" / KEY / (PID + ".md")
    flat = root / "evidence" / "P-old.md"
    flat.write_text("## 2026-01-01 old\nsource: %s\n\n> old\n" % KEY)
    found = [path for path, _ in profile.leftovers_for(root, KEY, "principles-only")]
    h.test_result("quotes go to the repo's folder", new.is_file())
    h.test_result("old flat evidence files are still listed", sorted(found) == sorted([flat, new]), repr(found))


def t_unreadable_evidence_is_listed():
    root, _, _ = sandbox("unreadable")
    bad = root / "evidence" / "P-bad.md"
    bad.write_bytes(b"## x\nsource: owner.repo\n\xff\n")
    found = profile.leftovers_for(root, KEY, "principles-only")
    h.test_result("an unreadable evidence file is listed, not skipped",
                  found == [(bad, "could not be read; check by hand")], repr(found))


def t_leftovers_ignore_key_case_and_split_the_link():
    root, _, config = sandbox("case", "include")
    profile.add_principle(root, principle(), "project", KEY)
    found = [path for path, _ in profile.leftovers_for(root, "Owner.Repo", "exclude")]
    h.test_result("project file and link are found whatever the key's case",
                  found == [root / "projects" / (KEY + ".md"), config / (KEY + ".principles.md")], repr(found))
    _, out, err = captured(lambda: cli._profile_mode(argparse.Namespace(
        mode="exclude", key=KEY, profcommand="mode")))
    link = str(config / (KEY + ".principles.md"))
    h.test_result("the local link is listed as not pushed", "local link (not pushed): %s" % link in out, out)
    h.test_result("the link is not called part of the profile", "still in the profile: %s" % link not in out)
    h.test_result("personal principles are flagged as untracked", "not tagged by source" in out, out)


def t_quote_not_stored_messages():
    for name, mode in (("quote-unset", None), ("quote-answered", "ask"), ("quote-po", "principles-only")):
        sandbox(name, None if mode == "ask" else mode)
        real = profile.add_principle
        if mode == "ask":
            def answering(*args, **kwargs):
                kwargs.update(interactive=True, ask=lambda prompt: "principles-only")
                return real(*args, **kwargs)
            profile.add_principle = answering
        args = argparse.Namespace(
            key=KEY, profcommand="add", id=PID, title="T", statement="S", spirit="P", revisit_if="R",
            scope="personal", quote="please keep the change as small as you can", session="s1", date=None)
        try:
            _, _, err = captured(lambda: cli._profile_add(args))
        finally:
            profile.add_principle = real
        h.test_result("%s: no advice to switch to include or remove and re-add" % name,
                      "mode include" not in err and "remove the principle" not in err, err)
        if mode is None:
            h.test_result("unset mode is left to the human", "human's decision" in err, err)
        else:
            h.test_result("%s: a recorded mode is reported as principles-only" % name,
                          "is principles-only" in err and "has no mode set" not in err, err)


def t_relative_personal_link_is_repointed():
    root, home, _ = sandbox("relative-link", "include")
    link = home / ".claude" / "principles.md"
    os.symlink(os.path.relpath(root / "principles.md", link.parent), link)
    result = profile.add_principle(root, principle(scope="personal"), "personal", KEY)
    h.test_result("a link into the profile does not block a personal add",
                  result.committed and os.readlink(link) == str(root / "principles.md"), repr(result))


def t_push_refuses_rewrite_with_space():
    root, _, _ = sandbox("rewrite")
    git(root, "config", "url./some where/mirror/.insteadOf", "https://github.com/")
    real = profile.remote_visibility
    profile.remote_visibility = lambda *a, **k: ("private", "https://github.com/o/n", "private")
    try:
        err = error_of(lambda: captured(lambda: profile.push(root)))
    finally:
        profile.remote_visibility = real
    h.test_result("a rewrite rule with a space in its base is refused",
                  err is not None and "rewrite rule" in err, repr(err))


def t_check_hints_match_the_drift():
    root, home, _ = sandbox("hints")
    (home / ".claude" / "principles.md").write_text("mine\n")
    hints = "\n".join(profile.check_hints())
    h.test_result("a real file is told to adopt, not just relink",
                  "setup --adopt" in hints and "to relink" not in hints, hints)


def main():
    t_invalid_row_makes_mode_fail()
    t_commit_failure_restores_sources()
    t_unrecordable_path_changes_nothing()
    t_blockers_are_all_reported_before_changes()
    t_relink_is_offline_and_warns()
    t_adopt_identical_content_commits()
    t_failed_adopt_keeps_the_file()
    t_evidence_folder_and_flat_leftovers()
    t_unreadable_evidence_is_listed()
    t_leftovers_ignore_key_case_and_split_the_link()
    t_quote_not_stored_messages()
    t_relative_personal_link_is_repointed()
    t_push_refuses_rewrite_with_space()
    t_check_hints_match_the_drift()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
