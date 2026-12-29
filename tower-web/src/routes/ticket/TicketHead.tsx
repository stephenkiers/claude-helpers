import type { ReactNode } from "react";
import { AppLink } from "../../components/AppLink";
import { HoldControl } from "../../components/HoldControl";
import { PriorityBadge } from "../../components/PriorityBadge";
import { PrioritySelect } from "../../components/PrioritySelect";
import { RepoPill } from "../../components/RepoPill";
import { keyOf } from "../../focus";
import { ticketHref, ticketUrl } from "../../links";
import { usePendingPriorities } from "../../mutations";
import { toPriority } from "../../priority";
import { isLaunchFailed, ticketStateOf } from "../../ticketStatus";
import {
  type Hold,
  isPlacedHold,
  type PlacedHold,
  type Snapshot,
  type TicketLink,
  type TicketState,
} from "../../types";
import { boardHref } from "../board/boardReturn";
import type { TicketView } from "./ticketModel";

const LINK = "text-blue-700 underline";

const STATE_WORDS: Record<TicketState, string> = {
  not_started: "Not started",
  running: "Running",
  done: "Done",
  ready_to_close: "Ready to close",
};

/** The ticket's state in words, from its row, else from its run. */
function stateWords({ row, flow }: TicketView): string {
  if (row) {
    if (isLaunchFailed(row)) return "Launch failed";
    const state = ticketStateOf(row);
    return state ? STATE_WORDS[state] : "State unknown";
  }
  if (!flow) return "State unknown";
  return flow.status === "done" ? "Done" : "Running";
}

/** The placed hold that covers the ticket (its own first), and any shutdown hold on it. */
function holdsOn(
  snapshot: Snapshot,
  repo: string,
  issue: number,
  view: TicketView,
): { placed?: PlacedHold; shutdown?: Hold } {
  const isOwn = (h: Hold) =>
    h.repo === repo &&
    (h.scope === "ticket" || h.scope === "epic") &&
    h.target === issue;
  const holds = [
    ...(view.row?.held_by ?? []),
    ...(view.flow?.held_by ?? []),
    ...(snapshot.holds?.[repo] ?? []).filter(
      (h) => isOwn(h) || h.scope === "repo",
    ),
  ];
  const placed = holds.filter(isPlacedHold);
  return {
    placed: placed.find(isOwn) ?? placed[0],
    shutdown: holds.find((h) => h.scope === "shutdown"),
  };
}

/** "Requires #1 A, #2 B" on one line; nothing when there are none. */
function LinkLine({
  title,
  testId,
  links,
}: {
  title: string;
  testId: string;
  links: { issue: number; title?: string | null; href: string | null }[];
}) {
  if (links.length === 0) return null;
  return (
    <div data-testid={testId} className="flex flex-wrap gap-x-3 text-sm">
      <span className="text-slate-500">{title}</span>
      <ul className="flex flex-wrap gap-x-3">
        {links.map((l) => {
          const text = `#${l.issue}${l.title ? ` ${l.title}` : ""}`;
          return (
            <li key={l.issue}>
              {l.href ? (
                <AppLink className={LINK} href={l.href}>
                  {text}
                </AppLink>
              ) : (
                text
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** What the page shows above its tabs, whichever tab is open. */
export function TicketHead({
  snapshot,
  repo,
  issue,
  view,
}: {
  snapshot: Snapshot;
  repo: string;
  issue: number;
  view: TicketView;
}) {
  const pending = usePendingPriorities().get(keyOf({ repo, issue }));
  const { row, flow, cost } = view;
  const base = snapshot.repo_meta?.[repo]?.issue_url_base ?? null;
  const title = row?.title ?? flow?.title ?? "";
  const own = toPriority(row?.priority ?? flow?.priority);
  const epic = row?.kind === "epic";
  const state = stateWords(view);
  const stage = row?.stage ?? flow?.stage;
  const github = ticketHref(repo, { issue }, base);
  const { placed, shutdown } = holdsOn(snapshot, repo, issue, view);

  const linked = (l: TicketLink & { queued?: boolean }) => ({
    issue: l.issue,
    title: l.title,
    href: ticketHref(repo, l, base),
  });
  const titles = new Map(
    (row?.required_by_links ?? []).map((l) => [l.issue, l.title]),
  );
  const blocks = row?.blocks ?? (row?.blocking ? row.required_by : []);
  const epics = row?.epic_links ?? [];

  let holds: ReactNode = null;
  if (state !== "Done") {
    holds = (
      <>
        <HoldControl
          repo={repo}
          scope={placed?.scope ?? (epic ? "epic" : "ticket")}
          target={placed ? placed.target : issue}
          held={placed}
        />
        {shutdown ? (
          <p className="text-sm text-slate-600">{shutdown.reason}</p>
        ) : null}
      </>
    );
  }

  return (
    <header data-testid="ticket-head" className="space-y-2">
      <AppLink className={`text-sm ${LINK}`} href={boardHref()}>
        ‹ Board
      </AppLink>
      <div className="flex flex-wrap items-center gap-2">
        <RepoPill repo={repo} color={snapshot.repo_meta?.[repo]?.color} />
        <h2 className="text-lg font-semibold">
          #{issue}
          {title ? ` ${title}` : ""}
        </h2>
        {github ? (
          <a
            className={`text-sm ${LINK}`}
            href={github}
            target="_blank"
            rel="noreferrer"
          >
            GitHub issue
          </a>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <PriorityBadge
          priority={own}
          reason={row?.priority_reason}
          testId="detail-priority"
        />
        {row ? (
          <PrioritySelect repo={repo} issue={issue} value={pending ?? own} />
        ) : null}
        <span data-testid="ticket-state">
          {state}
          {stage ? ` · ${stage}` : ""}
        </span>
        {cost !== null ? (
          <span data-testid="ticket-cost">
            ${cost.toFixed(2)} over all runs
          </span>
        ) : null}
      </div>
      <LinkLine
        title={epic ? "Members" : "Requires"}
        testId="head-requires"
        links={(row?.requires ?? []).map(linked)}
      />
      <LinkLine
        title="Blocking"
        testId="head-blocking"
        links={blocks.map((n) => ({
          issue: n,
          title: titles.get(n),
          href: ticketUrl(repo, n),
        }))}
      />
      <LinkLine
        title="Epic"
        testId="head-epics"
        links={epics.map((e) => ({
          issue: e.issue,
          title: e.title,
          href: ticketUrl(repo, e.issue),
        }))}
      />
      {epics.length === 0 && row?.epic ? (
        <p data-testid="head-epics" className="text-sm">
          <span className="text-slate-500">Epic</span> {row.epic}
        </p>
      ) : null}
      {holds}
    </header>
  );
}
