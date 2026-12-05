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
  recommended: string;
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

export interface FlowRow {
  name: string;
  repo: string;
  issue: number;
  title: string;
  stage: string;
  status: string;
  priority?: Priority;
  epic?: string | null;
  in_state_secs?: number;
  stale?: boolean;
  worktree?: string | null;
  [key: string]: unknown;
}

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
}

export interface TicketRow {
  issue: number;
  title: string;
  priority: Priority;
  depends_on: number[];
  epic: string | null;
  added: string;
  state: string;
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
