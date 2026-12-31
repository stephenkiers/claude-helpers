import type { StoredColor } from "./components/repoColors";
import type { BoardSearch } from "./routes/board/boardSearch";

export type CommandKind =
  | "reply"
  | "answer_option"
  | "merge"
  | "resume"
  | "release_resume"
  | "commit_resume"
  | "commit_release_resume"
  | "abandon"
  | "signoff"
  | "recheck"
  | "resume_note"
  | "raise_budget"
  | "read_note"
  | "say_note"
  | "add"
  | "close_epic"
  | "set_priority"
  | "set_requires"
  | "pause"
  | "retire_precedent"
  | "make_rule"
  | "hold"
  | "release"
  | "start_split"
  | "run_anyway"
  | "remove_not_fit"
  | "step_done"
  | "step_drop"
  | "step_reopen"
  | "step_confirm";

export type HoldScope = "ticket" | "epic" | "repo";

/**
 * A hold on a ticket, an epic's group or the whole repo (scripts/flow3/hold.py `Hold`), or the
 * `shutdown` hold of a graceful shutdown, which cannot be released.
 */
export interface Hold {
  id: string;
  repo: string;
  scope: HoldScope | "shutdown";
  target: number | null;
  reason: string;
  placed_at: string;
  placed_by: string;
}

/** A hold someone placed, so it can be released. */
export type PlacedHold = Hold & { scope: HoldScope };

export function isPlacedHold(hold: Hold): hold is PlacedHold {
  return hold.scope !== "shutdown";
}

/**
 * Why flow3 did not run a ticket (scripts/flow3/suitability.py, scripts/tower/needs.py
 * `suitability`). Judged: the check found it not fit to run. Declined: the human chose not to
 * build it when asked. Only a not_fit stop carries one.
 */
export type Suitability =
  | {
      state: "judged";
      verdict: "not_fit";
      ticket_kind: "experiment" | "investigation" | "human_action";
      looks_like: string;
      reason: string;
      suggestion: string;
      copy_prompt: string;
      text_sha: string;
    }
  | {
      state: "declined";
      reason: string;
      copy_prompt: string;
      text_sha: string;
    };

/** True when an entry is a ticket flow3 should not run (a not_fit stop). */
export function isNotFit(
  entry: { suitability?: Suitability | null } | null | undefined,
): entry is { suitability: Suitability } {
  return !!entry?.suitability?.state;
}

/** A whole number 0-100 (scripts/flow3/tickets.py); higher runs first. */
export type Priority = number;
/** The kind words the reply API and `kind:` keys use (scripts/tower/server.py). */
export type NeedsKind = "question" | "merge_gate" | "stop" | "human_steps";
/**
 * The kind a "This card isn't helping" note is filed under: the card's real type (scripts/tower/server.py
 * `_card_feedback`). question, merge_gate and stop are the older names and stay accepted so saved notes read the same.
 */
export type FeedbackKind =
  | "question"
  | "merge_gate"
  | "stop"
  | "human_steps"
  | "launch_failed"
  | "ready_to_close";

/** When a step has to be done: before the build starts, or before the merge. */
export type StepWhen = "before_build" | "before_merge";
/** Where a step stands. */
export type StepStatus = "open" | "done" | "dropped";
/** Who recorded a step. */
export type StepVia = "person" | "claude_session";
/** How a ticket's steps end it: build it too, only the steps, or not at all. */
export type StepBuild = "build" | "steps_only" | "dont_build";
/** What a last drop says the ticket's outcome is. */
export type StepOutcome = "finished" | "not_happening";

/** One step a person does by hand (scripts/flow3/human_steps.py `view`). */
export interface HumanStep {
  id: string;
  text: string;
  /** What to bring back, or null when nothing is asked. */
  asks: string | null;
  when: StepWhen;
  source: "issue" | "check";
  status: StepStatus;
  reason: string | null;
  via: StepVia | null;
  ticked_in_issue: boolean;
  in_issue: boolean;
  /** True when a stored result exists; the result itself is never sent to Tower. */
  has_result: boolean;
  can_reopen: boolean;
  /** A done before-the-merge step whose code changed after it was done. */
  stale: boolean;
}

/** A step the suitability check found, waiting for the human's confirmation. */
export interface HumanStepProposalItem {
  id: string;
  text: string;
  asks: string | null;
  when: StepWhen;
}

export interface HumanStepsProposal {
  found: HumanStepProposalItem[];
  preselect_build: boolean;
  /** True when more steps were found than are listed. */
  more: boolean;
}

/** GET flow human steps (scripts/flow3/human_steps.py `view`). */
export interface HumanStepsView {
  /** The gate the flow is parked on, or null. */
  gate: StepWhen | null;
  total: number;
  done: number;
  dropped: number;
  open: number;
  steps_only: boolean;
  /** Lines flow3 could not read, shown as they are. */
  notes: string[];
  proposal: HumanStepsProposal | null;
  steps: HumanStep[];
}

export interface CardOption {
  id: string;
  label: string;
  consequence: string;
  needs_text?: boolean;
  /** Per-option impact, #639 */
  impact?: string;
  /** What can go wrong under this option; always shown in full, apart from the consequence. */
  risk?: string;
  /** Issues affected by choosing this option, #679. `how` is optional (docs/tower/PLAN.md). */
  affects?: { issue: number; how?: string }[];
}

/** The stances `stanceLabel` names; any other non-empty string is shown as-is (plan Q6). */
export type Stance = "hold" | "moved" | "absent";

export interface Expert {
  who: string;
  favours: string;
  why: string;
  /** Opposers of an option; lane A's questions.py. `problem` is optional (docs/tower/PLAN.md). */
  criticisms?: { option: string; problem?: string }[];
  stance?: Stance | (string & {});
  /**
   * `reply`, `was` and `absent_reason` are produced by flow3's questions.py and rendered by its CLI
   * card text. Tower does not render them yet; they stay typed so a reader can adopt them.
   */
  reply?: string;
  was?: string;
  absent_reason?: string;
}

export interface Similar {
  key: string;
  ts: string;
  issue?: number;
  kind?: string;
  themes?: string[];
  question?: string;
  answer_text?: string;
  reason?: string;
}

export interface QuestionCard {
  id: string;
  status: string;
  kind: string;
  stage: string;
  ticket: { issue: number; title: string; purpose: string; stage: string };
  decision: string;
  why: string;
  options: CardOption[];
  experts: Expert[];
  /** flow3 treats the recommendation as optional: an empty or missing value means none. */
  recommended?: string | null;
  /** The option a deciding principle points to, shown on a low-trust card and never applied. */
  principle_pick?: { principle_id: string; option_id: string } | null;
  themes: string[];
  similar: Similar[];
  /** Impact of this question, #676 */
  impact?: string;
  outcome?: string;
  risk?: string;
  reversible?: boolean;
  /** Set when the question was put again on the human's feedback: what the new version changes. */
  what_changed?: string;
  /** On a check card: what flow3 heard in a typed answer it could not act on ("This is what I heard: ..."). */
  open_reason?: string;
  /** The id of the card this one follows, when a typed answer to that card needs a confirmation. */
  followup_of?: string;
  /** An earlier answer in the same epic that bears on this question. Context only, never applied. */
  earlier?: EarlierAnswer | null;
}

/** An epic ruling shown on a similar card (scripts/flow3/epic_rulings.py `EpicNote`). */
export interface EarlierAnswer {
  ruling_id?: string;
  issue?: number;
  /** "stated" for a rule the human stated, not an answer to a card. */
  source?: string;
  question?: string;
  answer_text?: string;
  option_id?: string;
  reason?: string;
  /** The human's own words, with no option chosen. */
  free_text?: boolean;
}

/** How a reply was taken for one card (scripts/flow3/questions.py `reply_entries`). */
export type ReplyHow =
  | "option"
  | "read_as"
  | "own_words"
  | "sent_back"
  | "followup"
  | "reposed";

export interface ReplyEntry {
  question_id: string;
  how: ReplyHow;
  text: string;
}

/** What a blocked implement fixer is stuck on (a protected spec test file), for a stop entry. */
export interface StopBlocked {
  needs: string;
  what?: string;
  said?: string;
  files: string[];
  log?: string | null;
  log_tail?: string | null;
  /** True when every file was already released once; the release is not offered again. */
  released?: boolean;
}

/** Where a needs entry stands: the status the server gives it (scripts/tower/needs.py). */
export type NeedsStatus =
  | "waiting_human"
  | "merge_gate"
  | "stopped"
  | "launch_failed"
  | "ready_to_close"
  | "human_steps";

export type FollowupChoice = "now" | "blocked" | "later" | "leave";

/** An issue flow3 wants to file and has no yes for (scripts/flow3/signoff.py `public_rows`, #1290). */
export interface Followup {
  id: string;
  title: string;
  why: string;
  severity: string;
  /** pending, failed, or filing: a filing cut short, which already has its `choice`. */
  status: "pending" | "failed" | "filing";
  recommended: FollowupChoice | null;
  /** The choices this item allows, each with what it does. */
  choices: { id: FollowupChoice; text: string }[];
  choice: FollowupChoice | null;
  /** The existing issue about the same problem, when there is one. */
  issue: number | null;
  /** How the existing issue matched: true for an exact match, "likely" for a title match, null when none. */
  matched?: true | "likely" | null;
  /** The finding id (r<round>-<n>) this item's card says it duplicates, when there is one. */
  duplicates?: string | null;
  /** Issues with a close title that are not known to be the same problem. */
  look_alikes: { issue: number; title: string }[];
  /** How many low-severity lines a tracker item holds; 0 for any other item. */
  lines: number;
  error: string | null;
  /** Where a failed filing's text is kept. */
  draft: string | null;
}

/**
 * One thing waiting on the human (scripts/tower/needs.py `queue`). `kind` is the one definition of why
 * (NeedsYouKind); `status` is the flow or ticket state it came from. Flow, stage and since are null for
 * entries that have no flow (launch_failed, ready_to_close).
 */
export interface NeedsEntry {
  repo: string;
  issue: number;
  kind: NeedsYouKind;
  status: NeedsStatus;
  priority: Priority;
  cards: QuestionCard[];
  waiting_secs: number;
  title: string;
  flow: string | null;
  stage: string | null;
  since: string | null;
  reason: string | null;
  /** Stop class (e.g. check, limit) and the stop record's evidence, for a stop entry. */
  cls?: string | null;
  evidence?: unknown;
  /** Blocked-fixer detail for a stop entry, when the stop is a blocked fixer. */
  blocked?: StopBlocked | null;
  /** The stopped ticket's worktree path, for a stop entry. */
  worktree?: string | null;
  /** Uncommitted files in a stopped ticket's worktree. */
  dirty?: string[] | null;
  /** The subset of `dirty` that is protected (marked in the commit prompt, not blocked). */
  dirty_protected?: string[] | null;
  /** What is unfinished in the worktree (a merge, conflict, rebase or detached HEAD), or empty. */
  git_in_progress?: string | null;
  /** The latest refused resume of this stop, from its tried list, or empty. */
  last_refusal?: string | null;
  epic?: string | null;
  tags?: string[];
  enriched?: boolean;
  /** On merge gates: flow3's recorded ship head, or null when none is recorded. */
  head?: string | null;
  /** The holds covering this entry's flow; empty when none. */
  held_by?: Hold[];
  /** Why the flow was not restarted after a shutdown. */
  shutdown_skip?: string;
  /** The Needs You score (scripts/flow3/score.py): the sum of score_parts; the server orders by it. */
  score?: number;
  /** The score's whole-number parts; `priority` is the effective (inherited) priority. */
  score_parts?: {
    priority: number;
    age: number;
    quick_return: number;
    kind: number;
    broken_merge: number;
  };
  /** When the human last answered this ticket before the card arrived (ISO time), or empty. */
  last_answer?: string;
  /** Set on a not_fit stop entry: why flow3 will not run it. */
  suitability?: Suitability | null;
  /** The human-steps view when kind is 'human_steps'. */
  steps?: HumanStepsView | null;
  /** A stop whose branch has commits made after it stopped (flow3 inbox), so its evidence may be out of
   * date. Not the board rows' age-based `stale`. */
  stale?: boolean;
  /** How many commits came after the stop, or null when git cannot say. */
  commits_since?: number | null;
  /** Plain wording for a stop card (scripts/flow3/stop_copy.py), computed when the stop is read. */
  copy?: StopCopy | null;
  /** scripts/tower/needs.py `group_of`: needs (waits on you), finished (work already done) or waiting. */
  group?: NeedsGroup;
  /** Why an entry is finished or waiting, in plain words. */
  group_why?: string;
  /** For a waiting entry: the ticket that would unblock it, or null when the stop names none (#1397). */
  waiting_on?: number | null;
  /** The last `flow3 recheck` run against this stop, or null when none (#1398). */
  recheck?: RecheckResult | null;
  /** True while a recheck of this stop is running; a resume is refused until it ends. */
  recheck_running?: boolean;
  /** What a person can do about a stop, in order (scripts/flow3/stop_actions.py `actions_for`; #1398). */
  actions?: StopAction[] | null;
  /** The stop's own card, checked by flow3 on every read; null shows the fixed wording (#1420). */
  card?: StopCard | null;
  /** The commit the stop and its actions were made at, or null when none was recorded. */
  made_at?: string | null;
  /** The flow's folder under the flow home (its logs), for a stop entry (#1398). */
  flow_dir?: string | null;
  /** Whether Put away (flow3 abandon) can stop this flow; if not, why and the command to copy instead. */
  put_away?: PutAway;
  /** Issues flow3 wants to file and has no yes for, on a merge gate or a stop (#1290). */
  followups?: Followup[] | null;
  /** The tickets that wait on this one; null when the ticket registry could not be read. Not `waiting_on`,
   * which is the ticket this one waits for. */
  waited_on_by?: number[] | null;
}

/** One action of a stop, from flow3's closed table. The server refuses any kind outside it. */
export interface StopAction {
  kind: string;
  label: string;
  /** What pressing it does, in plain words; shown before anything is sent. */
  effect: string;
  recommended: boolean;
  /** resume_note: a note to start from. */
  note?: string;
  /** raise_budget: a suggested new limit. */
  usd?: number;
  /** A kind this Tower does not know: shown without a button. */
  unknown?: boolean;
}

/** What flow3 made of words typed on a stop card (scripts/flow3/stop_note.py). Nothing has been run. */
export interface NoteProposal {
  action: StopAction | null;
  heard: string;
  /** True when the words were saved as a direction, because no action was read from them. */
  saved: boolean;
  why: string;
}

export type NeedsGroup = "needs" | "finished" | "waiting";

/** What Put away would drop or stop, from flow3 put_away.summary (#1513). */
export interface PutAwayDrops {
  status: string;
  questions: { id: string; text: string }[];
  pr: number | null;
  steps: { id: string; text: string }[];
  panel_waiting: boolean;
  agents: { role: string; pid: number; verified: boolean }[];
  unknown: ("questions" | "pr" | "steps" | "agents")[];
  merged_hint: boolean;
  /** 12 lowercase hex characters; the confirmation must send it back as `expect`. */
  token: string;
}

/** Put away (`flow3 abandon`) for any flow; `drops` is set when a confirmation is needed (#1513). */
export interface PutAway {
  can: boolean;
  why: string;
  command: string;
  drops?: PutAwayDrops | null;
  merged_command?: string;
}

/** GET /api/merge-gate, from scripts/tower/mergecard.py `build`. */
export interface UnfixedItem {
  id: string;
  title: string;
  copies: string[];
  asked: boolean;
  tried: boolean;
  why: string;
}

export interface UnfixedFindings {
  /** Empty when there is no plain-words grouping; the items are then listed one by one. */
  problems: {
    headline: string;
    points: string[];
    finding_ids: string[];
    severity: string;
    count: number;
    tried: boolean;
    asked: boolean;
  }[];
  items: UnfixedItem[];
}

/** The merge repair view (scripts/flow3/repair_record.py `view`); absent unless a repair ran. */
export interface MergeRepairView {
  headline: string;
  what_failed: string;
  /** The Comparison flow3 made of main and the branch (verdict, reason, ...), or null. */
  comparison: Record<string, unknown> | null;
  rounds: {
    n: number;
    pre: string;
    post: string;
    judged: boolean;
    result: string;
  }[];
  /** The repair's diff as plain text; never render it as HTML. */
  diff: string;
  diff_truncated: boolean;
  /** The command that shows the full diff. */
  diff_command: string;
  /** Existing test files the repair edited. */
  test_edits: string[];
  /** Files the repair touched that the ticket's own diff does not. */
  outside_files: string[];
  check_files?: { files: string[]; state: string; head: string } | null;
}

export interface MergeRecap {
  level: "ok" | "warn" | "danger";
  warnings: string[];
  base: string;
  head: string | null;
  facts: {
    ahead: number | null;
    behind: number | null;
    branched_at: string | null;
    head_at: string | null;
    /** null: unknown, not "none". */
    conflicts: string[] | null;
    base_commits_naming_issue: string[];
    files: { path: string; added: number | null; removed: number | null }[];
    fetched_at: string | null;
  };
  sections: { title: string; lines: string[] }[];
  unfixed?: UnfixedFindings;
  followups?: Followup[] | null;
  waited_on_by?: number[] | null;
  /** The merge repair, when one ran; absent for older data. */
  repair?: MergeRepairView | null;
  /** The frozen-main line while main is red; absent or null otherwise. */
  main_frozen?: string | null;
  cost_usd: number | null;
  pr_url: string | null;
}

export type FlowStatus =
  | "running"
  | "waiting_human"
  | "merge_gate"
  | "stopped"
  | "done";

/** A flow row as scripts/tower/reader.py `_row` sends it (plus server-side additions). */
export interface ReadableFlowRow {
  name: string;
  repo: string;
  issue: number;
  title: string;
  stage: string;
  status: FlowStatus;
  priority?: Priority;
  epic?: string | null;
  in_state_secs?: number;
  stale?: boolean;
  /** Tickets this flow was split into; non-empty means the flow is finished, not waiting on anyone. */
  split_into?: number[];
  worktree?: string | null;
  created?: string;
  last_activity?: string;
  alive?: boolean;
  cost_usd?: number;
  /** Holds covering this flow's ticket; absent or empty when none. */
  held_by?: Hold[];
  /** Why the flow was not restarted after a shutdown. */
  shutdown_skip?: string;
  /** The stop class (e.g. check, limit) of a stopped flow; read by Board.tsx. */
  stop_cls?: string;
  /** The split card, present only when the flow row has a non-empty split_into; else absent. */
  split?: SplitCard | null;
  /** Set on a not_fit stopped flow: why flow3 will not run it. */
  suitability?: Suitability | null;
}

/** The state of one part of a split, in words the card shows (scripts/tower/splitstart.py PART_STATES). */
export type SplitPartState =
  | "not_queued"
  | "waiting"
  | "queued"
  | "running"
  | "needs_you"
  | "stopped"
  | "split"
  | "launch_failed"
  | "done";

export interface SplitPart {
  issue: number;
  title: string;
  state: SplitPartState;
  /** The parts this part waits for. */
  blocked_by: number[];
}

/** A split parent's card (scripts/tower/splitstart.py `card`). */
export interface SplitCard {
  parent: number;
  flow: string;
  started: boolean;
  can_start: boolean;
  closed: boolean;
  parts: SplitPart[];
  /** True when a part's order is unknown (missing or damaged depends_on), read from GitHub at Start. */
  depends_unknown: boolean;
}

/** A flow whose state could not be read (reader.py `_unreadable`): no issue, title or stage. */
export interface UnreadableFlowRow {
  name: string;
  repo: string;
  status: "unreadable";
  error: string;
  worktree?: string | null;
}

export type FlowRow = ReadableFlowRow | UnreadableFlowRow;

export function isReadable(row: FlowRow): row is ReadableFlowRow {
  return row.status !== "unreadable";
}

/** Command lifecycle status (GET /api/command). */
export type CommandStatus =
  | "pending"
  | "running"
  | "ok"
  | "error"
  | "dry_run"
  | "expired"
  | "rejected";

export interface CommandRecord {
  id: string;
  kind: CommandKind;
  status: CommandStatus;
  detail: string | null;
  submitted_at: string;
  finished_at: string | null;
  receipt_id: string | null;
  /** The ticket the command is about; null or absent for repo-wide commands. */
  issue?: number | null;
  /** A merge command's decision. */
  action?: string | null;
}

export interface OrchestratorState {
  alive: boolean;
  last_tick: string | null;
  last_error: string | null;
  /** The checkout Tower runs this repo from, once it has been told. */
  repo_root?: string | null;
  /** A likely checkout when none is known yet. */
  suggested_root?: string | null;
  /** Whether repo_root is an existing directory; null when no root is recorded. */
  root_exists?: boolean | null;
  /** True when this Tower process can start and stop the orchestrator from the page. */
  controllable?: boolean;
}

/** Per-kind command payloads, mirroring scripts/tower/commands.py `validate`. */
export interface CommandPayloads {
  reply: { issue: number; text: string };
  answer_option: { issue: number; card: string; option: string };
  merge: {
    issue: number;
    action: MergeAction;
    notes?: string;
    /** flow3 flow directory name; sent on every merge-gate action. */
    flow?: string;
    /** Recorded ship head; sent with 'merge' only, when known. */
    head?: string;
    /** What to do with each issue on the sign-off list; with 'merge' only. */
    followups?: Record<string, FollowupChoice>;
  };
  /** Answer a flow's sign-off list; never resumes the flow (#1290). */
  signoff: { issue: number; followups: Record<string, FollowupChoice> };
  resume: { issue: number };
  release_resume: { issue: number };
  commit_resume: { issue: number };
  commit_release_resume: { issue: number };
  abandon: {
    issue: number;
    yes?: boolean;
    /** 12 lowercase hex characters from the summary the person reviewed. */
    expect?: string;
    drop_steps?: boolean;
    /** Also close the issue; a person ticked the box. */
    close_issue?: boolean;
  };
  /** Run a stopped flow's fast check again; no model call, never resumes (#1398). */
  recheck: { issue: number };
  /** Save a direction (`flow3 say`), then resume (#1398). */
  resume_note: { issue: number; text: string };
  /** Raise one budget-stopped ticket's limit; a person confirmed the amount. Does not resume (#1398). */
  raise_budget: { issue: number; usd: number; confirmed: true };
  /** Read words typed on a stop into a proposed action, put on the receipt; runs nothing (#1398). */
  read_note: { issue: number; text: string; from_suggestion?: true };
  /** Save words as a direction (`flow3 say`); nothing else happens (#1398). */
  say_note: { issue: number; text: string };
  add: {
    issue: number;
    title: string;
    priority?: Priority;
    /** Issues whose work must be merged before this one launches. */
    requires?: number[];
    /** Related issues: a hint only, never affects launch order. */
    related?: number[];
    epic?: string | null;
    requires_source?: Record<string, RequireSource>;
    kind?: "epic" | null;
  };
  close_epic: { issue: number };
  set_priority: { issue: number; priority: Priority };
  set_requires: { issue: number; requires: number[] };
  pause: { paused: boolean };
  retire_precedent: { decision_key: string; retired: boolean };
  /** A stated rule for epic `epic`'s ledger; `issue` must be in that epic's group. */
  make_rule: { issue: number; epic: number; text: string };
  hold: {
    scope: HoldScope;
    target?: number;
    reason?: string;
    /** A message sent to every ticket the hold covers. */
    say?: string;
  };
  release: { scope: HoldScope; target?: number };
  start_split: { issue: number };
  /** Run a not_fit ticket anyway; `text_sha` is the judged text it was checked on. */
  run_anyway: { issue: number; text_sha: string };
  remove_not_fit: { issue: number };
  /** Record a step done; `result` only when the step asks for one. */
  step_done: { repo: string; issue: number; step: string; result?: string };
  step_drop: {
    repo: string;
    issue: number;
    step: string;
    reason: string;
    outcome?: StepOutcome;
  };
  step_reopen: { repo: string; issue: number; step: string };
  step_confirm: {
    repo: string;
    issue: number;
    keep: string[];
    build: StepBuild;
  };
}

/** GET /api/hold-preview: what a hold would cover, and any hold already in place. */
export interface HoldPreview {
  scope: HoldScope;
  target: number | null;
  covers: {
    issue: number;
    title: string | null;
    status: string | null;
    stage: string | null;
    running: boolean;
    held_by: Hold[];
  }[];
  existing: Hold | null;
}

export type MergeAction =
  | "merge"
  | "send_back"
  | "finish_sonnet"
  | "finish_hand"
  | "update"
  | "stop";

/** One command as a discriminated union on `kind`. */
export type CommandInput = {
  [K in CommandKind]: { kind: K; payload: CommandPayloads[K] };
}[CommandKind];

export interface RepoTimings {
  tick_ms: number | null;
  read_ms: number | null;
  poll_secs: number | null;
  threshold_ms: number | null;
  slow: boolean;
}

export interface Timings {
  snapshot_ms: number | null;
  repos: Record<string, RepoTimings>;
}

export interface Snapshot {
  repos: string[];
  view: {
    /** The server strips invalid colours and lowercases hex. Read colours from `repo_meta`. */
    repos: Record<string, { shown?: boolean; color?: StoredColor }>;
  };
  flows: Record<string, FlowRow[]>;
  needs: {
    top: NeedsEntry[];
    rest: Record<string, Record<string, number>>;
    entries?: NeedsEntry[];
    /** Entries whose work is already finished (issue closed, PR already merged): not counted as needing you. */
    finished?: NeedsEntry[];
    /** Entries waiting on something other than you (another ticket): not counted as needing you. */
    waiting?: NeedsEntry[];
  };
  counts: Record<string, unknown>;
  /** Optional: true when the gateway only records commands instead of running flow3. */
  dry_run?: boolean;
  /** Optional: repos whose orchestrator is paused. */
  paused?: Record<string, boolean>;
  /** Holds in place, by repo. The server always sends it; optional so older fixtures still type. */
  holds?: Record<string, Hold[]>;
  /** Optional: queued and tracked tickets per repo. */
  tickets?: Record<string, TicketRow[]>;
  /** Per repo: whether an orchestrator holds the repo lock, and its last tick error. */
  orchestrators?: Record<string, OrchestratorState>;
  /** Per repo: up to 20 most recent command records, newest first. */
  commands?: Record<string, CommandRecord[]>;
  repo_meta?: Record<
    string,
    { color: StoredColor | null; issue_url_base: string | null }
  >;
  /** Optional: how long the last snapshot took and each repo's latest tick and read timings. */
  timings?: Timings;
  /** Optional: folders a copied command may `cd` to. */
  paths?: KnownPaths;
  /** Optional: repos whose flows or tickets could not be read, with why; their rows are missing or empty. */
  repo_errors?: Record<string, string>;
  /** Optional: Tower's own settings files that exist and cannot be read. */
  file_errors?: FileError[];
}

/** Absolute paths of directories that exist on the server; one that does not exist is left out. */
export interface KnownPaths {
  tower_home?: string;
  /** The claude-helpers checkout the server runs from. */
  helpers?: string;
  repos: Record<string, string>;
  /** By repo, then issue number: the ticket's worktree. */
  tickets: Record<string, Record<string, string>>;
}

export interface FileError {
  name: "view.json" | "control.json";
  path: string;
  repo: string | null;
  message: string;
}

/** A linked ticket as the server describes it (#785). */
export interface TicketLink {
  issue: number;
  title?: string | null;
  /** The flow's stage when it has a flow, else the registry state, else null. */
  stage?: string | null;
  has_flow?: boolean;
  /** The flow's directory name, for the flow page link. */
  flow?: string | null;
}

/** One requirement of a ticket row. `why`: merged, override, closed, closed-unmerged, unverified, stopped, split, open or
 * unknown. */
export interface RequirementLink extends TicketLink {
  met: boolean;
  why:
    | "merged"
    | "override"
    | "closed"
    | "closed-unmerged"
    | "unverified"
    | "stopped"
    | "split"
    | "open"
    | "unknown";
  /** The next step for this verdict, as the server words it. */
  message?: string;
  /** Whether Tower holds a ticket for it. */
  queued?: boolean;
  /** Where an imported link came from; null when it was typed. */
  source?: RequireSource | null;
  /** Set for an unmet, unqueued requirement: "requires #N, not queued". */
  label?: string | null;
}

/** Source of a requirement link. */
export type RequireSource = "github-link" | "body";

/** POST /api/add-plan: what adding an issue would bring along (scripts/tower/addplan.py `build`). */
export interface AddPlan {
  issue: number;
  title: string;
  links: {
    from: number;
    issue: number;
    source: "given" | RequireSource | "sub-issue" | "task-list";
    state: "open" | "closed" | "unknown";
    queued: boolean;
    /** The stage of the linked ticket's flow, when one is not done. */
    flow?: string;
  }[];
  offers: { issue: number; title: string; flow?: string }[];
  /** Add payloads when accepted, requirements first. */
  accept: CommandPayloads["add"][];
  /** The ticket alone. */
  decline: CommandPayloads["add"][];
  warnings?: string[];
  /** True when requirements may be missing (failed lookup); plan is marked incomplete. */
  incomplete?: boolean;
}

/** The lifecycle Tower shows for a ticket (scripts/tower/readmodel.py `ticket_state`). */
export type TicketState = "not_started" | "running" | "done" | "ready_to_close";

/**
 * Why a human is needed: the one definition, shared by needs entries and ticket rows
 * (scripts/tower/needs.py `waiting_issues`, read through scripts/tower/readmodel.py `needs_you_kind`).
 */
export type NeedsYouKind =
  | "decision"
  | "problem"
  | "merge"
  | "information"
  | "your_steps";

/** A needs entry that belongs to a flow: flow and stage are set. */
export type FlowNeedsEntry = NeedsEntry & { flow: string; stage: string };

export function hasFlow(e: NeedsEntry): e is FlowNeedsEntry {
  return e.flow !== null && e.stage !== null;
}

/** The needs entries of a snapshot: the full list when the server sends it, else the top ones. */
export function needsEntries(snapshot: Snapshot): NeedsEntry[] {
  return snapshot.needs.entries ?? snapshot.needs.top;
}

/**
 * A ticket's priority and where any inherited part comes from (scripts/tower/readmodel.py).
 * `own` is the stored number; `effective` is the launch priority after inheritance;
 * `inherited_from` lists only the unfinished tickets (epics included), direct or through a chain, whose own
 * priority raised this one; ties are all listed, and the list is empty when nothing raised it. It is not a
 * list of every ticket that requires this one (see `required_by`).
 */
export interface PriorityReason {
  own: number;
  effective: number;
  inherited_from: number[];
}

/** An open epic this ticket belongs to, with the epic's other tickets (scripts/tower/readmodel.py). */
export interface EpicLink {
  issue: number;
  title: string;
  siblings: number[];
}

export interface TicketRow {
  issue: number;
  title: string;
  priority: Priority;
  /** Each requirement and whether it is met (its work is merged; see `why`). */
  requires: RequirementLink[];
  /** Issues whose rows require this one; computed on read, never stored. */
  required_by: number[];
  related: number[];
  required_by_links?: TicketLink[];
  related_links?: TicketLink[];
  /** The epics requiring this ticket ("#N title, ..."), or null. */
  epic: string | null;
  /** "epic" for a ticket that requires others and never runs a flow. */
  kind?: "epic" | null;
  added: string;
  /**
   * "queued", "launched", "launch_failed", "ready_to_close", ... Mirrors `registry_state` for existing
   * readers only. New code reads `registry_state` or `ticket_state`. The follow-up ticket to #1297
   * moves every reader and removes `state`.
   */
  state: string;
  /** The registry's own state value (today's registry values); absent when the read model failed. */
  registry_state?: string;
  /** The lifecycle Tower shows; null when unknown; absent when the read model failed. */
  ticket_state?: TicketState | null;
  /**
   * The stage of the newest matching flow (a done flow for a done ticket, otherwise a readable, unfinished
   * one), or null when there is none.
   */
  stage?: string | null;
  /**
   * True when a human is needed on this ticket. A launch_failed ticket with no live flow counts (as a
   * `problem`), since Tower does not launch it again until a human requeues it.
   */
  needs_you?: boolean;
  /** Why a human is needed, when `needs_you` is true; null otherwise. */
  needs_you_kind?: NeedsYouKind | null;
  /**
   * True when a placed hold (ticket, epic or repo) covers this ticket. A shutdown hold does not count,
   * although it appears in `held_by`.
   */
  held?: boolean;
  /**
   * True when an unmet requirement blocks this ticket and it is not done or removed; takes precedence
   * when displayed.
   */
  blocked?: boolean;
  /**
   * True when this ticket is an unmet requirement of another unfinished ticket and is not itself blocked:
   * always false when `blocked` is true.
   */
  blocking?: boolean;
  /**
   * The unfinished tickets (never epics) that wait on this one, sorted; empty when `blocking` is false.
   * Absent when the server's read model failed.
   */
  blocks?: number[];
  /** Priority with its inheritance source. */
  priority_reason?: PriorityReason;
  /** Open epics this ticket belongs to, with their sibling tickets. */
  epic_links?: EpicLink[];
  attempts?: number;
  last_error?: string;
  /** The holds covering this ticket; empty when none or when it is finished. */
  held_by?: Hold[];
  /** Why the ticket's flow was not restarted after a shutdown. */
  shutdown_skip?: string;
  /** Set on a ticket flow3 should not run (a not_fit stop). */
  suitability?: Suitability | null;
  /** Issues this ticket waits on for its human steps ("waiting on #N: your steps"); empty when none. */
  waits_on_steps: number[];
}

export interface TimelineRow {
  ts: string;
  flow: string;
  issue: number;
  from: string | null;
  to: string;
}

export interface Receipt {
  command: string;
  issue: number;
  /** Optional outcome fields the server sends with a receipt (scripts/tower/orchestrator.py `_receipt`). */
  status?: string;
  ok?: boolean;
  error?: string | null;
  dry_run?: boolean;
  kind?: string;
  /** Hold and release only: the end of what flow3 printed. */
  output?: string;
  cards: {
    card: string;
    question: string;
    before: string;
    after: string;
    /** Always a display string (the server projects a structured answer to text). */
    answer: string | null;
  }[];
  /** Reply only: how each card's answer was taken. Absent on receipts from before this was recorded. */
  entries?: ReplyEntry[];
  /** read_note only: the proposed action, for the person to confirm. */
  proposal?: NoteProposal;
}

export interface Decision {
  key: string;
  ts: string;
  issue?: number;
  kind?: string;
  themes?: string[];
  question?: string;
  answer_text?: string;
  source?: string;
  recommended?: string | null;
  principle_pick?: string | null;
  took_recommendation?: boolean | null;
  retired: boolean;
  [k: string]: unknown;
}

export interface DiskRow {
  flow: string | null;
  issue: number | null;
  worktree: string;
  gone: boolean;
  size_kb: number | null;
  build_dirs: Record<string, number | null>;
  status: string | null;
  stage: string | null;
  in_state_secs: number;
  suggestion: string;
  du_error?: string;
}

export interface FlowStage {
  stage: string;
  /** 1 for the first run of this stage, 2 for the second (a fix after a review send-back), ... */
  run: number;
  start: string | null;
  end: string | null;
  outcome: string | null;
  duration_secs: number | null;
  cost_usd: number;
  calls: number;
}

export interface FlowCall {
  ts: string | null;
  stage: string;
  role: string;
  label: string;
  model: string;
  duration_secs: number | null;
  turns: number | null;
  cost_usd: number;
  ok: boolean;
}

export interface FlowCheck {
  ts: string | null;
  mode: string;
  ok: boolean;
  exit_code: number | null;
  timed_out: boolean;
  duration_secs: number | null;
  /** True when the duration is the gap since the previous event, not a recorded value. */
  duration_estimated: boolean;
  waited: {
    ts: string | null;
    position: number | null;
    limit: number | null;
  } | null;
  /** File name under the flow's checks/ directory, or null when the log is not available. */
  log: string | null;
}

export interface FlowCheckWait {
  ts: string | null;
  mode: string;
  position: number | null;
  limit: number | null;
}

export interface FlowHeal {
  ts: string | null;
  cause: string;
  action: string;
  model: string | null;
  commit: string | null;
}

export interface FlowStop {
  ts: string | null;
  cls: string;
  reason: string;
  stage: string | null;
}

/** The flow a queued check belongs to (GET /api/check-queue). */
export interface LineupFlow {
  repo: string;
  name: string;
  issue: number | null;
  title: string | null;
}

/** One ticket of GET /api/check-queue: running first, then waiting in grant order. No pid. */
export interface LineupTicket {
  /** The queue's repo key (<owner>.<name>), or "-". */
  repo: string;
  label: string;
  worktree: string | null;
  state: "running" | "waiting";
  /** 1-based among the waiting tickets; null while running. */
  position: number | null;
  priority: "gate" | "normal";
  limit: number | null;
  waiting_secs: number | null;
  running_secs: number | null;
  flow: LineupFlow | null;
  /** The ticket directly ahead (the last running one, or the waiter before this one). */
  behind: {
    label: string;
    worktree: string | null;
    issue: number | null;
  } | null;
  key?: string;
  /** The queue's lane: "short" for the short lane (quick checks), else "main". */
  lane?: "main" | "short";
  /** Ticket file name, e.g. "0000000012.json". */
  ticket?: string;
  enqueued?: number | null;
  /** Effective ordering band: 1 = gate band, 0 = normal. */
  band?: number;
  moved?: boolean;
  /** True only for waiting, non-legacy rows. */
  movable?: boolean;
  /** The Tower repo to send commands to; null means no controls. */
  tower_repo?: string | null;
  typical_secs?: number | null;
  /** Wait ceiling in seconds; null = none. */
  ceiling_secs?: number | null;
  /** The ticket's queue score (higher is granted first within its band). */
  score?: number;
  /** True when a score record with an issue backs the score. */
  scored?: boolean;
}

export type MoveTo = "front" | "up" | "down";

export interface CheckMoveRequest {
  key: string;
  ticket: string;
  enqueued: number | null;
  to: MoveTo;
}

export type CheckLimitSource =
  | "env"
  | "flow.yaml"
  | "repo-file"
  | "default"
  | "override";

/** One entry of GET /api/check-queue/limits. */
export interface CheckLimit {
  repo: string;
  value: number;
  source: CheckLimitSource;
  editable: boolean;
  reason: string;
  min: number;
  max: number;
}

/** GET /api/flow: scripts/tower/reader.py `flow_detail` plus the server's priority, epic and head. */
/** scripts/flow3/stop_copy.py `describe`: what a stop card says, in plain English. */
/** A `flow3 recheck` result for the current stop (#1398). */
export interface RecheckResult {
  at: string;
  ok: boolean;
  /** "passes now, ready to resume" or "still failing" (with "(the check timed out)" when it did). */
  summary: string;
  first_errors: string[];
  /** True when a passed check's worktree has changed since, so it no longer says "ready". */
  changed?: boolean;
  tree: string;
  output: string;
  command: string;
}

/** A stop's own card (scripts/flow3/stop_card.py `view`; #1420). Every field is plain text. */
export interface StopCard {
  why_blocked: string;
  why_matters: string;
  decision: string;
  recommended_why: string;
  /** A direction the model proposes. Shown only; nothing uses it until the person confirms it. */
  suggestion?: string;
  source?: string;
}

export interface StopCopy {
  headline: string;
  what_happened: string;
  recommended: string;
  choices: string[];
  /** Set only on a `check` stop that named failing tests. */
  failing?: { names: string[]; more: number; at_least: boolean };
}

/** The merge step's scan of the full suite for this ticket's test files (scripts/tower/reader.py `_suite_scan`). */
export interface SuiteScan {
  state: string;
  missing: string[];
  line: string;
  tooltip: string;
  hint: string;
}

export interface FlowDetail {
  name: string;
  /** Absent when the merge step has not scanned the suite. */
  suite_scan?: SuiteScan;
  repo: string;
  issue: number;
  title: string;
  stage: string;
  status: string;
  review_round: number;
  sendbacks: number;
  cost_usd: number;
  created: string;
  last_activity: string;
  total_secs: number;
  in_state_secs: number;
  alive: boolean;
  priority: Priority;
  epic: string | null;
  /** The epic ticket whose group this ticket shares answers with (the lowest-numbered live epic), or null. */
  epic_group?: number | null;
  /** From the flow's ticket row; empty when the flow has none. */
  requires?: RequirementLink[];
  required_by?: number[];
  related?: number[];
  required_by_links?: TicketLink[];
  related_links?: TicketLink[];
  worktree: string | null;
  branch: string | null;
  base: string | null;
  pr: string | { url?: string; number?: number } | number | null;
  head: string | null;
  /** Why the flow was not restarted after a shutdown. */
  shutdown_skip?: string;
  stages: FlowStage[];
  journal: { ts: string; text: string }[];
  calls: FlowCall[];
  checks: FlowCheck[];
  waits: FlowCheckWait[];
  heals: FlowHeal[];
  stops: FlowStop[];
  stop: {
    cls?: string;
    reason?: string;
    resume_command?: string;
    stage?: string | null;
    evidence?: unknown;
    blocked?: StopBlocked | null;
    worktree?: string | null;
    dirty?: string[] | null;
    dirty_protected?: string[] | null;
    git_in_progress?: string | null;
    last_refusal?: string | null;
    suitability?: Suitability | null;
    card?: StopCard | null;
    actions?: StopAction[] | null;
    copy?: StopCopy | null;
    followups?: Followup[] | null;
    waited_on_by?: number[] | null;
  } | null;
  open_questions: {
    id: string;
    kind: string;
    stage: string;
    decision: string;
  }[];
  answered_questions: {
    id: string;
    ts: string | null;
    stage: string | null;
    question: string;
    answer: string;
    /** "epic:<ruling id>" for an answer reused from another ticket of the epic. */
    source: string | null;
    /** The card's option ids, for the `overrule` command. */
    options?: string[];
  }[];
}

export interface CheckLog {
  name: string;
  text: string;
  truncated: boolean;
}

/** The Needs you page's own filters. */
export interface NeedsSearch {
  q: string;
  byEpic: boolean;
}

/** What a saved filter holds besides its id and name; the same keys as views.json. */
export interface FilterValues {
  /** null is every repo, later ones included; a list is exactly those. */
  repos: string[] | null;
  board: BoardSearch;
  needs: NeedsSearch;
}

export interface SavedFilter extends FilterValues {
  id: string;
  name: string;
}

export type ViewsState = "ok" | "missing" | "unreadable" | "newer";

export type ViewsResponse = {
  /** Default first. Only Default when the file is missing, unreadable or newer. */
  filters: SavedFilter[];
  /** The new filter's id, in the reply to a create. */
  id?: string;
} & (
  | { state: "ok" }
  | {
      state: "missing";
      /** Repos the old view settings still hide from the alerts and the inbox, until a filter is saved. */
      muted?: string[];
    }
  | { state: "unreadable" | "newer"; error: string }
);

export type ViewsRequest =
  | ({ op: "create"; name: string } & FilterValues)
  | ({ op: "update"; id: string } & FilterValues)
  | { op: "rename"; id: string; name: string }
  | { op: "delete"; id: string };
