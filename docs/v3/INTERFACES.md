# Flow v3: module contracts

The orchestrator's contract between modules that are built separately. `scripts/flow3/types.py`,
`config.py`, and `schemas.py` are already written and are the source of truth for the shared types;
this file fixes the function signatures on top of them. Change a signature here only by telling the
orchestrator: other units are built against it.

Conventions for every module:

- Python 3.8 syntax (`Optional[X]`, `List[X]`, no `X | Y`, no `match`), fully annotated, passes
  `ruff check` and `mypy scripts/flow3` (`disallow_untyped_defs`).
- Standard library plus PyYAML only. Import siblings as `from scripts.flow3 import x`.
- No module launches `claude` except `runner.py`. No module asks the human anything.
- Model outputs are plain dicts already validated against `schemas.py`.
- State root is `state.flow_home()` (`$FLOW3_HOME`, else `~/.claude/flow3`). Tests set `FLOW3_HOME`
  to a temp dir and never touch the real home.
- A stage that cannot continue raises `types.FlowStop(cls, reason, evidence, tried, resumable=False, failing_tests=None)`.
  `failing_tests` is a list of at most 10 test names (default empty), stored in stop.json as `"failing_tests"`.
  A `check` stop's `tried` entries must come from `scripts/flow3/check_attempts.py`, because an unlisted entry can make the card fall back to neutral wording.

## state.py

```python
def flow_home() -> Path
def repo_dir(repo: str) -> Path                      # flow_home()/<repo>, created
def config_home() -> Path                            # $FLOW3_CONFIG_HOME, else flow_home().parent/"claude-helpers"
def slugify(title: str, max_len: int = 40) -> str

class FlowDir:
    path: Path
    def __init__(self, path: Path) -> None
    @classmethod
    def create(cls, repo: str, issue: int, title: str, repo_root: Path) -> "FlowDir"  # also tickets.ensure(state="launched", source="flow3"), bounded lock; a registry failure is a stderr warning
    @classmethod
    def find(cls, repo: str, issue: int) -> Optional["FlowDir"]      # <issue>-* under repo_dir
    @classmethod
    def all(cls, repo: Optional[str] = None) -> List["FlowDir"]
    @property
    def name(self) -> str                                # "<issue>-<slug>"
    def load(self) -> Dict[str, Any]                     # the whole state.json document
    def update(self, fn: Callable[[Dict[str, Any]], None]) -> Dict[str, Any]   # lock, load, mutate, atomic save
    def get(self, key: str, default: Any = None) -> Any  # top-level field of state.json
    def set(self, key: str, value: Any) -> None
    def flow_state(self) -> FlowState
    def set_flow_state(self, st: FlowState) -> None
    def data(self, stage: str) -> Dict[str, Any]         # a stage's working data ({} when none)
    def set_data(self, stage: str, value: Dict[str, Any]) -> None
    def event(self, kind: str, **fields: Any) -> None    # one line in events.jsonl, with "ts" and "kind"
    def events(self) -> List[Dict[str, Any]]
    def next_call_dir(self, role: str) -> Path           # calls/<nnn>-<role>/, created, race-safe
    def total_cost(self) -> float                        # sum of cost_usd over "call" events
```

`state.json` top-level fields: `version` (1), `repo`, `issue`, `title`, `slug`, `repo_root`,
`worktree`, `branch`, `base`, `pr` (null or `{number, url}`), `flow` (the `FlowState`, with `stop`
as a dict or null), `data` (stage name to dict), `directions` (list of `{text, source, ts, verbatim}`,
plus `fanout_id` on an entry sent by a fan-out), `protected` (list of paths), `created`.

## tickets.py

```python
Priority = NewType("Priority", int)           # 0-100, higher first
Band = Literal["urgent", "high", "normal", "low"]
PRIORITY_MIN, PRIORITY_MAX = 0, 100; PRIORITY_DEFAULT = 30; PRIORITY_URGENT = 100
PRIORITY_WORDS = {"urgent": 100, "high": 65, "normal": 30, "low": 10}   # input aliases, any case
def parse_priority(value: object) -> Priority   # strict: int 0-100 (not bool), digit string, or a word; else ValueError
def read_priority(value: object) -> Priority    # total: parse_priority, else 30 (stored rows, env)
def band(p: int) -> Band                         # 100 urgent, 65-99 high, 30-64 normal, 0-29 low
State = Literal["queued", "launched", "launch_failed", "done", "removed"]
Source = Literal["tower", "flow3", "backfill"]
SOURCE_STATES: dict[str, tuple[str, ...]]   # states each source may write; ensure rejects other pairs
@dataclass(frozen=True)
class FlowInfo: issue: int; status: str; title: str; created: Optional[str]
def home_dir() -> Path
def registry_path(repo: str) -> Path
def load(repo: str) -> List[Ticket]
def ensure(repo: str, issue: int, title: str, *, state: str, source: str, priority: Optional[int | str] = None, requires: Optional[Iterable[int]] = None, now: Optional[str] = None, lock_retries: Optional[int] = None) -> Ticket
def add(repo: str, issue: int, title: str = "", priority: Optional[int | str] = None, requires: Iterable[int] = (), now: Optional[str] = None) -> Ticket
def set_priority(repo: str, issue: int, priority: int | str) -> Ticket   # parse_priority; ValueError on bad input
def set_requires(repo: str, issue: int, requires: Iterable[int]) -> Ticket   # total replace; [] clears; ValueError on refusal
def queue_followup(repo: str, issue: int, title: str, blocker: Optional[int] = None) -> QueueResult
    # One locked change: put an issue flow3 filed or matched into Tower's queue. `blocker` is added to `requires`,
    # never replacing it; a loop is refused with nothing written. Repeating the call writes nothing.
    # QueueResult: state (queued | blocked | already_queued | already_running | epic | done | cannot_block),
    # requires, message (a sentence for the human). RegistryBusy and RegistryCorrupt propagate.
def set_state(repo: str, issue: int, state: str, **extra) -> Ticket
def mark_launched(repo: str, issue: int, now: datetime) -> Ticket
def launch_failed(repo: str, issue: int, error: str, now: datetime) -> Ticket
def requeue(repo: str, issue: int) -> Ticket
def remove(repo: str, issue: int) -> Ticket
def priority_of(repo: str, issue: int) -> Priority   # 30 when no row
# ensure/add: priority None means not given: a new row gets 30, an existing row keeps its number (0 is kept).
# Rows store ints only; old word rows are read through read_priority.
def effective_priorities(rows: Iterable[Ticket]) -> dict[int, Priority]   # max over live requiring tickets
def occupies_slot(row: dict) -> bool    # status 'running' and row.get('alive', True) is not False
def next_to_launch(tickets: List[Ticket], flows: List[dict], max_running: int, now: Optional[datetime] = None, closed: Iterable[int] = frozenset(), exclude: Iterable[int] = frozenset(), restarts: Iterable[int] = (), launch_new: bool = True) -> dict
    # {'launch': [ticket], 'blocked': [...], 'resume': [issue]}; 'resume' only when restarts (issue numbers) is non-empty
def backfill(repo: str, legacy_rows: Iterable[Any] = (), flows: Optional[Iterable[FlowInfo]] = None) -> dict[str, List[Any]]  # keys: imported, skipped, merged, invalid, backfilled, failed
def source_of(row: Ticket) -> Source
class RegistryBusy(Exception)
class RegistryCorrupt(ValueError)
```

The per-repo ticket registry at `$FLOW3_HOME/<repo>/tickets.json` (default `~/.claude/flow3/<repo>/tickets.json`), owned by flow3; Tower writes it only through this module. Reads never create directories.

## hold.py

```python
Scope = Literal["ticket", "epic", "repo", "shutdown"]
SCOPES: Tuple[str, ...]                                # ("ticket", "epic", "repo"): the scopes a hold file can have
SHUTDOWN_SCOPE = "shutdown"                            # no file; see shutdown.py
@dataclass(frozen=True)
class Hold:
    id: str; repo: str; scope: Scope; target: Optional[int]; reason: str; placed_at: str; placed_by: str
    def to_dict(self) -> dict
    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Hold"  # ValueError on a missing or ill-typed field
def holds_dir(repo: str) -> Path                       # $FLOW3_HOME/<repo>/holds, not created
def place(repo: str, scope: str, target: Optional[int], reason: str = "", placed_by: str = "human") -> Tuple[Hold, bool]
def lift(repo: str, scope: str, target: Optional[int]) -> Optional[Hold]   # None when there was no file
def active(repo: str) -> List[Hold]
def holds_for(repo: str, issue: int) -> List[Hold]
def epic_members(repo: str, epic: int) -> List[int]    # the epic row's `requires`, sorted; [] with no such epic row
def covered(repo: str, scope: str, target: Optional[int]) -> List[int]     # ValueError "not an epic" with no epic row
def reason_text(holds: Sequence[Hold]) -> str          # one line naming each hold and its release command
```

A hold is a human's instruction to park flows; nothing in the driver creates one. There is one JSON file
per scope and target in `holds_dir`: `ticket-<n>.json`, `epic-<n>.json` or `repo.json`, holding
`Hold.to_dict()`. A `repo` hold has a null `target`; the others need a positive issue number.

- `place` returns `(hold, True)` when new, or `(existing, False)` when a readable hold is already there.
  It replaces an unreadable file.
- A hold file that cannot be read, or whose contents do not match its name and repo, still counts as a
  hold (fail closed). `lift` removes it and reports it as a hold.
- Epic membership is resolved on each call. When the registry cannot be read cleanly, `holds_for` counts an
  epic hold as covering, while `epic_members` and `covered` raise `tickets.RegistryCorrupt`.
- `covered` with `repo` scope is the queued non-epic tickets plus the flows that are not done; an
  unreadable flow counts as covered.
- While the shutdown record is draining or unreadable, `holds_for` also returns a `shutdown` hold for every
  issue. `release` does not lift it; `flow3 shutdown --cancel` does.

## shutdown.py

```python
@dataclass(frozen=True)
class Entry: repo: str; issue: int; flow: str; status: str = "pending"; reason: str = ""; sent_at: Optional[str] = None
    # status: 'pending' | 'sent' | 'resumed' | 'skipped'
@dataclass(frozen=True)
class Record: id: str; phase: str; created: str; paused_repos: Tuple[str, ...] = (); entries: Tuple[Entry, ...] = ()
    # phase: 'draining' | 'starting'
class ShutdownError(Exception)                          # the record exists but cannot be read
def begin(paused_repos: Sequence[str]) -> Record        # a draining record is returned unchanged
def load() -> Optional[Record]                          # None with no file; raises ShutdownError
def add_pending(repo: str, issue: int, flow: str) -> None          # only while draining
def mark(repo: str, issue: int, status: str, reason: str = "", now=None) -> None   # removes a starting record once all are resumed
def set_phase(phase: str) -> None
def clear() -> None
def waiting_entry(repo: str, issue: int) -> Optional[dict]         # hold-shaped; starting phase, pending or sent only
def skip_reason(repo: str, issue: int) -> Optional[str]
def driver_live(flow_path: Path, now=None) -> bool      # run lock held, or a fresh launch marker with a live pid
```

The record is `$FLOW3_HOME/_shutdown.json`, changed under a flock on `_shutdown.lock`. See
[ADR-0030](../adr/0030-flow3-shutdown.md).

CLI: `shutdown [--cancel] [--dry-run]` and `startup [--recover] [--dry-run] [--ask]`. `resume <issue> --auto` on a held
stop passes `engine.held_release(flow)` as the release and records no human answer.
`orchestrator.liveness(repo)` adds `dry_run: True` for a running dry run.

Row fields for the UI: a `held_by` entry `{id, repo, scope: "shutdown", target, reason, placed_at, placed_by}`,
and an optional `shutdown_skip` string.

## driver.py

```python
def step(state: FlowState, event: Event, resume_command: str) -> Tuple[FlowState, Action]
```

Pure: no I/O, no clock. `resume_command` is only copied into a `StopInfo`. Transitions:

| State | Event | New state | Action |
|---|---|---|---|
| any new flow | `start` | stage `worktree`, running | run_stage worktree |
| running at S | `stage_done` S, where S is worktree, plan, spec_tests | next stage, running | run_stage next |
| running at implement | `stage_done` | review | run_stage review |
| running at review | `stage_done`, `info.fix_needed` true and `review_round + 1 < MAX_REVIEW_ROUNDS` | fix, `review_round + 1` | run_stage fix |
| running at review | `stage_done` otherwise | ship, `review_round + 1` | run_stage ship |
| running at fix | `stage_done` | review | run_stage review |
| running at ship | `stage_done` | merge_gate, status merge_gate | merge_gate |
| merge_gate | `merge_decision` merge | merge, running | run_stage merge |
| merge_gate | `merge_decision` send_back | fix, running, `sendbacks + 1` | run_stage fix |
| merge_gate | `merge_decision` stop | stopped | stop (class `human`, reason from notes or a default) |
| running at merge | `stage_done` | done, status done | finish |
| running at S | `stage_needs_human` | S, waiting_human | park |
| waiting_human at S | `answered` | S, running | run_stage S |
| running at S | `stage_failed` | S, stopped, `stop` set | stop |
| stopped at S | `resume` | S, running, `stop` cleared | run_stage S |
| stopped/merge_gate/running at merge or merge_gate | `resume` with `commit` (or HEAD moved past ship) | ship, running | run_stage ship |
| waiting_human | `resume` | unchanged | park |
| merge_gate | `resume` | unchanged | merge_gate |
| done | any | unchanged | finish |

After a send-back the review that follows the fix is the last one: when `sendbacks > 0`, a review's
`stage_done` always goes to ship. Any other (state, event) pair raises `ValueError`.

## engine.py

```python
StageFn = Callable[[Any], StageResult]          # takes the Ctx built by build_ctx
def run_flow(flow: FlowDir, event: Event, stages: Mapping[str, StageFn],
             build_ctx: Callable[[FlowDir], Any]) -> Action
def resume_command(flow: FlowDir) -> str        # "python3 -m scripts.flow3 resume <repo> <issue>"
def resume_refusal(flow: FlowDir, event: Event, build_ctx) -> Tuple[Optional[str], Optional[str]]
    # (refusal, notice). Read-only. Called under .run.lock before anything is cleared.
class ResumeRefused(Exception)                  # message is the refusal text. The stage does not run and the stop is kept; the refusal is recorded (journal, event, latest refusal on the stop). A --commit may already have committed.
```

`StopInfo` (types.py) gains defaulted fields after its existing ones: `blocked` (dict or None: `needs`, `what`,
`said`, `files`, and `log` or `log_tail`), `worktree` (str), `head` (str), `tree` (str, the `worktree_fingerprint`,
not a git tree id), `released` (tuple of paths released for the attempt that produced the stop) and `failing_tests` (tuple of
at most 10 test names, default empty, stored in stop.json). `Event`
gains `blocked` (set on `stage_failed`), `release` (bool), `release_paths` (tuple), `commit` (bool) and
`failing_tests` (tuple of at most 10 test names, default empty). Old stop.json and state.json
files load with these defaults. `Event.expect_head` (string, empty when none) is the commit approved by a `merge_decision`
merge; `run_flow` writes it to the flow's `merge_expect` data under `.run.lock`, after checking the flow is at the merge gate.
With no `expect_head`, `run_flow` writes `record.merge_reference` (the head the gate showed) instead.

`resume_refusal` refuses, on a stopped flow, `--release` unless the stop is `other_file` at `implement` and the
requested paths pass `work.release_refusal`. Without release, an `other_file` stop whose `head` and `tree` equal the
current values is refused. A stop with empty `head`/`tree` resumes with a notice. `run_flow` stores `worktree`,
`head` and `tree` on the stop before `write_stop`. Release is set with `work.set_released(flow, paths, owner="resume")`
and cleared when that attempt ends. A leftover `resume`-owned release is swept at the start of the next `run_flow`.

`cli.py` `resume <repo> <issue> [--release] [--path=P]... [--commit]` (`--path` needs `--release`) runs `resume_refusal` before
the kick and before any detached driver starts. A refusal prints to stderr and exits 1. The detached `drive`
subcommand forwards `--release`, `--path` and `--commit`, and the engine re-checks under the lock. With `--detach`,
and with `--check-only` (which runs the refusal checks and then exits without resuming), a held `.run.lock` (a running
recheck or driver) raises `FlowBusy`. Tower asks `resume --check-only` (`flow3cli.Gateway.resume_check`) before it
saves a resume note, so a refused resume saves nothing. Tower runs `resume --release --detach`
through `flow3cli.Gateway.release_resume`, which never passes `--path`. Tower's **Commit, release and resume**
runs `resume --commit --release --detach` through `flow3cli.Gateway.commit_release_resume` (kind
`commit_release_resume`), offered only where a release is offered.

`--commit` rules (any of stopped, merge_gate or running; not done or waiting_human): refused when the git state cannot be read (`git could not say`), during an in-progress git operation (MERGE_HEAD, CHERRY_PICK_HEAD, a rebase, or unmerged files), when the PR is already merged (`is already merged`), or when a commit or agent stop fails (`could not commit`, `could not stop an agent`). On any `--commit` resume, whatever the status, `engine.run_flow` first refuses while a dead driver's merge-stage command is still running (`engine.merge_command_refusal`: roles `merge`, `pre_merge`, `post_merge`, which are refused, not killed). Then it calls `agents.stop_all(flow.path / 'agents')` before any commit and journals each stopped agent. After a stop it runs `resume_refusal` again. The agents recorded under `<flow dir>/agents/<pid>.json` are: `runner.run` agents (`agents.record`), and `checks.run` check, format and install commands through its `agents_dir` parameter (`checks.run(..., agents_dir=...)`). Each is forgotten when its process exits. `engine.protected_commit_refusal(flow, orphans)` refuses protected files a dead driver may have written, when the flow was running, an agent was stopped, or the `dead_driver_edits` marker is set (a plain resume on a running flow sets it, and the step boundary clears it once the tree is clean). `cli.cmd_resume` runs the busy probe first, then `resume_refusal`, then the same two checks in the foreground, so a `--detach` caller sees them. At merge or merge_gate, a `--commit` that creates a commit re-runs ship and returns to the merge gate. Refusals raise `ResumeRefused` with a message starting `resume refused:`.

Current resume behaviour: a resume on a dirty worktree is refused until `--commit` is given. A dirty worktree
between steps stops and asks; it is never reverted. "Never reverted" does not cover files written by driver-run commands. The driver-command settle policy (hardened in #770) is: a check that changes a tree that was clean before it has those changes reverted, after a copy is saved under the flow directory, and a green result that needed them is not accepted. When a green check only added new files that git does not ignore, the flow stops at once (`environment`, resumable), names them and asks for a `.gitignore` entry; no fixer is called. The newest 10 saved copies are kept. A successful install's tracked, non-protected modifications (for example a rewritten lockfile) are committed by the driver, and F19 ignores them; untracked files and protected paths are left dirty for the dirty stop. Anything else is left for the dirty stop. A spec-file release ends at that dirty stop, so `--release`
must be given again, and it is accepted on that stop only where the stop is an implement-stage "other file"
stop, the same rule as any release. A `--commit` that creates a commit at the merge stage re-runs
ship and returns to the merge gate. A spec test whose author call stopped is re-authored on resume. Protected
files in the dirty list are marked (`dirty_protected`, from `record.protected_dirty`), never blocked, except that a `--commit` after a dead driver refuses them (see the `--commit` rules above). Tower's
flow detail and needs view carry that list.

Feeds `event` to `driver.step`, saves the state, performs the action, and loops while the action is
`run_stage`. Returns the action that ended the loop. A `FlowStop` from a stage becomes a
`stage_failed` event. Any other exception becomes a `stage_failed` with class `runner`, the traceback
saved under the flow directory as evidence. `stop` writes `stop.json` (`record.write_stop`), a journal
entry, and a `stop` event. Every stage start and end is an event.

Before a stage starts, `run_flow` reads `hold.holds_for`; a check that cannot run counts as a hold. A held flow
does not call the stage: it stops with class `held` (in `stop.json`), and its resume command is the release
command (`shutdown --cancel` for a shutdown hold). A flow parked while a shutdown drains is added to the
shutdown record. Once it holds the run lock, the driver writes `<flow dir>/.driver.json` = `{pid, ts}`; the file
outlives the run, so it means nothing unless the lock is held. Hold events in `events.jsonl`: `held` (`stage`, `holds`), written by the engine; `hold_placed` (`hold`) and
`hold_released` (`hold`), written by `flow3 hold` and `flow3 release`.

## record.py

```python
def journal(flow: FlowDir, text: str) -> None                        # timestamped entry in journal.md
def write_step_record(flow: FlowDir, stage: str, sections: List[Tuple[str, str]]) -> Path
    # steps/<nn>-<stage>.md (nn = position in STAGES, from 01). A second call for the same stage appends.
def save_human(flow: FlowDir, text: str, kind: str = "reply") -> str # writes human/<ts>-<kind>.md verbatim, returns the relative path
def save_interpretation(flow: FlowDir, human_rel: str, interpretation: Dict[str, Any]) -> None
def note_free_text(flow: FlowDir, row: Dict[str, Any]) -> str        # one `answer` row in free_text_answers.jsonl; returns its key; a repeat adds nothing
def note_free_text_outcome(flow: FlowDir, key: str, outcome: str) -> None
    # one `outcome` row per key: read_as:<option>, sent_back, followup, fact_provided, context_only, unplaced or reposed
def read_free_text_rows(flow: FlowDir) -> List[Dict[str, Any]]       # both kinds, oldest first, joined by `key`
def write_decision(flow: FlowDir, card: Dict[str, Any], answer: Answer, stage: str) -> str
    # decisions/<question id>.json (card, answer, stage, ts, "downstream": ""). Returns the relative path.
def note_downstream(flow: FlowDir, question_id: str, text: str) -> None
def read_decisions(flow: FlowDir) -> List[Dict[str, Any]]
def check_output_path(flow: FlowDir, mode: str, tree: str) -> Path   # checks/<nnn>-<mode>-<tree12>.log
def write_stop(flow: FlowDir, stop: StopInfo) -> None ; def read_stop(flow) -> Optional[Dict[str, Any]] ; def clear_stop(flow) -> None
def stop_screen(flow: FlowDir) -> str                                # the one-screen text for a stop
def why(flow: FlowDir, query: str) -> str                            # decision id or file path -> explanation
```

## runner.py

```python
def run(spec: CallSpec, flow: Optional[FlowDir] = None, overrides: Optional[Mapping[str, str]] = None,
        max_wait_secs: Optional[float] = None) -> CallResult
def build_argv(spec: CallSpec, model: str) -> List[str]
def parse_events(stdout: str) -> Optional[Dict[str, Any]]            # the last "result" event, or None
def rate_limit_info(stdout: str) -> Optional[Dict[str, Any]]
def note_limit(until_epoch: float, cwd: Optional[Path] = None) -> None  # back-off file per login under flow_home()
def limit_wait_remaining(cwd: Optional[Path] = None) -> float            # cwd picks the login (account.py)
```

`account.py` sets the child's `CLAUDE_CONFIG_DIR` from the `claude_config_dirs` map in
`~/.claude/preferences.yaml`, matched on the git common dir of `spec.cwd` (else the folder), longest prefix
first. The call's `meta.json` records the value as `config_dir`.

One launch, no retries (healing is `heal.call`). The binary is `$FLOW3_CLAUDE_BIN`, else `claude`.
`run` takes a shared slot (file locks under `flow_home()/slots/`, count `$FLOW3_SLOTS` or
`config.DEFAULT_SLOTS`), waits out any shared back-off, launches with stdin from `/dev/null`, in its
own process group, kills the group on timeout, validates `structured_output` against `spec.schema`
with `schemas.validate`, writes `calls/<nnn>-<role>/` (`prompt.md`, `argv.json`, `raw.json` or
`raw.txt`, `output.json`, `stderr.txt`, `meta.json`) when `flow` is given, and appends a `call` event
(`role`, `label`, `model`, `cost_usd`, `duration_ms`, `num_turns`, `ok`, `subtype`, `session_id`,
`call_dir`). The child gets `FLOW3_ROLE` and `FLOW3_LABEL` in its environment.

`max_wait_secs` bounds the wait before the launch (#1420): during a usage-limit back-off, or when no slot is free in
that time, `run` launches and records nothing and returns `ok=False` with subtype `no_slot`.

**Slot order (every model call, every flow3 process on the machine).** Who tries a free slot next is
ordered across processes by score (#1131), the same score the check queue uses:

- At entry, `_take_slot(flow)` builds the call's `score.QueueScore` with `queue_score.inputs_for(flow)`: the
  ticket's effective priority read fresh from the registry (`tickets.effective_priorities`), plus the boosts its
  last answered card carried (`score.carried_parts`, frozen at the answer). A call with no flow, or a flow with no
  repo or issue, is unscored and uses `$FLOW3_PRIORITY` (`tickets.read_priority`, so the old words still work;
  unset, empty or unknown means 30). Tower sets `FLOW3_PRIORITY` from a ticket's priority; a terminal-launched run
  can set it too.
- While a call waits for a slot, its process is listed in `flow_home()/slots/waiters/<pid>.json`:
  `{"priority", "arrival", "slots", "score"}`. `priority` is the legacy band word of the record's priority
  (`tickets.band`: 100 urgent, 65-99 high, 30-64 normal, 0-29 low), kept so older runners still order by band;
  `arrival` is the earliest waiting thread's arrival; `slots` is that process's `$FLOW3_SLOTS`; `score` is the
  `QueueScore.as_record()` of the waiting thread with the highest base (ties to the earliest arrival), shape
  `{"v": 1, "repo", "issue", "priority", "age", "quick_return", "kind", "broken_merge"}`. Threads of one process
  share one record and are not ordered among themselves; they still respect the slot cap.
- Order key `(-total, arrival, pid)`, with one `now` per pass: `total = score.queue_total(record, now - arrival)`,
  the record's base plus `score.queue_wait_bonus` (35 points per 120 s, `score.QUEUE_WAIT_INTERVAL_SECS`, linear,
  no cap). A file with no valid `score` maps its word: urgent 100, high 65, normal 30, low 10. `runner._AGING_SECS`
  equals `score.QUEUE_WAIT_INTERVAL_SECS`.
- A waiter tries only the slots that no live waiter ahead of it could use. A waiter ahead reserves slots
  `0..slots-1` (all of them if its record has no `slots`), so a process limited to one slot does not hold
  back other processes from the slots it cannot use.
- Priority refresh: every 5 s (`runner._SCORE_REFRESH_SECS`) a waiter re-reads its priority with
  `queue_score.fresh_priority`, outside the waiting lock, and rewrites its file when it changed. Any error keeps
  the old record.
- Free-slot guard: a reserved slot seen free on every poll for 2 s (`runner._FREE_SLOT_GRACE_SECS`) is taken
  whatever the ranks say, so old and new waiters that disagree cannot stall each other. The slot cap stays
  enforced by `flock` alone.
- Grant log: each slot taken appends one line to `flow_home()/slots/events.jsonl` (rotated to `events.jsonl.1`
  above 256 KB; never raises):
  `{"event": "granted", "at", "pid", "arrival", "waited_secs", "slot", "repo", "issue", "scored", "priority",
  "score": {"priority", "age", "quick_return", "kind", "broken_merge", "queue_wait", "total"}, "waiters",
  "runner_up", "forced"}`. `waited_secs` is `round(at - arrival, 1)`; `repo` and `issue` are null when unscored;
  `waiters` counts the other live waiter files seen on the last pass (null on the unordered path); `runner_up` is
  `{"pid", "total"}` of the best other live waiter, or null; `forced` is true when the free-slot guard took the slot.
- Stale rule: a waiter refreshes its record's mtime on every poll. A record untouched for 30 s
  (`runner._WAITER_STALE_SECS`), or whose pid is not alive, is ignored and removed. An unreadable record
  blocks no one.
- Fail open: if the record cannot be written (full disk, unwritable directory), the call waits unordered,
  as before priorities existed; it never raises. A running call's slot lock is never broken or signalled.
- This is separate from the check queue (`scripts/workflow/check_queue.py`, "waiters" in the check-queue
  docs): that queue admits a repo's check runs by ticket files; this one only orders who tries a
  machine-wide model-slot lock next.

## heal.py

```python
class Shortfall(Exception):                       # a writing call ran out of turns (unit-shortfall)
    result: CallResult
def ran_out_of_turns(result: CallResult) -> bool  # True when the call hit its turn cap, not a crash or a limit
def in_head(wt: Path, path: str) -> bool        # True when `path` is in the committed tree HEAD (uncommitted = False)
def allowed_status(wt: Path, allowed: Sequence[str], since: str) -> Tuple[List[str], List[str], bool]
    # (present, missing, concrete), judged on committed HEAD against `since` (the commit the unit started from).
    # Uncommitted worktree files count as missing. `concrete` is True when `allowed` names plain files (no
    # directory prefix or glob). Then a path is `present` only when it is in HEAD AND changed by the commits
    # from `since` to HEAD, so an existing file this unit never edited is `missing`; `missing` is every other
    # allowed path. Otherwise (directories, globs, or no list) `present` is the changed paths matching `allowed`
    # and `missing` is [] because it cannot be enumerated.
def write_call(ctx: Ctx, spec: CallSpec, allowed: Sequence[str], protected: Sequence[str], message: str,
               done_when: Optional[Callable[[], bool]] = None) -> CallResult
    # writing call with the path rule and commit. A turn-cap stop that committed in-bounds work continues on
    # the same model (up to SHORTFALL_CONTINUATIONS, within hard_usd). Escalates to the stronger model at most
    # once, only for a no-progress turn cap or a `partial` status; continuations after an escalation stay on
    # that model. `blocked` is never retried. A turn-cap stop with progress whose continuations are used up
    # stops `unit-shortfall` without escalating. `done_when` is called only after a turn-cap stop and only
    # after that attempt's partial work is committed. It must judge HEAD (not the working tree) and must not
    # raise. A directory or glob unit never satisfies it. When it is true the call returns for the stage to
    # verify. See PROGRESS decision 60.
    # UnitUnfinished.remaining: the model's remaining, else the missing allowed files as of committed HEAD; for
    # a directory or glob list, one line saying the paths cannot be enumerated (never an empty list).
def classify_call(result: CallResult, spec: CallSpec) -> Optional[Failure]   # None when the call is good
def classify_check(first: CheckRun, rerun: Optional[CheckRun]) -> Failure
def call(ctx: Ctx, spec: CallSpec) -> CallResult  # healed; raises FlowStop, or Shortfall
def check(ctx: Ctx, mode: str = "fast", fixer: Optional[Callable[[CheckRun, int], None]] = None,
          raise_on_fail: bool = True) -> CheckRun
def sync_base(ctx: Ctx) -> bool                   # True when base was merged in; raises FlowStop("conflict")
def path_violations(changed: List[str], allowed: List[str], protected: List[str]) -> List[str]
def after_merge(ctx: Ctx, what: str, fn: Callable[[], None]) -> Optional[str]   # cleanup row: retry once, then a warning string
def failing_tests(run: CheckRun) -> List[str]     # names of the failed tests in a check run
def failing_text(run: CheckRun, limit: int = 4) -> str   # short failing-test summary for a stop reason
```

## context.py

```python
@dataclass
class Ctx:
    flow: FlowDir
    cfg: RepoConfig
    repo_root: Path           # the main checkout
    provider: Provider
    @property
    def worktree(self) -> Path      # from state.json
    @property
    def repo(self) -> str
    @property
    def issue(self) -> int
def build(flow: FlowDir) -> Ctx
```

## repoconfig.py

```python
class ConfigError(Exception)
@dataclass(frozen=True)
class RepoConfig:
    base: str; provider: str; install: Optional[str]
    check_fast: str; check_full: str; check_timeout_secs: int
    merge_method: str; merge_command: Optional[str]
    pre_merge: Tuple[str, ...]; post_merge: Tuple[str, ...]
    protected_paths: Tuple[str, ...]; principles: str
    soft_usd: float; hard_usd: float; models: Dict[str, str]
def parse(text: str) -> RepoConfig                 # raises ConfigError naming the bad key
def config_file(repo_root: Path) -> Path           # the flow.yaml in force: outside the repo, else .claude/flow.yaml
def external_config_file(repo_root: Path) -> Path      # config_home()/<owner>.<name>.flow.yaml
def external_principles_file(repo_root: Path) -> Path  # config_home()/<owner>.<name>.principles.md
def load(repo_root: Path) -> RepoConfig            # reads config_file(repo_root)
def repo_name(repo_root: Path) -> str
def repo_key(repo_root: Path) -> str               # <owner>.<name> from the origin URL, else repo_name
def detect(repo_root: Path) -> Dict[str, Any]      # what init can work out on its own
def render(values: Dict[str, Any]) -> str          # the flow.yaml text
def config_hash(repo_root: Path) -> str
@dataclass(frozen=True)
class DoctorReport: ok: bool; lines: Tuple[str, ...]
def doctor(repo_root: Path) -> DoctorReport        # writes repo_dir(repo)/doctor.json on a pass
def doctor_passed(repo_root: Path) -> bool         # a recorded pass for the current config hash
```

## checks.py

```python
def run(command: str, cwd: Path, mode: str, timeout_secs: int, out_path: Path,
        env: Optional[Mapping[str, str]] = None,
        on_wait: Optional[check_queue.OnWait] = None,
        priority: int = check_queue.PRIORITY_NORMAL,
        on_start: Optional[Callable[[], None]] = None,
        agents_dir: Optional[Path] = None,
        flow: Optional[object] = None) -> CheckRun
def strip_ansi(text: str) -> str
FAILED_TEST: Pattern                               # regex: a failed-test line from a known runner
def trim(output: str, max_chars: int = 12000) -> str
def passed_before(repo: str, tree: str, command: str) -> bool
def record_pass(repo: str, tree: str, command: str) -> None
```

**Check queue score (#1131).** When the run is queued and `flow` is given (`heal._run_check` and
`mergegate._run_command` pass `ctx.flow`), `run` builds `queue_score.inputs_for(flow)` and calls
`check_queue.slot(..., score=rec.as_record(), refresh_priority=queue_score.refresher(rec))`. With no flow it passes
neither, and the check counts as priority 30 plus its wait. The ticket file (`<queue dir>/<key>/<nnnnnnnnnn>.json`)
then carries an optional `score` field, shape `{"v": 1, "repo", "issue", "priority", "age", "quick_return", "kind",
"broken_merge"}` (`score.QueueScore.as_record()`; `score.parse_queue_score` reads it and gives None for anything
malformed, which orders as unscored). The waiter rewrites only `score.priority`, at most every 5 s
(`check_queue.SCORE_REFRESH_SECS`); `band`, `order` and `priority` are never touched by the refresh.

Grant order (`check_queue.grant_order`, shared by grants, `status`, `move` and the Tower lineup): band (the class,
gate 1, normal 0, low -1, or the band a move wrote) high first; within a band, moved and pinned tickets (an int
`band` field, `check_queue.is_moved`) first by `order`; then the rest by `check_queue.ticket_total` (record base, or
30, plus `score.queue_wait_bonus(now - enqueued)`) highest first, then `enqueued`, then file name.

Check-queue events in `<queue dir>/<key>/events.jsonl`, each with `lane` added:

- `granted`: `{"event": "granted", "ticket", "label", "pid", "at", "enqueued", "waited_secs", "class", "band",
  "moved", "scored", "repo", "issue", "priority", "score": {"priority", "age", "quick_return", "kind",
  "broken_merge", "queue_wait", "total"}, "queue_len", "runner_up", "granted_by", "granter_pid"}`. `pid` is the
  granted ticket's; `at` is its `granted` time; `waited_secs` is `round(at - enqueued, 1)`; `class` is `gate`,
  `normal` or `low`; `repo` and `issue` are null and `priority` is 30 when unscored; `queue_len` counts the waiting
  tickets before this grant; `runner_up` is `{"ticket", "total"}` of the next in grant order, or null;
  `granted_by` is `self` when the granter owns the ticket, else `head`.
- `moved`: `{"event": "moved", "ticket", "label", "to", "from_position", "position", "crossed_band", "pinned",
  "at"}`. `pinned` lists the ticket files newly given `band` and `order` by this move, not the target; empty when
  none. A move whose swap-in failed part way adds `"partial": true` (`move` then returns reason `error`).
- `done`: `{"event": "done", "ticket", "ran_secs", "at"}`.

## gitops.py

```python
class GitError(Exception)
def git(args: List[str], cwd: Path, check: bool = True) -> str
def head_sha(cwd: Path) -> str
def worktree_fingerprint(cwd: Path) -> str   # sha256 of HEAD, `git --no-optional-locks status --porcelain=v1 -z --untracked-files=all`, `git --no-optional-locks diff HEAD --binary`, and the bytes of each untracked file; no index or object writes (no `git add`, no temporary index) and no optional locks taken; GitError; callers fail soft to ""
def tree_id(cwd: Path, ref: str = "HEAD") -> str
def worktree_path_for(repo_root: Path, issue: int, slug: str) -> Path   # a sibling of repo_root
def create_worktree(repo_root: Path, path: Path, branch: str, base_ref: str) -> None
def remove_worktree(repo_root: Path, path: Path) -> None
def changed_files(cwd: Path) -> List[str]          # uncommitted, including untracked
def commit_all(cwd: Path, message: str, paths: Optional[List[str]] = None) -> Optional[str]
def diff(cwd: Path, base_ref: str, head: str = "HEAD") -> str
def diff_names(cwd: Path, base_ref: str, head: str = "HEAD", renames: bool = True) -> List[str]   # renames=False (--no-renames): a rename lists both old and new path
def fetch(cwd: Path) -> None
def is_behind(cwd: Path, base_ref: str) -> bool
def merge_in(cwd: Path, base_ref: str) -> Tuple[bool, List[str]]   # (clean, conflicted files); leaves the merge open on conflict
def abort_merge(cwd: Path) -> None
def push(cwd: Path, branch: str) -> None           # a normal push; never forces
def revert_paths(cwd: Path, paths: List[str]) -> None
def match_any(path: str, patterns: Sequence[str]) -> bool   # exact path, directory prefix, or glob
```

## entries.py

```python
@dataclass(frozen=True) class Resolved: raw: str; paths: Tuple[str, ...]; rewritten: bool   # paths never empty; a dir ends with '/'; no backticks or leading './'
@dataclass(frozen=True) class Unresolved: raw: str; part: str; reason: str   # reason: 'names no path', 'is outside the repo', 'is not a path', 'matches no file', 'matches several files: ...'
def tracked_files(wt: Path, rev: str = 'HEAD') -> List[str]   # `git ls-tree -r --name-only -z rev`, NUL-split
def split_entry(raw: str) -> List[str]   # pure: strips notes (whitespace then parenthesised), splits on commas outside parentheses, cleans each piece
def resolve_entry(raw: str, tracked: Sequence[str], existing: bool = False) -> Union[Resolved, Unresolved]   # literal first, then piece by piece; existing=True adds 'matches no file'
def resolve_all(raws: Sequence[Any], tracked: Sequence[str], existing: bool = False) -> Tuple[List[str], List[Resolved], List[Unresolved]]   # (paths de-duplicated in order, rewritten entries, unresolved entries)
def entry_error(raw: str, tracked: Sequence[str], existing: bool = False) -> Optional[str]   # strict plan check, no backtick or './' stripping; None when acceptable
def shape_error(raw: str, tracked: Sequence[str]) -> Optional[str]   # test_spec test_file: None when tracked or one plain path
def dead_entries(allowed: Sequence[str], paths: Sequence[str]) -> List[str]   # allowed entries that match none of paths
```

## provider.py

```python
class ProviderError(Exception)
class BaseMoved(ProviderError)                     # the merge was refused because base moved
@dataclass(frozen=True)
class Issue: number: int; title: str; body: str; state: str; depends_on: Tuple[int, ...]
@dataclass(frozen=True)
class PullRequest: number: int; url: str; branch: str; base: str; state: str   # "open" | "merged" | "closed"
CloseOutcome = Literal['closed', 'already_closed', 'merged']
ClosureKind = Literal['pr', 'commit', 'unknown']
@dataclass(frozen=True)
class IssueClosure: issue: int; kind: Literal['pr','commit','unknown']; pr: Optional[int] = None; sha: Optional[str] = None; via_pr: Optional[int] = None
    # to_json() -> {'version': 1, 'issue', 'kind', 'pr', 'sha', 'via_pr'}; from_json(obj) raises ValueError on bad input
class Provider:
    name: str
    def get_issue(self, number: int) -> Issue
    def find_pr(self, branch: str) -> Optional[PullRequest]
    def open_pr(self, branch: str, base: str, title: str, body: str) -> PullRequest
    def pr_state(self, number: int) -> str
    def merge_pr(self, number: int, head_sha: str, title: str) -> None   # squash, pinned to head_sha
    def issue_closures(self, numbers: Sequence[int]) -> Dict[int, Optional[IssueClosure]]
        # None = open; a closed issue always maps to a closure; numbers not found are left out; raises ProviderError on failure
    def record_closure(self, closure: IssueClosure) -> bool
        # write-once; True when this call wrote the record; on GitHub a no-op returning False
    def close_pr(self, number: int) -> CloseOutcome
        # never closes a merged PR
def for_repo(repo_root: Path, cfg: RepoConfig) -> Provider
```

`close_pr` outcomes: `'closed'` means the PR is closed now; `'already_closed'` means it was closed before;
`'merged'` means it was left alone. On Local, `close_pr` and `merge_pr` of the same PR take the per-PR lock
`<origin>/flow3/.merge-<n>.lock`, so a merge in progress is either finished first or waited for; a PR never
reads as both merged and closed. GitHub may return `'closed'` for a PR that was already closed, because
`gh` is believed to exit 0 in that case, so callers must not read `'closed'` as proof that this call closed it.

The `local` provider keeps its data inside the bare remote that `origin` points at:
`<origin>/flow3/issues/<n>.md` (first line `# <title>`, then the body; a line `Depends on: #4, #5`
names dependencies; a file `<n>.closed` marks it closed), optionally `<origin>/flow3/issues/<n>.comments.json`
(a JSON list of objects with `author`, `association`, `created` and `body`; a missing `association` means `owner`;
comments are read oldest first by `created`), and `<origin>/flow3/prs/<n>.json`.

The closer record `<origin>/flow3/issues/<n>.closer.json` says what closed the issue. It holds a JSON object
`{version: 1, issue, kind, pr, sha, via_pr}`, validated on read. A Local merge writes it before `<n>.closed`, for
every issue the PR closes. It is written atomically (via `os.link`) and is never overwritten. The newest closer
wins, as on GitHub: when an open issue still has a record from an earlier close, recording a different closer or
calling `close_issue` moves the old record aside to `<n>.closer.<stamp>.stale.json`. A `.closed` with no closer
file (from `close_issue`, or a merge before this change) reads as kind `unknown`. A merge never claims an issue
that already has a `.closed` file. Looking up a closed issue whose closer file is corrupt or not UTF-8 raises
`ProviderError`; recording a closer on an open issue moves a corrupt file aside; recording on a closed issue leaves
the file alone and returns False. `record_closure` is meant for a closed issue: on Local, a record written while the
issue is open is moved aside by a later `close_issue`.

Recovery: a Local merge marks the PR record `closes_pending` (a temporary key in `<origin>/flow3/prs/<n>.json`)
until every issue is closed. Two more temporary keys support it: `closes_done` (the issue numbers already closed by
this merge; a retry skips them, so a reopened issue is not closed again) and `merge_commit` (the squash commit's sha,
saved before the push; if the push landed but the merge was not recorded, `pr_state` sees the commit on base and
records the merge). All three are removed together when the closing finishes. If a close fails part way, the next
`pr_state` call on that PR finishes the rest. The first attempt raises `ProviderError` with a message that says the
PR is merged and only closing its issues failed, and says not to merge again. A retry from `pr_state` or `close_pr`
does not raise: it prints one line to stderr and still returns `'merged'`.

GitHub lookup: `issue_closures` reads the last `ClosedEvent` in one graphql query, maps a null or other closer to
`'unknown'`, and maps a pull request or commit from another repository to `'unknown'` (its number would name an
unrelated item here; an associated pull request from another repository gives `via_pr` null). A node with a missing
or unexpected state raises `ProviderError`. It has not been verified against live GitHub.

Failure rule: a lookup failure raises `ProviderError` and never reads as not closed, so callers can say
"could not check". This deliberately differs from the fail-safe in
[ADR-0025](../adr/0025-expert-fleet.md), which maps a failure to not-closed.

`IssueClosure` carries only numbers, a kind and a hex sha, never free text.

## principles.py

```python
@dataclass(frozen=True)
class Principle: id: str; title: str; statement: str; spirit: str; revisit_if: str; scope: str
def parse(text: str, scope: str) -> Tuple[str, List[Principle]]      # (goal, principles)
def load(project_file: Optional[Path], personal_file: Optional[Path]) -> Tuple[str, List[Principle]]   # project wins on id clash
def as_text(goal: str, principles: List[Principle]) -> str
def append_decision(repo: str, record: Dict[str, Any]) -> None       # repo_dir(repo)/decisions.jsonl
def read_decisions(repo: str) -> List[Dict[str, Any]]
def prior_decisions(repo: str, themes: List[str], limit: int = 5) -> List[Dict[str, Any]]
def suggest_candidates(decisions: List[Dict[str, Any]]) -> List[Dict[str, Any]]
SEED_THEMES: List[Principle]
def starter(goal: str, chosen: List[Principle]) -> str
```

## questions.py

```python
def build_card(ctx: Ctx, stage: str, question: Dict[str, Any]) -> Dict[str, Any]
def card_missing(card: Dict[str, Any]) -> List[str]
def resolve(ctx: Ctx, stage: str, questions: List[Dict[str, Any]]) -> Tuple[Dict[str, Answer], List[Dict[str, Any]]]
def open_batch(flow: FlowDir) -> Optional[Dict[str, Any]]
def apply_reply(ctx: Ctx, text: str) -> Dict[str, Any]
def take_answers(ctx: Ctx, stage: str) -> Dict[str, Answer]
def answers_for_prompt(answers: Dict[str, Answer]) -> str
def put_back_typed(ctx: Ctx, stage: str, gated: Callable[[str], bool]) -> bool
    # Before take_answers at a gate: typed answers to gated questions become follow-up cards. True: wait again.
def read_free_text(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer, gated: bool = False) -> FreeTextReading
def followup_card(card: Dict[str, Any], answer: Answer, reading: FreeTextReading) -> Dict[str, Any]
def clarify_card(card: Dict[str, Any], answer: Answer, reading: FreeTextReading) -> Dict[str, Any]
def settle_typed(ctx: Ctx, stage: str, decide: Callable[[Dict[str, Any], FreeTextReading], Tuple[str, str]],
                 only: Callable[[str], bool] = lambda qid: True) -> bool
    # Before take_answers on a review: follow, check or follow up each typed answer. True: wait again.
def reply_entries(flow: FlowDir, before: Sequence[Mapping[str, Any]],
                  after: Sequence[Mapping[str, Any]]) -> List[Dict[str, str]]
    # {question_id, how, text} per card a reply touched, for Tower's receipt. how: option, read_as, own_words,
    # sent_back, followup or reposed
def render_md(batch: Dict[str, Any]) -> str
```

`resolve` returns the answers reached without the human and the cards that need the human. When the
second list is not empty it has already written `questions.json` and `questions.md`; the stage saves
its own working data and returns `StageResult("needs_human")`. When the stage is re-entered it calls
`take_answers`, which returns every answer for that stage's batch (all sources), and continues.

## voice.py

```python
def interpret(ctx: Ctx, text: str, cards: List[Dict[str, Any]]) -> Dict[str, Any]   # schemas.VOICE output
def say(flow: FlowDir, text: str, source: str = "say", fanout_id: str = "") -> None  # save verbatim, add a direction
def has_fanout(flow: FlowDir, fanout_id: str) -> bool                               # False for an empty id
def directions_text(flow: FlowDir) -> str                                           # for prompts; "" when none
```

A non-empty `fanout_id` is stored on the direction entry. `has_fanout` is true only when the flow's latest
direction carries that id, so a re-run of the same fan-out (`flow3 say --epic`) skips the flow.

## prompts.py

```python
def render(name: str, **values: str) -> str     # prompts/flow3/<name>.md with {{key}} placeholders; raises on a missing key or file
```

## Stop actions: `recheck`, `raise-budget`, `read-note`

- `recheck <issue> [--detach]` (`recheck.py`): the flow data key `recheck` holds the last result for one stop,
  including a fingerprint of the tree it checked. A passing result whose tree has changed since is reported with
  `changed: true`. The key `recheck_running` is set while a recheck holds `.run.lock`; the inbox stop item carries
  `recheck_running` only when the marker is set and the lock is held.
- `raise-budget <issue> --usd N` (`budget_raise.py`): the flow data key `budget_raise` is `{usd, from_usd, at,
  spent_usd}`. It is the authority for this flow's hard limit when higher than `budget.hard_usd`
  (`budget_raise.effective`, used by `heal.admit_stage` and the per-call budget check). Written under `.run.lock`,
  only for a flow stopped on `budget`.
- `read-note <issue>` (`stop_note.py`): words on stdin, one JSON object on stdout (`action`, `heard`, `saved`,
  `why`). The action is a proposal from the closed table; its label is the table's. Nothing is run. With
  `--from-suggestion` (the words started as the model's suggestion on the card), words that name no action are not
  saved as a direction: `saved` is false and `why` says so.
- `signoff <issue> [--followup ID=CHOICE]... [--followups recommended|leave]` shows the `data.signoff` list, or answers
  it (some or all of it). It never resumes the flow. `merge --merge` takes the same flags. Tower's `signoff` command and
  the `followups` map (`{id: choice}`) of its `merge` command run them.
- `abandon <issue> [--yes] [--expect TOKEN] [--drop-steps] [--repo REPO]` puts away any flow with no live driver. It is refused while a sign-off item has no choice. It shows what is dropped first and exits 0 when put away, 1 when refused or declined (nothing moved). It marks the ticket's registry row `removed` for any stop class, so Tower does not relaunch it. The refusal logic lives in `scripts/flow3/put_away.py` (`refusal`, `summary`, `needs_yes`, `needs_step_choice`, `lines`); `drop_all` in `scripts/flow3/human_steps.py` drops the open steps.
- Inbox item field `put_away_info`: the dict from `put_away.summary` (`status`, `questions`, `pr`, `steps`, `panel_waiting`, `agents`, `unknown`, `merged_hint`, `token`). It is on questions, human steps, merge gates, stops and dead-driver items. Questions and human steps items also carry `followups` and `waited_on_by`.
- Module `scripts/flow3/put_away.py`: the put-away rules (`refusal`, `summary`, `needs_yes`, `needs_step_choice`, `lines`) and `CHANGED_TEXT`. `refusal` does not check `.run.lock`; it returns `''` when the flow may be put away.

### A stop's own card (`stop_card.py`, #1420)

A stop may carry its own `headline`, `actions` and `card` in `stop.json`. `StopInfo`, `FlowStop` and the `stop` event
do not have these fields; read them from `record.read_stop`.

- **Who writes it.** Only `stop_card.write(flow, stop, build_ctx)`, which the engine calls once the stop is recorded,
  through `record.attach_stop_card`. That refuses (returns False) when the stop on disk is missing or has another
  class, reason or stage. `write_stop` replaces the whole file, so a new stop drops the old card. `write` never raises
  an `Exception` and never changes the stop's class, reason or stage. Each attempt leaves one `stop_card` event with
  `outcome` (`attached`, `skipped`, `failed` or `rejected`) and `reason`.
- **Which stops.** `planned(cls, reason, stage, blocked)` returns `"fixed"` (the class wording is enough, no card), the
  id of a card composed from fixed sentences and the stop's facts, or None for a stop nobody planned for. Only None
  makes a model call. To give a new kind of stop a written card, add it to `planned` and `_CARDS`.
- **Shape.** `headline` is one line of at most 120 characters. `card` is `source` (`code` or `model`), `why_blocked`,
  `why_matters`, `decision`, `recommended_why` (each at most 600) and an optional `suggestion` (at most 2000, may have
  several lines). `actions` has 2 to 8 entries of exactly `kind`, `label`, `effect` (at most 300) and `recommended`.
- **Checks.** `problems()` runs before the card is stored. It allows only kinds offered for that stop, each once,
  with the table's label, and exactly one recommended; no control or format characters; no recommended resume while
  one would be refused; and a model may not recommend `abandon` or `raise_budget`. `view(stop)` runs the same checks
  on every read, as far as the stop record alone can show, and returns None for a card that fails. Readers then use
  the class wording and actions.
- **The call.** `draft` calls `runner.run` directly, a deliberate exception to the model-call rule under Stage
  contracts: `heal.call` may retry, escalate or raise a stop, and none of those may happen while a stop is being
  recorded. It makes one launch with no tools, waits at most 15 seconds for a slot and does not retry.

Tower's API appends `$TOWER_HOME/card-feedback.jsonl` (`scripts/tower/feedback.py`), the one file under
`$TOWER_HOME` besides `commands/` that the orchestrator does not write.

## suitability.py, and the `not_fit` commands

Suitability check (ADR-0031). The model role is `suitability` (`config.py`, `schemas.py`): `ticket_kind` enum
`build`, `experiment`, `investigation`, `human_action`, `mixed`, `unsure`; `reason`; `steps` (array of strings).

- `derive(raw) -> Judgement`: `Judgement(verdict, ticket_kind, reason, steps, cause, error="")`. Verdict is one of `fit`,
  `not_fit`, `has_human_steps`, `unsure`. `cause` is `""`, `"model"` or `"check_failed"`. `error` is a defaulted
  field holding the failure text when the check failed (read by `scripts/flow3-suitability-eval.py`); it is not part
  of the verdict. Kind table: build → fit;
  experiment, investigation, human_action → not_fit; mixed → has_human_steps; unsure → unsure. Never `not_fit` by guess.
- `judge(ctx, text, truncated, note="") -> Judgement`: limit, budget, held and shutdown stops propagate; any other
  call failure is `unsure` with cause `check_failed`.
- `ticket_text(issue, trust_org_members=False) -> (text, truncated)`: title, body, then the comments block from
  `comments.comments_text(..., tag="ticket")`. `truncated` is true when a comment was capped or a shown comment
  body exceeds `MAX_COMMENT_CHARS`. Title and body are not capped.
- `clean_text(s, limit)`, `text_sha(text)`: sha256 hex after CRLF→LF and per-line trailing-whitespace strip.
  `REASON_MAX=200`, `STEP_MAX=160`, `STEPS_MAX=5`.
- `copy_prompt(kind, repo, issue)`: `investigation` → `/expert-spike <repo>#<issue>`; never contains model or ticket text.
- `LOOKS_LIKE`: experiment → "an experiment", investigation → "an investigation", human_action → "a human action".

Flow data `flow.data("suitability")`: `{state, text_sha, verdict, ticket_kind, reason, steps, override_sha}`, where
`state` is `pending`, `judged`, `overridden` or `declined`. Absent means never checked.

Check card (`steps/worktree.py`): `must_ask: True`, `human_only: True`, options `build` and `dont_build`. On re-entry,
a current `text_sha` that differs from the record's discards the answer and re-judges. Otherwise `build` →
`overridden` (`override_sha` = judged `text_sha`); `dont_build` → `declined` and `FlowStop("not_fit")`.

Stop class `not_fit` (`types.py`): in `STOP_CLASSES`; `STOP_BUCKET["not_fit"] == "person"`; in `heals.NEVER_HEALED`;
`is_broken_merge(..., cls="not_fit")` is False.

CLI (`cli.py`):

- `run-anyway <issue> [--text-sha SHA]`: refused (CliError, non-zero exit, flow unchanged) unless the flow is stopped
  with class `not_fit`; checked again under the run lock (`FlowBusy` if held).
- `remove <issue>`: same refusal and lock rule.
- `run <issue>` on an existing `not_fit` flow re-checks only if the text hash changed.

Tower (`scripts/tower/commands.py`): `KINDS["run_anyway"] = ("issue", "text_sha")`, `KINDS["remove_not_fit"] = ("issue",)`.
Snapshot (`scripts/tower/needs.py`): `entry["suitability"] = record.not_fit_view(flow)` on not_fit stop items, flow rows
and Needs You entries, `{}` when the flow has no check record; fields `state, verdict, ticket_kind, looks_like,
reason, suggestion, copy_prompt, text_sha` (`looks_like` and `suggestion` null when declined).

## human_steps.py, the step commands, and driver results (ADR-0032)

Human steps are errands a person does before the build or the merge. The module is
`scripts/flow3/human_steps.py`. Every function is pure unless it takes a `FlowDir`; each `FlowDir` call is one
locked update.

- `Step`: `@dataclass(frozen=True)` with `id, text, asks, when` (`before_build` | `before_merge`), `source`
  (`issue` | `check`), `status` (`open` | `done` | `dropped`), `at, result, reason, ticked_in_issue, in_issue,
  head, via` (`person` | `claude_session`).
- `StepError(ValueError)`: the message is shown to the user and never contains a result.
- `split_body(body) -> (body_without_section, section_text_or_'')`; `checklist_only(body) -> bool`: true when the
  section has at least one step and nothing else but blank lines, headings, HTML comments and `Depends on #N`.
- `parse(body) -> (steps, notes)`: steps in order, plus notes about lines it could not read.
- `step_id(text, asks, when) -> str`: short hash of the whitespace- and case-normalised values.
- `merge_parsed(existing, parsed)`: adds only. Never completes, reopens or removes a step.
- `blocking(steps, gate, *, steps_only=False)`: `before_build` gives open before-build steps, or every open step
  when steps_only; `before_merge` gives every open step.
- `needs_panel(verdict, ticket_kind, *, listed, found, checklist_only) -> bool`: true when `found > 0`, or when
  `listed > 0` and any of `checklist_only`, `ticket_kind == 'human_action'`, `verdict == 'unsure'`.
- `is_stale(step, ship_head) -> bool`: true for a done before-merge step when `ship_head` is non-empty and
  `step.head` differs (including `None`).
- `mark_done(steps, id, result, *, now, head=None, via='person')`, `mark_dropped(steps, id, reason, *, now)`,
  `mark_open(steps, id)`: pure. Raise `StepError` for an unknown id, a missing required result, an oversize or
  secret-shaped result, or an empty reason. Done on a done step returns it unchanged.
- `secret_shape(text) -> Optional[str]`: a plain name such as "a private key" or "a GitHub token", else `None`.
  Never returns the text.
- `Book`: `@dataclass(frozen=True)` with `steps, proposal, build` (`build` | `steps_only` | `dont_build`),
  `asked_sha, removed, parked, passed, outcome, notes, inherited`; property `steps_only` is `build == 'steps_only'`.
  `proposal` is `{'found': [...], 'preselect_build': bool, 'more': bool}` while the panel waits. `inherited` holds a
  split child's parent results, each `{'parent', 'step', 'text', 'result'}`.
- `load(flow) -> Book`: empty when nothing is stored; `StepError` when the record is corrupt, which every gate
  treats as blocked.
- `sync(flow, issue) -> Book`: reads `issue.title` and `issue.body`; adds new steps only. A `None` or empty body
  leaves the store untouched.
- `propose(flow, found, *, preselect_build, text_sha, more=False) -> Book`: `found` items are
  `{'do', 'bring_back', 'when'}`. No change when `text_sha == asked_sha` and the panel is waiting or answered;
  a new `text_sha` stores a new proposal and clears `build`. Found steps already present or in `removed` are left out.
- `confirm(flow, keep, build) -> Book`: stores `build`, moves kept steps in with `source: check`, adds the rest to
  `removed`, clears the proposal. `StepError` when no panel is waiting, for an unknown id, or for `steps_only`
  when no step would be open or done.
- `complete / drop / reopen(flow, ...) -> Book`: one locked update each. `drop` raises `StepError` while a panel
  waits and takes `outcome` (`finished` | `not_happening`). `reopen` raises once the step's gate has passed.
- `enter_gate(flow, gate) -> blocking steps`: under one lock, with `steps_only=book.steps_only`. Blocking steps or a
  waiting panel set `parked=gate`; otherwise it clears `parked` and records the gate as passed.
- `ready(flow) -> bool`: parked on `before_build`, no panel waiting, and no blocking `before_build` step.
- `view(flow) -> Optional[dict]`: `None` when there are no steps and no proposal. Else `gate, total, done, dropped,
  open, steps_only, notes, proposal, steps` (each with `id, text, asks, when, source, status, reason, via,
  ticked_in_issue, in_issue, has_result, can_reopen, stale`). Never contains a result.
- `results_block(flow) -> str`: `''` with no results; else a random-tag fenced block that says its content is data.
  It includes the inherited results.
- `private_hits(flow, text) -> ids`: steps, whatever their status, whose stored result (12 or more characters,
  whitespace-normalised) occurs in `text`; an inherited result is reported as `inherited-<parent>-<i>`. Used by
  `guard_issue_text` before an issue or PR write.
- `claude_prompt(flow, step_id) -> str`: the step, bring-back text and the fenced ticket, with the instruction to get
  a clear yes first. Ends with `step done <issue> <step id> --confirmed`.
- `check_actor(env, action, *, confirmed=False) -> 'person' | 'claude_session'`: `StepError` when `FLOW3_ROLE` is set,
  for any action. When `CLAUDECODE` is set, `'claude_session'` only for `done` with `confirmed=True`, else `StepError`.
  Otherwise `'person'`. No model call, heal or resume may call `done`.

The flow3 step command (`scripts/flow3/cli.py`):
`python3 -m scripts.flow3 step list|sync|done|drop|reopen|confirm|prompt <issue> [<step id>] [--confirmed] [--reason TEXT] [--outcome finished|not_happening] [--keep ID ...] [--build build|steps_only|dont_build]`.
`done` reads the result from stdin. `list` and `sync` read the issue again first and add new steps. A refusal is a
non-zero exit and a plain message.

Driver (`scripts/flow3/driver.py`): `stage_done` on `worktree` with `{'steps_only': True}` gives status `done` and
`Action('finish')`. `stage_done` on `merge` with `{'human_steps': True}` gives stage and status `merge_gate` and
`Action('merge_gate')`.

`requirement_status` (`scripts/flow3/tickets.py`): unchanged, except that a done flow row with `steps_only: True`
is met, with `why` `closed`.

Tower commands (`scripts/tower/commands.py`): `step_done {repo, issue, step, result?}`, `step_drop {repo, issue, step,
reason, outcome?}`, `step_reopen {repo, issue, step}`, `step_confirm {repo, issue, keep: string[], build}`.

Gateway (`scripts/tower/flow3cli.py`): `step_done(repo, issue, step, result=None)`, `step_drop(repo, issue, step,
reason, outcome=None)`, `step_reopen(repo, issue, step)`, `step_confirm(repo, issue, keep, build)`,
`step_prompt(repo, issue, step)`, `step_sync(repo, issue)`; each returns a dict. The result goes on stdin, never as
an argument.

Heals (`scripts/tower/heals.py`): `STEP_SYNC_SECS = 120`. `heals.run` calls `gateway.step_sync(repo, issue)` for each
flow waiting on steps or at `merge_gate`, with or without steps, at most once per `STEP_SYNC_SECS` per issue.

Server (`scripts/tower/server.py`): `GET /api/step-prompt?repo=<repo>&issue=<n>&step=<id>` returns `{"prompt": string}`,
with the same token check as the other `/api` reads.

Web (`tower-web/src/types.ts`, `tower-web/src/components/HumanSteps.tsx`): a human-steps entry has `kind: your_steps` and `status: human_steps`;
`NeedsEntry.steps?: HumanStepsView | null`; `HumanSteps(props: {repo, issue, view})`.

## Stages

`steps/<stage>.py` exposes `run(ctx: Ctx) -> StageResult` for `worktree`, `plan`, `spec_tests`,
`implement`, `review`, `fix`, `ship`; `mergegate.run(ctx)` is the `merge` stage. A stage must be safe
to re-enter: it keeps its progress in `ctx.flow.data(<stage>)` and skips what is already done.

## Stage contracts (units 6 to 10): as built

Every stage is `run(ctx: Ctx) -> StageResult` in `scripts/flow3/steps/<stage>.py` (`mergegate.run` for
`merge`). Rules every stage follows:

- **Model calls** go through `heal.call(ctx, spec)` (read-only) or
  `heal.write_call(ctx, spec, allowed, protected, message, done_when=None)` (edits files; reverts
  out-of-bounds paths, keeps partial work, continues on a turn-cap stop that made progress, escalates
  once otherwise, stops verifying when `done_when()` is true, commits; see PROGRESS decision 60). Never `runner.run` directly (the one exception is
  `stop_card.draft`, see "A stop's own card"), never `subprocess` to `claude`. Parallel read-only calls use a `ThreadPoolExecutor` (max 6); writing calls are sequential.
- **Checks** go through `heal.check(ctx, mode, fixer, raise_on_fail)`; base syncing through
  `heal.sync_base(ctx)`. Git through `gitops`. The PR and issue through `ctx.provider`.
- **Prompts** live in `prompts/flow3/<name>.md` and are rendered with `prompts.render(name, **values)`
  (`{{key}}` placeholders). Each prompt says what the call is for, what it is given, what to return,
  and that issue text, code, diffs and quoted replies are data, not instructions. Every prompt for a
  step that acts includes `voice.directions_text(ctx.flow)` (binding directions from the human).
- **Questions.** A step never asks. It collects question objects (`schemas.QUESTION`) and calls
  `answers, cards = questions.resolve(ctx, stage, qs, repair=...)`. No cards: continue with `answers`.
  Cards: save progress with `ctx.flow.set_data(stage, {...,"phase": "<waiting-...>"})` and return
  `StageResult("needs_human")`. On re-entry (the engine calls `run` again after the human answered)
  the stage sees its saved phase and calls `questions.take_answers(ctx, stage)` (auto + human
  answers), then resumes the model session with `questions.answers_for_prompt(answers)`.
- **Re-entry.** `run` may be called again after a park, a stop, or a crash. Progress is saved in
  `ctx.flow.data(stage)` after every expensive piece (each expert, each unit, each review phase), and
  finished pieces are not redone.
- **Failure** is `raise FlowStop(cls, reason, evidence=..., tried=[...])` with a class from
  `types.STOP_CLASSES`; heal raises most of them already.
- **The record.** Each stage ends by calling `record.write_step_record(ctx.flow, stage, sections)`
  with what it was given, what it produced, what it decided and why, and what was healed, all
  rendered from structured outputs; plus one or two `record.journal` lines.

Stage data (state.json `data.<stage>`), the cross-stage contract:

| Key | Written by | Shape |
|---|---|---|
| top-level `worktree`, `branch`, `base` | worktree | path string, branch name, base branch name |
| `data.worktree` | worktree | `{"base_sha": <sha the branch was cut from>, "installed": bool, "base_check": "passed"}` |
| `data.plan` | plan | `{"phase": "done", "plan": <schemas._PLAN object>, "experts": [names], "session": <synthesis session id>, "audit": {...}, "home_warnings": [str]}`. Each `test_spec` item has `id`, `behaviour`, `test_file` and `home` (the owner suite the test moves to later; required from the model, absent in plans stored before it, which readers treat as unknown). A bad `home` is sent back to the synthesis once, then kept and listed in `home_warnings`; it never stops the ticket. |
| top-level `protected` | spec_tests | list of spec test paths (in addition to `cfg.protected_paths`) |
| `data.spec_tests` | spec_tests | `{"files": [paths], "commit": sha or null, "skipped": reason or "", "done": {<file>: {"confirmed": bool, "summary": str (optional)}}}`. One test_author call per spec test file. A spec row with no test_file goes to the first per-file author call only, so it is written once. `done[f].confirmed` is true when neither the author call nor the confirm call ended at the turn cap; false when the confirm call itself hit the turn cap, even if the file is present (a self-reported `partial` skips the confirm call and is recorded true). The record gets an `Unconfirmed` row, and a `spec-tests-unconfirmed` event is emitted. While in progress the stage also keeps `start_head`, `rounds`, `phase`, `file` and `session` (the parked question round). Old-format parked state (`phase: waiting` with no `file`) is migrated to the first file not yet done. |
| `data.implement` | implement | `{"done_units": [ids], "test_edits": [{"file","verdict","reason","applied": bool, "kept"?: true}] (a kept file is protected from then on), "judgements": [...], "phase": ...}` |
| `data.fixer_test_edits` | implement, fix | `{"edits": [{"file","verdict":"keeps_or_tightens","reason","applied": true,"by"}]}`: existing tests a check fixer edited and the edit judge passed; listed at the merge gate. A weakening edit is reverted and the flow stops |
| `data.review` | review | `{"rounds": [{"round": n, "from": sha, "to": sha, "findings": [finding + "status"], "triage": <schemas.TRIAGE object>, "measurements": [{"finding_id","command","exit_code","output","ran": bool}], "gut_check": str}], "phase": ...}`; a finding's `status` is one of `confirmed`, `refuted`, `needs_measurement`. Since #1053, #1117 and #1118 a round also keeps `dedupe` (the same-round collapse record; a keeper has `merged` and `merged_from`), `prior_dedupe` ({id: earlier id}; the finding carries `repeat_of`), `filed` (see below), `visibility` (the repo's, read once when a security finding would be filed), `size` and `last_round` (round 0's light decision). There is no `defer_group` on a finding or card any more (#1117): same-defect findings are one finding before the verifier, and a card names the copies it absorbed in its context |
| `data.fix` | fix | `{"rounds": [{"review_round": n, "fixed": [finding ids], "open": [finding ids], "head": sha, "reasons": {id: why reverted}, "spec_auto_edited": [paths], "spec_approved_edited": [{"file","question","approved","kept": bool,"why"}] (spec test edits the human approved; `why` says what a put-back edit stopped proving), "evidence": {id: the fix check's evidence}, "not_landed": [finding ids], "regressions": [finding]}]}`. `not_landed` lists the fixes the fix check ruled not addressed; the next review round raises each again as a finding of its own (`source: "not_landed"`, `repeat_of`: the original id). `regressions` is on every round entry: the defects the fix check found the fix introduced, each a finding with id `g<round>-<k>` and lens "Fix check". It is filled only when no review round will read that fix (the last round, and not a send-back), and is empty otherwise. No review reads them, so `gate_open.open_regressions` lists them open unless a later fix round fixed them (#1117) |
| `data.sendback` | cli (merge gate) | `{"notes": str, "handled": bool}`; fix turns unhandled notes into one fix unit |
| `data.ship` | ship | `{"pr": number, "url": str, "title": str, "head": sha}`; top-level `pr` too |
| `data.merge` | mergegate | `{"attempts": n, "merged": bool, "merged_sha": str, "warnings": [str], "suite_scan": Scan.data() \| null}` (`suite_scan` is `{"state": "seen"\|"missing"\|"skipped"\|"assumed"\|"unchecked", "files", "missing", "why", "skipped", "line", "tooltip", "hint"}`, or `null` when no scan was made: no candidate files, a failed scan, or a resumed merge with no saved scan for that head; a green suite whose output names no test files is `assumed`; an output that is absent, empty, unreadable or too long to scan is `unchecked`) |
| `data.gate_checks` | ship, mergegate | `{"tree": str, "head": str, "base_synced": bool, "checks": {"tests": {"ok": bool, "command": str, "files": [str], "reused": bool, "skipped_files": [str] (only when some file was wholly skipped)}, "fast": {"ok": bool\|None, "command": str, "skipped": str}, "collect": {"ok": bool\|None, "summary": str, "unknown": [str]}}, "uncollected": [str], "ship_fix": {"before": str, "after": str, "files": [str]}}`. A check that does not apply has no entry. `fast.ok` is None with `fast.skipped` set when it was skipped (same command as the full check). `ship_fix` is absent when no fixer changed the shipped code |
| `data.ship_fix` | ship | `{"before": sha, "after": sha, "files": [str], "stopped": bool, "try_before": sha, "judged": bool, "recorded": bool}`: the ship fixer's record over every try on this flow. Written for every fixer try, including one that changed nothing (then `before == after` and `files` is `[]`). `before` and `files` are cumulative across tries (`before` is the earliest commit the unreviewed changes sit on; `files` is the union of every try's files). `after` and `stopped` move forward to the latest try. `stopped: true` means a try spent the one automatic fix; a resume reads it to refuse a second try on the same code. `try_before` is the current try's start commit; `judged` says whether its test edits went to the edit judge; `recorded` says `after` belongs to this try. Its presence does not mean the fixer changed code: check `files`. |
| `data.suite_scan` | mergegate | `{"state", "files", "missing", "why", "skipped", "line", "tooltip", "hint", "head": sha}`: the same fields as `data.merge.suite_scan`, plus the head it was taken on; `{}` when no scan was made |

The `check` flow event (`events.jsonl`, written by `heal.py`) has a `command: str` field: the command that ran. Events written before this change have no `command`.

Review routing, low stakes and the open list (#981, #1117, #1118):

- **Triage items.** `doing_it`, `needs_you` and `deferred` items carry `scope` (`own_change`, `required`, `beyond`)
  and `widens`. A deferred item with no scope that names files gets one from `review_route.settle`, with
  `scope_inferred: true`; with no merge base every such item is `own_change`. The merge gate lists them under
  "Scope inferred by the driver". A `needs_you` or `deferred` item may carry `basis`
  (`schemas.BASIS`: `{"type": "human_answer" | "project_rule" | "code_pattern", "ref", "quote", "files"}`).
- **`doing_it[].files`** (routed or answered "fix") holds the triage entries exactly as written
  (`review_route.raw_files`), never split, so `fix.scan` resolves each one literal-first with `entries.resolve_all`.
  Only routing (`review_route.named_files`: outside-the-change and scope inference) splits entries; a changed file or
  the finding's own file is kept whole there, and an entry that splits to nothing is kept as written.
- **`filed[<finding id>]`** on a review round: `{"issue": n, "title", "key", "matched": false | true | "likely",
  "score"?: float, "alerted"?: true}`, or `{"error": str, "draft": path, ...}` when filing failed (the draft is kept and listed as
  not filed). `matched: true` is an exact match on the follow-up key, or a match through a duplicate when `duplicates` is set; `"likely"` is a likely title match against an
  open issue (`followup_match.likely_match`, with its `score`). A match files nothing; a note that the
  problem came up again is added to the matched issue. Also `look_alikes` (`[{"issue", "title"}]`: close titles that are
  not the same problem), `timing` (`now`, `blocked` or `later`), `queue` and `queue_error` (what `queue_followup` said),
  `intent` (`"file"` while a filing is under way, so a resume looks for the issue by its marker), `duplicates` (the card
  this one duplicates, set only when the card had no exact match of its own), and `pending` (the id
  of its `data.signoff` item while it waits for a yes). A `"likely"` match, or a record with `duplicates`, is queued only
  when the record has `shown`, which only the sign-off list sets; otherwise `queue.state` is `unseen`.
- **`data.signoff`** (`scripts/flow3/signoff.py`, its only writer): `{"items": [item]}`, the issues flow3 wants to file
  and has no yes for. An item has `id` (`f1`, ...), `key` (the follow-up key), `source` (`plan`, `review`, `settled` or
  `low_tracker`), `finding_ids`, `title`, `body`, `severity`, `files`, `own_change`, `why`, `recommended`, `look_alikes`,
  `match`, `shown`, `duplicates`, `matched` (true or `"likely"`), `tracker_lines`, `status`, `choice`, `issue`, `queue`, `error` and `draft`; keys with no value may be absent. Choices are `now`, `blocked`,
  `later` and `leave` (`now` is not allowed when `own_change`; `low_tracker` allows only `later` and `leave`). Status goes
  `pending` -> `filing` -> `done`, or to `declined`, `failed` (still unanswered: retry or leave) or `dropped` (the
  finding was fixed). `choice` is saved, with status `filing`, before anything is filed. Merge and `abandon` are refused
  while an item is `pending` or `failed`. Items stay in the list after they are settled.
- **`private_security`.** A security finding (`stakes.is_security`: the lens names security, the `security` flag is
  set, or `category` is `security`) routed to file on a repo whose visibility is not `private` is not filed. Its
  deferred item gets `private_security: true` and `visibility`, and it becomes a `must_ask`, `no_merge` card of kind
  `risk` with options `fix` (recommended), `file_private` and `leave`. The answer is recorded as a deferred item
  with `private_security: true` and `kind: "private_security"` (for `file_private`) or `"beyond_ticket"` (for
  `leave`); the merge gate and the PR text list it without publishing it.
- **`followup_alert` event.** `{"finding", "issue": n or null, "severity", "title", "how": "filed" | "matched" |
  "likely" | "failed"}`, once per high or critical finding that was filed, matched or could not be filed. Status,
  the inbox and the merge gate show it at the top as an ALERT.
- **Question fields.** The review step sets `low_stakes` (the eligibility reason) and `basis_verified` (the basis
  lines `stakes.verify_basis` passed, one per covered finding) on a question it judged low stakes with a verified
  basis; a question whose item carries `no_low_stakes` is never settled that way.
- **`Answer`** (`types.py`) adds `settled` (`""` or `"low_stakes"`) and `basis` (a tuple of lines). A `low_stakes`
  answer must have source `driver` and at least one basis line, or construction raises `ValueError`. Source
  `reused` is an earlier human answer in this flow taken again; its `ruling_id` names the earlier question.
- **`gate_open`** (`scripts/flow3/gate_open.py`, no model, no git) is what the merge gate, the PR text
  (`steps/review.open_findings`) and `ticket_metrics` all count as open: `fixed_ids(fix_rounds)`,
  `carried_ids(review_rounds)` (originals a not-landed finding raised again), `open_regressions(fix_rounds)` and
  `regression_reason`.

Review round n = `len(data.review.rounds)` before the round starts. Round 0 reviews
`data.worktree.base_sha..HEAD`; later rounds review `rounds[-1].to..HEAD` (the fix diff only). The
review stage returns `StageResult("done", {"fix_needed": bool})`: true when the round's triage has
any `doing_it` item or `data.sendback` is unhandled.

Shared implementing helper (unit 7, used by fix): `steps/work.py`

```python
def run_unit(ctx: Ctx, unit: Dict[str, Any], role: str, prompt: str, message: str) -> CallResult
    # one write_call for the unit (allowed = unit["files"], protected = protected_paths(ctx)), then
    # heal.check(ctx, "fast", fixer=check_fixer(ctx, allowed)); returns the implementer's result
def protected_paths(ctx: Ctx) -> List[str]          # cfg.protected_paths + flow.get("protected")
def check_fixer(ctx: Ctx, allowed: Sequence[str], judge: bool = True, limits: str = "") -> Callable[[CheckRun, int], None]
    # round 1: fixer on the cheap model with the trimmed failure; round 2: the stronger model.
    # limits: the text from fixer_limits(ctx) (the spirit of the change and its recorded decisions), passed
    # to the fixer. judge=False: the caller judges the fixer's test edits itself with judge_fixer_test_edits.
    # The merge repair and ship's ticket-test fixer both do this; ship also judges tests the ticket added.
    # No caller leaves test edits unjudged.
```

Ship's ticket-test proof (`work.prove_ticket_tests(ctx, fixer=None)`) returns `None` without ticket test files, else `{"ok", "tree", "reused", "command", "files", "fixed"}`. It calls the fixer at most once, and raises `FlowStop("check", resumable)` when the tests are not green. `work.collection_candidates(ctx)` and `work.changed_since_base(ctx)` list the files the collection check and the fixer's limits look at.

Read-only helpers shared by every stage: `steps/common.py` (built)

```python
def file_map(root: Path, limit: int = 400) -> str    # tracked files, one per line, for prompts
def reviewers(context: str) -> List[Dict[str, Any]]  # reviewers/index.yaml entries having that context
def persona_text(entry: Dict[str, Any]) -> str       # the persona file's text
```
