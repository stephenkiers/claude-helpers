// needsYouKind(row, flow): whether a ticket needs a human, and why. markerOf(row, flow, setAside): the one
// status marker its Board card shows.
import {
  isNotFit,
  type NeedsKind,
  type NeedsYouKind,
  type ReadableFlowRow,
  type RequirementLink,
  type TicketRow,
  type TicketState,
} from "./types";

// ticketStateOf and isLaunchFailed are the only places here that may read `row.state`, and only for a server
// that sends neither `ticket_state` nor `registry_state`. #1366 removes `state`; these two are what it edits.

/** The lifecycle Tower shows for a ticket; null when it is removed or unknown. */
export function ticketStateOf(row: TicketRow): TicketState | null {
  if (row.ticket_state !== undefined) return row.ticket_state;
  switch (row.registry_state ?? row.state) {
    case "queued":
    case "launch_failed":
      return "not_started";
    case "launched":
      return "running";
    case "done":
      return "done";
    case "ready_to_close":
      return "ready_to_close";
    default:
      return null;
  }
}

/** True when Tower could not launch the ticket; it stays so until a human requeues it. */
export function isLaunchFailed(row: TicketRow): boolean {
  return (row.registry_state ?? row.state) === "launch_failed";
}

/** The flow fields the fallback reads. */
export type NeedsYouFlow = Pick<
  ReadableFlowRow,
  "status" | "held_by" | "shutdown_skip"
> & { stop_cls?: string };

/**
 * The server's `needs_you` decides whenever the ticket row carries it. The fallback below mirrors
 * scripts/tower/needs.py `waiting_items` and runs only when the row or the field is absent.
 */
export function needsYouKind(
  row: TicketRow | undefined,
  flow?: NeedsYouFlow,
): NeedsYouKind | null {
  if (flow?.status === "done") return null;
  if (typeof row?.needs_you === "boolean") {
    return row.needs_you ? (row.needs_you_kind ?? null) : null;
  }
  if (flow) return flowFallback(flow);
  if (row?.kind === "epic" && ticketStateOf(row) === "ready_to_close") {
    return "information";
  }
  return null;
}

function flowFallback(flow: NeedsYouFlow): NeedsYouKind | null {
  switch (flow.status) {
    case "waiting_human":
      return "decision";
    case "merge_gate":
      return "merge";
    case "stopped":
      // A flow parked by a hold is not waiting on a human; a held stop no hold covers any more is.
      if (
        flow.stop_cls === "held" &&
        (flow.held_by?.length ?? 0) > 0 &&
        !flow.shutdown_skip
      ) {
        return null;
      }
      return "problem";
    default:
      return null;
  }
}

/** The badge label for a kind; a launch failure with no flow reads "launch failed". */
export function needsYouLabel(
  kind: NeedsYouKind,
  launchFailed = false,
): string {
  switch (kind) {
    case "decision":
      return "question";
    case "merge":
      return "merge gate";
    case "problem":
      return launchFailed ? "launch failed" : "stopped";
    case "information":
      return "ready to close";
    case "your_steps":
      return "your turn";
    default: {
      const never: never = kind;
      return never;
    }
  }
}

/** The flow statuses the Board and Needs you search use, so `status:` means the same on both pages. */
export const ENTRY_STATUS: Record<NeedsKind, string> = {
  question: "waiting_human",
  merge_gate: "merge_gate",
  stop: "stopped",
  human_steps: "waiting_human",
};

/** The notification and search words for each needs-you kind (kept so keys do not change). */
export const KEY_OF_KIND: Record<NeedsYouKind, NeedsKind | "information"> = {
  decision: "question",
  merge: "merge_gate",
  problem: "stop",
  information: "information",
  your_steps: "human_steps",
};

/** What `kind:` matches: the kind itself and the older word for it, so saved searches keep working. */
export function searchKind(kind: NeedsYouKind): string {
  return `${kind} ${KEY_OF_KIND[kind]}`;
}

/** The one status marker a ticket's card shows. */
export type Marker =
  | { tag: "blocked"; blockers: RequirementLink[] }
  | { tag: "needs"; kind: NeedsYouKind; closeEpic?: boolean }
  | { tag: "none" };

/**
 * The marker for a ticket. The server's `blocked` wins over everything; it is never worked out from `requires`,
 * which only names the blockers. `setAside` is a finished or waiting ticket, which needs nobody.
 */
export function markerOf(
  row: TicketRow | undefined,
  flow?: ReadableFlowRow,
  setAside = false,
): Marker {
  if (row?.blocked === true) {
    return { tag: "blocked", blockers: row.requires.filter((r) => !r.met) };
  }
  if (setAside || flow?.status === "done") return { tag: "none" };
  // A ticket flow3 should not run waits for a choice; nothing went wrong.
  if (isNotFit(row) || isNotFit(flow))
    return { tag: "needs", kind: "decision" };
  const kind = needsYouKind(row, flow);
  if (kind === null) return { tag: "none" };
  if (row?.kind === "epic" && ticketStateOf(row) === "ready_to_close") {
    return { tag: "needs", kind: "merge", closeEpic: true };
  }
  return { tag: "needs", kind };
}

export interface MarkerText {
  icon: string;
  word: string;
}

/** The icon and word of a marker; null when there is none to show. */
export function markerText(marker: Marker): MarkerText | null {
  switch (marker.tag) {
    case "blocked":
      return { icon: "⊘", word: "Blocked" };
    case "needs":
      return needsText(marker.kind, marker.closeEpic === true);
    case "none":
      return null;
    default: {
      const never: never = marker;
      return never;
    }
  }
}

function needsText(kind: NeedsYouKind, closeEpic: boolean): MarkerText {
  switch (kind) {
    case "problem":
      return { icon: "!", word: "Problem" };
    case "decision":
      return { icon: "?", word: "Decide" };
    case "merge":
      return { icon: "⇄", word: closeEpic ? "Close epic" : "Merge" };
    case "information":
      return { icon: "i", word: "Review" };
    case "your_steps":
      return { icon: "☐", word: "Your turn" };
    default: {
      const never: never = kind;
      return never;
    }
  }
}
