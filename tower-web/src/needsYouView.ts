// Which tickets need the human: the Needs you page's list, and the counts taken from it.
import { keyOf } from "./focus";
import { matchesQuery, type SearchFields } from "./search";
import { ticketIndex, ticketKey } from "./ticketRef";
import { needsYouKind, searchKind } from "./ticketStatus";
import {
  type NeedsEntry,
  type NeedsYouKind,
  needsEntries,
  type SavedFilter,
  type Snapshot,
  type TicketRow,
} from "./types";

/** The `status:` word a ticket row with no entry gets from its kind. */
const ROW_STATUS: Record<NeedsYouKind, string | null> = {
  decision: "waiting_human",
  merge: "merge_gate",
  problem: "stopped",
  your_steps: "waiting_human",
  information: null,
};

/** What the search reads of a ticket row that has no needs entry. */
export function otherFields(repo: string, row: TicketRow): SearchFields {
  // The same words the entry rows use (kind:decision, status:stopped ...), so the search means one thing.
  const kind = needsYouKind(row);
  return {
    issue: row.issue,
    title: row.title,
    stage: row.stage ?? "",
    repo,
    epic: row.epic ?? null,
    kind: kind ? searchKind(kind) : null,
    status: kind ? ROW_STATUS[kind] : null,
    reason: null,
  };
}

/** What the search reads of a needs entry. */
export function needsFields(e: NeedsEntry): SearchFields {
  return {
    issue: e.issue,
    title: e.title,
    stage: e.stage ?? "",
    repo: e.repo,
    epic: e.epic ?? null,
    kind: searchKind(e.kind),
    // A ticket on its human steps is a waiting_human flow.
    status: e.status === "human_steps" ? "waiting_human" : e.status,
    reason: e.reason,
  };
}

export function visible(snapshot: Snapshot, e: NeedsEntry): boolean {
  // A hidden repo is never shown, stops and priority 100 included (#1130).
  return snapshot.view.repos[e.repo]?.shown !== false;
}

/** Live ticket rows that need a human, in shown repos, with no entry in needs.entries and not on screen. */
export function otherTickets(
  snapshot: Snapshot,
  taken: ReadonlySet<string>,
): { repo: string; row: TicketRow }[] {
  if (snapshot.needs.entries === undefined) return [];
  const out: { repo: string; row: TicketRow }[] = [];
  for (const [repo, rows] of Object.entries(snapshot.tickets ?? {})) {
    if (snapshot.view.repos[repo]?.shown === false) continue;
    for (const row of rows) {
      if ((row.registry_state ?? row.state) === "removed") continue;
      if (row.needs_you !== true) continue;
      if (taken.has(keyOf({ repo, issue: row.issue }))) continue;
      out.push({ repo, row });
    }
  }
  return out;
}

export function worktreeOf(snapshot: Snapshot, e: NeedsEntry): string | null {
  const rows = snapshot.flows[e.repo] ?? [];
  return rows.find((r) => r.name === e.flow)?.worktree ?? null;
}

export interface TicketId {
  repo: string;
  issue: number;
}

/** Every ticket the Needs you page lists for this snapshot, blocked ones included, each once. */
export function needsYouTickets(snapshot: Snapshot): TicketId[] {
  const { needs } = snapshot;
  const server = needs.entries ?? needs.top;
  const taken = new Set(
    [...server, ...(needs.finished ?? []), ...(needs.waiting ?? [])].map(keyOf),
  );
  const out = new Map<string, TicketId>();
  for (const e of server) {
    if (visible(snapshot, e)) {
      out.set(keyOf(e), { repo: e.repo, issue: e.issue });
    }
  }
  for (const { repo, row } of otherTickets(snapshot, taken)) {
    out.set(keyOf({ repo, issue: row.issue }), { repo, issue: row.issue });
  }
  return [...out.values()];
}

/** The tickets the Board counts as needing you: the page's list without the blocked ones. */
export function boardNeedsYou(snapshot: Snapshot): TicketId[] {
  const index = ticketIndex(snapshot);
  return needsYouTickets(snapshot).filter(
    ({ repo, issue }) => index.get(ticketKey(repo, issue))?.blocked !== true,
  );
}

/** A live, unblocked ticket that needs the human. */
function isWaiting(row: TicketRow): boolean {
  return (
    row.needs_you === true &&
    row.blocked !== true &&
    (row.registry_state ?? row.state) !== "removed"
  );
}

/** How many unblocked tickets of a repo need the human, whether this window shows the repo or not. */
export function repoNeedsCount(snapshot: Snapshot, repo: string): number {
  return (snapshot.tickets?.[repo] ?? []).filter(isWaiting).length;
}

/**
 * How many tickets a saved filter would list for you: unblocked, in its repos, matching its Needs you search.
 * What this window has changed on top of a filter, and the filter's Board part, do not count.
 */
export function filterCount(snapshot: Snapshot, filter: SavedFilter): number {
  const { q } = filter.needs;
  const entries = new Map<string, NeedsEntry[]>();
  for (const e of needsEntries(snapshot)) {
    const key = ticketKey(e.repo, e.issue);
    entries.set(key, [...(entries.get(key) ?? []), e]);
  }
  let count = 0;
  for (const [repo, rows] of Object.entries(snapshot.tickets ?? {})) {
    if (filter.repos !== null && !filter.repos.includes(repo)) continue;
    for (const row of rows) {
      if (!isWaiting(row)) continue;
      const own = entries.get(ticketKey(repo, row.issue));
      const fields = own?.map(needsFields) ?? [otherFields(repo, row)];
      if (fields.some((f) => matchesQuery(f, q))) count += 1;
    }
  }
  return count;
}
