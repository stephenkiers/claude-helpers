import { ticketHref } from "../links";
import { useRepoMeta } from "../ticketRef";
import { needsYouKind, needsYouLabel } from "../ticketStatus";
import type { TicketRow } from "../types";
import { PriorityBadge } from "./PriorityBadge";
import { RepoPill } from "./RepoPill";
import { TicketTitle } from "./TicketTitle";

function OtherRow({ repo, row }: { repo: string; row: TicketRow }) {
  const meta = useRepoMeta(repo);
  const kind = needsYouKind(row);
  const href = ticketHref(
    repo,
    { issue: row.issue },
    meta?.issue_url_base ?? null,
  );
  return (
    <li className="flex min-w-0 items-center gap-2">
      <RepoPill repo={repo} color={meta?.color ?? null} />
      <TicketTitle
        variant="link"
        issue={row.issue}
        title={row.title}
        href={href}
      />
      <PriorityBadge priority={row.priority} reason={row.priority_reason} />
      {kind && (
        <span className="text-slate-500">
          {needsYouLabel(kind, row.registry_state === "launch_failed")}
        </span>
      )}
    </li>
  );
}

/**
 * Tickets that need a human but have no entry in needs.entries: a plain list with no actions of its own.
 * Renders nothing for an empty list.
 */
export function OtherNeedsYou(props: {
  tickets: { repo: string; row: TicketRow }[];
}) {
  const { tickets } = props;
  if (tickets.length === 0) return null;
  return (
    <section
      data-testid="other-needs-you"
      aria-label="Also needs you"
      className="space-y-1"
    >
      <h2 className="text-xs font-semibold uppercase text-slate-500">
        Also needs you
      </h2>
      <ul className="text-sm">
        {tickets.map(({ repo, row }) => (
          <OtherRow key={`${repo}#${row.issue}`} repo={repo} row={row} />
        ))}
      </ul>
    </section>
  );
}
