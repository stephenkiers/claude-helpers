import { useDismissed } from "../dismissStore";
import { unreadableFlowError } from "../embeddedErrors";
import { ErrorNotice } from "./ErrorNotice";

/** A list item for a flow Tower could not read. Dismissing the error hides the whole item. */
export function UnreadableFlow({
  row,
}: {
  row: { repo: string; name: string; error: string };
}) {
  const { id, message } = unreadableFlowError(row);
  if (useDismissed(id, message)) return null;
  return (
    <li>
      <ErrorNotice
        variant="inline"
        message={message}
        doing="Reading a flow's record"
        place={{ kind: "repo", repo: row.repo }}
        dismiss={{ kind: "hide", id }}
      />
    </li>
  );
}
