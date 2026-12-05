import { useQuery } from "@tanstack/react-query";
import { getTimeline } from "../api";

export function Timeline({ repo, flow }: { repo: string; flow: string }) {
  const q = useQuery({
    queryKey: ["timeline", repo, flow],
    queryFn: () => getTimeline(repo, flow),
  });
  if (q.isError) return <p className="text-red-600">Timeline unavailable.</p>;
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
