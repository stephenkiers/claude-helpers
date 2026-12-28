import { ticketHref } from "../links";
import { useRepoMeta } from "../ticketRef";
import type { TicketRow } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { PriorityBadge } from "./PriorityBadge";
import { RepoPill } from "./RepoPill";
import { TicketTitle } from "./TicketTitle";

export function CloseEpic({ repo, issue }: { repo: string; issue: number }) {
  const cmd = useCommand(repo);
  return (
    <div className="text-sm">
      <button
        type="button"
        disabled={cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "close_epic", payload: { issue } })}
        className="rounded border px-2 disabled:opacity-50"
      >
        Close issue #{issue}
      </button>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}

/** A Needs you card for an epic whose requirements are all met: what finished, and the Close button. */
export function EpicCloseCard({ repo, row }: { repo: string; row: TicketRow }) {
  const meta = useRepoMeta(repo);
  const base = meta?.issue_url_base ?? null;
  return (
    <section
      data-testid="epic-close-card"
      aria-label={`${repo} #${row.issue} ready to close`}
      className="space-y-2 rounded-lg border border-slate-300 p-3"
    >
      <div className="flex min-w-0 items-center gap-2 text-sm">
        <RepoPill repo={repo} color={meta?.color ?? null} />
        <TicketTitle
          variant="link"
          issue={row.issue}
          title={row.title}
          href={ticketHref(repo, { issue: row.issue }, base)}
        />
        <PriorityBadge priority={row.priority} reason={row.priority_reason} />
        <span className="text-slate-500">ready to close</span>
      </div>
      <p className="text-sm">
        Everything this epic requires is finished. Closing it closes the issue.
      </p>
      <ul className="text-sm text-slate-500">
        {row.requires.map((r) => (
          <li key={r.issue}>
            <TicketTitle
              variant="link"
              issue={r.issue}
              title={r.title ?? ""}
              href={ticketHref(repo, { issue: r.issue }, base)}
            />
          </li>
        ))}
      </ul>
      <CloseEpic repo={repo} issue={row.issue} />
    </section>
  );
}
