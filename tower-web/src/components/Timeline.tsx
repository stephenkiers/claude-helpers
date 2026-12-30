import { queryErrorId } from "../dismissStore";
import { qk, useTimeline } from "../queries";
import { ErrorNotice } from "./ErrorNotice";

export function Timeline({
  repo,
  issue,
  flow,
}: {
  repo: string;
  issue: number;
  flow: string;
}) {
  const q = useTimeline(repo, flow);
  if (q.isError)
    return (
      <ErrorNotice
        message={`Timeline unavailable: ${q.error.message}`}
        doing="Loading the ticket's timeline"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "hide", id: queryErrorId(qk.timeline(repo, flow)) }}
      />
    );
  if (!q.data) return <p className="text-slate-500">Loading timeline...</p>;
  if (q.data.length === 0)
    return <p className="text-slate-500">No transitions yet.</p>;
  return (
    <ol className="space-y-1 text-sm">
      {q.data.map((row) => (
        <li key={`${row.ts}-${row.to}`} className="flex gap-2">
          <time className="text-slate-500" dateTime={row.ts}>
            {row.ts}
          </time>
          <span>{row.to}</span>
        </li>
      ))}
    </ol>
  );
}
