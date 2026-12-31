import { hashKey, type QueryKey } from "@tanstack/react-query";
import { qk } from "./queries";
import {
  type DiskRow,
  type FlowDetail,
  type Followup,
  isReadable,
  type MergeRecap,
  needsEntries,
  type OrchestratorState,
  type Snapshot,
  type ViewsResponse,
} from "./types";

/** An error the server reports inside a successful answer, so no request failed and there is nothing to reset. */
export interface EmbeddedError {
  id: string;
  message: string;
}

/** The start of every id in the snapshot. */
export const SNAP = "snap:";

/** The start of the ids of the errors one query's answer carries. */
export function embeddedSource(queryKey: QueryKey): string {
  return hashKey(queryKey) === hashKey(qk.snapshot)
    ? SNAP
    : `in:${hashKey(queryKey)}:`;
}

export function tickError(
  repo: string,
  state: OrchestratorState | undefined,
): EmbeddedError | null {
  if (!state?.last_error) return null;
  return {
    id: `${SNAP}orchestrator:${repo}`,
    message: `Last tick error (may be old): ${state.last_error}`,
  };
}

export function unreadableFlowError(row: {
  repo: string;
  name: string;
  error: string;
}): EmbeddedError {
  return {
    id: `${SNAP}flow:${row.repo}/${row.name}`,
    message: `${row.repo} ${row.name}: ${row.error}`,
  };
}

export function launchError(
  repo: string,
  issue: number,
  message: string,
): EmbeddedError {
  return { id: `${SNAP}launch:${repo}#${issue}`, message };
}

export function fileError(path: string, message: string): EmbeddedError {
  return { id: `${SNAP}file:${path}`, message };
}

/** A sign-off item whose filing failed. `source` is the answer that listed it (`embeddedSource`). */
export function filingError(
  source: string,
  repo: string,
  flow: string,
  row: Pick<Followup, "id" | "error">,
): EmbeddedError | null {
  if (!row.error) return null;
  return {
    id: `${source}followup:${repo}/${flow}:${row.id}`,
    message: `Filing failed: ${row.error}. Choose again to retry, or leave it.`,
  };
}

/** The saved filters file could not be read, so nothing can be saved to it. */
export function viewsFileError(
  saved: ViewsResponse | { state: "failed" },
): EmbeddedError | null {
  if (saved.state !== "unreadable") return null;
  return {
    id: `${embeddedSource(qk.views)}file`,
    message: `The saved filters file could not be read: ${saved.error}. Saving is off.`,
  };
}

export function duError(
  repo: string,
  row: Pick<DiskRow, "worktree" | "du_error">,
): EmbeddedError | null {
  if (row.du_error === undefined) return null;
  return {
    id: `${embeddedSource(qk.disk(repo))}${row.worktree}`,
    message: row.du_error,
  };
}

/** Id starts of the snapshot errors that come from reading `repo`. When that read fails, their absence proves nothing. */
function repoSources(repo: string): string[] {
  return [
    `${SNAP}flow:${repo}/`,
    `${SNAP}launch:${repo}#`,
    `${SNAP}followup:${repo}/`,
  ];
}

/** Id starts of the errors this answer says nothing about. */
export function unknownSources(queryKey: QueryKey, data: unknown): string[] {
  if (!data || embeddedSource(queryKey) !== SNAP) return [];
  return Object.keys((data as Snapshot).repo_errors ?? {}).flatMap(repoSources);
}

function snapshotErrors(snapshot: Snapshot): (EmbeddedError | null)[] {
  const out: (EmbeddedError | null)[] = [];
  for (const file of snapshot.file_errors ?? [])
    out.push(fileError(file.path, file.message));
  for (const [repo, state] of Object.entries(snapshot.orchestrators ?? {}))
    out.push(tickError(repo, state));
  for (const [repo, rows] of Object.entries(snapshot.flows))
    for (const row of rows)
      if (!isReadable(row))
        out.push(unreadableFlowError({ ...row, repo: row.repo || repo }));
  for (const [repo, rows] of Object.entries(snapshot.tickets ?? {}))
    for (const row of rows)
      if (row.last_error)
        out.push(launchError(repo, row.issue, row.last_error));
  const { finished = [], waiting = [] } = snapshot.needs;
  for (const entry of [...needsEntries(snapshot), ...finished, ...waiting])
    for (const row of entry.followups ?? [])
      out.push(filingError(SNAP, entry.repo, entry.flow ?? "", row));
  return out;
}

// The names the keys of qk start with, taken from qk so a renamed key cannot leave this file behind.
const [DISK] = qk.disk("");
const [FLOW] = qk.flow("", "");
const [MERGE_RECAP] = qk.mergeRecap("", "");

/** Every error a query's answer carries now. An answer of any other query carries none. */
export function embeddedErrors(
  queryKey: QueryKey,
  data: unknown,
): EmbeddedError[] {
  if (!data) return [];
  const [kind, repo, flow] = queryKey;
  const source = embeddedSource(queryKey);
  let found: (EmbeddedError | null)[] = [];
  if (source === SNAP) {
    found = snapshotErrors(data as Snapshot);
  } else if (kind === qk.views[0]) {
    found = [viewsFileError(data as ViewsResponse)];
  } else if (kind === DISK) {
    found = (data as DiskRow[]).map((row) => duError(String(repo), row));
  } else if (kind === FLOW) {
    const d = data as FlowDetail;
    found = (d.stop?.followups ?? []).map((row) =>
      filingError(source, d.repo || String(repo), String(flow), row),
    );
  } else if (kind === MERGE_RECAP) {
    found = ((data as MergeRecap).followups ?? []).map((row) =>
      filingError(source, String(repo), String(flow), row),
    );
  }
  return found.filter((e) => e !== null);
}
