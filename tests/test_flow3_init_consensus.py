#!/usr/bin/env python3
"""`flow3 init --set` can set questions.consensus, questions.panel_stances and comments.trust_org_members (#707)."""

import _test_harness  # noqa: F401  (isolates direct runs)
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

TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")  # no personal git config leaks in
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, repoconfig  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402

h = Harness("Flow v3 init --set consensus keys")

CHECK = "check.full=true"
STANCES = "questions.panel_stances=true"
APPLY = "questions.consensus=apply"
NEEDS_STANCES = "apply needs questions.panel_stances"
APPLY_NOTICE = "questions.consensus is apply"


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_repo(name):
    """A fresh clone with no config and no detectable check, with an empty FLOW3_CONFIG_HOME of its own."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    cfg_home = TMP / (name + "-cfg")
    cfg_home.mkdir()
    os.environ["FLOW3_CONFIG_HOME"] = str(cfg_home)
    return clone


def init(repo, *sets, in_repo=False):
    """Run `flow3 init` with a non-tty stdin. Returns (rc, stdout, stderr)."""
    argv = ["init", "--repo-root", str(repo)] + (["--in-repo"] if in_repo else [])
    for item in sets:
        argv += ["--set", item]
    out, err = io.StringIO(), io.StringIO()
    saved = sys.stdin
    sys.stdin = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
    finally:
        sys.stdin = saved
    return rc, out.getvalue(), err.getvalue()


def stripped_lines(text):
    return [x.strip() for x in text.splitlines()]


def case(fn):
    """Run one behaviour; an exception fails it without hiding the others."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        h.test_result(fn.__name__, False, "%s: %s" % (type(exc).__name__, exc))


def check_apply_written(label, repo, sets):
    rc, out, err = init(repo, *sets)
    h.test_result("%s init exits 0" % label, rc == 0, out + err)
    c = repoconfig.load(repo)
    h.test_result("%s loads apply with panel stances from the outside file" % label,
                  c.source == "external" and c.questions_consensus == "apply"
                  and c.questions_panel_stances is True, str(c))


def t1_apply_with_stances():
    check_apply_written("T1", make_repo("t1"), [CHECK, STANCES, APPLY])


def t2_order_does_not_matter():
    check_apply_written("T2", make_repo("t2"), [CHECK, APPLY, STANCES])


def t3_apply_without_stances_is_refused():
    repo = make_repo("t3")
    rc, out, err = init(repo, CHECK, APPLY)
    h.test_result("T3 exits 1 naming panel_stances", rc == 1 and NEEDS_STANCES in err, out + err)
    h.test_result("T3 writes no file", not repoconfig.external_config_file(repo).exists())


def t4_apply_without_stances_or_check_is_refused():
    repo = make_repo("t4")
    rc, out, err = init(repo, APPLY)
    h.test_result("T4 exits 1 naming panel_stances", rc == 1 and NEEDS_STANCES in err, out + err)
    h.test_result("T4 writes no file", not repoconfig.external_config_file(repo).exists())


def t5_bad_consensus_values_are_refused():
    for name, value in (("on", "on"), ("empty", "")):
        repo = make_repo("t5" + name)
        rc, out, err = init(repo, CHECK, STANCES, "questions.consensus=" + value)
        h.test_result("T5 %s exits 1" % name, rc == 1 and "must be show or apply" in err, out + err)
        h.test_result("T5 %s writes no file" % name, not repoconfig.external_config_file(repo).exists())
        repo = make_repo("t5alone" + name)
        rc, out, err = init(repo, CHECK, "questions.consensus=" + value)
        h.test_result("T5 %s without panel_stances exits 1 and writes no file" % name,
                      rc == 1 and "must be show or apply" in err
                      and not repoconfig.external_config_file(repo).exists(), out + err)


def t6_defaults_to_show():
    repo = make_repo("t6")
    rc, out, err = init(repo, CHECK)
    h.test_result("T6 init exits 0", rc == 0, out + err)
    text = repoconfig.external_config_file(repo).read_text()
    c = repoconfig.load(repo)
    h.test_result("T6 writes consensus: show", "consensus: show" in stripped_lines(text), text)
    h.test_result("T6 loads show without stances",
                  c.questions_consensus == "show" and c.questions_panel_stances is False, str(c))
    repo = make_repo("t6stances")
    rc, out, err = init(repo, CHECK, STANCES)
    h.test_result("T6 panel_stances alone exits 0", rc == 0, out + err)
    c = repoconfig.load(repo)
    h.test_result("T6 panel_stances alone loads stances with show",
                  c.questions_panel_stances is True and c.questions_consensus == "show", str(c))


def t7_panel_stances_needs_a_boolean():
    repo = make_repo("t7")
    rc, out, err = init(repo, CHECK, "questions.panel_stances=maybe")
    h.test_result("T7 exits 1 asking for true or false", rc == 1 and "needs true or false" in err, out + err)


def t8_in_repo_apply_is_written_and_ignored():
    repo = make_repo("t8")
    rc, out, err = init(repo, CHECK, STANCES, APPLY, in_repo=True)
    h.test_result("T8 init --in-repo exits 0", rc == 0, out + err)
    text = (repo / repoconfig.CONFIG_RELPATH).read_text()
    h.test_result("T8 the repo file has consensus: apply", "consensus: apply" in stripped_lines(text), text)
    c = repoconfig.load(repo)
    h.test_result("T8 loads show and lists the ignored key",
                  c.questions_consensus == "show" and ("questions.consensus", "apply") in c.ignored, str(c))
    h.test_result("T8 NOTE names the ignored key", any(
        x.startswith("NOTE") and "cannot widen" in x and "questions.consensus" in x
        for x in out.splitlines()), out)
    apply_lines = [x for x in out.splitlines() if APPLY_NOTICE in x]
    h.test_result("T8 apply notice says it is ignored in an in-repo file", len(apply_lines) == 1
                  and "ignored in an in-repo file" in apply_lines[0], out)
    h.test_result("T8 does not claim init cannot set it", "cannot set questions.consensus" not in out, out)


def t9_apply_is_announced():
    rc, out, err = init(make_repo("t9apply"), CHECK, STANCES, APPLY)
    h.test_result("T9 apply is announced", rc == 0 and APPLY_NOTICE in out, out + err)
    h.test_result("T9 outside-file apply notice is not marked ignored", all(
        "ignored in an in-repo file" not in x for x in out.splitlines() if APPLY_NOTICE in x), out)
    rc, out, err = init(make_repo("t9show"), CHECK, STANCES, "questions.consensus=show")
    h.test_result("T9 show is not announced", rc == 0 and APPLY_NOTICE not in out, out + err)


def t10_trust_org_members():
    for value, expected in (("true", True), ("false", False)):
        repo = make_repo("t10" + value)
        rc, out, err = init(repo, CHECK, "comments.trust_org_members=" + value)
        h.test_result("T10 %s exits 0" % value, rc == 0, out + err)
        c = repoconfig.load(repo)
        h.test_result("T10 %s loads as given" % value, c.comments_trust_org_members is expected, str(c))


def t11_render_checks_consensus():
    values = {"check": {"full": "x"}, "questions": {"consensus": "apply"}}
    try:
        repoconfig.render(values)
        message = ""
    except ConfigError as exc:
        message = str(exc)
    h.test_result("T11 render refuses apply without stances", "panel_stances" in message, message)
    values["questions"]["panel_stances"] = True
    text = repoconfig.render(values)
    h.test_result("T11 render writes apply", "  consensus: apply" in text.splitlines(), text)
    h.test_result("T11 parse reads apply", repoconfig.parse(text).questions_consensus == "apply", text)


for fn in (t1_apply_with_stances, t2_order_does_not_matter, t3_apply_without_stances_is_refused,
           t4_apply_without_stances_or_check_is_refused, t5_bad_consensus_values_are_refused,
           t6_defaults_to_show, t7_panel_stances_needs_a_boolean, t8_in_repo_apply_is_written_and_ignored,
           t9_apply_is_announced, t10_trust_org_members, t11_render_checks_consensus):
    case(fn)

h.summarize_and_exit()
