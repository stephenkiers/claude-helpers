#!/usr/bin/env python3

import _test_harness  # noqa: F401  (isolates direct runs)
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
os.environ.pop("FLOW3_CONFIG_HOME", None)  # this suite checks the default location; run_all pins it
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT", None)  # run_all pins it to 0; this suite asserts doctor's default and flow.yaml limit notes

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, files=None):
    """A bare origin plus a clone with main pushed. Returns (clone, origin)."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    seeded_repo(TMP, origin, clone, files or {"README.md": "hi\n"}, set_head=True)
    return clone, origin


def commit_push(clone, rel, text, msg, branch="main"):
    p = clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", msg], clone)
    sh(["git", "push", "-q", "origin", "HEAD:" + branch], clone)
    return sh(["git", "rev-parse", "HEAD"], clone)

import json  # noqa: E402

from scripts.flow3 import config, repoconfig  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402
from scripts.workflow import check_queue, repo_identity  # noqa: E402

h = Harness("Flow v3 repoconfig")


def raises(text, needle):
    try:
        repoconfig.parse(text)
    except ConfigError as exc:
        return needle in str(exc)
    return False


# defaults
cfg = repoconfig.parse("check:\n  full: just check\n")
h.test_result("defaults", cfg.base == "main" and cfg.provider == "github" and cfg.install is None
              and cfg.check_fast == "just check" and cfg.check_timeout_secs == 900
              and cfg.merge_method == "squash" and cfg.merge_command is None
              and cfg.pre_merge == () and cfg.post_merge == () and cfg.protected_paths == ()
              and cfg.principles == "docs/principles.md" and cfg.models == {}
              and cfg.soft_usd == config.SOFT_BUDGET_USD and cfg.hard_usd == config.HARD_BUDGET_USD, str(cfg))
full = repoconfig.parse("""
base: develop
provider: local
install: npm ci
check: {fast: npm run lint, full: npm test, timeout_secs: 60}
merge:
  method: command
  command: just merge {pr}
  pre_merge: [a, b]
  post_merge: [c]
protected_paths: [db/migrations/, package-lock.json]
principles: docs/p.md
budget: {soft_usd: 5, hard_usd: 9.5}
models: {"*": haiku, reviewer: opus}
""")
h.test_result("all keys parsed", full.base == "develop" and full.provider == "local"
              and full.install == "npm ci" and full.check_fast == "npm run lint"
              and full.check_full == "npm test" and full.check_timeout_secs == 60
              and full.merge_method == "command" and full.merge_command == "just merge {pr}"
              and full.pre_merge == ("a", "b") and full.post_merge == ("c",)
              and full.protected_paths == ("db/migrations/", "package-lock.json")
              and full.principles == "docs/p.md" and full.soft_usd == 5 and full.hard_usd == 9.5
              and full.models == {"*": "haiku", "reviewer": "opus"}, str(full))

# errors name the key
h.test_result("missing check.full", raises("base: main\n", "check.full"))
h.test_result("missing check.full (empty check)", raises("check: {}\n", "check.full"))
h.test_result("unknown top-level key", raises("check: {full: x}\nbogus: 1\n", "bogus"))
h.test_result("unknown nested key (check)", raises("check: {full: x, slow: y}\n", "check.slow"))
h.test_result("unknown nested key (merge)", raises("check: {full: x}\nmerge: {how: y}\n", "merge.how"))
h.test_result("unknown nested key (budget)", raises("check: {full: x}\nbudget: {max: 1}\n", "budget.max"))
h.test_result("wrong type: base", raises("base: [a]\ncheck: {full: x}\n", "base"))
h.test_result("wrong type: timeout", raises("check: {full: x, timeout_secs: soon}\n", "check.timeout_secs"))
h.test_result("wrong type: commit_hooks", raises("check: {full: x}\ncommit_hooks: never\n", "commit_hooks"))
h.test_result("wrong type: format", raises("check: {full: x}\nformat: [a]\n", "format"))
h.test_result("wrong type: check.base", raises("check: {full: x, base: sometimes}\n", "check.base"))
h.test_result("wrong type: timeout bool", raises("check: {full: x, timeout_secs: true}\n", "check.timeout_secs"))
h.test_result("budget.hard_usd .nan is rejected", raises("check: {full: x}\nbudget: {hard_usd: .nan}\n", "budget.hard_usd"))
h.test_result("budget.soft_usd .nan is rejected", raises("check: {full: x}\nbudget: {soft_usd: .nan}\n", "budget.soft_usd"))
h.test_result("budget.hard_usd .inf is rejected", raises("check: {full: x}\nbudget: {hard_usd: .inf}\n", "budget.hard_usd"))

# check.per_unit and check.confirm_red (#571)
h.test_result("check.per_unit defaults off and check.confirm_red defaults to auto (#983)",
              cfg.check_per_unit is False and cfg.check_confirm_red == "auto")
CONFIRM_VALUES = [("true", True), ("false", False), ("auto", "auto")]
h.test_result("check.confirm_red accepts true, false and auto",
              all(repoconfig.parse("check: {full: x, confirm_red: %s}\n" % text).check_confirm_red == want
                  and type(repoconfig.parse("check: {full: x, confirm_red: %s}\n" % text).check_confirm_red) is type(want)
                  for text, want in CONFIRM_VALUES))
h.test_result("check.confirm_red rejects other words", all(raises("check: {full: x, confirm_red: %s}\n" % v, "check.confirm_red")
                                                             for v in ("always", "Auto", "'yes-ish'")))
knobs = repoconfig.parse("check: {full: x, per_unit: true, confirm_red: false}\n")
h.test_result("check.per_unit and check.confirm_red parse", knobs.check_per_unit is True and knobs.check_confirm_red is False)
h.test_result("wrong type: check.per_unit", raises("check: {full: x, per_unit: often}\n", "check.per_unit"))
h.test_result("wrong type: check.confirm_red", raises("check: {full: x, confirm_red: 1}\n", "check.confirm_red"))
plain = repoconfig.render({"check": {"full": "just check"}})
h.test_result("the template explains both keys and sets neither by default",
              "# per_unit: true" in plain and "# confirm_red: auto (default)" in plain
              and repoconfig.parse(plain).check_per_unit is False and repoconfig.parse(plain).check_confirm_red == "auto", plain)
set_ = repoconfig.parse(repoconfig.render({"check": {"full": "just check", "per_unit": True, "confirm_red": False}}))
h.test_result("render keeps per_unit and confirm_red when they are set",
              set_.check_per_unit is True and set_.check_confirm_red is False)
h.test_result("render keeps confirm_red: true, no longer the default",
              repoconfig.parse(repoconfig.render({"check": {"full": "x", "confirm_red": True}})).check_confirm_red is True)
# check.max_concurrent
h.test_result("check.max_concurrent defaults to no limit",
              repoconfig.parse("check: {full: x}\n").check_max_concurrent is None)
h.test_result("check.max_concurrent parses", repoconfig.parse("check: {full: x, max_concurrent: 2}\n")
              .check_max_concurrent == 2)
for bad in ("0", "-1", "true", "two", "1.5"):
    h.test_result("bad check.max_concurrent: %s" % bad,
                  raises("check: {full: x, max_concurrent: %s}\n" % bad, "check.max_concurrent"))
h.test_result("the template explains max_concurrent and keeps it unset",
              "# max_concurrent:" in plain and repoconfig.parse(plain).check_max_concurrent is None)
h.test_result("render keeps max_concurrent when it is set",
              repoconfig.parse(repoconfig.render({"check": {"full": "just check", "max_concurrent": 1}}))
              .check_max_concurrent == 1)
# check.max_concurrent_short (#983): the short lane's limit
h.test_result("check.max_concurrent_short defaults to unset",
              repoconfig.parse("check: {full: x}\n").check_max_concurrent_short is None)
h.test_result("check.max_concurrent_short parses", repoconfig.parse("check: {full: x, max_concurrent_short: 3}\n")
              .check_max_concurrent_short == 3)
for bad in ("0", "-1", "true", "two", "1.5"):
    h.test_result("bad check.max_concurrent_short: %s" % bad,
                  raises("check: {full: x, max_concurrent_short: %s}\n" % bad, "check.max_concurrent_short"))
h.test_result("render keeps max_concurrent_short when it is set",
              repoconfig.parse(repoconfig.render({"check": {"full": "just check", "max_concurrent_short": 4}}))
              .check_max_concurrent_short == 4)
# plan.split_over_units (#944): the plan size above which a split is offered; 0 is off
h.test_result("plan.split_over_units defaults to 5",
              repoconfig.parse("check: {full: x}\n").plan_split_over_units == 5)
for text, want in (("7", 7), ("0", 0), ("1", 1)):
    h.test_result("plan.split_over_units parses %s" % text,
                  repoconfig.parse("check: {full: x}\nplan: {split_over_units: %s}\n" % text)
                  .plan_split_over_units == want)
for bad in ("-1", "true", "five", "2.5", "[3]"):
    h.test_result("bad plan.split_over_units: %s" % bad,
                  raises("check: {full: x}\nplan: {split_over_units: %s}\n" % bad, "plan.split_over_units"))
h.test_result("unknown key under plan is refused",
              raises("check: {full: x}\nplan: {split_over: 3}\n", "unknown key plan.split_over"))
h.test_result("plan not a mapping is refused", raises("check: {full: x}\nplan: 5\n", "plan: expected a mapping"))
h.test_result("wrong type: protected_paths", raises("check: {full: x}\nprotected_paths: a\n", "protected_paths"))
h.test_result("wrong type: check not a mapping", raises("check: just check\n", "check"))
h.test_result("wrong type: budget", raises("check: {full: x}\nbudget: {soft_usd: lots}\n", "budget.soft_usd"))
h.test_result("budget soft above hard", raises("check: {full: x}\nbudget: {soft_usd: 9, hard_usd: 1}\n", "budget.soft_usd"))
h.test_result("bad provider", raises("check: {full: x}\nprovider: gitlab\n", "provider"))
h.test_result("bad merge method", raises("check: {full: x}\nmerge: {method: rebase}\n", "merge.method"))
h.test_result("command method needs command", raises("check: {full: x}\nmerge: {method: command}\n", "merge.command"))
h.test_result("bad model", raises("check: {full: x}\nmodels: {reviewer: gpt}\n", "models.reviewer"))
h.test_result("unknown model role", raises("check: {full: x}\nmodels: {wizard: opus}\n", "models.wizard"))
h.test_result("not a mapping", raises("- a\n- b\n", "mapping"))
h.test_result("invalid yaml", raises("check: [unclosed\n", "YAML"))
h.test_result("empty file", raises("", "check.full"))

# render / parse round trip
vals = {"base": "main", "provider": "local", "install": "npm ci",
        "check": {"fast": "just check-minimum", "full": "just check"}}
rt = repoconfig.parse(repoconfig.render(vals))
h.test_result("render round trip", rt.base == "main" and rt.provider == "local" and rt.install == "npm ci"
              and rt.check_fast == "just check-minimum" and rt.check_full == "just check", str(rt))
rich = {"base": 'we"ird', "provider": "github", "check": {"full": "make check && echo 'x: y'"},
        "merge": {"method": "command", "command": "just merge {pr}", "pre_merge": ["a b"], "post_merge": ["c"]},
        "protected_paths": ["db/"], "models": {"*": "haiku"}, "budget": {"soft_usd": 3, "hard_usd": 7}}
rt2 = repoconfig.parse(repoconfig.render(rich))
h.test_result("render round trip with quoting and every section",
              rt2.base == 'we"ird' and rt2.check_full == "make check && echo 'x: y'"
              and rt2.merge_command == "just merge {pr}" and rt2.pre_merge == ("a b",)
              and rt2.protected_paths == ("db/",) and rt2.models == {"*": "haiku"} and rt2.hard_usd == 7, str(rt2))
text = repoconfig.render(vals)
h.test_result("render is commented", text.count("#") >= 3)
h.test_result("render states the intended check shape",
              "fast = static checks only" in text and "full = the whole suite, run once at the merge gate" in text, text)
h.test_result("render without a check command is rejected by parse", raises(repoconfig.render({"base": "main"}), "check.full"))

# detect
jf, _ = make_repo("justy", {"justfile": "check:\n    echo ok\n\ncheck-minimum:\n    echo fast\n",
                            "requirements.txt": "x\n"})
d = repoconfig.detect(jf)
h.test_result("detect justfile", d["check"] == {"full": "just check", "fast": "just check-minimum"}
              and d["base"] == "main" and d["install"] == "pip install -r requirements.txt"
              and d["provider"] == "local", str(d))
jf2, _ = make_repo("justy2", {"justfile": "check:\n    echo ok\n"})
h.test_result("detect justfile without check-minimum", repoconfig.detect(jf2)["check"]["fast"] == "just check")
pk, _ = make_repo("pkg", {"package.json": json.dumps({"scripts": {"test": "jest"}}), "package-lock.json": "{}"})
d = repoconfig.detect(pk)
h.test_result("detect package.json test", d["check"]["full"] == "npm run test" and d["install"] == "npm ci", str(d))
pk2, _ = make_repo("pkg2", {"package.json": json.dumps({"scripts": {"test": "jest", "check": "tsc"}})})
h.test_result("detect prefers scripts.check", repoconfig.detect(pk2)["check"]["full"] == "npm run check")
mk, _ = make_repo("mk", {"Makefile": "test:\n\techo\n"})
h.test_result("detect Makefile", repoconfig.detect(mk)["check"]["full"] == "make test")
jstatic, _ = make_repo("justy-static", {"justfile": "check:\n    echo ok\n\nlint:\n    echo l\n\ntypecheck:\n    echo t\n"})
h.test_result("detect justfile with lint and typecheck proposes a static fast",
              repoconfig.detect(jstatic)["check"] == {"full": "just check", "fast": "just lint && just typecheck"},
              str(repoconfig.detect(jstatic)["check"]))
h.test_result("detect justfile with only check is unchanged",
              repoconfig.detect(jf2)["check"] == {"full": "just check", "fast": "just check"})
pk3, _ = make_repo("pkg3", {"package.json": json.dumps({"scripts": {"test": "jest", "lint": "eslint ."}})})
h.test_result("detect package.json lint proposes npm run lint as fast",
              repoconfig.detect(pk3)["check"] == {"full": "npm run test", "fast": "npm run lint"},
              str(repoconfig.detect(pk3)["check"]))
mk2, _ = make_repo("mk2", {"Makefile": "test:\n\techo\nlint:\n\techo\n"})
h.test_result("detect Makefile lint proposes make lint as fast",
              repoconfig.detect(mk2)["check"] == {"full": "make test", "fast": "make lint"},
              str(repoconfig.detect(mk2)["check"]))
h.test_result("detect Makefile without lint keeps fast equal to full",
              repoconfig.detect(mk)["check"]["fast"] == "make test")
nothing, _ = make_repo("nothing")
h.test_result("detect nothing", repoconfig.detect(nothing)["check"] == {} and repoconfig.detect(nothing)["install"] is None)
sh(["git", "remote", "set-url", "origin", "git@github.com:acme/widgets.git"], nothing)
h.test_result("detect github provider", repoconfig.detect(nothing)["provider"] == "github")

# repo_name
h.test_result("repo_name from origin URL", repoconfig.repo_name(nothing) == "widgets")
sh(["git", "remote", "set-url", "origin", "https://github.com/acme/other-thing.git/"], nothing)
h.test_result("repo_name strips .git and trailing slash", repoconfig.repo_name(nothing) == "other-thing")
plain = TMP / "my repo!"
plain.mkdir()
sh(["git", "init", "-q", str(plain)], TMP)
h.test_result("repo_name falls back to a safe directory name", repoconfig.repo_name(plain) == "my-repo", repoconfig.repo_name(plain))
sh(["git", "remote", "add", "origin", "https://x.example/a/..git"], plain)
h.test_result("repo_name is always one safe component", "/" not in repoconfig.repo_name(plain)
              and repoconfig.repo_name(plain) not in ("", ".", ".."))

# check.tests and questions.trust
BASE_YAML = 'provider: local\ncheck:\n  full: "true"\n'
t = repoconfig.parse(BASE_YAML)
h.test_result("check.tests defaults to None and questions.trust to low", t.check_tests is None and t.questions_trust == "low")
t = repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests: "pytest {files}"\nquestions:\n  trust: normal\n')
h.test_result("check.tests and questions.trust parse", t.check_tests == "pytest {files}" and t.questions_trust == "normal")
h.test_result("check.tests without {files} is rejected",
              raises('provider: local\ncheck:\n  full: "true"\n  tests: "pytest"\n', "check.tests"))
h.test_result("questions.trust must be low or normal", raises(BASE_YAML + "questions:\n  trust: high\n", "questions.trust"))
h.test_result("an unknown questions key is rejected", raises(BASE_YAML + "questions:\n  mode: x\n", "questions"))
text = repoconfig.render({"check": {"full": "just check", "tests": "pytest -q {files}"}, "questions": {"trust": "normal"}})
rt = repoconfig.parse(text)
h.test_result("template round trip keeps check.tests and questions.trust",
              rt.check_tests == "pytest -q {files}" and rt.questions_trust == "normal", text)
text = repoconfig.render({"check": {"full": "just check"}})
rt = repoconfig.parse(text)
h.test_result("template without tests: commented example, trust low",
              rt.check_tests is None and rt.questions_trust == "low" and "# tests:" in text and "trust: \"low\"" in text
              and "a ticket with test files stops until it is set" in text, text)

# doctor
def write_cfg(repo, check, extra=""):
    p = repo / ".claude" / "flow.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('provider: local\ncheck:\n  full: "%s"\n%s' % (check, extra))
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "cfg"], repo)
    sh(["git", "push", "-q", "origin", "main"], repo)


green, _ = make_repo("green", {"ok.txt": "yes\n"})
write_cfg(green, "test -f ok.txt && echo green", 'install: "echo installing"\n')
rep = repoconfig.doctor(green)
h.test_result("doctor passes on a green repo", rep.ok, "\n".join(rep.lines))
h.test_result("doctor reports each step", any("install" in x for x in rep.lines)
              and any("skip checks" in x for x in rep.lines) and any("base" in x for x in rep.lines), str(rep.lines))
h.test_result("doctor warns when fast and full are the same command",
              any(x.startswith("note check.fast") for x in rep.lines), str(rep.lines))
h.test_result("doctor says what check.confirm_red auto does when the one command is also the full check",
              any("check.confirm_red is auto" in x and "names no failed test" in x for x in rep.lines)
              and not any("check.confirm_red: false" in x for x in rep.lines)
              and not any("check.per_unit is on" in x for x in rep.lines), str(rep.lines))
always, _ = make_repo("always-confirm", {"ok.txt": "yes\n"})
write_cfg(always, "test -f ok.txt && echo green", "  confirm_red: true\n")
arep = repoconfig.doctor(always)
h.test_result("doctor keeps its advice for check.confirm_red: true",
              any("check.confirm_red: false" in x for x in arep.lines)
              and not any("check.confirm_red is auto" in x for x in arep.lines), str(arep.lines))
h.test_result("check.base defaults to false and parses true",
              repoconfig.load(green).check_base is False)
h.test_result("doctor notes the default limit 1 when check.max_concurrent is unset",
              any(x == "note check limit is 1 (from default)" for x in rep.lines)
              and not any("check.max_concurrent is" in x for x in rep.lines)
              and ("note per-repo limit file: %s (not present)" % check_queue.repo_limit_file(green)) in rep.lines,
              str(rep.lines))
cap = green / ".claude" / "flow.yaml"
cap.write_text(cap.read_text().replace("  full:", "  max_concurrent: 2\n  full:"))
sh(["git", "add", "-A"], green)
sh(["git", "commit", "-q", "-m", "cap"], green)
sh(["git", "push", "-q", "origin", "main"], green)
rep_cap = repoconfig.doctor(green)
h.test_result("doctor notes check.max_concurrent 2 from flow.yaml when it is set",
              rep_cap.ok and any("check.max_concurrent is 2" in x for x in rep_cap.lines)
              and any(x == "note check limit is 2 (from flow.yaml)" for x in rep_cap.lines)
              and not any("(from default)" in x for x in rep_cap.lines), str(rep_cap.lines))
name = repoconfig.repo_name(green)
doc_json = Path(os.environ["FLOW3_HOME"]) / name / "doctor.json"
h.test_result("doctor writes doctor.json", doc_json.exists()
              and set(json.loads(doc_json.read_text())) == {"config_hash", "base_sha", "ts"})
h.test_result("doctor_passed after a pass", repoconfig.doctor_passed(green))
h.test_result("doctor leaves no extra worktree", len(sh(["git", "worktree", "list"], green).splitlines()) == 1)
write_cfg(green, "test -f ok.txt && echo changed")
h.test_result("doctor_passed flips false when flow.yaml changes", not repoconfig.doctor_passed(green))
repoconfig.doctor(green)
h.test_result("doctor_passed true again after re-running doctor", repoconfig.doctor_passed(green))

# doctor notes a check.fast that runs a test suite
def shape_notes(name, full, fast=None):
    repo, _ = make_repo(name, {"ok.txt": "yes\n"})
    write_cfg(repo, full, '  fast: "%s"\n' % fast if fast else "")
    rep = repoconfig.doctor(repo)
    return rep.ok, [x for x in rep.lines if "looks like it runs a test suite" in x], \
        [x for x in rep.lines if "same command as check.full" in x]


ok_t, suite, same = shape_notes("shape-pytest", "just check", "pytest -q")
h.test_result("doctor notes a check.fast that runs a test suite",
              ok_t and len(suite) == 1 and "pytest -q" in suite[0] and "check.tests" in suite[0] and not same,
              str(suite))
ok_s, suite, same = shape_notes("shape-ruff", "just check", "ruff check .")
h.test_result("doctor has no test-suite note for a static check.fast", ok_s and not suite and not same, str(suite))
ok_e, suite, same = shape_notes("shape-same", "pytest -q")
h.test_result("doctor gives only the same-command note when check.fast equals check.full",
              ok_e and not suite and len(same) == 1, str(suite + same))

# the flow.yaml kept outside the repo
h.test_result("repo_key is owner.name from the origin URL", repoconfig.repo_key(nothing) == "acme.other-thing",
              repoconfig.repo_key(nothing))
noremote = TMP / "noremote"
noremote.mkdir()
sh(["git", "init", "-q", str(noremote)], TMP)
h.test_result("repo_key falls back to the directory name without a remote",
              repoconfig.repo_key(noremote) == "noremote", repoconfig.repo_key(noremote))
ext = repoconfig.external_config_file(green)
h.test_result("the outside file sits beside the state root, named for the repo",
              ext.parent == Path(os.environ["FLOW3_HOME"]).parent / "claude-helpers"
              and ext.name == repoconfig.repo_key(green) + ".flow.yaml", str(ext))
h.test_result("without an outside file the repo's own flow.yaml is in force",
              repoconfig.config_file(green) == green / ".claude" / "flow.yaml")
ext.parent.mkdir(parents=True, exist_ok=True)
ext.write_text('provider: local\ncheck:\n  full: "echo outside"\n')
h.test_result("an outside flow.yaml wins whole over the repo's own",
              repoconfig.config_file(green) == ext and repoconfig.load(green).check_full == "echo outside"
              and not repoconfig.load(green).install)
h.test_result("doctor_passed flips false when an outside flow.yaml appears", not repoconfig.doctor_passed(green))
rep = repoconfig.doctor(green)
h.test_result("doctor names the outside file it parsed", rep.ok and str(ext) in rep.lines[0], str(rep.lines))
ext.write_text('provider: local\ncheck:\n  full: "echo outside again"\n')
h.test_result("doctor_passed flips false when the outside flow.yaml changes", not repoconfig.doctor_passed(green))
ext.unlink()
only = TMP / "only-outside"
only.mkdir()
sh(["git", "init", "-q", "-b", "main", str(only)], TMP)
repoconfig.external_config_file(only).write_text('provider: local\ncheck:\n  full: "true"\n')
h.test_result("a repo with no .claude directory loads from the outside file alone",
              repoconfig.load(only).check_full == "true" and not (only / ".claude").exists())
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "elsewhere")
h.test_result("FLOW3_CONFIG_HOME moves the outside files",
              repoconfig.external_config_file(only).parent == TMP / "elsewhere")
del os.environ["FLOW3_CONFIG_HOME"]

red, _ = make_repo("red", {"ok.txt": "yes\n"})
write_cfg(red, "echo the suite is broken; exit 1")
rep = repoconfig.doctor(red)
h.test_result("doctor does not run the checks by default: a red base passes",
              rep.ok and any(x.startswith("skip checks") for x in rep.lines) and not any("full check:" in x for x in rep.lines),
              "\n".join(rep.lines))
(Path(os.environ["FLOW3_HOME"]) / repoconfig.repo_name(red) / "doctor.json").unlink()
rep = repoconfig.doctor(red, run_checks=True)
h.test_result("doctor --checks FAILS on a red full check", not rep.ok
              and any(x.startswith("FAIL") and "full check" in x and "exited 1" in x for x in rep.lines),
              "\n".join(rep.lines))
h.test_result("failed doctor says what the check printed", any("suite is broken" in x for x in rep.lines))
red_json = Path(os.environ["FLOW3_HOME"]) / repoconfig.repo_name(red) / "doctor.json"
h.test_result("failed doctor writes no doctor.json", not red_json.exists() and not repoconfig.doctor_passed(red))
h.test_result("doctor removed its worktree after failing", len(sh(["git", "worktree", "list"], red).splitlines()) == 1)

bad, _ = make_repo("badcfg")
rep = repoconfig.doctor(bad)
h.test_result("missing flow.yaml is a failed report, not an exception", not rep.ok and "flow.yaml" in rep.lines[0])
write_cfg(bad, "true", "bogus: 1\n")
rep = repoconfig.doctor(bad)
h.test_result("invalid flow.yaml is a failed report naming the key", not rep.ok and "bogus" in rep.lines[0])
write_cfg(bad, "true", "base: nope\n")
rep = repoconfig.doctor(bad)
h.test_result("missing base branch fails doctor", not rep.ok and any("base" in x and "FAIL" in x for x in rep.lines))

slow, _ = make_repo("slow")
write_cfg(slow, "sleep 30", "")
sh(["sed", "-i.bak", "s/^check:/check:\\n  timeout_secs: 1/", str(slow / ".claude" / "flow.yaml")], slow)
(slow / ".claude" / "flow.yaml.bak").unlink()
sh(["git", "add", "-A"], slow)
sh(["git", "commit", "-q", "-m", "t"], slow)
sh(["git", "push", "-q", "origin", "main"], slow)
rep = repoconfig.doctor(slow, run_checks=True)
h.test_result("doctor --checks fails on a timed-out check", not rep.ok and any("timed out" in x for x in rep.lines), "\n".join(rep.lines))

# doctor and check.tests
nt, _ = make_repo("notests", {"ok.txt": "yes\n"})
write_cfg(nt, "true")
rep = repoconfig.doctor(nt)
h.test_result("doctor warns that check.tests is missing", rep.ok and any(x.startswith("WARN tests: check.tests is not set") for x in rep.lines),
              "\n".join(rep.lines))


def write_tests_cfg(repo, tests):
    (repo / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests: "%s"\n' % tests)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "cfg2"], repo)
    sh(["git", "push", "-q", "origin", "main"], repo)


write_tests_cfg(nt, "true {files}")
rep = repoconfig.doctor(nt, run_checks=True)
h.test_result("doctor ok when the check.tests program resolves", rep.ok and any(x.startswith("ok   tests:") for x in rep.lines)
              and not any("check.tests is not set" in x for x in rep.lines), "\n".join(rep.lines))
write_tests_cfg(nt, "no-such-test-runner-xyz {files}")
rep = repoconfig.doctor(nt, run_checks=True)
h.test_result("doctor FAILS when the check.tests program is missing", not rep.ok and any(x.startswith("FAIL tests:") for x in rep.lines),
              "\n".join(rep.lines))
# -- round 2 (spec-blind author): F4 doctor runs check.tests once; F17 trust value is case-sensitive
cnt_dir = Path(temp_dir(prefix="f4-count-")).resolve()
(cnt_dir / "count.py").write_text("open(%r, 'a').write('x')\n" % str(cnt_dir / "runs.txt"))
write_tests_cfg(nt, "python3 %s {files}" % (cnt_dir / "count.py"))
repoconfig.doctor(nt, run_checks=True)
runs_txt = cnt_dir / "runs.txt"
n_tests_runs = len(runs_txt.read_text()) if runs_txt.exists() else 0
h.test_result("F4: doctor runs check.tests exactly once", n_tests_runs == 1, "runs=%d" % n_tests_runs)
h.test_result("F17: questions.trust is exact: Normal (capitalised) is rejected",
              raises(BASE_YAML + "questions:\n  trust: Normal\n", "questions.trust"))


# round 3: {files} anywhere inside a quoted span is rejected
for tmpl in ('sh -c "pytest {files}"', 'pytest "--junitxml=x {files}"', "sh -c 'pytest {files}'", 'pytest "{files}"'):
    h.test_result("round 3: check.tests %s is rejected, naming the placeholder" % tmpl,
                  raises('provider: local\ncheck:\n  full: "true"\n  tests: %s\n' % json.dumps(tmpl), "{files}"))
for tmpl in ("pytest -q {files}", 'pytest -k "a b" {files}', "FOO='x y' pytest {files}"):
    tt = repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests: %s\n' % json.dumps(tmpl))
    h.test_result("round 3: check.tests %s still parses" % tmpl, tt.check_tests == tmpl)


# doctor gates check.tests behind run_checks, like the other check runs
write_tests_cfg(nt, "no-such-test-runner-xyz {files}")
rep = repoconfig.doctor(nt)
h.test_result("doctor without --checks does not run check.tests: a missing runner does not FAIL, and the skip is noted",
              rep.ok and not any("tests:" in x and x.startswith(("ok", "FAIL", "WARN")) for x in rep.lines)
              and any(x.startswith("skip checks") and "check.tests" in x for x in rep.lines), "\n".join(rep.lines))
rep = repoconfig.doctor(nt, run_checks=True)
h.test_result("doctor --checks FAILS on a missing check.tests program, exit 127",
              not rep.ok and any(x.startswith("FAIL tests:") and "127" in x for x in rep.lines), "\n".join(rep.lines))


# questions.confirm_plan
h.test_result("questions.confirm_plan defaults to True",
              repoconfig.parse("check: {full: x}\n").questions_confirm_plan is True)
h.test_result("questions.confirm_plan parses false",
              repoconfig.parse("check: {full: x}\nquestions:\n  confirm_plan: false\n").questions_confirm_plan is False)
h.test_result("questions.confirm_plan must be a boolean",
              raises(BASE_YAML + "questions:\n  confirm_plan: maybe\n", "questions.confirm_plan"))
h.test_result("template round trip keeps questions.confirm_plan false",
              repoconfig.parse(repoconfig.render({"check": {"full": "x"}, "questions": {"confirm_plan": False}})).questions_confirm_plan is False)
h.test_result("template writes confirm_plan true by default",
              repoconfig.parse(repoconfig.render({"check": {"full": "x"}})).questions_confirm_plan is True)

# questions.file_signoff (#1290)
h.test_result("questions.file_signoff defaults to True",
              repoconfig.parse("check: {full: x}\n").questions_file_signoff is True)
h.test_result("questions.file_signoff parses false",
              repoconfig.parse("check: {full: x}\nquestions:\n  file_signoff: false\n").questions_file_signoff is False)
h.test_result("questions.file_signoff must be a boolean",
              raises(BASE_YAML + "questions:\n  file_signoff: maybe\n", "questions.file_signoff"))
h.test_result("template round trip keeps questions.file_signoff false",
              repoconfig.parse(repoconfig.render({"check": {"full": "x"}, "questions": {"file_signoff": False}})).questions_file_signoff is False)
h.test_result("template writes file_signoff true by default",
              repoconfig.parse(repoconfig.render({"check": {"full": "x"}})).questions_file_signoff is True)

# questions.stakes: YAML 1.1 reads an unquoted `off` as false (#1117 F10)
h.test_result("F10: questions.stakes: off (unquoted) parses as off",
              repoconfig.parse("check: {full: x}\nquestions:\n  stakes: off\n").questions_stakes == "off")
h.test_result("F10: questions.stakes: \"off\" (quoted) parses as off, and the default is low",
              repoconfig.parse('check: {full: x}\nquestions:\n  stakes: "off"\n').questions_stakes == "off"
              and repoconfig.parse("check: {full: x}\n").questions_stakes == "low")
h.test_result("F10: questions.stakes: true is still rejected",
              raises(BASE_YAML + "questions:\n  stakes: true\n", "questions.stakes"))

# questions.panel_stances
h.test_result("questions.panel_stances defaults to False",
              repoconfig.parse("check: {full: x}\n").questions_panel_stances is False)
h.test_result("questions.panel_stances parses true",
              repoconfig.parse("check: {full: x}\nquestions:\n  panel_stances: true\n").questions_panel_stances is True)
h.test_result("questions.panel_stances: a string is rejected with the stated message",
              raises(BASE_YAML + 'questions:\n  panel_stances: "yes"\n', "questions.panel_stances: expected true or false"))
h.test_result("questions.panel_stance (a typo) is still rejected", raises(BASE_YAML + "questions:\n  panel_stance: true\n", "panel_stance"))
h.test_result("the template writes panel_stances false by default",
              "  panel_stances: false" in repoconfig.render({"check": {"full": "x"}}).splitlines())
h.test_result("the template writes panel_stances true when the values set it",
              "  panel_stances: true" in repoconfig.render({"check": {"full": "x"}, "questions": {"panel_stances": True}}).splitlines())
h.test_result("template round trip keeps questions.panel_stances true",
              repoconfig.parse(repoconfig.render({"check": {"full": "x"}, "questions": {"panel_stances": True}})).questions_panel_stances is True)
h.test_result("template round trip keeps questions.panel_stances false by default",
              repoconfig.parse(repoconfig.render({"check": {"full": "x"}})).questions_panel_stances is False)

# comments.trust_org_members
h.test_result("comments.trust_org_members defaults to False",
              repoconfig.parse("check: {full: x}\n").comments_trust_org_members is False)
h.test_result("comments.trust_org_members parses as bool true",
              repoconfig.parse("check: {full: x}\ncomments:\n  trust_org_members: true\n").comments_trust_org_members is True)
h.test_result("comments.trust_org_members parses as bool false",
              repoconfig.parse("check: {full: x}\ncomments:\n  trust_org_members: false\n").comments_trust_org_members is False)
h.test_result("comments.trust_org_members rejects string value",
              raises("check: {full: x}\ncomments:\n  trust_org_members: maybe\n", "comments.trust_org_members"))
h.test_result("comments.trust_org_members rejects number",
              raises("check: {full: x}\ncomments:\n  trust_org_members: 1\n", "comments.trust_org_members"))

# check.tests as a mapping from file pattern to command, and {names}
MAP_YAML = ('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.rs": "cargo test -- {names}"\n'
            '    "web/": "bun test {files}"\n    "*": "pytest {files}"\n')
mp = repoconfig.parse(MAP_YAML)
h.test_result("check.tests may be a mapping: the pairs are kept in the order written and there is no one command",
              mp.check_tests is None and mp.check_tests_by_pattern == (
                  ("*.rs", "cargo test -- {names}"), ("web/", "bun test {files}"), ("*", "pytest {files}")),
              str(mp.check_tests_by_pattern))
h.test_result("the first matching pattern gives the command, at any depth",
              repoconfig.tests_command_for(mp, "crate/src/deep/a_test.rs") == "cargo test -- {names}"
              and repoconfig.tests_command_for(mp, "web/src/a.test.ts") == "bun test {files}"
              and repoconfig.tests_command_for(mp, "tests/test_a.py") == "pytest {files}")
narrow = repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.ts": "bun test {files}"\n')
h.test_result("a file no pattern matches has no command", repoconfig.tests_command_for(narrow, "src/a_test.rs") is None
              and repoconfig.tests_command_for(narrow, "src/a.test.ts") == "bun test {files}")
one = repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests: "pytest {files}"\n')
h.test_result("the one-command form runs every file and has_tests is true for both forms",
              repoconfig.tests_command_for(one, "src/a_test.rs") == "pytest {files}" and repoconfig.has_tests(one)
              and repoconfig.has_tests(mp) and not repoconfig.has_tests(repoconfig.parse(BASE_YAML)))
h.test_result("tests_commands lists each distinct command once",
              repoconfig.tests_commands(mp) == ("cargo test -- {names}", "bun test {files}", "pytest {files}")
              and repoconfig.tests_commands(one) == ("pytest {files}",))
filled = repoconfig.fill_tests_command("run {files} -- {names}", Path("/w t"), ["a/my_test.rs", "b/x.test.ts"])
h.test_result("{files} becomes absolute quoted paths and {names} the names without the extension",
              filled == "run '/w t/a/my_test.rs' '/w t/b/x.test.ts' -- my_test x.test", filled)
h.test_result("a mapping command with neither placeholder is rejected, naming the pattern",
              raises('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.rs": "cargo test"\n', "check.tests[*.rs]"))
h.test_result("a quoted {names} is rejected",
              raises('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.rs": "cargo test \'{names}\'"\n', "quotes"))
h.test_result("an empty mapping is rejected",
              raises('provider: local\ncheck:\n  full: "true"\n  tests: {}\n', "empty"))
h.test_result("render writes a mapping back as a mapping that parses to the same pairs",
              repoconfig.parse(repoconfig.render({"provider": "local", "check": {
                  "full": "true", "tests": {"*.rs": "cargo test -- {names}", "*": "pytest {files}"}}})
              ).check_tests_by_pattern == (("*.rs", "cargo test -- {names}"), ("*", "pytest {files}")))

# doctor: a note for the one-command form, every mapping command run under --checks
write_tests_cfg(nt, "true {files}")
rep = repoconfig.doctor(nt)
h.test_result("doctor notes that a one-command check.tests cannot tell languages apart",
              rep.ok and any(x.startswith("note check.tests is one command") for x in rep.lines), "\n".join(rep.lines))
(nt / ".claude" / "flow.yaml").write_text(
    'provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.rs": "true {names}"\n    "*": "no-such-test-runner-xyz {files}"\n')
sh(["git", "add", "-A"], nt)
sh(["git", "commit", "-q", "-m", "cfg3"], nt)
sh(["git", "push", "-q", "origin", "main"], nt)
rep = repoconfig.doctor(nt, run_checks=True)
h.test_result("doctor --checks runs every mapping command: the good one is ok, the missing one FAILS",
              not rep.ok and any(x.startswith("ok   tests:") for x in rep.lines)
              and any(x.startswith("FAIL tests:") and "no-such-test-runner-xyz" in x and "127" in x for x in rep.lines)
              and not any("check.tests is one command" in x for x in rep.lines), "\n".join(rep.lines))


def catch_all_notes(patterns: str) -> list:
    body = "".join('    "%s": "true {files}"\n' % p for p in patterns.split())
    (nt / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests:\n' + body)
    sh(["git", "add", "-A"], nt)
    sh(["git", "commit", "-q", "-m", "cfg-catch"], nt)
    sh(["git", "push", "-q", "origin", "main"], nt)
    return [x for x in repoconfig.doctor(nt).lines if "matches every file" in x]


h.test_result("doctor flags '**/*' as a catch-all", len(catch_all_notes("**/*")) == 1)
h.test_result("doctor does not flag 'x*' or '*.zzz' as a catch-all", catch_all_notes("x*") == [] and catch_all_notes("*.zzz") == [])
h.test_result("doctor does not flag 'tests/*' as a catch-all (it never matches the probes)", catch_all_notes("tests/*") == [])

# set_tests_command: the save behind `flow3 tests-command`
st, _ = make_repo("settests", {"ok.txt": "yes\n"})
COMMENTED = ('provider: local\n# how this repo is checked\ncheck:\n  # the whole thing\n  full: "true"\n'
             '  tests: "bun test {files}"  # frontend only\n  timeout_secs: 60\nbudget:\n  soft_usd: 15.0\n  hard_usd: 40.0\n')
(st / ".claude").mkdir(exist_ok=True)
(st / ".claude" / "flow.yaml").write_text(COMMENTED)
sh(["git", "add", "-A"], st)
sh(["git", "commit", "-q", "-m", "cfg"], st)
sh(["git", "push", "-q", "origin", "main"], st)
h.test_result("doctor passes before the save", repoconfig.doctor(st).ok and repoconfig.doctor_passed(st))
saved = repoconfig.set_tests_command(st, "*.rs", "cargo test -- {names}")
after = repoconfig.load(st)
text = saved.read_text()
h.test_result("saving a pattern puts it first and keeps the old one command under *",
              after.check_tests is None and after.check_tests_by_pattern == (
                  ("*.rs", "cargo test -- {names}"), ("*", "bun test {files}")), str(after.check_tests_by_pattern))
h.test_result("the rest of the file is untouched, comments included",
              "# how this repo is checked" in text and "# the whole thing" in text and "timeout_secs: 60" in text
              and after.check_timeout_secs == 60 and after.soft_usd == 15.0, text)
h.test_result("a doctor pass is kept across the save", repoconfig.doctor_passed(st))
repoconfig.set_tests_command(st, "*.go", "go test -run {names}")
repoconfig.set_tests_command(st, "*.rs", "cargo nextest run {names}")
after = repoconfig.load(st)
h.test_result("a second pattern goes first; saving an existing pattern replaces its command in place",
              after.check_tests_by_pattern == (("*.go", "go test -run {names}"), ("*.rs", "cargo nextest run {names}"),
                                               ("*", "bun test {files}")), str(after.check_tests_by_pattern))
(st / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n')
repoconfig.set_tests_command(st, "*.rs", "cargo test -- {names}")
h.test_result("with no tests key yet the mapping is added under check",
              repoconfig.load(st).check_tests_by_pattern == (("*.rs", "cargo test -- {names}"),)
              and repoconfig.load(st).check_full == "true")
h.test_result("without a doctor pass the save does not make one", not repoconfig.doctor_passed(st))
(st / ".claude" / "flow.yaml").write_text('provider: local\ncheck: {full: "true"}\n')
try:
    repoconfig.set_tests_command(st, "*.rs", "cargo test -- {names}")
    msg = ""
except ConfigError as e:
    msg = str(e)
h.test_result("an inline check block is not edited: the error gives the lines to add by hand and the file is unchanged",
              "by hand" in msg and '"*.rs": "cargo test -- {names}"' in msg
              and (st / ".claude" / "flow.yaml").read_text() == 'provider: local\ncheck: {full: "true"}\n', msg)
for bad_pattern, bad_command, needle in (("", "cargo test {names}", "pattern"), ("*.rs", "cargo test", "{files}")):
    try:
        repoconfig.set_tests_command(st, bad_pattern, bad_command)
        msg = ""
    except ConfigError as e:
        msg = str(e)
    h.test_result("set_tests_command rejects pattern %r with command %r" % (bad_pattern, bad_command), needle in msg, msg)
(st / ".claude" / "flow.yaml").write_text(
    'provider: local\ncheck:\n  full: "true"\n  tests: "pytest {files} # slow"  # keep me\n')
repoconfig.set_tests_command(st, "*.rs", "cargo test -- {names}")
text = (st / ".claude" / "flow.yaml").read_text()
h.test_result("a ' #' inside a quoted command is not taken for a comment; the real trailing comment is kept",
              'slow"' not in text.replace('"pytest {files} # slow"', "") and "# keep me" in text
              and repoconfig.load(st).check_tests_by_pattern == (("*.rs", "cargo test -- {names}"),
                                                                 ("*", "pytest {files} # slow")), text)

# -- set_tests_command: replace in place, migration, layout the splice has to survive -----------
st2, _ = make_repo("settests2", {"ok.txt": "yes\n"})
(st2 / ".claude").mkdir(exist_ok=True)
(st2 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.rs": "cargo test -- {names}"\n    "*.go": "go test -run {names}"\n')
sh(["git", "add", "-A"], st2)
sh(["git", "commit", "-q", "-m", "cfg"], st2)
sh(["git", "push", "-q", "origin", "main"], st2)
repoconfig.set_tests_command(st2, "*.go", "go test -count=1 -run {names}")
after = repoconfig.load(st2)
h.test_result("set_tests_command replacing the second pattern keeps it second",
              after.check_tests_by_pattern == (("*.rs", "cargo test -- {names}"), ("*.go", "go test -count=1 -run {names}")),
              str(after.check_tests_by_pattern))

st3, _ = make_repo("settests3", {"ok.txt": "yes\n"})
(st3 / ".claude").mkdir(exist_ok=True)
(st3 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests: "bun test {files}"\n')
sh(["git", "add", "-A"], st3)
sh(["git", "commit", "-q", "-m", "cfg"], st3)
sh(["git", "push", "-q", "origin", "main"], st3)
repoconfig.set_tests_command(st3, "*", "bun test {files}")
after = repoconfig.load(st3)
h.test_result("set_tests_command saving * over a one-command check.tests leaves exactly one * entry",
              after.check_tests_by_pattern == (("*", "bun test {files}"),), str(after.check_tests_by_pattern))

st4, _ = make_repo("settests4", {"ok.txt": "yes\n"})
(st4 / ".claude").mkdir(exist_ok=True)
(st4 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.rs": "cargo test -- {names}"\n\n    "*.py": "pytest {files}"\n')
sh(["git", "add", "-A"], st4)
sh(["git", "commit", "-q", "-m", "cfg"], st4)
sh(["git", "push", "-q", "origin", "main"], st4)
repoconfig.set_tests_command(st4, "*.go", "go test {files}")
after = repoconfig.load(st4)
h.test_result("set_tests_command keeps every entry of a tests mapping that has a blank line inside it",
              after.check_tests_by_pattern == (("*.go", "go test {files}"), ("*.rs", "cargo test -- {names}"),
                                               ("*.py", "pytest {files}")),
              str(after.check_tests_by_pattern))

st5, _ = make_repo("settests5", {"ok.txt": "yes\n"})
(st5 / ".claude").mkdir(exist_ok=True)
(st5 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests:  # file matchers\n    "*.rs": "cargo test -- {names}"\n')
sh(["git", "add", "-A"], st5)
sh(["git", "commit", "-q", "-m", "cfg"], st5)
sh(["git", "push", "-q", "origin", "main"], st5)
repoconfig.set_tests_command(st5, "*.py", "pytest {files}")
text = (st5 / ".claude" / "flow.yaml").read_text()
h.test_result("set_tests_command keeps a trailing comment on the tests: line",
              text == 'provider: local\ncheck:\n  full: "true"\n  tests: # file matchers\n'
                      '    "*.py": "pytest {files}"\n    "*.rs": "cargo test -- {names}"\n',
              text)

# An apostrophe inside a plain (unquoted) tests value is text, not a quote: the trailing comment must survive.
st8, _ = make_repo("settests8", {"ok.txt": "yes\n"})
(st8 / ".claude").mkdir(exist_ok=True)
(st8 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests: bun test don\\\'t {files}  # keep me\n')
sh(["git", "add", "-A"], st8)
sh(["git", "commit", "-q", "-m", "cfg8"], st8)
sh(["git", "push", "-q", "origin", "main"], st8)
repoconfig.set_tests_command(st8, "*.ts", "bun test {files}")
text8 = (st8 / ".claude" / "flow.yaml").read_text()
h.test_result("set_tests_command keeps a trailing comment when the plain tests value has an apostrophe",
              "  tests: # keep me\n" in text8 and text8.count("# keep me") == 1, text8)

st6, _ = make_repo("settests6", {"ok.txt": "yes\n"})
(st6 / ".claude").mkdir(exist_ok=True)
dup_yaml = 'provider: local\ncheck:\n  full: "true"\n  tests: "bun test {files}"\n  tests: "pytest {files}"\n'
(st6 / ".claude" / "flow.yaml").write_text(dup_yaml)
try:
    repoconfig.set_tests_command(st6, "*.go", "go test {files}")
    err_msg = ""
except ConfigError as e:
    err_msg = str(e)
h.test_result("set_tests_command refuses a check block with two tests: keys, names the file, leaves it untouched",
              err_msg.startswith("could not write check.tests in %s: " % (st6 / ".claude" / "flow.yaml"))
              and "Add it by hand under `check:`" in err_msg
              and (st6 / ".claude" / "flow.yaml").read_text() == dup_yaml,
              err_msg)

# -- fill_tests_command: a file name starting with "-" --------------------------------------------
try:
    repoconfig.fill_tests_command("cargo test -- {names}", Path("/repo"), ["tests/-prefixed_test.rs"])
    err_msg = ""
except ConfigError as e:
    err_msg = str(e)
h.test_result("fill_tests_command refuses {names} for a file whose name starts with -",
              err_msg == 'the spec test file tests/-prefixed_test.rs has a name starting with "-", which the test '
                         'runner would read as an option in place of {names}; rename the file', err_msg)

try:
    filled = repoconfig.fill_tests_command("pytest {files}", Path("/repo"), ["tests/-prefixed_test.py"])
except ConfigError as e:
    filled = "raised: %s" % e
h.test_result("fill_tests_command passes a file starting with - through {files} as a full path",
              filled == "pytest /repo/tests/-prefixed_test.py", filled)

# -- doctor notes a catch-all check.tests pattern -------------------------------------------------
st7, _ = make_repo("catchall", {"ok.txt": "yes\n"})
(st7 / ".claude").mkdir(exist_ok=True)
(st7 / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*": "pytest {files}"\n')
sh(["git", "add", "-A"], st7)
sh(["git", "commit", "-q", "-m", "cfg"], st7)
sh(["git", "push", "-q", "origin", "main"], st7)
rep = repoconfig.doctor(st7)
h.test_result("doctor passes but notes a check.tests pattern of * that matches every file",
              rep.ok and "note the pattern '*' in check.tests matches every file, so the fit check never stops a "
                         "spec test of another kind. Replace it with real patterns such as `*.ts`." in rep.lines,
              "\n".join(rep.lines))

# -- a quoted placeholder error names the placeholder that is quoted ------------------------------
try:
    repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests:\n    "*.rs": "cargo test \'{names}\'"\n')
    msg = ""
except ConfigError as e:
    msg = str(e)
h.test_result("a quoted {names} in a tests mapping is refused, naming {names} and the pattern",
              msg == "check.tests[*.rs]: remove the quotes around {names}; the driver quotes the paths itself", msg)

try:
    repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests: "pytest \\"{files}\\""\n')
    msg = ""
except ConfigError as e:
    msg = str(e)
h.test_result("a quoted {files} in a one-command check.tests is refused, naming {files}",
              msg == "check.tests: remove the quotes around {files}; the driver quotes the paths itself", msg)


# -- doctor limit notes for each source, the subdirectory lookup, and the per-repo file's error paths --
def limit_repo(name, origin=True):
    """A repo with a green flow.yaml on main. With origin=False it has no remote at all."""
    if origin:
        repo, _ = make_repo(name, {"ok.txt": "yes\n"})
    else:
        repo = TMP / name
        repo.mkdir()
        sh(["git", "init", "-q", "-b", "main", str(repo)], TMP)
        sh(["git", "config", "user.name", "t"], repo)
        sh(["git", "config", "user.email", "t@example.invalid"], repo)
        (repo / "ok.txt").write_text("yes\n")
        sh(["git", "add", "-A"], repo)
        sh(["git", "commit", "-q", "-m", "init"], repo)
    (repo / ".claude").mkdir(exist_ok=True)
    (repo / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "test -f ok.txt && echo green"\n')
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "cfg"], repo)
    if origin:
        sh(["git", "push", "-q", "origin", "main"], repo)
    return repo


fc = limit_repo("filecap")
path3 = check_queue.write_repo_limit(fc, 3)
rep = repoconfig.doctor(fc)
h.test_result("doctor names a per-repo file of 3 as the source when flow.yaml sets no limit",
              rep.ok and ("note check limit is 3 (from repo-file %s)" % path3) in rep.lines
              and not any("check.max_concurrent is" in x for x in rep.lines), "\n".join(rep.lines))
sub = fc / "deep" / "er"
sub.mkdir(parents=True)
r = check_queue.resolve_limit(sub)
h.test_result("resolve_limit from a subdirectory finds the repo's per-repo file",
              r.value == 3 and r.source == "repo-file", str(r))
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
try:
    rep = repoconfig.doctor(fc)
finally:
    del os.environ["CLAUDE_CHECK_MAX_CONCURRENT"]
h.test_result("doctor gives the opted-out note for env 0 and says the env overrides the others",
              rep.ok and "note check limit is 0 (from env): opted out, checks run without queueing" in rep.lines
              and "note CLAUDE_CHECK_MAX_CONCURRENT overrides flow.yaml and the per-repo file" in rep.lines,
              "\n".join(rep.lines))

sz = limit_repo("shortzero")
cfg_path = sz / ".claude" / "flow.yaml"
cfg_path.write_text(cfg_path.read_text() + "  max_concurrent_short: 3\n")
sh(["git", "commit", "-q", "-am", "short"], sz)
sh(["git", "push", "-q", "origin", "main"], sz)
rep_on = repoconfig.doctor(sz)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
try:
    rep = repoconfig.doctor(sz)
finally:
    del os.environ["CLAUDE_CHECK_MAX_CONCURRENT"]
short_note = ("note check.max_concurrent_short is 3 but the check limit is 0: short checks run without queueing "
              "too, so the setting has no effect")
h.test_result("doctor notes check.max_concurrent_short set while the check limit is 0",
              rep.ok and short_note in rep.lines, "\n".join(rep.lines))
h.test_result("no short-lane note while the check limit is above 0",
              rep_on.ok and not any("max_concurrent_short" in x for x in rep_on.lines), "\n".join(rep_on.lines))

fz = limit_repo("filezero")
path0 = check_queue.write_repo_limit(fz, 0)
rep = repoconfig.doctor(fz)
h.test_result("a 0 in the per-repo file gets the opted-out note naming the file",
              rep.ok and ("note check limit is 0 (from repo-file %s): opted out, checks run without queueing"
                          % path0) in rep.lines, "\n".join(rep.lines))

nf = limit_repo("nofile")
expect_nf = check_queue.repo_limit_file(nf)
rep = repoconfig.doctor(nf)
h.test_result("doctor says the per-repo file is not present when the repo has none",
              expect_nf is not None and not expect_nf.exists() and rep.ok
              and ("note per-repo limit file: %s (not present)" % expect_nf) in rep.lines, "\n".join(rep.lines))

nor = limit_repo("noorigin", origin=False)
rep = repoconfig.doctor(nor)
h.test_result("doctor says the per-repo file is none when the repo has no origin remote",
              rep.ok and "note per-repo limit file: none (no origin remote)" in rep.lines
              and "note check limit is 1 (from default)" in rep.lines, "\n".join(rep.lines))

bad_repo = limit_repo("badfile")
bad_path = check_queue.repo_limit_file(bad_repo)
bad_path.parent.mkdir(parents=True, exist_ok=True)
bad_path.write_bytes(b"\xff\xfe\x00 not utf8")
try:
    check_queue.write_repo_limit(bad_repo, 2)
    msg = ""
except ValueError as e:
    msg = str(e)
h.test_result("write_repo_limit refuses an undecodable per-repo file and leaves it untouched",
              "cannot read" in msg and bad_path.read_bytes() == b"\xff\xfe\x00 not utf8", msg)

dir_repo = limit_repo("dirfile")
dir_path = check_queue.repo_limit_file(dir_repo)
dir_path.mkdir(parents=True)
try:
    check_queue.write_repo_limit(dir_repo, 2)
    msg = ""
except ValueError as e:
    msg = str(e)
h.test_result("write_repo_limit turns an OS error reading the per-repo file into a ValueError",
              "cannot read" in msg and dir_path.is_dir(), msg)

cred = make_repo("credrepo", {"ok.txt": "yes\n"})[0]
for url, want_key in (("git@github.com:acme/widgets.git", "acme.widgets"),
                      ("https://user:tok123@github.com/acme/w.git", "acme.w"),
                      ("https://x-token:tok456@github.com/acme/v.git/", "acme.v")):
    sh(["git", "remote", "set-url", "origin", url], cred)
    stripped = repo_identity._origin_url(cred)
    h.test_result("origin URL %s: no credentials kept and the key is %s" % (url.split("@")[0][:12], want_key),
                  repo_identity.repo_key(cred) == want_key and "tok" not in stripped and "git@" not in stripped
                  and "user:" not in stripped, stripped)
sh(["git", "remote", "set-url", "origin", "/srv/a@host/repo"], cred)
h.test_result("a local-path origin with an @ is kept as written",
              "/srv/a@host/repo" in repo_identity._origin_url(cred), repo_identity._origin_url(cred))

# -- doctor's per-repo file wording: an invalid or broken file is present, never "not present"; the
# disagreement note names each value in its own place, with flow.yaml winning ----------------------
inv = limit_repo("invalidfile")
inv_path = check_queue.repo_limit_file(inv)
inv_path.parent.mkdir(parents=True, exist_ok=True)
inv_path.write_text("{not json")
rep = repoconfig.doctor(inv)
h.test_result("an invalid per-repo file is reported as present but not used, never as not present",
              rep.ok and any(x.startswith("note per-repo limit file: %s (present but not used" % inv_path)
              for x in rep.lines) and not any("(not present)" in x for x in rep.lines), "\n".join(rep.lines))

lnk = limit_repo("brokenlink")
lnk_path = check_queue.repo_limit_file(lnk)
lnk_path.parent.mkdir(parents=True, exist_ok=True)
os.symlink(str(TMP / "no-such-target.json"), str(lnk_path))
rep = repoconfig.doctor(lnk)
h.test_result("a per-repo file that is a broken symlink is reported as present, not as not present",
              rep.ok and not any("(not present)" in x for x in rep.lines)
              and any("note per-repo limit file: %s (present but not used" % lnk_path in x for x in rep.lines),
              "\n".join(rep.lines))

dis = limit_repo("disagree")
(dis / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "test -f ok.txt && echo green"\n'
                                           '  max_concurrent: 2\n')
sh(["git", "add", "-A"], dis)
sh(["git", "commit", "-q", "-m", "cap2"], dis)
dis_file = check_queue.write_repo_limit(dis, 3)
rep = repoconfig.doctor(dis)
want = "note check.max_concurrent is 2 in flow.yaml but 3 in %s; flow.yaml wins" % dis_file
h.test_result("flow.yaml 2 against a repo file of 3: the note names 2 for flow.yaml and 3 for the file, and flow.yaml wins",
              rep.ok and want in rep.lines and "note check limit is 2 (from flow.yaml)" in rep.lines,
              "\n".join(rep.lines))

# questions.consensus
h.test_result("questions.consensus defaults to show",
              repoconfig.parse("check: {full: x}\n").questions_consensus == "show")
h.test_result("questions.consensus: apply with panel_stances: true parses",
              repoconfig.parse("check: {full: x}\nquestions:\n  panel_stances: true\n  consensus: apply\n").questions_consensus == "apply")
h.test_result("questions.consensus: apply without panel_stances raises ConfigError naming both keys",
              raises("check: {full: x}\nquestions:\n  consensus: apply\n", "consensus") and raises("check: {full: x}\nquestions:\n  consensus: apply\n", "panel_stances"))
h.test_result("questions.consensus: apply with panel_stances: false raises ConfigError",
              raises("check: {full: x}\nquestions:\n  panel_stances: false\n  consensus: apply\n", "consensus"))
h.test_result("questions.consensus with invalid value raises ConfigError",
              raises("check: {full: x}\nquestions:\n  consensus: invalid\n", "consensus"))
h.test_result("the template contains a commented consensus: show line",
              "consensus: show" in repoconfig.render({"check": {"full": "x"}}) and "# consensus: show (default)" in repoconfig.render({"check": {"full": "x"}}))
# consensus doctor note
green_consensus = limit_repo("green_consensus")
CONSENSUS_APPLY = 'provider: local\ncheck:\n  full: "true"\nquestions:\n  panel_stances: true\n  consensus: apply\n'
(green_consensus / ".claude" / "flow.yaml").write_text(CONSENSUS_APPLY)
sh(["git", "add", "-A"], green_consensus)
sh(["git", "commit", "-q", "-m", "consensus"], green_consensus)
sh(["git", "push", "-q", "origin", "main"], green_consensus)
# consensus: apply is trust-widening, so it is only honoured from the outside file
repoconfig.external_config_file(green_consensus).parent.mkdir(parents=True, exist_ok=True)
repoconfig.external_config_file(green_consensus).write_text(CONSENSUS_APPLY)
rep = repoconfig.doctor(green_consensus)
h.test_result("doctor notes consensus: apply and names the outside config file path",
              rep.ok and any("consensus" in x and "apply" in x and str(repoconfig.external_config_file(green_consensus)) in x
                             for x in rep.lines),
              "\n".join(rep.lines))
green_no_consensus = limit_repo("green_plain")
rep_no = repoconfig.doctor(green_no_consensus)
h.test_result("doctor does not note consensus when it is show (default)",
              rep_no.ok and not any(x.startswith("note") and "consensus" in x for x in rep_no.lines),
              "\n".join(rep_no.lines))


# doctor: a repo with test files of more than one kind needs a per-pattern check.tests (#717)
mixed, _ = make_repo("mixed", {"tests/test_a.py": "x = 1\n", "web/a.test.ts": "export {}\n"})
write_cfg(mixed, "true", '  tests: "pytest {files}"\n')
rep_mixed = repoconfig.doctor(mixed)
h.test_result("doctor warns when a repo mixes Python and TypeScript tests under one check.tests command",
              rep_mixed.ok and any(x.startswith("WARN tests:") and "Python and JavaScript/TypeScript" in x
                                   for x in rep_mixed.lines), "\n".join(rep_mixed.lines))
write_cfg(mixed, "true", '  tests:\n    "*.py": "pytest {files}"\n    "*.test.ts": "vitest run {files}"\n')
rep_map = repoconfig.doctor(mixed)
h.test_result("doctor does not warn about mixed test kinds once check.tests has per-pattern entries",
              rep_map.ok and not any("mixes" in x or "test files, but" in x for x in rep_map.lines), "\n".join(rep_map.lines))
single, _ = make_repo("single_kind", {"tests/test_a.py": "x = 1\n"})
write_cfg(single, "true", '  tests: "pytest {files}"\n')
h.test_result("doctor does not warn when every test file is one kind",
              not any(x.startswith("WARN tests:") and "test files, but" in x for x in repoconfig.doctor(single).lines))

# -- render validates the trust-widening booleans the way parse does (r1-1) and names the outside file (r1-6)
def render_error(values):
    try:
        repoconfig.render(values)
    except ConfigError as exc:
        return str(exc)
    return ""


msg = render_error({"check": {"full": "x"}, "comments": {"trust_org_members": "false"}})
h.test_result("render refuses comments.trust_org_members given as a string, naming the key",
              msg == "comments.trust_org_members: expected true or false", msg)
msg = render_error({"check": {"full": "x"}, "questions": {"panel_stances": "true"}})
h.test_result("render refuses questions.panel_stances given as a string with its own error, not the consensus error",
              msg == "questions.panel_stances: expected true or false", msg)
msg = render_error({"check": {"full": "x"}, "questions": {"confirm_plan": "false"}})
h.test_result("render refuses questions.confirm_plan given as a string, naming the key",
              msg == "questions.confirm_plan: expected true or false", msg)
msg = render_error({"check": {"full": "x"}, "questions": {"file_signoff": "false"}})
h.test_result("render refuses questions.file_signoff given as a string, naming the key",
              msg == "questions.file_signoff: expected true or false", msg)
h.test_result("render still accepts real booleans for these keys",
              repoconfig.parse(repoconfig.render({"check": {"full": "x"}, "comments": {"trust_org_members": True},
                                                  "questions": {"panel_stances": True, "confirm_plan": False}})
                               ).comments_trust_org_members is True)
h.test_result("the template comment says the outside file path, and not 'this repo file'",
              "(<config home>/<owner>.<name>.flow.yaml); in an in-repo .claude/flow.yaml they are capped"
              in repoconfig.render({"check": {"full": "x"}}) and "this repo file" not in repoconfig.render({"check": {"full": "x"}}))

# -- doctor reports the leftovers it deleted even when the doctor body raises (r0-14, r0-25, r0-28, r0-45)
import contextlib  # noqa: E402
import io  # noqa: E402
import tempfile  # noqa: E402
import time as _time  # noqa: E402

_raise_repo, _ = make_repo("doctor_raises")
write_cfg(_raise_repo, "true", '  tests: "pytest {files}"\n')
_leftover_root = TMP / "doctor-raises-root"
_leftover_root.mkdir()
_old_folder = _leftover_root / "flow3-doctor-old"
_old_folder.mkdir()
(_old_folder / "data").write_text("x")
_stamp = _time.time() - 8 * 86400
os.utime(str(_old_folder / "data"), (_stamp, _stamp))
os.utime(str(_old_folder), (_stamp, _stamp))
_real_body = repoconfig._doctor_body


def _boom(repo_root, run_checks):
    raise RuntimeError("body raised")


_saved_tempdir = tempfile.tempdir
tempfile.tempdir = str(_leftover_root)
_err = io.StringIO()
_raised = False
try:
    repoconfig._doctor_body = _boom
    with contextlib.redirect_stderr(_err):
        try:
            repoconfig.doctor(_raise_repo)
        except RuntimeError:
            _raised = True
finally:
    repoconfig._doctor_body = _real_body
    tempfile.tempdir = _saved_tempdir
h.test_result("T20 doctor body raising propagates the exception", _raised)
h.test_result("T20 doctor body raising still reports the deleted unmarked leftover on stderr",
              "flow3: deleted unmarked leftover " in _err.getvalue() and _old_folder.name in _err.getvalue(),
              _err.getvalue())
h.test_result("T20 the aged unmarked folder was deleted by the sweep", not _old_folder.exists())

# #1077: the `tests:` mapping for the inform-only test guard, validated by testctl's own parser
cfg = repoconfig.parse("check:\n  full: x\ntests:\n  caps:\n    large: 4\n  large_markers: [slow_fixture]\n")
h.test_result("#1077: tests: caps and large_markers are kept for the merge gate's guard",
              cfg.tests_guard == {"caps": {"large": 4}, "large_markers": ["slow_fixture"]}, repr(cfg.tests_guard))
h.test_result("#1077: no tests: key leaves the guard on its defaults",
              repoconfig.parse("check:\n  full: x\n").tests_guard == {})
h.test_result("#1077: an unknown key under tests: is an error naming it",
              raises("check:\n  full: x\ntests:\n  limits: 3\n", "limits"))
h.test_result("#1077: an unknown cap under tests.caps: is an error naming it",
              raises("check:\n  full: x\ntests:\n  caps:\n    huge: 1\n", "huge"))

h.summarize_and_exit()
