// needsYouKind(row, flow): whether a ticket needs a human, and why.
import type {
  NeedsKind,
  NeedsYouKind,
  ReadableFlowRow,
  TicketRow,
} from "./types";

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
  if (row?.kind === "epic" && row.state === "ready_to_close") {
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
