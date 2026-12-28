import {
  isReadable,
  type ReadableFlowRow,
  type Snapshot,
  type UnreadableFlowRow,
} from "./types";

/** Repos the view has not hidden, in snapshot order. */
function shownRepos(snapshot: Snapshot): string[] {
  return snapshot.repos.filter(
    (repo) => snapshot.view.repos[repo]?.shown !== false,
  );
}

/** Running flows of shown repos that are not split into other tickets, longest in state first. */
export function runningFlows(snapshot: Snapshot): ReadableFlowRow[] {
  const out: ReadableFlowRow[] = [];
  for (const repo of shownRepos(snapshot)) {
    const rows = (snapshot.flows[repo] ?? [])
      .filter(isReadable)
      .filter(
        (row) =>
          row.status === "running" &&
          (row.split_into === undefined || row.split_into.length === 0),
      )
      .sort((a, b) => (b.in_state_secs ?? 0) - (a.in_state_secs ?? 0));
    for (const row of rows) out.push({ ...row, repo: row.repo || repo });
  }
  return out;
}

/** Flows of shown repos whose state could not be read. */
export function unreadableFlows(snapshot: Snapshot): UnreadableFlowRow[] {
  const out: UnreadableFlowRow[] = [];
  for (const repo of shownRepos(snapshot)) {
    for (const row of snapshot.flows[repo] ?? []) {
      if (!isReadable(row)) out.push({ ...row, repo: row.repo || repo });
    }
  }
  return out;
}
