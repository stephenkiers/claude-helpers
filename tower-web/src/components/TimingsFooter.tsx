import type { Timings } from "../types";

function ms(value: number | null | undefined): string {
  return value === null || value === undefined
    ? "not yet measured"
    : `${value} ms`;
}

export function TimingsFooter({ timings }: { timings?: Timings }) {
  if (!timings) {
    return (
      <footer className="mx-auto max-w-4xl space-y-1 text-xs text-slate-500">
        <div>Snapshot: not yet measured</div>
      </footer>
    );
  }
  const repos = Object.keys(timings.repos).sort();
  return (
    <footer className="mx-auto max-w-4xl space-y-1 text-xs text-slate-500">
      <div>
        {timings.snapshot_ms === null
          ? "Snapshot: not yet measured"
          : `Snapshot: ${ms(timings.snapshot_ms)}`}
      </div>
      {repos.map((repo) => {
        const r = timings.repos[repo];
        if (!r) return null;
        return (
          <div key={repo}>
            {`${repo}: tick ${ms(r.tick_ms)}, reads ${ms(r.read_ms)}`}
          </div>
        );
      })}
    </footer>
  );
}
