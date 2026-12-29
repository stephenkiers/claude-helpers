import { type CSSProperties, type KeyboardEvent, useState } from "react";
import { ticketHref, ticketUrl } from "../links";
import type { ColumnKey } from "../routes/board/columns";
import { epicNumber } from "../routes/board/columns";
import { useRepoMeta } from "../ticketRef";
import type { Marker } from "../ticketStatus";
import { needsYouLabel } from "../ticketStatus";
import { formatDuration } from "../time";
import {
  type Hold,
  type HumanStepsView,
  isNotFit,
  isPlacedHold,
  type NeedsYouKind,
  type Priority,
  type PriorityReason,
  type RequirementLink,
  type SplitCard,
  type Suitability,
} from "../types";
import { AppLink } from "./AppLink";
import { CloseEpic } from "./CloseEpic";
import { HoldControl } from "./HoldControl";
import { yourTurnLabel } from "./HumanSteps";
import { PriorityBadge } from "./PriorityBadge";
import { SplitParts } from "./SplitParts";
import { StatusChip } from "./StatusChip";
import { TicketTitle } from "./TicketTitle";

/** Why a stopped ticket needs nobody: its work is finished, or it waits on another ticket. */
export type SetAside =
  | { kind: "finished" }
  | { kind: "waiting"; on: number | null };

export interface BoardItem {
  /** `repo#issue`: a ticket has one card. */
  key: string;
  repo: string;
  issue: number;
  title: string;
  epic: string | null;
  /** The ticket's own priority, which is what a pending edit changes. */
  ownPriority: Priority;
  /** The priority it launches at (after inheritance): shown, sorted and filtered on. */
  priority: Priority;
  /** What raised the priority; absent when the row has none. */
  priorityReason?: PriorityReason;
  created: string;
  column: ColumnKey;
  status: string | null;
  /** The run the card shows, or null when the ticket has no current one. */
  flow: string | null;
  stale: boolean;
  baseSecs: number | null;
  /** A ticket that requires others and never runs a flow. */
  isEpic: boolean;
  /** What this one waits for; a met requirement is struck through. */
  requires?: RequirementLink[];
  /** Issues that require this one (search only). */
  requiredBy?: number[];
  /** Holds covering this card's ticket (any scope); empty when none. */
  held: Hold[];
  /** Why this card's flow was not restarted after a shutdown. */
  shutdownSkip?: string;
  /** A split parent's card: its parts and whether Start is offered. */
  split?: SplitCard | null;
  /** Set on a ticket flow3 should not run; shown neutrally, not as stopped. */
  suitability: Suitability | null;
  /** The human steps to show, when it has any. Done and dropped count as finished. */
  steps: HumanStepsView | null;
  /** The card's one status marker. */
  marker: Marker;
  /** Tower could not launch it. */
  launchFailed: boolean;
  /** On the list of tickets that need the human ("Needs me only"). */
  needsYou: boolean;
  /** The server's word; never worked out from `requires`. */
  blocked: boolean;
  blocking: boolean;
  /** The unfinished tickets this one blocks. */
  blocks: number[];
  setAside?: SetAside;
}

const BAR_KIND: Record<NeedsYouKind, string> = {
  problem: "problem",
  decision: "decision",
  merge: "merge",
  information: "information",
  // Human steps share the decision colours, as on the chip.
  your_steps: "decision",
};

/** The card's left bar and border: a bar for what needs you, and a full border only for a problem. */
function boxStyle(marker: Marker): CSSProperties {
  if (marker.tag !== "needs") return { borderLeftColor: "transparent" };
  const colour = `var(--st-${BAR_KIND[marker.kind]}-bar)`;
  if (marker.kind === "problem") return { borderColor: colour };
  return {
    borderLeftColor: colour,
    borderLeftStyle: marker.kind === "information" ? "dashed" : "solid",
  };
}

/** The words beside the chip that its one word leaves out. */
function markerDetail(item: BoardItem): string | null {
  if (item.marker.tag !== "needs") return null;
  if (item.marker.kind === "problem")
    return needsYouLabel("problem", item.launchFailed);
  return item.steps ? yourTurnLabel(item.steps) : null;
}

/** Whether a hold covers this card's ticket (any scope). */
export function isHeld(item: BoardItem): boolean {
  return (item.held?.length ?? 0) > 0;
}

export function TicketCard({
  item,
  liveSecs,
  pending,
  narrow = false,
}: {
  item: BoardItem;
  liveSecs: number | null;
  pending: boolean;
  /** In a narrow column the tags shrink to icons. */
  narrow?: boolean;
}) {
  const id = `${item.repo}-${item.issue}`;
  const { marker } = item;
  // An epic is held through its members, so its card's control is the epic hold.
  const holdScope = item.isEpic ? "epic" : "ticket";
  // A split parent's card can carry a hold placed before Start (ticket scope) or after (epic scope), so the
  // hold is found by this card's scope first, then by the other scope on the same issue.
  // Only placed holds are candidates: a shutdown hold cannot be released, so it is never passed on.
  const placedHere = item.held
    .filter(isPlacedHold)
    .filter((h) => h.target === item.issue);
  const holdOnCard =
    placedHere.find((h) => h.scope === holdScope) ?? placedHere[0];
  const readyEpic = item.isEpic && item.status === "ready_to_close";
  const detail = markerDetail(item);
  const dim = marker.tag === "blocked" ? "opacity-60" : undefined;
  // Controls are siblings of the card's box, never inside its link.
  return (
    <div data-testid={`card-${id}`} className="relative space-y-1">
      <div
        data-marker={marker.tag === "needs" ? marker.kind : marker.tag}
        className="relative rounded border border-transparent border-l-4 bg-white p-2 text-left text-sm shadow-sm has-focus-visible:ring-2 has-focus-visible:ring-blue-600 hover:shadow-md"
        style={boxStyle(marker)}
      >
        <div className="flex flex-wrap items-center gap-1 text-xs text-slate-500">
          <span>{item.repo}</span>
          <span>#{item.issue}</span>
          {item.isEpic ? (
            <span className="rounded bg-slate-100 px-1 text-slate-700">
              epic
            </span>
          ) : null}
          {item.stale ? (
            <span data-testid={`stale-${id}`} className="text-red-600">
              stale
            </span>
          ) : null}
        </div>
        {marker.tag === "blocked" ? (
          <BlockedChip id={id} repo={item.repo} marker={marker} />
        ) : marker.tag === "needs" ? (
          <div
            data-testid={`need-${id}`}
            className="flex flex-wrap items-center gap-1 text-xs text-slate-600"
          >
            <StatusChip marker={marker} />
            {detail ? <span>{detail}</span> : null}
          </div>
        ) : null}
        <Tags item={item} id={id} narrow={narrow} />
        {/* The link's `after:` box covers the whole card, so a click anywhere on it opens the ticket. */}
        <AppLink
          href={ticketUrl(item.repo, item.issue)}
          aria-label={`#${item.issue} ${item.title}`}
          className="block outline-none after:absolute after:inset-0"
        >
          <div className={dim}>
            <TicketTitle variant="card" title={item.title} />
          </div>
        </AppLink>
        <div className={dim}>
          <Requires item={item} id={id} />
          {liveSecs !== null ? (
            <div
              data-testid={`in-state-${id}`}
              className="text-xs text-slate-500"
            >
              {formatDuration(liveSecs)}
            </div>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center justify-end gap-1 text-xs">
          {pending ? (
            <span
              data-testid={`priority-pending-${id}`}
              className="text-amber-600"
            >
              pending
            </span>
          ) : null}
          <PriorityBadge
            priority={item.priority}
            reason={item.priorityReason}
            testId={`priority-${id}`}
          />
        </div>
      </div>
      {item.split ? <SplitParts repo={item.repo} card={item.split} /> : null}
      {readyEpic ? <CloseEpic repo={item.repo} issue={item.issue} /> : null}
      {item.column === "done" ? null : (
        <HoldControl
          repo={item.repo}
          scope={holdOnCard?.scope ?? holdScope}
          target={item.issue}
          held={holdOnCard}
        />
      )}
    </div>
  );
}

/** What this ticket waits for, on a card with no run. */
function Requires({ item, id }: { item: BoardItem; id: string }) {
  const requires = item.requires ?? [];
  if (item.flow !== null || requires.length === 0) return null;
  return (
    <div data-testid={`requires-${id}`} className="text-xs text-slate-500">
      requires{" "}
      {requires.map((r, i) => (
        <span key={r.issue}>
          {i > 0 ? ", " : null}
          <span
            data-testid={`requires-${id}-${r.issue}`}
            title={r.why}
            // Above the card's link, so the tooltip still shows.
            className={`relative z-10 ${r.met ? "line-through" : ""}`}
          >
            #{r.issue}
          </span>
        </span>
      ))}
      {requires.map((r) =>
        r.label ? <div key={r.issue}>{r.label}</div> : null,
      )}
    </div>
  );
}

/** A neutral outline tag; in a narrow column only its icon shows, with the text as tooltip and name. */
function Tag({
  icon,
  text,
  narrow,
  testId,
  title,
  href,
}: {
  icon: string;
  text: string;
  narrow: boolean;
  testId?: string;
  title?: string;
  href?: string;
}) {
  // Above the card's link, so the tooltip shows and a tag that is a link can be clicked.
  const className =
    "relative z-10 rounded border border-slate-300 px-1 text-xs text-slate-600";
  const shared = {
    "data-testid": testId,
    title: title ?? (narrow ? text : undefined),
    className,
  };
  const body = narrow ? (
    <>
      <span aria-hidden="true">{icon}</span>
      <span className="sr-only">{text}</span>
    </>
  ) : (
    text
  );
  return href ? (
    <AppLink href={href} {...shared}>
      {body}
    </AppLink>
  ) : (
    <span {...shared}>{body}</span>
  );
}

function heldText(item: BoardItem): string {
  const placed = item.held.find(isPlacedHold);
  if (placed) return `Held · ${placed.scope}`;
  return item.status === "running"
    ? "Shutdown · will park"
    : "Shutdown · waiting";
}

function setAsideText(note: SetAside): string {
  if (note.kind === "finished") return "Stopped, already finished";
  return note.on === null
    ? "Stopped, waiting on another ticket"
    : `Stopped, waiting on #${note.on}`;
}

function Tags({
  item,
  id,
  narrow,
}: {
  item: BoardItem;
  id: string;
  narrow: boolean;
}) {
  const epic = item.epic === null ? null : epicNumber(item.epic);
  return (
    <div className="flex flex-wrap items-center gap-1 empty:hidden">
      {item.blocking && item.blocks.length > 0 ? (
        <Tag
          icon="⛓"
          text={`Blocks ${item.blocks.length}`}
          title={`Blocks ${item.blocks.map((n) => `#${n}`).join(", ")}`}
          narrow={narrow}
          testId={`blocks-${id}`}
        />
      ) : null}
      {epic !== null ? (
        <Tag
          icon="◆"
          text={`epic #${epic}`}
          title={item.epic ?? undefined}
          href={ticketUrl(item.repo, epic)}
          narrow={narrow}
          testId={`epic-${id}`}
        />
      ) : item.epic ? (
        <Tag icon="◆" text={item.epic} narrow={narrow} />
      ) : null}
      {item.held.length > 0 ? (
        <Tag
          icon="⏸"
          text={heldText(item)}
          narrow={narrow}
          testId={`held-${id}`}
        />
      ) : null}
      {item.shutdownSkip ? (
        <Tag
          icon="↺"
          text={`Not restarted: ${item.shutdownSkip}`}
          narrow={narrow}
          testId={`skipped-${id}`}
        />
      ) : null}
      {isNotFit(item) ? (
        <Tag
          icon="⊝"
          text="not for flow3"
          narrow={narrow}
          testId={`not-fit-${id}`}
        />
      ) : null}
      {item.setAside ? (
        <Tag
          icon="■"
          text={setAsideText(item.setAside)}
          narrow={narrow}
          testId={`set-aside-${id}`}
        />
      ) : null}
    </div>
  );
}

/** What to do about an unmet requirement that will not clear by itself; "" when waiting is enough. */
function nextStep(r: RequirementLink): string {
  const needsAction =
    r.why === "closed-unmerged" ||
    r.why === "unverified" ||
    r.why === "stopped";
  return !r.met && needsAction ? (r.message ?? "") : "";
}

/** The Blocked chip: a link to its one blocker, or a button that opens the list of several. */
function BlockedChip({
  id,
  repo,
  marker,
}: {
  id: string;
  repo: string;
  marker: Extract<Marker, { tag: "blocked" }>;
}) {
  const [open, setOpen] = useState(false);
  const base = useRepoMeta(repo)?.issue_url_base ?? null;
  const { blockers } = marker;
  const hrefOf = (r: RequirementLink) =>
    ticketHref(repo, r, base) ?? ticketUrl(repo, r.issue);
  const chip = <StatusChip marker={marker} />;
  const testId = `blocked-${id}`;
  const only = blockers.length === 1 ? blockers[0] : undefined;
  if (only) {
    return (
      <AppLink
        href={hrefOf(only)}
        data-testid={testId}
        aria-label={`Blocked by #${only.issue}`}
        title={[`#${only.issue} ${only.title ?? ""}`.trim(), nextStep(only)]
          .filter(Boolean)
          .join("\n")}
        className="relative z-10 inline-block"
      >
        {chip}
      </AppLink>
    );
  }
  if (blockers.length === 0) {
    return (
      <span data-testid={testId} className="inline-block">
        {chip}
      </span>
    );
  }
  const closeOnEscape = (e: KeyboardEvent) => {
    if (e.key === "Escape") setOpen(false);
  };
  return (
    // The list opens inside the card: a floating one would be cut off by the scrolling columns.
    <div className="relative z-10">
      <button
        type="button"
        data-testid={testId}
        aria-label={`Blocked by ${blockers.length} tickets`}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        onKeyDown={closeOnEscape}
      >
        {chip}
      </button>
      {open ? (
        <ul
          data-testid={`blocked-list-${id}`}
          className="mt-1 space-y-1 rounded border border-slate-300 bg-white p-2 text-xs"
        >
          {blockers.map((r) => (
            <li key={r.issue} data-testid={`blocked-item-${id}-${r.issue}`}>
              <AppLink href={hrefOf(r)} className="underline">
                #{r.issue} {r.title}
              </AppLink>
              {r.stage ? ` (${r.stage})` : ""}
              {!r.met && r.queued === false ? ", not queued" : ""}
              {nextStep(r) ? (
                <div className="text-slate-600">{nextStep(r)}</div>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
