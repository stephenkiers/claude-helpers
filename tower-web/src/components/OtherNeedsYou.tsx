import { issueUrl } from "../links";
import { useRepoMeta } from "../ticketRef";
import { needsYouKind, needsYouLabel } from "../ticketStatus";
import type { TicketRow } from "../types";
import { RepoPill } from "./RepoPill";

/** The issue page on GitHub, derived from the repo name (owner.name) as ticketHref does without a base. */
function issueHref(repo: string, issue: number): string | null {
  const m = /^([^.]+)\.(.+)$/.exec(repo);
  return m ? `https://github.com/${m[1]}/${m[2]}/issues/${issue}` : null;
}

function OtherRow({ repo, row }: { repo: string; row: TicketRow }) {
  const meta = useRepoMeta(repo);
  const kind = needsYouKind(row);
  const base = meta?.issue_url_base ?? null;
  const href = base ? issueUrl(base, row.issue) : issueHref(repo, row.issue);
  return (
    <li className="flex min-w-0 items-center gap-2">
      <RepoPill repo={repo} color={meta?.color ?? null} />
      {href ? (
        <a
          href={href}
          className="text-blue-700 underline"
          target="_blank"
          rel="noreferrer"
        >
          #{row.issue}
        </a>
      ) : (
        <span>#{row.issue}</span>
      )}
      <span className="min-w-0 truncate">{row.title}</span>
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
