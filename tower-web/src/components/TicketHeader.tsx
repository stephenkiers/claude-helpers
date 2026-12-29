import { cardPrompt, claudeCommand } from "../claudePrompts";
import { stepsSummary } from "../needsRule";
import { PRIORITY_URGENT } from "../priority";
import { useTicketRef } from "../ticketRef";
import { formatWaited } from "../time";
import type { NeedsEntry } from "../types";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { IssueLink } from "./IssueLink";
import { PriorityBadge } from "./PriorityBadge";
import { PrioritySelect } from "./PrioritySelect";
import { RepoPill } from "./RepoPill";
import { TicketTitle } from "./TicketTitle";

export function TicketHeader(props: {
  entry: NeedsEntry;
  expanded: boolean;
  bodyId: string;
  titleId: string;
  color?: string | null;
  issueUrlBase?: string | null;
  worktree: string | null;
  onToggle: () => void;
  readOnly?: boolean;
  /** Questions with a pick the reader has not sent yet. */
  unsent?: number;
  /** The reader collapsed this ticket by hand; it waits, collapsed, in its ranked place. */
  setAside?: boolean;
  /** The page around the row has the title and priority control: show the summary line without them. */
  embedded?: boolean;
}) {
  const {
    entry,
    expanded,
    bodyId,
    titleId,
    color,
    issueUrlBase,
    worktree,
    onToggle,
    readOnly,
    unsent,
    embedded,
  } = props;

  const ref = useTicketRef(entry.repo, entry.issue);
  const tagText: string[] = [];
  if ((ref?.priority_reason?.effective ?? entry.priority) >= PRIORITY_URGENT) {
    tagText.push("Urgent");
  }
  if (entry.stage !== null) {
    tagText.push(entry.stage);
  }
  if (props.setAside) {
    tagText.push("set aside");
  }
  if (entry.epic) {
    tagText.push(entry.epic);
  }
  if (entry.tags && entry.tags.length > 0) {
    tagText.push(...entry.tags);
  }

  // A vanished (read-only) row says so in the header, which shows even while the row is collapsed.
  const waiting = readOnly
    ? "no longer waiting"
    : `waiting ${formatWaited(entry.waiting_secs)}`;
  let summary = "";
  if (entry.status === "waiting_human") {
    const n = entry.cards.length;
    summary = `${n} question${n === 1 ? "" : "s"} · ${waiting}`;
  } else if (entry.status === "merge_gate") {
    summary = `merge gate · ${waiting}`;
  } else if (entry.kind === "your_steps") {
    // The steps' own wording: "your turn", not the question wording.
    const s = entry.steps;
    const left = s ? stepsSummary(s) : "";
    summary = `your turn${left ? ` · ${left}` : ""} · ${waiting}`;
  } else if (entry.status === "stopped") {
    summary = `stopped · ${waiting}`;
  } else if (entry.status === "launch_failed") {
    summary = `launch failed · ${waiting}`;
  } else if (entry.status === "ready_to_close") {
    summary = readOnly
      ? "ready to close · no longer waiting"
      : "ready to close";
  }

  const summaryLine = `${[...tagText, summary].filter(Boolean).join(" · ")}${unsent ? ` · ${unsent} picked, not sent` : ""}`;

  return (
    <div
      className={`relative grid grid-cols-[1fr_auto] items-center gap-2 rounded ${embedded ? "" : "hover:bg-slate-50"}`}
    >
      {embedded ? (
        <p className="text-sm text-slate-500">{summaryLine}</p>
      ) : (
        <button
          type="button"
          id={titleId}
          aria-expanded={expanded}
          aria-controls={bodyId}
          onClick={onToggle}
          className="text-left after:absolute after:inset-0 after:content-['']"
        >
          <span className="flex items-center gap-1">
            <span
              aria-hidden="true"
              data-testid="ticket-chevron"
              className={`inline-block text-slate-500 transition-transform ${expanded ? "rotate-90" : ""}`}
            >
              ▸
            </span>
            <TicketTitle variant="row" title={entry.title} />
          </span>
          <span className="block text-sm text-slate-500">{summaryLine}</span>
        </button>
      )}
      <div className="relative z-10 flex items-center gap-2">
        <RepoPill repo={entry.repo} color={color} />
        <PriorityBadge
          priority={entry.priority}
          reason={ref?.priority_reason}
        />
        {embedded ? null : (
          <PrioritySelect
            repo={entry.repo}
            issue={entry.issue}
            value={entry.priority}
            compact
            disabled={readOnly}
          />
        )}
        <IssueLink issue={entry.issue} base={issueUrlBase} />
        <CopyFlowCommand
          command={worktree ? claudeCommand(worktree, cardPrompt(entry)) : null}
        />
      </div>
    </div>
  );
}
