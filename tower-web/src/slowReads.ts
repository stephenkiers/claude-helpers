import type { RepoTimings, Timings } from "./types";

/** The repos the server flags as slow, sorted by name. Only the server's flag counts. */
export function slowRepos(timings?: Timings): string[] {
  if (!timings) return [];
  return Object.entries(timings.repos)
    .filter(([, r]) => r.slow === true)
    .map(([name]) => name)
    .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
}

export type ReadStatus = "slow" | "ok" | "unmeasured" | "stopped";

export function readStatus(row: RepoTimings, alive: boolean): ReadStatus {
  if (row.slow) return "slow";
  if (!alive) return "stopped";
  if (row.read_ms === null || row.threshold_ms === null) return "unmeasured";
  return "ok";
}
