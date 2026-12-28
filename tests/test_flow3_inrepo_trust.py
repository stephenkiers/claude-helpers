#!/usr/bin/env python3
"""A flow.yaml inside the repo may not widen trust (#709)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import dataclasses
import io
import os
import subprocess
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")  # no personal git config or principles file leaks in
(TMP / "userhome").mkdir()
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, config, repoconfig  # noqa: E402
from scripts.flow3.context import Ctx  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402

h = Harness("Flow v3 in-repo config trust")

BASE = 'provider: local\ncheck:\n  full: "true"\n'
WIDE = BASE + """questions:
  trust: normal
  epic_answers: apply
  confirm_plan: false
  file_signoff: false
  panel_stances: true
  consensus: apply
comments:
  trust_org_members: true
budget:
  soft_usd: %s
  hard_usd: %s
""" % (config.SOFT_BUDGET_USD * 10, config.HARD_BUDGET_USD * 10)
TRUST_ONLY = BASE + "questions:\n  trust: normal\n"
CONSENSUS = BASE + "questions:\n  panel_stances: true\n  consensus: apply\n"
IGNORED_KEYS = {"questions.trust", "questions.epic_answers", "questions.confirm_plan", "questions.consensus",
                "questions.file_signoff", "comments.trust_org_members", "budget.soft_usd", "budget.hard_usd"}


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_repo(name, in_repo=None, outside=None):
    """A clone with main pushed, an empty FLOW3_CONFIG_HOME of its own, and the given config files."""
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
    if in_repo is not None:
        path = clone / ".claude" / "flow.yaml"
        path.parent.mkdir()
        path.write_text(in_repo)
    if outside is not None:
        repoconfig.external_config_file(clone).write_text(outside)
    return clone


def case(fn):
    """Run one behaviour; an exception fails it without hiding the others."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        h.test_result(fn.__name__, False, "%s: %s" % (type(exc).__name__, exc))


def raises_config(repo, needle):
    try:
        repoconfig.load(repo)
    except ConfigError as exc:
        return needle in str(exc)
    return False


def t1_in_repo_widening_is_clamped():
    repo = make_repo("t1", in_repo=WIDE)
    c = repoconfig.load(repo)
    h.test_result("T1 widened values are clamped",
                  c.questions_trust == "low" and c.questions_epic_answers == "suggest"
                  and c.questions_confirm_plan is True and c.questions_consensus == "show"
                  and c.questions_file_signoff is True
                  and c.comments_trust_org_members is False, str(c))
    h.test_result("T1 budgets are capped at the defaults",
                  c.soft_usd == config.SOFT_BUDGET_USD and c.hard_usd == config.HARD_BUDGET_USD, str(c))
    h.test_result("T1 source is in_repo",
                  c.source == "in_repo" and repoconfig.config_source(repo) == "in_repo", c.source)
    ignored = dict(c.ignored)
    h.test_result("T1 ignored names all eight keys",
                  len(c.ignored) == 8 and set(ignored) == IGNORED_KEYS, str(c.ignored))
    h.test_result("T1 ignored carries the requested values",
                  ignored.get("questions.trust") == "normal" and ignored.get("questions.epic_answers") == "apply"
                  and ignored.get("questions.confirm_plan") == "false"
                  and ignored.get("questions.file_signoff") == "false"
                  and ignored.get("questions.consensus") == "apply"
                  and ignored.get("comments.trust_org_members") == "true", str(c.ignored))


def as_written(c):
    return (c.questions_trust == "normal" and c.questions_epic_answers == "apply"
            and c.questions_confirm_plan is False and c.questions_file_signoff is False and c.questions_panel_stances is True
            and c.questions_consensus == "apply" and c.comments_trust_org_members is True
            and c.soft_usd == config.SOFT_BUDGET_USD * 10 and c.hard_usd == config.HARD_BUDGET_USD * 10
            and c.source == "external" and c.ignored == ())


def t2_outside_file_is_not_clamped():
    repo = make_repo("t2", outside=WIDE)
    c = repoconfig.load(repo)
    h.test_result("T2 outside file loads as written", as_written(c), str(c))
    both = make_repo("t2both", in_repo=TRUST_ONLY, outside=WIDE)
    c = repoconfig.load(both)
    h.test_result("T2 with both files the outside one wins unclamped",
                  as_written(c) and repoconfig.config_source(both) == "external", str(c))


def t3_safe_in_repo_values_are_kept():
    soft, hard = config.SOFT_BUDGET_USD / 2, config.HARD_BUDGET_USD / 2
    text = BASE + ("questions:\n  trust: low\n  consensus: show\n  epic_answers: \"off\"\n"
                   "budget:\n  soft_usd: %s\n  hard_usd: %s\n" % (soft, hard))
    c = repoconfig.load(make_repo("t3", in_repo=text))
    h.test_result("T3 safe in-repo values are unchanged",
                  c.questions_trust == "low" and c.questions_consensus == "show"
                  and c.questions_epic_answers == "off" and c.soft_usd == soft and c.hard_usd == hard
                  and c.source == "in_repo" and c.ignored == (), str(c))


def t4_invalid_in_repo_still_raises():
    repo = make_repo("t4", in_repo=BASE + "questions:\n  consensus: apply\n")
    h.test_result("T4 consensus apply without panel_stances raises", raises_config(repo, "consensus"))
    repo = make_repo("t4yaml", in_repo="check: [unclosed\n")
    h.test_result("T4 invalid YAML raises", raises_config(repo, "YAML"))


def t5_every_field_is_classified():
    widening, other = set(repoconfig.TRUST_WIDENING), set(repoconfig.NOT_WIDENING)
    names = {f.name for f in dataclasses.fields(repoconfig.RepoConfig)}
    h.test_result("T5 the two sets are disjoint", not (widening & other), str(widening & other))
    h.test_result("T5 the two sets cover every field", widening | other | {"source", "ignored"} == names,
                  str(names ^ (widening | other | {"source", "ignored"})))


def t6_doctor_warns_loudly():
    repo = make_repo("t6", in_repo=CONSENSUS)
    report = repoconfig.doctor(repo)
    text = "\n".join(report.lines)
    outside = str(repoconfig.external_config_file(repo))
    h.test_result("T6 doctor passes", report.ok, text)
    h.test_result("T6 header warning", any(
        x.startswith("WARN in-repo config: 1 trust-widening key(s) ignored") for x in report.lines), text)
    h.test_result("T6 per-key warning names the outside path", any(
        x.startswith("WARN ignored questions.consensus: apply") and outside in x for x in report.lines), text)
    h.test_result("T6 commands and protected_paths warning", any(
        x.startswith("WARN") and "commands" in x and "protected_paths" in x and ".claude/flow.yaml" in x
        for x in report.lines), text)
    h.test_result("T6 no consensus-is-apply note", "questions.consensus is apply" not in text, text)


def t7_doctor_is_quiet_with_outside_config():
    repo = make_repo("t7", in_repo=CONSENSUS, outside=CONSENSUS)
    report = repoconfig.doctor(repo)
    text = "\n".join(report.lines)
    h.test_result("T7 no in-repo warnings", report.ok and not any(
        x.startswith(("WARN in-repo config", "WARN ignored")) for x in report.lines), text)
    # config_source is part of the change; without it this control would pass before anything is built
    h.test_result("T7 source is external", repoconfig.config_source(repo) == "external")


def t8_source_is_decided_by_the_file_existing():
    repo = make_repo("t8", in_repo=WIDE, outside=BASE)
    c = repoconfig.load(repo)
    h.test_result("T8 an outside file without the keys gives external defaults",
                  c.source == "external" and c.ignored == () and c.questions_trust == "low"
                  and c.questions_epic_answers == "suggest" and c.questions_confirm_plan is True
                  and c.questions_file_signoff is True
                  and c.questions_consensus == "show" and c.comments_trust_org_members is False
                  and c.soft_usd == config.SOFT_BUDGET_USD and c.hard_usd == config.HARD_BUDGET_USD, str(c))


def t9_config_and_principles_are_always_protected():
    repo = make_repo("t9", in_repo=BASE + "protected_paths: []\nprinciples: docs/p.md\n")
    cfg = repoconfig.load(repo)
    flow = FlowDir.create("t9", 1, "Ticket t9", repo)
    paths = work.protected_paths(Ctx(flow=flow, cfg=cfg, repo_root=repo, provider=None))
    h.test_result("T9 flow.yaml and principles are protected",
                  paths[:2] == [".claude/flow.yaml", "docs/p.md"], str(paths))


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def t10_init_in_repo_notes_widening_keys():
    def notes(text):
        return [x for x in text.splitlines() if x.startswith("NOTE") and "questions.trust" in x]

    sets = ["--set", "check.full=true", "--set", "questions.trust=normal"]
    repo = make_repo("t10")
    outside = str(repoconfig.external_config_file(repo))
    rc, out, err = run_cli(["init", "--in-repo", "--repo-root", str(repo)] + sets)
    h.test_result("T10 init --in-repo notes the key and the outside path",
                  rc == 0 and any(outside in x for x in notes(out)), out + err)
    plain = make_repo("t10plain")
    rc, out, err = run_cli(["init", "--repo-root", str(plain)] + sets)
    h.test_result("T10 plain init has no such note", rc == 0 and not notes(out), out + err)


def t11_saving_a_tests_command_keeps_the_file():
    repo = make_repo("t11", in_repo=BASE + "questions:\n  trust: normal\n  panel_stances: true\n"
                                           "  consensus: apply\n")
    repoconfig.save_tests_command(repo, "*.py", "pytest {files}")
    text = (repo / ".claude" / "flow.yaml").read_text()
    lines = [x.strip() for x in text.splitlines()]
    h.test_result("T11 the widening lines stay in the file",
                  "trust: normal" in lines and "consensus: apply" in lines and "pytest {files}" in text, text)
    # the loaded config is still clamped
    h.test_result("T11 the saved file still loads clamped", repoconfig.load(repo).questions_trust == "low")


def start_and_record(repo):
    """Run cmd_run with the real start stubbed. Returns (stderr at start time, all stderr)."""
    err, seen = io.StringIO(), []

    def record(*args, **kwargs):
        seen.append(err.getvalue())
        return "f1"

    class StubFlowDir:
        create = staticmethod(record)

    saved = (cli.FlowDir, cli._drive)
    cli.FlowDir = StubFlowDir
    cli._drive = lambda *a, **k: 0
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            args = cli._parser().parse_args(["run", "7", "--title", "t", "--repo-root", str(repo)])
            cli.cmd_run(args, {}, lambda flow: None)
    finally:
        cli.FlowDir, cli._drive = saved
    if len(seen) != 1:
        raise AssertionError("expected one start, got %d" % len(seen))
    return seen[0], err.getvalue()


def t12_run_warns_first():
    repo = make_repo("t12run", in_repo=TRUST_ONLY)
    report = repoconfig.doctor(repo)
    h.test_result("T12 run setup: doctor passed", report.ok, "\n".join(report.lines))
    before, _ = start_and_record(repo)
    h.test_result("T12 run warns on stderr before starting",
                  "WARN in-repo config: 1 trust-widening key(s) ignored" in before
                  and "WARN ignored questions.trust: normal" in before, before)
    quiet = make_repo("t12quietrun", in_repo=TRUST_ONLY, outside=TRUST_ONLY)
    repoconfig.doctor(quiet)
    _, err = start_and_record(quiet)
    # config_source keeps this control from passing before the change exists
    h.test_result("T12 run prints no WARN with an outside config",
                  repoconfig.config_source(quiet) == "external" and "WARN" not in err, err)


def resume_and_record(repo):
    """Run cmd_resume on a stub flow with the real drive stubbed. Returns stderr at drive time."""
    err, seen = io.StringIO(), []

    class StubFlow:
        def get(self, key, default=None):
            return str(repo) if key == "repo_root" else default

        def flow_state(self):
            return types.SimpleNamespace(stage="plan", status="stopped")

        def event(self, kind, **data):
            pass

    def drive(*args, **kwargs):
        seen.append(err.getvalue())
        return 0

    saved = (cli._find, cli._drive, cli.engine.resume_refusal)
    cli._find = lambda args, issue: StubFlow()
    cli._drive = drive
    cli.engine.resume_refusal = lambda flow, event, build_ctx: (None, None)
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            args = cli._parser().parse_args(["resume", "7", "--repo-root", str(repo)])
            cli.cmd_resume(args, {}, lambda flow: None)
    finally:
        cli._find, cli._drive, cli.engine.resume_refusal = saved
    if len(seen) != 1:
        raise AssertionError("expected one drive, got %d" % len(seen))
    return seen[0]


def t13_resume_warns_first():
    # #922 r4-18: resume reads the config again, so widening keys the in-repo file asks for are lowered again.
    repo = make_repo("t13resume", in_repo=WIDE)
    before = resume_and_record(repo)
    h.test_result("T13 resume warns on stderr before driving",
                  "trust-widening key(s) ignored" in before and "WARN ignored budget.hard_usd" in before, before)
    quiet = make_repo("t13quietresume", in_repo=WIDE, outside=WIDE)
    before = resume_and_record(quiet)
    h.test_result("T13 resume prints no WARN with an outside config",
                  repoconfig.config_source(quiet) == "external" and "WARN" not in before, before)


for fn in (t1_in_repo_widening_is_clamped, t2_outside_file_is_not_clamped, t3_safe_in_repo_values_are_kept,
           t4_invalid_in_repo_still_raises, t5_every_field_is_classified, t6_doctor_warns_loudly,
           t7_doctor_is_quiet_with_outside_config, t8_source_is_decided_by_the_file_existing,
           t9_config_and_principles_are_always_protected, t10_init_in_repo_notes_widening_keys,
           t11_saving_a_tests_command_keeps_the_file, t12_run_warns_first, t13_resume_warns_first):
    case(fn)

h.summarize_and_exit()
