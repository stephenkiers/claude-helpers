import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";
import { getSnapshot } from "./api";
import type { StoredColor } from "./components/repoColors";
import { qk } from "./queries";
import type { Snapshot, TicketRow } from "./types";

/** The key of one ticket in a snapshot: `${repo}#${issue}`. */
export function ticketKey(repo: string, issue: number): string {
  return `${repo}#${issue}`;
}

// One index per snapshot object: built once, reused for every lookup against the same snapshot.
const indexes = new WeakMap<Snapshot, ReadonlyMap<string, TicketRow>>();

function isLive(t: TicketRow): boolean {
  return (t.registry_state ?? t.state) !== "removed";
}

/**
 * The live ticket row of every issue, keyed by ticketKey. Removed rows are left out; when an issue has
 * both a removed and a live row, the live one is kept.
 */
export function ticketIndex(snapshot: Snapshot): ReadonlyMap<string, TicketRow> {
  const cached = indexes.get(snapshot);
  if (cached) return cached;
  const index = new Map<string, TicketRow>();
  for (const [repo, rows] of Object.entries(snapshot.tickets ?? {})) {
    for (const t of rows) {
      if (!isLive(t)) continue;
      index.set(ticketKey(repo, t.issue), t);
    }
  }
  indexes.set(snapshot, index);
  return index;
}

/**
 * The live ticket row for one issue, read from the cached snapshot. Never fetches: the query is disabled and
 * only follows whatever the snapshot query holds. Undefined when there is no snapshot or no such ticket.
 */
export function useTicketRef(
  repo: string,
  issue: number,
): TicketRow | undefined {
  const select = useCallback(
    (s: Snapshot) => ticketIndex(s).get(ticketKey(repo, issue)),
    [repo, issue],
  );
  return useQuery({
    queryKey: qk.snapshot,
    queryFn: getSnapshot,
    enabled: false,
    select,
  }).data;
}

/**
 * The colour and issue URL base of one repo, read from the cached snapshot. Never fetches. Undefined when
 * there is no snapshot or no entry for the repo.
 */
export function useRepoMeta(
  repo: string,
): { color: StoredColor | null; issue_url_base: string | null } | undefined {
  const select = useCallback(
    (s: Snapshot) => s.repo_meta?.[repo],
    [repo],
  );
  return useQuery({
    queryKey: qk.snapshot,
    queryFn: getSnapshot,
    enabled: false,
    select,
  }).data;
}
