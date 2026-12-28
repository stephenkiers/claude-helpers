// Which tickets need the human: the Needs you page's list, and the counts taken from it.
import { keyOf } from "./focus";
import { ticketIndex, ticketKey } from "./ticketRef";
import type { NeedsEntry, Snapshot, TicketRow } from "./types";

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

/** How many unblocked tickets of a hidden repo need the human; 0 for a shown repo, which lists them. */
export function hiddenNeedsCount(snapshot: Snapshot, repo: string): number {
  if (snapshot.view.repos[repo]?.shown !== false) return 0;
  return (snapshot.tickets?.[repo] ?? []).filter(
    (row) =>
      row.needs_you === true &&
      row.blocked !== true &&
      (row.registry_state ?? row.state) !== "removed",
  ).length;
}
