import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { getPrecedents, postCommand } from "../api";
import { useRepoPicker } from "../components/RepoPicker";
import type { Decision } from "../types";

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
  const { repo, picker } = useRepoPicker();
  const [filter, setFilter] = useState("");
  const q = useQuery({
    queryKey: ["precedents", repo],
    queryFn: () => getPrecedents(repo ?? ""),
    enabled: repo !== null,
  });
  const retire = useMutation({
    mutationFn: (v: { key: string; retired: boolean }) =>
      postCommand(repo ?? "", "retire_precedent", {
        decision_key: v.key,
        retired: v.retired,
      }),
    onSuccess: () => q.refetch(),
  });
  const needle = filter.trim().toLowerCase();
  const rows = (q.data ?? []).filter((d) => matches(d, needle));
  const rates = hitRates(q.data ?? []);
  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-center gap-4">
        {picker}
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
      {q.isError && <p className="text-red-700">{q.error.message}</p>}
      {retire.isError && <p className="text-red-700">{retire.error.message}</p>}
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
          {rows.map((d) => (
            <tr
              key={d.key}
              className={d.retired ? "text-slate-400 line-through" : ""}
            >
              <td className="px-2 py-1">{d.ts.slice(0, 10)}</td>
              <td className="px-2 py-1">{d.issue ?? ""}</td>
              <td className="px-2 py-1">{d.kind ?? ""}</td>
              <td className="px-2 py-1">{(d.themes ?? []).join(", ")}</td>
              <td className="px-2 py-1">{d.question ?? ""}</td>
              <td className="px-2 py-1">{d.answer_text ?? ""}</td>
              <td className="px-2 py-1">{d.source ?? ""}</td>
              <td className="px-2 py-1">{tookLabel(d)}</td>
              <td className="px-2 py-1">
                <button
                  type="button"
                  className="rounded border border-slate-300 px-2 py-0.5"
                  disabled={retire.isPending}
                  onClick={() =>
                    retire.mutate({ key: d.key, retired: !d.retired })
                  }
                >
                  {d.retired ? "Restore" : "Retire"}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
