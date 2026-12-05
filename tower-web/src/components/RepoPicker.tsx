import { useQuery } from "@tanstack/react-query";
import { type ReactElement, useState } from "react";
import { getSnapshot } from "../api";

/** Repo list from the snapshot; the first repo is selected until the user picks another. */
export function useRepoPicker(): {
  repo: string | null;
  picker: ReactElement;
} {
  const snap = useQuery({ queryKey: ["snapshot"], queryFn: getSnapshot });
  const [chosen, setChosen] = useState<string | null>(null);
  const repos = snap.data?.repos ?? [];
  const repo =
    chosen !== null && repos.includes(chosen) ? chosen : (repos[0] ?? null);
  const picker = (
    <label className="flex items-center gap-2">
      Repo
      <select
        className="rounded border border-slate-300 px-2 py-1"
        value={repo ?? ""}
        onChange={(e) => setChosen(e.target.value)}
      >
        {repos.map((r) => (
          <option key={r} value={r}>
            {r}
          </option>
        ))}
      </select>
    </label>
  );
  return { repo, picker };
}
