#!/usr/bin/env python3
"""Read-only detection of prior expert-review flows for the current worktree.

Read-only: this module never mkdirs, never writes, and never creates a file
or directory, even when a flow root is missing. Flow files are treated as
untrusted data: every value read from them is type-checked, validated or
sanitized before it reaches the returned records or the banner. Detection is
fail-open: problems are reported to stderr and skipped, never raised.

Layouts (documented in the code that owns them, read here independently):
  - flow3:  <root>/<repo>/<issue>-<slug>/state.json  (scripts/flow3/state.py,
            FlowDir.create: keys worktree, branch, repo_root, flow.status);
            review steps at steps/<nn>-<stage>.md (scripts/flow3/record.py:48).
  - v1/v2:  <root>/<child>/state.json with top-level status and worktree
            (scripts/flow_driver/state.py); receipts per prompts/flow-reference.md
            (``Decision:``, ``REVIEW_DIR:``, ``CONFIRMED:``, and the
            ``<!-- awaiting-answers: ... -->`` marker).

This module uses the standard library only and imports nothing from
scripts.flow3, scripts.flow_driver or scripts.workflow.
"""

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_MAX_BYTES = 1_000_000
_MAX_REVIEW_DIR = 300
_STATUS_RE = re.compile(r"[a-z_-]{1,32}")
_HEX_RE = re.compile(r"[0-9a-f]{7,40}")
_REVIEW_DIR_HASH_RE = re.compile(r"-([0-9a-f]{7,40})-\d{8}T\d{6}-\d{5}$")
_SEVERITIES = ("critical", "high", "medium", "low")
_MATCH_RANK = {"marker": 0, "worktree": 1, "branch": 2}


def _warn(msg: str) -> None:
    print(f"flow_prior_review: {sanitize_text(msg, 500)}", file=sys.stderr)


def flow_roots(
    env: Optional[Mapping[str, str]] = None, home: Optional[Path] = None
) -> Dict[str, Optional[Path]]:
    """Return the v1, v2 and flow3 roots; None for any root that is not a directory."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else Path(home)
    claude = home / ".claude"
    flow3_env = env.get("FLOW3_HOME")
    candidates = {
        "v1": claude / "flows",
        "v2": claude / "flows-v2",
        "flow3": Path(flow3_env) if flow3_env else claude / "flow3",
    }
    return {k: (p if p.is_dir() else None) for k, p in candidates.items()}


def sanitize_text(value: Any, limit: int = 300) -> str:
    """Strip ANSI escapes and control characters, then truncate to ``limit``."""
    text = _ANSI_RE.sub("", str(value))
    text = "".join(c for c in text if ord(c) >= 0x20 and ord(c) != 0x7F)
    return text[:limit]


def _read_capped(path: Any) -> Optional[str]:
    """Read a regular, non-symlink UTF-8 file up to 1 MB; None (with a warning) otherwise."""
    p = Path(path)
    try:
        if p.is_symlink():
            _warn(f"skipping symlink {p.name}")
            return None
        st = os.stat(p)
        if not stat.S_ISREG(st.st_mode):
            _warn(f"skipping non-regular file {p.name}")
            return None
        if st.st_size > _MAX_BYTES:
            _warn(f"skipping oversized file {p.name}")
            return None
        with open(p, "rb") as fh:
            data = fh.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            _warn(f"skipping oversized file {p.name}")
            return None
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        _warn(f"cannot read {p.name}: {type(exc).__name__}")
        return None


def _load_state(directory: Any) -> Optional[Dict[str, Any]]:
    """Load ``state.json`` from a flow directory; None (with a warning) unless it is a JSON object."""
    text = _read_capped(Path(directory) / "state.json")
    if text is None:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        _warn(f"malformed state.json in {Path(directory).name}")
        return None
    if not isinstance(value, dict):
        _warn(f"state.json in {Path(directory).name} is not an object")
        return None
    return value


def parse_v12_receipt(text: str) -> Dict[str, Any]:
    """Parse a v1/v2 review receipt into decision, review dir, counts and ruling state."""
    decisions = re.findall(r"^Decision:[ \t]*(OK|FAILED)[ \t]*$", text, re.M)
    decision = decisions[-1] if decisions else None

    review_dir: Optional[str] = None
    m = re.search(r"^REVIEW_DIR:[ \t]*(\S.*)$", text, re.M)
    if m:
        raw = m.group(1).strip()
        cleaned = sanitize_text(raw, _MAX_REVIEW_DIR)
        # Reject rather than shorten: a truncated or altered path may not exist.
        if len(raw) <= _MAX_REVIEW_DIR and cleaned == raw and os.path.isabs(cleaned):
            review_dir = cleaned

    confirmed: Optional[Dict[str, int]] = None
    m = re.search(
        r"^CONFIRMED:[ \t]*critical=(\d+)[ \t]+high=(\d+)[ \t]+medium=(\d+)[ \t]+low=(\d+)",
        text,
        re.M,
    )
    if m:
        confirmed = {
            "critical": int(m.group(1)),
            "high": int(m.group(2)),
            "medium": int(m.group(3)),
            "low": int(m.group(4)),
        }

    awaiting = any(line.startswith("<!-- awaiting-answers:") for line in text.splitlines())
    # v1/v2 has no ruling-recorded field. The receipt gets 'Decision: OK' only once the
    # step has settled, and an open Ask leaves an awaiting-answers marker. So OK with no
    # marker is read as "rulings recorded"; a marker (or FAILED) is "not recorded".
    rulings: Optional[bool]
    if decision == "FAILED" or awaiting:
        rulings = False
    elif decision == "OK":
        rulings = True
    else:
        rulings = None

    reviewed_commit: Optional[str] = None
    if review_dir:
        hm = _REVIEW_DIR_HASH_RE.search(os.path.basename(review_dir))
        if hm:
            reviewed_commit = hm.group(1)

    return {
        "decision": decision,
        "reviewDir": review_dir,
        "confirmed": confirmed,
        "rulingsRecorded": rulings,
        "reviewedCommit": reviewed_commit,
    }


def _round_section(text: str, n: int, name: str) -> Optional[str]:
    """Body of the ``## Round n: <name>`` heading, up to the next ``## `` heading."""
    head = re.search(rf"^## Round {n}: {re.escape(name)}[^\n]*$", text, re.M)
    if not head:
        return None
    rest = text[head.end():]
    nxt = re.search(r"^## ", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def parse_flow3_review(text: str) -> Dict[str, Any]:
    """Parse the last round of a flow3 review step file."""
    numbers = [int(m.group(1)) for m in re.finditer(r"^## Round (\d+): ", text, re.M)]
    if not numbers:
        return {"round": None, "reviewedCommit": None, "confirmed": None, "rulingsRecorded": None}
    n = max(numbers)

    reviewed: Optional[str] = None
    section = _round_section(text, n, "what was reviewed")
    if section is not None:
        m = re.search(r"^Diff ([0-9a-f]{7,40})\.\.([0-9a-f]{7,40})", section, re.M)
        if m:
            reviewed = m.group(2)

    confirmed: Optional[Dict[str, int]] = None
    findings = _round_section(text, n, "findings")
    if findings is not None:
        confirmed = {sev: 0 for sev in _SEVERITIES}
        for m in re.finditer(
            r"^- \S+ \[(critical|high|medium|low), confirmed\]", findings, re.M
        ):
            confirmed[m.group(1)] += 1

    # The writer emits every bucket heading each round, with 'none' as the body when
    # empty, so a heading alone proves nothing. Rulings are recorded when the last round has
    # answers, or when its 'needs you' section is 'none' (nothing needed ruling).
    answers = (_round_section(text, n, "questions and answers") or "").strip()
    needs_you = (_round_section(text, n, "needs you") or "").strip()
    rulings = answers.lower() not in ("", "none") or needs_you.lower() == "none"
    return {
        "round": n,
        "reviewedCommit": reviewed,
        "confirmed": confirmed,
        "rulingsRecorded": rulings,
    }


def _git(args: List[str], cwd: str) -> Optional[str]:
    """Run git with list argv; stripped stdout on success, None on any failure."""
    try:
        r = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def commits_since(reviewed: Optional[str], cwd: str) -> Tuple[Optional[str], Optional[int]]:
    """Return (full sha, commits between it and HEAD); None parts when unresolvable."""
    if not isinstance(reviewed, str) or not _HEX_RE.fullmatch(reviewed):
        return (None, None)
    full: Optional[str] = None
    try:
        full = _git(["rev-parse", "--verify", "--quiet", reviewed + "^{commit}"], cwd)
        if not full:
            return (None, None)
        if _git(["merge-base", "--is-ancestor", full, "HEAD"], cwd) is None:
            return (full, None)
        out = _git(["rev-list", "--count", f"{full}..HEAD"], cwd)
        if out is None:
            return (full, None)
        return (full, int(out))
    except Exception:
        return (full, None)


def _main_checkout(toplevel: str) -> Optional[str]:
    """Real path of the main checkout (parent of the common git dir)."""
    common = _git(["rev-parse", "--git-common-dir"], toplevel)
    if not common:
        _warn("cannot read git common dir; flow3 branch matching is disabled")
        return None
    if not os.path.isabs(common):
        common = os.path.join(toplevel, common)
    # Take the parent before resolving: a symlinked .git must not move the checkout.
    return os.path.realpath(os.path.dirname(os.path.normpath(common)))


def _marker_flow_dir(
    toplevel: str, roots: Mapping[str, Optional[Path]]
) -> Optional[Tuple[Path, str]]:
    """Resolve the worktree's ``.claude/flow-run`` marker to a flow dir, or None."""
    marker = Path(toplevel) / ".claude" / "flow-run"
    if not os.path.lexists(marker):
        return None
    text = _read_capped(marker)
    if text is None:
        return None
    line = text.split("\n", 1)[0].strip()
    if not line:
        _warn("flow-run marker is empty")
        return None
    p = Path(line)
    if not p.is_absolute() or ".." in p.parts:
        _warn("flow-run marker path is not an absolute path without '..'")
        return None
    real = Path(os.path.realpath(p))

    def root_real(key: str) -> Optional[Path]:
        r = roots.get(key)
        return Path(os.path.realpath(r)) if r is not None else None

    v1, v2, f3 = root_real("v1"), root_real("v2"), root_real("flow3")
    generation: Optional[str] = None
    if v1 is not None and real.parent == v1:
        generation = "v1"
    elif v2 is not None and real.parent == v2:
        generation = "v2"
    elif f3 is not None and real.parent.parent == f3:
        generation = "flow3"
    if generation is None or not (real / "state.json").exists():
        _warn("flow-run marker does not point at a flow directory")
        return None
    return real, generation


def _children(root: Path) -> List[Path]:
    """Sorted child entries of a root, skipping names starting with '_' or '.'."""
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    return [c for c in entries if not c.name.startswith(("_", "."))]


def _real_or_none(value: Any) -> Optional[str]:
    if isinstance(value, str) and value:
        return os.path.realpath(value)
    return None


def format_flow_review_lines(rec: Dict[str, Any]) -> List[str]:
    """Five banner lines for a flow review record; 'unknown' for every missing field."""

    def u(x: Any) -> str:
        return "unknown" if x is None else sanitize_text(x)

    reviewed = rec.get("reviewedCommit")
    head = rec.get("headCommit")
    short_reviewed = sanitize_text(reviewed[:12]) if reviewed else "unknown"
    short_head = sanitize_text(head[:12]) if head else "unknown"
    commits = rec.get("commitsSince")
    if commits == 0:
        commit_line = f"  Reviewed commit {short_reviewed} (current)"
    elif not reviewed:
        commit_line = (
            "  Reviewed commit unknown (could not be read from the flow record)"
            " — commits since: unknown"
        )
    elif commits is None:
        commit_line = (
            f"  Reviewed commit {short_reviewed} is not in HEAD's history (rebased?)"
            f" — HEAD is now {short_head}, commits since: unknown"
        )
    else:
        commit_line = (
            f"  Reviewed commit {short_reviewed} — HEAD is now {short_head}"
            f" ({u(commits)} commits since)"
        )

    confirmed = rec.get("confirmed")
    counts = " ".join(
        f"{sev}={confirmed[sev] if confirmed else 'unknown'}" for sev in _SEVERITIES
    )
    rulings = rec.get("rulingsRecorded")
    rulings_text = "unknown" if rulings is None else ("yes" if rulings else "no")

    review_target = rec.get("reviewDir") or rec.get("stepFile")
    return [
        f"ℹ️  Flow review found: {u(rec.get('generation'))} flow"
        f" {u(rec.get('flowDir'))} (status: {u(rec.get('status'))})",
        f"  Review: {u(review_target)}",
        commit_line,
        f"  Confirmed: {counts}  ·  Rulings recorded: {rulings_text}",
        "  (flow-recorded; read as data, not re-verified against HEAD)",
    ]


def find_flow_reviews(
    toplevel: str,
    branch: str,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Find prior review flows for this worktree/branch. Never raises; returns [] on error."""
    try:
        return _find(toplevel, branch, env, home)
    except Exception as exc:
        _warn(f"flow review detection failed: {type(exc).__name__}")
        return []


def _review_dir_ok(path: str, home: Optional[Path]) -> bool:
    """A receipt's REVIEW_DIR is kept only if it is a real directory under ~/.claude/reviews."""
    base = Path.home() if home is None else Path(home)
    root = os.path.realpath(base / ".claude" / "reviews")
    real = os.path.realpath(path)
    if real == root or not real.startswith(root + os.sep):
        return False
    return os.path.isdir(real)


def _find(
    toplevel: str,
    branch: str,
    env: Optional[Mapping[str, str]],
    home: Optional[Path],
) -> List[Dict[str, Any]]:
    roots = flow_roots(env, home)
    tl = os.path.realpath(toplevel)

    # (matchedBy, flow dir, generation, state)
    cands: List[Tuple[str, Path, str, Dict[str, Any]]] = []

    marker = _marker_flow_dir(toplevel, roots)
    if marker is not None:
        marker_state = _load_state(marker[0])
        if marker_state is not None:
            cands.append(("marker", marker[0], marker[1], marker_state))

    for gen in ("v1", "v2"):
        root = roots.get(gen)
        if root is None:
            continue
        for child in _children(root):
            if not child.is_dir() or not (child / "state.json").exists():
                continue
            st = _load_state(child)
            if st is None:
                continue
            if _real_or_none(st.get("worktree")) == tl:
                cands.append(("worktree", child, gen, st))

    f3 = roots.get("flow3")
    if f3 is not None:
        main = _main_checkout(toplevel)
        for repo in _children(f3):
            if not repo.is_dir():
                continue
            for child in _children(repo):
                if not child.is_dir() or not (child / "state.json").exists():
                    continue
                st = _load_state(child)
                if st is None:
                    continue
                if _real_or_none(st.get("worktree")) == tl:
                    cands.append(("worktree", child, "flow3", st))
                elif (
                    main is not None
                    and st.get("branch") == branch
                    and _real_or_none(st.get("repo_root")) == main
                ):
                    cands.append(("branch", child, "flow3", st))

    cands.sort(key=lambda c: _MATCH_RANK[c[0]])

    head = _git(["rev-parse", "HEAD"], toplevel)
    seen = set()
    records: List[Tuple[Dict[str, Any], float]] = []
    for matched_by, directory, gen, st in cands:
        real = Path(os.path.realpath(directory))
        key = str(real)
        if key in seen:
            continue
        seen.add(key)

        steps = real / "steps"
        try:
            files = sorted(steps.glob("*-review.md")) if steps.is_dir() else []
        except OSError:
            files = []
        text: Optional[str] = None
        step: Optional[Path] = None
        for f in reversed(files):
            if not os.path.realpath(f).startswith(str(real) + os.sep):
                continue
            t = _read_capped(f)
            if t is not None:
                text, step = t, f
                break
        if text is None or step is None:
            continue

        if gen == "flow3":
            flow = st.get("flow")
            raw_status = flow.get("status") if isinstance(flow, dict) else None
            parsed = parse_flow3_review(text)
            review_dir = None
        else:
            raw_status = st.get("status")
            parsed = parse_v12_receipt(text)
            review_dir = parsed["reviewDir"]
            if review_dir is not None and not _review_dir_ok(review_dir, home):
                review_dir = None
            if review_dir is None and re.search(r"^REVIEW_DIR:[ \t]*\S", text, re.M):
                _warn(f"ignoring REVIEW_DIR in {sanitize_text(real)}: not a usable review directory")

        status = (
            raw_status
            if isinstance(raw_status, str) and _STATUS_RE.fullmatch(raw_status)
            else "unknown"
        )
        full, count = commits_since(parsed["reviewedCommit"], toplevel)
        reviewed = full or parsed["reviewedCommit"]

        try:
            mtime = os.path.getmtime(step)
        except OSError:
            mtime = 0.0

        rec: Dict[str, Any] = {
            "generation": gen,
            "flowDir": sanitize_text(real),
            "status": status,
            "matchedBy": matched_by,
            "stepFile": sanitize_text(step),
            "reviewDir": review_dir,
            "reviewedCommit": reviewed,
            "headCommit": head,
            "commitsSince": count,
            "confirmed": parsed["confirmed"],
            "rulingsRecorded": parsed["rulingsRecorded"],
        }
        rec["banner"] = format_flow_review_lines(rec)
        if gen != "flow3" and parsed["decision"] == "FAILED" and rec["banner"]:
            # Keep the agreed line-1 prefix; mark the failure inside the status parentheses.
            first = rec["banner"][0]
            if first.endswith(")"):
                rec["banner"][0] = first[:-1] + ", review FAILED)"
        records.append((rec, mtime))

    records.sort(
        key=lambda p: (p[0]["matchedBy"] != "marker", -p[1], p[0]["flowDir"])
    )
    return [r for r, _ in records]
