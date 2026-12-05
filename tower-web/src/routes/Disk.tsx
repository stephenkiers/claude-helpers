import { useQuery } from "@tanstack/react-query";
import { getDisk } from "../api";
import { useRepoPicker } from "../components/RepoPicker";
import type { DiskRow } from "../types";

function formatSize(kb: number | null): string {
  if (kb === null) return "unknown";
  if (kb >= 1024 * 1024) return `${(kb / 1024 / 1024).toFixed(1)} GB`;
  if (kb >= 1024) return `${(kb / 1024).toFixed(1)} MB`;
  return `${kb} KB`;
}

function bySize(a: DiskRow, b: DiskRow): number {
  if (a.size_kb === null) return b.size_kb === null ? 0 : 1;
  if (b.size_kb === null) return -1;
  return b.size_kb - a.size_kb;
}

export function Disk() {
  const { repo, picker } = useRepoPicker();
  const q = useQuery({
    queryKey: ["disk", repo],
    queryFn: () => getDisk(repo ?? ""),
    enabled: repo !== null,
  });
  const rows = [...(q.data ?? [])].sort(bySize);
  return (
    <section className="space-y-3">
      {picker}
      {q.isError && <p className="text-red-700">{q.error.message}</p>}
      <table className="w-full text-left text-sm">
        <thead>
          <tr>
            {["Flow", "Issue", "Size", "Status", "Suggestion"].map((h) => (
              <th key={h} className="px-2 py-1">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {q.isPending && repo !== null && (
            <tr>
              <td colSpan={5} className="px-2 py-1 text-slate-500">
                Measuring worktrees...
              </td>
            </tr>
          )}
          {q.isSuccess && rows.length === 0 && (
            <tr>
              <td colSpan={5} className="px-2 py-1 text-slate-500">
                No worktrees found for this repo.
              </td>
            </tr>
          )}
          {rows.map((r) => (
            <tr key={`${r.flow ?? r.issue}:${r.worktree}`}>
              <td className="px-2 py-1">
                {r.flow ?? `#${r.issue}`}
                <br />
                {r.worktree}
              </td>
              <td className="px-2 py-1">{r.issue ?? ""}</td>
              <td className="px-2 py-1">
                {formatSize(r.size_kb)}
                {r.du_error !== undefined && (
                  <div className="text-xs text-amber-700">{r.du_error}</div>
                )}
              </td>
              <td className="px-2 py-1">{r.status ?? ""}</td>
              <td className="px-2 py-1">{r.suggestion}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
