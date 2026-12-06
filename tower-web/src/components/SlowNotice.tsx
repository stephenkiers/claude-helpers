import type { Timings } from "../types";

export function SlowNotice({ timings }: { timings?: Timings }) {
  if (!timings) return null;
  const slow = Object.entries(timings.repos)
    .filter(([, r]) => r.slow === true)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  if (slow.length === 0) return null;
  return (
    <>
      {slow.map(([repo, r]) => (
        <div
          key={repo}
          role="status"
          className="rounded border border-sky-300 bg-slate-50 px-3 py-2 text-sm text-slate-700"
        >
          {`Reading flows for ${repo} took ${r.read_ms} ms (limit ${r.threshold_ms} ms, 10% of the ${r.poll_secs} s poll). Run \`tower timings\` to see recent reads.`}
        </div>
      ))}
    </>
  );
}
