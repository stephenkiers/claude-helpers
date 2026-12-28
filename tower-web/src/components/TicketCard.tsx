import { useState } from "react";
import { stepsOnCard } from "../needsRule";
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
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { HoldControl } from "./HoldControl";
import { yourTurnLabel } from "./HumanSteps";
import { PriorityBadge } from "./PriorityBadge";
import { SplitParts } from "./SplitParts";
import { TicketTitle } from "./TicketTitle";

export interface BoardItem {
  key: string;
  repo: string;
  issue: number;
  title: string;
  epic: string | null;
  priority: Priority;
  /** The ticket's effective priority and what raised it; absent when the row has none. */
  priorityReason?: PriorityReason;
  created: string;
  status: string | null;
  stage: string;
  flow: string | null;
  stale: boolean;
  baseSecs: number | null;
  /** A ticket that requires others and never runs a flow. */
  isEpic?: boolean;
  /** What this one waits for; a met requirement is struck through. */
  requires?: RequirementLink[];
  /** Issues that require this one (search only). */
  requiredBy?: number[];
  /** Holds covering this card's ticket (any scope); empty or absent when none. */
  held?: Hold[];
  /** Why this card's flow was not restarted after a shutdown. */
  shutdownSkip?: string;
  /** A stopped flow's stop class; "held" means it parked on a hold. */
  stopCls?: string;
  /** A split parent's card: its parts and whether Start is offered. */
  split?: SplitCard | null;
  /** Why a human is needed on this card, or null; from the server's needs_you (see ticketStatus.ts). */
  needsYou: NeedsYouKind | null;
  /** Set on a ticket flow3 should not run (a not_fit stop); shown neutrally, not as stopped. */
  suitability?: Suitability | null;
  /** The ticket's human steps, when it has any (from its needs entry). Done and dropped count as finished. */
  steps?: HumanStepsView | null;
}

export function TicketCard({
  item,
  liveSecs,
  pending,
  onOpen,
}: {
  item: BoardItem;
  liveSecs: number | null;
  pending: boolean;
  onOpen: () => void;
}) {
  const id = `${item.repo}-${item.issue}`;
  const ready = item.status === "ready_to_close";
  const requires = item.requires ?? [];
  const blocked = requires.some((r) => !r.met);
  const heldBy = item.held ?? [];
  const held = heldBy.length > 0;
  const placed = heldBy.find(isPlacedHold);
  // An epic is held through its members, so its card's control is the epic hold.
  const holdScope = item.isEpic ? "epic" : "ticket";
  // A split parent's card can carry a hold placed before Start (ticket scope) or after (epic scope), so the
  // hold is found by this card's scope first, then by the other scope on the same issue.
  // Only placed holds are candidates: a shutdown hold cannot be released, so it is never passed on.
  const placedHere = heldBy
    .filter(isPlacedHold)
    .filter((h) => h.target === item.issue);
  const holdOnCard =
    placedHere.find((h) => h.scope === holdScope) ?? placedHere[0];
  const done = item.stage === "done" || item.status === "done";
  const needs = item.needsYou;
  const waiting = needs !== null && needs !== "information";
  // Open steps show even without a needs kind, except on a held ticket: that one waits on the hold.
  const steps = stepsOnCard({
    needsYou: needs,
    steps: item.steps,
    held,
  });
  // A stopped card keeps its stop wording; its steps show in the panel, not in place of "stopped".
  const stopped = needs === "problem";
  // A launch failure with no flow reads "launch failed" alone.
  const launchFailed = item.flow === null && item.status === "launch_failed";
  const card = (
    <button
      type="button"
      onClick={onOpen}
      className="block w-full rounded border border-slate-200 bg-white p-2 text-left text-sm shadow-sm hover:border-slate-400"
    >
      <div className="flex flex-wrap items-center gap-1 text-xs text-slate-500">
        <span>{item.repo}</span>
        <span>#{item.issue}</span>
        <PriorityBadge
          priority={item.priority}
          reason={item.priorityReason}
          testId={`priority-${id}`}
        />
        {pending ? (
          <span
            data-testid={`priority-pending-${id}`}
            className="text-amber-600"
          >
            pending
          </span>
        ) : null}
        {item.isEpic ? (
          <span className="rounded bg-slate-100 px-1 text-slate-700">epic</span>
        ) : null}
        {ready ? (
          <span className="rounded bg-green-100 px-1 text-green-800">
            ready to close
          </span>
        ) : null}
        {held ? (
          <span
            data-testid={`held-${id}`}
            className="rounded bg-slate-200 px-1 text-slate-800"
          >
            {placed
              ? `Held · ${placed.scope}`
              : item.status === "running"
                ? "Shutdown · will park"
                : "Shutdown · waiting"}
          </span>
        ) : null}
        {item.shutdownSkip ? (
          <span
            data-testid={`skipped-${id}`}
            className="rounded bg-amber-100 px-1 text-amber-800"
          >
            Not restarted: {item.shutdownSkip}
          </span>
        ) : null}
        {isNotFit(item) ? (
          <span
            data-testid={`not-fit-${id}`}
            className="rounded bg-slate-200 px-1 text-slate-800"
          >
            not for flow3
          </span>
        ) : null}
        {(steps || waiting) && !isNotFit(item) ? (
          <span
            data-testid={`need-${id}`}
            className={`rounded px-1 ${stopped ? "bg-amber-100 text-amber-800" : "bg-blue-100 text-blue-800"}`}
          >
            {launchFailed && !steps
              ? needsYouLabel("problem", true)
              : `${
                  steps && !stopped
                    ? yourTurnLabel(steps)
                    : needs === null || needs === "your_steps"
                      ? "your turn"
                      : needsYouLabel(needs)
                } · ${item.stage.replace("_", " ")}`}
          </span>
        ) : null}
        {item.stale ? (
          <span data-testid={`stale-${id}`} className="text-red-600">
            stale
          </span>
        ) : null}
      </div>
      <TicketTitle variant="card" title={item.title} />
      {item.epic ? (
        <div className="text-xs text-slate-500">{item.epic}</div>
      ) : null}
      {item.flow === null && item.requires && item.requires.length > 0 ? (
        <div data-testid={`requires-${id}`} className="text-xs text-slate-500">
          requires{" "}
          {item.requires.map((r, i) => (
            <span key={r.issue}>
              {i > 0 ? ", " : null}
              <span
                data-testid={`requires-${id}-${r.issue}`}
                title={r.why}
                className={r.met ? "line-through" : undefined}
              >
                #{r.issue}
              </span>
            </span>
          ))}
          {item.requires.map((r) =>
            r.label ? <div key={r.issue}>{r.label}</div> : null,
          )}
        </div>
      ) : null}
      {liveSecs !== null ? (
        <div data-testid={`in-state-${id}`} className="text-xs text-slate-500">
          {formatDuration(liveSecs)}
        </div>
      ) : null}
    </button>
  );
  const badge = blocked ? <BlockedBadge id={id} requires={requires} /> : null;
  // A button cannot nest in the card's button (the badge, Close and the hold control are
  // buttons of their own), so the card is always a wrapper around them. A click on the
  // wrapper itself opens the card, as a click on the card's button does.
  return (
    // biome-ignore lint/a11y/noStaticElementInteractions lint/a11y/useKeyWithClickEvents: a mouse-only convenience; the card's own button inside is the keyboard path
    <div
      data-testid={`card-${id}`}
      className="relative space-y-1"
      onClick={(e) => {
        if (e.target === e.currentTarget) onOpen();
      }}
    >
      {card}
      {item.split ? <SplitParts repo={item.repo} card={item.split} /> : null}
      {badge}
      {ready ? <CloseEpic repo={item.repo} issue={item.issue} /> : null}
      {done ? null : (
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

function BlockedBadge({
  id,
  requires,
}: {
  id: string;
  requires: RequirementLink[];
}) {
  const [shown, setShown] = useState(false);
  return (
    <div className="absolute top-1 right-1">
      <button
        type="button"
        data-testid={`blocked-${id}`}
        aria-label="Blocked: show requirements"
        aria-expanded={shown}
        onMouseEnter={() => setShown(true)}
        onMouseLeave={() => setShown(false)}
        onFocus={() => setShown(true)}
        onBlur={() => setShown(false)}
        className="rounded bg-red-600 px-1.5 text-xs font-bold text-white"
      >
        blocked
      </button>
      {shown ? (
        <ul
          data-testid={`blocked-list-${id}`}
          className="absolute right-0 z-20 w-52 rounded border border-slate-300 bg-white p-2 text-xs shadow-lg"
        >
          {requires.map((r) => (
            <li
              key={r.issue}
              data-testid={`blocked-item-${id}-${r.issue}`}
              className={r.met ? "line-through" : undefined}
            >
              #{r.issue} {r.title}
              {r.stage ? ` (${r.stage})` : ""}
              {!r.met && r.queued === false ? ", not queued" : ""}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function CloseEpic({ repo, issue }: { repo: string; issue: number }) {
  const cmd = useCommand(repo);
  return (
    <div className="text-sm">
      <button
        type="button"
        disabled={cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "close_epic", payload: { issue } })}
        className="rounded border px-2 disabled:opacity-50"
      >
        Close issue #{issue}
      </button>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}
