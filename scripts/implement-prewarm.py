#!/usr/bin/env python3
"""implement-prewarm.py: compute and resolve the pre-warmed Round sizing payload.

Usage:
    implement-prewarm.py compute --repo R --scratch D --run-key K --start-sha S --plan P
                                 [--units-json U] [--key-sha SHA]
    implement-prewarm.py resolve --repo R --scratch D --run-key K --start-sha S --plan P
                                 [--units-json U] --post-gate-sha SHA

compute writes <scratch>/prewarm.json atomically (temp file in the same directory, then
os.replace). resolve reuses that file only when every key field matches and its key_sha
equals --post-gate-sha exactly; any other state recomputes from --post-gate-sha. Both
paths go through compute_payload, so a recomputed payload equals the one compute writes.
Only the evidence files prewarm.json and prewarm-outcome.txt are written. A cached payload
that does not match the schema is treated as miss-invalid and recomputed.

Exit codes:
  compute: 0 written; 1 failed (no prewarm.json or temp file left behind).
  resolve: 0 on hit or any miss; 2 on an invalid --start-sha or --post-gate-sha, a failed
  recompute, or a failed outcome-file write (in that case nothing is printed to stdout).
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple, TypedDict

SCHEMA_VERSION = 1
PREWARM_FILE = "prewarm.json"
OUTCOME_FILE = "prewarm-outcome.txt"
FORCED_CLASSES = ("full",)

_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}")
_REQUIRED_FIELDS = (
    "run_key",
    "start_sha",
    "key_sha",
    "plan_sha256",
    "units_sha256",
    "payload",
    "computed_at",
)
_KEY_FIELDS = ("run_key", "start_sha", "plan_sha256", "units_sha256")


class RoundSizing(TypedDict):
    """The round_sizing object of the payload."""

    changed_paths: List[str]
    test_paths: List[str]
    non_test_paths: List[str]
    round2_tests_required: bool
    forced_class: Optional[Literal["full"]]


class Payload(TypedDict):
    """The payload object of prewarm.json."""

    round_sizing: RoundSizing
    planned_paths: Optional[List[str]]


def _is_str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _valid_payload(obj: object) -> bool:
    """True when obj has the agreed payload shape (see Payload and RoundSizing)."""
    if not isinstance(obj, dict) or "round_sizing" not in obj or "planned_paths" not in obj:
        return False
    sizing = obj["round_sizing"]
    if not isinstance(sizing, dict):
        return False
    for field in ("changed_paths", "test_paths", "non_test_paths"):
        if field not in sizing or not _is_str_list(sizing[field]):
            return False
    if not isinstance(sizing.get("round2_tests_required"), bool):
        return False
    if "forced_class" not in sizing:
        return False
    forced_class = sizing["forced_class"]
    if forced_class is not None and forced_class not in FORCED_CLASSES:
        return False
    planned = obj["planned_paths"]
    return planned is None or _is_str_list(planned)


def _load_module(module_name: str, filename: str) -> ModuleType:
    """Load a sibling script by file name, the same way plan-test-paths.py does."""
    path = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"no import spec for {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_anti_cheat = _load_module("anti_cheat_scan", "anti-cheat-scan.py")
_zero_units = _load_module("zero_units", "zero_units.py")

is_test_path: Callable[[str], bool] = _anti_cheat.is_test_path
parse_tests_section: Callable[[str], Optional[str]] = _zero_units.parse_tests_section
parse_targets: Callable[[str], Optional[List[str]]] = _zero_units.parse_targets
has_nonblank_tests_content: Callable[[str], bool] = (
    _zero_units.has_nonblank_tests_content
)


def is_full_sha(value: object) -> bool:
    """True when value is exactly 40 lowercase hex characters."""
    return isinstance(value, str) and _FULL_SHA_RE.fullmatch(value) is not None


def _git(repo: Path, *args: str) -> str:
    """Run a read-only git command in repo and return its stdout."""
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def compute_payload(
    repo: Path, start_sha: str, key_sha: str, plan_path: Path
) -> Payload:
    """Compute the round-sizing payload for the diff start_sha..key_sha and the plan."""
    if not is_full_sha(start_sha):
        raise ValueError("--start-sha is not a full 40-hex SHA")
    diff = _git(repo, "diff", "--name-only", "-z", "--end-of-options", start_sha, key_sha)
    changed_paths = sorted({entry for entry in diff.split("\0") if entry})
    test_paths = [p for p in changed_paths if is_test_path(p)]
    non_test_paths = [p for p in changed_paths if not is_test_path(p)]

    plan_text = plan_path.read_text(encoding="utf-8")
    section = parse_tests_section(plan_text)
    round2_tests_required = section is not None and has_nonblank_tests_content(section)
    forced_class: Optional[Literal["full"]] = (
        "full" if round2_tests_required or not changed_paths else None
    )

    planned_paths: Optional[List[str]]
    if changed_paths:
        planned_paths = list(changed_paths)
    elif section is not None:
        planned_paths = parse_targets(section)
    else:
        planned_paths = None

    return Payload(
        round_sizing=RoundSizing(
            changed_paths=changed_paths,
            test_paths=test_paths,
            non_test_paths=non_test_paths,
            round2_tests_required=round2_tests_required,
            forced_class=forced_class,
        ),
        planned_paths=planned_paths,
    )


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_key(
    run_key: str,
    start_sha: str,
    key_sha: str,
    plan_path: Path,
    units_json: Optional[Path],
) -> Dict[str, Any]:
    """Return the key fields that identify a prewarm record."""
    units_sha256: Optional[str] = None
    if units_json is not None and units_json.exists():
        units_sha256 = _sha256_file(units_json)
    return {
        "run_key": run_key,
        "start_sha": start_sha,
        "key_sha": key_sha,
        "plan_sha256": _sha256_file(plan_path),
        "units_sha256": units_sha256,
    }


def _cached_record(raw: str) -> Optional[Dict[str, Any]]:
    """Return the parsed record when it is a well-formed v1 document, else None."""
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(doc, dict):
        return None
    version = doc.get("schema_version")
    if isinstance(version, bool) or version != SCHEMA_VERSION:
        return None
    if any(field not in doc for field in _REQUIRED_FIELDS):
        return None
    if not is_full_sha(doc["key_sha"]):
        return None
    if not all(isinstance(doc[f], str) for f in ("run_key", "start_sha", "plan_sha256")):
        return None
    if doc["units_sha256"] is not None and not isinstance(doc["units_sha256"], str):
        return None
    if not _valid_payload(doc["payload"]):
        return None
    return doc


def resolve(
    repo: Path,
    scratch: Path,
    run_key: str,
    start_sha: str,
    plan_path: Path,
    units_json: Optional[Path],
    post_gate_sha: str,
) -> Tuple[str, Dict[str, Any]]:
    """Return (outcome, payload), reusing the cached payload only on an exact hit."""
    path = scratch / PREWARM_FILE
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "miss-absent", compute_payload(repo, start_sha, post_gate_sha, plan_path)
    except (OSError, UnicodeDecodeError):
        return "miss-invalid", compute_payload(repo, start_sha, post_gate_sha, plan_path)

    doc = _cached_record(raw)
    if doc is None:
        outcome = "miss-invalid"
    else:
        current = build_key(run_key, start_sha, post_gate_sha, plan_path, units_json)
        if any(doc[field] != current[field] for field in _KEY_FIELDS):
            outcome = "miss-key"
        elif doc["key_sha"] != post_gate_sha:
            outcome = "miss-sha"
        else:
            return "hit", doc["payload"]
    return outcome, compute_payload(repo, start_sha, post_gate_sha, plan_path)


def cmd_compute(args: argparse.Namespace) -> int:
    """Write <scratch>/prewarm.json atomically; exit 1 on any failure."""
    repo = Path(args.repo)
    scratch = Path(args.scratch)
    plan = Path(args.plan)
    units = Path(args.units_json) if args.units_json else None
    tmp_path: Optional[str] = None
    try:
        if not is_full_sha(args.start_sha):
            raise ValueError("--start-sha is not a full 40-hex SHA")
        if args.key_sha is not None:
            key_sha: str = args.key_sha
        else:
            key_sha = _git(repo, "rev-parse", "HEAD").strip()
        if not is_full_sha(key_sha):
            raise ValueError("key SHA is not a full 40-hex SHA")

        key = build_key(args.run_key, args.start_sha, key_sha, plan, units)
        document: Dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            **key,
            "payload": compute_payload(repo, args.start_sha, key_sha, plan),
            "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        text = json.dumps(document, indent=2, sort_keys=True) + "\n"

        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=scratch,
            prefix=".prewarm-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, scratch / PREWARM_FILE)
        tmp_path = None
        return 0
    except Exception as e:  # pylint: disable=broad-except
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        print(f"PREWARM-COMPUTE: failed {e}", file=sys.stderr)
        return 1


def _write_outcome(scratch: Path, line: str) -> None:
    """Write the outcome line to <scratch>/prewarm-outcome.txt atomically."""
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=scratch,
            prefix=".prewarm-outcome-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, scratch / OUTCOME_FILE)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def cmd_resolve(args: argparse.Namespace) -> int:
    """Write the outcome file, then print the payload to stdout and the outcome to stderr."""
    scratch = Path(args.scratch)
    try:
        (scratch / OUTCOME_FILE).unlink(missing_ok=True)
    except OSError:
        pass
    if not is_full_sha(args.post_gate_sha):
        print("PREWARM: invalid --post-gate-sha (not a full 40-hex SHA)", file=sys.stderr)
        return 2
    if not is_full_sha(args.start_sha):
        print("PREWARM: invalid --start-sha (not a full 40-hex SHA)", file=sys.stderr)
        return 2
    units = Path(args.units_json) if args.units_json else None
    try:
        outcome, payload = resolve(
            Path(args.repo),
            scratch,
            args.run_key,
            args.start_sha,
            Path(args.plan),
            units,
            args.post_gate_sha,
        )
    except Exception as e:  # pylint: disable=broad-except
        print(f"PREWARM: recompute-failed {e}", file=sys.stderr)
        return 2

    line = f"PREWARM: {outcome}"
    try:
        _write_outcome(scratch, line)
    except OSError as e:
        print(f"PREWARM: failed to write outcome file: {e}", file=sys.stderr)
        return 2
    print(json.dumps(payload, indent=2, sort_keys=True))
    print(line, file=sys.stderr)
    return 0


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", required=True, help="Repository path")
    parser.add_argument("--scratch", required=True, help="Run scratch directory")
    parser.add_argument("--run-key", required=True, help="Run key")
    parser.add_argument("--start-sha", required=True, help="Full 40-hex start SHA")
    parser.add_argument("--plan", required=True, help="Path to plan.md")
    parser.add_argument("--units-json", default=None, help="Optional units.json path")


def main(argv: List[str]) -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Compute and resolve the pre-warmed Round sizing",
        prog="implement-prewarm.py",
    )
    subparsers = parser.add_subparsers(dest="mode", required=True)

    compute_parser = subparsers.add_parser("compute", help="Write prewarm.json")
    _add_common_args(compute_parser)
    compute_parser.add_argument("--key-sha", default=None, help="Full 40-hex key SHA")

    resolve_parser = subparsers.add_parser("resolve", help="Reuse or recompute")
    _add_common_args(resolve_parser)
    resolve_parser.add_argument(
        "--post-gate-sha", required=True, help="Full 40-hex post-gate SHA"
    )

    args = parser.parse_args(argv[1:])
    if args.mode == "compute":
        return cmd_compute(args)
    return cmd_resolve(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
