#!/usr/bin/env python3
"""
Run the suitability acceptance cases against the real model, through `suitability.judge`, the same function the
driver uses. Each case's verdict, ticket kind and step count are compared with the fixture. A failed check (the
model could not answer) counts as an error. Prints each mismatch and exits 1 on any; exits 0 when all match.

Not part of `just check`: it calls the model. Run it with `just suitability-eval`.
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.flow3 import repoconfig, suitability  # noqa: E402
from scripts.flow3.context import Ctx  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "flow3_suitability_cases.json"
CASE_KEYS = {"text", "verdict", "ticket_kind", "steps"}
KINDS = {"build", "experiment", "investigation", "human_action", "mixed", None}


class FixtureError(Exception):
    """The fixture file is malformed: names the case and the problem."""


def load_cases(path: Path) -> List[Dict[str, Any]]:
    """Read and strictly validate the fixture. Unknown keys or values raise FixtureError."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FixtureError("cannot read %s: %s" % (path, exc))
    if not isinstance(raw, list) or not raw:
        raise FixtureError("%s must be a non-empty list of cases" % path.name)
    for n, case in enumerate(raw, 1):
        where = "case %d" % n
        if not isinstance(case, dict):
            raise FixtureError("%s is not an object" % where)
        extra = set(case) - CASE_KEYS
        missing = CASE_KEYS - set(case)
        if extra or missing:
            raise FixtureError("%s: unknown keys %s, missing keys %s" % (where, sorted(extra), sorted(missing)))
        if not isinstance(case["text"], str) or not case["text"].strip():
            raise FixtureError("%s: text must be a non-empty string" % where)
        if case["verdict"] not in suitability.VERDICTS:
            raise FixtureError("%s: unknown verdict %r" % (where, case["verdict"]))
        if case["ticket_kind"] not in KINDS:
            raise FixtureError("%s: unknown ticket_kind %r" % (where, case["ticket_kind"]))
        if type(case["steps"]) is not int or case["steps"] < 0:
            raise FixtureError("%s: steps must be a whole number of 0 or more" % where)
    return raw


def _ctx(flow_dir: Path) -> Ctx:
    """A context for the check: this checkout's config, and a scratch flow directory for the events."""
    try:
        cfg = repoconfig.load(ROOT)
    except repoconfig.ConfigError:
        cfg = repoconfig.parse(repoconfig.render({"check": {"full": "true"}}))  # no flow.yaml here: the defaults
    flow = FlowDir(flow_dir)
    (flow_dir / "state.json").write_text(json.dumps({"repo": "suitability-eval", "issue": 0, "title": "eval",
                                                     "repo_root": str(ROOT), "worktree": "", "data": {}}))
    return Ctx(flow=flow, cfg=cfg, repo_root=ROOT, provider=None)  # type: ignore[arg-type]


def main() -> int:
    try:
        cases = load_cases(FIXTURE)
    except FixtureError as exc:
        print("fixture error: %s" % exc, file=sys.stderr)
        return 1
    scratch = Path(tempfile.mkdtemp(prefix="flow3-suit-eval-"))
    try:
        ctx = _ctx(scratch)
        mismatches = 0
        for n, case in enumerate(cases, 1):
            j = suitability.judge(ctx, case["text"], False)
            problems = []
            if j.cause == "check_failed":
                problems.append("the check failed: %s" % (j.error or "no detail"))
            if j.verdict != case["verdict"]:
                problems.append("verdict %s, want %s" % (j.verdict, case["verdict"]))
            if j.ticket_kind != case["ticket_kind"]:
                problems.append("kind %s, want %s" % (j.ticket_kind, case["ticket_kind"]))
            if len(j.steps) != case["steps"]:
                problems.append("%d steps, want %d" % (len(j.steps), case["steps"]))
            if problems:
                mismatches += 1
                print("case %d MISMATCH (%s): %s" % (n, case["text"][:60].replace("\n", " "), "; ".join(problems)))
        if mismatches:
            print("%d of %d cases mismatched" % (mismatches, len(cases)))
            return 1
        print("all %d cases match" % len(cases))
        return 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
