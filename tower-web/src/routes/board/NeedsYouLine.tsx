import { Fragment } from "react";
import { AppLink } from "../../components/AppLink";
import { ticketUrl } from "../../links";
import { ticketKey } from "../../ticketRef";
import type { TicketId } from "../../needsYouView";

/**
 * The line above the Board's columns: how many tickets need you. A ticket can need you and have no card
 * (an epic that was not made by a split and is not ready to close, or a closed split parent that Tower has
 * marked done), so "Needs me only" cannot show it and the line names it.
 */
export function NeedsYouLine({
  count,
  cardless,
}: {
  count: number;
  cardless: TicketId[];
}) {
  return (
    <p data-testid="needs-you-count" className="text-sm font-medium">
      {count === 1 ? "1 needs you" : `${count} need you`}
      {cardless.length > 0 && (
        <>
          {" "}
          <span
            data-testid="needs-you-no-card"
            className="font-normal text-slate-600"
          >
            (
            {cardless.length === 1
              ? "1 has no card here:"
              : `${cardless.length} have no card here:`}{" "}
            {cardless.map((t, i) => (
              <Fragment key={ticketKey(t.repo, t.issue)}>
                {i > 0 && ", "}
                <AppLink
                  href={ticketUrl(t.repo, t.issue)}
                  className="underline"
                >
                  {t.repo} #{t.issue}
                </AppLink>
              </Fragment>
            ))}
            )
          </span>
        </>
      )}
    </p>
  );
}
