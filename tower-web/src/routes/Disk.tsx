import { useQueries } from "@tanstack/react-query";
import { getDisk } from "../api";
import { useShownRepos } from "../components/useShownRepos";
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
  const { repos } = useShownRepos();
  const qs = useQueries({
    queries: repos.map((repo) => ({
      queryKey: ["disk", repo],
      queryFn: () => getDisk(repo),
    })),
  });
  const rows = qs
    .flatMap((q, i) => (q.data ?? []).map((r) => ({ ...r, repo: repos[i] })))
    .sort(bySize);
  const pending = qs.some((q) => q.isPending);
  const error = qs.find((q) => q.isError)?.error;
  return (
    <section className="space-y-3">
      {error && <p className="text-red-700">{error.message}</p>}
      <table className="w-full text-left text-sm">
        <thead>
          <tr>
            {["Repo", "Flow", "Issue", "Size", "Status", "Suggestion"].map(
              (h) => (
                <th key={h} className="px-2 py-1">
                  {h}
                </th>
              ),
            )}
          </tr>
        </thead>
        <tbody>
          {pending && (
            <tr>
              <td colSpan={6} className="px-2 py-1 text-slate-500">
                Measuring worktrees...
              </td>
            </tr>
          )}
          {!pending && rows.length === 0 && (
            <tr>
              <td colSpan={6} className="px-2 py-1 text-slate-500">
                No worktrees found for the repos shown.
              </td>
            </tr>
          )}
          {rows.map((r) => (
            <tr key={`${r.repo}:${r.flow ?? r.issue}:${r.worktree}`}>
              <td className="px-2 py-1">{r.repo}</td>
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
