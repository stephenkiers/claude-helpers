export type CommandKind =
  | "reply"
  | "answer_option"
  | "merge"
  | "resume"
  | "add"
  | "set_priority"
  | "pause"
  | "retire_precedent";

export type Priority = "urgent" | "high" | "normal" | "low";
export type NeedsKind = "question" | "merge_gate" | "stop";

export interface CardOption {
  id: string;
  label: string;
  consequence: string;
  needs_text?: boolean;
}

export interface Expert {
  who: string;
  favours: string;
  why: string;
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
}

export interface NeedsEntry {
  repo: string;
  issue: number;
  kind: NeedsKind;
  priority: Priority;
  cards: QuestionCard[];
  waiting_secs: number;
  title: string;
  flow: string;
  stage: string;
  since: string;
  reason: string | null;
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
  worktree?: string | null;
  created?: string;
  last_activity?: string;
  alive?: boolean;
  cost_usd?: number;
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
}

export interface OrchestratorState {
  alive: boolean;
  last_tick: string | null;
  last_error: string | null;
  /** The checkout Tower runs this repo from, once it has been told. */
  repo_root?: string | null;
  /** A likely checkout when none is known yet. */
  suggested_root?: string | null;
  /** True when this Tower process can start and stop the orchestrator from the page. */
  controllable?: boolean;
}

/** Per-kind command payloads, mirroring scripts/tower/commands.py `validate`. */
export interface CommandPayloads {
  reply: { issue: number; text: string };
  answer_option: { issue: number; card: string; option: string };
  merge: { issue: number; action: MergeAction; notes?: string };
  resume: { issue: number };
  add: {
    issue: number;
    title: string;
    priority?: Priority;
    depends_on?: number[];
    epic?: string | null;
  };
  set_priority: { issue: number; priority: Priority };
  pause: { paused: boolean };
  retire_precedent: { decision_key: string; retired: boolean };
}

export type MergeAction = "merge" | "send_back" | "stop";

/** One command as a discriminated union on `kind`. */
export type CommandInput = {
  [K in CommandKind]: { kind: K; payload: CommandPayloads[K] };
}[CommandKind];

export interface Snapshot {
  repos: string[];
  view: { repos: Record<string, { shown?: boolean }> };
  flows: Record<string, FlowRow[]>;
  needs: { top: NeedsEntry[]; rest: Record<string, Record<string, number>> };
  counts: Record<string, unknown>;
  /** Optional: true when the gateway only records commands instead of running flow3. */
  dry_run?: boolean;
  /** Optional: repos whose orchestrator is paused. */
  paused?: Record<string, boolean>;
  /** Optional: queued and tracked tickets per repo. */
  tickets?: Record<string, TicketRow[]>;
  /** Per repo: whether an orchestrator holds the repo lock, and its last tick error. */
  orchestrators?: Record<string, OrchestratorState>;
  /** Per repo: up to 20 most recent command records, newest first. */
  commands?: Record<string, CommandRecord[]>;
}

export interface TicketRow {
  issue: number;
  title: string;
  priority: Priority;
  depends_on: number[];
  epic: string | null;
  added: string;
  /** "queued", "launched", "launch_failed", ... */
  state: string;
  attempts?: number;
  last_error?: string;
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
  cards: {
    card: string;
    question: string;
    before: string;
    after: string;
    /** Always a display string (the server projects a structured answer to text). */
    answer: string | null;
  }[];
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
