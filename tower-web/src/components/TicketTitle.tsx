import { AppLink } from "./AppLink";

export type TicketTitleProps =
  | { variant: "card"; title: string }
  | { variant: "row"; title: string }
  | { variant: "plain"; issue: number; title: string }
  | { variant: "drawer"; repo: string; issue: number; title: string }
  | {
      variant: "flow";
      repo: string;
      issue: number;
      title: string;
      href: string | null;
    }
  | { variant: "link"; issue: number; title: string; href: string | null }
  | {
      variant: "lineup";
      issue: number | null;
      name: string;
      title?: string | null;
      href: string;
    };

/** A ticket's title as text plus its "<repo> #<issue>" label. Pure; the title is unchanged. */
export function ticketTitleText(ticket: {
  repo: string;
  issue: number;
  title: string;
}): { title: string; label: string } {
  return { title: ticket.title, label: `${ticket.repo} #${ticket.issue}` };
}

const LINK_CLASS = "text-blue-700 underline";

/** The issue number: a link when there is an href, else a plain span. */
function IssueMark({ issue, href }: { issue: number; href: string | null }) {
  return href ? (
    <AppLink className={LINK_CLASS} href={href}>
      #{issue}
    </AppLink>
  ) : (
    <span>#{issue}</span>
  );
}

/**
 * A ticket's title as the caller's current markup has it. Plain-text variants add no wrapper element:
 * the caller supplies the heading or list item.
 */
export function TicketTitle(props: TicketTitleProps) {
  switch (props.variant) {
    case "card":
      return <div className="font-medium">{props.title}</div>;
    case "row":
      return (
        <span
          className="block min-w-0 truncate font-semibold"
          title={props.title}
        >
          {props.title}
        </span>
      );
    case "plain":
      return (
        <>
          #{props.issue} {props.title}
        </>
      );
    case "drawer": {
      const t = ticketTitleText(props);
      return <>{`${t.label}: ${t.title}`}</>;
    }
    case "flow":
      return (
        <>
          {props.repo} <IssueMark issue={props.issue} href={props.href} />:{" "}
          {props.title}
        </>
      );
    case "link":
      return (
        <>
          <IssueMark issue={props.issue} href={props.href} />
          {props.title ? ` ${props.title}` : ""}
        </>
      );
    case "lineup": {
      const head = props.issue !== null ? `#${props.issue}` : props.name;
      return (
        <AppLink className={LINK_CLASS} href={props.href}>
          {head}
          {props.title ? ` ${props.title}` : ""}
        </AppLink>
      );
    }
  }
}
