// Everything the ticket page reads about one ticket from the snapshot, and how its URL is parsed.
import { keyOf } from "../../focus";
import type { TicketTab } from "../../links";
import { ticketIndex, ticketKey } from "../../ticketRef";
import {
  isReadable,
  type NeedsEntry,
  type ReadableFlowRow,
  type Snapshot,
  type TicketRow,
} from "../../types";

export type { TicketTab };

export interface TicketSearch {
  tab?: TicketTab;
  /** The selected run, by flow name. */
  flow?: string;
}

const TABS: ReadonlySet<unknown> = new Set<TicketTab>([
  "needs",
  "overview",
  "journal",
]);

/** The page's search params; anything else is dropped. */
export function parseTicketSearch(raw: Record<string, unknown>): TicketSearch {
  const out: TicketSearch = {};
  if (TABS.has(raw.tab)) out.tab = raw.tab as TicketTab;
  // The router reads `flow=12` as a number.
  const flow = typeof raw.flow === "number" ? String(raw.flow) : raw.flow;
  if (typeof flow === "string" && flow !== "") out.flow = flow;
  return out;
}

/** A positive issue number, or null. */
export function parseIssue(text: string | undefined): number | null {
  if (!text || !/^[1-9]\d*$/.test(text)) return null;
  const n = Number(text);
  return Number.isSafeInteger(n) ? n : null;
}

export interface TicketView {
  /** The live ticket row; absent for a flow Tower has no ticket for. */
  row?: TicketRow;
  /** Every readable run of the ticket, newest first. */
  flows: ReadableFlowRow[];
  /** The selected run. */
  flow?: ReadableFlowRow;
  /** What waits on the human, when something does. */
  entry?: NeedsEntry;
  finished: NeedsEntry[];
  waiting: NeedsEntry[];
  /** The ticket's repo is hidden. */
  hidden: boolean;
  /** Cost of all runs, or null when there is no run. */
  cost: number | null;
  /** How many things wait on the human; the number on the Needs you tab. */
  openCount: number;
}

/** A finished run. A split run is finished too: its sub-tickets carry the work. */
function isOver(f: ReadableFlowRow): boolean {
  return f.status === "done" || (f.split_into?.length ?? 0) > 0;
}

/** `flowName` picks the run; without it (or when it is unknown) the newest unfinished one, else the newest. */
export function ticketView(
  snapshot: Snapshot,
  repo: string,
  issue: number,
  flowName?: string,
): TicketView {
  const key = keyOf({ repo, issue });
  const mine = (list: NeedsEntry[] | undefined) =>
    (list ?? []).filter((e) => keyOf(e) === key);

  const row = ticketIndex(snapshot).get(ticketKey(repo, issue));
  const flows = (snapshot.flows[repo] ?? [])
    .filter(isReadable)
    .filter((f) => f.issue === issue)
    .sort((a, b) => (b.created ?? "").localeCompare(a.created ?? ""));
  const flow =
    flows.find((f) => f.name === flowName) ??
    flows.find((f) => !isOver(f)) ??
    flows[0];

  const entry = mine(snapshot.needs.entries ?? snapshot.needs.top).at(-1);
  const finished = mine(snapshot.needs.finished);
  const waiting = mine(snapshot.needs.waiting);
  const hidden = snapshot.view.repos[repo]?.shown === false;

  let openCount = 0;
  if (hidden) openCount = 0;
  else if (entry) {
    openCount = entry.kind === "decision" ? entry.cards.length : 1;
  } else if (
    row?.needs_you === true &&
    finished.length === 0 &&
    waiting.length === 0
  ) {
    openCount = 1;
  }

  return {
    row,
    flows,
    flow,
    entry,
    finished,
    waiting,
    hidden,
    cost:
      flows.length === 0
        ? null
        : flows.reduce((sum, f) => sum + (f.cost_usd ?? 0), 0),
    openCount,
  };
}
