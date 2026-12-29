"""
Shared types for Flow v3. Cross-module types live here so that modules built separately agree.

Model outputs stay plain dicts (validated against scripts/flow3/schemas.py). The dataclasses here are
the driver's own vocabulary: calls, checks, failures, stops, stage results, and the state machine.
"""

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Literal, Mapping, Optional, Tuple

# The stages a flow moves through, in order. "merge_gate" is the human gate; "done" is terminal.
STAGES: Tuple[str, ...] = (
    "worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge_gate", "merge", "merge_repair",
    "done",
)

# Failure classes: the rows of the table in PLAN.md section 5.
FAILURE_CLASSES: Tuple[str, ...] = (
    "limit", "transient", "schema", "environment", "base-stale", "check-flaky", "check-work",
    "unit-shortfall", "denied", "cleanup", "protected",
)

# Stop classes: what stop.json may carry. A failure class maps to the stop class in STOP_FOR.
STOP_CLASSES: Tuple[str, ...] = (
    "limit", "runner", "environment", "conflict", "check", "implement", "permission", "protected",
    "base-red", "budget", "merge-contended", "merge", "dependency", "config", "human", "held", "split",
    "not_fit",
)

# The most failing test names a stop stores (the names shown on the card and in the inbox are cut from these).
MAX_FAILING_TESTS = 10

# What a failure class becomes once its heal budget is spent. "check-flaky" and "cleanup" never stop.
STOP_FOR: Dict[str, str] = {
    "limit": "limit",
    "transient": "runner",
    "schema": "runner",
    "environment": "environment",
    "base-stale": "conflict",
    "check-work": "check",
    "unit-shortfall": "implement",
    "denied": "permission",
    "protected": "protected",
}

# Question kinds (PLAN.md section 6).
QUESTION_KINDS: Tuple[str, ...] = ("purpose", "architecture", "behaviour", "risk", "detail", "fact")
# Kinds that always go to the human unless a principle may decide them (see questions.py).
HUMAN_KINDS: Tuple[str, ...] = ("purpose", "architecture", "behaviour", "risk")
# Who answered a question.
ANSWER_SOURCES: Tuple[str, ...] = ("human", "principle", "assumed", "fact", "driver", "epic", "consensus", "reused")
AnswerSource = Literal["human", "principle", "assumed", "fact", "driver", "epic", "consensus", "reused"]
# The sources that carry the id of the earlier answer they took: an epic ruling, or an earlier question in this flow.
RULING_SOURCES: Tuple[str, ...] = ("epic", "reused")
# Where a fact was settled: "" (not a fact, or a decision file from before this field existed), or
# the source a fact scout may name.
SETTLED_FROM: Tuple[str, ...] = ("", "repo", "ticket_body", "comment", "plan")
# How the driver settled a question without the human, when it did so on stakes (#1117): "" or "low_stakes".
SETTLED_HOW: Tuple[str, ...] = ("", "low_stakes")
SettledFrom = Literal["", "repo", "ticket_body", "comment", "plan"]

FLOW_STATUSES: Tuple[str, ...] = ("running", "waiting_human", "merge_gate", "stopped", "done")

# The error stages a resume writes before it knows whether it will run: a refusal, and a failed --commit.
REFUSED_STAGE = "resume_refused"
COMMIT_FAILED_STAGE = "resume_commit"


def resume_bookkeeping(ev: Mapping[str, Any]) -> bool:
    """A row a resume writes before it knows whether it will run: the driver_start pin, and a refusal or a failed
    commit. The dead driver's last real event is the last row that is not one of these. The engine (dead-driver
    record) and ticket_metrics (the active/idle split) both use this one predicate. Callers that ask "is this the
    driver's own work?" use `not_driver_activity`, which also covers the human_answer row."""
    if ev.get("kind") == "driver_start":
        return True
    return ev.get("kind") == "error" and ev.get("stage") in (REFUSED_STAGE, COMMIT_FAILED_STAGE)


# The event a human CLI command writes when it answers a flow (#1130): a full reply, resume, release,
# commit-resume, merge or send-back. Automatic resumes never write it.
HUMAN_ANSWER = "human_answer"


def not_driver_activity(ev: Mapping[str, Any]) -> bool:
    """A row that is not the driver's own work: resume bookkeeping, or a human_answer written by a human command
    before the drive. The dead-driver record and ticket_metrics skip these."""
    return resume_bookkeeping(ev) or ev.get("kind") == HUMAN_ANSWER


class FlowStop(Exception):
    """
    A hard stop. It cannot be constructed without a known class and a non-empty reason, so a stop with
    no recorded reason cannot exist (PLAN.md section 5).

    `resumable` is set by the code that raises the stop, never read from the text. It is True only when
    the stop is about the run (a usage limit, the budget, a killed process, the environment), so a resume
    can succeed without changing the call. Every other stop is about one call: a resume would repeat it.
    """

    def __init__(self, cls: str, reason: str, evidence: Optional[str] = None,
                 tried: Optional[List[str]] = None, resumable: bool = False,
                 failing_tests: Optional[List[str]] = None) -> None:
        if cls not in STOP_CLASSES:
            raise ValueError(f"unknown stop class: {cls!r}")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("a stop requires a non-empty reason")
        super().__init__(f"{cls}: {reason}")
        self.cls = cls
        self.reason = reason.strip()
        self.evidence = evidence
        self.tried: List[str] = list(tried or [])
        self.resumable = bool(resumable)
        # The failing test names (as the check output printed them; not necessarily file paths), at most MAX_FAILING_TESTS.
        self.failing_tests: List[str] = list(failing_tests or [])[:MAX_FAILING_TESTS]
        # Set by heal.call: what the stopped call used before it stopped.
        self.turns = 0
        self.cost_usd = 0.0
        # Set by heal.call on a `limit` stop: when the limit resets (epoch seconds), None when unknown.
        self.resets_at: Optional[float] = None


# Why an expert did not answer a rebuttal round. plan.py stores one of these codes on the round; the card and
# the plan report show the plain words in ABSENT_TEXT. The codes are the only contract between the two modules.
AbsentCode = Literal["cap", "roster", "prompt", "call", "no-positions", "no-output", "withdrawn"]
ABSENT_CAP: AbsentCode = "cap"  # the rebuttal call cap was reached; no call was made (a skip)
ABSENT_ROSTER: AbsentCode = "roster"  # the expert is not in the plan roster; no call was made (a skip)
ABSENT_PROMPT: AbsentCode = "prompt"  # the request could not be built; no call was made (a skip)
ABSENT_CALL: AbsentCode = "call"  # the call stopped or raised; no reply was received
ABSENT_NO_POSITIONS: AbsentCode = "no-positions"  # a reply came back with no usable position
ABSENT_NO_OUTPUT: AbsentCode = "no-output"  # a reply came back with no usable output
ABSENT_WITHDRAWN: AbsentCode = "withdrawn"  # the expert withdrew its earlier view after reading the others
# The codes for an expert that was never called. Only these are skips.
ABSENT_SKIPS: FrozenSet[AbsentCode] = frozenset({ABSENT_CAP, ABSENT_ROSTER, ABSENT_PROMPT})
ABSENT_UNKNOWN_TEXT = "its reply could not be used"
ABSENT_TEXT: Dict[AbsentCode, str] = {
    ABSENT_CAP: "the call limit was reached",
    ABSENT_ROSTER: "it was not on this plan's panel",
    ABSENT_PROMPT: "its request could not be prepared",
    ABSENT_CALL: "its call failed, so no reply was received",
    ABSENT_NO_POSITIONS: "its reply held no usable position",
    ABSENT_NO_OUTPUT: "its reply held no usable output",
    ABSENT_WITHDRAWN: "withdrew their earlier view after reading the other experts",
}
ABSENT_CODES: FrozenSet[AbsentCode] = frozenset(ABSENT_TEXT)


def absent_code(value: object) -> Optional[AbsentCode]:
    """The absence code `value` is (exactly one of ABSENT_CODES), or None for anything else."""
    for code in ABSENT_CODES:
        if value == code:
            return code
    return None


def absent_text(code: object) -> str:
    """The plain words for an absence code: "" for no code, and the reply wording for a code it does not know."""
    if not code:
        return ""
    known = absent_code(code)
    if known is None:
        return ABSENT_UNKNOWN_TEXT
    return ABSENT_TEXT[known]


@dataclass(frozen=True)
class CallSpec:
    """One headless model call. `role` selects the model and limits from config unless overridden."""

    role: str
    prompt: str
    schema: Dict[str, Any]
    cwd: Path
    model: Optional[str] = None
    # Built-in tools made available (--tools). Empty means none.
    tools: Tuple[str, ...] = ()
    # Permission allowlist patterns (--allowedTools), e.g. "Edit", "Bash(git status:*)".
    allowed_tools: Tuple[str, ...] = ()
    resume_session: Optional[str] = None
    max_turns: Optional[int] = None
    timeout_secs: Optional[int] = None
    # True when the call may change files. Decides how running out of turns is classified.
    writes: bool = False
    # Free-form label recorded with the call (unit id, reviewer name, ...).
    label: str = ""


@dataclass(frozen=True)
class CallResult:
    """What one launch of `claude` produced. `ok` means a schema-valid structured output came back."""

    ok: bool
    role: str
    model: str
    output: Optional[Dict[str, Any]] = None
    session_id: Optional[str] = None
    exit_code: int = 0
    subtype: str = ""
    is_error: bool = False
    terminal_reason: str = ""
    api_error_status: Optional[int] = None
    num_turns: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0
    permission_denials: Tuple[Dict[str, Any], ...] = ()
    rate_limit: Optional[Dict[str, Any]] = None
    result_text: str = ""
    stderr: str = ""
    timed_out: bool = False
    # True when stdout held a parseable event array with a result event.
    parsed: bool = False
    schema_errors: Tuple[str, ...] = ()
    wall_ms: int = 0  # launch to exit, sleep included (duration_ms is what the model reports)
    slept_ms: int = 0
    slot_wait_ms: int = 0
    api_retries: int = 0
    call_dir: Optional[str] = None


@dataclass(frozen=True)
class CheckRun:
    """One run of a repo command by the driver. The exit code is the fact; no model is asked."""

    ok: bool
    command: str
    exit_code: int
    timed_out: bool
    output_path: str  # full output on disk
    trimmed: str  # the part worth showing a fixer or a human
    mode: str = ""  # "fast" | "full" | "pre_merge" | "post_merge" | "install"
    duration_secs: float = 0.0
    tree: str = ""  # git tree id the run was made against ("" when it could not be read)
    reused: bool = False  # True when a recorded result for this tree was reused (which may be a failure); readers wanting a passed result should check `reused and ok`
    queue_wait_secs: float = 0.0  # time spent waiting in the check queue before the command started; not in duration_secs
    lane: str = "main"  # the check-queue lane it waited in: "main" or "short" (check_shape.lane_for)


@dataclass(frozen=True)
class Failure:
    """A classified failure (PLAN.md section 5)."""

    cls: str
    reason: str
    evidence: Optional[str] = None
    detail: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.cls not in FAILURE_CLASSES:
            raise ValueError(f"unknown failure class: {self.cls!r}")
        if not self.reason.strip():
            raise ValueError("a failure requires a non-empty reason")


@dataclass(frozen=True)
class StopInfo:
    """What stop.json carries. Constructed only through make_stop, which enforces class and reason."""

    cls: str
    reason: str
    stage: str
    evidence: Optional[str]
    tried: Tuple[str, ...]
    resume_command: str
    # The structured block a blocked fixer leaves ({needs, what, said, files, log|log_tail}), or None.
    blocked: Optional[Dict[str, Any]] = None
    # The flow's worktree path, the HEAD sha, and the D12 worktree fingerprint at the stop ("" when unknown).
    worktree: str = ""
    head: str = ""
    tree: str = ""
    # The spec files released for the attempt that produced this stop (empty when none).
    released: Tuple[str, ...] = ()
    # A `limit` stop: when the limit resets (epoch seconds), None when unknown. Tower resumes it after this.
    resets_at: Optional[float] = None
    # The failing test names (as the check output printed them; not necessarily file paths), at most MAX_FAILING_TESTS (empty when none were named).
    failing_tests: Tuple[str, ...] = ()


def epoch_or_none(value: Any) -> Optional[float]:
    """`value` as epoch seconds when it is a finite positive number (not a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def make_stop(cls: str, reason: str, stage: str, resume_command: str,
              evidence: Optional[str] = None, tried: Optional[List[str]] = None,
              blocked: Optional[Dict[str, Any]] = None, worktree: str = "", head: str = "",
              tree: str = "", released: Optional[List[str]] = None,
              resets_at: Optional[float] = None, failing_tests: Optional[List[str]] = None) -> StopInfo:
    """Build a StopInfo. Raises ValueError for an unknown class or an empty reason or resume command."""
    if cls not in STOP_CLASSES:
        raise ValueError(f"unknown stop class: {cls!r}")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a stop requires a non-empty reason")
    if not resume_command.strip():
        raise ValueError("a stop requires a resume command")
    return StopInfo(cls=cls, reason=reason.strip(), stage=stage, evidence=evidence,
                    tried=tuple(tried or ()), resume_command=resume_command,
                    blocked=blocked, worktree=worktree, head=head, tree=tree,
                    released=tuple(released or ()), resets_at=resets_at,
                    failing_tests=tuple(failing_tests or ())[:MAX_FAILING_TESTS])


@dataclass(frozen=True)
class StageResult:
    """
    What a stage function returns to the engine.

    kind "done": the stage finished; `info` carries what the driver needs to pick the next stage
        (review sets info["fix_needed"]: bool).
    kind "needs_human": the stage wrote an open question batch (questions.json) and must be re-entered
        after the answers arrive.
    A stage that cannot continue raises FlowStop instead of returning.
    """

    kind: str  # "done" | "needs_human"
    info: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind not in ("done", "needs_human"):
            raise ValueError(f"unknown stage result kind: {self.kind!r}")


# ---------------------------------------------------------------------------------------------
# The state machine's vocabulary (driver.py). Events come in, actions go out.
# ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FlowState:
    """The driver's state. Stage working data lives separately in state.json under "data"."""

    stage: str = "worktree"
    status: str = "running"
    # Review rounds completed (0 before the first review finishes).
    review_round: int = 0
    # Times the human sent the flow back from the merge gate.
    sendbacks: int = 0
    stop: Optional[StopInfo] = None


# Event kinds that close a flow from any status, because something outside flow3 ended it. The driver finishes
# the flow on them.
CLOSING_EVENT_KINDS: FrozenSet[str] = frozenset({"merged_elsewhere", "superseded"})
# Event kinds in events.jsonl that end a flow's timeline. "finish" is written by engine.py when the driver
# returns Action('finish'). If you add a kind, check driver.step and ticket_metrics.flow_times.
TERMINAL_EVENT_KINDS: FrozenSet[str] = CLOSING_EVENT_KINDS | frozenset({"finish"})


@dataclass(frozen=True)
class Event:
    """
    kind is one of:
      "start"                                   begin a new flow
      "stage_done"     stage, info              a stage returned done
      "stage_needs_human" stage                 a stage wrote a question batch
      "stage_failed"   stage, stop_cls, reason, evidence, tried
      "answered"                                the open batch has been answered
      "merge_decision" decision ("merge" | "send_back" | "finish" | "update" | "stop"), notes, expect_head,
                       while_red
      "resume"                                  the human (or Tower) re-entered the flow; release and
                                                release_paths ask for the one-attempt spec-file release
      "merged_elsewhere"                        the flow's PR was merged outside flow3, and the caller has
                                                checked it
      "superseded"                              the flow's issue was closed by something other than this
                                                flow's own work, and the caller has checked it; it is not a
                                                merge. The writer records previous_status and previous_stage,
                                                as merged_elsewhere does. The supersede command (#1175) writes it.
    """

    kind: str
    stage: str = ""
    info: Dict[str, Any] = field(default_factory=dict)
    stop_cls: str = ""
    reason: str = ""
    evidence: Optional[str] = None
    tried: Tuple[str, ...] = ()
    decision: str = ""
    notes: str = ""
    # merge_decision "merge": the commit the human approved (full or short sha); "" when none was named.
    expect_head: str = ""
    # merge_decision: the human chose --while-red, so this merge is not held for the red main has now.
    while_red: bool = False
    # stage_failed: the blocked record the stage raised with (None when there is none).
    blocked: Optional[Dict[str, Any]] = None
    # stage_failed: a `limit` stop's reset time (epoch seconds), None when unknown.
    resets_at: Optional[float] = None
    # resume: release the blocked spec files for one stage attempt; release_paths narrows the set.
    commit: bool = False  # resume: commit what is uncommitted in the worktree first
    release: bool = False
    release_paths: Tuple[str, ...] = ()
    # stage_failed: the failing test names (as the check output printed them; not necessarily file paths), at most MAX_FAILING_TESTS (empty when none were named).
    failing_tests: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Action:
    """
    kind is one of:
      "run_stage"  stage         run that stage's function
      "park"                     wait for the human to answer the open batch; the process exits
      "merge_gate"               show the merge gate; the process exits
      "stop"       stop          write stop.json; the process exits
      "finish"                   the flow is done: merged, merged elsewhere, or superseded
    """

    kind: str
    stage: str = ""
    stop: Optional[StopInfo] = None

    def __post_init__(self) -> None:
        if self.kind not in ("run_stage", "park", "merge_gate", "stop", "finish"):
            raise ValueError(f"unknown action kind: {self.kind!r}")
        if self.kind == "stop" and self.stop is None:
            raise ValueError("a stop action requires a StopInfo")
        if self.kind == "run_stage" and self.stage not in STAGES:
            raise ValueError(f"run_stage needs a known stage, got {self.stage!r}")


# ---------------------------------------------------------------------------------------------
# Questions and decisions.
# ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Answer:
    """How one question was resolved."""

    question_id: str
    option_id: str  # the chosen option's id, or "" when the answer is free text only
    text: str  # the answer in words (the option label, or what the human said)
    source: AnswerSource  # who answered: human, principle, assumed, fact, driver, epic (an earlier answer), or consensus
    principle_id: str = ""  # set when source == "principle"
    reason: str = ""  # why: the principle's statement, the fact found, the human's words (quoted)
    verbatim_path: str = ""  # human/<timestamp>.md when source == "human"
    # For a fact settled by the scout: where it was found, one of SETTLED_FROM. "" for every other answer.
    settled_from: SettledFrom = ""
    # `text` is what the asking step receives and may include guess wording; `shape` is the verbatim
    # contract recorded in the plan's interfaces. "" means record `text`.
    shape: str = ""
    # the epic ruling reused, when source == "epic" (docs/tower/USING.md "Epic groups"); the earlier question id in
    # this flow, when source == "reused" (#1118)
    ruling_id: str = ""
    # the voters, when source == "consensus"
    consensus_experts: Tuple[str, ...] = ()
    # True when the human answered through `approve-panel` (#708): the answer is still the human's.
    in_group: bool = False
    # "low_stakes" when the driver settled a low-stakes question on a verified basis (stakes.py, #1117); "" otherwise.
    settled: str = ""
    # The verified basis lines behind a low-stakes answer (stakes.verify_basis), one per finding it covers.
    basis: Tuple[str, ...] = ()
    # Set when the human said `go_ahead` on the follow-up to an answer they typed at a gate (questions.put_back_typed,
    # #1232): their words verbatim, and the plan they agreed to.
    words: str = ""
    plan_instead: str = ""
    # Files the chosen option adds to the asking worker's allowed list (the option's `adds_files`). The step that
    # asked grants them; empty for every option that adds none.
    adds_files: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Validate the answer. Each rule below raises ValueError when broken:

        1. source must be in ANSWER_SOURCES.
        2. settled_from must be in SETTLED_FROM.
        3. a non-empty settled_from is only allowed when source == 'fact'.
        4. source 'epic' or 'reused' requires a non-empty ruling_id.
        5. a non-empty ruling_id is only allowed when source is 'epic' or 'reused'.
        6. source == 'consensus' requires at least 3 voters in consensus_experts, each non-blank and distinct
           (compared without surrounding whitespace and case), and a non-empty option_id.
        7. any other source with non-empty consensus_experts is invalid.
        8. settled must be in SETTLED_HOW; "low_stakes" only with source 'driver' and at least one basis line.

        consensus_experts may be given as any iterable of names (a list, a generator); it is stored as a tuple of str.
        A plain string is rejected rather than split into letters.
        """
        if isinstance(self.consensus_experts, str):
            raise ValueError("consensus_experts must be a sequence of names, not one string")
        if not isinstance(self.consensus_experts, tuple) or not all(isinstance(x, str) for x in self.consensus_experts):
            object.__setattr__(self, "consensus_experts", tuple(str(x) for x in self.consensus_experts))
        if isinstance(self.basis, str):
            raise ValueError("basis must be a sequence of lines, not one string")
        if not isinstance(self.basis, tuple) or not all(isinstance(x, str) for x in self.basis):
            object.__setattr__(self, "basis", tuple(str(x) for x in self.basis))
        if self.settled not in SETTLED_HOW:
            raise ValueError(f"unknown settled: {self.settled!r}")
        if not isinstance(self.adds_files, tuple):  # a list when read back from the stored batch
            object.__setattr__(self, "adds_files", tuple(str(x) for x in self.adds_files))
        if self.settled and (self.source != "driver" or not self.basis):
            raise ValueError("a low-stakes answer must be the driver's and name its basis")
        if self.source not in ANSWER_SOURCES:
            raise ValueError(f"unknown answer source: {self.source!r}")
        if self.settled_from not in SETTLED_FROM:
            raise ValueError(f"unknown settled_from: {self.settled_from!r}")
        if self.settled_from and self.source != "fact":
            raise ValueError(f"settled_from {self.settled_from!r} is only valid for a fact, not {self.source!r}")
        if self.source in RULING_SOURCES and not self.ruling_id:
            raise ValueError("an %s answer requires the ruling_id it reuses" % self.source)
        if self.ruling_id and self.source not in RULING_SOURCES:
            raise ValueError("only an epic answer may name a ruling_id (or a reused one, naming the earlier question)")
        if self.source == "consensus":
            if len(self.consensus_experts) < 3:
                raise ValueError(f"a consensus answer requires at least 3 voters, got {len(self.consensus_experts)}")
            if any(not v.strip() for v in self.consensus_experts):
                raise ValueError("a consensus answer's voters must all be named")
            if len({v.strip().lower() for v in self.consensus_experts}) != len(self.consensus_experts):
                raise ValueError("a consensus answer's voters must be distinct")
            if not self.option_id:
                raise ValueError("a consensus answer requires the option_id the panel agreed on")
        if self.source != "consensus" and self.consensus_experts:
            raise ValueError(f"only consensus source may have consensus_experts, not {self.source!r}")
