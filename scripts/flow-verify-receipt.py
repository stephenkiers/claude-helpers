#!/usr/bin/env python3
"""Verify step receipts against on-disk artifacts for /expert-flow.

The attempt-start bound for --since-from-log is derived from the flow's log.md by code (scripts/flow_log.py)
and is never copied by the model. Where it is used: `implement-ledger.py locate --flow-dir --step` in the
expert-flow Fidelity audit, and `--since-from-log` in the expert-flow resume path's rule-8 validation.
Why it matters: a bound that is too early or wrong lets a stale run pass the audit (a false pass that
masks a skipped step), and a bound that is too late or missing gives a false `ledger unavailable`.
Design: ADR-0013 (deterministic logic lives in scripts, not prose) and ADR-0023 (the receipt is a claim
that the Fidelity audit exists to check).

RUN_KEY parsing (#346): OK implement/fix receipts carry RECEIPT_CONTRACT and RUN_KEY lines in the header
block (above the first blank line or <!-- step-end --> marker). The verifier parses and enforces these
lines: present and well-formed -> `RUN_KEY_SOURCE: receipt`, absent with RECEIPT_CONTRACT: 1 -> exit 1,
absent without marker -> `RUN_KEY_SOURCE: locate-fallback`, malformed/duplicated/misplaced/near-miss -> exit 1
with reason (a near-miss is a tolerant-pattern match that is not the exact column-0 form). Plan and review
receipts are unaffected.

Exit codes:
  0: artifacts OK
  1: receipt admits deviation, artifact missing, or a plan/review checkpoint was not fully relayed
     (counting is disk-authoritative and scoped by attempt: questions in files matching
     questions/<step>-NN.json whose attempt equals the receipt's ATTEMPT, or a
     reused-answers marker names, counted only when their answers/<step>-NN.json exists).
     With --since-from-log, a missing or malformed begin/retry line in log.md is exit 1.
     OK implement/fix receipts with invalid RECEIPT_CONTRACT or RUN_KEY lines also exit 1.
  2: bad arguments or internal error (message on stderr). With --since-from-log, an absent or
     invalid flow dir is exit 2.
"""

# mypy: strict-equality
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import cast, Dict, FrozenSet, get_args, List, Literal, NamedTuple, NoReturn, Optional, Set, Tuple, TypedDict

# Import shared schema module
try:
    import plan_checkpoint_schema as schema
except ImportError:
    # If not in path, add scripts directory
    sys.path.insert(0, str(Path(__file__).parent))
    import plan_checkpoint_schema as schema

# Shared leaf module (log.md attempt-start parsing and ISO-8601); same pattern as plan_checkpoint_schema.
try:
    import flow_log
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    import flow_log

# Shared zero-unit run shape (basis token, plan grammar, Targets rules); same pattern as flow_log.
try:
    import zero_units
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    import zero_units

# Constants for timeouts and mtime skew tolerance
MTIME_SKEW_SECS = 5


def _env_secs(name: str, default: int) -> int:
    """Read a whole-seconds timeout from the environment. Unset, non-integer, or <= 0 values fall
    back to `default`, so a bad value cannot crash the script at import."""
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


# Tests raise this under load (FLOW_VERIFY_GIT_TIMEOUT_SECS); the default is unchanged.
GIT_TIMEOUT_SECS = _env_secs("FLOW_VERIFY_GIT_TIMEOUT_SECS", 10)

# Range overlap slack for fix-mode coverage assessment (#435). Row ranges and new-side hunk ranges are
# compared inclusively, with this many lines of slack on each side.
RANGE_OVERLAP_SLACK = 3

# Implement/fix check outcome (#338): the receipt's CHECK value for an explicit opt-out. The resolver
# source that must back it is OPT_OUT_SOURCE, imported from scripts/workflow/checks.py in the gate.
CHECK_OPTED_OUT = "opted-out"

# Contribution failure reasons
CONTRIB_ABSENT = "absent"
CONTRIB_UNTERMINATED = "unterminated"
CONTRIB_STANDIN = "stand-in"

# Question file pattern
QUESTION_FILE_RE = r"^(?P<step>[a-z0-9-]+)-(?P<seq>\d{2})\.json$"

# Checkpoint incompleteness reason strings (printed with parenthesized context)
REASON_PLAN_INCOMPLETE = "plan checkpoint incomplete"
REASON_REVIEW_INCOMPLETE = "review rulings incomplete"

# Artifact freshness reason strings (used when mtime checks fail)
REASON_PLAN_OLDER_FIRST = "plan artifacts missing (session dir older than this step's first attempt)"
REASON_PLAN_OLDER_ATTEMPT = "plan artifacts missing (session dir older than this attempt)"
REASON_REVIEW_OLDER_FIRST = "review artifacts missing (action plan older than this step's first attempt)"
REASON_REVIEW_OLDER_ATTEMPT = "review artifacts missing (action plan older than this attempt)"

# Suffixes for relay incompleteness
SUFFIX_NO_ANSWERED_FMT = ", no answered {step}-* question files for attempt {attempt}"
SUFFIX_FLOW_DIR_UNRESOLVED = ", flow dir unresolved"
SUFFIX_UNANSWERED = ", unanswered: "
SUFFIX_MALFORMED = ", malformed: "
SUFFIX_OUT_OF_ATTEMPT = ", out-of-attempt: "

# Human ledger reason strings (Step 3, Step 4)
REASON_ADDRESSED_MISSING = "receipt: Addressed line missing"
REASON_ADDRESSED_MALFORMED = "receipt: malformed Addressed line ({detail})"
REASON_LEDGER_UNKNOWN_SEQ = "ledger: unknown or non-pending seq {n}"
REASON_LEDGER_WRONG_KIND = "ledger: seq {n} is not a direction or question"
REASON_DIRECTION_UNADDRESSED = "human direction unaddressed (seq {seqs})"
REASON_QUESTION_UNANSWERED = "unanswered question for the experts: seq {n}"
REASON_LEDGER_UNREADABLE = "human ledger unreadable: {detail}"

# Direction scope and constants (Step 3)
DIRECTION_SCOPE: Tuple[str, ...] = ("plan", "implement", "review", "fix")

# D2 quote matching constants
QUOTE_MIN_LENGTH = 20

# Step 3 receipt split-basis grammar and field names (unit sizing #319)
SPLIT_BASIS_VALUES = ("parallel", "sequential", "none", "zero-units")  # "single" must be in form single(<reason>)
ZERO_UNITS_BASIS = zero_units.ZERO_UNITS_BASIS  # a plan whose only work is new tests; no Round 1 units, UNITS: 0
MIN_UNITS_FIELD = "MIN_UNITS"
SPLIT_BASIS_FIELD = "SPLIT_BASIS"
PRIOR_SPLIT_BASIS_FIELD = "PRIOR_SPLIT_BASIS"
MIN_UNITS_LOWER_BOUND = 0  # minimum valid value for MIN_UNITS integer field


class RelayCount(NamedTuple):
    """Result of counting relayed questions from disk, scoped by attempt.

    Relayed questions are counted from disk: a `questions/<step>-NN.json` counts when its
    `attempt` equals the receipt's `ATTEMPT` (or a `reused-answers` marker names it) and its
    `answers/<step>-NN.json` exists; a question file without `attempt` does not count, and an
    `awaiting-answers` marker whose answers file is missing is reduced.

    Fields:
    - asked: sum of len(questions[]) across selected files with answers/ existing
    - files: list of selected question file basenames (the files that were scoped and counted)
    - unanswered: basenames of selected files without an answers/ file
    - malformed: list of "<basename> (<problem>)" strings for schema-invalid files (including
      files that fail to read or parse). Gating: any entry fails the check closed.
    - out_of_attempt: basenames named by awaiting-answers markers but from a different attempt.
      Gating: any entry fails the check closed.
    - markers: count of distinct marker-named basenames (diagnostic only)
    """
    asked: int
    files: List[str]
    unanswered: List[str]
    malformed: List[str]
    out_of_attempt: List[str]
    markers: int


class FoldRecord(NamedTuple):
    """A single entry in the fold of report answers files.

    disposition: the answer disposition (e.g., "answered", "accepted", "unresolved")
    item_data: the full item dict from the answers file
    source_file: basename of the answers file (e.g., "plan-02.json")
    round_num: the round number from the answers file
    loop_end: the loop_end value from the answers file (e.g., "all-answered", "continue")
    """
    disposition: Optional[str]
    item_data: Dict
    source_file: str
    round_num: Optional[int]
    loop_end: Optional[str]


class LedgerRecord(NamedTuple):
    """A record from the human ledger (flow-ledger.py).

    Mirrors flow-ledger.py's Record schema.
    """
    seq: int
    ts: float
    kind: str  # "direction", "question", "answer", "parked", "correction", etc.
    step: str  # "plan", "implement", "review", "fix", "assess", etc.
    status: str  # "pending", "addressed", "parked", "superseded", etc.
    text: str
    # Optional fields
    supersedes: Optional[int]  # For "correction" kind
    attempt: Optional[int] = None  # Attempt number for answer records


class StructuredFileToken(NamedTuple):
    """One path token of a Doing-it File cell, after range, `./` and duplicate handling.

    token: the path text as written, without its line range (diagnostics)
    status: "resolved" (resolved_path is set), "ambiguous" (candidates lists the matches; resolved_path is
            None), or "raw" (an unmatched `/` token kept for uncovered detection; resolved_path is None)
    resolved_path: the canonical changed path when status is "resolved", else None
    candidates: the sorted matching changed paths when status is "ambiguous", else ()
    line_range: (start, end), or None when the token has no valid line suffix
    """
    token: str
    status: Literal["resolved", "ambiguous", "raw"]
    resolved_path: Optional[str]
    candidates: Tuple[str, ...]
    line_range: Optional[Tuple[int, int]]


class AddressedLine:
    """Result of parsing an Addressed: line from a receipt.

    Subclasses: Absent, Empty, Malformed, Seqs
    """
    pass


class AddressedAbsent(AddressedLine):
    """Addressed: line is absent."""
    pass


class AddressedEmpty(AddressedLine):
    """Addressed: none"""
    pass


class AddressedMalformed(AddressedLine):
    """Malformed Addressed: line."""
    def __init__(self, detail: str) -> None:
        self.detail = detail


class AddressedSeqs(AddressedLine):
    """Addressed: <n>[, <n>...]"""
    def __init__(self, seqs: FrozenSet[int]) -> None:
        self.seqs = seqs


class LedgerLoad:
    """Result of loading a human ledger."""
    pass


class LedgerAbsent(LedgerLoad):
    """human.jsonl does not exist."""
    pass


class LedgerRecords(LedgerLoad):
    """human.jsonl loaded successfully."""
    def __init__(self, records: Tuple[LedgerRecord, ...]) -> None:
        self.records = records


class LedgerUnreadable(LedgerLoad):
    """human.jsonl exists but is unreadable or malformed."""
    def __init__(self, detail: str) -> None:
        self.detail = detail


# D17: Cache the loaded flow-ledger module
_cached_flow_ledger_module: Optional[object] = None
# D17: Cache LedgerReadError from flow-ledger module
_cached_ledger_read_error: Optional[type] = None


def _load_flow_ledger_module() -> Optional[object]:
    """Load flow-ledger.py module via importlib, next to this script. Cached after first load."""
    global _cached_flow_ledger_module
    if _cached_flow_ledger_module is not None:
        return _cached_flow_ledger_module

    ledger_path = Path(__file__).parent / "flow-ledger.py"
    spec = importlib.util.spec_from_file_location("flow_ledger", ledger_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        _cached_flow_ledger_module = module
        return module
    except Exception:
        return None


def _get_ledger_read_error() -> type:
    """Get LedgerReadError from the dynamically loaded flow-ledger module.

    Falls back to Exception if the module cannot be loaded.
    """
    global _cached_ledger_read_error
    if _cached_ledger_read_error is not None:
        return _cached_ledger_read_error

    flow_ledger = _load_flow_ledger_module()
    if flow_ledger is None:
        _cached_ledger_read_error = Exception
        return Exception

    try:
        ledger_read_error = getattr(flow_ledger, "LedgerReadError")
        _cached_ledger_read_error = ledger_read_error
        return ledger_read_error
    except AttributeError:
        _cached_ledger_read_error = Exception
        return Exception


def load_ledger(flow_dir: Path) -> LedgerLoad:
    """Load the human ledger from flow_dir/human.jsonl.

    Returns:
        LedgerAbsent if the file does not exist
        LedgerRecords if loaded successfully
        LedgerUnreadable if the file exists but cannot be read or is malformed
    """
    ledger_file = flow_dir / "human.jsonl"
    if not ledger_file.exists():
        return LedgerAbsent()

    try:
        flow_ledger = _load_flow_ledger_module()
        if flow_ledger is None:
            return LedgerUnreadable("cannot import flow-ledger.py")

        # Call read_records which raises LedgerReadError on problems
        # Use type: ignore to skip mypy checking on the dynamic call
        read_records_fn = getattr(flow_ledger, "read_records")  # type: ignore
        records_list = cast(List[Dict], read_records_fn(ledger_file))
        # Convert to LedgerRecord tuples
        ledger_records: List[LedgerRecord] = []
        for r in records_list:
            # D17: Index required keys; fail if missing
            seq = r.get("seq")
            ts = r.get("ts")
            kind = r.get("kind")
            step = r.get("step")
            status = r.get("status")
            text = r.get("text")
            if seq is None or ts is None or kind is None or step is None or status is None or text is None:
                return LedgerUnreadable("ledger record missing required field")
            rec = LedgerRecord(
                seq=cast(int, seq),
                ts=flow_log.parse_iso8601(cast(str, ts)),
                kind=cast(str, kind),
                step=cast(str, step),
                status=cast(str, status),
                text=cast(str, text),
                supersedes=cast(Optional[int], r.get("supersedes")),
                attempt=cast(Optional[int], r.get("attempt")),
            )
            ledger_records.append(rec)
        return LedgerRecords(tuple(ledger_records))
    except (OSError, ValueError) as e:  # D17: Catch specific exceptions
        return LedgerUnreadable(str(e))
    except Exception as e:  # D17: Catch LedgerReadError and other exceptions from dynamic module
        # Check if this is LedgerReadError
        LedgerReadError = _get_ledger_read_error()
        if isinstance(e, LedgerReadError):
            return LedgerUnreadable(str(e))
        # Re-raise unexpected exceptions
        raise


# D17: LedgerReadError is obtained from the dynamically loaded module via _get_ledger_read_error()


def parse_addressed(receipt_text: str) -> AddressedLine:
    """Parse Addressed: line from receipt text.

    Grammar: exactly one line `Addressed: none` or `Addressed: <n>[, <n>...]`
    outside fenced code.

    Returns:
        AddressedAbsent if line is not found
        AddressedEmpty if line is "Addressed: none"
        AddressedMalformed if line is malformed
        AddressedSeqs if line contains valid seq numbers
    """
    # Find all Addressed: lines not in fenced code blocks
    in_fence = False
    fence_re = re.compile(r"^```")
    addressed_re = re.compile(r"^Addressed:\s*(.*?)$", re.IGNORECASE)

    addressed_lines = []
    for line in receipt_text.split("\n"):
        if fence_re.match(line):
            in_fence = not in_fence
        if in_fence:
            continue
        m = addressed_re.match(line)
        if m:
            addressed_lines.append(m.group(1).strip())

    if not addressed_lines:
        return AddressedAbsent()

    if len(addressed_lines) > 1:
        return AddressedMalformed("multiple Addressed: lines")

    text = addressed_lines[0]
    if text.lower() == "none":
        return AddressedEmpty()

    # Parse comma-separated seq numbers
    parts = [p.strip() for p in text.split(",")]
    seqs_set: Set[int] = set()
    for part in parts:
        # Allow optional '#' prefix
        part = part.lstrip("#").strip()
        if not part:
            continue
        if not part.isdigit():
            return AddressedMalformed(f"non-integer token: {part!r}")
        seqs_set.add(int(part))

    # D16: Return AddressedMalformed when no token was parsed (empty or comma-only)
    if not seqs_set:
        return AddressedMalformed("no sequence numbers found")

    return AddressedSeqs(frozenset(seqs_set))


def ledger_format_of(flow_dir: Path) -> Optional[int]:
    """Read ledger_format from flow_dir/state.json.

    Returns None if the key is absent. Returns the integer value if present and valid.
    For flows where human.jsonl exists, returns -1 if state.json is malformed or
    ledger_format is present but not an int, to signal fail-closed at ledger_format >= 1.
    """
    state_file = flow_dir / "state.json"
    try:
        if state_file.exists():
            data = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if "ledger_format" in data:
                    fmt = data.get("ledger_format")
                    if isinstance(fmt, int):
                        return fmt
                    # Malformed state: key present but not int; return -1 to signal error
                    return -1
                # Key absent: return None
                return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        # Malformed state.json file itself; return -1 if human.jsonl exists
        human_ledger = flow_dir / "human.jsonl"
        if human_ledger.exists():
            return -1
    return None


def _normalize_quote(text: str) -> str:
    """Normalize text for D2 quote matching.

    - NFKC normalization
    - casefold
    - smart quotes to straight
    - strip *, _, backticks
    - collapse whitespace
    """
    # NFKC normalization
    text = unicodedata.normalize("NFKC", text)
    # Casefold
    text = text.casefold()
    # Smart quotes to straight (D5: use explicit curly-quote escapes)
    text = text.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    # Strip markdown emphasis and backticks
    text = re.sub(r"[*_`]", "", text)
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


def references_seq(decisions_text: str, record: LedgerRecord) -> bool:
    """Check if record's seq is referenced in decisions_text per D2.

    D2 rule: A reference shows the direction was considered.
    - word-bounded `seq #?N` token (case-insensitive)
    - or a quote: if record text is < 20 chars, must match whole (normalized);
      if >= 20 chars, requires at least 20-char substring match.
    - within a decision entry (bullet under ## Decided, #### Q<n> block, or
      bullet under ## Human directions)
    """
    seq = record.seq

    # Find decision entries
    entries: List[str] = []

    # Pattern 1: ### Decided section (bullets)
    decided_match = re.search(r"^##\s+Decided\s*$", decisions_text, re.MULTILINE | re.IGNORECASE)
    if decided_match:
        rest = decisions_text[decided_match.end():]
        next_heading = re.search(r"^##\s", rest, re.MULTILINE)
        decided_section = rest[:next_heading.start()] if next_heading else rest
        # Extract bullets (lines starting with -)
        for line in decided_section.split("\n"):
            if line.strip().startswith("-"):
                entries.append(line)

    # Pattern 2: #### Q<n> sections
    for m in re.finditer(r"^####\s+Q\d+\s*$", decisions_text, re.MULTILINE):
        rest = decisions_text[m.end():]
        next_heading = re.search(r"^###\s", rest, re.MULTILINE)  # Next ### or ####
        if not next_heading:
            next_heading = re.search(r"^##\s", rest, re.MULTILINE)
        block = rest[:next_heading.start()] if next_heading else rest
        entries.append(block)

    # Pattern 3: ### Human directions section (bullets)
    directions_match = re.search(r"^##\s+Human\s+directions\s*$", decisions_text, re.MULTILINE | re.IGNORECASE)
    if directions_match:
        rest = decisions_text[directions_match.end():]
        next_heading = re.search(r"^##\s", rest, re.MULTILINE)
        directions_section = rest[:next_heading.start()] if next_heading else rest
        for line in directions_section.split("\n"):
            if line.strip().startswith("-"):
                entries.append(line)

    # Check each entry for a reference
    for entry in entries:
        # Check for word-bounded seq token
        pattern = r"(?<!\w)seq\s+#?" + str(seq) + r"(?!\d)"
        if re.search(pattern, entry, re.IGNORECASE):
            return True

        # Check for quote match (D4: use sliding 20-char window)
        record_text = record.text
        norm_record = _normalize_quote(record_text)
        norm_entry = _normalize_quote(entry)

        # D4: Branch once on normalized length
        if len(norm_record) < QUOTE_MIN_LENGTH:
            # Must match whole
            if norm_record in norm_entry:
                return True
        else:
            # Must have 20+ character substring match (use sliding window)
            for i in range(len(norm_record) - QUOTE_MIN_LENGTH + 1):
                substring = norm_record[i:i + QUOTE_MIN_LENGTH]
                if substring in norm_entry:
                    return True

    return False


def _resolve_correction_chain(record: LedgerRecord, records_by_seq: Dict[int, LedgerRecord]) -> Optional[str]:
    """Resolve correction chain to find the effective kind (non-correction).

    D3: Follow a chain of corrections to find the base kind.
    Returns the effective kind (non-correction), or None if chain is orphaned.
    """
    effective_kind = record.kind
    if record.kind == "correction" and record.supersedes is not None:
        # Follow the chain to the non-correction kind
        current_seq: Optional[int] = record.supersedes
        chain_resolved = False
        while current_seq is not None:
            superseded = records_by_seq.get(current_seq)
            if superseded is None:
                # Chain broken; reject
                break
            if superseded.kind != "correction":
                effective_kind = superseded.kind
                chain_resolved = True
                break
            current_seq = superseded.supersedes
        if not chain_resolved:
            # Chain ended without finding non-correction; return None
            return None
    return effective_kind


def owed_seqs(records: Tuple[LedgerRecord, ...], step: str, step_begin_ts: float) -> FrozenSet[int]:
    """Compute which seqs are owed by this step per D1.

    A record is owed when:
    - effective kind is 'direction' or 'question'
    - status is 'pending'
    - origin step (in DIRECTION_SCOPE) is at or before this step
    - ts is not later than step_begin_ts (snapshot window)

    For 'correction' kind, use the kind of the record it supersedes.
    """
    if step not in DIRECTION_SCOPE:
        return frozenset()

    step_pos = DIRECTION_SCOPE.index(step)
    owed: Set[int] = set()

    # Build a map of seq -> record for supersession
    records_by_seq = {r.seq: r for r in records}

    for record in records:
        # Skip if status is not pending
        if record.status != "pending":
            continue

        # Skip if timestamp is after the step began
        if record.ts > step_begin_ts:
            continue

        # Determine effective kind (D3: resolve correction chain to non-correction)
        effective_kind = _resolve_correction_chain(record, records_by_seq)
        if effective_kind is None:
            # Chain is orphaned; skip this record
            continue

        # Only direction and question kinds are owed
        if effective_kind not in ("direction", "question"):
            continue

        # Check if origin step is in scope and at or before this step
        if record.step not in DIRECTION_SCOPE:
            continue

        origin_pos = DIRECTION_SCOPE.index(record.step)
        if origin_pos <= step_pos:
            owed.add(record.seq)

    return frozenset(owed)


Provenance = Literal["self-report", "both", "verifier"]
AssessStatus = Literal["unfinished", "already-done"]
AssessKind = Literal["mechanical", "decision"]
AssessScope = Literal["in-scope", "separate-ticket"]
LeaveSafe = Literal["yes", "no"]
OptionRoute = Literal["pause", "issue"]
DispositionValue = Literal["finished", "asked-and-answered", "filed-as-issue", "dropped"]
DispositionBy = Literal["human", "assessor-verified"]
DispositionRoute = Literal["leave", "pause", "issue", "none"]
MarkerKind = Literal["v2", "legacy"]
AssessmentMode = Literal["assessor", "taken-over"]
DoingItStatus = Literal["unknown", "uncovered", "covered"]


class OutstandingItem(NamedTuple):
    """A parsed OUTSTANDING: line item.

    Attributes:
        unit_id: The unit identifier (e.g., 'Step 1', 'D1')
        reason: The reason for outstanding status
        provenance: One of 'self-report', 'both', or 'verifier' (Literal type)
    """
    unit_id: str
    reason: str
    provenance: Provenance


class AssessorOption(NamedTuple):
    """An option offered by the assessor.

    Attributes:
        label: The option label (must not equal a fixed choice label)
        route: The route for this option, either 'pause' or 'issue'
    """
    label: str
    route: OptionRoute


class Assessment(NamedTuple):
    """An assessment record for an outstanding item.

    Attributes:
        id: The item id (e.g., 'implement:Step 3', 'fix:D2')
        status: Either 'unfinished' or 'already-done'
        kind: Either 'mechanical' or 'decision'
        scope: Either 'in-scope' or 'separate-ticket'
        leave_as_is_safe: Either 'yes' or 'no'
        cause: Free text; the parser does not check it
        evidence: Text citing verification evidence (check_assess requires it non-empty)
        finish_plan: How to finish. Required for unfinished mechanical items; must be empty for decision items
        verification_proof: How to verify. Required for unfinished mechanical items; must be empty for decision items
        options: AssessorOption entries. 1-2 for unfinished decision items; must be empty for mechanical items
    """
    id: str
    status: AssessStatus
    kind: AssessKind
    scope: AssessScope
    leave_as_is_safe: LeaveSafe
    cause: str
    evidence: str
    finish_plan: str
    verification_proof: str
    options: Tuple[AssessorOption, ...]


class Disposition(NamedTuple):
    """A disposition record for an outstanding item.

    Attributes:
        id: The item id (e.g., 'implement:Step 3', 'fix:D2')
        disposition: One of 'finished', 'asked-and-answered', 'filed-as-issue', 'dropped'
        by: Either 'human' or 'assessor-verified'
        answer_ref: Path to the answers file (e.g., 'answers/assess-01.json') or 'none'
        option: The chosen assessor option label or 'none'
        route: One of 'leave', 'pause', 'issue', 'none'
        url: The issue URL or 'none'
        reason: Text describing the reason or 'none'
    """
    id: str
    disposition: DispositionValue
    by: DispositionBy
    answer_ref: str
    option: str
    route: DispositionRoute
    url: str
    reason: str


class CoverageClassification(NamedTuple):
    """Classification result for a Doing-it row's coverage status.

    Attributes:
        status: One of 'unknown', 'uncovered', or 'covered'
        evidence: Text describing the classification reasoning
    """
    status: DoingItStatus
    evidence: str


class OutstandingSetItem(NamedTuple):
    """An item in the outstanding set derived from step files and coverage tables.

    Attributes:
        id: The item identifier (e.g., 'implement:Step 3', 'fix:D2', 'implement:coverage-unavailable')
        provenance: One of 'self-report', 'both', or 'verifier'
        coverage: One of 'declared', 'uncovered', or 'unknown'
        reason: The reason text describing the outstanding status
    """
    id: str
    provenance: str
    coverage: str
    reason: str


class HealFields(TypedDict, total=False):
    """Typed schema for HEAL: line key=value tokens.

    All fields are optional (total=False) because heal records vary by source/state.
    """
    id: str
    source: Literal["check", "fix-now"]
    state: Literal["started", "converged", "needs-human", "not-converged", "interrupted"]
    sha_before: str
    sha_after: Optional[str]
    signature: Optional[str]
    class_: str  # "class" is reserved; convention in TypedDict
    tools_sha: Optional[str]
    units: Optional[str]
    review: Optional[str]
    reasons: Optional[str]
    fixed: Optional[str]
    outstanding: Optional[str]


# A decision brief heading in a plan session's decisions.md (`#### Q1. …`, `#### Q2 — …`).
# Captures the Q number as group 1 to allow deduplication.
BRIEF_HEADING_RE = re.compile(r"^####\s+Q(\d+)\b", re.MULTILINE)
# A *Needs you* item heading in claude-action-plan.md (`### 1. Title`).
NEEDS_YOU_ITEM_RE = re.compile(r"^###\s+\d+\.", re.MULTILINE)
NEEDS_YOU_HEADING_RE = re.compile(r"^##\s+Needs you\b.*$", re.MULTILINE)
# OUTSTANDING: line format: <unit id> (<reason>) [provenance]
OUTSTANDING_ITEM_RE = re.compile(r"^(.+?)\s+\((.+?)\)\s+\[([^\]]+)\]$")
# Assessment item line format: <id> | status=<value> | kind=<value> | ...
# Parses the pipe-delimited format
ASSESSMENT_ITEM_RE = re.compile(
    r"^(.+?)\s+\|\s+status=([\w-]+)\s+\|\s+kind=([\w-]+)\s+\|\s+scope=([\w-]+)\s+\|"
    r"\s+leave_as_is_safe=([\w-]+)\s+\|\s+cause=(.*?)\s+\|\s+evidence=(.*?)\s+\|"
    r"\s+finish_plan=(.*?)\s+\|\s+verification_proof=(.*?)\s+\|\s+options=(.*)$"
)
# Disposition item line format: <id> | disposition=<value> | by=<value> | ...
DISPOSITION_ITEM_RE = re.compile(
    r"^(.+?)\s+\|\s+disposition=([\w-]+)\s+\|\s+by=([\w-]+)\s+\|\s+answer_ref=(.+?)\s+\|"
    r"\s+option=(.+?)\s+\|\s+route=([\w-]+)\s+\|\s+url=(.+?)\s+\|\s+reason=(.*)$"
)
# ROUND 1 section header in an implement/fix receipt (#341, item 5; producer contract in
# commands/implement-with-haiku.md). Tolerant of the real header shapes: `ROUND 1 — Implementer
# (parallel)`, `ROUND 1 - ...`, `ROUND 1: units ...`, `ROUND 1+2 complete ...`, a bare `ROUND 1`, and
# markdown-marked `**Round 1** — ...` / `## ROUND 1: ...`. The line must START with the header (optional
# indent and markdown markers), and `1` must be followed by a separator (`—` `–` `:` `+` `-`) or end of
# line (`(` also counts when a digit follows, as in `ROUND 1 (3 units: ...)`). The marker group
# `(?:[#>-][ \t]*|\*[ \t]+)*` avoids ambiguous asterisk distribution: a `*` marker must be followed by
# whitespace, so bare `*` characters are unambiguously part of the following `\**`, preventing quadratic
# backtracking. So prose that merely contains "round 1", and status-table lines such as `Round 1 join: ...` or
# `Round 1 (implement): ...`, do not match. A line that matches is a section header only; whether round 1
# actually ran is receipt rule 7's job. CRLF line endings are handled by the explicit `\r` in the trailing
# character class `[ \t\r]*`.
ROUND1_HEADER_PATTERN = r"(?im)^[ \t]*(?:[#>-][ \t]*|\*[ \t]+)*\**ROUND[ \t]*1\**[ \t\r]*(?:[—–:+-]|\((?=\d)|$)"
ROUND1_HEADER_RE = re.compile(ROUND1_HEADER_PATTERN)
# Markdown table separator row (allow :?-+:? per cell)
MARKDOWN_SEPARATOR_RE = re.compile(r"^\|\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|$")
# RUN_KEY grammar (#346): implement/fix receipts carry RUN_KEY lines in the header block. The pattern
# matches a string that starts with an alphanumeric character, followed by 0-199 characters from the set
# alphanumeric, '.', '_', '-' (total max length 200). It must stay identical to implement-ledger.py's
# RUN_KEY_RE; test_pattern_equality in tests/test_flow_verify_receipt_run_key.py asserts that equality.
RUN_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
# Near-miss detector for the RUN_KEY and RECEIPT_CONTRACT lines (#346). Tolerant on purpose: case-insensitive,
# with leading whitespace, bullets or emphasis markers before the name. A line that matches this but is not the
# exact column-0 `RUN_KEY:` / `RECEIPT_CONTRACT:` form is a near-miss, and an OK receipt carrying one is invalid
# rather than silently taking the locate-fallback path, so template drift cannot disable binding.
NEAR_MISS_RE = re.compile(r"(?i)^[ \t>*_`#-]*(RUN_KEY|RECEIPT_CONTRACT)[*_`]*[ \t]*:")


def _is_markdown_separator_row(line: str) -> bool:
    """Check if a line is a markdown table separator row (e.g., | --- | --- |)."""
    return bool(MARKDOWN_SEPARATOR_RE.match(line))


def error(msg: str) -> NoReturn:
    """Print error to stderr and exit with code 2."""
    print(msg, file=sys.stderr)
    sys.exit(2)


def read_file(path: Path) -> str:
    """Read file contents; error on missing/unreadable."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as e:
        error(f"Could not read {path}: {e}")
    except (OSError, UnicodeDecodeError) as e:
        error(f"Could not read {path}: {e}")


def canonicalize_path(path: str) -> Path:
    """Canonicalize a path (symlinks and .. resolved). Containment is checked by callers."""
    return Path(path).expanduser().resolve()


def scan_for_deviation(content: str) -> bool:
    """Scan for Deviation: or NOT dispatched outside fenced blocks, blockquotes, backticks.

    Returns True if deviation found (should reject).

    Accepts list/bold prefixes before Deviation: (e.g. "- Deviation:", "**Deviation:**").
    Tracks code fences by marker character and length (``` vs ~~~). Treats an unterminated
    fence as malformed (flags deviation).
    """
    lines = content.split("\n")
    in_fence = False
    fence_marker = ""
    fence_length = 0

    i = 0
    while i < len(lines):
        line = lines[i]

        # Handle fenced code blocks (triple backticks or tildes)
        # Match opening fence: at least 3 backticks or tildes, possibly with language tag
        fence_match = re.match(r"^(\s*)(```+|~~~+)", line)
        if fence_match:
            marker = line[fence_match.start(2):fence_match.end(2)]
            marker_char = marker[0]
            marker_len = len(marker)

            if not in_fence:
                in_fence = True
                fence_marker = marker_char
                fence_length = marker_len
            elif fence_marker == marker_char and marker_len >= fence_length:
                in_fence = False
                fence_marker = ""
                fence_length = 0
            i += 1
            continue

        # If inside fence, skip
        if in_fence:
            i += 1
            continue

        # If unterminated fence at EOF, treat as malformed
        if i == len(lines) - 1 and in_fence:
            return True

        # Check for blockquote line (starts with >)
        if line.lstrip().startswith(">"):
            i += 1
            continue

        # Check for Deviation: at line start, possibly with list/bold prefix
        # Patterns: "Deviation:", "- Deviation:", "* Deviation:", "**Deviation:**"
        if re.match(r"^(\s*[-*]\s+)?(\*\*)?Deviation:", line):
            return True

        # Check for NOT dispatched outside backticks
        # Remove text inside single-backtick spans
        cleaned_line = re.sub(r"`[^`]*`", "", line)
        if "NOT dispatched" in cleaned_line:
            return True

        i += 1

    # Check if fence was left unterminated at end
    if in_fence:
        return True

    return False


def validate_question_file(path: Path, step: str) -> Tuple[Optional[dict], Optional[str]]:
    """Validate a question file's schema. Return (data, None) if valid, or (None, problem).

    Problems (short, fixed strings):
    - "bad name": filename doesn't match <step>-NN.json
    - "not json": file is not valid JSON
    - "step mismatch": JSON's "step" field doesn't equal the step argument
    - "no attempt field": non-report file missing integer "attempt" >= 1
    - "bad questions": "questions" field is not a non-empty list (for non-report files), or a
      question entry is malformed (not a dict, missing id/question, or id not of the form qN)
    - "bad round": a "kind": "report" file whose "round" is not an int >= 1
    - "duplicate id": question ids are not unique

    For "kind": "report" files, validates "attempt" and "round" as ints >= 1.
    For non-report files, validates "attempt" as int >= 1 and "questions" as non-empty list.
    """
    # Check filename
    if not re.match(QUESTION_FILE_RE, path.name):
        return (None, "bad name")

    # Parse JSON
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return (None, "not json")

    # Must be a dict
    if not isinstance(data, dict):
        return (None, "not json")

    # Check step field
    if data.get("step") != step:
        return (None, "step mismatch")

    # Check if report kind
    kind = data.get("kind")
    if kind == "report":
        # Report files: validate attempt and round as ints >= 1
        attempt = data.get("attempt")
        round_num = data.get("round")
        if not isinstance(attempt, int) or attempt < 1:
            return (None, "no attempt field")
        if not isinstance(round_num, int) or round_num < 1:
            return (None, "bad round")
        return (data, None)

    # Non-report files: validate attempt and questions
    attempt = data.get("attempt")
    if not isinstance(attempt, int) or attempt < 1:
        return (None, "no attempt field")

    questions = data.get("questions")
    if not isinstance(questions, list) or len(questions) == 0:
        return (None, "bad questions")

    # Check that all questions have id and question field, and ids are unique
    seen_ids = set()
    for q in questions:
        if not isinstance(q, dict):
            return (None, "bad questions")
        if "id" not in q or "question" not in q:
            return (None, "bad questions")
        q_id = q.get("id")
        if not isinstance(q_id, str) or not re.match(r"^q\d+$", q_id):
            return (None, "bad questions")
        if q_id in seen_ids:
            return (None, "duplicate id")
        seen_ids.add(q_id)

    return (data, None)


def _receipt_attempt(receipt: str) -> Optional[int]:
    """Extract the attempt from the receipt's `ATTEMPT:` header lines.

    Only lines that start with `ATTEMPT:` count, and the LAST such line wins. Returns None when
    no line is present, or when the winning line is not an integer >= 1 (callers treat an invalid
    value as an error, never as attempt 1).
    """
    found = False
    attempt: Optional[int] = None
    for line in receipt.split("\n"):
        if line.startswith("ATTEMPT:"):
            found = True
            attempt_str = line.split(":", 1)[1].strip()
            try:
                parsed = int(attempt_str)
                attempt = parsed if parsed >= 1 else None
            except ValueError:
                attempt = None
    return attempt if found else None


def _receipt_attempt_error(receipt: str) -> bool:
    """True when the receipt has an ATTEMPT: line whose winning value is not an integer >= 1."""
    has_line = any(ln.startswith("ATTEMPT:") for ln in receipt.split("\n"))
    return has_line and _receipt_attempt(receipt) is None


def _resolve_attempt(receipt: str, flow_dir: Optional[Path], step: str) -> Tuple[Optional[int], Optional[str]]:
    """Resolve the attempt to count against. Returns (attempt, error_reason).

    An explicit, valid `ATTEMPT:` line is used as-is. An invalid one is an error. A missing one
    defaults to 1 only when no `<step>-*.json` question file on disk carries attempt > 1;
    otherwise the default would silently count the wrong attempt, so it is an error.
    """
    if _receipt_attempt_error(receipt):
        return (None, "invalid ATTEMPT line in receipt (must be an integer >= 1)")
    explicit = _receipt_attempt(receipt)
    if explicit is not None:
        return (explicit, None)
    if flow_dir is not None:
        qdir = flow_dir / "questions"
        if qdir.is_dir():
            for qfile in qdir.glob(f"{step}-*.json"):
                try:
                    data = json.loads(qfile.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    continue
                if isinstance(data, dict):
                    att = data.get("attempt")
                    if isinstance(att, int) and not isinstance(att, bool) and att > 1:
                        return (None, f"receipt has no ATTEMPT: line but {qfile.name} is attempt {att}")
    return (1, None)


def _step_floor(flow_dir: Optional[Path], step: str, since: float) -> Tuple[float, bool]:
    """Get the first-attempt identity floor for a step.

    Reads flow_dir / "log.md" and finds the newest line matching "^(\\S+) <step> begin$" or
    "^(\\S+) <step> redo( .*)?$", parsing the timestamp with _parse_iso8601. A redo line starts a
    new identity for the step (the human asked for a fresh attempt), so once one exists it
    supersedes the first-attempt `begin` line as the floor; `retry` lines never move the floor.
    Returns (min(floor_ts, since), True) if found.

    Fallback (no flow dir, no log.md, no matching line, or parse error): returns (since, False),
    which is exactly today's rule and never more permissive.

    Returns (floor_timestamp, from_log_md).
    """
    if flow_dir is None:
        return (since, False)

    log_file = flow_dir / "log.md"
    if not log_file.exists():
        return (since, False)

    try:
        log_content = log_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return (since, False)

    # Find the newest line matching "^(\S+) <step> begin$"
    newest_begin_ts = None
    for line in log_content.split("\n"):
        line = line.rstrip()
        # Pattern: timestamp (ISO-8601) followed by step and "begin"
        match = re.match(rf"^(\S+) {re.escape(step)} (?:begin|redo(?: .*)?)$", line)
        if match:
            iso_str = match.group(1)
            try:
                ts = _parse_iso8601(iso_str)
                if newest_begin_ts is None or ts > newest_begin_ts:
                    newest_begin_ts = ts
            except ValueError:
                # Unparseable timestamp, skip
                pass

    if newest_begin_ts is None:
        return (since, False)

    return (min(newest_begin_ts, since), True)


def _load_answers_file(path: Path) -> Optional[Dict]:
    """Load and parse an answers JSON file. Return None on error."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _load_reaction_file(path: Path) -> Optional[Dict]:
    """Load and parse a reaction JSON file. Return None on error."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
        return None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _validate_reply_excerpt(excerpt: str, reply_file: Path) -> bool:
    """Check if excerpt is present in reply file (whitespace-normalized).

    Args:
        excerpt: The excerpt to validate
        reply_file: Path to the .reply-<round>.md file

    Returns:
        True if excerpt is found in file, False otherwise
    """
    if not reply_file.exists():
        return False
    try:
        reply_text = reply_file.read_text(encoding="utf-8")
        normalized_excerpt = schema.normalize_whitespace(excerpt)
        normalized_reply = schema.normalize_whitespace(reply_text)
        return normalized_excerpt in normalized_reply
    except (OSError, UnicodeDecodeError):
        return False


def _fold_report_answers(
    adir: Path, attempt: int
) -> Tuple[Dict[str, FoldRecord], Optional[str]]:
    r"""Fold report answers files by SEQ order into a handle disposition dict.

    Parses and validates all answers files in a single pass with fail-closed policy:
    - Rejects files not matching plan-\d+\.json pattern (F1)
    - Rejects unparseable or duplicate SEQ numbers (F1)
    - Rejects unreadable or non-dict files (F2)
    - Validates shape for all kind == "report" files (F3)
    - Rejects falsy dispositions (F12)

    Returns (fold_dict, error_msg). fold_dict maps handle -> FoldRecord.
    error_msg is set on any unreadable, shape, or validation error.
    """
    fold: Dict[str, FoldRecord] = {}

    if not adir.exists():
        return fold, None

    # F1: Filter glob to plan-\d+\.json, reject unparseable or duplicate SEQ
    pattern = re.compile(r'^plan-(\d+)\.json$')
    answer_files_raw = list(adir.glob("plan-*.json"))

    # Validate and extract SEQ numbers for matching files only
    seq_map: Dict[int, Path] = {}
    answer_files_filtered = []
    for answer_file in answer_files_raw:
        match = pattern.match(answer_file.name)
        if not match:
            # F1: Skip non-matching filenames silently (they're not plan-\d+.json format)
            continue

        try:
            seq = int(match.group(1))
        except ValueError:
            return {}, f"plan checkpoint incomplete (invalid answer file SEQ: {answer_file.name})"

        if seq in seq_map:
            return {}, f"plan checkpoint incomplete (duplicate answer file SEQ {seq}: {answer_file.name}, {seq_map[seq].name})"
        seq_map[seq] = answer_file
        answer_files_filtered.append(answer_file)

    # Sort by SEQ order (numeric sort)
    answer_files = sorted(answer_files_filtered, key=lambda f: schema.answer_file_sort_key(f.name))

    for answer_file in answer_files:
        try:
            answers_data = json.loads(answer_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            # F2: Fail closed on unreadable files
            return {}, f"plan checkpoint incomplete (unreadable answers file: {answer_file.name})"

        if not isinstance(answers_data, dict):
            # F2: Fail closed on non-dict files
            return {}, f"plan checkpoint incomplete (unreadable answers file: {answer_file.name})"

        kind = answers_data.get("kind")
        file_attempt = answers_data.get("attempt")

        # Only process files for this attempt
        if file_attempt != attempt:
            continue

        if kind == "report":
            # F3: Validate shape for all report-kind files
            shape_err = schema.validate_answers_file_shape(answers_data, "report")
            if shape_err:
                return {}, f"plan checkpoint incomplete ({shape_err}: {answer_file.name})"

            items = answers_data.get("items", {})
            if not isinstance(items, dict):
                return {}, f"plan checkpoint incomplete (malformed answers file: {answer_file.name})"

            round_num = answers_data.get("round")
            loop_end = answers_data.get("loop_end")

            for handle, item in items.items():
                if isinstance(item, dict):
                    disposition = item.get("disposition")
                    # F12: Reject items with falsy disposition
                    if not disposition:
                        return {}, f"plan checkpoint incomplete (answer file item missing disposition: {handle} in {answer_file.name})"
                    # Fold: later file overwrites earlier one for same handle
                    fold[handle] = FoldRecord(disposition, item, answer_file.name, round_num, loop_end)

    return fold, None


def _check_excerpt_validity(
    handle: str, fold_record: FoldRecord, adir: Path
) -> Optional[str]:
    """Check excerpt validity for any handle using the fold record.

    fold_record is a FoldRecord(disposition, item_data, source_file, round_num, loop_end).
    Returns error reason or None.

    Implements W1 and Q2: branches on source, fails closed for prose.
    F5: Checks reply-file and round validity for all non-form fold records (not just must-answer).
    F8: Whitelists source to {"form", "prose"}, rejects unknown values.
    """
    disposition, item_data, source_file, round_num, loop_end = fold_record

    if not isinstance(item_data, dict):
        return None

    reply_excerpt = item_data.get("reply_excerpt")
    source = item_data.get("source")

    # Common: empty or missing excerpt is an error
    if not reply_excerpt:
        return f"plan checkpoint incomplete (must-answer without quote: {handle})"

    # F8: Whitelist source values to {"form", "prose"}; missing source defaults to prose
    if source is None:
        source = "prose"  # Default to prose for backward compatibility with legacy answers
    elif source not in {"form", "prose"}:
        return f"plan checkpoint incomplete (unknown source value '{source}': {handle})"

    # Branch on source
    if source == "form":
        # W1: form answers don't need reply-file check, only non-empty excerpt check
        return None
    else:
        # Q2 and default: prose check - strict excerpt binding
        # Extract SEQ from source_file (e.g., "plan-02.json" -> "02")
        seq_match = re.match(r'plan-(\d+)', source_file)
        if not seq_match:
            return None

        seq = seq_match.group(1)
        reply_filename = f"plan-{seq}.reply-{round_num}.md"
        reply_file = adir / reply_filename

        # F5: Round must be a positive int (restored for all non-form records)
        if not (isinstance(round_num, int) and not isinstance(round_num, bool) and round_num > 0):
            return f"plan checkpoint incomplete (answers file round not a positive integer: {source_file})"

        # F5: Reply file must exist (restored for all non-form records)
        if not reply_file.exists():
            return f"plan checkpoint incomplete (reply file missing: {reply_filename})"

        # Excerpt must be in the reply file
        if not _validate_reply_excerpt(reply_excerpt, reply_file):
            return f"plan checkpoint incomplete (reply excerpt not found in {reply_filename})"

    return None


# Post-tier ledger handle: a D/W/Q letter followed by digits (D1, W1, Q1, ...).
# D2: Helper to get step_begin_ts with error handling
def _step_begin_ts(flow_dir: Optional[Path], step: str) -> Tuple[float, Optional[str]]:
    """Get step_begin_ts from flow_dir/log.md for ledger binding checks.

    Returns (timestamp, error_reason). error_reason is None on success.
    On failure, returns (0.0, error_reason) - the error should be used to fail closed
    at ledger_format >= 1.
    """
    if flow_dir is None:
        return (0.0, None)

    log_file = flow_dir / "log.md"
    if not log_file.exists():
        return (0.0, None)

    try:
        log_ts, _ = flow_log.newest_attempt_start_detail(log_file, step)
        if log_ts:
            try:
                return (flow_log.parse_iso8601(log_ts), None)
            except ValueError as e:
                return (0.0, f"cannot parse step begin timestamp: {e}")
        return (0.0, None)
    except (flow_log.FlowLogError, flow_log.MalformedLineError) as e:
        return (0.0, f"cannot read step begin from log: {e}")


_LEDGER_HANDLE_RE = re.compile(r"[DWQ]\d+")


def _ledger_handles(ledger: dict) -> Dict[str, dict]:
    """Return {handle: data} for every post-tier handle in the checkpoint ledger.

    A key is a handle only if it is a string matching `_LEDGER_HANDLE_RE` and its value is a
    dict. Empty or non-matching keys are simply not handles (never an error).
    """
    return {
        key: data
        for key, data in ledger.items()
        if isinstance(key, str) and _LEDGER_HANDLE_RE.fullmatch(key) and isinstance(data, dict)
    }


def _ledger_handle_keys(ledger: dict) -> set:
    """Return the set of post-tier handle keys, regardless of value type.

    Used by the legacy fail-closed in check_plan: any D/W/Q-shaped key fails closed, even when
    its value is malformed. The dict requirement in `_ledger_handles` applies only where values
    are validated (the report branch).
    """
    return {key for key in ledger if isinstance(key, str) and _LEDGER_HANDLE_RE.fullmatch(key)}


def _relay_anomaly_suffix(relay_count: RelayCount) -> str:
    """Reason suffix naming malformed and out-of-attempt question files; "" when there are none.

    Both anomalies are gating: a question file that is schema-invalid, or answered but from a
    different attempt than the receipt's, may be a question that never reached the human, so a
    check that finds either fails closed instead of counting the remaining valid files.
    """
    out = ""
    if relay_count.malformed:
        out += f"{SUFFIX_MALFORMED}{', '.join(relay_count.malformed)}"
    if relay_count.out_of_attempt:
        out += f"{SUFFIX_OUT_OF_ATTEMPT}{', '.join(relay_count.out_of_attempt)}"
    return out


def _relay_shortfall_suffix(
    relay_count: RelayCount, flow_dir: Optional[Path], step: str, attempt: int, has_items: bool
) -> str:
    """Reason suffix for a relay shortfall, after the `asked: N` count and before the closing paren.

    `has_items` is whether the checkpoint expects at least one relayed item (briefs for plan,
    needs-you items for review). The flow-dir-unresolved note only applies when there are items.
    """
    suffix = ""
    if flow_dir is None and has_items:
        suffix += SUFFIX_FLOW_DIR_UNRESOLVED
    elif len(relay_count.files) == 0:
        suffix += SUFFIX_NO_ANSWERED_FMT.format(step=step, attempt=attempt)
    if relay_count.unanswered:
        suffix += f"{SUFFIX_UNANSWERED}{', '.join(relay_count.unanswered)}"
    suffix += _relay_anomaly_suffix(relay_count)
    return suffix


def _last_header_value(receipt: str, header: str) -> Optional[str]:
    """Value of the last `<header>:` line in the receipt, stripped; None when no such line."""
    value = None
    for line in receipt.split("\n"):
        if line.startswith(f"{header}:"):
            value = line.split(":", 1)[1].strip()
    return value or None


def _is_under_root(path: Path, root: Path) -> bool:
    """True when the resolved path sits under the resolved root."""
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _sorted_plan_answer_files(adir: Path) -> List[Path]:
    """plan-*.json files in an answers dir, in SEQ order."""
    return sorted(adir.glob("plan-*.json"), key=lambda f: schema.answer_file_sort_key(f.name))


def check_report_checkpoint(
    session_dir: Path, flow_dir: Path, decisions_text: str, attempt: int = 1, relay_count: Optional[RelayCount] = None
) -> Optional[str]:
    """Check report-kind plan checkpoint. Return error reason or None.

    Implements rules 1-10 from Step 5.

    Args:
        session_dir: Path to the plan session directory
        flow_dir: Path to the flow directory
        decisions_text: Content of decisions.md from the session
        attempt: The attempt number (from receipt)
        relay_count: Optional RelayCount from the receipt (for scoping verification)
    """
    # Load the checkpoint ledger (F6: use schema module)
    ledger = schema.extract_ledger_json(decisions_text)
    if not ledger:
        return "plan checkpoint incomplete (no checkpoint ledger in decisions.md)"

    # Validate ledger shape
    ledger_err = schema.validate_ledger_shape(ledger)
    if ledger_err:
        return f"plan checkpoint incomplete ({ledger_err})"

    seated = ledger.get("seated", [])
    expected_reactions = ledger.get("expected_reactions", [])
    briefs = ledger.get("briefs", {})

    if not isinstance(seated, list):
        seated = []
    if not isinstance(expected_reactions, list):
        expected_reactions = []

    # Rule 7a: Check that contrarian-carl is in seated list
    if "contrarian-carl" not in seated:
        return "plan checkpoint incomplete (missing contrarian-carl from seated list)"

    # Fail with a named cause before the handle/report comparison below
    nested_reason = schema.nested_handle_map_reason(ledger)
    if nested_reason:
        return f"plan checkpoint incomplete ({nested_reason})"
    entry_reason = schema.validate_handle_entries(ledger)
    if entry_reason:
        return f"plan checkpoint incomplete ({entry_reason})"

    # Get all handles from ledger (post-tier handles: D1, W1, Q1, ...)
    ledger_handles_and_tiers = _ledger_handles(ledger)
    ledger_handles = set(ledger_handles_and_tiers.keys())

    # Determine which question files to check: from relay_count.unanswered and answered
    qdir = flow_dir / "questions"
    adir = flow_dir / "answers"

    # NOTE: the marker/ledger handling in this section (and the ledger-handle fail-closed in
    # check_plan below) is slated for rework under #310 and #308. Keep the fail-closed
    # behaviour and the existing reason prefixes stable until those issues land.

    # Fail closed: a marker-named report whose answers file is absent (or whose question file
    # is unreadable) never provably reached the human, wherever a decoy copy may sit.
    if relay_count and relay_count.unanswered:
        return (
            "plan checkpoint incomplete (question files without an answers file: "
            f"{', '.join(sorted(relay_count.unanswered))})"
        )
    anomaly = _relay_anomaly_suffix(relay_count) if relay_count else ""
    if anomaly:
        return f"plan checkpoint incomplete ({anomaly.lstrip(', ')})"

    # Rule 1: Verify we have plan-* question files
    # (reaching this point means relay_count has no unanswered files or anomalies)
    marker_files = set()
    unreadable_answers: List[str] = []
    if relay_count:
        # Also need to check answered files
        if adir.exists():
            answer_files = _sorted_plan_answer_files(adir)
            for answer_file in answer_files:
                # Check if this file has an attempt matching our attempt
                try:
                    adata = json.loads(answer_file.read_text(encoding="utf-8"))
                    if isinstance(adata, dict) and adata.get("attempt") == attempt:
                        marker_files.add(answer_file.name)
                except (OSError, UnicodeDecodeError, ValueError):
                    unreadable_answers.append(answer_file.name)
    else:
        # Without relay_count, fall back to finding all plan-*.json files for this attempt
        if qdir.exists():
            qfiles = sorted(qdir.glob("plan-*.json"), key=lambda f: schema.answer_file_sort_key(f.name))
            for qfile in qfiles:
                try:
                    qdata = json.loads(qfile.read_text(encoding="utf-8"))
                    if isinstance(qdata, dict) and qdata.get("attempt") == attempt:
                        marker_files.add(qfile.name)
                except (OSError, UnicodeDecodeError, ValueError):
                    pass

    if not qdir.exists():
        return "plan checkpoint incomplete (questions directory missing)"

    # Find all report question files for this attempt
    report_files = {}
    for marker in marker_files:
        qfile = qdir / marker
        if not qfile.exists():
            continue
        try:
            data = json.loads(qfile.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("kind") == "report" and data.get("attempt") == attempt:
                report_files[marker] = data
        except (OSError, UnicodeDecodeError, ValueError):
            pass

    if not report_files:
        # An answers file that cannot be read never provably reached the human: name it.
        if unreadable_answers:
            return f"plan checkpoint incomplete (marker files without a readable answered report: {', '.join(sorted(unreadable_answers))})"
        return "plan checkpoint incomplete (no report question files for this attempt)"

    # Rule 2: Check that round-1 report's handle set matches ledger handles
    # (Round-1 is the first report file by numeric SEQ order; every ledger handle must appear in round-1).
    # Union coverage across an attempt (every ledger handle appears in at least one file, and no file
    # holds an unknown handle) is checked separately below.
    round1_basename = None
    if report_files:
        sorted_basenames = sorted(report_files.keys(), key=lambda f: schema.answer_file_sort_key(f))
        round1_basename = sorted_basenames[0]

    if round1_basename:
        round1_data = report_files[round1_basename]
        if not isinstance(round1_data.get("items"), list):
            return f"plan checkpoint incomplete (malformed report file: {round1_basename})"
        report_handles = set()
        for item in round1_data["items"]:
            if isinstance(item, dict) and "handle" in item:
                report_handles.add(item["handle"])

        if report_handles != ledger_handles:
            missing = ledger_handles - report_handles
            extra = report_handles - ledger_handles
            reason = "plan checkpoint incomplete (round-1 handles mismatch"
            if missing:
                reason += f": missing {', '.join(sorted(missing))}"
            if extra:
                reason += f": extra {', '.join(sorted(extra))}"
            reason += ")"
            return reason

    # Step 3: Per-file same-SEQ cause lookup for wrong-shape answers files
    # Run before the fold to catch shape errors early
    if adir.exists():
        answer_files = _sorted_plan_answer_files(adir)
        for answer_file in answer_files:
            # Find same-SEQ question file
            qfile = qdir / answer_file.name
            if not qfile.exists():
                # F2: Fail closed on missing question file
                continue

            try:
                qdata = json.loads(qfile.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                # F2: Fail closed on unreadable question file
                return f"plan checkpoint incomplete (unreadable question file: {answer_file.name})"

            if not isinstance(qdata, dict):
                # F2: Fail closed on non-dict question file
                return f"plan checkpoint incomplete (unreadable question file: {answer_file.name})"

            # Gate: these checks run only when a same-SEQ question file exists (else `continue`
            # above); a missing question file is caught by the coverage checks below.
            # If the question file is a report for this attempt,
            # the answers file must also be a report for this attempt
            if qdata.get("kind") == "report" and qdata.get("attempt") == attempt:
                try:
                    adata = json.loads(answer_file.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    # Already handled by _fold_report_answers, but double-check here
                    return f"plan checkpoint incomplete (unreadable answers file: {answer_file.name})"

                if not isinstance(adata, dict):
                    # Already handled by _fold_report_answers
                    return f"plan checkpoint incomplete (unreadable answers file: {answer_file.name})"

                # Step 3: Check required keys (kind first, then attempt), then their values
                if adata.get("kind") is None:
                    # No kind key - might be legacy {"answers": {...}} shape
                    # Validate as report shape to get the specific error
                    shape_err = schema.validate_answers_file_shape(adata, "report")
                    if shape_err:
                        return f"plan checkpoint incomplete ({shape_err}: {answer_file.name})"

                # Wrong values fail closed too: _fold_report_answers silently skips a
                # file with the wrong kind or attempt, which would certify the answer
                # the human replaced.
                file_kind = adata.get("kind")
                if file_kind != "report":
                    return f"plan checkpoint incomplete (report answers file has kind {file_kind!r}, expected 'report': {answer_file.name})"

                if adata.get("attempt") is None:
                    return f"plan checkpoint incomplete (report answers file missing 'attempt' key: {answer_file.name})"

                file_attempt = adata.get("attempt")
                if isinstance(file_attempt, bool) or not isinstance(file_attempt, int) or file_attempt != attempt:
                    return f"plan checkpoint incomplete (report answers file attempt {file_attempt!r} does not match receipt attempt {attempt}: {answer_file.name})"

    # Step 4: Fold pre-pass and coverage checks (F10: parse once, no dead parameters)
    fold, fold_err = _fold_report_answers(adir, attempt)
    if fold_err:
        return fold_err

    # Extract dispositions from fold
    final_dispositions: Dict[str, Optional[str]] = {}
    for handle, fold_record in fold.items():
        final_dispositions[handle] = fold_record.disposition

    # Rule 3, replaced: Union coverage and per-round must-answer coverage
    # First, check that the first report file (round-1) contains every ledger handle
    if report_files and adir.exists():
        answer_files = _sorted_plan_answer_files(adir)
        for answer_file in answer_files:
            try:
                adata = json.loads(answer_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError):
                # Already validated by _fold_report_answers
                continue

            if not isinstance(adata, dict) or adata.get("attempt") != attempt:
                continue

            if adata.get("kind") == "report":
                items = adata.get("items", {})
                if not isinstance(items, dict):
                    continue

                # Check which question file corresponds to this answer file (same basename)
                qfile = qdir / answer_file.name
                if not qfile.exists():
                    # F2: Fail closed on missing question file
                    return f"plan checkpoint incomplete (unreadable question file: {answer_file.name})"

                try:
                    qdata = json.loads(qfile.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError):
                    # F2: Fail closed on unreadable question file
                    return f"plan checkpoint incomplete (unreadable question file: {answer_file.name})"

                if not isinstance(qdata, dict) or qdata.get("attempt") != attempt:
                    continue

                # This is a report file. Check round match
                afile_round = adata.get("round")
                qfile_round = qdata.get("round")
                if afile_round != qfile_round:
                    return f"plan checkpoint incomplete (answers file round mismatch: {answer_file.name} round {afile_round}, question file round {qfile_round})"

                # Get must-answer items from this round's question file
                q_items = qdata.get("items", [])
                if isinstance(q_items, list):
                    for q_item in q_items:
                        if not isinstance(q_item, dict):
                            continue
                        q_handle = q_item.get("handle")
                        must_answer = q_item.get("must_answer", False)
                        reason_must_answer = q_item.get("reason_must_answer")

                        # If this item is must-answer in this round's question file,
                        # it must appear in this round's answer file
                        if (must_answer or reason_must_answer) and q_handle not in items:
                            return f"plan checkpoint incomplete (answer file missing handle: {q_handle} in {answer_file.name})"

    # Check that all ledger handles appear in at least one file (union coverage)
    for handle in ledger_handles:
        if handle not in fold:
            return f"plan checkpoint incomplete (answer file missing handle: {handle})"

    # Check that no file holds an unknown handle. Handles first raised in a later round's report
    # (e.g. a Q5 the plan agent adds after a reply) are legitimate; only handles that no report
    # file for this attempt ever raised are unknown.
    raised_handles = set(ledger_handles)
    for report_data in report_files.values():
        for item in report_data.get("items") or []:
            if isinstance(item, dict) and "handle" in item:
                raised_handles.add(item["handle"])
    for handle in fold.keys():
        if handle not in raised_handles:
            # We know which file holds this unknown handle from the fold
            fold_record = fold[handle]
            return f"plan checkpoint incomplete (unknown handle in {fold_record.source_file}: {handle})"

    # Rule 4: Check for unresolved dispositions
    for handle, disposition in final_dispositions.items():
        if disposition == "unresolved":
            return f"plan checkpoint incomplete (unresolved: {handle})"

    # Rebuild must-answer info from report files (union across all rounds)
    must_answer_items: Dict[str, bool] = {}
    must_answer_reasons: Dict[str, str] = {}

    for basename, report_data in report_files.items():
        items = report_data.get("items", [])
        if not isinstance(items, list):
            continue

        for item in items:
            if not isinstance(item, dict):
                continue
            item_handle = item.get("handle")
            if not item_handle:
                continue

            must_answer = item.get("must_answer", False)
            reason_must_answer = item.get("reason_must_answer")

            if must_answer or reason_must_answer:
                must_answer_items[item_handle] = True
                if reason_must_answer:
                    must_answer_reasons[item_handle] = reason_must_answer

    # Rule 5: Check must-answer items have proper dispositions (use fold)
    for handle in must_answer_items:
        disposition = final_dispositions.get(handle)
        if not disposition:
            return f"plan checkpoint incomplete (must-answer without quote: {handle})"

        if disposition == "accepted":
            return f"plan checkpoint incomplete (must-answer without quote: {handle})"

        if disposition in ["answered", "overridden"]:
            folded = fold.get(handle)
            if folded:
                excerpt_err = _check_excerpt_validity(handle, folded, adir)
                if excerpt_err:
                    return excerpt_err

        if disposition == "accepted-on-continue":
            folded = fold.get(handle)
            if not folded:
                return f"plan checkpoint incomplete (accepted-on-continue not found: {handle})"

            if folded.loop_end != "continue":
                return f"plan checkpoint incomplete (accepted-on-continue without loop_end: {handle})"

            # Check excerpt validity
            excerpt_err = _check_excerpt_validity(handle, folded, adir)
            if excerpt_err:
                return excerpt_err

    # F5: Check excerpt validity for ALL non-form records in fold (not just must-answer)
    # Only check records with dispositions that require excerpts: answered, overridden, accepted-on-continue
    for handle, fold_record in fold.items():
        item_data = fold_record.item_data
        source = item_data.get("source")
        disposition = fold_record.disposition

        # Skip form source (they don't need reply file check)
        if source == "form":
            continue

        # Only check dispositions that require excerpts
        if disposition not in ["answered", "overridden", "accepted-on-continue"]:
            continue

        # For all non-form records with excerpt-requiring dispositions, check validity
        excerpt_err = _check_excerpt_validity(handle, fold_record, adir)
        if excerpt_err:
            return excerpt_err

    # Rule 6: Check accepted items are only D or W
    for handle, disposition in final_dispositions.items():
        if disposition == "accepted":
            handle_entry = ledger_handles_and_tiers.get(handle)
            if handle_entry is None:
                # A handle first raised in a later round's report carries its tier on the report item.
                for report_data in report_files.values():
                    for r_item in report_data.get("items") or []:
                        if isinstance(r_item, dict) and r_item.get("handle") == handle:
                            handle_entry = r_item
            if handle_entry is None:
                # Handle not in ledger at all
                return f"plan checkpoint incomplete (accepted handle not in checkpoint ledger: {handle})"
            tier = handle_entry.get("tier")
            if tier is None:
                # Defense-in-depth secondary check (distinct from schema's early validation);
                # catches tier field missing on accepted items even if early checks missed it.
                return f"plan checkpoint incomplete (checkpoint ledger entry {handle} has no tier)"
            if tier not in schema.ACCEPTABLE_TIERS:
                # Tier exists but is not D or W
                return f"plan checkpoint incomplete (accepted non-D/W: {handle})"

    # Rule 7: Check reaction files exist and are complete
    missing_experts: List[str] = []
    for expert in seated:
        # Check for pre-show round-1
        found = False
        for entry in expected_reactions:
            if (
                isinstance(entry, dict)
                and entry.get("slug") == expert
                and entry.get("mode") == "pre-show"
                and entry.get("round") == 1
            ):
                found = True
                # Check file exists and has "complete": true sentinel
                path_str = entry.get("path")
                if path_str:
                    # F25: Confine path to session dir
                    confine_err = schema.confine_path_to_dir(path_str, session_dir)
                    if confine_err:
                        return f"plan checkpoint incomplete ({confine_err})"

                    path = session_dir / path_str
                    data = _load_reaction_file(path)
                    if not data or not data.get("complete"):
                        return f"plan checkpoint incomplete (reaction file missing or incomplete: {path_str})"
                break

        if not found:
            missing_experts.append(expert)

    if missing_experts:
        return f"plan checkpoint incomplete (missing pre-show reactions: {', '.join(missing_experts)})"

    # Rule 8, 8b: Check for protested D/W items and disagreement D/W items
    # Build evidence from pre-show reactions only
    evidence: Dict[str, Dict[str, str]] = {}

    for entry in expected_reactions:
        if not isinstance(entry, dict):
            continue
        if entry.get("mode") != "pre-show":
            continue

        slug = entry.get("slug")
        path_str = entry.get("path")
        if not slug or not path_str:
            continue

        path = session_dir / path_str
        data = _load_reaction_file(path)
        if not data:
            continue

        # Process each brief_id in the reaction file
        for brief_id, reaction_data in data.items():
            if brief_id == "complete" or not isinstance(reaction_data, dict):
                continue

            # Get the handle for this brief_id from ledger.briefs
            # (we'll check this in Rule 8b)
            brief_type = briefs.get(brief_id, {}).get("brief_type")

            # Classify the reaction using schema module
            classification = schema.classify_reaction(reaction_data, slug)

            # Find the handle(s) for this brief_id (from post-tier ledger)
            for handle, handle_data in ledger_handles_and_tiers.items():
                if handle_data.get("brief_id") == brief_id:
                    if handle not in evidence:
                        evidence[handle] = {}
                    evidence[handle][slug] = classification

    for handle, tier_data in ledger_handles_and_tiers.items():
        tier = tier_data.get("tier")
        brief_id = tier_data.get("brief_id")
        brief_type = tier_data.get("brief_type")

        if tier in ["decided", "worth-a-look"]:
            # Rule 8b: Check that tier is not "disagreement"
            if brief_type == "disagreement":
                return f"plan checkpoint tier mismatch ({handle} is a disagreement)"

            # Rule 8: Check that no reaction says "protested"
            handle_evidence = evidence.get(handle, {})
            for expert, reaction in handle_evidence.items():
                if reaction == "protested":
                    return f"plan checkpoint tier mismatch ({handle} protested by {expert})"

    # Rule 9: Raw-reply files existence is now checked in _check_excerpt_validity (Step 5)

    # Rule 10: Check for repeated pushbacks on same handle by same expert
    pushback_tracker: Dict[tuple, int] = {}  # (expert, handle) -> count

    # F9: First, check that all expected reply-mode reaction files exist and are complete
    for entry in expected_reactions:
        if not isinstance(entry, dict):
            continue
        if entry.get("mode") != "reply":
            continue

        slug = entry.get("slug")
        path_str = entry.get("path")
        if not slug or not path_str:
            continue

        path = session_dir / path_str
        data = _load_reaction_file(path)
        if not data or not data.get("complete"):
            return f"plan checkpoint incomplete (reaction file missing or incomplete: {path_str})"

    # Now process pushback reactions
    for entry in expected_reactions:
        if not isinstance(entry, dict):
            continue
        if entry.get("mode") != "reply":
            continue

        slug = entry.get("slug")
        path_str = entry.get("path")
        if not slug or not path_str:
            continue

        path = session_dir / path_str
        data = _load_reaction_file(path)
        if not data:
            continue

        for handle, reaction_data in data.items():
            if handle == "complete" or not isinstance(reaction_data, dict):
                continue
            if reaction_data.get("pushback") is True:
                key = (slug, handle)
                pushback_tracker[key] = pushback_tracker.get(key, 0) + 1

                if pushback_tracker[key] > 1:
                    return f"plan checkpoint repeated pushback ({slug} on {handle})"

    return None


def _check_ledger_in_receipt(receipt_text: str, flow_dir: Optional[Path], step: str, step_begin_ts: float, decisions_text: Optional[str] = None) -> Optional[str]:
    """Check ledger binding when ledger_format >= 1 (Step 4).

    Returns None if OK, or an error reason string.
    """
    if flow_dir is None:
        return None

    fmt = ledger_format_of(flow_dir)
    if fmt is None or fmt < 1:
        return None

    # Load ledger
    ledger_load = load_ledger(flow_dir)
    if isinstance(ledger_load, LedgerUnreadable):
        return REASON_LEDGER_UNREADABLE.format(detail=ledger_load.detail)

    # Parse Addressed: line
    addressed = parse_addressed(receipt_text)

    if isinstance(addressed, AddressedAbsent):
        return REASON_ADDRESSED_MISSING

    if isinstance(addressed, AddressedMalformed):
        return REASON_ADDRESSED_MALFORMED.format(detail=addressed.detail)

    # Get the listed seqs
    listed_seqs: FrozenSet[int] = frozenset()
    if isinstance(addressed, AddressedSeqs):
        listed_seqs = addressed.seqs

    # If no ledger records, listed_seqs must be empty
    records: Tuple[LedgerRecord, ...] = ()
    if isinstance(ledger_load, LedgerRecords):
        records = ledger_load.records

    # Validate each listed seq
    records_by_seq = {r.seq: r for r in records}
    for seq in listed_seqs:
        if seq not in records_by_seq:
            return REASON_LEDGER_UNKNOWN_SEQ.format(n=seq)
        rec = records_by_seq[seq]
        if rec.status != "pending":
            return REASON_LEDGER_UNKNOWN_SEQ.format(n=seq)
        # Check effective kind
        effective_kind = rec.kind
        if rec.kind == "correction" and rec.supersedes is not None:
            superseded = records_by_seq.get(rec.supersedes)
            if superseded:
                effective_kind = superseded.kind
        if effective_kind not in ("direction", "question"):
            return REASON_LEDGER_WRONG_KIND.format(n=seq)

    # Check owed coverage
    owed = owed_seqs(records, step, step_begin_ts)
    missing = owed - listed_seqs
    if missing:
        sorted_missing = sorted(missing)
        seqs_str = ", ".join(str(s) for s in sorted_missing)
        return REASON_DIRECTION_UNADDRESSED.format(seqs=seqs_str)

    # For plan step only: check that each owed seq is referenced in decisions.md (D11)
    if step == "plan":
        # D11: Treat None decisions_text as an error; report only unreferenced seqs
        if decisions_text is None:
            return "plan step ledger check: decisions.md not available"
        for seq in owed:
            if seq in records_by_seq:
                rec = records_by_seq[seq]
                if not references_seq(decisions_text, rec):
                    sorted_owed = sorted(owed)
                    seqs_str = ", ".join(str(s) for s in sorted_owed)
                    return REASON_DIRECTION_UNADDRESSED.format(seqs=seqs_str)

    return None


def check_plan(receipt_file: Path, since: float, home: Path, flow_dir: Optional[Path]) -> Optional[str]:
    """Check plan artifacts. Return error reason or None."""
    receipt = read_file(receipt_file)

    # Get FINAL_PLAN_PATH from last matching line
    plan_path_str = _last_header_value(receipt, "FINAL_PLAN_PATH")

    if not plan_path_str:
        return "plan artifacts missing (FINAL_PLAN_PATH not under plans/ or no invocation id)"

    plan_path = canonicalize_path(plan_path_str)
    plans_dir = (home / ".claude" / "plans").resolve()

    # Check path is under plans/
    if not _is_under_root(plan_path, plans_dir):
        return "plan artifacts missing (FINAL_PLAN_PATH not under plans/ or no invocation id)"

    # Check that FINAL_PLAN_PATH file exists
    if not plan_path.is_file():
        return "plan artifacts missing (FINAL_PLAN_PATH file does not exist)"

    # Extract invocation ID from basename
    basename = plan_path.name
    # Pattern: {slug}-{YYYYMMDDTHHMMSS}-{NNNNN}.md
    match = re.search(r"-(\d{8}T\d{6}-\d{5})\.md$", basename)
    if not match:
        return "plan artifacts missing (FINAL_PLAN_PATH not under plans/ or no invocation id)"

    invocation_id = match.group(1)

    # Find session dir: glob ~/.claude/plan-sessions/*/*-{invocation_id}
    session_root = home / ".claude" / "plan-sessions"
    matches = []
    if session_root.exists():
        for dir_path in session_root.glob(f"*/*-{invocation_id}"):
            if dir_path.is_dir():
                matches.append(dir_path)

    if len(matches) != 1:
        return f"plan artifacts missing (session dir: {len(matches)} matches for {invocation_id})"

    session_dir = matches[0]

    # Get the first-attempt identity floor for plan
    floor, from_log = _step_floor(flow_dir, "plan", since)
    floor_reason = REASON_PLAN_OLDER_FIRST if from_log else REASON_PLAN_OLDER_ATTEMPT

    # Check context.md mtime against the floor
    context_file = session_dir / "context.md"
    if not context_file.exists():
        return floor_reason

    try:
        context_mtime = context_file.stat().st_mtime
        if context_mtime < floor - MTIME_SKEW_SECS:
            return floor_reason
    except OSError:
        return floor_reason

    # Check selected-experts.md
    roster_file = session_dir / "selected-experts.md"
    if not roster_file.exists():
        return "plan artifacts missing (roster)"

    roster = read_file(roster_file)

    # Parse roster: find first table with header's first cell = "Expert"
    roster_rows = _parse_roster_table(roster)
    if not roster_rows:
        return "plan artifacts missing (roster)"

    # Load reviewer index
    index_file = home / ".claude" / "reviewers" / "index.yaml"
    reviewer_map = _load_reviewer_index(index_file) if index_file.exists() else {}

    # Check contributions
    for row in roster_rows:
        # Skip non-contributors
        if row.lower().startswith("auditor") or row.lower().startswith("synthesis"):
            continue

        # Strip trailing (annotation)
        name = re.sub(r"\s*\([^)]*\)$", "", row).strip()

        # Resolve name to file stem
        file_stem = reviewer_map.get(name.lower())
        if not file_stem:
            # Fallback: name lowercased, non-alphanumerics -> '-'
            file_stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")

        # Try {stem}-contribution.md or kebab-name form
        kebab = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        contrib_file = session_dir / f"{file_stem}-contribution.md"
        if not contrib_file.exists():
            contrib_file = session_dir / f"{kebab}-contribution.md"
        if not contrib_file.exists():
            return f"plan artifacts missing (contribution: {name} {CONTRIB_ABSENT})"

        contrib = read_file(contrib_file)

        # Check sentinel: last non-empty line
        lines = [ln for ln in contrib.split("\n") if ln.strip()]
        if not lines or lines[-1] != "<!-- contribution-end -->":
            return f"plan artifacts missing (contribution: {name} {CONTRIB_UNTERMINATED})"

        # Check for stand-in
        if _is_standin(contrib):
            return f"plan artifacts missing (contribution: {name} {CONTRIB_STANDIN})"

    # Check that plan.md exists in the session directory
    plan_session_file = session_dir / "plan.md"
    if not plan_session_file.is_file():
        return "plan artifacts missing (plan.md)"

    # Checkpoint completeness: every decision brief in decisions.md must have been put to the
    # human through the relay. decisions.md is written before the first Ask (even with zero
    # briefs), so its absence means the checkpoint never ran.
    decisions_file = session_dir / "decisions.md"
    if not decisions_file.exists():
        return "plan artifacts missing (decisions.md)"

    decisions_text = read_file(decisions_file)

    # Get attempt from receipt
    attempt, attempt_err = _resolve_attempt(receipt, flow_dir, "plan")
    if attempt_err or attempt is None:
        return f"{REASON_PLAN_INCOMPLETE} ({attempt_err})"

    # Count relayed questions, scoped by attempt. The plan-time check-command question (command:
    # expert-flow) is not a plan brief and must not inflate asked.
    relay_count = count_relayed_questions(flow_dir, "plan", receipt, attempt, exclude_command="expert-flow")

    # Check for report-kind checkpoint: any questions/plan-NN.json with kind: "report" and attempt == ATTEMPT
    is_report_checkpoint = False
    if flow_dir is not None:
        qdir = flow_dir / "questions"
        if qdir.exists():
            for qfile in qdir.glob("plan-*.json"):
                if qfile.is_file():
                    data, _ = validate_question_file(qfile, "plan")
                    if data is not None and data.get("kind") == "report" and data.get("attempt") == attempt:
                        is_report_checkpoint = True
                        break

    if is_report_checkpoint and flow_dir is not None:
        return check_report_checkpoint(session_dir, flow_dir, decisions_text, attempt, relay_count)

    # Fail closed: if ledger carries D/W/Q handles but we didn't take the report branch,
    # or if unreadable is non-empty in the legacy branch.
    # NOTE: this ledger-handle fail-closed is slated for rework under #310 and #308; keep the
    # "plan checkpoint incomplete (" reason prefix stable until those issues land.
    ledger = schema.extract_ledger_json(decisions_text)
    if ledger:
        # Check if ledger has D/W/Q handles (post-tier handles)
        ledger_handles = _ledger_handle_keys(ledger)
        if ledger_handles:
            # Ledger has handles but we didn't validate via report checkpoint, fail closed.
            # Say which situation applies so the reason is actionable, using the same suffix
            # info as the legacy path below.
            handles_txt = ", ".join(sorted(ledger_handles))
            detail_parts = []
            if relay_count.markers == 0:
                detail_parts.append("no relayed report files")
            elif flow_dir is None:
                detail_parts.append("flow dir unresolved")
            else:
                detail_parts.append("question files exist but none is a current-attempt kind: report checkpoint")
            if relay_count.unanswered:
                detail_parts.append(f"unanswered: {', '.join(relay_count.unanswered)}")
            if relay_count.malformed:
                detail_parts.append(f"malformed: {', '.join(relay_count.malformed)}")
            detail = ", ".join(detail_parts)
            return (
                f"plan checkpoint incomplete (ledger has D/W/Q handles but no report file was validated: "
                f"{detail}; handles: {handles_txt})"
            )
        else:
            # No top-level handles: legacy path defense in depth check for nested handles
            nested_reason = schema.nested_handle_map_reason(ledger)
            if nested_reason:
                return f"plan checkpoint incomplete ({nested_reason})"

    # Legacy per-question rule (fails closed on unanswered, malformed and out-of-attempt files)
    briefs = count_briefs(decisions_text)
    if relay_count.asked < briefs or relay_count.unanswered or _relay_anomaly_suffix(relay_count):
        reason = f"{REASON_PLAN_INCOMPLETE} (briefs: {briefs}, asked: {relay_count.asked}"
        reason += _relay_shortfall_suffix(relay_count, flow_dir, "plan", attempt, briefs > 0)
        reason += ")"
        return reason

    # Step 4: Check ledger binding (after artifact checks; D2: use _step_begin_ts helper)
    # D14: Guard the ledger check on Decision == "OK"
    decision = parse_receipt_field(receipt, "Decision")
    if decision == "OK" and flow_dir is not None:
        step_ts, ts_err = _step_begin_ts(flow_dir, "plan")
        fmt = ledger_format_of(flow_dir)
        # D2: Fail closed at ledger_format >= 1 or when malformed if we can't resolve begin timestamp
        if fmt is not None and (fmt >= 1 or fmt == -1) and ts_err is not None:
            return f"cannot verify ledger binding: {ts_err}"

        ledger_reason = _check_ledger_in_receipt(receipt, flow_dir, "plan", step_ts, decisions_text)
        if ledger_reason:
            return ledger_reason

    return None


def check_review(receipt_file: Path, since: float, home: Path, flow_dir: Optional[Path]) -> Optional[str]:
    """Check review artifacts. Return error reason or None."""
    receipt = read_file(receipt_file)

    # Get REVIEW_DIR from last matching line
    review_dir_str = _last_header_value(receipt, "REVIEW_DIR")

    if not review_dir_str:
        return "review artifacts missing (REVIEW_DIR not under reviews/)"

    review_dir = canonicalize_path(review_dir_str)
    reviews_root = (home / ".claude" / "reviews").resolve()

    # Check path is under reviews/
    if not _is_under_root(review_dir, reviews_root):
        return "review artifacts missing (REVIEW_DIR not under reviews/)"

    # Check required files
    for filename in ["claude-action-plan.md", "final-report.md", "findings.json"]:
        if not (review_dir / filename).exists():
            return f"review artifacts missing ({filename})"

    # Get the first-attempt identity floor for review
    floor, from_log = _step_floor(flow_dir, "review", since)
    floor_reason = REASON_REVIEW_OLDER_FIRST if from_log else REASON_REVIEW_OLDER_ATTEMPT

    # Check claude-action-plan.md mtime against the floor
    action_plan = review_dir / "claude-action-plan.md"
    try:
        mtime = action_plan.stat().st_mtime
        if mtime < floor - MTIME_SKEW_SECS:
            return floor_reason
    except OSError:
        return floor_reason

    # Check for reviewer checkpoints: >=2 *-pass1.md or *-pod.md
    checkpoints = list(review_dir.glob("*-pass1.md")) + list(review_dir.glob("*-pod.md"))
    if len(checkpoints) < 2:
        return f"review artifacts missing (reviewer checkpoints: {len(checkpoints)})"

    # Get attempt from receipt
    attempt, attempt_err = _resolve_attempt(receipt, flow_dir, "review")
    if attempt_err or attempt is None:
        return f"{REASON_REVIEW_INCOMPLETE} ({attempt_err})"

    # Rulings completeness: every *Needs you* item must have been put to the human through the relay.
    needs_you = count_needs_you_items(read_file(action_plan))
    relay_count = count_relayed_questions(flow_dir, "review", receipt, attempt)
    if relay_count.asked < needs_you or relay_count.unanswered or _relay_anomaly_suffix(relay_count):
        reason = f"{REASON_REVIEW_INCOMPLETE} (needs-you: {needs_you}, asked: {relay_count.asked}"
        reason += _relay_shortfall_suffix(relay_count, flow_dir, "review", attempt, needs_you > 0)
        reason += ")"
        return reason

    # Step 4: Check ledger binding (after artifact checks; D2: use _step_begin_ts helper)
    # D14: Guard the ledger check on Decision == "OK"
    decision = parse_receipt_field(receipt, "Decision")
    if decision == "OK" and flow_dir is not None:
        step_ts, ts_err = _step_begin_ts(flow_dir, "review")
        fmt = ledger_format_of(flow_dir)
        # D2: Fail closed at ledger_format >= 1 or when malformed if we can't resolve begin timestamp
        if fmt is not None and (fmt >= 1 or fmt == -1) and ts_err is not None:
            return f"cannot verify ledger binding: {ts_err}"

        ledger_reason = _check_ledger_in_receipt(receipt, flow_dir, "review", step_ts)
        if ledger_reason:
            return ledger_reason

    return None


def count_briefs(decisions: str) -> int:
    """Count `#### Q<n>` decision-brief headings in a plan session's decisions.md.

    Uses the distinct Q numbers to handle repeated headings (e.g., in checkpoint results).
    """
    q_numbers = BRIEF_HEADING_RE.findall(decisions)
    return len(set(q_numbers))


def count_needs_you_items(action_plan: str) -> int:
    """Count `### N.` items under the `## Needs you` heading of claude-action-plan.md.

    The section ends at the next `## ` heading. No section means zero items.
    """
    m = NEEDS_YOU_HEADING_RE.search(action_plan)
    if not m:
        return 0
    rest = action_plan[m.end():]
    nxt = re.search(r"^##\s", rest, re.MULTILINE)
    section = rest[: nxt.start()] if nxt else rest
    return len(NEEDS_YOU_ITEM_RE.findall(section))


def count_relayed_questions(
    flow_dir: Optional[Path],
    step: str,
    receipt_text: str,
    attempt: int,
    exclude_command: Optional[str] = None,
) -> RelayCount:
    r"""Count relayed questions from disk, scoped by attempt.

    Relayed questions are counted from disk: a `questions/<step>-NN.json` counts when its
    `attempt` equals the receipt's `ATTEMPT` (or a `reused-answers` marker names it) and its
    `answers/<step>-NN.json` exists; a question file without `attempt` does not count, and an
    `awaiting-answers` marker whose answers file is missing is reduced.

    `exclude_command`, when given, keeps question files whose `command` equals it out of `asked`
    (they are still selected, and an unanswered one is still reported). The plan step passes
    `expert-flow` so the orchestrator's plan-time check-command question is not counted as a plan brief.

    Selection rule. Candidates are the `questions/<step>-NN.json` files. A file is selected when:
    - it is non-report, passes the schema check, and its `attempt` equals the receipt's `ATTEMPT`; or
    - a `<!-- reused-answers: questions/<step>-NN.json -->` marker in the receipt names it and it
      passes the schema check.

    Classification:
    - A selected file with an answers file adds len(questions) to asked.
    - A selected file without one is unanswered.
    - An awaiting-answers marker naming a file with no answers file is also unanswered.
    - An awaiting-answers marker naming a question file that is answered but out of this attempt
      (its attempt differs, and no reused-answers marker names it) fails closed and is listed in
      out_of_attempt. It is never counted.
    - A current-attempt report-kind file without an answers file is unanswered.
    - A schema-invalid candidate is listed in malformed and never counted. Callers treat malformed
      and out_of_attempt entries as failures (fail closed), not merely as diagnostics.

    Returns RelayCount with: asked, files (selected filenames), unanswered,
    malformed, out_of_attempt, and markers (diagnostic).
    """
    # Find marker-named files from receipt text
    awaiting_re = re.compile(r"<!-- awaiting-answers: (questions/[^ ]+\.json) -->")
    reused_re = re.compile(r"<!-- reused-answers: (questions/[^ ]+\.json) -->")

    awaiting_paths = awaiting_re.findall(receipt_text)
    reused_paths = reused_re.findall(receipt_text)

    # Extract basenames and keep only those matching <step>-*.json
    awaiting_basenames = set()
    reused_basenames = set()

    for path_str in awaiting_paths:
        basename = Path(path_str).name
        if basename.startswith(f"{step}-"):
            awaiting_basenames.add(basename)

    for path_str in reused_paths:
        basename = Path(path_str).name
        if basename.startswith(f"{step}-"):
            reused_basenames.add(basename)

    marker_count = len(awaiting_basenames | reused_basenames)

    # If no flow dir, return zeros
    if flow_dir is None:
        return RelayCount(
            asked=0,
            files=[],
            unanswered=[],
            malformed=[],
            out_of_attempt=[],
            markers=marker_count,
        )

    qdir = flow_dir / "questions"
    adir = flow_dir / "answers"

    # Candidates: all <step>-NN.json files in questions/
    candidates = set()
    if qdir.exists():
        for cand_file in qdir.glob(f"{step}-*.json"):
            if cand_file.is_file():
                candidates.add(cand_file.name)

    # Add marker-named files even if they don't exist on disk yet
    candidates.update(awaiting_basenames)
    candidates.update(reused_basenames)

    # Select files according to the selection rule
    selected = []
    unanswered = []
    malformed = []
    out_of_attempt = []
    total = 0

    for basename in sorted(candidates):
        qfile = qdir / basename if qdir.exists() else None

        # Check if file exists and is readable
        if qfile is None or not qfile.is_file():
            # File doesn't exist on disk
            if basename in awaiting_basenames:
                # awaiting-answers marker names a non-existent file: unanswered
                unanswered.append(basename)
            continue

        # Validate the file's schema
        data, problem = validate_question_file(qfile, step)

        if problem is not None or data is None:
            # Schema invalid (data is None only alongside a problem; the check narrows the type)
            malformed.append(f"{basename} ({problem or 'unreadable'})")
            # Also check if this file has no answers and is named by awaiting-answers marker
            answers_file = adir / basename if adir.exists() else None
            if basename in awaiting_basenames and (answers_file is None or not answers_file.is_file()):
                unanswered.append(basename)
            continue

        # Extract attempt field
        file_attempt = data.get("attempt")

        # Selection rule:
        # 1. Non-report, attempt matches receipt attempt: select
        # 2. reused-answers marker names it: select
        # Otherwise: out of scope
        is_report = data.get("kind") == "report"
        is_reused = basename in reused_basenames

        if not is_report and file_attempt == attempt:
            # Current-attempt file: select it
            pass
        elif is_reused:
            # reused-answers marker: select it
            pass
        else:
            # Out of scope: not a selected non-report file.
            answers_file = adir / basename if adir.exists() else None
            has_answers = answers_file is not None and answers_file.is_file()
            if is_report and file_attempt == attempt:
                # Current-attempt report-kind file: validated by the report checkpoint, not counted
                # here. Without an answers file it never reached the human.
                if not has_answers:
                    unanswered.append(basename)
            elif basename in awaiting_basenames:
                if has_answers:
                    # Answered but from a different attempt, and no reused-answers marker
                    out_of_attempt.append(basename)
                else:
                    # No answers: unanswered regardless of attempt
                    unanswered.append(basename)
            continue

        # File is selected. Check for answers file.
        selected.append(basename)
        answers_file = adir / basename if adir.exists() else None

        if answers_file is not None and answers_file.is_file():
            # Has answers: count questions
            questions = data.get("questions", [])
            excluded = exclude_command is not None and data.get("command") == exclude_command
            if isinstance(questions, list) and not excluded:
                total += len(questions)
        else:
            # No answers file
            unanswered.append(basename)

    return RelayCount(
        asked=total,
        files=selected,
        unanswered=unanswered,
        malformed=malformed,
        out_of_attempt=out_of_attempt,
        markers=marker_count,
    )


def resolve_flow_dir(explicit: Optional[str], receipt_file: Path) -> Optional[Path]:
    """`--flow-dir` when given; else the receipt's grandparent when the receipt sits in `steps/`."""
    if explicit:
        return canonicalize_path(explicit)
    receipt = receipt_file.resolve()
    if receipt.parent.name == "steps":
        return receipt.parent.parent
    return None


def _count_commits(repo: str, base: str, branch: str) -> int:
    """Count commits from base to branch. Return commit count; error on failure."""
    try:
        result = subprocess.run(
            ["git", "-C", repo, "rev-list", "--count", "--end-of-options", base + ".." + branch],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECS,
        )
        if result.returncode != 0:
            error(f"Could not count commits: {result.stderr.strip()}")

        return int(result.stdout.strip())
    except subprocess.TimeoutExpired as e:
        error(f"Git operation failed: {e}")
    except ValueError as e:
        error(f"Git operation failed: {e}")


def _git_head(repo: str, branch: Optional[str]) -> str:
    """The step's final HEAD: the branch tip when --branch is given, else HEAD. Error on git failure."""
    ref = branch or "HEAD"
    try:
        result = subprocess.run(
            ["git", "-C", repo, "rev-parse", ref],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECS,
        )
        if result.returncode != 0:
            error(f"Could not read step HEAD: {result.stderr.strip()}")
        return result.stdout.strip()
    except subprocess.TimeoutExpired as e:
        error(f"Git operation failed: {e}")


@dataclass(frozen=True)
class CheckOutcome:
    """The CHECK lines of an OK implement/fix receipt (#338), parsed once. An absent line is None."""

    check: Optional[str]
    exit_code: Optional[str]
    source: Optional[str]
    sha: Optional[str]


def _parse_check_outcome(receipt: str) -> CheckOutcome:
    """Read the four CHECK lines from a receipt header."""
    return CheckOutcome(
        check=parse_receipt_field(receipt, "CHECK"),
        exit_code=parse_receipt_field(receipt, "CHECK_EXIT"),
        source=parse_receipt_field(receipt, "CHECK_SOURCE"),
        sha=parse_receipt_field(receipt, "CHECK_SHA"),
    )


@dataclass(frozen=True)
class RunRef:
    """The RECEIPT_CONTRACT and RUN_KEY lines of an OK implement/fix receipt (#346), parsed once.

    Fields:
    - status: 'present' if a well-formed RUN_KEY is in the header, 'grandfathered' if neither
      RECEIPT_CONTRACT nor RUN_KEY is present, or 'invalid' if there's an error.
    - key: The RUN_KEY value if status is 'present', otherwise None.
    - reason: An error message if status is 'invalid', otherwise None.
    """

    status: Literal["present", "grandfathered", "invalid"]
    key: Optional[str]
    reason: Optional[str]

    def __post_init__(self) -> None:
        """Reject illegal field combinations at construction, so no caller can carry one into a verdict."""
        if self.status == "present":
            legal = self.key is not None and RUN_KEY_RE.match(self.key) is not None and self.reason is None
        elif self.status == "grandfathered":
            legal = self.key is None and self.reason is None
        else:
            legal = self.key is None and self.reason is not None
        if not legal:
            raise ValueError(
                f"illegal RunRef: status={self.status!r}, key={self.key!r}, reason={self.reason!r}"
            )


def _parse_run_ref(receipt: str) -> RunRef:
    """Parse and validate RECEIPT_CONTRACT and RUN_KEY lines from a receipt header (#346).

    Rules for an OK implement/fix receipt:
    - Both lines must appear at most once and only in the header block (before first blank line).
    - If RECEIPT_CONTRACT is present and its value is not "1", return invalid with "unknown RECEIPT_CONTRACT '<v>'".
    - If RUN_KEY is present and malformed (doesn't match RUN_KEY_RE), return invalid.
    - If RUN_KEY is well-formed, return present with the key, regardless of whether the marker is there.
    - If RECEIPT_CONTRACT: 1 is present and RUN_KEY is absent, return invalid with specific reason.
    - If neither line is present, return grandfathered.
    - If RUN_KEY or RECEIPT_CONTRACT appear outside the header block (after blank line), return invalid.
    - If RUN_KEY or RECEIPT_CONTRACT appear more than once, return invalid.
    - If a line is a near-miss (matches NEAR_MISS_RE but not the exact column-0 form), return invalid. It
      never falls through to the grandfathered locate-fallback.
    """

    # Find all RUN_KEY and RECEIPT_CONTRACT lines in the whole receipt
    run_key_lines = []
    receipt_contract_lines = []
    header_end = None
    near_miss = None

    for i, line in enumerate(receipt.split("\n")):
        # Track where the header block ends
        if header_end is None:
            if not line.strip() or "<!-- step-end -->" in line:
                header_end = i

        if line.startswith("RUN_KEY:"):
            run_key_lines.append((i, line))
        elif line.startswith("RECEIPT_CONTRACT:"):
            receipt_contract_lines.append((i, line))
        elif near_miss is None:
            near = NEAR_MISS_RE.match(line)
            if near is not None:
                name = near.group(1).upper()
                near_miss = (
                    f"receipt {name} near-miss at line {i + 1} "
                    f"(must be an exact column-0 '{name}:' line)"
                )

    # If header_end is still None, the whole receipt is a header
    if header_end is None:
        header_end = len(receipt.split("\n"))

    # A near-miss is invalid, never grandfathered (see NEAR_MISS_RE)
    if near_miss is not None:
        return RunRef(status="invalid", key=None, reason=near_miss)

    # Check for duplicates
    if len(run_key_lines) > 1:
        return RunRef(status="invalid", key=None, reason="receipt RUN_KEY duplicated")
    if len(receipt_contract_lines) > 1:
        return RunRef(status="invalid", key=None, reason="receipt RECEIPT_CONTRACT duplicated")

    # Check if lines are outside the header block
    for line_num, _ in run_key_lines:
        if line_num >= header_end:
            return RunRef(status="invalid", key=None, reason="receipt RUN_KEY outside the header block")
    for line_num, _ in receipt_contract_lines:
        if line_num >= header_end:
            return RunRef(status="invalid", key=None, reason="receipt RECEIPT_CONTRACT outside the header block")

    # Parse RECEIPT_CONTRACT if present
    has_contract_marker = False
    if receipt_contract_lines:
        contract_line = receipt_contract_lines[0][1]
        contract_value = contract_line.split(":", 1)[1].strip()
        if contract_value != "1":
            return RunRef(status="invalid", key=None, reason=f"unknown RECEIPT_CONTRACT '{contract_value}'")
        has_contract_marker = True

    # Parse RUN_KEY if present
    run_key_value = None
    if run_key_lines:
        run_key_line = run_key_lines[0][1]
        run_key_value = run_key_line.split(":", 1)[1].strip()

        # Validate RUN_KEY format
        if not RUN_KEY_RE.match(run_key_value):
            return RunRef(status="invalid", key=None, reason="receipt RUN_KEY malformed")

        # If we have a well-formed key, return present
        return RunRef(status="present", key=run_key_value, reason=None)

    # No well-formed RUN_KEY found
    if has_contract_marker:
        # Marker present but no key: this is an error
        return RunRef(status="invalid", key=None, reason="receipt missing RUN_KEY (required by RECEIPT_CONTRACT: 1)")

    # Neither line present: grandfathered
    return RunRef(status="grandfathered", key=None, reason=None)


def _check_gate_reason(
    receipt: str,
    repo: str,
    branch: Optional[str],
    main_worktree: Optional[str],
    check_worktree: Optional[str] = None,
) -> Optional[str]:
    """Validate an OK receipt's check lines against the resolver and the step's final HEAD (#338).

    The resolver is `checks.resolve_check_command` run in-process, so the receipt cannot vouch for
    its own command or an opt-out. Return the named rejection reason, or None when the lines hold.

    Trust scope (documented, not enforced): the resolver reads repo-cache.json and project.yaml from
    the step's own worktree first, and that worktree is agent-writable. An agent that edits its own
    worktree config can make the resolver report a command or an opt-out it chose, and this gate
    would then agree with it. The gate catches honest mistakes (a stale, substituted or unrun check,
    or an opt-out the config does not carry); it does not defend against a deliberately falsified
    worktree config. Preferring the main worktree's config would close that gap but changes the
    resolution order in scripts/workflow/checks.py, so it is out of scope here.
    """
    # scripts/workflow is a package under the repo root, the parent of this script's directory.
    # Imported lazily so the plan, review and other modes never depend on it.
    repo_root = str(Path(__file__).resolve().parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from scripts.workflow import checks
    from scripts.workflow.checks import OPT_OUT_SOURCE

    outcome = _parse_check_outcome(receipt)
    if not outcome.check:
        return "check outcome missing from receipt"
    check_exit = outcome.exit_code or "none"

    main_path = Path(main_worktree) if main_worktree else None
    # Resolve against the step's own worktree (where the Final check resolved and ran); fall back to --repo.
    resolve_root = Path(check_worktree) if check_worktree else Path(repo)
    try:
        # The receipt may name either the resolved minimum command (check_minimum, or the full
        # command when check_minimum is absent) or the resolved full command. Both resolve from
        # the same config, so the receipt still cannot vouch for a command the resolver did not report.
        full = checks.resolve_check_detail(resolve_root, main_path, mode="full")
        minimum = checks.resolve_check_detail(resolve_root, main_path, mode="minimum")
    except Exception as exc:  # a resolver crash means the check could not run, not that none is configured
        return f"check-not-run: resolver unavailable ({type(exc).__name__}: {exc})"

    # Resolutions that name a command, full first; the first one is the primary view for the
    # opt-out, contradiction and not-configured rules below.
    accepted = [r for r in (full, minimum) if r.command is not None]
    if accepted:
        command, source, failure_reason = accepted[0].command, accepted[0].source, accepted[0].failure_reason
    else:
        command, source, failure_reason = None, full.source, full.failure_reason

    # Contradictory resolver output (a command and an opt-out at once) is never a valid basis for a pass.
    if command is not None and source == OPT_OUT_SOURCE:
        return f"resolver reported both a command ('{command}') and an opt-out (contradictory)"

    if outcome.check == CHECK_OPTED_OUT:
        # Rule (d): an opt-out is accepted only when the resolver itself reported one, with no command.
        if command is not None or source != OPT_OUT_SOURCE:
            return (
                "check opted out in receipt, but the resolver did not report an opt-out "
                f"(resolver source '{source or 'none'}')"
            )
        if outcome.source != OPT_OUT_SOURCE:
            return f"check source mismatch: opt-out receipt names CHECK_SOURCE '{outcome.source or 'none'}'"
    elif command is None:
        # Rule (e): nothing resolves and there is no opt-out, so an OK receipt cannot vouch for a check.
        if source == OPT_OUT_SOURCE:
            return f"check substituted: receipt ran '{outcome.check}', resolved '{source}'"
        return (
            f"check not configured: receipt says OK with '{outcome.check}' but no check command resolves "
            f"({' '.join((failure_reason or 'no reason reported by the resolver').split())})"
        )
    else:
        # Rule (b): the receipt must name a resolved command verbatim: the minimum or the full one.
        matched = next((r for r in accepted if r.command == outcome.check), None)
        if matched is None:
            # Unique, in order: a minimum resolution that fell back to the full command repeats it.
            expected = " or ".join(dict.fromkeys(f"'{r.command}'" for r in accepted))
            return f"check substituted: receipt ran '{outcome.check}', resolved {expected}"
        # Rule (c): a resolved check must have passed; CHECK_EXIT none or missing is not a pass.
        if check_exit != "0":
            return f"check did not pass: CHECK_EXIT '{check_exit}'"
        # The receipt's CHECK_SOURCE must match where the resolver found the matched command.
        if outcome.source != matched.source:
            return (
                f"check source mismatch: receipt CHECK_SOURCE '{outcome.source or 'none'}', "
                f"resolver source '{matched.source or 'none'}'"
            )

    # Rule (f): the check must have run on the step's final HEAD, not on an earlier tree.
    head = _git_head(repo, branch)
    if outcome.sha != head:
        return f"check ran on {outcome.sha or 'none'}, step ends at {head}"

    return None


def _undecided_reason(receipt: str) -> Optional[str]:
    """Fail closed (#338): an implement/fix receipt whose Decision is not OK or FAILED in the header block.

    parse_receipt_field stops at the first blank line, so a Decision (or CHECK lines) that sits
    below a blank line reads as absent. Treating that as "not OK" would skip the check gate, so it
    is rejected by name instead.
    """
    if parse_receipt_field(receipt, "Decision") in ("OK", "FAILED"):
        return None
    return (
        "receipt Decision missing or outside the header block "
        "(no blank line may precede the CHECK, ATTEMPT and Decision lines)"
    )


def _load_plan_test_paths() -> ModuleType:
    """Load plan-test-paths.py via importlib (hyphenated filename, next to this script)."""
    module_path = Path(__file__).parent / "plan-test-paths.py"
    spec = importlib.util.spec_from_file_location("plan_test_paths", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"no import spec for {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_zero_unit_plan(plan_path: Path, root: Optional[Path] = None) -> Optional[str]:
    """Cross-check a plan for an OK zero-units receipt (#526).

    A zero-unit plan's Implementation Steps may list only test files (none in practice), and its
    "### Tests (written spec-blind in Round 2)" section must be non-empty and carry a Targets: line.
    Targets resolve against root (the repo being verified; default: the git top level of the cwd).
    The grammar and path rules are shared with plan-test-paths.py through zero_units.py.
    Returns an error reason, or None when the plan is consistent with a zero-unit run.
    """
    try:
        text = plan_path.read_text(encoding="utf-8")
    except OSError as e:
        return f"zero-unit plan unreadable: {plan_path} ({e})"

    try:
        plan_test_paths = _load_plan_test_paths()
        is_test_path = plan_test_paths._get_is_test_path()
        step_file_paths = plan_test_paths._get_step_file_paths()
    except Exception as e:
        return f"zero-unit plan cross-check unavailable: {e}"

    return zero_units.zero_unit_plan_problem(
        text, is_test_path, step_file_paths, root if root is not None else zero_units.repo_root()
    )


def _check_zero_unit_receipt(
    receipt: str, decision: Optional[str], plan_path: Optional[Path], step: str = "implement",
    repo: Optional[str] = None,
) -> Optional[str]:
    """Run the zero-units plan cross-check for an OK zero-units implement receipt (#526).

    Without --plan the receipt does not name its plan, so the check is skipped with a note.
    A fix step's plan is a claude-action-plan.md, which has no Tests section or Targets line
    (its zero-unit rule is the new-test anchor check in /implement-with-haiku), so the
    cross-check is restricted to implement and a fix step is never failed by it.
    """
    if decision != "OK" or parse_receipt_field(receipt, SPLIT_BASIS_FIELD) != ZERO_UNITS_BASIS:
        return None
    if step != "implement":
        return None
    if plan_path is None:
        print("zero-units plan cross-check: plan unresolved (no --plan given)", file=sys.stderr)
        return None
    return check_zero_unit_plan(plan_path, Path(repo) if repo else None)


def check_implement(
    receipt_file: Path,
    repo: str,
    branch: str,
    base: str,
    main_worktree: Optional[str] = None,
    check_worktree: Optional[str] = None,
    flow_dir: Optional[Path] = None,
    plan_path: Optional[Path] = None,
) -> Optional[str]:
    """Check implement artifacts. Return error reason or None."""
    count = _count_commits(repo, base, branch)
    if count < 1:
        return f"implement artifacts missing (no new commits on {branch} since step began)"

    # Check discarded files (parse from receipt and validate against branch)
    receipt = read_file(receipt_file)
    discarded_files = parse_discarded_files_block(receipt)
    if discarded_files:
        discard_error = check_discarded_files(repo, branch, discarded_files)
        if discard_error:
            return discard_error

    # Check split basis fields (unit sizing grammar and validation, #319)
    decision = parse_receipt_field(receipt, "Decision")
    split_basis_error = validate_split_basis_fields(receipt, decision)
    if split_basis_error:
        return split_basis_error
    zero_unit_error = _check_zero_unit_receipt(receipt, decision, plan_path, repo=repo)
    if zero_unit_error:
        return zero_unit_error

    # An OK receipt must carry a check outcome that matches the resolver and the final HEAD.
    undecided = _undecided_reason(receipt)
    if undecided:
        return undecided
    if parse_receipt_field(receipt, "Decision") == "OK":
        gate_reason = _check_gate_reason(receipt, repo, branch, main_worktree, check_worktree)
        if gate_reason:
            return gate_reason

    # Step 4: Check ledger binding (after artifact checks; D2: use _step_begin_ts helper)
    # D14: Guard the ledger check on Decision == "OK"
    decision = parse_receipt_field(receipt, "Decision")
    if flow_dir is None:
        flow_dir = resolve_flow_dir(None, receipt_file)
    if decision == "OK" and flow_dir is not None:
        step_ts, ts_err = _step_begin_ts(flow_dir, "implement")
        fmt = ledger_format_of(flow_dir)
        # D2: Fail closed at ledger_format >= 1 or when malformed if we can't resolve begin timestamp
        if fmt is not None and (fmt >= 1 or fmt == -1) and ts_err is not None:
            return f"cannot verify ledger binding: {ts_err}"

        ledger_reason = _check_ledger_in_receipt(receipt, flow_dir, "implement", step_ts)
        if ledger_reason:
            return ledger_reason

    # #511: human-approved existing-test changes (edits and removals).
    if decision == "OK":
        step_ts_implement = _step_begin_ts(flow_dir, "implement")[0] if flow_dir else 0.0
        test_changes_reason = check_test_changes(receipt, repo, flow_dir, "implement", base or None, branch, step_ts_implement)
        if test_changes_reason:
            return test_changes_reason

    return None


TestEditStep = Literal["fix", "implement"]
TestEditKind = Literal["edit", "removal"]
TestEditStatus = Literal["M", "D"]
# (finding id, path) -> (kind, blob id). The blob id is set for implement labels only (fix labels carry none).
ApprovedMap = Dict[Tuple[str, str], Tuple[TestEditKind, Optional[str]]]
# One receipt TEST_EDIT / TEST_REMOVAL / TEST_EDIT: none value, tagged with its line kind.
TestEditEntry = Tuple[Literal["none", "edit", "removal"], str]

_TEST_EDIT_COMMIT_RE = re.compile(r"[0-9a-f]{40}")
_TEST_EDIT_ANSWER_REF_RES = {
    "fix": re.compile(r"answers/fix-([0-9]+)\.json"),
    "implement": re.compile(r"answers/implement-([0-9]+)\.json"),
}
# Approval labels exactly as the questions emit them: `Approve edit: <id> <path>` for fix,
# `Approve edit: <id> <path> <blob>` (full 40-hex blob id) for implement.
_APPROVE_EDIT_RE = {
    "fix": re.compile(r"Approve edit: (\S+) (\S+)"),
    "implement": re.compile(r"Approve edit: (\S+) (\S+) ([0-9a-f]{40})"),
}
_APPROVE_REMOVAL_RE = {
    "fix": re.compile(r"Approve removal: (\S+) (\S+)"),
    "implement": re.compile(r"Approve removal: (\S+) (\S+) ([0-9a-f]{40})"),
}
_HEAL_TRAILER_RE = re.compile(r"^Flow-Heal:")


class ReceiptTestEditLine(NamedTuple):
    """One parsed `TEST_EDIT/TEST_REMOVAL: <finding id> <path> <answers ref>` receipt line."""
    finding_id: str
    path: str
    ref: str
    kind: TestEditKind


class ApprovedTestChanges(NamedTuple):
    """Result of _load_approved_test_changes: exactly one of `approved` and `error` is set."""
    approved: Optional[ApprovedMap]
    error: Optional[str]


def _load_approved_test_changes(flow_dir: Path, answer_ref: str, step: TestEditStep) -> ApprovedTestChanges:
    """Return the (finding id, path) pairs approved in answers/<step>-<SEQ>.json with their kind and blob id.

    Reads the answer values in the shape the relay writes (`"answers": {qid: label}`), and the sibling
    questions/<step>-<SEQ>.json that offered the options. An answer counts only when it is a plain string
    equal to an `Approve edit:` or `Approve removal:` option label that the question with that id actually
    offered; a list value (multiSelect shape) or text that is not one of the question's own option labels
    is declined, so typed "Other" text never approves a change the question did not offer. A label that
    does not match the step's label shape (implement labels must carry a 40-hex blob id) is declined, so
    the receipt line that names it fails as not approved. Fails closed on a ref outside the step-scoped
    pattern, a file outside FLOW_DIR, or unreadable JSON.
    """
    m = _TEST_EDIT_ANSWER_REF_RES[step].fullmatch(answer_ref)
    if not m:
        return ApprovedTestChanges(None, f"test-edit: invalid answer ref: {answer_ref}")
    seq = m.group(1)
    answers_file = flow_dir / "answers" / f"{step}-{seq}.json"
    questions_file = flow_dir / "questions" / f"{step}-{seq}.json"
    for candidate in (answers_file, questions_file):
        if not _is_under_root(candidate.resolve(), flow_dir.resolve()):
            return ApprovedTestChanges(None, f"test-edit: answer file outside FLOW_DIR: {answer_ref}")
    if not answers_file.is_file():
        return ApprovedTestChanges(None, f"test-edit: answer file not found: {answer_ref}")
    if not questions_file.is_file():
        return ApprovedTestChanges(None, f"test-edit: question file not found for {answer_ref}")
    try:
        data = json.loads(answers_file.read_text(encoding="utf-8"))
        qdata = json.loads(questions_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return ApprovedTestChanges(None, f"test-edit: cannot read answers for {answer_ref}: {e}")
    answers = data.get("answers") if isinstance(data, dict) else None
    questions = qdata.get("questions") if isinstance(qdata, dict) else None
    if not isinstance(answers, dict) or not isinstance(questions, list):
        return ApprovedTestChanges(None, f"test-edit: answers file malformed for {answer_ref}")
    offered: Dict[str, Set[str]] = {}
    for question in questions:
        if not isinstance(question, dict) or not isinstance(question.get("id"), str):
            continue
        options = question.get("options")
        labels = {o.get("label") for o in options if isinstance(o, dict)} if isinstance(options, list) else set()
        offered[question["id"]] = {label for label in labels if isinstance(label, str)}
    edit_re = _APPROVE_EDIT_RE[step]
    removal_re = _APPROVE_REMOVAL_RE[step]
    approved: ApprovedMap = {}
    for qid, label in answers.items():
        if not isinstance(label, str) or label not in offered.get(qid, set()):
            continue
        edit = edit_re.fullmatch(label)
        if edit:
            approved[(edit.group(1), edit.group(2))] = ("edit", _label_blob(edit))
            continue
        removal = removal_re.fullmatch(label)
        if removal:
            approved[(removal.group(1), removal.group(2))] = ("removal", _label_blob(removal))
    return ApprovedTestChanges(approved, None)


def _label_blob(label_match: "re.Match[str]") -> Optional[str]:
    """The blob id captured by an implement label pattern, or None for a fix label (two-token pattern)."""
    return label_match.group(3) if label_match.re.groups == 3 else None


def _get_blob_id(repo: str, commit: str, path: str, is_preimage: bool = False) -> Optional[str]:
    """Get the 40-hex blob id for a path in a commit.

    If is_preimage is True, reads from commit^:<path> (pre-image for deletions).
    Otherwise, reads from commit:<path> (post-image).
    Returns the full 40-hex blob id or None if it cannot be read.
    """
    try:
        ref = f"{commit}^:{path}" if is_preimage else f"{commit}:{path}"
        result = subprocess.run(
            ["git", "-C", repo, "rev-parse", ref],
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SECS,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        return None
    except (subprocess.TimeoutExpired, OSError):
        return None


def _commit_mode_reason(repo: str, commit: str, paths: Set[str]) -> Optional[str]:
    """Approved paths keep their file mode across the approval commit and are never symlinks (120000).

    Reads `git diff-tree --raw -z` with no renames. Each entry is a colon-prefixed meta field
    (`:<oldmode> <newmode> <oldsha> <newsha> <status>`), NUL, then the path. A deletion has newmode
    000000, so only its old mode is checked. Any failure to read or parse the output is a reason.
    """
    failed = f"test-edit: cannot read file modes of TEST_EDIT_COMMIT {commit}"
    try:
        result = subprocess.run(
            ["git", "-C", repo, "diff-tree", "--raw", "-z", "-r", "--no-renames", f"{commit}^", commit],
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SECS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return failed
    if result.returncode != 0:
        return failed
    tokens = result.stdout.split("\0")
    i = 0
    while i < len(tokens):
        meta = tokens[i]
        i += 1
        if not meta:
            continue
        fields = meta.split()
        if len(fields) != 5 or not fields[0].startswith(":"):
            return f"test-edit: cannot parse file modes of TEST_EDIT_COMMIT {commit}"
        status = fields[4][:1]
        path_count = 2 if status in ("R", "C") else 1
        if i + path_count > len(tokens):
            return f"test-edit: cannot parse file modes of TEST_EDIT_COMMIT {commit}"
        path = tokens[i + path_count - 1]
        i += path_count
        if path not in paths:
            continue
        old_mode = fields[0][1:]
        new_mode = fields[1]
        if old_mode == "120000" or new_mode == "120000":
            return f"allow-test-change-mode: {path}"
        if status != "D" and old_mode != new_mode:
            return f"allow-test-change-mode: {path}"
    return None


def _test_edit_commit_reason(repo: str, commit: str, paths_by_status: Dict[TestEditStatus, Set[str]]) -> Optional[str]:
    """The approval commit must change exactly the approved paths with their approved statuses.

    paths_by_status: maps status ("M" or "D") to the set of paths approved with that status.
    """
    try:
        result = subprocess.run(
            ["git", "-C", repo, "diff", "--name-status", "--no-renames", "-z", "--end-of-options", f"{commit}^", commit],
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SECS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return f"test-edit: cannot diff TEST_EDIT_COMMIT {commit}"
    if result.returncode != 0:
        return f"test-edit: cannot diff TEST_EDIT_COMMIT {commit} (unknown commit or no parent)"
    # -z: NUL-separated status/path pairs, so git never C-quotes a path (non-ASCII, tabs, quotes).
    fields = [f for f in result.stdout.split("\0") if f]
    if len(fields) % 2:
        return f"test-edit: cannot parse diff of TEST_EDIT_COMMIT {commit}"
    changed: Dict[str, str] = {}
    for status, path in zip(fields[0::2], fields[1::2]):
        changed[path] = status

    for status, paths in paths_by_status.items():
        for path in sorted(paths):
            if path not in changed:
                return f"test-edit: TEST_EDIT_COMMIT {commit} does not change approved path: {path}"
            if changed[path] != status:
                return f"test-edit: {path} has status {changed[path]} in TEST_EDIT_COMMIT {commit}, approved as {status}"

    all_approved: Set[str] = set()
    for paths in paths_by_status.values():
        all_approved.update(paths)
    extra = sorted(set(changed) - all_approved)
    if extra:
        return f"test-edit: TEST_EDIT_COMMIT {commit} changes paths not approved: {', '.join(extra)}"

    return None


def _commit_ancestry_reason(repo: str, commit: str, base: str, branch: str, step: TestEditStep = "fix") -> Optional[str]:
    """Approval commit must sit strictly after `base` and be reachable from `branch`."""
    def is_ancestor(older: str, newer: str) -> Optional[bool]:
        try:
            result = subprocess.run(
                ["git", "-C", repo, "merge-base", "--is-ancestor", older, newer],
                capture_output=True, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT_SECS)
        except (subprocess.TimeoutExpired, OSError):
            return None
        if result.returncode == 0:
            return True
        return False if result.returncode == 1 else None

    range_name = "implement range" if step == "implement" else "fix range"
    if commit == base:
        return f"test-edit: TEST_EDIT_COMMIT {commit} is the {range_name} base, not a commit in it"
    on_branch = is_ancestor(commit, branch)
    if on_branch is None:
        return f"test-edit: cannot check TEST_EDIT_COMMIT {commit} against {branch}"
    if not on_branch:
        return f"test-edit: TEST_EDIT_COMMIT {commit} is not on {branch}"
    after_base = is_ancestor(base, commit)
    if after_base is None:
        return f"test-edit: cannot check TEST_EDIT_COMMIT {commit} against base {base}"
    if not after_base:
        return f"test-edit: TEST_EDIT_COMMIT {commit} is not in the {range_name} after {base}"
    return None


def _commit_parent_reason(repo: str, commit: str, base: Optional[str]) -> Optional[str]:
    """For implement: the approval commit's parent must be the --base commit, compared as a full SHA."""
    if base is None:
        return f"test-edit: no --base to check TEST_EDIT_COMMIT {commit} parent against"
    base_sha = _resolve_commit(repo, base)
    if base_sha is None:
        return f"test-edit: cannot resolve --base {base}"
    try:
        result = subprocess.run(
            ["git", "-C", repo, "rev-parse", f"{commit}^"],
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SECS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return f"test-edit: cannot check TEST_EDIT_COMMIT {commit} parent"
    if result.returncode != 0:
        return f"test-edit: cannot get parent of TEST_EDIT_COMMIT {commit}"
    parent = result.stdout.strip()
    if parent != base_sha:
        return f"test-edit: TEST_EDIT_COMMIT {commit} parent {parent} is not --base {base_sha}"
    return None


def _approved_paths_untouched_reason(repo: str, commit: str, branch: str, paths: Set[str]) -> Optional[str]:
    """Approved paths must be unchanged between the approval commit and the branch tip."""
    if not paths:
        return None
    try:
        result = subprocess.run(
            ["git", "-C", repo, "diff", "--name-status", "--no-renames", "-z", "--end-of-options",
             commit, branch, "--"] + sorted(paths),
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SECS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return f"test-edit: cannot check approved paths after TEST_EDIT_COMMIT {commit}"
    if result.returncode != 0:
        return f"test-edit: cannot check approved paths after TEST_EDIT_COMMIT {commit}"
    # -z --name-status output is status/path pairs; the first changed path is the second field.
    fields = [f for f in result.stdout.split("\0") if f]
    if not fields:
        return None
    if len(fields) >= 2:
        return f"approved-path-touched: {fields[1]}"
    return "approved-path-touched: approved path changed after approval commit"


def _commit_time(repo: str, commit: str) -> Optional[float]:
    """Committer time of `commit` in epoch seconds, or None when it cannot be read."""
    try:
        result = subprocess.run(
            ["git", "-C", repo, "show", "-s", "--format=%ct", commit],
            capture_output=True, encoding="utf-8", errors="replace", timeout=GIT_TIMEOUT_SECS)
        return float(result.stdout.strip()) if result.returncode == 0 else None
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None


def _scan_test_edit_lines(receipt: str) -> Tuple[List[TestEditEntry], List[str]]:
    """Scan the whole receipt (not only the header block) for TEST_EDIT, TEST_REMOVAL and TEST_EDIT_COMMIT lines."""
    entries: List[TestEditEntry] = []
    commits: List[str] = []
    for line in receipt.split("\n"):
        if line.startswith("TEST_EDIT_COMMIT:"):
            commits.append(line[len("TEST_EDIT_COMMIT:"):].strip())
        elif line.startswith("TEST_EDIT:"):
            value = line[len("TEST_EDIT:"):].strip()
            entries.append(("none", value) if value == "none" else ("edit", value))
        elif line.startswith("TEST_REMOVAL:"):
            entries.append(("removal", line[len("TEST_REMOVAL:"):].strip()))
    return entries, commits


def _test_edit_shape_reason(entries: List[TestEditEntry], commit: Optional[str]) -> Optional[str]:
    """How the TEST_EDIT/TEST_REMOVAL lines pair with TEST_EDIT_COMMIT. None when the pairing is valid."""
    has_none = any(kind == "none" for kind, _ in entries)
    has_items = any(kind != "none" for kind, _ in entries)
    if has_none:
        if has_items:
            return "test-edit: TEST_EDIT: none mixed with approved edit lines"
        if commit is not None:
            return f"test-edit: TEST_EDIT_COMMIT {commit} present with TEST_EDIT: none"
        return None
    if not has_items:
        return None if commit is None else "test-edit: TEST_EDIT_COMMIT without a TEST_EDIT line"
    if commit is None:
        return "test-edit: TEST_EDIT lines without TEST_EDIT_COMMIT"
    if not _TEST_EDIT_COMMIT_RE.fullmatch(commit):
        return f"test-edit: malformed TEST_EDIT_COMMIT: {commit}"
    return None


def _parse_receipt_test_lines(entries: List[TestEditEntry], step: TestEditStep) -> Tuple[List[ReceiptTestEditLine], Optional[str]]:
    """Parse each `<finding id> <path> <answers ref>` value. Returns (lines, reason)."""
    lines: List[ReceiptTestEditLine] = []
    ref_re = _TEST_EDIT_ANSWER_REF_RES[step]
    for kind, value in entries:
        if kind == "none":
            continue
        parts = value.split()
        # Exactly three tokens: a finding id or path with whitespace splits into extra tokens and fails closed here.
        if len(parts) != 3:
            return [], (
                f"test-edit: malformed TEST_{kind.upper()} line (must be exactly `<finding id> <path> <answers ref>`, "
                f"no whitespace in the finding id or path): {value}"
            )
        if not ref_re.fullmatch(parts[2]):
            return [], f"test-edit: malformed TEST_{kind.upper()} line: {value}"
        lines.append(ReceiptTestEditLine(parts[0], parts[1], parts[2], kind))
    return lines, None


def _approval_ancestry_reason(repo: str, commit: str, base: Optional[str], branch: str, step: TestEditStep) -> Optional[str]:
    """fix: the approval commit sits in the fix range (skipped without a base). implement: parent is --base."""
    if step == "fix":
        if base is None:
            return None
        return _commit_ancestry_reason(repo, commit, base, branch, step)
    return _commit_parent_reason(repo, commit, base)


def _commit_message_reason(repo: str, commit: str) -> Optional[str]:
    """The approval commit message must carry no Flow-Heal: or Merge-Gate: trailer; an unreadable message is a reason."""
    failed = f"test-edit: cannot read TEST_EDIT_COMMIT {commit} message"
    try:
        result = subprocess.run(
            ["git", "-C", repo, "log", "-1", "--format=%B", commit],
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SECS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return failed
    if result.returncode != 0:
        return failed
    for line in result.stdout.split("\n"):
        if _HEAL_TRAILER_RE.match(line) or line.startswith("Merge-Gate:"):
            return f"test-edit: approval commit message contains forbidden trailer: {line}"
    return None


def _check_test_edit_ledger(
    repo: str, commit: str, flow_dir: Path, step: TestEditStep,
    test_lines: List[ReceiptTestEditLine], receipt: str, step_ts: float,
) -> Optional[str]:
    """fix: timestamp cut-off against the step begin. implement: each ref bound to its own ledger record."""
    if step == "implement":
        return _check_ledger_records_implement(flow_dir, {tl.ref: tl.kind for tl in test_lines}, receipt)
    commit_ts = _commit_time(repo, commit)
    not_before = step_ts if commit_ts is not None and commit_ts >= step_ts else 0.0
    return _check_ledger_records(flow_dir, {tl.ref for tl in test_lines}, step="fix", not_before=not_before)


def _check_approved_pairs(
    test_lines: List[ReceiptTestEditLine], approved_by_ref: Dict[str, ApprovedMap],
) -> Optional[str]:
    """Each receipt line must match an approval the question offered, with the same kind (edit or removal)."""
    for tl in test_lines:
        approved = approved_by_ref[tl.ref]
        entry = approved.get((tl.finding_id, tl.path))
        if entry is None:
            if any(approved_path == tl.path for _, approved_path in approved):
                return f"test-edit: finding {tl.finding_id} is not approved for {tl.path} ({tl.ref})"
            return f"test-edit: path not approved: {tl.path} (finding {tl.finding_id}, {tl.ref})"
        if entry[0] != tl.kind:
            return f"test-edit: {tl.path} is approved as {entry[0]} but the receipt declares {tl.kind} ({tl.ref})"
    return None


def check_test_changes(
    receipt: str, repo: str, flow_dir: Optional[Path], step: TestEditStep,
    base: Optional[str] = None, branch: str = "HEAD", step_ts: float = 0.0,
) -> Optional[str]:
    """Cross-check an OK receipt's TEST_EDIT/TEST_REMOVAL lines against the approval record.

    Parameterized by step (fix or implement). No TEST_EDIT/TEST_REMOVAL or TEST_EDIT_COMMIT line:
    nothing to check. `TEST_EDIT: none` with no commit: nothing further.

    Checks:
    (a) each ref is answers/<step>-<SEQ>.json inside FLOW_DIR
    (b) each ref is pinned by a non-superseded ledger record
    (c) each (finding id, path) pair is approved with the correct kind (edit/removal)
    (d) the approval commit changes exactly the approved paths with approved statuses
    (e) for fix: approval commit in fix range; for implement: parent equals --base
    (f) for fix: approval timestamp >= step_ts; for implement: each ref bound to its own ledger record
    (g) no symlink mode (120000) or mode changes at approved paths
    (h) no HEAL_TRAILER_RE or Merge-Gate: lines in the message
    (i) for implement: approval commit recap lines present for each path
    (j) for implement: each committed blob equals the blob id in its approval label
    """
    entries, commits = _scan_test_edit_lines(receipt)
    if not entries and not commits:
        return None
    if len(commits) > 1:
        return "test-edit: more than one TEST_EDIT_COMMIT line"
    commit = commits[0] if commits else None

    shape_reason = _test_edit_shape_reason(entries, commit)
    if shape_reason:
        return shape_reason
    if commit is None:
        return None  # only `TEST_EDIT: none` remains

    test_lines, parse_reason = _parse_receipt_test_lines(entries, step)
    if parse_reason:
        return parse_reason
    if flow_dir is None:
        return "test-edit: cannot resolve FLOW_DIR for TEST_EDIT answers"

    ancestry_reason = _approval_ancestry_reason(repo, commit, base, branch, step)
    if ancestry_reason:
        return ancestry_reason

    if step == "implement":
        untouched_reason = _approved_paths_untouched_reason(repo, commit, branch, {tl.path for tl in test_lines})
        if untouched_reason:
            return untouched_reason

    message_reason = _commit_message_reason(repo, commit)
    if message_reason:
        return message_reason

    ledger_reason = _check_test_edit_ledger(repo, commit, flow_dir, step, test_lines, receipt, step_ts)
    if ledger_reason:
        return ledger_reason

    approved_by_ref: Dict[str, ApprovedMap] = {}
    for ref in sorted({tl.ref for tl in test_lines}):
        loaded = _load_approved_test_changes(flow_dir, ref, step)
        if loaded.approved is None:
            return loaded.error or f"test-edit: cannot load approvals for {ref}"
        approved_by_ref[ref] = loaded.approved

    pair_reason = _check_approved_pairs(test_lines, approved_by_ref)
    if pair_reason:
        return pair_reason

    paths_by_status: Dict[TestEditStatus, Set[str]] = {"M": set(), "D": set()}
    for tl in test_lines:
        paths_by_status["M" if tl.kind == "edit" else "D"].add(tl.path)
    commit_reason = _test_edit_commit_reason(repo, commit, paths_by_status)
    if commit_reason:
        return commit_reason

    mode_reason = _commit_mode_reason(repo, commit, {tl.path for tl in test_lines})
    if mode_reason:
        return mode_reason

    if step == "implement":
        blob_reason = _check_implement_blobs(repo, commit, test_lines, approved_by_ref)
        if blob_reason:
            return blob_reason
        recap_reason = _check_implement_recap(repo, commit, test_lines)
        if recap_reason:
            return recap_reason

    return None


def _check_ledger_records_implement(flow_dir: Path, refs_to_check: Dict[str, str], receipt: str) -> Optional[str]:
    """Check ledger records for implement step, with per-ref attempt binding.

    Each ref is bound to its own ledger record: kind='answer', step='implement', status != 'superseded',
    sha256 matches current file, and the record's attempt is at most the receipt's ATTEMPT (approval reuse
    across Retry/redraft). When several records name one ref, the highest attempt not after the receipt wins.
    """
    # Parse receipt ATTEMPT
    attempt_match = None
    for line in receipt.split("\n"):
        if line.startswith("ATTEMPT:"):
            attempt_match = line[len("ATTEMPT:"):].strip()
            break
    if not attempt_match or not attempt_match.isdigit():
        return "test-edit: cannot determine receipt ATTEMPT"
    receipt_attempt = int(attempt_match)

    ledger_load = load_ledger(flow_dir)

    if isinstance(ledger_load, LedgerAbsent):
        if refs_to_check:
            refs_list = ", ".join(sorted(refs_to_check.keys()))
            return f"test-edit: no ledger record for {refs_list}"
        return None

    if isinstance(ledger_load, LedgerUnreadable):
        if refs_to_check:
            return f"test-edit: cannot read human ledger: {ledger_load.detail}"
        return None

    if not isinstance(ledger_load, LedgerRecords):
        return None

    # Build a map of ref -> (sha256, attempt) from ledger records
    ledger_map: Dict[str, Tuple[str, int]] = {}
    for record in ledger_load.records:
        if record.kind != "answer" or record.step != "implement" or record.status == "superseded":
            continue
        # Try to parse attempt from the record
        attempt = getattr(record, "attempt", None)
        if attempt is None:
            continue

        text = record.text
        lines_in_text = text.split("\n")

        # Parse answer_ref and sha256 from text
        answer_ref = None
        sha256_val = None
        for text_line in lines_in_text[:2]:
            if text_line.startswith("answer_ref: "):
                answer_ref = text_line[len("answer_ref: "):].strip()
            elif text_line.startswith("sha256: "):
                sha256_val = text_line[len("sha256: "):].strip()

        if answer_ref and sha256_val:
            prior = ledger_map.get(answer_ref)
            if prior is None:
                ledger_map[answer_ref] = (sha256_val, attempt)
            else:
                prior_ok = prior[1] <= receipt_attempt
                new_ok = attempt <= receipt_attempt
                # Prefer the highest attempt not after the receipt; among later-attempt records keep the lowest.
                if (new_ok and (not prior_ok or attempt > prior[1])) or (not new_ok and not prior_ok and attempt < prior[1]):
                    ledger_map[answer_ref] = (sha256_val, attempt)

    # Verify each ref
    for ref in sorted(refs_to_check.keys()):
        if ref not in ledger_map:
            return f"test-edit: no ledger record for {ref}"

        sha256_val, attempt = ledger_map[ref]
        # An approval recorded in an earlier attempt stays valid for a later Retry/redraft that reuses it;
        # the sha256 and blob-id checks still bind it to the exact approved content.
        if attempt > receipt_attempt:
            return f"test-edit: ledger record for {ref} is attempt {attempt}, after receipt attempt {receipt_attempt}"

        # Verify sha256 matches current file
        ref_path = flow_dir / ref
        try:
            ref_bytes = ref_path.read_bytes()
            ref_sha256 = hashlib.sha256(ref_bytes).hexdigest()
        except (OSError, UnicodeDecodeError) as e:
            return f"test-edit: cannot read answer file {ref}: {e}"

        if ref_sha256 != sha256_val:
            return f"test-edit: ledger record does not match {ref} (sha256 mismatch)"

    return None


def _check_implement_blobs(
    repo: str, commit: str, test_lines: List[ReceiptTestEditLine], approved_by_ref: Dict[str, ApprovedMap],
) -> Optional[str]:
    """For implement: each approved item's committed blob must equal the blob id in its approval label.

    An edit (M) is compared with the post-image (commit:<path>), a removal (D) with the pre-image
    (commit^:<path>). A missing approved blob id or an unreadable committed blob fails closed.
    """
    for line in test_lines:
        entry = approved_by_ref[line.ref].get((line.finding_id, line.path))
        approved_blob = entry[1] if entry is not None else None
        if approved_blob is None:
            return f"test-edit: no approved blob id for {line.finding_id} {line.path} ({line.ref})"
        committed_blob = _get_blob_id(repo, commit, line.path, line.kind == "removal")
        if committed_blob is None:
            return f"test-edit: cannot read committed blob for {line.path} in TEST_EDIT_COMMIT {commit}"
        if committed_blob != approved_blob:
            return f"test-edit: {line.path} committed blob {committed_blob} does not match approved {approved_blob}"
    return None


def _check_implement_recap(repo: str, commit: str, test_lines: List[ReceiptTestEditLine]) -> Optional[str]:
    """For implement: verify approval commit message contains recap lines for each path."""
    try:
        result = subprocess.run(
            ["git", "-C", repo, "log", "-1", "--format=%B", commit],
            capture_output=True,
            encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_SECS,
        )
        if result.returncode != 0:
            return f"test-edit: cannot read TEST_EDIT_COMMIT {commit} message"
        message = result.stdout

        for line in test_lines:
            # Look for a line starting with "> <id> <path>: "
            recap_prefix = f"> {line.finding_id} {line.path}: "
            if not any(msg_line.startswith(recap_prefix) for msg_line in message.split("\n")):
                return f"test-edit: approval commit missing recap for {line.finding_id} {line.path}"
    except (subprocess.TimeoutExpired, OSError):
        return f"test-edit: cannot check TEST_EDIT_COMMIT {commit} message"

    return None


def check_fix(
    receipt_file: Path,
    repo: str,
    branch: str,
    base: str,
    review_dir: str,
    home: Path,
    main_worktree: Optional[str] = None,
    check_worktree: Optional[str] = None,
    plan_path: Optional[Path] = None,
) -> Optional[str]:
    """Check fix artifacts (zero-commit carve-out), then the OK receipt's check lines (#338)."""
    artifact_reason = _check_fix_artifacts(repo, branch, base, review_dir, home)
    if artifact_reason:
        return artifact_reason

    receipt = read_file(receipt_file)

    # Check split basis fields (unit sizing grammar and validation, #319)
    decision = parse_receipt_field(receipt, "Decision")
    split_basis_error = validate_split_basis_fields(receipt, decision)
    if split_basis_error:
        return split_basis_error
    zero_unit_error = _check_zero_unit_receipt(receipt, decision, plan_path, step="fix")
    if zero_unit_error:
        return zero_unit_error

    undecided = _undecided_reason(receipt)
    if undecided:
        return undecided
    if parse_receipt_field(receipt, "Decision") == "OK":
        gate_reason = _check_gate_reason(receipt, repo, branch, main_worktree, check_worktree)
        if gate_reason:
            return gate_reason

    # Step 4: Check ledger binding (after artifact checks; D2: use _step_begin_ts helper)
    # D14: Guard the ledger check on Decision == "OK"
    decision = parse_receipt_field(receipt, "Decision")
    flow_dir = resolve_flow_dir(None, receipt_file)
    if decision == "OK" and flow_dir is not None:
        step_ts, ts_err = _step_begin_ts(flow_dir, "fix")
        fmt = ledger_format_of(flow_dir)
        # D2: Fail closed at ledger_format >= 1 or when malformed if we can't resolve begin timestamp
        if fmt is not None and (fmt >= 1 or fmt == -1) and ts_err is not None:
            return f"cannot verify ledger binding: {ts_err}"

        ledger_reason = _check_ledger_in_receipt(receipt, flow_dir, "fix", step_ts)
        if ledger_reason:
            return ledger_reason

    # #497: human-approved existing-test edits and removals must join the approval record (no-op without TEST_EDIT/TEST_REMOVAL lines).
    # Deliberate: a non-OK receipt is never cross-checked, since its TEST_EDIT lines claim nothing the flow accepts.
    if decision == "OK":
        step_ts_fix = _step_begin_ts(flow_dir, "fix")[0]
        test_changes_reason = check_test_changes(receipt, repo, flow_dir, "fix", base or None, branch, step_ts_fix)
        if test_changes_reason:
            return test_changes_reason

    return None


def _check_fix_artifacts(
    repo: str,
    branch: str,
    base: str,
    review_dir: str,
    home: Path,
) -> Optional[str]:
    """Fix artifact check with zero-commit carve-out. Return error reason or None."""
    count = _count_commits(repo, base, branch)

    # If zero commits, check for zero "Doing it" items in action plan
    if count == 0:
        action_plan_path = canonicalize_path(review_dir)
        action_plan_path = action_plan_path / "claude-action-plan.md"
        reviews_root = (home / ".claude" / "reviews").resolve()

        # Check path is under reviews/
        if not _is_under_root(action_plan_path, reviews_root):
            return f"fix artifacts missing (no new commits on {branch} since step began)"

        if not action_plan_path.exists():
            return f"fix artifacts missing (no new commits on {branch} since step began)"

        action_plan = read_file(action_plan_path)
        doing_it_count = _count_doing_it_items(action_plan)

        if doing_it_count >= 1:
            return f"fix artifacts missing (no new commits on {branch} since step began)"

    return None


# Alias kept so existing call sites and tests keep working; the implementation lives in flow_log.
_parse_iso8601 = flow_log.parse_iso8601


def _parse_roster_table(content: str) -> List[str]:
    """Parse markdown roster table and return list of Expert names."""
    rows: List[str] = []
    header_seen = False

    for line in content.split("\n"):
        # Table lines start with |
        if not line.strip().startswith("|"):
            if rows:  # Found table, return it
                return rows
            continue

        # Parse table row
        cells = [c.strip() for c in line.split("|")[1:-1]]
        if not cells:
            continue

        if not header_seen:
            # Check if first cell is "Expert"
            if cells[0].lower() == "expert":
                header_seen = True
            continue

        # Skip the separator row, collect the rest
        if cells[0] and set(cells[0]) <= set("-: "):
            continue
        if header_seen and cells:
            rows.append(cells[0])

    return rows if rows else []


def _load_reviewer_index(index_file: Path) -> Dict[str, str]:
    """Load reviewer index YAML and return {name.lower(): file_stem} mapping.

    Parses simple YAML format with "- name:" and "file:" pairs. On parse errors
    or missing file, returns an empty dict (fallback behavior).
    """
    result: Dict[str, str] = {}
    current_name: Optional[str] = None
    try:
        content = index_file.read_text(encoding="utf-8")
        for line in content.split("\n"):
            # Parse lines like: "- name: Danielle the Designer"
            name_match = re.search(r'^\s*-\s+name:\s*(.+)$', line)
            if name_match:
                current_name = name_match.group(1).strip()
                continue

            # Parse lines like: "file: danielle-designer.yaml"
            file_match = re.search(r'^\s+file:\s*(.+?)\.yaml\s*$', line)
            if file_match and current_name is not None:
                file_stem = file_match.group(1).strip()
                result[current_name.lower()] = file_stem
                current_name = None
    except OSError:
        pass

    return result


def _is_standin(content: str) -> bool:
    """Check if contribution is a stand-in (## Decision / FAILED or Decision: FAILED)."""
    lines = [ln.strip() for ln in content.split("\n")]

    # Check for ## Decision followed by FAILED
    for i, line in enumerate(lines):
        if line == "## Decision":
            # Look for next non-empty line
            for j in range(i + 1, len(lines)):
                if lines[j]:
                    if lines[j] == "FAILED":
                        return True
                    break

    # Check for inline Decision: FAILED
    for line in lines:
        if line == "Decision: FAILED":
            return True

    return False


def _count_doing_it_items(action_plan: str) -> int:
    """Count items in the 'Doing it' section by parsing table rows.

    Parses the "## Doing it: N" section, bounded by the next ## heading.
    Counts data rows in the table (excluding header and separator rows).
    Returns 0 if section not found (fail closed).

    Use with --from verify to check against the real claude-action-plan.md template.
    """
    lines = action_plan.split("\n")
    count = 0
    in_doing_it = False
    table_started = False

    i = 0
    while i < len(lines):
        line = lines[i]

        # Match "## Doing it:" heading (could have :N at the end)
        if re.match(r"^##\s+Doing it:", line):
            in_doing_it = True
            table_started = False
            i += 1
            continue

        # Stop at next ## heading (same or higher level)
        if in_doing_it and re.match(r"^##\s+", line):
            break

        if in_doing_it:
            stripped = line.strip()

            # Check for table start (lines starting with |)
            if stripped.startswith("|") and not table_started:
                table_started = True
                i += 1
                continue

            # In table: count data rows, skip header and separator
            if table_started and stripped.startswith("|"):
                # Skip separator rows: cells with optional colons and dashes
                if not _is_markdown_separator_row(stripped):
                    count += 1
            elif table_started and not stripped.startswith("|"):
                # Table ended
                table_started = False

        i += 1

    # If section never found, fail closed
    if not in_doing_it:
        return 0

    return count


def parse_receipt_field(receipt: str, field_name: str) -> Optional[str]:
    """Parse a single receipt field (e.g., IMPLEMENTER_MODEL, FAILURE_CLASS).

    Searches for field_name in the header block (fields before the first blank line
    or <!-- step-end --> marker). Returns the value of the last matching line, or None
    if not found.
    """
    result = None
    for line in receipt.split("\n"):
        # Stop at blank line or step-end marker
        if not line.strip() or "<!-- step-end -->" in line:
            break
        if line.startswith(f"{field_name}:"):
            result = line.split(":", 1)[1].strip()
    return result


def validate_split_basis_fields(receipt: str, decision: Optional[str]) -> Optional[str]:
    """Validate SPLIT_BASIS, MIN_UNITS, and PRIOR_SPLIT_BASIS header fields.

    Rules:
    - OK receipts must have all three fields with real values (basis not 'none')
    - FAILED receipts written after split was decided must have all three with real basis
    - FAILED receipts written before split was decided have 'none' basis (others as needed)
    - All three fields absent on FAILED receipt is treated as 'none' (legacy receipts)
    - Partly present set (1 or 2 of 3) on FAILED receipt is rejected
    - Basis value must be in SPLIT_BASIS_VALUES
    - 'none' is rejected on OK receipts
    - 'single()' or whitespace-only reason is rejected
    - 'sequential' with UNITS: 1 is rejected
    - 'single' with integer MIN_UNITS > 1 is rejected
    - UNITS < integer MIN_UNITS (only when basis is not 'none' and not 'zero-units')
    - 'zero-units' (a plan whose only work is new tests) is a valid basis and requires UNITS: 0
    - An OK receipt with UNITS: 0 requires SPLIT_BASIS: zero-units

    Returns error reason or None if valid.
    """
    split_basis_val = parse_receipt_field(receipt, SPLIT_BASIS_FIELD)
    min_units_val = parse_receipt_field(receipt, MIN_UNITS_FIELD)
    prior_basis_val = parse_receipt_field(receipt, PRIOR_SPLIT_BASIS_FIELD)

    # Early check: bare 'single' is invalid (must be single(<reason>))
    if split_basis_val == "single":
        return f"invalid {SPLIT_BASIS_FIELD}: single must be in form single(<reason>)"
    if prior_basis_val == "single":
        return f"invalid {PRIOR_SPLIT_BASIS_FIELD}: single must be in form single(<reason>)"

    # Count which fields are present
    fields_present = sum([split_basis_val is not None, min_units_val is not None, prior_basis_val is not None])

    # If OK receipt, must have all three fields with real values
    if decision == "OK":
        if fields_present != 3:
            if fields_present == 0:
                return "OK receipt missing all three split-basis fields"
            missing_field_names: List[str] = []
            if split_basis_val is None:
                missing_field_names.append(SPLIT_BASIS_FIELD)
            if min_units_val is None:
                missing_field_names.append(MIN_UNITS_FIELD)
            if prior_basis_val is None:
                missing_field_names.append(PRIOR_SPLIT_BASIS_FIELD)
            return f"OK receipt missing split-basis field(s): {', '.join(missing_field_names)}"
        # Reject 'none' on OK receipt
        if split_basis_val == "none":
            return f"OK receipt has {SPLIT_BASIS_FIELD}: none (must be parallel, sequential, single, or zero-units)"
        # Basis must be valid (single(<reason>) is checked in detail below)
        if split_basis_val not in SPLIT_BASIS_VALUES and not (split_basis_val or "").startswith("single("):
            return f"invalid {SPLIT_BASIS_FIELD}: {split_basis_val!r}"

    # If FAILED receipt, check field presence rules
    elif decision == "FAILED":
        # All three absent is legacy OK (treated as 'none')
        if fields_present == 0:
            return None
        # Partly present set (1 or 2 of 3) is rejected
        if 1 <= fields_present <= 2:
            return f"FAILED receipt has {fields_present} of 3 split-basis fields (must have all 3 or none)"

        # All three present: validate their values
        # Basis value must be valid (single(<reason>) is checked in detail below)
        if split_basis_val not in SPLIT_BASIS_VALUES and not (split_basis_val or "").startswith("single("):
            return f"invalid {SPLIT_BASIS_FIELD}: {split_basis_val!r}"

    # Validate split_basis_val if present (both OK and FAILED cases with values)
    if split_basis_val and split_basis_val != "none":
        # Check for 'single' with reason in parentheses
        if split_basis_val.startswith("single("):
            if not split_basis_val.endswith(")"):
                return f"malformed {SPLIT_BASIS_FIELD}: {split_basis_val!r} (missing closing paren)"
            reason = split_basis_val[7:-1]  # Extract text between 'single(' and ')'
            if not reason or not reason.strip():
                return f"empty reason in {SPLIT_BASIS_FIELD}: single() requires non-empty reason"
        elif split_basis_val not in SPLIT_BASIS_VALUES:
            return f"invalid {SPLIT_BASIS_FIELD}: {split_basis_val!r}"

    # Validate MIN_UNITS value if present
    if min_units_val:
        if min_units_val != "unknown":
            try:
                min_units = int(min_units_val)
                if min_units < MIN_UNITS_LOWER_BOUND:
                    return f"{MIN_UNITS_FIELD} must be >= {MIN_UNITS_LOWER_BOUND} or 'unknown', got {min_units_val!r}"
            except ValueError:
                return f"invalid {MIN_UNITS_FIELD}: {min_units_val!r} (must be integer or 'unknown')"

    # Validate PRIOR_SPLIT_BASIS value if present
    if prior_basis_val:
        # Must be a valid basis value or 'none', or 'single(reason)' form
        if prior_basis_val == "none":
            pass
        elif prior_basis_val.startswith("single("):
            if not prior_basis_val.endswith(")"):
                return f"malformed {PRIOR_SPLIT_BASIS_FIELD}: {prior_basis_val!r} (missing closing paren)"
            reason = prior_basis_val[7:-1]
            if not reason or not reason.strip():
                return f"empty reason in {PRIOR_SPLIT_BASIS_FIELD}: single() requires non-empty reason"
        elif prior_basis_val not in SPLIT_BASIS_VALUES:
            return f"invalid {PRIOR_SPLIT_BASIS_FIELD}: {prior_basis_val!r}"

    # Cross-field validations (only when basis is not 'none')
    if split_basis_val and split_basis_val != "none":
        # UNITS field must be a valid integer
        units_val = parse_receipt_field(receipt, "UNITS")
        units_int = None
        if units_val:
            try:
                units_int = int(units_val)
            except ValueError:
                return f"invalid UNITS: {units_val!r} (must be integer)"

        # 'sequential' with UNITS: 1 is rejected (sequential run is multi-unit)
        if split_basis_val == "sequential":
            if units_int is not None and units_int == 1:
                return "sequential split basis cannot have UNITS: 1 (sequential implies multi-unit)"

        # 'zero-units' requires UNITS: 0 (no Round 1 units); UNITS: 0 on an OK receipt requires it
        if split_basis_val == ZERO_UNITS_BASIS:
            if units_int != 0:
                return f"{SPLIT_BASIS_FIELD} {ZERO_UNITS_BASIS} requires UNITS: 0"
        elif decision == "OK" and units_int == 0:
            return f"UNITS: 0 on an OK receipt requires {SPLIT_BASIS_FIELD}: {ZERO_UNITS_BASIS}"

        # 'single' with integer MIN_UNITS > 1 is rejected
        if split_basis_val.startswith("single"):
            if min_units_val and min_units_val != "unknown":
                try:
                    min_units = int(min_units_val)
                    if min_units > 1:
                        return f"single split basis cannot have {MIN_UNITS_FIELD}: {min_units} (single implies <= 1 unit)"
                except ValueError:
                    pass

        # UNITS < MIN_UNITS (only when basis is not 'none'; skipped for 'zero-units')
        if split_basis_val != ZERO_UNITS_BASIS and units_int is not None and min_units_val and min_units_val != "unknown":
            try:
                min_units = int(min_units_val)
                if units_int < min_units:
                    return f"UNITS ({units_int}) cannot be less than {MIN_UNITS_FIELD} ({min_units})"
            except ValueError:
                pass

    return None


def parse_discarded_files_block(receipt: str) -> List[str]:
    """Parse DISCARDED_ADDED_FILES block from receipt.

    Returns a list of file paths from indented lines under the block.
    """
    files: List[str] = []
    in_block = False
    for line in receipt.split("\n"):
        if line.startswith("DISCARDED_ADDED_FILES:"):
            in_block = True
            continue
        if in_block:
            # Check if line is indented (part of the block)
            if line and line[0] == " ":
                # Strip leading whitespace and extract the path
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and not stripped.startswith("<!--"):
                    # Handle both "- path" and plain "path" formats
                    if stripped.startswith("- "):
                        files.append(stripped[2:])
                    else:
                        files.append(stripped)
            elif line and line[0] != " ":
                # End of block (non-indented line)
                break
    return files


def check_discarded_files(repo: str, branch: str, discarded_files: List[str]) -> Optional[str]:
    """Check that discarded files are absent from the branch via git ls-tree.

    Requires repo and branch to be non-empty. Rejects absolute paths and .. components.
    Returns error reason if any files are present or if validation fails, None if all are absent.
    """
    if not discarded_files:
        return None

    # Validate that repo and branch are provided
    if not repo or not branch:
        return "discarded files check requires --repo and --branch"

    # Validate each file path
    for file_path in discarded_files:
        # Reject absolute paths
        if file_path.startswith("/"):
            return f"discarded files check: absolute path not allowed ({file_path})"
        # Reject .. components
        if ".." in file_path:
            return f"discarded files check: .. component not allowed ({file_path})"

    present_files = []
    for file_path in discarded_files:
        try:
            result = subprocess.run(
                ["git", "-C", repo, "ls-tree", "-r", branch, "--", file_path],
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_SECS,
            )
            # If exit code is 0 and there's output, the file exists
            if result.returncode == 0 and result.stdout.strip():
                present_files.append(file_path)
            # On non-zero exit or other git errors, fail closed
            elif result.returncode != 0 and result.returncode != 128:
                # 128 typically means "not found", which is OK
                return f"git operation failed checking {file_path}: {result.stderr.strip()}"
        except subprocess.TimeoutExpired:
            return f"git operation timed out checking {file_path}"
        except Exception as e:
            # Fail closed: any other error is treated as a check failure
            return f"git operation error checking {file_path}: {e}"

    if present_files:
        return f"discarded files still present ({', '.join(present_files)})"
    return None


def iter_outstanding_lines(receipt: str) -> tuple:
    """Iterate OUTSTANDING: lines from receipt until the step-end marker.

    Blank lines before the first OUTSTANDING: line are skipped; once the block starts,
    a blank line ends it as an error (see Raises).

    Returns (valid_items, has_none, has_items) where:
    - valid_items: list of OutstandingItem objects
    - has_none: True if any line was "OUTSTANDING: none"
    - has_items: True if any item was parsed (non-none lines matching format)

    Raises ValueError if "none" is mixed with other items (in same receipt block) or if
    blank lines appear within the OUTSTANDING block.
    """
    valid_items: List[OutstandingItem] = []
    has_none = False
    has_items = False
    in_outstanding_block = False

    for line in receipt.split("\n"):
        # Check for step-end marker - stops the block
        if "<!-- step-end -->" in line:
            break

        # If we've started an OUTSTANDING block and hit a blank line, that's an error
        if in_outstanding_block and not line.strip():
            raise ValueError("blank line in OUTSTANDING block")

        # Blank lines before the block are skipped, not terminal: a receipt with a blank
        # line above OUTSTANDING: is still a valid receipt (#322 side finding)
        if not line.strip() and not in_outstanding_block:
            continue

        if line.startswith("OUTSTANDING:"):
            in_outstanding_block = True
            # Parse: OUTSTANDING: <unit id> (<reason>) [provenance] or OUTSTANDING: none
            rest = line[len("OUTSTANDING:"):].strip()
            if rest == "none":
                has_none = True
            else:
                # Validate format with regex
                match = OUTSTANDING_ITEM_RE.match(rest)
                if not match:
                    raise ValueError(f"malformed OUTSTANDING line: {line[:100]}")
                unit_id = match.group(1)
                reason = match.group(2)
                provenance = match.group(3)
                # Validate provenance is one of the allowed values
                if provenance not in ["self-report", "both", "verifier"]:
                    raise ValueError(f"invalid provenance {provenance!r} in OUTSTANDING line: {line[:100]}")
                valid_items.append(OutstandingItem(unit_id, reason, cast(Provenance, provenance)))
                has_items = True

    # Reject mixing "none" with items
    if has_none and has_items:
        raise ValueError("OUTSTANDING block mixes 'none' with items")

    return (valid_items, has_none, has_items)


def _enumerate_step_headings(plan_text: str) -> List[str]:
    """Enumerate ### Step N headings from plan text.

    Returns list of unit ids like ['Step 1', 'Step 2', ...] in order.
    """
    units: List[str] = []
    for line in plan_text.split("\n"):
        match = re.match(r"^###\s+Step\s+(\d+)\b", line)
        if match:
            units.append(f"Step {match.group(1)}")
    return units


class DoingItRow(NamedTuple):
    """One data row of the `## Doing it:` table in a claude-action-plan.md.

    unit_id is `D<n>`, numbered in table row order across the Doing-it section. file_cell is the text of
    the File column, located by header text, or None when the table has no File header.
    """
    unit_id: str
    file_cell: Optional[str]


def _split_table_cells(line: str) -> List[str]:
    """Split one markdown table line into stripped cell texts. An escaped `\\|` stays inside its cell."""
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|") and not body.endswith("\\|"):
        body = body[:-1]
    cells: List[str] = []
    current: List[str] = []
    i = 0
    while i < len(body):
        if body[i] == "\\" and i + 1 < len(body) and body[i + 1] == "|":
            current.append("|")
            i += 2
            continue
        if body[i] == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(body[i])
        i += 1
    cells.append("".join(current).strip())
    return cells


def _file_column_index(header_cells: List[str]) -> Optional[int]:
    """Index of the column whose header text is `File` (case-insensitive), or None."""
    for index, cell in enumerate(header_cells):
        if cell.lower() == "file":
            return index
    return None


def _fenced_line_flags(lines: List[str]) -> Tuple[List[bool], bool]:
    """Mark the lines that belong to a fenced code block (marker lines included).

    A fence opens with 3+ backticks or tildes and closes only with the same character, at least as long
    as the opening run, with no info string. A backtick run followed by another backtick on the same line
    is inline code, not an opening fence. Returns (flags, closed); closed is False when a fence is still
    open at the end of the text (every line after its opener is then flagged).
    """
    flags: List[bool] = []
    fence = ""
    indent = 0
    for line in lines:
        match = re.match(r"^([ \t]*)(`{3,}|~{3,})(.*)$", line.rstrip("\r"))
        if not fence:
            opens = match is not None and not (match.group(2)[0] == "`" and "`" in match.group(3))
            if match is not None and opens:
                indent, fence = len(match.group(1)), match.group(2)
            flags.append(opens)
            continue
        flags.append(True)
        if (match is not None and match.group(2)[0] == fence[0] and len(match.group(2)) >= len(fence)
                and not match.group(3).strip() and len(match.group(1)) <= indent + 3):
            fence = ""
    return flags, not fence


def _doing_it_section(lines: List[str], fenced: List[bool]) -> Optional[Tuple[int, int]]:
    """(start, end) line range of the Doing-it section, or None when no unfenced heading exists.

    It starts at the first `## Doing it:` heading outside fences and ends at the next unfenced `## `
    heading that is not itself a Doing-it heading.
    """
    start: Optional[int] = None
    for index, line in enumerate(lines):
        if fenced[index]:
            continue
        if re.match(r"^##\s+Doing it:", line):
            if start is None:
                start = index
        elif start is not None and re.match(r"^##\s+", line):
            return (start, index)
    return None if start is None else (start, len(lines))


def _doing_it_declares_zero(action_plan_text: str) -> bool:
    """True when the first `## Doing it:` heading outside fenced code blocks declares `0` items.

    Finds the heading with _doing_it_section, as _parse_doing_it_rows does. A later round's heading, or
    one inside a fenced example, cannot satisfy it.
    """
    lines = action_plan_text.split("\n")
    section = _doing_it_section(lines, _fenced_line_flags(lines)[0])
    return section is not None and re.match(r"^##\s+Doing it:\s*0\b", lines[section[0]]) is not None


def _doing_it_table_rows(lines: List[str]) -> List[DoingItRow]:
    """Data rows of the table(s) under `## Doing it:` in `lines`, ignoring fences (see _parse_doing_it_rows)."""
    rows: List[DoingItRow] = []
    in_doing_it = False
    table_started = False
    file_index: Optional[int] = None
    doing_it_count = 0

    for line in lines:
        if re.match(r"^##\s+Doing it:", line):
            in_doing_it = True
            table_started = False
            file_index = None
            continue

        if in_doing_it and re.match(r"^##\s+", line):
            break

        if not in_doing_it:
            continue

        stripped = line.strip()
        if stripped.startswith("|") and not table_started:
            table_started = True
            file_index = _file_column_index(_split_table_cells(stripped))
            continue

        if table_started and stripped.startswith("|"):
            if _is_markdown_separator_row(stripped):
                continue
            doing_it_count += 1
            file_cell: Optional[str] = None
            if file_index is not None:
                cells = _split_table_cells(stripped)
                file_cell = cells[file_index] if file_index < len(cells) else ""
            rows.append(DoingItRow(f"D{doing_it_count}", file_cell))
        elif table_started:
            table_started = False

    return rows


def _parse_doing_it_rows(action_plan_text: str, strict: bool = False) -> List[DoingItRow]:
    """Parse the data rows of the `## Doing it:` table in an action plan, in table order.

    A table starts at the first `|` line after the Doing-it heading and ends at the next line that is not
    a `|` line, or at the next `## ` heading. Its first `|` line is the header, separator rows are skipped,
    and every other `|` line is a data row numbered D1, D2, ... The File column is found by header text.
    Returns [] when the section has no table.

    The section is the one _doing_it_section finds, so fenced examples outside it are ignored, and so
    are fenced lines inside it unless the section has no other rows and does not declare `0` (a table
    wrapped in a fence). A text with an unclosed fence is read with fences ignored. When the section
    yields nothing and does not declare `0`, strict=True returns [], while the default reads the whole
    text with fences ignored, so a caller with no zero-unit check never loses rows that way.
    """
    lines = action_plan_text.split("\n")
    fenced, closed = _fenced_line_flags(lines)
    if not closed:
        return _doing_it_table_rows(lines)
    section = _doing_it_section(lines, fenced)
    if section is not None:
        start, end = section
        # Blank (not drop) fenced lines, so a fence still ends a table
        rows = _doing_it_table_rows(["" if fenced[i] else lines[i] for i in range(start, end)])
        if rows or _doing_it_declares_zero(action_plan_text):
            return rows
        rows = _doing_it_table_rows(
            ["" if re.match(r"^\s*(```|~~~)", line) else line for line in lines[start:end]])
        if rows:
            return rows
    return [] if strict else _doing_it_table_rows(lines)


def _enumerate_doing_it_items(action_plan_text: str) -> List[str]:
    """Enumerate D<n> directives from 'Doing it' section of action plan.

    Returns list of unit ids like ['D1', 'D2', ...] in order. Built on _parse_doing_it_rows.
    """
    return [row.unit_id for row in _parse_doing_it_rows(action_plan_text)]


def _resolve_file_token(token: str, changed_files: Set[str]) -> Tuple[Literal["resolved", "ambiguous", "none"], Optional[str], List[str]]:
    """Resolve a file token to a canonical changed path.

    Returns (status, resolved_path, candidates):
    - status: "resolved" (one match), "ambiguous" (multiple matches), or "none" (no match)
    - resolved_path: the canonical path when status is "resolved", else None
    - candidates: all matching paths (for diagnostics)

    A token containing `/` resolves by exact match first. Otherwise (and for every bare token), the
    candidates are the changed paths p with p == token or p.endswith("/" + token) (whole components
    only, so deps.py never matches xdeps.py). A bare token is never resolved by exact-match
    precedence: deps.py with changed {deps.py, scripts/workflow/deps.py} is ambiguous, not the root file.
    Tokens with `*`, `?`, `[`, containing `..`, starting with `/`, or ending with `/` never resolve.
    """
    # Never resolve glob or suspicious tokens
    if "*" in token or "?" in token or "[" in token or ".." in token or token.startswith("/") or token.endswith("/"):
        return ("none", None, [])

    candidates: List[str] = []

    if "/" in token:
        # Exact match first (path-qualified tokens only)
        if token in changed_files:
            return ("resolved", token, [token])
        for path in changed_files:
            if path.endswith("/" + token):
                candidates.append(path)
    else:
        # Bare token: every changed path whose final component is the token is a candidate
        for path in changed_files:
            if path == token or path.endswith("/" + token):
                candidates.append(path)

    if len(candidates) == 1:
        return ("resolved", candidates[0], candidates)
    elif len(candidates) > 1:
        return ("ambiguous", None, candidates)
    else:
        return ("none", None, [])


LINE_NUMBER_RE = re.compile(r"[0-9]{1,9}")


def _parse_line_range(range_part: str) -> Optional[Tuple[int, int]]:
    """Parse a `N` or `N-M` line range (ASCII digits, at most 9 per number).

    Returns (start, end), or None when the text is not a range. Line 0, inverted ranges (start > end)
    and anything that is not two ASCII digit strings count as no range; nothing here raises.
    """
    if "-" in range_part:
        start_text, _, end_text = range_part.partition("-")
    else:
        start_text = end_text = range_part
    if not (LINE_NUMBER_RE.fullmatch(start_text) and LINE_NUMBER_RE.fullmatch(end_text)):
        return None
    start, end = int(start_text), int(end_text)
    if start < 1 or end < start:
        return None
    return (start, end)


def _doing_it_path_tokens(file_cell: str, changed_files: Set[str]) -> List[StructuredFileToken]:
    """Path tokens of one Doing-it File cell with parsed line ranges and resolution status.

    The cell is split on `;` and `,`. Each token:
    - Drops backticks and `~`
    - Extracts the line range from `:N` or `:N-M` suffix (anything else means no range)
    - Strips surrounding whitespace
    - Is resolved via _resolve_file_token() (exact match, then whole-component suffix match)
    - If the token has `/` and doesn't match: keeps it as a raw candidate for uncovered detection
    - If it has no `/` and doesn't match: is dropped (as today)
    - Returns a StructuredFileToken with resolved path, line range, and ambiguity flag

    Leading `./` is stripped (repeatedly, but not `../`). No filesystem access. Duplicates (same token and
    line range) are dropped.
    """
    seen: Set[Tuple[str, Optional[Tuple[int, int]]]] = set()
    tokens: List[StructuredFileToken] = []

    for raw in re.split(r"[;,]", file_cell):
        raw_token = raw.replace("`", "").strip()
        raw_token = raw_token.replace("~", "").strip()

        # Extract line range from :N or :N-M suffix
        line_range: Optional[Tuple[int, int]] = None
        if ":" in raw_token:
            token_part, range_part = raw_token.split(":", 1)
            token_part = token_part.strip()
            line_range = _parse_line_range(range_part.strip())
        else:
            token_part = raw_token

        token = token_part.strip()

        # Strip leading ./ (repeatedly, but not ../)
        while token.startswith("./"):
            token = token[2:]

        # Skip empty tokens; a duplicate is the same (token, line range) pair, so one path can carry two ranges
        if not token or (token, line_range) in seen:
            continue
        seen.add((token, line_range))

        status, resolved_path, candidates = _resolve_file_token(token, changed_files)

        if status == "resolved":
            tokens.append(StructuredFileToken(token, "resolved", resolved_path, (), line_range))
        elif status == "ambiguous":
            tokens.append(StructuredFileToken(token, "ambiguous", None, tuple(sorted(candidates)), line_range))
        elif "/" in token:
            # No match: keep the raw token if it has `/` (for uncovered detection)
            tokens.append(StructuredFileToken(token, "raw", None, (), line_range))
        # else: drop bare token with zero matches

    return tokens


def _classify_doing_it_rows(
    rows: List[DoingItRow], changed_files: Set[str], tip_line_counts: Optional[Dict[str, int]] = None
) -> Dict[str, CoverageClassification]:
    """Classify Doing-it rows for fix-mode coverage: unit id -> CoverageClassification.

    Structured tokens are resolved via _resolve_file_token(), then keyed on their resolved path
    (or raw candidate if it has `/` and no match). Per row:
    - no File header: unknown, "no extractable evidence (File header missing)";
    - empty cell or fragments only: unknown, "no extractable evidence (no files in table row)";
    - ambiguous token: unknown, "ambiguous basename: multiple changed files match";
    - range past end of file (when tip_line_counts provided, tip being the file the range cites):
      unknown, "range ... past end of <path>";
    - no surviving path is in the diff: uncovered;
    - at least one sole-owner in-diff resolved path, with valid range: covered;
    - otherwise: unknown (shared file, no range, etc.).

    Owners are keyed on the resolved path, so deps.py and scripts/workflow/deps.py count as one file.
    """
    tokens_by_unit: Dict[str, List[StructuredFileToken]] = {}
    no_file_header: Set[str] = set()
    owners: Dict[Optional[str], Set[str]] = {}  # resolved path (or None for ambiguous) -> set of unit ids

    for row in rows:
        if row.file_cell is None:
            structured_tokens: List[StructuredFileToken] = []
            no_file_header.add(row.unit_id)
        else:
            structured_tokens = _doing_it_path_tokens(row.file_cell, changed_files)
        tokens_by_unit[row.unit_id] = structured_tokens
        for st in structured_tokens:
            # Key on resolved path (or None for ambiguous)
            # Key on resolved path (None for ambiguous and raw tokens)
            owners.setdefault(st.resolved_path, set()).add(row.unit_id)

    results: Dict[str, CoverageClassification] = {}
    for row in rows:
        structured_tokens = tokens_by_unit[row.unit_id]

        if not structured_tokens:
            if row.unit_id in no_file_header:
                evidence = "no extractable evidence (File header missing)"
            else:
                evidence = "no extractable evidence (no files in table row)"
            results[row.unit_id] = CoverageClassification("unknown", evidence)
            continue

        # Check for ambiguous tokens
        if any(st.status == "ambiguous" for st in structured_tokens):
            amb = [st for st in structured_tokens if st.status == "ambiguous"]
            detail = "; ".join(f"{st.token} -> {', '.join(sorted(st.candidates))}" for st in amb)
            evidence = f"ambiguous basename: multiple changed files match ({detail})"
            results[row.unit_id] = CoverageClassification("unknown", evidence)
            continue

        # Check for ranges past end of file (only if tip_line_counts is meaningful)
        range_past_end = False
        if tip_line_counts and any(c > 0 for c in tip_line_counts.values()):
            for st in structured_tokens:
                if st.resolved_path and st.line_range:
                    start, end = st.line_range
                    if st.resolved_path in tip_line_counts:
                        line_count = tip_line_counts[st.resolved_path]
                        if line_count > 0 and end > line_count:
                            evidence = f"range {start}-{end} past end of {st.resolved_path} ({line_count} lines at tip)"
                            results[row.unit_id] = CoverageClassification("unknown", evidence)
                            range_past_end = True
                            break

        if range_past_end:
            continue

        # Separate in-diff and not-in-diff tokens by their resolved path
        in_diff_paths: Set[Optional[str]] = set()
        for st in structured_tokens:
            if st.resolved_path and st.resolved_path in changed_files:
                in_diff_paths.add(st.resolved_path)

        if not in_diff_paths:
            # No in-diff paths
            path_strs = [st.resolved_path or st.token for st in structured_tokens if st.status != "ambiguous"]
            evidence = f"not in diff: {', '.join(path_strs)}"
            results[row.unit_id] = CoverageClassification("uncovered", evidence)
        elif any(len(owners[path]) == 1 for path in in_diff_paths if path is not None):
            # At least one sole-owner in-diff path
            sole_owner_paths = [p for p in in_diff_paths if p is not None and len(owners[p]) == 1]
            evidence = f"files in diff: {', '.join(sole_owner_paths)}"
            results[row.unit_id] = CoverageClassification("covered", evidence)
        else:
            # All in-diff paths are shared
            others: Set[str] = set()
            for path in in_diff_paths:
                if path is not None:
                    others |= owners[path]
            others.discard(row.unit_id)
            shared = ", ".join(sorted(others, key=lambda unit: int(unit[1:])))
            evidence = f"file shared with {shared}"
            results[row.unit_id] = CoverageClassification("unknown", evidence)

    return results


def _get_file_names_from_plan_section(plan_text: str, unit_id: str) -> List[str]:
    """Extract file names mentioned in a plan unit's section.

    Looks for backtick-quoted tokens that look like file paths in the section
    from unit_id heading to the next ### heading.
    Returns list of file paths found. Used by implement mode only; fix mode reads
    the File cells of the Doing-it table via _parse_doing_it_rows.

    Note: 'covered' is a file-touch heuristic. Files are extracted as-is but normalized:
    - Leading ./ is stripped
    - Trailing :digit+ (line references) are stripped
    - Comparison against the diff is an exact string match (no suffix or basename matching)
    """
    # Find the section from the unit heading to the next ###
    lines = plan_text.split("\n")
    start_idx = None
    end_idx = len(lines)

    for i, line in enumerate(lines):
        # Use anchored match with word boundary to avoid substring matches
        if re.match(r"^#+.*\b(?!\d)" + re.escape(unit_id) + r"\b", line):
            start_idx = i
        elif start_idx is not None and line.strip().startswith("###"):
            end_idx = i
            break

    if start_idx is None:
        return []

    section_text = "\n".join(lines[start_idx:end_idx])

    # Find all backtick-quoted tokens that look like paths
    # Match `path/to/file` patterns
    files: List[str] = []
    for match in re.finditer(r"`([^`]+(?:/[^`]+)*)`", section_text):
        path = match.group(1)
        # Normalize: strip ./ prefix and :\d+ suffix
        path = re.sub(r"^\.\/", "", path)
        path = re.sub(r":\d+$", "", path)
        # Only include if it looks like a repo path (contains / or has extension)
        if "/" in path or path.endswith((".py", ".js", ".ts", ".rs", ".md", ".yaml", ".json")):
            files.append(path)

    return files


def _git_diff_names(repo: str, base: str, branch: str) -> Optional[Set[str]]:
    """Get set of file names changed from base to branch.

    Returns set of file paths from git diff --name-only.
    Returns None on git failure (timeout, command error, etc.) to signal 'unknown' state.
    """
    try:
        # Validate base and branch do not start with '-' (F13)
        if base.startswith("-") or branch.startswith("-"):
            return None

        result = subprocess.run(
            ["git", "-C", repo, "diff", "--name-only", "--end-of-options", f"{base}..{branch}"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECS,
        )
        if result.returncode != 0:
            return None
        return set(result.stdout.strip().split("\n")) if result.stdout.strip() else set()
    except (subprocess.TimeoutExpired, OSError):
        return None


_STEP_TERMINAL_EVENTS = frozenset({"ok", "failed", "taken-over", "hand-finished", "accepted", "skipped"})


def _newest_step_status(log_text: str, step: str) -> Optional[str]:
    """Newest terminal lifecycle event for `step` in log.md, or None.

    Only ok|failed|taken-over|hand-finished|accepted|skipped count; begin/retry and mid-step events such
    as `gate`/`paused` are skipped, so a trailing `gate` line never hides a step's items. `hand-finished`
    and `accepted` are reported as `taken-over` (the same family: a human judged the step done, so its
    uncovered units still reach the outstanding set).
    """
    for line in reversed(log_text.split("\n")):
        parts = line.split()
        if len(parts) >= 3 and parts[1] == step and parts[2] in _STEP_TERMINAL_EVENTS:
            return "taken-over" if parts[2] in ("hand-finished", "accepted") else parts[2]
    return None


def _has_assess_log_line(log_text: str) -> bool:
    """True when log.md carries any `assess` stage line (`assess begin`, `assessed ...`, etc.)."""
    for line in log_text.split("\n"):
        parts = line.split()
        if len(parts) >= 2 and parts[1] in ("assess", "assessed"):
            return True
    return False


def _newest_assess_event(log_text: str) -> Optional[str]:
    """Newest `assess` lifecycle event (begin|ok|failed|taken-over|skipped|paused), or None."""
    for line in reversed(log_text.split("\n")):
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "assess":
            return parts[2]
    return None


def _read_state(flow_dir: Path) -> Dict:
    """state.json as a dict; {} when absent or unreadable (only used for the legacy-marker rule)."""
    state_file = flow_dir / "state.json"
    if not state_file.exists():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# A coverage file is `UNITS: <n>` then `<id> | <status> | <evidence>` rows (coverage_mode's output),
# optionally with `unknown-declared: <unit>` lines. `STUB:` marks a superseded attempt; a reasoned
# `STUB: coverage unavailable: <reason>` line (written when a hand-finished coverage run cannot build a table)
# carries its reason into the outstanding set.
_COVERAGE_STATUSES = frozenset({"covered", "declared", "uncovered", "unknown"})


def _parse_coverage_file(text: str) -> Tuple[Optional[str], List[Tuple[str, str, str]], Optional[str]]:
    """Parse a persisted coverage file.

    Returns (kind, rows, error): kind is "stub" or "table"; rows is [(unit, status, evidence)].
    error is set (kind None) when the text is neither a valid table nor a STUB line.
    """
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if not lines:
        return (None, [], "empty coverage file")
    if lines[0].startswith("STUB:"):
        return ("stub", [], None)
    if not re.match(r"^UNITS:\s*\d+", lines[0]):
        return (None, [], f"not a coverage table (first line {lines[0][:60]!r})")
    rows: List[Tuple[str, str, str]] = []
    for ln in lines[1:]:
        if ln.startswith("unknown-declared:"):
            continue
        parts = ln.split(" | ", 2)
        if len(parts) < 2 or parts[1].strip() not in _COVERAGE_STATUSES:
            return (None, [], f"unparseable coverage row {ln[:60]!r}")
        rows.append((parts[0].strip(), parts[1].strip(), parts[2].strip() if len(parts) > 2 else ""))
    return ("table", rows, None)


def derive_outstanding_set(flow_dir: Path) -> Tuple[List[OutstandingSetItem], Optional[str]]:
    """Derive the outstanding set from flow_dir's step files and coverage tables.

    Returns (items, error_reason) where items is a list of OutstandingSetItem objects.
    Each id is <source-step>:<unit-id> (e.g., 'implement:Step 3', 'fix:D2', 'implement:coverage-unavailable').
    Provenance is one of {self-report, both, verifier}; coverage one of {declared, uncovered, unknown}.

    Each step's contribution is decided from log.md (never from file absence alone):
    - newest terminal event `skipped` (or no terminal event, or `failed`): contributes nothing;
    - `ok`: the receipt and a valid coverage table (or STUB) are required, else a hard error; a STUB or a
      missing coverage file yields one synthetic `<step>:coverage-unavailable` item (coverage unknown);
    - `taken-over`/`hand-finished`: best effort from whatever receipt and coverage exist, and
      `<step>:coverage-unavailable` when no valid coverage table can be read. A hand-finished step's
      coverage is computed by the flow first (`--coverage --hand-finished`); coverage-unavailable carries
      the verifier's reason when the reasoned `STUB: coverage unavailable: <reason>` form is present.
    On hard error, returns ([], error_reason) with exit-2 semantics.
    """
    log_file = flow_dir / "log.md"
    if not log_file.exists():
        return ([], f"outstanding set: log.md not found in {flow_dir}")
    try:
        log_text = log_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return ([], f"outstanding set: cannot read log.md: {e}")

    items: List[OutstandingSetItem] = []
    for step_name, step_num in (("implement", "03"), ("fix", "05")):
        status = _newest_step_status(log_text, step_name)
        if status not in ("ok", "taken-over"):
            continue
        receipt_file = flow_dir / "steps" / f"{step_num}-{step_name}.md"
        coverage_file = flow_dir / "steps" / f"{step_num}-{step_name}.coverage.txt"
        strict = status == "ok"

        declared: List[OutstandingItem] = []
        if receipt_file.exists():
            try:
                declared, _, _ = iter_outstanding_lines(receipt_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as e:
                if strict:
                    return ([], f"outstanding set: unparseable steps/{receipt_file.name}: {e}")
                declared = []
        elif strict:
            return ([], f"outstanding set: missing steps/{receipt_file.name} for ok step")

        kind: Optional[str] = None
        rows: List[Tuple[str, str, str]] = []
        coverage_problem = ""
        if coverage_file.exists():
            coverage_text = ""
            try:
                coverage_text = coverage_file.read_text(encoding="utf-8")
                kind, rows, parse_err = _parse_coverage_file(coverage_text)
            except (OSError, UnicodeDecodeError) as e:
                kind, parse_err = None, str(e)
            if kind is None and strict:
                return ([], f"outstanding set: steps/{coverage_file.name} is neither a coverage table nor a STUB: {parse_err}")
            if kind == "stub":
                coverage_problem = "STUB coverage file"
                first_line = next(
                    (ln.strip() for ln in coverage_text.split("\n") if ln.strip()),
                    "",
                )
                prefix = "STUB: coverage unavailable:"
                if first_line.startswith(prefix):
                    coverage_problem = first_line[len(prefix):].strip() or "STUB coverage file"
            elif kind is None:
                coverage_problem = f"unreadable coverage file ({parse_err})"
        else:
            coverage_problem = "no coverage file"

        row_status = {unit: st for unit, st, _ in rows}
        seen = set()
        for it in declared:
            item_id = f"{step_name}:{it.unit_id}"
            if item_id in seen:
                continue
            seen.add(item_id)
            # Coverage comes from the table row when present (unknown stays sticky, D2).
            cov = row_status.get(it.unit_id)
            coverage = cov if cov in ("declared", "uncovered", "unknown") else "declared"
            items.append(OutstandingSetItem(item_id, it.provenance, coverage, it.reason))
        for unit, st, evidence in rows:
            item_id = f"{step_name}:{unit}"
            if st in ("declared", "uncovered", "unknown") and item_id not in seen:
                seen.add(item_id)
                items.append(OutstandingSetItem(item_id, "verifier", st, evidence))
        if coverage_problem:
            items.append(OutstandingSetItem(f"{step_name}:coverage-unavailable", "verifier", "unknown", coverage_problem))

    # Step 5a: Add parked items from ledger (when ledger_format >= 1)
    fmt = ledger_format_of(flow_dir)
    if fmt is not None and (fmt >= 1 or fmt == -1):
        ledger_load = load_ledger(flow_dir)
        if isinstance(ledger_load, LedgerUnreadable):
            # Fail closed when ledger_format >= 1 and ledger is unreadable
            if fmt >= 1 or fmt == -1:
                return ([], f"outstanding set: human ledger unreadable: {ledger_load.detail}")
        if isinstance(ledger_load, LedgerRecords):
            for record in ledger_load.records:
                # Parked = a `parked` kind record still pending, or any direction/question a step deferred
                # (`flow-ledger.py mark --status parked`, written by the Redo/Take over/Abort paths). Records
                # already addressed or superseded are closed and are not re-asked.
                is_parked = (record.kind == "parked" and record.status == "pending") or (
                    record.kind in ("direction", "question") and record.status == "parked"
                )
                if is_parked:
                    item_id = f"ledger:parked-{record.seq}"
                    # Flattened text (newlines become spaces)
                    flattened_text = record.text.replace("\n", " ")
                    items.append(OutstandingSetItem(item_id, "human", "unknown", flattened_text))

    return (items, None)


_ANSWER_REF_RE = re.compile(r"answers/assess-(\d+)\.json")


def load_assess_answers(flow_dir: Path, answer_ref: str) -> Tuple[Optional[Dict[str, Tuple[str, str]]], Optional[str]]:
    """Load questions/assess-<SEQ>.json and answers/assess-<SEQ>.json for an `answer_ref`.

    Returns (answer_map, error_reason): answer_map maps item id -> (label, free_text), where free_text is
    the typed Drop reason (annotations.<qid>.notes, else the second element of a list answer, else "").
    Fails closed on a ref that is not `answers/assess-<SEQ>.json`, a path that resolves outside
    flow_dir, unreadable JSON, a question without an `item`, or an answer for an unknown question.
    """
    m = _ANSWER_REF_RE.fullmatch(answer_ref)
    if not m:
        return (None, f"outstanding gate: invalid answer_ref: {answer_ref}")
    seq = m.group(1)
    questions_file = flow_dir / "questions" / f"assess-{seq}.json"
    answers_file = flow_dir / "answers" / f"assess-{seq}.json"
    flow_resolved = flow_dir.resolve()
    for path in (questions_file, answers_file):
        if not _is_under_root(path.resolve(), flow_resolved):
            return (None, f"outstanding gate: answer file outside FLOW_DIR: {answer_ref}")
    for path in (questions_file, answers_file):
        if not path.is_file():
            return (None, f"outstanding gate: answer file not found: {answer_ref}")
    try:
        questions_data = json.loads(questions_file.read_text(encoding="utf-8"))
        answers_data = json.loads(answers_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        return (None, f"outstanding gate: cannot read answers for {answer_ref}: {e}")
    if not isinstance(questions_data, dict) or not isinstance(questions_data.get("questions"), list):
        return (None, f"outstanding gate: questions file malformed for {answer_ref}")
    if not isinstance(answers_data, dict) or not isinstance(answers_data.get("answers"), dict):
        return (None, f"outstanding gate: answers file malformed for {answer_ref}")

    item_by_qid: Dict[str, str] = {}
    seen_items: Set[str] = set()
    for q in questions_data["questions"]:
        if not isinstance(q, dict) or not isinstance(q.get("id"), str):
            return (None, f"outstanding gate: questions file malformed for {answer_ref}")
        item = q.get("item")
        if not isinstance(item, str) or not item:
            return (None, f"outstanding gate: question {q['id']} has no item field ({answer_ref})")
        # F27: Detect duplicate items from questions
        if item in seen_items:
            return (None, f"outstanding gate: multiple questions map to item {item!r} ({answer_ref})")
        seen_items.add(item)
        item_by_qid[q["id"]] = item

    annotations = answers_data.get("annotations")
    if not isinstance(annotations, dict):
        annotations = {}
    answer_map: Dict[str, Tuple[str, str]] = {}
    seen_answer_items: Set[str] = set()
    for qid, value in answers_data["answers"].items():
        if qid not in item_by_qid:
            return (None, f"outstanding gate: answer {qid} matches no question ({answer_ref})")
        free_text = ""
        if isinstance(value, list):
            label = str(value[0]) if value else ""
            free_text = str(value[1]) if len(value) > 1 else ""
        else:
            label = str(value)
        ann = annotations.get(qid)
        if isinstance(ann, dict) and isinstance(ann.get("notes"), str) and ann["notes"].strip():
            free_text = ann["notes"]
        item = item_by_qid[qid]
        # F27: Detect duplicate answers for the same item
        if item in seen_answer_items:
            return (None, f"outstanding gate: multiple answers map to item {item!r} ({answer_ref})")
        seen_answer_items.add(item)
        answer_map[item] = (label, free_text)
    return (answer_map, None)


FIXED_CHOICE_LABELS = ("Open an issue", "Leave as-is", "Pause to finish by hand", "Drop", "Confirm already done", "Keep parked")
DROP_REASON_MIN_LEN = 15
# Groups: 1 = owner, 2 = repo. An issue URL in a disposition must also belong to the flow's own repo
# (see _flow_repo), so a pasted URL for some other repo cannot satisfy the gate.
ISSUE_URL_RE = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/issues/[0-9]+$")
# Derived from the Literal aliases so the runtime checks and the types cannot drift apart.
_ASSESS_STATUSES = get_args(AssessStatus)
_ASSESS_KINDS = get_args(AssessKind)
_ASSESS_SCOPES = get_args(AssessScope)
_LEAVE_SAFE_VALUES = get_args(LeaveSafe)
_OPTION_ROUTES = get_args(OptionRoute)
_DISPOSITIONS = get_args(DispositionValue)
_DISPOSITION_BYS = get_args(DispositionBy)
_DISPOSITION_ROUTES = get_args(DispositionRoute)
_ASSESSMENT_MODES = get_args(AssessmentMode)


def parse_options(text: str) -> Tuple[Tuple[AssessorOption, ...], Optional[str]]:
    """Parse `<label> => pause|issue ;; <label> => pause|issue` (empty text is zero options)."""
    if not text.strip():
        return ((), None)
    opts: List[AssessorOption] = []
    for chunk in text.split(" ;; "):
        label, sep, route = chunk.rpartition(" => ")
        label, route = label.strip(), route.strip()
        if not sep or not label:
            return ((), f"option {chunk!r} is not '<label> => pause|issue'")
        if route not in _OPTION_ROUTES:
            return ((), f"option {label!r} has route {route!r}, expected pause or issue")
        if label.casefold() in {f.casefold() for f in FIXED_CHOICE_LABELS}:
            return ((), f"option label {label!r} equals a fixed choice label")
        if label.casefold() in {o.label.casefold() for o in opts}:
            return ((), f"duplicate option label {label!r}")
        opts.append(AssessorOption(label, cast(OptionRoute, route)))
    if len(opts) > 2:
        return ((), f"{len(opts)} options, at most 2 allowed")
    return (tuple(opts), None)


def parse_assessment_line(line: str) -> Tuple[Optional[Assessment], Optional[str]]:
    """Parse one assessment record. Returns (record, None) or (None, reason naming the id)."""
    hint = line.split(" | ")[0].strip()[:60]  # capped: a stray continuation line can be long
    m = ASSESSMENT_ITEM_RE.match(line)
    if not m:
        return (None, f"assess receipt: malformed line for {hint}")
    item_id, status, kind, scope, leave, cause, evidence, plan, proof, options_text = (g.strip() for g in m.groups())
    for name, value, allowed in (
        ("status", status, _ASSESS_STATUSES), ("kind", kind, _ASSESS_KINDS), ("scope", scope, _ASSESS_SCOPES),
        ("leave_as_is_safe", leave, _LEAVE_SAFE_VALUES),
    ):
        if value not in allowed:
            return (None, f"assess receipt: invalid {name} value in {item_id}: {value}")
    options, opt_err = parse_options(options_text)
    if opt_err:
        return (None, f"assess receipt: {item_id}: {opt_err}")
    rec = Assessment(
        item_id,
        cast(AssessStatus, status),
        cast(AssessKind, kind),
        cast(AssessScope, scope),
        cast(LeaveSafe, leave),
        cause,
        evidence,
        plan,
        proof,
        options
    )
    return (rec, None)


def load_assessments(receipt_text: str) -> Tuple[Optional[List[Assessment]], Optional[str]]:
    """Parse every record before `<!-- assessment-end -->`; any stray non-record line fails closed."""
    if "<!-- assessment-end -->" not in receipt_text:
        return (None, "assess receipt missing <!-- assessment-end --> block")
    records: List[Assessment] = []
    seen = set()
    prev_id = ""
    for n, line in enumerate(receipt_text.split("\n"), 1):
        if line.strip() == "<!-- assessment-end -->":
            break
        if not line.strip() or line.startswith("ASSESSED:"):
            continue
        rec, err = parse_assessment_line(line)
        if rec is None:
            # The id parse_assessment_line names comes from this very line, so for a wrapped
            # continuation line it names stray text; the position and last good id point at the real cause.
            return (None, f"{err} (line {n}, after {prev_id[:60] or 'the start'})")
        prev_id = rec.id
        if rec.id in seen:
            return (None, f"assess receipt: duplicate assessment for {rec.id}")
        seen.add(rec.id)
        records.append(rec)
    return (records, None)


def check_assess(receipt_path: Path, flow_dir: Path) -> Optional[str]:
    """Check an assess receipt against the derived outstanding set (see docs/adr/0023-expert-flow.md).

    Enforces:
    - Rule 1: Assessment is well-formed (records and end sentinel)
    - Rule 2: Assessment ids match the derived outstanding set
    - Rule 3: Evidence is non-empty for all items
    - Rule 4: Mechanical unfinished items have finish_plan and verification_proof
    - Rule 5: Unknown-coverage fix: items may be already-done only when both anchors pass;
      other unknown items must be unfinished+decision
    - Rule 6: Unfinished decision items need 1-2 options
    - Rule 7: Field invariants in both directions: a decision item has empty finish_plan and
      verification_proof; a mechanical item has empty options

    The rules are specified in docs/adr/0023-expert-flow.md section 13.

    Returns an error reason, or None when the receipt passes.
    """
    try:
        receipt = receipt_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return f"cannot read assess receipt: {e}"

    records, err = load_assessments(receipt)  # rule 1 (end block) and record grammar
    if records is None:
        return err
    derived_items, derive_err = derive_outstanding_set(flow_dir)
    if derive_err:
        return derive_err
    coverage_by_id = {item.id: item.coverage for item in derived_items}

    # Rule 2: id-set equality, missing and extra named separately.
    receipt_ids = {r.id for r in records}
    missing = [i for i in coverage_by_id if i not in receipt_ids]
    extra = sorted(receipt_ids - set(coverage_by_id))
    if missing or extra:
        parts = []
        if missing:
            parts.append("missing " + ", ".join(missing))
        if extra:
            parts.append("extra " + ", ".join(extra))
        return "assessment ids: " + "; ".join(parts)

    # Load artifact for Rule 5 verification
    artifact: Dict = {}
    evidence_path = flow_dir / "steps" / "05-fix.evidence.json"
    if evidence_path.exists():
        try:
            artifact = json.loads(evidence_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            pass

    for r in records:
        # Step 5b special handling for ledger: ids (parked items)
        is_ledger_id = r.id.startswith("ledger:")

        # D9: Keep the evidence requirement for ledger: ids too
        if not r.evidence:  # rule 3
            return f"assess receipt: evidence is empty for {r.id}"
        if r.kind == "mechanical" and r.status == "unfinished":  # rule 4
            if not r.finish_plan:
                return f"assess receipt: mechanical item {r.id} missing finish_plan"
            if not r.verification_proof:
                return f"assess receipt: mechanical item {r.id} missing verification_proof"

        # Rule 5: Unknown-coverage items
        if coverage_by_id[r.id] == "unknown":
            if is_ledger_id:
                # Parked items (ledger:) have special assessment rules (Step 5b)
                # Must be either unfinished (for disposition) or already-done (for status)
                # The disposition checking in outstanding_gate handles the details
                pass
            else:
                # Non-ledger unknown-coverage items
                if r.id.startswith("fix:") and r.status == "already-done":
                    # For fix: unknown items, verify both anchors pass
                    passes, reason = _verify_unknown_already_done(
                        r.id, r.evidence, artifact, _fix_coverage_file(flow_dir)
                    )
                    if not passes:
                        return f"assess receipt: unknown-coverage item {r.id} fails anchor verification ({reason})"
                elif r.status != "unfinished" or r.kind != "decision":
                    return f"assess receipt: unknown-coverage item {r.id} must be unfinished+decision or fix:already-done with anchors"

        if r.status == "unfinished" and r.kind == "decision" and not (1 <= len(r.options) <= 2):  # rule 6
            return f"assess receipt: decision item {r.id} needs 1-2 options"
        if r.kind == "decision" and r.finish_plan:  # rule 7
            return f"assess receipt: decision item {r.id} must have an empty finish_plan"
        if r.kind == "decision" and r.verification_proof:
            return f"assess receipt: decision item {r.id} must have an empty verification_proof"
        if r.kind == "mechanical" and r.options:
            return f"assess receipt: mechanical item {r.id} must have empty options"
    return None


def _gate_fail_undisposed(ids: List[str], reason: str) -> NoReturn:
    """Print the UNDISPOSITIONED: line (comma-separated, only when non-empty) then exit 2 with `reason`."""
    if ids:
        print(f"UNDISPOSITIONED: {','.join(ids)}")
    error(reason)


def _parse_marker(text: str) -> Tuple[MarkerKind, Optional[AssessmentMode], List[Disposition], bool]:
    """Parse a marker. Returns (kind, assessment_mode, dispositions, has_sentinel); kind is "v2" or "legacy".

    Calls error() on a malformed v2 marker (names the offending line).
    """
    lines = [ln.rstrip() for ln in text.split("\n")]
    has_sentinel = any(ln.strip() == "<!-- outstanding-end -->" for ln in lines)
    nonblank = [ln for ln in lines if ln.strip()]
    if not nonblank or not nonblank[0].startswith("format:"):
        return ("legacy", None, [], has_sentinel)
    if nonblank[0].strip() != "format: 2":
        error(f"outstanding gate: unsupported marker format line: {nonblank[0]}")
    if len(nonblank) < 3 or not nonblank[1].startswith("assessment: ") \
            or nonblank[1][len("assessment: "):].strip() not in _ASSESSMENT_MODES \
            or nonblank[2].strip() != "<!-- outstanding-pending -->":
        error("outstanding gate: malformed marker header (expected 'format: 2', 'assessment: assessor|taken-over', "
              "'<!-- outstanding-pending -->')")
    mode = cast(AssessmentMode, nonblank[1][len("assessment: "):].strip())  # validated against _ASSESSMENT_MODES above
    dispositions: List[Disposition] = []
    ended = False
    for ln in nonblank[3:]:
        if ln.strip() == "<!-- outstanding-end -->":
            ended = True
            continue
        if ended:
            # F28: junk after the sentinel never yields a disposition: a line that does not look like a
            # disposition is skipped, and a disposition-shaped line there errors. (A truncated last line
            # BEFORE the sentinel is rejected by the malformed-disposition check below.)
            m = DISPOSITION_ITEM_RE.match(ln)
            if not m:
                continue
            error(f"outstanding gate: content after the sentinel: {ln[:80]}")
        m = DISPOSITION_ITEM_RE.match(ln)
        if not m:
            error(f"outstanding gate: malformed disposition line: {ln[:100]}")
        item_id, disp_v, by, answer_ref, option, route, url, reason = (g.strip() for g in m.groups())
        if disp_v not in _DISPOSITIONS:
            error(f"outstanding gate: invalid disposition value for {item_id}: {disp_v}")
        if by not in _DISPOSITION_BYS:
            error(f"outstanding gate: invalid by value for {item_id}: {by}")
        if route not in _DISPOSITION_ROUTES:
            error(f"outstanding gate: invalid route value for {item_id}: {route}")
        dispositions.append(Disposition(
            item_id,
            cast(DispositionValue, disp_v),
            cast(DispositionBy, by),
            answer_ref,
            option,
            cast(DispositionRoute, route),
            url,
            reason
        ))
    return ("v2", mode, dispositions, has_sentinel)


_LEDGER_STEP_PREFIX = {"assess": "outstanding gate", "fix": "test-edit", "implement": "test-edit"}


def _check_ledger_records(flow_dir: Path, answer_refs: Set[str], step: str = "assess", not_before: float = 0.0) -> Optional[str]:
    """F2: Check ledger records for human-answered dispositions.

    For each answer_ref used by a disposition with by=human (step 'assess'), or cited by a fix-step
    TEST_EDIT line (step 'fix', #497), verify:
    - A ledger record exists with kind='answer', step=<step>, status != 'superseded'
    - The record's text contains 'answer_ref: <ref>' and 'sha256: <hex>'
    - The sha256 matches the current bytes of <flow_dir>/<ref>

    A record for one step never satisfies a ref of the other step, because the lookup filters on step.
    A record whose ts is before `not_before` is ignored (stale: it predates the attempt it would bind).
    Raises KeyError for a step outside _LEDGER_STEP_PREFIX.
    Returns an error message (via outstanding gate error path) or None if all checks pass.
    """
    if not answer_refs:
        return None
    # Assess messages keep their original wording; other steps report under their own name.
    prefix = _LEDGER_STEP_PREFIX[step]

    ledger_load = load_ledger(flow_dir)

    if isinstance(ledger_load, LedgerAbsent):
        if answer_refs:
            if step != "assess":
                return f"{prefix}: no ledger record for {', '.join(sorted(answer_refs))}"
            return "outstanding gate: cannot read human ledger: file not found"
        return None

    if isinstance(ledger_load, LedgerUnreadable):
        if answer_refs:
            return f"{prefix}: cannot read human ledger: {ledger_load.detail}"
        return None

    if not isinstance(ledger_load, LedgerRecords):
        return None

    # Build a map of answer_ref -> sha256 from ledger records
    ledger_sha256: Dict[str, str] = {}
    for record in ledger_load.records:
        # Check if this is an answer record we care about
        if record.kind != "answer" or record.step != step or record.status == "superseded":
            continue
        if record.ts < not_before:
            continue

        text = record.text
        lines_in_text = text.split("\n")
        if len(lines_in_text) < 2:
            continue

        # Parse answer_ref and sha256 from text
        answer_ref = None
        sha256_val = None
        for text_line in lines_in_text[:2]:
            if text_line.startswith("answer_ref: "):
                answer_ref = text_line[len("answer_ref: "):].strip()
            elif text_line.startswith("sha256: "):
                sha256_val = text_line[len("sha256: "):].strip()

        if answer_ref and sha256_val:
            ledger_sha256[answer_ref] = sha256_val

    # Verify each answer_ref has a matching record and valid sha256
    for ref in answer_refs:
        if ref not in ledger_sha256:
            return f"{prefix}: no ledger record for {ref}"

        # Verify sha256 matches current file
        ref_path = flow_dir / ref
        try:
            ref_bytes = ref_path.read_bytes()
            ref_sha256 = hashlib.sha256(ref_bytes).hexdigest()
        except (OSError, UnicodeDecodeError) as e:
            return f"{prefix}: cannot read answer file {ref}: {e}"

        if ref_sha256 != ledger_sha256[ref]:
            return f"{prefix}: ledger record does not match {ref} (sha256 mismatch)"

    return None


def _legacy_gate(flow_dir: Path, marker_text: str, derived_ids: List[str], has_sentinel: bool) -> NoReturn:
    """Bounded legacy-marker rule (ADR-0023 2026-10-27 amendment, item 7). Exits via error() or sys.exit(0)."""
    log_file = flow_dir / "log.md"
    try:
        log_text = log_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        error(f"outstanding gate: cannot read log.md: {e}")
    if "outstanding_format" in _read_state(flow_dir) or (flow_dir / "steps" / "07-assess.md").exists() \
            or _has_assess_log_line(log_text):
        _gate_fail_undisposed(derived_ids, "outstanding gate: legacy marker not allowed for this flow")
    if not has_sentinel:
        _gate_fail_undisposed(derived_ids, "outstanding gate: marker incomplete")
    legacy_lines = [ln for ln in marker_text.split("\n") if ln.strip() and not ln.strip().startswith("<!--")]
    uncovered: List[str] = []
    ambiguous: List[str] = []
    for item_id in derived_ids:
        unit = item_id.split(":", 1)[1]
        pattern = re.compile(r"(?<!\w)" + re.escape(unit) + r"(?!\w)")
        hits = sum(1 for ln in legacy_lines if pattern.search(ln))
        if hits == 0:
            uncovered.append(item_id)
        elif hits > 1:
            ambiguous.append(item_id)
    if uncovered:
        _gate_fail_undisposed(uncovered, f"outstanding gate: legacy marker does not cover {', '.join(uncovered)}")
    if ambiguous:
        error(f"outstanding gate: legacy marker has more than one line for {', '.join(ambiguous)}")
    print("OUTSTANDING_GATE: legacy")
    sys.exit(0)


def _flow_repo(flow_dir: Path) -> str:
    """The flow's `owner/repo`, read strictly from state.json `issue_url`.

    Fails closed (exit 2) on a missing or unreadable file, invalid JSON, a missing `issue_url`, or a
    value that is not a GitHub issue URL. Deliberately not `_read_state`, which swallows all of those.
    """
    reason = "outstanding gate: cannot bind issue URLs: state.json has no usable issue_url"
    try:
        data = json.loads((flow_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        error(reason)
    url = data.get("issue_url") if isinstance(data, dict) else None
    m = ISSUE_URL_RE.fullmatch(url) if isinstance(url, str) else None
    if m is None:
        error(reason)
    return f"{m.group(1)}/{m.group(2)}"


def _paused_unfinished(dispositions: List[Disposition], assessments: Dict[str, Assessment], mode: AssessmentMode) -> List[str]:
    """Ids whose disposition is a pause that is not yet terminal (current record is not already-done)."""
    out = []
    for d in dispositions:
        if d.disposition == "asked-and-answered" and d.route == "pause":
            rec = assessments.get(d.id)
            if mode == "taken-over" or rec is None or rec.status != "already-done":
                out.append(d.id)
    return out


def outstanding_gate(flow_dir: Path, marker_file: Path) -> NoReturn:
    """The typed disposition gate (W2). Validates consistency and ledger records.

    Exits 0 when every derived id has a terminal, attributed disposition with a script-owned
    ledger record (for human-answered items); otherwise prints `UNDISPOSITIONED: <ids>` (when applicable)
    and exits 2 with an `outstanding gate:` reason. For human dispositions, verifies that answers
    file references have corresponding ledger records in human.jsonl with matching sha256."""
    items, derive_err = derive_outstanding_set(flow_dir)
    if derive_err:
        error(derive_err)
    coverage_by_id = {i.id: i.coverage for i in items}
    derived_ids = [i.id for i in items]
    if not derived_ids:
        sys.exit(0)
    if not marker_file.exists():
        _gate_fail_undisposed(derived_ids, "outstanding gate: no disposition marker")
    try:
        marker_text = marker_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        error(f"outstanding gate: cannot read disposition marker: {e}")

    kind, mode, dispositions, has_sentinel = _parse_marker(marker_text)
    if kind == "legacy":
        _legacy_gate(flow_dir, marker_text, derived_ids, has_sentinel)
    if mode is None:
        error("outstanding gate: marker has no assessment mode (should not reach here)")

    by_id: Dict[str, Disposition] = {}
    for d in dispositions:
        if d.id in by_id:
            error(f"outstanding gate: duplicate disposition for {d.id}")
        by_id[d.id] = d
    missing = [i for i in derived_ids if i not in by_id]

    # F42: Load assessment once and reuse
    assessments: Dict[str, Assessment] = {}
    assess_file = flow_dir / "steps" / "07-assess.md"
    if assess_file.exists():
        try:
            recs, _ = load_assessments(assess_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            # Fail-closed reasoning (D21): an unreadable or malformed assess file leaves `assessments`
            # empty. Assessor mode then fails in check_assess (which re-reads the file); taken-over mode
            # never needs a record to pass; and `rec is None` counts as paused, never as finished.
            recs = None
        assessments = {r.id: r for r in recs or []}

    if not has_sentinel:
        _gate_fail_undisposed(missing + _paused_unfinished(dispositions, assessments, mode),
                              "outstanding gate: marker incomplete")
    if missing:
        _gate_fail_undisposed(missing, f"outstanding gate: undispositioned: {', '.join(missing)}")
    extra = [i for i in by_id if i not in coverage_by_id]
    if extra:
        error(f"outstanding gate: extra dispositions: {', '.join(extra)}")

    # The assessment must back the marker (assessor) or the log must show the take-over (taken-over).
    if mode == "assessor":
        try:
            assessor_log = (flow_dir / "log.md").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            assessor_log = ""
        if _newest_assess_event(assessor_log) == "taken-over":
            error("outstanding gate: assessment: assessor marker not allowed when the newest assess log line is 'taken-over'")
        if not assess_file.exists():
            error("outstanding gate: steps/07-assess.md missing for an assessor marker")
        assess_err = check_assess(assess_file, flow_dir)
        if assess_err:
            error(f"outstanding gate: assessment invalid: {assess_err}")
    else:
        try:
            log_text = (flow_dir / "log.md").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            log_text = ""
        if _newest_assess_event(log_text) != "taken-over":
            error("outstanding gate: assessment: taken-over needs the newest assess log line to be 'taken-over'")

    answer_cache: Dict[str, Dict[str, Tuple[str, str]]] = {}
    flow_repo_cache: List[str] = []

    def require_issue_url(d: Disposition, missing_msg: str) -> None:
        """Fail unless d.url is a well-formed issue URL inside the flow's repo (case-insensitive)."""
        m = ISSUE_URL_RE.fullmatch(d.url)
        if m is None:
            error(missing_msg)
        if not flow_repo_cache:  # lazy: flows with only drops or pauses never need state.json
            flow_repo_cache.append(_flow_repo(flow_dir))
        if f"{m.group(1)}/{m.group(2)}".lower() != flow_repo_cache[0].lower():
            error(f"outstanding gate: issue URL is not in {flow_repo_cache[0]}: {d.id}")

    def answer_for(d: Disposition) -> Tuple[str, str]:
        if d.answer_ref == "none":
            error(f"outstanding gate: human disposition without an answer: {d.id}")
        if d.answer_ref not in answer_cache:
            amap, aerr = load_assess_answers(flow_dir, d.answer_ref)
            if amap is None:
                error(aerr or "outstanding gate: answers unreadable")
            answer_cache[d.answer_ref] = amap
        entry = answer_cache[d.answer_ref].get(d.id)
        if entry is None:
            error(f"outstanding gate: answer does not cover {d.id} ({d.answer_ref})")
        return entry

    def mismatch(d: Disposition, label: str) -> NoReturn:
        error(f'outstanding gate: answer mismatch for {d.id}: answered "{label}", marker says {d.disposition}')

    for d in dispositions:
        cov = coverage_by_id[d.id]
        rec = assessments.get(d.id)

        # Step 5b: Special handling for ledger: ids (parked items)
        is_ledger_id = d.id.startswith("ledger:")
        if is_ledger_id:
            # Parked items can have "Keep parked", "Open an issue", "Drop", or "finished"
            if d.disposition == "asked-and-answered":
                if d.by != "human":
                    error(f"outstanding gate: parked item {d.id} without human answer")
                label, free_text = answer_for(d)
                if label == "Keep parked":
                    if d.route != "leave":
                        error(f"outstanding gate: 'Keep parked' must have route leave for {d.id}")
                    continue
                elif label == "Open an issue":
                    if d.route != "issue":
                        error(f"outstanding gate: 'Open an issue' must have route issue for {d.id}")
                    require_issue_url(d, f"outstanding gate: filed-as-issue needs an issue URL: {d.id}")
                    continue
                elif label == "Drop":
                    if d.route != "leave":
                        error(f"outstanding gate: 'Drop' needs proper route for {d.id}")
                    reason = d.reason.strip()
                    if len(reason) < DROP_REASON_MIN_LEN:
                        error(f"outstanding gate: drop reason too thin for {d.id}")
                    continue
                else:
                    mismatch(d, label)
            elif d.disposition == "finished":
                if d.by != "assessor-verified":
                    error(f"outstanding gate: parked item {d.id} finished without assessor verification")
                # D9: Do not skip taken-over guard for ledger: ids
                if mode == "taken-over":
                    error(f"outstanding gate: finished not allowed under taken-over: {d.id}")
                continue
            else:
                error(f"outstanding gate: parked item {d.id} has invalid disposition: {d.disposition}")

        if d.disposition == "finished":
            if mode == "taken-over":
                error(f"outstanding gate: finished not allowed under taken-over: {d.id}")
            if rec is None or rec.status != "already-done":
                error(f"outstanding gate: finished needs an already-done assessment: {d.id}")
            if d.by == "assessor-verified":
                if cov == "unknown":
                    # Re-verify unknown coverage rows with assessor-verified disposition
                    if not d.id.startswith("fix:"):
                        error(f"outstanding gate: unknown coverage finished not allowed for non-fix items: {d.id}")
                    # Load artifact and re-verify
                    artifact_data: Dict = {}
                    evidence_path = flow_dir / "steps" / "05-fix.evidence.json"
                    if evidence_path.exists():
                        try:
                            artifact_data = json.loads(evidence_path.read_text(encoding="utf-8"))
                        except (OSError, UnicodeDecodeError, ValueError) as e:
                            error(f"outstanding gate: cannot read evidence artifact for {d.id}: {e}")
                    passes, failure = _verify_unknown_already_done(
                        d.id, rec.evidence if rec else "", artifact_data, _fix_coverage_file(flow_dir)
                    )
                    if not passes:
                        error(f"outstanding gate: unknown-coverage item {d.id} fails anchor re-verification ({failure})")
                elif cov != "declared":
                    error(f"outstanding gate: finished on {cov} coverage needs a human confirmation: {d.id}")
            else:
                if cov != "uncovered":
                    error(f"outstanding gate: human finished only applies to uncovered rows: {d.id}")
                label, _ = answer_for(d)
                if label != "Confirm already done":
                    mismatch(d, label)
            continue
        if d.by != "human":
            kind_word = "drop" if d.disposition == "dropped" else d.disposition
            error(f"outstanding gate: {kind_word} without human answer: {d.id}")
        label, free_text = answer_for(d)
        if d.disposition == "filed-as-issue":
            if label != "Open an issue":
                mismatch(d, label)
            require_issue_url(d, f"outstanding gate: filed-as-issue needs an issue URL: {d.id}")
        elif d.disposition == "dropped":
            if label != "Drop":
                mismatch(d, label)
            reason = d.reason.strip()
            if reason != free_text.strip():
                error(f"outstanding gate: drop reason differs from answer: {d.id}")
            if len(reason) < DROP_REASON_MIN_LEN:
                error(f"outstanding gate: drop reason too thin for {d.id}")
        else:  # asked-and-answered
            if d.option != label:
                mismatch(d, label)
            options = {o.label: o.route for o in rec.options} if rec is not None else {}
            if d.route == "leave":
                if mode == "taken-over":
                    error(f"outstanding gate: leave-as-is not allowed under taken-over: {d.id}")
                if label != "Leave as-is" or rec is None or rec.leave_as_is_safe != "yes":
                    error(f"outstanding gate: leave-as-is not allowed for {d.id}")
            elif d.route == "issue":
                if options.get(label) != "issue":
                    error(f"outstanding gate: option {label!r} is not an issue-routed assessor option for {d.id}")
                require_issue_url(d, f"outstanding gate: issue-routed option needs an issue URL: {d.id}")
            elif d.route == "pause":
                if label != "Pause to finish by hand" and options.get(label) != "pause":
                    error(f"outstanding gate: option {label!r} is not a pause option for {d.id}")
                if mode == "taken-over" and label != "Pause to finish by hand":
                    error(f"outstanding gate: only 'Pause to finish by hand' is allowed under taken-over: {d.id}")
            else:
                error(f"outstanding gate: asked-and-answered needs route leave|issue|pause: {d.id}")
    # F2: After the answers files validate, check ledger records for human-answered dispositions
    human_answer_refs: Set[str] = set()
    for d in dispositions:
        if d.by == "human" and d.answer_ref != "none":
            human_answer_refs.add(d.answer_ref)
    ledger_err = _check_ledger_records(flow_dir, human_answer_refs)
    if ledger_err:
        error(ledger_err)
    # F14: Use _paused_unfinished helper to identify unfinished paused items
    paused = _paused_unfinished(dispositions, assessments, mode)
    if paused:
        _gate_fail_undisposed(paused, f"outstanding gate: paused, not yet finished: {', '.join(paused)}")
    sys.exit(0)


def _fix_coverage_file(flow_dir: Path) -> Path:
    """The fix-step coverage table as persisted by the flow (the --coverage-out target)."""
    return flow_dir / "steps" / "05-fix.coverage.txt"


def _fix_evidence_file(flow_dir: Path) -> Path:
    """The frozen fix evidence artifact as persisted by the flow (the --evidence-out target)."""
    return flow_dir / "steps" / "05-fix.evidence.json"


SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")
FULL_SHA_RE = re.compile(r"[0-9a-f]{40}")
PATH_ANCHOR_RE = re.compile(r"([a-zA-Z0-9._\-/]+):([0-9]{1,9})(?![0-9])(?:-([0-9]{1,9})(?![0-9]))?")
SHA_ANCHOR_RE = re.compile(r"\b([0-9a-f]{7,40})\b")
# A SHA anchor must be at least this long and contain a digit: letters-only hex words are prose.
SHA_ANCHOR_MIN_LEN = 7


def _is_plain_int(value: object) -> bool:
    """True for an int that is not a bool (JSON true/false must not pass as line numbers)."""
    return isinstance(value, int) and not isinstance(value, bool)


# Why an already-done anchor check failed. "unavailable": the artifact is missing, unreadable, unbound to the
# persisted coverage table, or malformed. "anchor": the row is absent from the artifact, or no cited anchor
# proves it. "range-overlap": no row range overlaps a new-side hunk.
EvidenceFailure = Literal["unavailable", "anchor", "range-overlap"]


class FixEvidenceRange(TypedDict):
    """One resolved in-diff range of a Doing-it row, in tip-side (new-side) line numbers: start >= 1, end >= start."""
    path: str
    start: int
    end: int


class FixEvidence(TypedDict, total=False):
    """The frozen fix evidence artifact (steps/05-fix.evidence.json), format 1.

    An unavailable artifact carries only format, available (False) and reason. An available one carries the
    other keys. Every line number is on the NEW (tip) side: hunks is the `+` side of `git diff -U0` as
    [start, count] (count 0 for a pure deletion), row ranges are File-cell ranges, and tip_line_counts is the
    tip line count. tip is the tip commit SHA (the branch resolved once), not the branch name. commit_paths
    maps each commit in commits to the paths it touches, for SHA anchors.
    """
    format: int
    available: bool
    reason: str
    base: str
    tip: str
    changed_files: List[str]
    hunks: Dict[str, List[List[int]]]
    base_line_counts: Dict[str, int]
    tip_line_counts: Dict[str, int]
    commits: List[str]
    commit_paths: Dict[str, List[str]]
    rows: Dict[str, List[FixEvidenceRange]]
    coverage_sha256: str


class RangeCheck(NamedTuple):
    """Check (B) for one unknown row. failure is None when at least one of the row's ranges overlaps a hunk.

    overlapping holds the row ranges that overlap, which are the only ones check (A) may cite.
    """
    failure: Optional[Literal["anchor", "range-overlap"]]
    overlapping: Tuple[FixEvidenceRange, ...]


def _load_fix_evidence(raw: object, coverage_file: Optional[Path]) -> Optional[FixEvidence]:
    """Bind and shape-check a raw evidence artifact. Returns the typed artifact, or None when it is unavailable.

    Unavailable means: not a JSON object, `available` is false, no recorded coverage sha256, no coverage file,
    a coverage file whose sha256 differs from the recorded one, or any malformed field. Never raises.
    """
    if not isinstance(raw, dict) or raw.get("available") is False:
        return None
    recorded_sha = raw.get("coverage_sha256")
    if not isinstance(recorded_sha, str) or not SHA256_HEX_RE.fullmatch(recorded_sha):
        return None
    if coverage_file is None:
        return None
    try:
        actual_sha = hashlib.sha256(coverage_file.read_bytes()).hexdigest()
    except OSError:
        return None
    if actual_sha != recorded_sha:
        return None

    changed_list = raw.get("changed_files", [])
    if not isinstance(changed_list, list) or not all(isinstance(p, str) for p in changed_list):
        return None
    hunks = raw.get("hunks", {})
    if not isinstance(hunks, dict):
        return None
    for hunk_list in hunks.values():
        if not isinstance(hunk_list, list):
            return None
        for hunk in hunk_list:
            if not (isinstance(hunk, list) and len(hunk) == 2 and all(_is_plain_int(v) for v in hunk)):
                return None
            if hunk[0] < 0 or hunk[1] < 0:
                return None
    for counts_key in ("base_line_counts", "tip_line_counts"):
        counts = raw.get(counts_key, {})
        if not isinstance(counts, dict) or not all(
            isinstance(k, str) and _is_plain_int(v) and v >= 0 for k, v in counts.items()
        ):
            return None
    commits = raw.get("commits", [])
    if not isinstance(commits, list) or not all(isinstance(c, str) for c in commits):
        return None
    commit_paths = raw.get("commit_paths", {})
    if not isinstance(commit_paths, dict) or not all(
        isinstance(k, str) and isinstance(v, list) and all(isinstance(p, str) for p in v)
        for k, v in commit_paths.items()
    ):
        return None
    rows = raw.get("rows", {})
    if not isinstance(rows, dict):
        return None
    for row_list in rows.values():
        if not isinstance(row_list, list):
            return None
        for item in row_list:
            if not (
                isinstance(item, dict) and isinstance(item.get("path"), str)
                and _is_plain_int(item.get("start")) and _is_plain_int(item.get("end"))
            ):
                return None
            if item["start"] < 1 or item["end"] < item["start"]:
                return None
    return cast(FixEvidence, raw)


def _check_range_overlap(unit_id: str, evidence: FixEvidence) -> RangeCheck:
    """Check (B) for one unknown row: which of its File-cell ranges overlap a new-side hunk.

    A range on a file whose end is past the tip line count is out of bounds and cannot match. A hunk covers
    [start, start + max(count, 1) - 1], so a pure deletion (count 0) covers its start line. A range overlaps a
    hunk when the two inclusive intervals come within RANGE_OVERLAP_SLACK lines of each other.
    """
    rows = evidence.get("rows", {})
    if unit_id not in rows:
        return RangeCheck("anchor", ())
    tip_counts = evidence.get("tip_line_counts", {})
    hunks = evidence.get("hunks", {})
    overlapping: List[FixEvidenceRange] = []
    for item in rows[unit_id]:
        path, start, end = item["path"], item["start"], item["end"]
        if path in tip_counts and end > tip_counts[path]:
            continue
        for hunk_start, hunk_count in hunks.get(path, []):
            hunk_end = hunk_start + max(hunk_count, 1) - 1
            if not (end < hunk_start - RANGE_OVERLAP_SLACK or start > hunk_end + RANGE_OVERLAP_SLACK):
                overlapping.append(item)
                break
    if not overlapping:
        return RangeCheck("range-overlap", ())
    return RangeCheck(None, tuple(overlapping))


def _cited_anchor_passes(
    evidence_text: str, evidence: FixEvidence, overlapping: Tuple[FixEvidenceRange, ...]
) -> bool:
    """Check (A): the assessor's evidence cites an anchor that proves the row.

    A `path:N` or `path:N-M` anchor must resolve to a changed file, fit that file's tip line count, and lie
    within an overlapping range of the same file (+/- RANGE_OVERLAP_SLACK). A SHA anchor must be at least
    SHA_ANCHOR_MIN_LEN characters with a digit, prefix a commit of the branch, and that commit must touch the
    row's own file (per commit_paths).
    """
    changed = set(evidence.get("changed_files", []))
    tip_counts = evidence.get("tip_line_counts", {})
    for match in PATH_ANCHOR_RE.finditer(evidence_text):
        anchor_path = match.group(1)
        anchor_start = int(match.group(2))
        anchor_end = int(match.group(3)) if match.group(3) else anchor_start
        if anchor_start < 1 or anchor_end < anchor_start:
            continue
        status, resolved, _ = _resolve_file_token(anchor_path, changed)
        if status != "resolved" or resolved is None or resolved not in tip_counts:
            continue
        if anchor_end > tip_counts[resolved]:
            continue
        for row in overlapping:
            if resolved != row["path"]:
                continue
            if anchor_start >= row["start"] - RANGE_OVERLAP_SLACK and anchor_end <= row["end"] + RANGE_OVERLAP_SLACK:
                return True

    # SHA anchors come after path anchors, so a partial SHA inside a path never matches here.
    row_paths = {row["path"] for row in overlapping}
    commit_paths = evidence.get("commit_paths", {})
    for match in SHA_ANCHOR_RE.finditer(evidence_text):
        sha = match.group(1)
        if len(sha) < SHA_ANCHOR_MIN_LEN or not any(ch.isdigit() for ch in sha):
            continue
        for commit in evidence.get("commits", []):
            if commit.startswith(sha) and row_paths & set(commit_paths.get(commit, [])):
                return True
    return False


def _verify_unknown_already_done(
    unit_id: str, evidence_text: str, artifact: Dict, coverage_file: Optional[Path] = None
) -> Tuple[bool, Optional[EvidenceFailure]]:
    """Verify both anchors for an unknown coverage row becoming already-done.

    `artifact` is the raw evidence artifact. Returns (passes, failure), where failure is None on a pass:
    - Binding and shape (_load_fix_evidence): "unavailable" unless the artifact's coverage_sha256 equals the
      sha256 of coverage_file and every field is well-formed. Never raises.
    - Check (B) (_check_range_overlap): "range-overlap", or "anchor" when the row is absent from the artifact.
    - Check (A) (_cited_anchor_passes): "anchor" unless the evidence cites a proving anchor.
    Both checks must pass.
    """
    evidence = _load_fix_evidence(artifact, coverage_file)
    if evidence is None:
        return (False, "unavailable")
    check = _check_range_overlap(unit_id, evidence)
    if check.failure is not None:
        return (False, check.failure)
    if _cited_anchor_passes(evidence_text, evidence, check.overlapping):
        return (True, None)
    return (False, "anchor")


def _read_fix_evidence_raw(flow_dir: Path) -> Optional[Dict]:
    """The raw evidence artifact as a dict, or None when it is absent, unreadable, or not a JSON object."""
    try:
        data = json.loads(_fix_evidence_file(flow_dir).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def assess_anchors_mode(flow_dir: Path) -> NoReturn:
    """Print the range-overlap status for each fix: unknown item (read-only mode).

    For each fix: outstanding item with coverage unknown, prints:
      <id> | overlap|no-overlap|unavailable | <detail>
    Only check (B) runs here: check (A) needs the assessor's evidence text, which this mode does not have, so
    `overlap` means the row's ranges touch a changed hunk. An absent, unreadable, or unbound artifact prints
    `unavailable` for each item. It does not stop the mode.
    """
    items, derive_err = derive_outstanding_set(flow_dir)
    if derive_err:
        error(derive_err)

    evidence = _load_fix_evidence(_read_fix_evidence_raw(flow_dir), _fix_coverage_file(flow_dir))
    for item in items:
        if not item.id.startswith("fix:") or item.coverage != "unknown":
            continue
        if evidence is None:
            status, detail = "unavailable", "artifact missing or unreadable"
        else:
            check = _check_range_overlap(item.id, evidence)
            if check.failure is None:
                status, detail = "overlap", "range overlap"
            elif check.failure == "range-overlap":
                status, detail = "no-overlap", "no range overlap"
            else:
                status, detail = "no-overlap", "no anchor"
        print(f"{item.id} | {status} | {detail}")

    sys.exit(0)


def match_outstanding_issue_mode(flow_id: str, item_id: str, limit: int) -> NoReturn:
    """Match an outstanding issue by FLOW_ID and exact body-line match.

    Reads `gh issue list` JSON on stdin. Prints the URL of the first issue whose body
    contains a line exactly equal to `flow-outstanding: <FLOW_ID> <item_id>`.
    Exits 3 when nothing matched and the input count reached the limit (a truncated search, so the caller
    must not treat an absence as final); a match found in a truncated list still prints its URL and exits 0. Exits 2 is reserved for invalid input and unparseable JSON.
    """
    # Validate item_id against grammar: <step>:<unit>
    # step = [a-z]+, unit = 1-200 printable chars without control chars or ' " ` $ \ |
    step_pattern = r'^[a-z]+:'
    if not re.match(step_pattern, item_id):
        error("invalid item-id: must start with step followed by colon")

    unit_part = item_id.split(":", 1)[1] if ":" in item_id else ""
    if not unit_part or len(unit_part) > 200:
        error("invalid item-id: unit must be 1-200 characters")

    # Check for forbidden characters in unit
    forbidden = {"'", '"', '`', '$', '\\', '|', '\n'}
    if any(c in unit_part for c in forbidden):
        error("invalid item-id: unit contains forbidden characters")

    # Printable only: str.isprintable() rejects C0 controls, DEL, and Unicode control/format characters
    if not item_id.isprintable() or not unit_part.isprintable():
        error("invalid item-id: contains non-printable characters")

    # Read JSON from stdin
    try:
        json_text = sys.stdin.read()
        issues = json.loads(json_text)
    except json.JSONDecodeError as e:
        error(f"Cannot parse JSON from stdin: {e}")

    if not isinstance(issues, list):
        error("Expected JSON array of issues")

    # Search first: a match inside a truncated list is still a match (exit 3 only when nothing matched)
    truncated = len(issues) >= limit

    # Search for exact line match
    search_line = f"flow-outstanding: {flow_id} {item_id}"
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        body = issue.get("body", "")
        if not isinstance(body, str):
            continue

        # Check for exact line match (strip trailing \r)
        for line in body.split("\n"):
            if line.rstrip("\r") == search_line:
                url = issue.get("url")
                if url:
                    print(url)
                sys.exit(0)

    # No match found: a truncated list cannot prove absence
    sys.exit(3 if truncated else 0)


def _resolve_commit(repo: str, ref: str) -> Optional[str]:
    """The full SHA that `ref` peels to (`<ref>^{commit}`), or None when it does not resolve.

    The ref is validated at the CLI (it never starts with `-`), so git cannot read it as an option.
    """
    rc, out = _git_out(repo, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    sha = out.strip()
    return sha if rc == 0 and FULL_SHA_RE.fullmatch(sha) else None


def _count_lines(blob_text: str) -> int:
    """Line count of a `git show` blob. A trailing newline does not start a new line."""
    return len(blob_text.rstrip("\n").split("\n")) if blob_text else 0


UNAVAILABLE_REASON_MAX = 200


def _write_unavailable_coverage(
    coverage_out: Optional[Path],
    evidence_out: Optional[Path],
    step: str,
    reason: str,
) -> NoReturn:
    """Hand-finished failure path: write a reasoned STUB, then exit 2 via error().

    The coverage file becomes the single line 'STUB: coverage unavailable: <reason>'. For fix with
    --evidence-out, the evidence file becomes {"format":1,"available":false,"reason":"<reason>"}.
    Both writes are temp-file-and-replace. The reason is sanitised to one line and capped in length.
    """
    one_line = reason.replace("\r", " ").replace("\n", " ").strip()
    if len(one_line) > UNAVAILABLE_REASON_MAX:
        one_line = one_line[:UNAVAILABLE_REASON_MAX]

    def _replace_write(target: Path, text: str) -> None:
        temp_path = target.parent / f".{target.name}.tmp"
        temp_path.write_text(text, encoding="utf-8")
        temp_path.replace(target)

    try:
        if coverage_out is not None:
            _replace_write(coverage_out, f"STUB: coverage unavailable: {one_line}\n")
        if evidence_out is not None and step == "fix":
            stub_artifact = {"format": 1, "available": False, "reason": one_line}
            _replace_write(evidence_out, json.dumps(stub_artifact, indent=2))
    except OSError as e:
        error(f"{one_line} (cannot write STUB: {e})")

    error(one_line)


def coverage_mode(
    step: str,
    plan_path: str,
    receipt_path: str,
    repo: str,
    branch: str,
    base: str,
    coverage_out: Optional[Path] = None,
    evidence_out: Optional[Path] = None,
    hand_finished: bool = False,
) -> None:
    """Run coverage mode: enumerate units and classify by coverage.

    Prints to stdout:
      UNITS: <n> (or UNITS: 0 (no step headings) / UNITS: 0 if empty)
      <id> | <status> | <evidence>

    Status values: covered, declared, uncovered, unknown
    - covered: files in the unit appear in the diff
    - declared: unit is in OUTSTANDING section
    - uncovered: unit is not in diff and not declared
    - unknown: no extractable evidence (git failure, fix row with no path, or fix row whose
      in-diff files are all shared with another row)

    Fix mode classifies the Doing-it rows from their File cells (see _classify_doing_it_rows).
    For fix mode with --evidence-out, writes a frozen evidence artifact (--evidence-out path).
    With --coverage-out (implement or fix), writes the same table text to that path.

    hand_finished=True (a human finished the step): OUTSTANDING lines in the receipt are not read, so no
    unit is 'declared' and no 'unknown-declared:' line is produced; a missing receipt is allowed. Any
    failure that would otherwise exit 2 first writes a reasoned 'STUB: coverage unavailable: <reason>'
    to --coverage-out (and an available:false evidence artifact for fix) via _write_unavailable_coverage.
    A hand-finished run also exits 2 with that STUB when no units parse: an implement plan with no
    '### Step N' headings, or a fix action plan with no parsable Doing-it rows. The exception is a fix
    plan whose first Doing-it heading declares '## Doing it: 0', which keeps 'UNITS: 0' and exits 0.

    Exit codes:
      0: table written (including UNITS: 0 for a fix plan that declares '## Doing it: 0').
      2: unreadable or non-UTF-8 plan; invalid OUTSTANDING section (not hand-finished; the receipt is
         not read in hand-finished mode); failed artifact write; and, when hand_finished is set, zero
         parsed units (see above).
    """
    # Read plan file
    plan_file = Path(plan_path)
    if not plan_file.exists():
        if hand_finished:
            _write_unavailable_coverage(coverage_out, evidence_out, step, f"Plan file not found: {plan_path}")
        error(f"Plan file not found: {plan_path}")

    if hand_finished:
        try:
            plan_text = plan_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, IsADirectoryError) as e:
            _write_unavailable_coverage(coverage_out, evidence_out, step, f"Cannot read plan: {e}")
    else:
        plan_text = read_file(plan_file)

    # Read receipt file. Hand-finished mode never reads the receipt (OUTSTANDING lines are ignored).
    receipt_file = Path(receipt_path)
    receipt_text = ""
    if not hand_finished and receipt_file.exists():
        receipt_text = read_file(receipt_file)

    # Enumerate units based on step
    units: List[str] = []
    doing_it_rows: List[DoingItRow] = []
    action_plan_text = ""
    if step == "implement":
        units = _enumerate_step_headings(plan_text)
    elif step == "fix":
        # For fix, read the action plan from the receipt's path or infer it
        # The receipt is named in --receipt, but we need claude-action-plan.md
        # which is typically in the same review directory
        action_plan_path = plan_file  # The --plan argument is the action plan for fix
        if action_plan_path.exists():
            if hand_finished:
                try:
                    action_plan_text = action_plan_path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError, IsADirectoryError) as e:
                    _write_unavailable_coverage(coverage_out, evidence_out, step, f"Cannot read plan: {e}")
            else:
                action_plan_text = read_file(action_plan_path)
            doing_it_rows = _parse_doing_it_rows(action_plan_text, strict=hand_finished)
            units = [row.unit_id for row in doing_it_rows]

    # Hand-finished: zero parsed units must not read as a clean table (the parser may simply not
    # recognise the plan). A fix action plan that explicitly declares '## Doing it: 0' keeps UNITS: 0.
    if hand_finished and not units:
        if step == "implement":
            _write_unavailable_coverage(coverage_out, evidence_out, step, "plan has no ### Step N headings")
        if step == "fix" and not _doing_it_declares_zero(action_plan_text):
            _write_unavailable_coverage(coverage_out, evidence_out, step, "action plan has no parsable Doing it rows")

    # Resolve the branch to a tip SHA once. None (unresolvable) is the git-failure state.
    tip_sha = _resolve_commit(repo, branch)

    # Get the changed files from git diff (None = unknown state)
    changed_files = _git_diff_names(repo, base, tip_sha) if tip_sha is not None else None

    # Build base and tip line counts, and commit -> paths, for fix mode. All use the resolved tip SHA.
    base_line_counts: Dict[str, int] = {}
    tip_line_counts: Dict[str, int] = {}
    commits: List[str] = []
    commit_paths: Dict[str, List[str]] = {}

    tip_show_failed = False
    deleted_paths: Set[str] = set()
    if step == "fix" and tip_sha is not None and changed_files:
        drc, dout = _git_out(repo, ["diff", "--name-only", "--diff-filter=D", f"{base}..{tip_sha}"])
        if drc == 0:
            deleted_paths = {ln for ln in dout.split("\n") if ln}
        for filepath in sorted(changed_files):
            # A file absent at base counts as 0 lines
            rc, out = _git_out(repo, ["show", f"{base}:{filepath}"])
            base_line_counts[filepath] = _count_lines(out) if rc == 0 else 0
            # A failed `git show` at tip is a git failure (the artifact is unavailable), except for a path the
            # range deleted, which legitimately has no tip blob.
            rc, out = _git_out(repo, ["show", f"{tip_sha}:{filepath}"])
            if rc == 0:
                tip_line_counts[filepath] = _count_lines(out)
            elif filepath not in deleted_paths:
                tip_show_failed = True

    if step == "fix" and tip_sha is not None:
        # Commits in base..tip, each with the paths it touches (for the SHA anchors of the already-done check)
        rc, out = _git_out(repo, ["log", "--format=%H", "--name-only", f"{base}..{tip_sha}"])
        if rc == 0:
            current: Optional[str] = None
            for line in out.split("\n"):
                if FULL_SHA_RE.fullmatch(line):
                    current = line
                    commit_paths[current] = []
                elif line and current is not None:
                    commit_paths[current].append(line)
            commits = list(commit_paths)

    # Fix rows are classified from their File cells (#409); implement mode keeps the plan-section walk.
    fix_results: Dict[str, CoverageClassification] = {}
    if step == "fix" and changed_files is not None:
        fix_results = _classify_doing_it_rows(doing_it_rows, changed_files, tip_line_counts)

    # Parse outstanding items from receipt (validate format first)
    # Hand-finished mode ignores the receipt's OUTSTANDING lines entirely: no unit is declared.
    outstanding_dict: Dict[str, OutstandingItem] = {}
    if not hand_finished:
        try:
            valid_items, has_none, has_items = iter_outstanding_lines(receipt_text)
            for item in valid_items:
                outstanding_dict[item.unit_id] = item
        except ValueError as e:
            error(f"OUTSTANDING validation error: {e}")

    # Classify each unit
    results: List[tuple] = []
    unknown_declared: List[str] = []

    for unit_id in units:
        # Check if declared in OUTSTANDING
        is_declared = unit_id in outstanding_dict

        # Classify
        if changed_files is None:
            # Git failure: no extractable evidence, mark as unknown
            status = "unknown"
            evidence = "no extractable evidence (git failure)"
        elif is_declared:
            item = outstanding_dict[unit_id]
            status = "declared"
            evidence = f"{item.provenance}: {item.reason}"
        elif step == "fix":
            classification = fix_results[unit_id]
            status = classification.status
            evidence = classification.evidence
        else:
            # Check if covered: files in the unit appear in the diff
            unit_files = _get_file_names_from_plan_section(plan_text, unit_id)
            if unit_files and any(f in changed_files for f in unit_files):
                status = "covered"
                evidence = f"files in diff: {', '.join(unit_files)}"
            elif unit_files:
                # Has files but none in diff
                status = "uncovered"
                evidence = f"not in diff: {', '.join(unit_files)}"
            else:
                # No files found at all
                status = "uncovered"
                evidence = "not in diff, not in OUTSTANDING"

        results.append((unit_id, status, evidence))

    # Check for unknown declared items (in OUTSTANDING but not in plan)
    for declared_item in outstanding_dict.values():
        if declared_item.unit_id not in units:
            unknown_declared.append(declared_item.unit_id)

    # Write coverage table if --coverage-out is specified
    if coverage_out:
        coverage_lines: List[str] = [f"UNITS: {len(units)}"]
        for unit_id, status, evidence in results:
            coverage_lines.append(f"{unit_id} | {status} | {evidence}")
        for unknown_id in unknown_declared:
            coverage_lines.append(f"unknown-declared: {unknown_id}")

        coverage_text = "\n".join(coverage_lines)

        # Write to temp file and rename
        try:
            temp_path = coverage_out.parent / f".{coverage_out.name}.tmp"
            temp_path.write_text(coverage_text, encoding="utf-8")
            temp_path.replace(coverage_out)
        except OSError as e:
            if hand_finished:
                _write_unavailable_coverage(coverage_out, evidence_out, step, f"Cannot write coverage table: {e}")
            error(f"Cannot write coverage table: {e}")

        # Record SHA256 of coverage text for artifact
        coverage_sha256 = hashlib.sha256(coverage_text.encode("utf-8")).hexdigest()
    else:
        coverage_sha256 = ""

    # Write evidence artifact if --evidence-out is specified
    if evidence_out and step == "fix":
        artifact: FixEvidence

        # Check if base..tip is valid
        is_ancestor = tip_sha is not None and _git_out(repo, ["merge-base", "--is-ancestor", base, tip_sha])[0] == 0

        if not is_ancestor or changed_files is None or tip_sha is None or tip_show_failed:
            artifact = {
                "format": 1,
                "available": False,
                "reason": "git failure" if (changed_files is None or tip_show_failed) else "base not ancestor of tip",
            }
        else:
            # Build rows data: each outstanding-set id (fix:<unit>) -> list of {path, start, end}. Covered rows
            # and unknown rows both carry their resolved in-diff ranges: an unknown row can only pass the
            # already-done check (_verify_unknown_already_done) if its ranges are recorded here.
            rows_data: Dict[str, List[FixEvidenceRange]] = {}
            for row in doing_it_rows:
                if row.unit_id in fix_results and fix_results[row.unit_id].status in ("covered", "unknown"):
                    # Extract resolved paths and line ranges
                    structured_tokens = (
                        _doing_it_path_tokens(row.file_cell, changed_files) if row.file_cell else []
                    )
                    ranges: List[FixEvidenceRange] = []
                    for st in structured_tokens:
                        if st.status == "resolved" and st.resolved_path is not None and st.line_range is not None:
                            ranges.append({
                                "path": st.resolved_path,
                                "start": st.line_range[0],
                                "end": st.line_range[1],
                            })
                    if ranges:
                        rows_data[f"fix:{row.unit_id}"] = ranges

            # Hunks: the new (tip) side of -U0 diffs, as [start, count]. A missing count means 1; a pure
            # deletion has count 0 and covers its start line.
            hunks_data: Dict[str, List[List[int]]] = {}
            hunk_header_re = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
            for filepath in sorted(changed_files):
                rc, out = _git_out(repo, ["diff", "-U0", f"{base}..{tip_sha}", "--", filepath])
                if rc != 0:
                    continue
                hunks: List[List[int]] = []
                for line in out.split("\n"):
                    m = hunk_header_re.match(line)
                    if m:
                        count = int(m.group(2)) if m.group(2) is not None else 1
                        hunks.append([int(m.group(1)), count])
                if hunks:
                    hunks_data[filepath] = hunks

            artifact = {
                "format": 1,
                "available": True,
                "base": base,
                "tip": tip_sha,
                "changed_files": sorted(changed_files),
                "hunks": hunks_data,
                "base_line_counts": base_line_counts,
                "tip_line_counts": tip_line_counts,
                "commits": commits,
                "commit_paths": commit_paths,
                "rows": rows_data,
                "coverage_sha256": coverage_sha256,
            }

        # Write to temp file and rename
        try:
            temp_path = evidence_out.parent / f".{evidence_out.name}.tmp"
            temp_path.write_text(json.dumps(artifact, indent=2), encoding="utf-8")
            temp_path.replace(evidence_out)
        except OSError as e:
            if hand_finished:
                _write_unavailable_coverage(coverage_out, evidence_out, step, f"Cannot write evidence artifact: {e}")
            error(f"Cannot write evidence artifact: {e}")

    # Print output
    # "no step headings" belongs to a different command (plan coverage); it means the plan has no step headings.
    print(f"UNITS: {len(units)}" + (" (no step headings)" if len(units) == 0 else ""))
    for unit_id, status, evidence in results:
        print(f"{unit_id} | {status} | {evidence}")

    for unknown_id in unknown_declared:
        print(f"unknown-declared: {unknown_id}")

    sys.exit(0)


# --- Heal records (#380): the durable HEAL: line, scoped by source -------------------------------------
HEAL_SOURCES = ("check", "fix-now")
HEAL_PLAIN_STATES = frozenset({"started", "converged", "needs-human", "not-converged", "interrupted"})
HEAL_KEYS = frozenset({
    "id", "source", "state", "sha_before", "sha_after", "signature", "class", "tools_sha", "units",
    "review", "reasons", "fixed", "outstanding",
})
HEAL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
HEAL_TOOLS_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
HEAL_TRAILER_RE = re.compile(r"(?m)^Flow-Heal:[ \t]*(\S+)[ \t]*$")
HEAL_SCAN_RE = re.compile(r"(?m)^SCAN:[ \t]+(\S+)[ \t]+(pass|fail)\b")
HEAL_COMPLEXITY_RE = re.compile(r"(?m)^COMPLEXITY:[ \t]+(required|skipped)\b")


def parse_heal_record(text: str) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Parse the LAST `HEAL:` line of a heal record file into key=value tokens.

    Returns (fields, None) or (None, reason). A missing line, a token without `key=value`, an empty
    value, a duplicate key, or an unknown key fails closed.
    """
    last: Optional[str] = None
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("HEAL:"):
            last = stripped[len("HEAL:"):]
    if last is None:
        return None, "heal record has no HEAL: line"
    fields: Dict[str, str] = {}
    for token in last.split():
        key, sep, value = token.partition("=")
        if not sep or not key or not value:
            return None, f"malformed HEAL: token {token!r}"
        if key not in HEAL_KEYS:
            return None, f"unknown HEAL: key {key!r}"
        if key in fields:
            return None, f"duplicate HEAL: key {key!r}"
        fields[key] = value
    return fields, None


def _git_out(repo: str, args: List[str]) -> Tuple[int, str]:
    """Run `git -C repo <args>`; (returncode, stdout). Timeout or OS failure is (1, '')."""
    try:
        result = subprocess.run(
            ["git", "-C", repo] + args,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECS,
        )
    except (subprocess.TimeoutExpired, OSError):
        return 1, ""
    return result.returncode, result.stdout


def _heal_is_ancestor(repo: str, older: str, newer: str) -> bool:
    rc, _ = _git_out(repo, ["merge-base", "--is-ancestor", older, newer])
    return rc == 0


def _heal_single_commit_reason(repo: str, sha_before: str, sha_after: str, heal_id: str) -> Optional[str]:
    """sha_before..sha_after is exactly one commit, parented on sha_before, with the matching trailer."""
    rc, out = _git_out(repo, ["rev-list", f"{sha_before}..{sha_after}"])
    if rc != 0:
        return "cannot list sha_before..sha_after"
    commits = out.split()
    if len(commits) != 1:
        return f"heal range sha_before..sha_after has {len(commits)} commits, expected exactly one"
    rc, parents = _git_out(repo, ["log", "-1", "--format=%P", commits[0]])
    if rc != 0 or parents.split() != [sha_before]:
        return "heal commit's only parent is not sha_before"
    rc, body = _git_out(repo, ["log", "-1", "--format=%B", commits[0]])
    if rc != 0 or heal_id not in HEAL_TRAILER_RE.findall(body):
        return f"heal commit lacks a matching Flow-Heal: {heal_id} trailer"
    return None


def _safe_read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _heal_receipt_check_sha(path: Path) -> Optional[str]:
    """CHECK_SHA of a verify receipt, or None when the file or line is absent."""
    for line in _safe_read(path).split("\n"):
        m = re.match(r"^CHECK_SHA:[ \t]*([0-9a-f]{40})[ \t]*$", line)
        if m:
            return m.group(1)
    return None


def _heal_record_base(record_file: Path) -> Tuple[str, str]:
    """(`NN-step` stem, kind) for `<stem>.heal.md` or `<stem>.fixnow.md`; kind is '' otherwise."""
    name = record_file.name
    for suffix, kind in ((".heal.md", "check"), (".fixnow.md", "fix-now")):
        if name.endswith(suffix):
            return name[: -len(suffix)], kind
    return name, ""


def check_heal(record_file: Path, flow_dir: Path, repo: str) -> Optional[str]:
    """Validate one heal record file (`steps/*.heal.md` or `steps/*.fixnow.md`); None when OK.

    Rules are scoped by `source`: an unknown source, an unknown state, or a malformed line fails closed.
    """
    try:
        text = record_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        return f"cannot read heal record: {e}"
    fields, bad = parse_heal_record(text)
    if fields is None:
        return bad
    # Common rules
    for key in ("id", "source", "state", "sha_before"):
        if key not in fields:
            return f"HEAL: missing {key}"
    source = fields["source"]
    if source not in HEAL_SOURCES:
        return f"unknown HEAL source {source!r}"
    stem, kind = _heal_record_base(record_file)
    if kind and kind != source:
        return f"HEAL source={source} does not match record file {record_file.name}"
    state = fields["state"]
    if not (state in HEAL_PLAIN_STATES or (state.startswith("rejected:") and len(state) > len("rejected:"))):
        return f"unknown HEAL state {state!r}"
    heal_id = fields["id"]
    sha_before = fields["sha_before"]
    sha_after = fields.get("sha_after")
    if not HEAL_SHA_RE.match(sha_before):
        return "HEAL sha_before is not a 40-hex SHA"
    if sha_after is not None and not HEAL_SHA_RE.match(sha_after):
        return "HEAL sha_after is not a 40-hex SHA"
    converged = state == "converged"
    if converged and sha_after is None:
        return "converged HEAL has no sha_after"
    steps_dir = flow_dir / "steps"

    if source == "check":
        for key in ("signature", "class"):
            if key not in fields:
                return f"check HEAL: missing {key}"
        if fields["class"] not in ("lint", "test"):
            return f"check HEAL class {fields['class']!r} is not healable"
        if state != "interrupted":
            tools_sha = fields.get("tools_sha")
            if tools_sha is None or not HEAL_TOOLS_SHA_RE.match(tools_sha):
                return "check HEAL: missing or malformed tools_sha"
        recorded = _heal_receipt_check_sha(steps_dir / f"{stem}.md")
        if recorded is None:
            return "verify receipt for the heal has no CHECK_SHA"
        later_verify = (
            converged
            and sha_after is not None
            and recorded != sha_after
            and _heal_is_ancestor(repo, sha_after, recorded)
        )
        # For rejected states (non-converged), only sha_before is expected (no healing).
        # For converged states, sha_after is expected, or a later verify re-run.
        expected_shas = [sha_before] if not converged else ([sha_after] if sha_after else [])
        if recorded not in expected_shas and not later_verify:
            expected_desc = "sha_before" if not converged else "sha_after"
            return f"HEAL {expected_desc} does not equal the failing verify's CHECK_SHA"
        if converged and sha_after is not None:
            reason = _heal_single_commit_reason(repo, sha_before, sha_after, heal_id)
            if reason:
                return reason
            scans = HEAL_SCAN_RE.findall(text)
            if not any(p == "heal" and v == "pass" for p, v in scans):
                return "converged check HEAL has no `SCAN: heal pass` line"
            if not HEAL_COMPLEXITY_RE.search(text):
                return "converged check HEAL has no COMPLEXITY: line"
            healer_receipts = [
                p for p in sorted(steps_dir.glob(f"{stem}.heal-*.md")) if not p.name.endswith(".audit.md")
            ]
            if not any(
                any(line.strip() == f"HEAL_ID: {heal_id}" for line in _safe_read(p).split("\n"))
                for p in healer_receipts
            ):
                return "healer receipt missing for the converged heal"
        return None

    # source == "fix-now"
    units_raw = fields.get("units")
    if units_raw is None:
        return "fix-now HEAL: missing units"
    units = [u for u in units_raw.split(",") if u]
    if not units:
        return "fix-now HEAL: units is empty"
    if sha_after is not None and not _heal_is_ancestor(repo, sha_before, sha_after):
        return "fix-now HEAL sha_before is not an ancestor of sha_after"
    if not converged or sha_after is None:
        return None
    verify_receipts = sorted(steps_dir.glob("*-verify.md"))
    if not any(_heal_receipt_check_sha(p) == sha_after for p in verify_receipts):
        return "converged fix-now sha_after does not equal the CHECK_SHA of the following verify receipt"
    owning = [
        p for p in (sorted(steps_dir.glob("*-fix.md")) + sorted(steps_dir.glob("*-implement.md")))
        if parse_receipt_field(_safe_read(p), "Decision") == "OK"
    ]
    if not owning:
        return "re-spawned fix/implement receipt for fix-now is missing or not OK"
    scans = HEAL_SCAN_RE.findall(text)
    if not any(p == "fix-now" and v == "pass" for p, v in scans):
        return "converged fix-now HEAL has no `SCAN: fix-now pass` line"
    if not HEAL_COMPLEXITY_RE.search(text):
        return "converged fix-now HEAL has no COMPLEXITY: line"
    return _fixed_units_reason(steps_dir, units)


def _fixed_units_reason(steps_dir: Path, units: List[str]) -> Optional[str]:
    """A unit marked `fix-now: fixed` must not be uncovered/declared/unknown in the re-run's coverage table."""
    fixed: List[str] = []
    for outstanding in sorted(steps_dir.glob("*-ship.outstanding.md")):
        for line in _safe_read(outstanding).split("\n"):
            if "fix-now: fixed" not in line:
                continue
            for unit in units:
                if re.search(r"(?<![A-Za-z0-9_])" + re.escape(unit) + r"(?![A-Za-z0-9_])", line):
                    fixed.append(unit)
    if not fixed:
        return None
    coverage_files = sorted(steps_dir.glob("*-fix.coverage.txt")) + sorted(steps_dir.glob("*-implement.coverage.txt"))
    if not coverage_files:
        return "coverage table unavailable for fix-now units marked fixed"
    for cov in coverage_files:
        for line in _safe_read(cov).split("\n"):
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 2 and parts[0] in fixed and parts[1] in ("uncovered", "declared", "unknown"):
                return f"unit {parts[0]} marked fix-now: fixed but coverage shows {parts[1]}"
            if line.startswith("unknown-declared:") and line.split(":", 1)[1].strip() in fixed:
                return f"unit {line.split(':', 1)[1].strip()} marked fix-now: fixed but coverage shows unknown"
    return None


def _heal_records(flow_dir: Path) -> List[Tuple[Path, Optional[Dict[str, str]]]]:
    """Every heal record file under steps/ with its parsed last HEAL: line (None when unparseable)."""
    steps_dir = flow_dir / "steps"
    found: List[Tuple[Path, Optional[Dict[str, str]]]] = []
    for pattern in ("*.heal.md", "*.fixnow.md"):
        for path in sorted(steps_dir.glob(pattern)):
            fields, _ = parse_heal_record(_safe_read(path))
            found.append((path, fields))
    return found


def _flow_state(flow_dir: Path) -> Dict:
    try:
        data = json.loads((flow_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _flow_heal_commit_ids(flow_dir: Path, repo: Optional[str], branch: Optional[str]) -> Optional[List[str]]:
    """Heal ids from `Flow-Heal:` trailers in `bases[implement]..HEAD`; '' marks a matched commit with no id.

    Returns:
    - None when the range cannot be established (no repo, or no bases.implement): the git half is skipped,
      and callers should treat as "no commits to verify".
    - [] (empty list) when the range can be established but no commits with Flow-Heal trailers exist.
      Also returned when git fails (timeout/error), treating unknown state fail-closed.
    - List of ids found in Flow-Heal trailers.
    """
    if not repo:
        return None
    bases = _flow_state(flow_dir).get("bases")
    base = bases.get("implement") if isinstance(bases, dict) else None
    if not isinstance(base, str) or not re.match(r"^[0-9a-f]{7,40}$", base):
        return None
    rc, out = _git_out(repo, ["log", "--grep", "^Flow-Heal:", "--format=%B%x01", f"{base}..{branch or 'HEAD'}"])
    if rc != 0:
        # Git failed (timeout, OSError, or legitimate error); treat as unknown state (fail-closed).
        # Callers must treat this as potential commits requiring a gate.
        return []
    ids: List[str] = []
    for message in out.split("\x01"):
        if not message.strip():
            continue
        found = HEAL_TRAILER_RE.findall(message)
        ids.extend(found if found else [""])
    return ids


def check_verify_heal(receipt: str, flow_dir: Path, repo: Optional[str], branch: Optional[str]) -> Optional[str]:
    """Heal-aware checks for an OK verify receipt (#380); None when OK."""
    records = _heal_records(flow_dir)
    known_ids = {f["id"] for _, f in records if f and "id" in f}
    healed_id = _last_header_value(receipt, "HEALED")
    if healed_id is not None and healed_id not in known_ids:
        return f"verify receipt names HEALED: {healed_id} but no HEAL: record has that id"
    receipt_sha = _last_header_value(receipt, "CHECK_SHA")
    for _, fields in records:
        if not fields or fields.get("source") != "check" or fields.get("state") != "converged":
            continue
        sha_after = fields.get("sha_after")
        if (
            healed_id is None
            and repo
            and receipt_sha
            and sha_after
            and receipt_sha != sha_after
            and _heal_is_ancestor(repo, sha_after, receipt_sha)
        ):
            # A later verify re-run (Fix now, ship-routed) built on top of the converged heal: the heal's
            # own receipt was overwritten, so this one need not carry HEALED.
            continue
        if healed_id != fields.get("id"):
            return f"converged heal {fields.get('id')} has no verify receipt carrying HEALED: {fields.get('id')}"
        if receipt_sha != sha_after:
            return f"verify receipt CHECK_SHA does not equal sha_after of heal {fields.get('id')}"
    for cid in _flow_heal_commit_ids(flow_dir, repo, branch) or []:
        if cid not in known_ids:
            return f"Flow-Heal commit {cid or '(no id)'} has no HEAL: record"
    return None


def check_merge_heal(flow_dir: Path, repo: Optional[str], branch: Optional[str]) -> Optional[str]:
    """A healed run (any HEAL: record, healed: true, or a Flow-Heal: commit in range) needs a human gate_passed.

    _flow_heal_commit_ids returns None if range cannot be established (repo is None or invalid base).
    Returns [] if no commits found, or if git fails (unknown state). Returns list of ids if found.
    Only a non-empty list counts toward "healed" due to commits.
    """
    state = _flow_state(flow_dir)
    commit_ids = _flow_heal_commit_ids(flow_dir, repo, branch)
    healed = bool(_heal_records(flow_dir)) or state.get("healed") is True or bool(commit_ids)
    if healed and state.get("gate_passed") is not True:
        return "healed run merged without a human merge gate (gate_passed is not true)"
    return None


def main() -> None:
    """Main entry point."""
    # RUN_KEY reference for an OK implement/fix receipt (#346). Bound once here, set by either verdict path
    # (expect-model or standard), and printed before ARTIFACTS: ok.
    run_ref: Optional[RunRef] = None
    parser = argparse.ArgumentParser(
        description="Verify step receipts against on-disk artifacts"
    )
    parser.add_argument(
        "--step",
        required=False,
        choices=["plan", "review", "implement", "fix", "track", "verify", "ship", "merge", "assess", "heal"],
        help="Step name",
    )
    parser.add_argument("--receipt", required=False, help="Path to receipt file")
    since_group = parser.add_mutually_exclusive_group(required=False)
    since_group.add_argument("--since", help="ISO-8601 UTC timestamp")
    since_group.add_argument(
        "--since-from-log",
        action="store_true",
        dest="since_from_log",
        help="derive the bound from the newest --step begin|retry line in the flow's log.md",
    )
    parser.add_argument("--repo", help="Repo directory (for implement/fix)")
    parser.add_argument("--branch", help="Branch name (for implement/fix)")
    parser.add_argument("--base", help="Base SHA (for implement/fix)")
    parser.add_argument("--review-dir", help="Review directory (for fix)")
    parser.add_argument(
        "--main-worktree",
        help="Main worktree (for implement/fix): the check resolver falls back to it; absent = worktree only",
    )
    parser.add_argument(
        "--check-worktree",
        help="Step worktree (for implement/fix): the check resolves against it; absent = --repo",
    )
    parser.add_argument(
        "--flow-dir",
        help="Flow directory holding questions/ (plan/review); default: the receipt's grandparent when it sits in steps/",
    )
    parser.add_argument(
        "--escalation",
        action="store_true",
        help="Escalation mode: print ESCALATE line and exit 0",
    )
    parser.add_argument(
        "--stop-source",
        choices=["receipt", "validation", "audit"],
        help="Stop source for escalation mode",
    )
    parser.add_argument(
        "--escalations",
        type=int,
        help="Number of escalations so far",
    )
    parser.add_argument(
        "--failures",
        type=int,
        help="Number of failures so far",
    )
    parser.add_argument(
        "--implementer-model-state",
        choices=["unset", "sonnet"],
        help="Current implementer model state",
    )
    parser.add_argument(
        "--expect-model",
        help="Expected implementer model for OK receipts",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="Coverage mode: enumerate and classify plan units by coverage",
    )
    parser.add_argument(
        "--hand-finished",
        action="store_true",
        help="With --coverage: a human finished the step; ignore the receipt's OUTSTANDING lines and, on failure, write a reasoned STUB to --coverage-out",
    )
    parser.add_argument(
        "--plan",
        help="Plan file path (for coverage mode; for OK zero-units implement/fix receipts, the plan cross-check)",
    )
    parser.add_argument(
        "--coverage-out",
        help="Write coverage table to this path (implement and fix; requires --flow-dir; must be under its steps/)",
    )
    parser.add_argument(
        "--evidence-out",
        help="Write evidence artifact to this path (fix mode only; requires --flow-dir; must be under its steps/)",
    )
    parser.add_argument(
        "--assess-anchors",
        action="store_true",
        help="Print anchor verification status for fix: unknown items (read-only mode)",
    )
    parser.add_argument(
        "--match-outstanding-issue",
        action="store_true",
        help="Match an outstanding issue by FLOW_ID and item-id (read-only mode)",
    )
    parser.add_argument(
        "--flow-id",
        help="Flow ID for issue matching (with --match-outstanding-issue)",
    )
    parser.add_argument(
        "--item-id",
        help="Item ID for issue matching (with --match-outstanding-issue)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit for issue search (with --match-outstanding-issue)",
    )
    parser.add_argument(
        "--outstanding-set",
        action="store_true",
        help="Derive and print the outstanding set from flow_dir",
    )
    parser.add_argument(
        "--outstanding-gate",
        action="store_true",
        help="Check that all outstanding items have valid dispositions",
    )
    parser.add_argument(
        "--ledger-close",
        action="store_true",
        help="Compute and print the ship-time close list for pending ledger records",
    )

    args = parser.parse_args()

    # Validate that --step and --receipt are conditionally required
    if args.outstanding_set:
        # --outstanding-set mode: needs --flow-dir but not --step or --receipt
        if not args.flow_dir:
            error("--outstanding-set requires --flow-dir")
    elif args.outstanding_gate:
        # --outstanding-gate mode: needs --flow-dir and --receipt, but --step is implicit (assess)
        if not args.flow_dir:
            error("--outstanding-gate requires --flow-dir")
        if not args.receipt:
            error("--outstanding-gate requires --receipt")
    elif args.ledger_close:
        # --ledger-close mode: needs --flow-dir only
        if not args.flow_dir:
            error("--ledger-close requires --flow-dir")
    elif args.assess_anchors:
        # --assess-anchors mode: needs --flow-dir only (no --step, no --receipt)
        if not args.flow_dir:
            error("--assess-anchors requires --flow-dir")
    elif args.match_outstanding_issue:
        # --match-outstanding-issue mode: reads stdin; needs only --flow-id, --item-id and --limit
        pass
    else:
        # Standard modes: need both --step and --receipt
        if not args.step:
            error("--step is required")
        if not args.receipt:
            error("--receipt is required")

    # Handle --outstanding-set mode (read-only, no receipt required)
    if args.outstanding_set:
        flow_dir = Path(args.flow_dir)
        if not flow_dir.is_dir():
            error(f"Flow directory not found: {args.flow_dir}")
        items, error_reason = derive_outstanding_set(flow_dir)
        if error_reason:
            print(error_reason, file=sys.stderr)
            sys.exit(2)
        print(f"ITEMS: {len(items)}")
        for item in items:
            print(f"{item.id} | {item.provenance} | {item.coverage} | {item.reason}")
        sys.exit(0)

    # Handle --outstanding-gate mode
    if args.outstanding_gate:
        flow_dir = Path(args.flow_dir)
        if not flow_dir.is_dir():
            error(f"Flow directory not found: {args.flow_dir}")

        outstanding_gate(flow_dir, Path(args.receipt))
        sys.exit(0)

    # Handle --ledger-close mode (Step 5c)
    if args.ledger_close:
        flow_dir = Path(args.flow_dir)
        if not flow_dir.is_dir():
            error(f"Flow directory not found: {args.flow_dir}")

        # Load ledger
        ledger_load = load_ledger(flow_dir)
        if isinstance(ledger_load, LedgerUnreadable):
            print(REASON_LEDGER_UNREADABLE.format(detail=ledger_load.detail))
            sys.exit(1)

        records: Tuple[LedgerRecord, ...] = ()
        if isinstance(ledger_load, LedgerRecords):
            records = ledger_load.records

        # Find all pending direction and question records
        pending_items: List[Tuple[int, str, str]] = []  # (seq, kind_to_close, relpath)
        undisposed_items: List[Tuple[int, str]] = []  # (seq, kind) for items with no receipt proof
        records_by_seq = {r.seq: r for r in records}

        for record in records:
            if record.status != "pending":
                continue

            # Get effective kind (D6: resolve full correction chain)
            effective_kind = _resolve_correction_chain(record, records_by_seq)
            if effective_kind is None:
                # Chain is orphaned; skip this record
                continue

            if effective_kind == "parked":
                # A pending `parked` record needs no receipt proof: it is closed as parked.
                pending_items.append((record.seq, effective_kind, ""))
                continue

            if effective_kind not in ("direction", "question"):
                continue

            # D10: Find the newest live receipt that lists this seq (no fallback)
            steps_dir = flow_dir / "steps"
            relpath: Optional[str] = None
            archive_re = re.compile(r"\.a\d*\.md$")

            if steps_dir.exists():
                # Check all step receipts in order, skipping archived ones
                for step_file in sorted(steps_dir.glob("*.md")):
                    # D10: Skip archived receipts (matching `.a\d*.md$`) and coverage files
                    if archive_re.search(step_file.name) or step_file.name.endswith(".cover.txt"):
                        continue
                    try:
                        receipt_text = step_file.read_text(encoding="utf-8")
                        addressed = parse_addressed(receipt_text)
                        if isinstance(addressed, AddressedSeqs) and record.seq in addressed.seqs:
                            relpath = f"steps/{step_file.name}"
                            # Keep checking to find the newest one
                    except (OSError, UnicodeDecodeError):
                        pass

            # D10: Only add if we found a receipt proof, else report as undisposed
            if relpath is not None:
                pending_items.append((record.seq, effective_kind, relpath))
            else:
                # Finding 8: Report pending items with no receipt proof
                undisposed_items.append((record.seq, effective_kind))

        # Check for unanswered questions
        for seq, kind, _ in pending_items:
            if kind == "question":
                # Look for an answer (D8: use word-bounded regex and require answer seq > question seq)
                answered = False
                for record in records:
                    if record.kind == "answer" and record.status != "superseded":
                        # D8: Require answer seq > question seq
                        if record.seq > seq:
                            # Check if this answer covers the question using word-bounded regex
                            if record.text:
                                # Use word-bounded search for the seq reference
                                pattern = r"\bseq " + re.escape(str(seq)) + r"\b"
                                if re.search(pattern, record.text):
                                    answered = True
                                    break

                if not answered:
                    # Print the stop reason.
                    print(REASON_QUESTION_UNANSWERED.format(n=seq))
                    sys.exit(1)

        # Finding 8: Report undisposed items (pending with no receipt proof)
        if undisposed_items:
            for seq, kind in undisposed_items:
                print(f"UNDISPOSED: {seq} {kind} no-receipt-proof")
            sys.exit(1)

        # Print CLOSE list
        for seq, kind, relpath in pending_items:
            if kind == "parked":
                print(f"CLOSE: {seq} parked")
            else:
                print(f"CLOSE: {seq} addressed {relpath}")

        # Handle parked items
        for record in records:
            if record.kind == "parked" and record.status == "pending":
                # Find disposition for this parked item
                # The assess gate handles these separately.
                pass

        print(f"CLOSE_COUNT: {len(pending_items)}")
        sys.exit(0)

    # Handle --assess-anchors mode (read-only, fix only; needs only --flow-dir)
    if args.assess_anchors:
        if args.step is not None and args.step != "fix":
            error("--assess-anchors only supported for fix step")
        assess_anchors_mode(Path(args.flow_dir))

    # Handle --match-outstanding-issue mode (read-only; no receipt)
    if args.match_outstanding_issue:
        if not args.flow_id:
            error("--match-outstanding-issue requires --flow-id")
        if not args.item_id:
            error("--match-outstanding-issue requires --item-id")
        if not args.limit:
            error("--match-outstanding-issue requires --limit")
        match_outstanding_issue_mode(args.flow_id, args.item_id, args.limit)

    # Read receipt file for standard modes
    receipt_file = Path(args.receipt)
    hand_finished_coverage = bool(args.coverage and args.hand_finished)
    if not receipt_file.exists() and not hand_finished_coverage:
        error(f"Receipt file not found: {args.receipt}")

    # coverage_mode treats a missing receipt as empty text (hand-finished mode never reads OUTSTANDING)
    # Hand-finished coverage never reads the receipt (its OUTSTANDING lines are ignored), so an unreadable
    # receipt cannot block the table.
    receipt = "" if hand_finished_coverage or not receipt_file.exists() else read_file(receipt_file)

    # Handle --coverage mode (read-only, no --since required)
    if args.coverage:
        if args.hand_finished and not args.coverage_out:
            error("--hand-finished requires --coverage-out")
        coverage_out = Path(args.coverage_out) if args.coverage_out else None
        evidence_out = Path(args.evidence_out) if args.evidence_out else None
        if (args.coverage_out or args.evidence_out) and not args.flow_dir:
            error("--coverage-out and --evidence-out require --flow-dir (the artifacts live under its steps/)")
        # The fix artifacts are read back by assess and the outstanding gate from <flow_dir>/steps/ only
        flow_steps_dir = (Path(args.flow_dir) / "steps").resolve() if args.flow_dir else None
        for flag, out_path in (("--coverage-out", coverage_out), ("--evidence-out", evidence_out)):
            if out_path is None or flow_steps_dir is None:
                continue
            try:
                out_path.resolve().relative_to(flow_steps_dir)
            except ValueError:
                msg = f"{flag} must be under {flow_steps_dir} when --flow-dir is given: {out_path}"
                # --coverage-out is validated first, so by now it is a safe target for the STUB. The invalid
                # evidence path itself is never written.
                if args.hand_finished and flag == "--evidence-out":
                    _write_unavailable_coverage(coverage_out, None, args.step or "", msg)
                error(msg)
        # Hand-finished: once the --coverage-out containment check has passed, every exit 2 writes the reasoned STUB
        def _coverage_fail(msg: str) -> NoReturn:
            if args.hand_finished:
                _write_unavailable_coverage(coverage_out, evidence_out, args.step or "", msg)
            error(msg)

        if not args.plan:
            _coverage_fail("--coverage requires --plan")
        if args.step not in ["implement", "fix"]:
            _coverage_fail("--coverage only supported for implement/fix steps")
        if not all([args.repo, args.branch, args.base]):
            _coverage_fail("--coverage requires --repo, --branch, --base")
        # Refs are validated once here: a ref starting with '-' would be read by git as an option
        for ref in (args.branch, args.base):
            if ref.startswith("-"):
                _coverage_fail(f"invalid ref (must not start with '-'): {ref}")
        coverage_mode(args.step, args.plan, args.receipt, args.repo, args.branch, args.base,
                      coverage_out=coverage_out, evidence_out=evidence_out,
                      hand_finished=bool(args.hand_finished))

    # Handle --escalation mode (check before any --since requirement)
    if args.escalation:
        # Check if receipt has a decision of OK
        decision = parse_receipt_field(receipt, "Decision")
        if decision == "OK":
            print("ESCALATE: none receipt-ok")
            sys.exit(0)

        # For non-implement/fix steps, print none and exit 0
        if args.step not in ["implement", "fix"]:
            print(f"ESCALATE: none step-{args.step}")
            sys.exit(0)

        # For implement/fix steps, validate required arguments
        if not args.stop_source:
            error("--escalation requires --stop-source")
        if args.escalations is None:
            error("--escalation requires --escalations")
        if args.failures is None:
            error("--escalation requires --failures")

        # Validate stop_source value
        if args.stop_source not in ["receipt", "validation", "audit"]:
            error(f"unknown --stop-source value: {args.stop_source}")

        # Default --implementer-model-state to 'unset' if missing
        implementer_model_state = args.implementer_model_state or "unset"

        # Parse receipt fields
        failure_class = parse_receipt_field(receipt, "FAILURE_CLASS")
        turns_exhausted = parse_receipt_field(receipt, "TURNS_EXHAUSTED")
        # Treat missing IMPLEMENTER_MODEL as haiku (pre-feature attempts ran Haiku)
        implementer_model = parse_receipt_field(receipt, "IMPLEMENTER_MODEL") or "haiku"

        # Determine if it's a failure
        if not failure_class:
            print("ESCALATE: none not-failed")
            sys.exit(0)

        # cwd-drift is never escalation-eligible
        if failure_class == "cwd-drift":
            print("ESCALATE: none cwd-drift")
            sys.exit(0)

        # Check auto path eligibility (all 7 conditions)
        auto_eligible = (
            args.stop_source == "receipt"
            and failure_class == "implementer-shortfall"
            and turns_exhausted == "no"
            and implementer_model == "haiku"
            and implementer_model_state == "unset"
            and args.escalations == 0
            and args.failures < 2
        )

        if auto_eligible:
            print("ESCALATE: auto sonnet")
            sys.exit(0)

        # Check manual path eligibility (once-per-step: escalations must be 0)
        if args.escalations == 0 and args.failures < 2 and implementer_model == "haiku":
            # Manual escalation applicable, determine reason
            if args.stop_source != "receipt":
                print(f"ESCALATE: manual sonnet stop-source {args.stop_source}")
                sys.exit(0)
            elif failure_class != "implementer-shortfall":
                print("ESCALATE: manual sonnet class-other")
                sys.exit(0)
            elif turns_exhausted != "no":
                # Determine reason for turns being exhausted/unknown/absent
                if turns_exhausted == "yes":
                    reason = "turns-yes"
                elif turns_exhausted == "unknown":
                    reason = "turns-unknown"
                else:
                    reason = "turns-absent"
                print(f"ESCALATE: manual sonnet {reason}")
                sys.exit(0)
            elif implementer_model_state != "unset" or args.escalations > 0:
                # Go to none path instead
                pass
            else:
                print("ESCALATE: manual sonnet")
                sys.exit(0)

        # None path
        none_reason: Optional[str] = None
        if args.escalations is not None and args.escalations >= 1:
            none_reason = "escalations-spent"
        elif args.failures is not None and args.failures >= 2:
            none_reason = "failures-at-cap"
        elif implementer_model not in [None, "haiku"]:
            none_reason = "model-not-haiku"

        if none_reason:
            print(f"ESCALATE: none {none_reason}")
        else:
            print("ESCALATE: none")
        sys.exit(0)

    # Handle --expect-model mode (does not require --since)
    if args.expect_model:
        # Expect-model mode for implement/fix on OK receipts
        if args.step not in ["implement", "fix"]:
            error("--expect-model only supported for implement/fix steps")

        # Check for deviation
        if scan_for_deviation(receipt):
            print("Reason: receipt admits deviation")
            sys.exit(1)

        # Parse receipt fields
        receipt_impl_model = parse_receipt_field(receipt, "IMPLEMENTER_MODEL")

        # Rule 8: For escalated receipts (escalations > 0), validate model match is required
        if args.escalations is not None and args.escalations > 0:
            if receipt_impl_model != args.expect_model:
                print(f"implementer model mismatch: escalated receipt expected {args.expect_model}, got {receipt_impl_model}")
                sys.exit(1)
        else:
            # Check model match (standard case)
            if receipt_impl_model != args.expect_model:
                print(f"implementer model mismatch (expected {args.expect_model}, receipt {receipt_impl_model})")
                sys.exit(1)

        # Check discarded files (requires both repo and branch)
        if args.repo and args.branch:
            discarded_files = parse_discarded_files_block(receipt)
            if discarded_files:
                discarded_error = check_discarded_files(args.repo, args.branch, discarded_files)
                if discarded_error:
                    print(discarded_error)
                    sys.exit(1)

        # For expect-model mode: fall through to OUTSTANDING and ROUND 1 checks (NY1)
        # These checks are run after expect-model validation, same as standard verification
        decision = parse_receipt_field(receipt, "Decision")
        if args.step in ["implement", "fix"] and decision != "FAILED":
            undecided = _undecided_reason(receipt)
            if undecided:
                print(f"Reason: {undecided}")
                sys.exit(1)
        if decision == "OK" and args.step in ["implement", "fix"]:
            # Check for OUTSTANDING: line using shared helper (F2)
            try:
                valid_items, has_none, has_items = iter_outstanding_lines(receipt)
                if not (has_none or has_items):
                    # No OUTSTANDING: line found at all
                    print("Reason: receipt missing OUTSTANDING")
                    sys.exit(1)
                # F11: Reject [verifier] provenance in producer receipts
                for item in valid_items:
                    if item.provenance == "verifier":
                        print(f"Reason: outstanding item {item.unit_id} has [verifier] provenance (derive-only)")
                        sys.exit(1)
            except ValueError:
                # iter_outstanding_lines raises on malformed blocks
                print("Reason: receipt missing OUTSTANDING (malformed)")
                sys.exit(1)
            # ROUND 1 section header (#341, item 5). Only OK receipts: a FAILED receipt keeps its real stop reason.
            if not ROUND1_HEADER_RE.search(receipt):
                print("Reason: receipt missing ROUND 1 section header")
                sys.exit(1)
            # Parse and validate RUN_KEY (#346), called right after ROUND 1 check
            run_ref = _parse_run_ref(receipt)
            if run_ref.status == "invalid":
                print(f"Reason: {run_ref.reason}")
                sys.exit(1)
            # The check gate (#338) applies to escalated re-runs too. It cannot run without the repo and
            # branch it resolves and compares against, so a missing pair is a usage error, not a skip.
            if not (args.repo and args.branch):
                error("escalated re-run check gate requires --repo and --branch")
            gate_reason = _check_gate_reason(
                receipt, args.repo, args.branch, args.main_worktree, args.check_worktree
            )
            if gate_reason:
                print(f"Reason: {gate_reason}")
                sys.exit(1)
            # Print RUN_KEY_SOURCE before ARTIFACTS: ok
            if run_ref.status == "present":
                print("RUN_KEY_SOURCE: receipt")
                print(f"RUN_KEY: {run_ref.key}")
            elif run_ref.status == "grandfathered":
                print("RUN_KEY_SOURCE: locate-fallback")
                print("receipt has no RECEIPT_CONTRACT line", file=sys.stderr)

        print("ARTIFACTS: ok")
        sys.exit(0)

    # Assess receipts are checked against the derived set, not a --since window.
    if args.step == "assess":
        assess_flow_dir = resolve_flow_dir(args.flow_dir, receipt_file)
        if assess_flow_dir is None:
            error("--step assess requires --flow-dir (or a receipt under FLOW_DIR/steps/)")
        assess_reason = check_assess(receipt_file, assess_flow_dir)
        if assess_reason:
            print(f"Reason: {assess_reason}")
            sys.exit(1)
        print("ARTIFACTS: ok")
        sys.exit(0)

    # Heal-record mode (#380): --receipt is the heal record (steps/*.heal.md or steps/*.fixnow.md); no
    # begin/retry line exists for a heal, so no --since is needed.
    if args.step == "heal":
        heal_flow_dir = resolve_flow_dir(args.flow_dir, receipt_file)
        if heal_flow_dir is None:
            error("--step heal needs --flow-dir (or a record under steps/)")
        if not args.repo:
            error("--step heal requires --repo")
        heal_reason = check_heal(receipt_file, heal_flow_dir, args.repo)
        if heal_reason:
            print(f"Reason: {heal_reason}")
            sys.exit(1)
        print("ARTIFACTS: ok")
        sys.exit(0)

    # Standard artifact verification mode
    if args.since is None and not args.since_from_log:
        error("--since or --since-from-log required for standard verification")

    if args.since_from_log:
        # Bound from code, never from the model: exit 2 on a bad flow dir, exit 1 on a missing or
        # malformed begin/retry line.
        flow_dir_arg = resolve_flow_dir(args.flow_dir, Path(args.receipt))
        if flow_dir_arg is None:
            error("--since-from-log needs --flow-dir (or a receipt under steps/)")
        try:
            flow_dir_real = flow_log.validate_flow_dir(str(flow_dir_arg))
        except flow_log.FlowLogError as e:
            error(f"--since-from-log: {e}")
        # Reason lines go to stdout as the verdict; error() (stderr, exit 2) is reserved for bad arguments.
        try:
            log_ts, window_cut = flow_log.newest_attempt_start_detail(flow_dir_real / "log.md", args.step)
        except flow_log.MalformedLineError as e:
            print(f"Reason: malformed begin or retry line for {args.step} ({e})")
            sys.exit(1)
        except flow_log.FlowLogError as e:
            print(f"Reason: cannot read begin or retry line for {args.step} ({e})")
            sys.exit(1)
        if log_ts is None and window_cut:
            print(f"Reason: no begin or retry line for {args.step} in the readable tail of log.md "
                  f"(only the last {flow_log.LOG_READ_CAP_BYTES} bytes of log.md were read; an older line may exist)")
            sys.exit(1)
        if log_ts is None:
            print(f"Reason: no begin or retry line for {args.step}")
            sys.exit(1)
        since_ts = flow_log.parse_iso8601(log_ts)
    else:
        # Parse --since once; bad value exits with code 2
        try:
            since_ts = _parse_iso8601(args.since)
        except ValueError as e:
            error(str(e))

    if scan_for_deviation(receipt):
        print("Reason: receipt admits deviation")
        sys.exit(1)

    # Check for FAILED decision and return its reason
    decision = parse_receipt_field(receipt, "Decision")
    if decision == "FAILED":
        # Try "REASON:" (uppercase) first, then "Reason:" (title case)
        failed_reason = parse_receipt_field(receipt, "REASON") or parse_receipt_field(receipt, "Reason")
        if failed_reason:
            print(f"Reason: {failed_reason}")
        else:
            print("Reason: receipt is FAILED but has no reason")
        sys.exit(1)

    # An implement/fix receipt whose Decision is not readable in the header block is rejected, never skipped (#338).
    if args.step in ["implement", "fix"]:
        undecided = _undecided_reason(receipt)
        if undecided:
            print(f"Reason: {undecided}")
            sys.exit(1)

    # Validate OUTSTANDING: line and ROUND 1 header for implement/fix OK receipts
    if decision == "OK" and args.step in ["implement", "fix"]:
        # Check for OUTSTANDING: line using shared helper (F2)
        try:
            valid_items, has_none, has_items = iter_outstanding_lines(receipt)
            if not (has_none or has_items):
                # No OUTSTANDING: line found at all
                print("Reason: receipt missing OUTSTANDING")
                sys.exit(1)
        except ValueError:
            # iter_outstanding_lines raises on malformed blocks
            print("Reason: receipt missing OUTSTANDING (malformed)")
            sys.exit(1)
        # ROUND 1 section header (#341, item 5). Only OK receipts: a FAILED receipt keeps its real stop reason.
        if not ROUND1_HEADER_RE.search(receipt):
            print("Reason: receipt missing ROUND 1 section header")
            sys.exit(1)
        # Parse and validate RUN_KEY (#346), called right after ROUND 1 check
        run_ref = _parse_run_ref(receipt)
        if run_ref.status == "invalid":
            print(f"Reason: {run_ref.reason}")
            sys.exit(1)

    # Home directory for artifact roots
    home = Path.home().resolve()

    # Step-specific checks
    step_error: Optional[str] = None

    step_flow_dir = resolve_flow_dir(args.flow_dir, receipt_file)

    if args.step == "plan":
        step_error = check_plan(receipt_file, since_ts, home, step_flow_dir)
    elif args.step == "review":
        step_error = check_review(receipt_file, since_ts, home, step_flow_dir)
    elif args.step == "implement":
        plan_arg = Path(args.plan) if args.plan else None
        if not all([args.repo, args.branch, args.base]):
            error("--repo, --branch, --base required for implement")
        # Validate base as hex SHA (7-40 chars)
        if not re.match(r"^[0-9a-f]{7,40}$", args.base):
            error(f"Invalid base SHA: {args.base}")
        step_error = check_implement(
            receipt_file, args.repo, args.branch, args.base, args.main_worktree,
            args.check_worktree, step_flow_dir, plan_path=plan_arg,
        )
    elif args.step == "fix":
        plan_arg = Path(args.plan) if args.plan else None
        if not all([args.repo, args.branch, args.base, args.review_dir]):
            error("--repo, --branch, --base, --review-dir required for fix")
        # Validate base as hex SHA (7-40 chars)
        if not re.match(r"^[0-9a-f]{7,40}$", args.base):
            error(f"Invalid base SHA: {args.base}")
        step_error = check_fix(
            receipt_file, args.repo, args.branch, args.base, args.review_dir, home,
            args.main_worktree, args.check_worktree, plan_path=plan_arg,
        )
    elif args.step == "verify":
        # Heal-aware checks need the flow dir; without one there is nothing to read.
        if step_flow_dir is not None:
            step_error = check_verify_heal(receipt, step_flow_dir, args.repo, args.branch)
    elif args.step == "merge":
        if step_flow_dir is not None:
            step_error = check_merge_heal(step_flow_dir, args.repo, args.branch)
    elif args.step in ["track", "ship"]:
        # No artifact checks
        step_error = None

    if step_error:
        print(f"Reason: {step_error}")
        sys.exit(1)

    # Print RUN_KEY_SOURCE before ARTIFACTS: ok (implement/fix OK receipts only)
    if run_ref is not None:
        if run_ref.status == "present":
            print("RUN_KEY_SOURCE: receipt")
            print(f"RUN_KEY: {run_ref.key}")
        elif run_ref.status == "grandfathered":
            print("RUN_KEY_SOURCE: locate-fallback")
            print("receipt has no RECEIPT_CONTRACT line", file=sys.stderr)

    print("ARTIFACTS: ok")
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        error(f"Unexpected error: {e}")
