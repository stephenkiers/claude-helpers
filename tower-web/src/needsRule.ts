// The one rule for "this ticket waits on the human", read by the board column, the card badge, the
// notifications and the Needs you search words. Each surface used to carry its own copy of it.
import { KEY_OF_KIND } from "./ticketStatus";
import type {
  HumanStepsView,
  NeedsEntry,
  NeedsKind,
  NeedsYouKind,
  Snapshot,
} from "./types";

/** What the rule reads about one ticket or flow. */
export interface NeedsFacts {
  /** The server's needs-you kind for it, or null. */
  needsYou: NeedsYouKind | null;
  /** Its human steps, when it has any. */
  steps?: HumanStepsView | null;
  /** True while a hold covers it: it waits on the hold, not on the person. */
  held?: boolean;
}

/** Open steps wait on the person, unless a hold covers the ticket. */
export function hasOpenSteps(
  facts: Pick<NeedsFacts, "steps" | "held">,
): boolean {
  return (facts.steps?.open ?? 0) > 0 && !facts.held;
}

/** Whether the ticket waits on the human: the server's kind, or open human steps. */
export function waitsOnHuman(facts: NeedsFacts): boolean {
  return facts.needsYou !== null || hasOpenSteps(facts);
}

/** The steps a card shows: with a waiting kind (information alone is not waiting), or with open steps. */
export function stepsOnCard(facts: NeedsFacts): HumanStepsView | null {
  const waiting = facts.needsYou !== null && facts.needsYou !== "information";
  return facts.steps && (waiting || hasOpenSteps(facts)) ? facts.steps : null;
}

/** The notification and search word for a kind. */
export function needKey(kind: NeedsYouKind): NeedsKind | "information" {
  return KEY_OF_KIND[kind];
}

/** The human-steps view of a flow, from its needs entry (kind human_steps, a merge gate or a stop with steps). */
export function stepsOfFlow(
  snap: Snapshot,
  repo: string,
  issue: number,
  flow: string,
): HumanStepsView | null {
  const list: NeedsEntry[] = snap.needs.entries ?? snap.needs.top;
  return (
    list.find(
      (e) => e.repo === repo && e.issue === issue && e.flow === flow && e.steps,
    )?.steps ?? null
  );
}

/** Steps finished so far: done or dropped. Every count on every surface reads this one. */
export function finishedCount(view: HumanStepsView): number {
  return view.done + view.dropped;
}

/** "3 things for you to do, 1 done": one wording for the panel, the card header and the board. */
export function stepsSummary(view: HumanStepsView): string {
  return `${view.total} ${view.total === 1 ? "thing" : "things"} for you to do, ${finishedCount(view)} done`;
}
