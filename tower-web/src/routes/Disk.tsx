import { useQueries } from "@tanstack/react-query";
import { useState } from "react";
import { ErrorNotice } from "../components/ErrorNotice";
import { useShownRepos } from "../components/useShownRepos";
import { queryErrorId } from "../dismissStore";
import { duError } from "../embeddedErrors";
import { diskQuery, qk } from "../queries";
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

/** Why one worktree has no size. */
function DuErrorNotice({ row }: { row: DiskRow & { repo: string } }) {
  const { repo, issue } = row;
  const failed = duError(repo, row);
  if (!failed) return null;
  return (
    <ErrorNotice
      message={failed.message}
      doing="Measuring a worktree"
      place={issue ? { kind: "ticket", repo, issue } : { kind: "repo", repo }}
      dismiss={{ kind: "hide", id: failed.id }}
    />
  );
}

export function Disk() {
  const { repos, loaded } = useShownRepos();
  const [showGone, setShowGone] = useState(false);
  const qs = useQueries({
    queries: repos.map((repo) => diskQuery(repo)),
  });
  const rows = qs
    .flatMap((q, i) =>
      (q.data ?? []).map((r) => ({ ...r, repo: repos[i] ?? "" })),
    )
    .sort(bySize);
  // When the snapshot itself failed, Layout shows that error; Disk does not add its own.
  const pending = !loaded || qs.some((q) => q.isPending);
  const error = qs.find((q) => q.isError)?.error;
  const gone = rows.filter((r) => r.gone);
  const unfinished = gone.filter((r) => r.status !== "done").length;
  const visible = showGone ? rows : rows.filter((r) => !r.gone);
  return (
    <section className="space-y-3">
      {repos.map((repo, i) => {
        const failed = qs[i]?.error;
        return failed ? (
          <ErrorNotice
            key={repo}
            message={failed.message}
            doing="Measuring this repo's worktrees"
            place={{ kind: "repo", repo }}
            dismiss={{ kind: "hide", id: queryErrorId(qk.disk(repo)) }}
          />
        ) : null;
      })}
      {gone.length > 0 && (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <button
            type="button"
            aria-expanded={showGone}
            className="rounded border border-slate-300 px-2 py-1"
            onClick={() => setShowGone((v) => !v)}
          >
            {`${gone.length} gone ${gone.length === 1 ? "worktree" : "worktrees"}`}
            {unfinished > 0 ? `, ${unfinished} not finished` : ""}
          </button>
          <span className="text-xs text-slate-500">
            Gone means the flow's worktree folder no longer exists.
          </span>
        </div>
      )}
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
          {!pending && !error && rows.length === 0 && (
            <tr>
              <td colSpan={6} className="px-2 py-1 text-slate-500">
                No worktrees found for the repos shown.
              </td>
            </tr>
          )}
          {!pending && !error && rows.length > 0 && visible.length === 0 && (
            <tr>
              <td colSpan={6} className="px-2 py-1 text-slate-500">
                No current worktrees: every worktree here is gone.
              </td>
            </tr>
          )}
          {visible.map((r) => (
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
                <DuErrorNotice row={r} />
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
