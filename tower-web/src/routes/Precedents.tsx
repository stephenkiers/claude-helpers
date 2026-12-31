import { useQueries, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { ErrorNotice } from "../components/ErrorNotice";
import { useShownRepos } from "../components/useShownRepos";
import { queryErrorId } from "../dismissStore";
import { precedentsQuery, qk } from "../queries";
import { formatDay } from "../time";
import type { Decision } from "../types";
import { useCommand } from "../useCommand";

/** While a retire/restore waits for the orchestrator, the precedents are polled this often (ms). */
export const PENDING_POLL_MS = 1000;

/**
 * The Retire/Restore button of one row. From the click until the precedents show the new value the row is
 * pending (button disabled); a failed command clears pending and shows why.
 */
function RetireCell(props: {
  repo: string;
  d: Decision;
  target: boolean | undefined;
  onPending: (target: boolean | null) => void;
}) {
  const { repo, d, target, onPending } = props;
  const qc = useQueryClient();
  const cmd = useCommand(repo, {
    onSettled: () =>
      void qc.invalidateQueries({ queryKey: qk.precedents(repo) }),
  });
  const failed = cmd.phase === "failed";
  useEffect(() => {
    if (failed) onPending(null);
  }, [failed, onPending]);
  const pending = target !== undefined;
  return (
    <>
      <button
        type="button"
        className="rounded border border-slate-300 px-2 py-0.5 disabled:opacity-50"
        disabled={pending || cmd.phase === "sending"}
        onClick={() => {
          onPending(!d.retired);
          cmd.send({
            kind: "retire_precedent",
            payload: { decision_key: d.key, retired: !d.retired },
          });
        }}
      >
        {d.retired ? "Restore" : "Retire"}
      </button>
      {pending && (
        <span role="status" className="ml-1 text-xs text-amber-700">
          pending
        </span>
      )}
      {failed && cmd.error && (
        <ErrorNotice
          variant="inline"
          message={cmd.error}
          doing="Retiring or restoring a precedent"
          place={{ kind: "repo", repo }}
          dismiss={{ kind: "reset", run: cmd.reset }}
        />
      )}
    </>
  );
}

function matches(d: Decision, needle: string): boolean {
  if (needle === "") return true;
  const hay = [
    d.question,
    d.answer_text,
    d.kind,
    d.source,
    ...(d.themes ?? []),
    d.issue === undefined ? undefined : String(d.issue),
  ];
  return hay.some((h) => h?.toLowerCase().includes(needle));
}

function tookLabel(d: Decision): string {
  if (d.took_recommendation === true) return "Took the recommendation";
  if (d.took_recommendation === false) return "Chose differently";
  return "";
}

export function hitRates(
  rows: Decision[],
): { kind: string; took: number; total: number }[] {
  const by = new Map<string, { took: number; total: number }>();
  for (const d of rows) {
    if (d.took_recommendation === undefined || d.took_recommendation === null)
      continue;
    const kind = d.kind ?? "";
    const e = by.get(kind) ?? { took: 0, total: 0 };
    e.total += 1;
    if (d.took_recommendation) e.took += 1;
    by.set(kind, e);
  }
  return [...by.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([kind, e]) => ({ kind, ...e }));
}

export function Precedents() {
  const { repos } = useShownRepos();
  const [filter, setFilter] = useState("");
  // Decision key -> the `retired` value a sent command should produce.
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const anyPending = Object.keys(pending).length > 0;
  const qs = useQueries({
    queries: repos.map((repo) => ({
      ...precedentsQuery(repo),
      refetchInterval: anyPending ? PENDING_POLL_MS : false,
    })),
  });
  // Decision keys are only unique within a repo, so rows carry their repo and pending is keyed by both.
  const all = qs.flatMap((q, i) => {
    const repo = repos[i] ?? "";
    return (q.data ?? []).map((d) => ({
      ...d,
      repo,
      pkey: `${repo}\n${d.key}`,
    }));
  });
  const pendingLoad = qs.some((q) => q.isPending);
  // A row that now shows its target value is no longer pending.
  const data = all;
  useEffect(() => {
    if (!data) return;
    setPending((p) => {
      const next = { ...p };
      let changed = false;
      for (const d of data) {
        if (next[d.pkey] !== undefined && next[d.pkey] === d.retired) {
          delete next[d.pkey];
          changed = true;
        }
      }
      return changed ? next : p;
    });
  }, [data]);
  const [pendingSetters] = useState(
    () => new Map<string, (t: boolean | null) => void>(),
  );
  const setterFor = (key: string) => {
    let f = pendingSetters.get(key);
    if (!f) {
      f = (t: boolean | null) =>
        setPending((p) => {
          if (t === null) {
            if (!(key in p)) return p;
            const { [key]: _, ...rest } = p;
            return rest;
          }
          return { ...p, [key]: t };
        });
      pendingSetters.set(key, f);
    }
    return f;
  };
  const needle = filter.trim().toLowerCase();
  const rows = all.filter((d) => matches(d, needle));
  const rates = hitRates(all);
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2">
          Filter
          <input
            type="text"
            className="rounded border border-slate-300 px-2 py-1"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </label>
      </div>
      {repos.map((repo, i) => {
        const failed = qs[i]?.error;
        return failed ? (
          <ErrorNotice
            key={repo}
            message={failed.message}
            doing="Loading this repo's precedents"
            place={{ kind: "repo", repo }}
            dismiss={{ kind: "hide", id: queryErrorId(qk.precedents(repo)) }}
          />
        ) : null;
      })}
      {rates.length > 0 && (
        <ul aria-label="Recommendation hit rate by kind" className="text-sm">
          {rates.map((r) => (
            <li key={r.kind}>
              {r.kind || "(no kind)"}: took the recommendation {r.took} of{" "}
              {r.total} ({Math.round((100 * r.took) / r.total)}%)
            </li>
          ))}
        </ul>
      )}
      <table className="w-full text-left text-sm">
        <thead>
          <tr>
            {[
              "Repo",
              "Date",
              "Issue",
              "Kind",
              "Themes",
              "Question",
              "Answer",
              "Answered by",
              "Recommendation",
            ].map((h) => (
              <th key={h} className="px-2 py-1">
                {h}
              </th>
            ))}
            <th className="px-2 py-1">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {pendingLoad && (
            <tr>
              <td colSpan={10} className="px-2 py-1 text-slate-500">
                Loading precedents...
              </td>
            </tr>
          )}
          {!pendingLoad && rows.length === 0 && (
            <tr>
              <td colSpan={10} className="px-2 py-1 text-slate-500">
                {needle === ""
                  ? "No precedents recorded yet."
                  : "No precedent matches the filter."}
              </td>
            </tr>
          )}
          {rows.map((d) => (
            <tr
              key={d.pkey}
              className={d.retired ? "text-slate-400 line-through" : ""}
            >
              <td className="px-2 py-1">{d.repo}</td>
              <td className="px-2 py-1">{formatDay(d.ts)}</td>
              <td className="px-2 py-1">{d.issue ?? ""}</td>
              <td className="px-2 py-1">{d.kind ?? ""}</td>
              <td className="px-2 py-1">{(d.themes ?? []).join(", ")}</td>
              <td className="px-2 py-1">{d.question ?? ""}</td>
              <td className="px-2 py-1">{d.answer_text ?? ""}</td>
              <td className="px-2 py-1">{d.source ?? ""}</td>
              <td className="px-2 py-1">{tookLabel(d)}</td>
              <td className="px-2 py-1">
                <RetireCell
                  repo={d.repo}
                  d={d}
                  target={pending[d.pkey]}
                  onPending={setterFor(d.pkey)}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
