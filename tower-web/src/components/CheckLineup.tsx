import { useQuery } from "@tanstack/react-query";
import { getCheckQueue } from "../api";
import { formatDuration } from "../time";
import type { LineupTicket } from "../types";

/** One shared query: the panel and every open flow drawer read the same cached answer. */
export function useCheckQueue() {
  return useQuery({
    queryKey: ["check-queue"],
    queryFn: getCheckQueue,
    refetchInterval: 5000,
  });
}

function basename(path: string | null): string {
  if (!path) return "";
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

export function ordinal(n: number): string {
  const rem = n % 100;
  if (rem >= 11 && rem <= 13) return `${n}th`;
  return `${n}${["th", "st", "nd", "rd"][n % 10 > 3 ? 0 : n % 10] ?? "th"}`;
}

/** Seconds the ticket has spent in its state, counting on by `extra` since the data arrived. */
function secsIn(t: LineupTicket, extra: number): number | null {
  const base = t.state === "running" ? t.running_secs : t.waiting_secs;
  return base === null ? null : base + extra;
}

/** A hidden repo hides its flow's checks; a check with no flow matches on the queue's <owner>.<name> key. */
export function isHiddenTicket(
  t: LineupTicket,
  hidden: (repo: string) => boolean,
  repos: string[],
): boolean {
  if (t.flow) return hidden(t.flow.repo);
  return repos.some(
    (r) => hidden(r) && (t.repo === r || t.repo.endsWith(`.${r}`)),
  );
}

/** "behind #670" for a waiter: the flow issue of the ticket ahead, else its label. */
export function behindText(t: LineupTicket): string {
  if (!t.behind) return "";
  if (t.behind.issue !== null) return `behind #${t.behind.issue}`;
  return `behind ${t.behind.label || basename(t.behind.worktree) || "another check"}`;
}

export function CheckLineup({
  hidden = () => false,
  repos = [],
}: {
  hidden?: (repo: string) => boolean;
  repos?: string[];
}) {
  const q = useCheckQueue();
  const extra = Math.max(
    0,
    Math.floor((Date.now() - (q.dataUpdatedAt || Date.now())) / 1000),
  );
  const tickets = (q.data ?? []).filter(
    (t) => !isHiddenTicket(t, hidden, repos),
  );
  return (
    <section data-testid="check-lineup" className="space-y-1 text-sm">
      <h3 className="text-xs font-semibold uppercase text-slate-500">
        Test lineup
      </h3>
      {q.isError ? (
        <p className="text-slate-500">Check queue unavailable.</p>
      ) : tickets.length === 0 ? (
        <p className="text-slate-500">
          {q.data ? "No checks queued" : "Loading checks..."}
        </p>
      ) : (
        <ol className="space-y-1">
          {tickets.map((t, i) => {
            const secs = secsIn(t, extra);
            return (
              <li
                key={`${t.repo}-${t.worktree}-${t.label}-${i}`}
                data-testid={`lineup-${t.state}`}
                className="flex flex-wrap items-center gap-x-2"
              >
                <span className="w-16 text-xs uppercase text-slate-500">
                  {t.state === "running" ? "running" : `#${t.position}`}
                </span>
                {t.flow ? (
                  <a
                    className="text-blue-700 underline"
                    href={`/flow/${encodeURIComponent(t.flow.repo)}/${encodeURIComponent(t.flow.name)}`}
                  >
                    {t.flow.issue !== null ? `#${t.flow.issue}` : t.flow.name}
                    {t.flow.title ? ` ${t.flow.title}` : ""}
                  </a>
                ) : (
                  <span>
                    {t.label || "check"}{" "}
                    <span className="text-slate-500">
                      {basename(t.worktree)}
                    </span>
                  </span>
                )}
                {t.priority === "gate" ? (
                  <span
                    data-testid="lineup-gate"
                    className="rounded bg-amber-100 px-1 text-xs text-amber-800"
                  >
                    gate
                  </span>
                ) : null}
                {secs !== null ? (
                  <span className="text-slate-500">
                    {t.state === "running" ? "running" : "waited"}{" "}
                    {formatDuration(secs)}
                  </span>
                ) : null}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}

/** One line for a flow drawer: "Tests: running for 3m 0s" or "Tests: waiting, 2nd in line (behind #670)". Null when none. */
export function flowTestsLine(
  tickets: LineupTicket[] | undefined,
  repo: string,
  flow: string,
  extra = 0,
): string | null {
  const t = (tickets ?? []).find(
    (x) => x.flow?.repo === repo && x.flow.name === flow,
  );
  if (!t) return null;
  const secs = secsIn(t, extra);
  if (t.state === "running")
    return `Tests: running${secs === null ? "" : ` for ${formatDuration(secs)}`}`;
  const behind = behindText(t);
  return `Tests: waiting, ${ordinal(t.position ?? 1)} in line${behind ? ` (${behind})` : ""}`;
}
