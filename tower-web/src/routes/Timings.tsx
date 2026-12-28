import { TimingsFooter } from "../components/TimingsFooter";
import { useSnapshot } from "../queries";
import { type ReadStatus, readStatus, slowRepos } from "../slowReads";
import type { RepoTimings } from "../types";

const NONE_SLOW = "No slow reads right now.";
const ALL_STOPPED = "No orchestrator is running, so nothing is being measured.";
const SOME_UNMEASURED = "Some repos have not been measured yet.";

function statusLine(
  repo: string,
  status: ReadStatus,
  row: RepoTimings,
): string {
  switch (status) {
    case "slow":
      return `${repo}: slow`;
    case "ok":
      return `${repo}: within the limit (${row.read_ms} ms of ${row.threshold_ms} ms)`;
    case "unmeasured":
      return `${repo}: not measured yet`;
    case "stopped":
      return `${repo}: orchestrator not running, so its numbers below are from its last run`;
  }
}

function summarySentence(statuses: ReadStatus[]): string {
  if (statuses.every((s) => s === "stopped")) return ALL_STOPPED;
  if (statuses.some((s) => s === "unmeasured")) return SOME_UNMEASURED;
  return NONE_SLOW;
}

export function Timings() {
  const snap = useSnapshot();
  if (!snap.data) return <p className="text-slate-500">Loading.</p>;
  const data = snap.data;
  const timings = data.timings;
  if (!timings || Object.keys(timings.repos).length === 0) {
    return <TimingsFooter timings={timings} />;
  }

  const slow = slowRepos(timings);
  const repos = Object.keys(timings.repos).sort();
  const rows = repos.flatMap((repo) => {
    const row = timings.repos[repo];
    if (!row) return [];
    const alive = data.orchestrators?.[repo]?.alive === true;
    return [{ repo, row, status: readStatus(row, alive) }];
  });

  return (
    <div className="space-y-4">
      {slow.map((repo) => {
        const r = timings.repos[repo];
        if (!r) return null;
        return (
          <section key={repo} className="space-y-2">
            <h3 className="font-bold">{`Slow reads: ${repo}`}</h3>
            <p>
              {`Reading flow status for ${repo} took ${r.read_ms} ms; the limit is ${r.threshold_ms} ms (10% of the ${r.poll_secs} s between checks).`}
            </p>
            <p>
              Each check of this repo takes about that much longer, so Tower
              notices questions, merges and new work later. Nothing is broken
              and flows keep running.
            </p>
            <p>
              One slow check can be ignored. If it keeps happening, run{" "}
              <code>python3 -m scripts.tower timings</code> from the
              claude-helpers checkout to compare recent reads. Reads take longer
              as a repo collects more flows.
            </p>
          </section>
        );
      })}
      {slow.length === 0 && <p>{summarySentence(rows.map((r) => r.status))}</p>}
      <ul className="space-y-1 text-sm">
        {rows.map(({ repo, row, status }) => (
          <li key={repo}>{statusLine(repo, status, row)}</li>
        ))}
      </ul>
      <TimingsFooter timings={timings} />
    </div>
  );
}
