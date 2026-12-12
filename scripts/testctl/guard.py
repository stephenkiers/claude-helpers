"""
The test guard: what a ticket adds to the test suite, against per-ticket caps.

It compares the test units at the merge base of `--base` and HEAD with the units at HEAD, and counts only what
the ticket adds. A unit whose id is new is `new`; one whose id exists with a different body is `changed` and is
reported apart, never counted against a cap. A unit that moved (same name and body, its old id gone) counts as
nothing.

Caps (per ticket; `tests.caps` in flow.yaml, or `--config`, can change each one):
- large: new `large` units (subprocess, git, socket, fake model in the call closure) <= 2.
- ratio: added test lines <= max(150, 1.5 x added non-test code lines).
- owner: new misplaced test files <= 0.
- doc: new checks that depend only on text from non-code files (or literals) <= 3.
- patch: each new unit patches <= 2 distinct internals (module attribute assignment, mock.patch, setattr).
- nocheck: new units with no check (none in the body, in a same-file helper it calls, or in a caller that checks
  what it returns) <= 0.
- roulette: new units with more than 8 checks that carry no message or name <= 0.
- dup: new units whose body (name, docstring and line info left out) equals another unit's at head <= 0.
- shape: groups of 3+ units in one file, at least one new, whose ASTs match once literals are placeholders <= 0.

`dup` compares against units in every suite file at head that contains the new unit's longest body line (a cheap
text filter), so a copy reformatted beyond that line is missed.

A breach is lifted by a reason of 8 words or more in the reasons file, `{"<cap>": {"reason": ..., "by": "human"|
"agent"}}`. Reasons are printed, never judged. Exit 1 on a breach without a reason; `--inform` always exits 0.
"""
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from scripts.testctl import owners, signals
from scripts.testctl.inventory import FileInfo, GitError, GitSource, Source, Unit, git, is_test_file, parse_file, units_of

CAP_IDS = ("large", "ratio", "owner", "doc", "patch", "nocheck", "roulette", "dup", "shape")
DEFAULT_CAPS: Dict[str, Any] = {"large": 2, "ratio": {"floor": 150, "factor": 1.5}, "owner": 0, "doc": 3,
                                "patch": 2, "nocheck": 0, "roulette": 0, "dup": 0, "shape": 0}
CONFIG_KEYS = ("caps", "large_markers")
MIN_REASON_WORDS = 8
CODE_SUFFIXES = frozenset((".py", ".sh", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".swift",
                           ".rb", ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp"))
CAP_LABELS = {"large": "large units", "ratio": "test lines", "owner": "misplaced files", "doc": "doc-only checks",
              "patch": "patches per unit", "nocheck": "units with no check",
              "roulette": "units with >%d unlabelled checks" % signals.ROULETTE_LIMIT,
              "dup": "duplicate bodies", "shape": "same-shape groups"}


class ConfigError(ValueError):
    """The `tests:` config or a reasons file is malformed."""


@dataclass(frozen=True)
class GuardConfig:
    caps: Mapping[str, Any] = field(default_factory=lambda: dict(DEFAULT_CAPS))
    large_markers: Tuple[str, ...] = ()


def _nonneg_int(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError("%s must be a whole number >= 0, got %r" % (where, value))
    return value


def _nonneg_num(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ConfigError("%s must be a number >= 0, got %r" % (where, value))
    return float(value)


def parse_config(raw: Any) -> GuardConfig:
    """The `tests:` mapping -> GuardConfig. Unknown keys are an error. None or {} gives the defaults."""
    if raw is None:
        return GuardConfig()
    if not isinstance(raw, Mapping):
        raise ConfigError("tests: must be a mapping")
    unknown = sorted(set(raw) - set(CONFIG_KEYS))
    if unknown:
        raise ConfigError("tests: unknown key(s) %s (allowed: %s)" % (", ".join(map(str, unknown)),
                                                                       ", ".join(CONFIG_KEYS)))
    caps: Dict[str, Any] = dict(DEFAULT_CAPS)
    raw_caps = raw.get("caps") or {}
    if not isinstance(raw_caps, Mapping):
        raise ConfigError("tests.caps must be a mapping")
    bad = sorted(set(raw_caps) - set(CAP_IDS))
    if bad:
        raise ConfigError("tests.caps: unknown cap(s) %s (allowed: %s)" % (", ".join(map(str, bad)),
                                                                           ", ".join(CAP_IDS)))
    for cap_id, value in raw_caps.items():
        if cap_id == "ratio":
            if isinstance(value, Mapping):
                extra = sorted(set(value) - {"floor", "factor"})
                if extra:
                    raise ConfigError("tests.caps.ratio: unknown key(s) %s (allowed: floor, factor)"
                                      % ", ".join(map(str, extra)))
                caps["ratio"] = {"floor": _nonneg_int(value.get("floor", 150), "tests.caps.ratio.floor"),
                                 "factor": _nonneg_num(value.get("factor", 1.5), "tests.caps.ratio.factor")}
            else:
                caps["ratio"] = {"floor": 150, "factor": _nonneg_num(value, "tests.caps.ratio")}
        else:
            caps[cap_id] = _nonneg_int(value, "tests.caps.%s" % cap_id)
    markers = raw.get("large_markers") or []
    if not isinstance(markers, list) or not all(isinstance(m, str) and m for m in markers):
        raise ConfigError("tests.large_markers must be a list of non-empty strings")
    return GuardConfig(caps=caps, large_markers=tuple(markers))


def load_config_file(path: Path) -> GuardConfig:
    """A JSON file holding the `tests:` mapping (or `{"tests": {...}}`)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("config %s: %s" % (path, exc))
    if isinstance(data, Mapping) and set(data) == {"tests"}:
        data = data["tests"]
    return parse_config(data)


def load_reasons(path: Optional[Path]) -> Dict[str, Dict[str, str]]:
    """{cap: {reason, by}} from the reasons file. A missing file is {}; a malformed one raises ConfigError."""
    if path is None or not Path(path).exists():
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError("reasons %s: %s" % (path, exc))
    if not isinstance(data, Mapping):
        raise ConfigError("reasons %s: must be a JSON object" % path)
    out: Dict[str, Dict[str, str]] = {}
    for cap_id, entry in data.items():
        if cap_id not in CAP_IDS:
            raise ConfigError("reasons %s: unknown cap %r (allowed: %s)" % (path, cap_id, ", ".join(CAP_IDS)))
        if not isinstance(entry, Mapping) or not isinstance(entry.get("reason"), str):
            raise ConfigError("reasons %s: %s needs a reason string" % (path, cap_id))
        by = entry.get("by", "human")
        if by not in ("human", "agent"):
            raise ConfigError("reasons %s: %s.by must be human or agent" % (path, cap_id))
        out[str(cap_id)] = {"reason": " ".join(entry["reason"].split()), "by": str(by)}
    return out


def reason_counts(reason: Mapping[str, str]) -> bool:
    return len(reason.get("reason", "").split()) >= MIN_REASON_WORDS


def render_reason(reason: Mapping[str, str]) -> str:
    text = reason.get("reason", "")
    return text + " (written by the agent)" if reason.get("by") == "agent" else text


# -- diff ----------------------------------------------------------------------------------------

@dataclass
class TestDiff:
    head_paths: List[str]
    base_paths: List[str]
    added_files: List[str]


def changed_test_files(repo: Path, base: str, head: str) -> TestDiff:
    """Suite files that differ between two commits, with renames followed."""
    out = git(repo, ["diff", "-M", "--name-status", "--no-color", base, head, "--", "tests/"])
    head_paths: List[str] = []
    base_paths: List[str] = []
    added: List[str] = []
    for line in out.splitlines():
        parts = line.split("\t")
        status = parts[0][:1]
        if status in ("R", "C") and len(parts) == 3:
            old, new = parts[1], parts[2]
            if status == "R" and is_test_file(old):
                base_paths.append(old)
            if is_test_file(new):
                head_paths.append(new)
                if status == "C" or not is_test_file(old):
                    added.append(new)
        elif len(parts) == 2:
            path = parts[1]
            if not is_test_file(path):
                continue
            if status in ("M", "T", "D"):
                base_paths.append(path)
            if status in ("M", "T", "A"):
                head_paths.append(path)
            if status == "A":
                added.append(path)
    return TestDiff(head_paths=head_paths, base_paths=base_paths, added_files=added)


def added_lines(repo: Path, base: str, head: str) -> Tuple[int, int]:
    """(added test lines, added non-test code lines) from `git diff --numstat`."""
    out = git(repo, ["diff", "--numstat", "--no-color", "--no-renames", base, head])
    tests = code = 0
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or not parts[0].isdigit():
            continue  # binary
        n, path = int(parts[0]), parts[2]
        if path.startswith("tests/"):
            tests += n
        elif Path(path).suffix in CODE_SUFFIXES:
            code += n
    return tests, code


# -- the guard -----------------------------------------------------------------------------------

def classify(head: Source, units: Sequence[Unit], large_markers: Sequence[str] = (),
             parsed: Optional[Mapping[str, FileInfo]] = None) -> List[Dict[str, Any]]:
    """Signals for each unit (all read from `head`). `parsed` holds files already parsed from `head`."""
    analyzer = signals.Analyzer(head, large_markers)
    infos: Dict[str, Optional[FileInfo]] = dict(parsed or {})
    for info in infos.values():
        if info is not None:
            analyzer.add_file(info)
    names: Dict[str, List[str]] = {}
    doc_checks: Dict[str, signals.DocCheck] = {}
    plain: Dict[str, Any] = {}
    out: List[Dict[str, Any]] = []
    for u in units:
        if u.path not in infos:
            text = head.read(u.path)
            infos[u.path] = parse_file(u.path, text) if text is not None else None
            if infos[u.path] is not None:
                analyzer.add_file(infos[u.path])  # type: ignore[arg-type]
        info = infos[u.path]
        if info is None:
            continue
        if u.path not in doc_checks:
            doc_checks[u.path] = signals.DocCheck(info)
            plain[u.path] = signals.plain_helpers(info)
        others: List[str] = []
        if u.name == "main":
            if u.path not in names:
                names[u.path] = [x.name for x in units_of(info)]
            others = names[u.path]
        large = analyzer.large(u, info, others)
        doc_only, checks, unlabelled = signals.unit_checks(info, u, doc_checks[u.path], plain[u.path])
        out.append({"id": u.id, "size": "large" if large else "small", "why": large.reason if large else "",
                    "doc_only": doc_only,
                    "patches": signals.patch_count(info, u), "lines": u.lines,
                    "checks": checks, "unlabelled": unlabelled, "nocheck": False})
    known = {p: i for p, i in infos.items() if i is not None}
    no_direct = {row["id"] for row in out if not row["checks"]}
    nocheck = set(signals.no_check_units([u for u in units if u.id in no_direct and u.path in known], known))
    for row in out:
        row["nocheck"] = row["id"] in nocheck
    return out


def _cap_entry(cap_id: str, value: float, limit: float, reasons: Mapping[str, Mapping[str, str]],
               detail: str = "") -> Dict[str, Any]:
    entry: Dict[str, Any] = {"value": value, "cap": limit, "status": "ok"}
    if detail:
        entry["detail"] = detail
    if value > limit:
        reason = reasons.get(cap_id)
        if reason is not None and reason_counts(reason):
            entry["status"] = "reasoned"
            entry["reason"] = dict(reason)
        else:
            entry["status"] = "over"
            if reason is not None:
                entry["reason_ignored"] = "under %d words" % MIN_REASON_WORDS
    return entry


def evaluate(units: List[Dict[str, Any]], changed: List[str], test_lines: int, code_lines: int,
             misplaced: List[owners.Misplaced], config: GuardConfig,
             reasons: Mapping[str, Mapping[str, str]], dups: Sequence[Mapping[str, Any]] = (),
             shapes: Sequence[Mapping[str, Any]] = ()) -> Dict[str, Any]:
    """The report for already classified new units, with the `dup` and `shape` findings computed across units
    (signals.dup_units, signals.shape_groups). Pure: no git, no files."""
    caps = config.caps
    large = [{"id": u["id"], "why": u["why"]} for u in units if u["size"] == "large"]
    doc_only = [{"id": u["id"], "count": u["doc_only"]} for u in units if u["doc_only"]]
    patch_cap = int(caps["patch"])
    patch_heavy = [{"id": u["id"], "patches": u["patches"]} for u in units if u["patches"] > patch_cap]
    ratio = caps["ratio"]
    ratio_limit = max(float(ratio["floor"]), float(ratio["factor"]) * code_lines)
    ratio_limit = int(ratio_limit) if ratio_limit == int(ratio_limit) else round(ratio_limit, 1)
    worst_patch = max([u["patches"] for u in units] or [0])
    nocheck = [u["id"] for u in units if u.get("nocheck")]
    roulette = [{"id": u["id"], "checks": u.get("checks", 0), "unlabelled": u["unlabelled"]} for u in units
                if u.get("unlabelled", 0) > signals.ROULETTE_LIMIT]
    report_caps = {
        "large": _cap_entry("large", len(large), int(caps["large"]), reasons),
        "ratio": _cap_entry("ratio", test_lines, ratio_limit, reasons,
                            "max(%s, %s x %d code lines)" % (ratio["floor"], ratio["factor"], code_lines)),
        "owner": _cap_entry("owner", len(misplaced), int(caps["owner"]), reasons),
        "doc": _cap_entry("doc", sum(d["count"] for d in doc_only), int(caps["doc"]), reasons),
        "patch": _cap_entry("patch", worst_patch, patch_cap, reasons,
                            "%d unit(s) over" % len(patch_heavy) if patch_heavy else ""),
        "nocheck": _cap_entry("nocheck", len(nocheck), int(caps["nocheck"]), reasons),
        "roulette": _cap_entry("roulette", len(roulette), int(caps["roulette"]), reasons),
        "dup": _cap_entry("dup", len(dups), int(caps["dup"]), reasons),
        "shape": _cap_entry("shape", len(shapes), int(caps["shape"]), reasons),
    }
    return {
        "caps": report_caps,
        "new_units": units,
        "changed_units": changed,
        "large": large,
        "added_test_lines": test_lines,
        "added_code_lines": code_lines,
        "misplaced": [{"path": m.path, "why": m.why} for m in misplaced],
        "doc_only": doc_only,
        "patch_heavy": patch_heavy,
        "nocheck": nocheck,
        "roulette": roulette,
        "dup": [dict(d) for d in dups],
        "shape": [dict(g) for g in shapes],
        "reasons": {k: dict(v) for k, v in reasons.items()},
    }


def run_guard(repo: Path, base: str, *, config: Optional[GuardConfig] = None, reasons_path: Optional[Path] = None,
              timings: Optional[Dict[str, float]] = None, head: str = "HEAD") -> Dict[str, Any]:
    """The full guard against the merge base of `base` and `head`. Raises GitError or ConfigError."""
    started = time.monotonic()
    config = config or GuardConfig()
    reasons = load_reasons(reasons_path)
    repo = Path(repo)
    head_sha = git(repo, ["rev-parse", "--verify", "--end-of-options", head + "^{commit}"])
    base_sha = git(repo, ["rev-parse", "--verify", "--end-of-options", base + "^{commit}"])
    try:
        mb = git(repo, ["merge-base", base_sha, head_sha])
    except GitError:
        mb = base_sha  # unrelated histories: compare with the base itself
    diff = changed_test_files(repo, mb, head_sha)
    with GitSource(repo, head_sha) as head_src, GitSource(repo, mb) as base_src:
        parsed: Dict[str, FileInfo] = {}
        head_units = _units(head_src, diff.head_paths, parsed)
        base_units = _units(base_src, diff.base_paths)
        gone = {(u.name, u.body_hash) for uid, u in base_units.items() if uid not in head_units}
        new: List[Unit] = []
        changed: List[str] = []
        for uid, u in head_units.items():
            if uid in base_units:
                if base_units[uid].body_hash != u.body_hash:
                    changed.append(uid)
            elif (u.name, u.body_hash) not in gone:
                new.append(u)
        units = classify(head_src, new, config.large_markers, parsed)
        dups = signals.dup_units(new, _dup_candidates(head_src, new, parsed, head_units))
        shapes = signals.shape_groups(new, head_units.values())
        if timings is None:
            timings = owners.load_timings(repo)
        misplaced = owners.misplaced_files(diff.added_files, head_src, timings)
    test_lines, code_lines = added_lines(repo, mb, head_sha)
    report = evaluate(units, sorted(changed), test_lines, code_lines, misplaced, config, reasons, dups, shapes)
    report["base"] = mb
    report["head"] = head_sha
    report["scan_seconds"] = round(time.monotonic() - started, 2)
    return report


def _dup_candidates(src: Source, new: Sequence[Unit], parsed: Mapping[str, FileInfo],
                    head_units: Mapping[str, Unit]) -> List[Unit]:
    """Units a new unit may duplicate: every unit in the changed files, plus the units of any other suite file at
    head whose text holds one of the new units' longest body lines."""
    out = list(head_units.values())
    probes = {p for p in (signals.probe_line(u, parsed[u.path]) for u in new if u.path in parsed) if p}
    if not probes:
        return out
    for path in src.files("tests/"):
        if path in parsed or not is_test_file(path):
            continue
        text = src.read(path)
        if text is None or not any(p in text for p in probes):
            continue
        info = parse_file(path, text)
        if info is not None:
            out.extend(units_of(info))
    return out


def _units(source: Source, paths: Sequence[str],
           parsed: Optional[Dict[str, FileInfo]] = None) -> Dict[str, Unit]:
    """{unit id: unit} for the suite files; fills `parsed` with each parsed file when given."""
    out: Dict[str, Unit] = {}
    for path in paths:
        text = source.read(path)
        info = parse_file(path, text) if text is not None else None
        if info is not None:
            if parsed is not None:
                parsed[path] = info
            for u in units_of(info):
                out[u.id] = u
    return out


def cap_line(cap_id: str, entry: Mapping[str, Any]) -> str:
    """One line for one cap: `ok (n <= cap)`, `OVER (n > cap)` or `OVER, reason: ...`."""
    label = "%-6s" % cap_id
    value, limit = _num(entry["value"]), _num(entry["cap"])
    if entry["status"] == "ok":
        text = "ok (%s <= %s %s)" % (value, limit, CAP_LABELS[cap_id])
    elif entry["status"] == "reasoned":
        text = "OVER, reason: %s" % render_reason(entry["reason"])
    else:
        text = "OVER (%s > %s %s)" % (value, limit, CAP_LABELS[cap_id])
        if entry.get("reason_ignored"):
            text += "; reason ignored (%s)" % entry["reason_ignored"]
    if entry.get("detail") and entry["status"] != "reasoned":
        text += ", " + entry["detail"]
    return label + " " + text


def _num(v: Any) -> str:
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v)


def render(report: Mapping[str, Any], limit: int = 3) -> List[str]:
    """The plain report, about 15 lines."""
    units = report["new_units"]
    large = report["large"]
    lines = ["%d new test unit(s): %d small, %d large; %d changed" % (
        len(units), len(units) - len(large), len(large), len(report["changed_units"]))]
    for cap_id in CAP_IDS:
        lines.append(cap_line(cap_id, report["caps"][cap_id]))
    for item in large[:limit]:
        lines.append("  large: %s (%s)" % (item["id"], item["why"]))
    if len(large) > limit:
        lines.append("  ... %d more large" % (len(large) - limit))
    for item in report["misplaced"][:limit]:
        lines.append("  misplaced: %s (%s)" % (item["path"], item["why"]))
    if len(report["misplaced"]) > limit:
        lines.append("  ... %d more misplaced" % (len(report["misplaced"]) - limit))
    for item in report["patch_heavy"][:2]:
        lines.append("  patches %d internals: %s" % (item["patches"], item["id"]))
    lines.extend(_finding_lines(report))
    return lines


def _more(items: Sequence[str]) -> str:
    return items[0] + (" (+%d more)" % (len(items) - 1) if len(items) > 1 else "")


def _finding_lines(report: Mapping[str, Any]) -> List[str]:
    """One line per assertion-quality cap that is over (or reasoned), naming the first offender."""
    out: List[str] = []
    caps = report["caps"]
    if report.get("nocheck") and caps["nocheck"]["status"] != "ok":
        out.append("  no check: " + _more(report["nocheck"]))
    if report.get("roulette") and caps["roulette"]["status"] != "ok":
        first = report["roulette"][0]
        out.append("  roulette: " + _more(["%s (%d unlabelled checks)" % (first["id"], first["unlabelled"])]
                                          + [r["id"] for r in report["roulette"][1:]]))
    if report.get("dup") and caps["dup"]["status"] != "ok":
        first = report["dup"][0]
        out.append("  duplicate: " + _more(["%s = %s" % (first["id"], first["same_as"])]
                                           + [d["id"] for d in report["dup"][1:]]))
    if report.get("shape") and caps["shape"]["status"] != "ok":
        first = report["shape"][0]
        out.append("  same shape: " + _more(["%d units in %s, parametrize them" % (len(first["ids"]), first["path"])]
                                            + [g["path"] for g in report["shape"][1:]]))
    return out


def breached(report: Mapping[str, Any]) -> List[str]:
    """Caps over without a counted reason."""
    return [c for c in CAP_IDS if report["caps"][c]["status"] == "over"]


def json_numbers(report: Mapping[str, Any]) -> Dict[str, Any]:
    """The numbers for a flow event: small enough to log on every gate."""
    return {
        "base": report.get("base"), "head": report.get("head"),
        "new_units": len(report["new_units"]), "changed_units": len(report["changed_units"]),
        "large": len(report["large"]), "added_test_lines": report["added_test_lines"],
        "added_code_lines": report["added_code_lines"], "misplaced": len(report["misplaced"]),
        "doc_only": sum(d["count"] for d in report["doc_only"]), "patch_heavy": len(report["patch_heavy"]),
        "nocheck": len(report["nocheck"]), "roulette": len(report["roulette"]), "dup": len(report["dup"]),
        "shape": len(report["shape"]),
        "caps": {c: report["caps"][c]["status"] for c in CAP_IDS},
    }


def scan_all(repo: Path, rev: str = "HEAD", large_markers: Sequence[str] = ()) -> Dict[str, Any]:
    """Every unit in every suite at `rev`, classified. For timing the scan and sampling precision."""
    started = time.monotonic()
    with GitSource(repo, rev) as src:
        paths = [p for p in src.files("tests/") if is_test_file(p)]
        parsed: Dict[str, FileInfo] = {}
        units = list(_units(src, paths, parsed).values())
        classified = classify(src, units, large_markers, parsed)
    return {"files": len(paths), "units": classified, "scan_seconds": round(time.monotonic() - started, 2)}

