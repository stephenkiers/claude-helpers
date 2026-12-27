export type TicketTitleProps =
  | { variant: "card"; title: string }
  | { variant: "drawer"; repo: string; issue: number; title: string };

/** A ticket's title as the caller's current markup has it. Plain text in drawer; no wrapper element. */
export function TicketTitle(props: TicketTitleProps) {
  if (props.variant === "card") {
    return <div className="font-medium">{props.title}</div>;
  }
  return (
    <>
      {props.repo} #{props.issue}: {props.title}
    </>
  );
}
