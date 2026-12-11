#!/usr/bin/env python3
"""
Hand-finished coverage tests for scripts/flow-verify-receipt.py (--coverage --hand-finished).

A taken-over / hand-finished / accepted step leaves a STUB coverage file. --coverage --hand-finished
rebuilds the table from the plan and the branch diff, ignoring the receipt's OUTSTANDING lines.

- T1 implement hand-finished (taken-over and accepted logs)
- T2 fix hand-finished (coverage and evidence files)
- T3 the receipt's OUTSTANDING block is ignored
- T4 unavailable path (plan missing) and the coverage-unavailable reason
- T5 --coverage-out required; a missing receipt is allowed
- T6 --coverage-out for implement without --hand-finished
- T7 an unmodified planned file is uncovered and reaches the outstanding set
- T8 an unresolvable --base gives unknown rows only
- T9 zero-unit hand-finished paths (no step headings, no Doing-it rows, '## Doing it: 0')
- T10 STUB-on-failure paths (invalid ref, non-UTF-8 plan) and a non-UTF-8 receipt
- T11 an --evidence-out outside <flow>/steps/ writes the coverage STUB and nothing at that path

Run with: python3 tests/test_flow_verify_receipt_hand_finished_coverage.py
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT
from _inproc import run_python

VERIFIER = REPO_ROOT / "scripts" / "flow-verify-receipt.py"
STUB_IMPLEMENT = "STUB: superseded before audit"
STUB_RECEIPT = "STUB: superseded before attempt"
STUB_EVIDENCE = '{"format":1,"available":false,"reason":"superseded"}'


def make_repo(repo: Path, files: List[str], modify: Optional[List[str]] = None) -> str:
    """Base commit with `files`, then a branch commit modifying `modify` (default: all of them); return the base SHA."""
    repo.mkdir(parents=True, exist_ok=True)
    def git(*a):
        return subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    for f in files:
        (repo / f).parent.mkdir(parents=True, exist_ok=True)
        (repo / f).write_text(f"content of {f}")
    git("add", ".")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    for f in (files if modify is None else modify):
        (repo / f).write_text(f"modified {f}")
    git("add", ".")
    git("commit", "-m", "branch")
    return base


def write_implement_plan(path: Path) -> None:
    path.write_text("# Plan\n\n### Step 1\n\nTouch `src/one.py` and `src/two.py`.\n", encoding="utf-8")


def write_action_plan(path: Path) -> None:
    path.write_text(
        "# Action plan\n\n## Doing it: 2\n\n| Item | File |\n|------|------|\n"
        "| one | src/one.py |\n| two | src/two.py |\n\n## Deferred: 0\n",
        encoding="utf-8",
    )


def make_flow(flow: Path, log_line: str, step: str, receipt_text: str, coverage_text: str,
              evidence_text: Optional[str] = None) -> Tuple[Path, Path, Path]:
    nn = "03" if step == "implement" else "05"
    steps = flow / "steps"
    steps.mkdir(parents=True, exist_ok=True)
    (flow / "log.md").write_text(f"2026-10-30T12:00:00Z {step} begin\n{log_line}\n", encoding="utf-8")
    receipt = steps / f"{nn}-{step}.md"
    receipt.write_text(receipt_text, encoding="utf-8")
    cov = steps / f"{nn}-{step}.coverage.txt"
    cov.write_text(coverage_text, encoding="utf-8")
    ev = steps / f"{nn}-{step}.evidence.json"
    if evidence_text is not None:
        ev.write_text(evidence_text, encoding="utf-8")
    return receipt, cov, ev


def run(args: List[str]):
    r = run_python([str(VERIFIER), *args])
    return r.returncode, r.stdout, r.stderr


def hand_args(step, plan, receipt, repo, base, flow, cov, ev=None, hand=True) -> List[str]:
    a = ["--step", step, "--coverage", "--plan", str(plan), "--receipt", str(receipt),
         "--repo", str(repo), "--branch", "HEAD", "--base", base, "--flow-dir", str(flow),
         "--coverage-out", str(cov)]
    if hand:
        a.append("--hand-finished")
    if ev is not None:
        a += ["--evidence-out", str(ev)]
    return a


def outstanding(flow: Path):
    code, out, err = run(["--outstanding-set", "--flow-dir", str(flow)])
    return code, out


def unavailable_reason(out: str, step: str) -> Optional[str]:
    for line in out.splitlines():
        parts = line.split(" | ", 3)
        if parts[0] == f"{step}:coverage-unavailable":
            return parts[3] if len(parts) > 3 else ""
    return None


def setup(tmp: str, step: str):
    root = Path(tmp)
    repo = root / "repo"
    base = make_repo(repo, ["src/one.py", "src/two.py"])
    plan = root / "plan.md"
    (write_implement_plan if step == "implement" else write_action_plan)(plan)
    return root, repo, base, plan


def check_implement(log_line: str) -> Tuple[bool, str]:
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, log_line, "implement", STUB_RECEIPT, STUB_IMPLEMENT)
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov))
        first = cov.read_text().splitlines()[0] if cov.read_text() else ""
        ocode, oout = outstanding(flow)
        ok = (code == 0 and first.startswith("UNITS:") and ocode == 0
              and "implement:coverage-unavailable" not in oout)
        return ok, f"exit={code} first={first!r} err={err!r} outstanding={oout!r}"


def t1a():
    return check_implement("2026-10-30T12:05:00Z implement taken-over")


def t1b():
    return check_implement("2026-10-30T12:05:00Z implement accepted (validation: x)")


def t2():
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "fix")
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, "2026-10-30T12:05:00Z fix taken-over", "fix",
                                     STUB_RECEIPT, STUB_IMPLEMENT, STUB_EVIDENCE)
        code, out, err = run(hand_args("fix", plan, receipt, repo, base, flow, cov, ev))
        first = cov.read_text().splitlines()[0]
        try:
            available = json.loads(ev.read_text()).get("available")
        except ValueError:
            available = None
        ocode, oout = outstanding(flow)
        ok = (code == 0 and first.startswith("UNITS:") and available is True
              and "fix:coverage-unavailable" not in oout)
        return ok, f"exit={code} first={first!r} available={available} err={err!r} out={oout!r}"


def receipt_with(*lines: str) -> str:
    return "Decision: OK\n" + "".join(f"{line}\n" for line in lines) + "<!-- step-end -->"


def t3_malformed():
    bad = receipt_with("OUTSTANDING: none", "OUTSTANDING: Step 2 (later) [self-report]")
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                                    bad, STUB_IMPLEMENT)
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov))
        text = cov.read_text()
        plain_code, _, _ = run(hand_args("implement", plan, receipt, repo, base, flow, cov, hand=False))
        ok = code == 0 and text.startswith("UNITS:") and plain_code == 2
        return ok, f"hand exit={code} plain exit={plain_code} text={text!r}"


def t3_valid_declared_ignored():
    good = receipt_with("OUTSTANDING: Step 1 (later) [self-report]")
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                                    good, STUB_IMPLEMENT)
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov))
        text = cov.read_text()
        ok = code == 0 and "| declared |" not in text and "unknown-declared:" not in text \
            and "| declared |" not in out and "unknown-declared:" not in out
        return ok, f"exit={code} text={text!r}"


def t4(step: str):
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, step)
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, f"2026-10-30T12:05:00Z {step} taken-over", step,
                                     STUB_RECEIPT, STUB_IMPLEMENT,
                                     STUB_EVIDENCE if step == "fix" else None)
        missing = root / "no-such-plan.md"
        code, out, err = run(hand_args(step, missing, receipt, repo, base, flow, cov,
                                       ev if step == "fix" else None))
        lines = cov.read_text().splitlines()
        prefix = "STUB: coverage unavailable: "
        shape = len(lines) == 1 and lines[0].startswith(prefix) and "plan" in lines[0].lower()
        reason = lines[0][len(prefix):] if lines and lines[0].startswith(prefix) else None
        ev_ok = True
        if step == "fix":
            try:
                d = json.loads(ev.read_text())
                ev_ok = d.get("available") is False and bool(d.get("reason"))
            except ValueError:
                ev_ok = False
        ocode, oout = outstanding(flow)
        got = unavailable_reason(oout, step)
        ok = code == 2 and shape and ev_ok and ocode == 0 and got == reason and got != "STUB coverage file"
        return ok, f"exit={code} cov={lines!r} ev_ok={ev_ok} outstanding reason={got!r}"


def t4_plain_stub():
    with tempfile.TemporaryDirectory() as tmp:
        flow = Path(tmp) / "flow"
        make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                  STUB_RECEIPT, STUB_IMPLEMENT)
        ocode, oout = outstanding(flow)
        got = unavailable_reason(oout, "implement")
        return ocode == 0 and got == "STUB coverage file", f"exit={ocode} reason={got!r}"


def t5_requires_coverage_out():
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                                    STUB_RECEIPT, STUB_IMPLEMENT)
        args = hand_args("implement", plan, receipt, repo, base, flow, cov)
        i = args.index("--coverage-out")
        del args[i:i + 2]
        code, out, err = run(args)
        return code == 2, f"exit={code}"


def t5_missing_receipt():
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        flow = root / "flow"
        (flow / "steps").mkdir(parents=True)
        cov = flow / "steps" / "03-implement.coverage.txt"
        code, out, err = run(hand_args("implement", plan, flow / "steps" / "03-implement.md",
                                       repo, base, flow, cov))
        ok = code == 0 and out.startswith("UNITS:") and cov.exists() and cov.read_text().startswith("UNITS:")
        return ok, f"exit={code} out={out!r} err={err!r}"


def t6():
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement ok", "implement",
                                    receipt_with("OUTSTANDING: none"), "")
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov, hand=False))
        text = cov.read_text()
        ok = code == 0 and out.startswith("UNITS:") and text.strip() == out.strip()
        return ok, f"exit={code} out={out!r} file={text!r} err={err!r}"


def t7_uncovered_implement():
    # Step 2 names a file the branch never touches: it must reach the outstanding set as uncovered.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        base = make_repo(repo, ["src/one.py", "src/never.py"], modify=["src/one.py"])
        plan = root / "plan.md"
        plan.write_text("# Plan\n\n### Step 1\n\nTouch `src/one.py`.\n\n### Step 2\n\nTouch `src/never.py`.\n",
                        encoding="utf-8")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                                    STUB_RECEIPT, STUB_IMPLEMENT)
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov))
        text = cov.read_text()
        ocode, oout = outstanding(flow)
        ok = (code == 0 and text.startswith("UNITS:") and "Step 2 | uncovered |" in text
              and ocode == 0 and "implement:Step 2" in oout)
        return ok, f"exit={code} text={text!r} outstanding={oout!r} err={err!r}"


def t7_uncovered_fix():
    # Doing-it row D2 names a file the branch never touches: it must reach the outstanding set.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "repo"
        base = make_repo(repo, ["src/one.py", "src/never.py"], modify=["src/one.py"])
        plan = root / "plan.md"
        plan.write_text(
            "# Action plan\n\n## Doing it: 2\n\n| Item | File |\n|------|------|\n"
            "| one | src/one.py |\n| two | src/never.py |\n\n## Deferred: 0\n",
            encoding="utf-8",
        )
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, "2026-10-30T12:05:00Z fix taken-over", "fix",
                                     STUB_RECEIPT, STUB_IMPLEMENT, STUB_EVIDENCE)
        code, out, err = run(hand_args("fix", plan, receipt, repo, base, flow, cov, ev))
        text = cov.read_text()
        ocode, oout = outstanding(flow)
        ok = (code == 0 and text.startswith("UNITS:") and "D2 | uncovered |" in text
              and ocode == 0 and "fix:D2" in oout)
        return ok, f"exit={code} text={text!r} outstanding={oout!r} err={err!r}"


def t8_bad_base(step: str):
    # An unresolvable --base is a git failure: the table is still written, with unknown rows only.
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, step)
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, f"2026-10-30T12:05:00Z {step} taken-over", step,
                                     STUB_RECEIPT, STUB_IMPLEMENT,
                                     STUB_EVIDENCE if step == "fix" else None)
        code, out, err = run(hand_args(step, plan, receipt, repo, "no-such-base-ref", flow, cov,
                                       ev if step == "fix" else None))
        text = cov.read_text()
        rows = [ln for ln in text.splitlines()[1:] if ln.strip()]
        ok = (code == 0 and text.startswith("UNITS:") and len(rows) > 0
              and all(" | unknown | " in ln for ln in rows)
              and "| covered |" not in text and "| uncovered |" not in text)
        return ok, f"exit={code} text={text!r} err={err!r}"


COV_PREFIX = "STUB: coverage unavailable: "


def stub_reason(text: str) -> Optional[str]:
    lines = text.splitlines()
    if len(lines) == 1 and lines[0].startswith(COV_PREFIX):
        return lines[0][len(COV_PREFIX):]
    return None


def evidence_unavailable(ev: Path) -> bool:
    try:
        return json.loads(ev.read_text()).get("available") is False
    except (OSError, ValueError):
        return False


def t9_zero_implement_no_headings():
    # An implement plan with no ### Step N headings parses zero units: it must not read as a clean table.
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        plan.write_text("# Plan\n\nNo step headings here.\n", encoding="utf-8")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                                    STUB_RECEIPT, STUB_IMPLEMENT)
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov))
        text = cov.read_text()
        reason = stub_reason(text)
        ocode, oout = outstanding(flow)
        got = unavailable_reason(oout, "implement")
        ok = (code == 2 and reason == "plan has no ### Step N headings" and out == ""
              and ocode == 0 and got == reason)
        return ok, f"exit={code} text={text!r} outstanding reason={got!r} err={err!r}"


def t9_fix_no_table():
    # A fix plan that declares '## Doing it: 2' but has no parsable table: STUB, and evidence available:false.
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "fix")
        plan.write_text("# Action plan\n\n## Doing it: 2\n\nNo table here.\n\n## Deferred: 0\n", encoding="utf-8")
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, "2026-10-30T12:05:00Z fix taken-over", "fix",
                                     STUB_RECEIPT, STUB_IMPLEMENT, STUB_EVIDENCE)
        code, out, err = run(hand_args("fix", plan, receipt, repo, base, flow, cov, ev))
        text = cov.read_text()
        reason = stub_reason(text)
        ev_ok = evidence_unavailable(ev)
        ok = code == 2 and reason == "action plan has no parsable Doing it rows" and ev_ok
        return ok, f"exit={code} text={text!r} evidence_unavailable={ev_ok} err={err!r}"


def t9_fix_declares_zero():
    # A fix plan that declares '## Doing it: 0' is a legitimate empty plan: UNITS: 0, exit 0, no STUB.
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "fix")
        plan.write_text("# Action plan\n\n## Doing it: 0\n\n## Deferred: 0\n", encoding="utf-8")
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, "2026-10-30T12:05:00Z fix taken-over", "fix",
                                     STUB_RECEIPT, STUB_IMPLEMENT, STUB_EVIDENCE)
        code, out, err = run(hand_args("fix", plan, receipt, repo, base, flow, cov, ev))
        text = cov.read_text()
        ocode, oout = outstanding(flow)
        ok = (code == 0 and text.splitlines()[:1] == ["UNITS: 0"] and stub_reason(text) is None
              and ocode == 0 and "fix:coverage-unavailable" not in oout)
        return ok, f"exit={code} text={text!r} outstanding={oout!r} err={err!r}"


EXAMPLE = "## Doing it: 2\n\n| Item | File |\n|------|------|\n| a | x.py |\n| b | y.py |\n"
ZERO = "## Doing it: 0\n\n## Deferred: 0\n"
NO_ROWS_STUB = "action plan has no parsable Doing it rows"


def fix_run(plan_text: str):
    """Run fix --hand-finished over plan_text; return (exit code, coverage text, stderr)."""
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "fix")
        plan.write_text(plan_text, encoding="utf-8")
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, "2026-10-30T12:05:00Z fix taken-over", "fix",
                                     STUB_RECEIPT, STUB_IMPLEMENT, STUB_EVIDENCE)
        code, _, err = run(hand_args("fix", plan, receipt, repo, base, flow, cov, ev))
        return code, cov.read_text(), err


def expect_no_rows_stub(plan_text: str):
    code, text, err = fix_run(plan_text)
    return code == 2 and stub_reason(text) == NO_ROWS_STUB, f"exit={code} text={text!r} err={err!r}"


def expect_units(plan_text: str, count: int):
    code, text, err = fix_run(plan_text)
    return code == 0 and text.splitlines()[:1] == [f"UNITS: {count}"], f"exit={code} text={text!r} err={err!r}"


def t9_fix_later_round_zero():
    return expect_no_rows_stub("## Doing it: 2\n\nNo table.\n\n## Deferred: 0\n\n## Doing it: 0\n")


def t9_fix_fenced_zero():
    return expect_no_rows_stub("```\n## Doing it: 0\n```\n\n## Doing it: 2\n\nNo table.\n")


def t9_fix_fenced_example_then_zero():
    return expect_units("```\n" + EXAMPLE + "```\n\n" + ZERO, 0)


def t9_fix_fenced_example_then_no_table():
    return expect_no_rows_stub("```\n" + EXAMPLE + "```\n\n## Doing it: 2\n\nNo table.\n")


def t9_fix_mixed_and_long_fences():
    for text in ("```\n~~~\n```\n\n" + ZERO,
                 "````markdown\n```\n" + EXAMPLE + "```\n````\n\n" + ZERO,
                 "~~~\n```\n" + EXAMPLE + "~~~\n\n" + ZERO):
        ok, detail = expect_units(text, 0)
        if not ok:
            return ok, f"plan={text!r} {detail}"
    return expect_no_rows_stub("````\n```\n## Doing it: 0\n```\n````\n\n## Doing it: 2\n")


def t9_fix_table_still_read():
    real = "## Doing it: 2\n\n| Item | File |\n|------|------|\n| one | src/one.py |\n| two | src/two.py |\n"
    wrapped = real.replace("\n\n|", "\n\n```\n|") + "```\n"
    for text in (wrapped, "```\n" + real + "```\n", "```\nunclosed\n\n" + real):
        # A whole plan inside a closed fence has no real heading: hand-finished reports it as unreadable
        check = expect_no_rows_stub if text.startswith("```\n## ") else (lambda t: expect_units(t, 2))
        ok, detail = check(text)
        if not ok:
            return ok, f"plan={text!r} {detail}"
    return True, ""


def t11_evidence_out_escape():
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "fix")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z fix taken-over", "fix",
                                    STUB_RECEIPT, "UNITS: 9\n")
        escaped = root / "escaped.evidence.json"
        code, _, err = run(hand_args("fix", plan, receipt, repo, base, flow, cov, escaped))
        lines = cov.read_text().splitlines()
        ok = (code == 2 and len(lines) == 1
              and lines[0].startswith("STUB: coverage unavailable: --evidence-out must be under ")
              and not escaped.exists())
        return ok, f"exit={code} lines={lines!r} escaped={escaped.exists()} err={err!r}"


def t10_bad_ref_fix():
    # --base=-x is rejected by the ref check: the STUB records the reason, and evidence is available:false.
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "fix")
        flow = root / "flow"
        receipt, cov, ev = make_flow(flow, "2026-10-30T12:05:00Z fix taken-over", "fix",
                                     STUB_RECEIPT, STUB_IMPLEMENT, STUB_EVIDENCE)
        args = hand_args("fix", plan, receipt, repo, base, flow, cov, ev)
        i = args.index("--base")
        args[i:i + 2] = ["--base=-x"]
        code, out, err = run(args)
        text = cov.read_text()
        reason = stub_reason(text)
        ev_ok = evidence_unavailable(ev)
        ok = (code == 2 and reason is not None and reason.startswith("invalid ref ") and ev_ok)
        return ok, f"exit={code} text={text!r} evidence_unavailable={ev_ok} err={err!r}"


def t10_non_utf8_plan():
    # A non-UTF-8 plan cannot be read: exit 2 with a 'Cannot read plan' STUB.
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        plan.write_bytes(b"# Plan\n\n### Step 1\n\n\xff\xfe bad bytes\n")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                                    STUB_RECEIPT, STUB_IMPLEMENT)
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov))
        text = cov.read_text()
        reason = stub_reason(text)
        ok = code == 2 and reason is not None and reason.startswith("Cannot read plan")
        return ok, f"exit={code} text={text!r} err={err!r}"


def t10_non_utf8_receipt():
    # Hand-finished never reads the receipt, so a non-UTF-8 receipt cannot block the table.
    with tempfile.TemporaryDirectory() as tmp:
        root, repo, base, plan = setup(tmp, "implement")
        flow = root / "flow"
        receipt, cov, _ = make_flow(flow, "2026-10-30T12:05:00Z implement taken-over", "implement",
                                    STUB_RECEIPT, STUB_IMPLEMENT)
        receipt.write_bytes(b"Decision: OK\n\xff\xfe OUTSTANDING: \xff\n")
        code, out, err = run(hand_args("implement", plan, receipt, repo, base, flow, cov))
        text = cov.read_text()
        ok = code == 0 and out.startswith("UNITS:") and text.startswith("UNITS:")
        return ok, f"exit={code} out={out!r} err={err!r}"


CASES = [
    ("T1 implement hand-finished (taken-over log) writes a table", t1a),
    ("T1 implement hand-finished (accepted log) writes a table", t1b),
    ("T2 fix hand-finished writes table and available evidence", t2),
    ("T3 malformed OUTSTANDING block ignored in hand-finished, exit 2 without it", t3_malformed),
    ("T3 valid OUTSTANDING line yields no declared row", t3_valid_declared_ignored),
    ("T4 implement unavailable: STUB line and verifier reason", lambda: t4("implement")),
    ("T4 fix unavailable: STUB line, evidence and verifier reason", lambda: t4("fix")),
    ("T4 plain STUB keeps 'STUB coverage file' reason", t4_plain_stub),
    ("T5 --hand-finished without --coverage-out exits 2", t5_requires_coverage_out),
    ("T5 missing receipt is allowed", t5_missing_receipt),
    ("T6 implement --coverage-out writes the stdout table", t6),
    ("T7 implement unmodified step is uncovered and reaches the outstanding set", t7_uncovered_implement),
    ("T7 fix unmodified Doing-it row is uncovered and reaches the outstanding set", t7_uncovered_fix),
    ("T8 implement bad --base yields unknown rows only", lambda: t8_bad_base("implement")),
    ("T8 fix bad --base yields unknown rows only", lambda: t8_bad_base("fix")),
    ("T9 implement hand-finished with no ### Step headings is a STUB, exit 2", t9_zero_implement_no_headings),
    ("T9 fix hand-finished with no parsable Doing-it rows is a STUB, exit 2", t9_fix_no_table),
    ("T9 fix hand-finished declaring '## Doing it: 0' writes UNITS: 0, exit 0", t9_fix_declares_zero),
    ("T9 fix a later round's '## Doing it: 0' does not count", t9_fix_later_round_zero),
    ("T9 fix a fenced '## Doing it: 0' does not count", t9_fix_fenced_zero),
    ("T9 fix a fenced example table before a real zero yields no units", t9_fix_fenced_example_then_zero),
    ("T9 fix a fenced example table is not read as the plan's units", t9_fix_fenced_example_then_no_table),
    ("T9 fix a fence closes only on the same character, at least as long", t9_fix_mixed_and_long_fences),
    ("T9 fix a fenced or unclosed-fence real table is not silently emptied", t9_fix_table_still_read),
    ("T11 an escaping --evidence-out writes the coverage STUB only", t11_evidence_out_escape),
    ("T10 fix hand-finished with --base=-x writes an invalid-ref STUB and unavailable evidence", t10_bad_ref_fix),
    ("T10 implement hand-finished with a non-UTF-8 plan writes a Cannot read plan STUB", t10_non_utf8_plan),
    ("T10 implement hand-finished with a non-UTF-8 receipt still writes a table", t10_non_utf8_receipt),
]


def main() -> None:
    h = Harness("Hand-finished coverage (flow-verify-receipt)")
    for name, fn in CASES:
        try:
            passed, detail = fn()
        except Exception as e:
            passed, detail = False, f"raised {type(e).__name__}: {e}"
        h.test_result(name, passed, detail)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
