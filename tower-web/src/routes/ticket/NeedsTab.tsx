import type { ReactNode } from "react";
import { AppLink } from "../../components/AppLink";
import { CloseEpic } from "../../components/CloseEpic";
import { ErrorNotice } from "../../components/ErrorNotice";
import { SetAsideList } from "../../components/SetAsideList";
import { TicketRow } from "../../components/TicketRow";
import { launchError } from "../../embeddedErrors";
import { keyOf } from "../../focus";
import { ticketHref } from "../../links";
import { worktreeOf } from "../../needsYouView";
import { isLaunchFailed, ticketStateOf } from "../../ticketStatus";
import type { Snapshot } from "../../types";
import { useEntryMemory } from "../../useEntryMemory";
import { useWindowView } from "../../windowView";
import type { TicketView } from "./ticketModel";

const LINK = "text-blue-700 underline";

/** Stands in for the cards of a repo this window hides. */
function HiddenRepo({ snapshot, repo }: { snapshot: Snapshot; repo: string }) {
  const { setShown } = useWindowView(snapshot);
  return (
    <div className="space-y-2 text-sm">
      <p>This repo is hidden, so its cards are not shown.</p>
      <button
        type="button"
        className="rounded border border-slate-400 px-2 py-1"
        onClick={() => setShown(repo, true)}
      >
        Show this repo
      </button>
    </div>
  );
}

/** Why no card shows, and what the human can do about it. */
function NoCard({
  repo,
  issue,
  view,
}: {
  repo: string;
  issue: number;
  view: TicketView;
}): ReactNode {
  const { row, flow, finished, waiting } = view;
  if (row && isLaunchFailed(row)) {
    return (
      <div className="space-y-1 text-sm">
        <p>
          Tower could not launch this ticket. It needs a requeue before Tower
          tries again.
        </p>
        {row.last_error ? (
          <ErrorNotice
            message={row.last_error}
            doing="Launching a ticket"
            place={{ kind: "ticket", repo, issue }}
            dismiss={{
              kind: "hide",
              id: launchError(repo, issue, row.last_error).id,
            }}
          />
        ) : null}
      </div>
    );
  }
  const state = row ? ticketStateOf(row) : null;
  if (row?.kind === "epic" && state === "ready_to_close") {
    return (
      <div className="space-y-2 text-sm">
        <p>Every ticket in this epic is finished, so it can be closed.</p>
        <CloseEpic repo={repo} issue={issue} />
      </div>
    );
  }
  if (row?.needs_you && finished.length === 0 && waiting.length === 0) {
    return (
      <p className="text-sm">
        Tower says this ticket needs you, but it has no card to show. Its
        Overview tab may say why.
      </p>
    );
  }
  if (state === "not_started" && !flow) {
    return (
      <p className="text-sm">
        This ticket has not started. Nothing is waiting on you.
      </p>
    );
  }
  return <p className="text-sm">Nothing is waiting on you.</p>;
}

/** The ticket's cards: the same row, drafts, receipts and in-flight state as the Needs you page. */
export function NeedsTab({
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
  const key = keyOf({ repo, issue });
  const { lastSeen, flights, receipts, keepReceipt } = useEntryMemory(
    snapshot,
    { selectedKey: key },
  );
  if (view.hidden) return <HiddenRepo snapshot={snapshot} repo={repo} />;

  const meta = snapshot.repo_meta?.[repo];
  const base = meta?.issue_url_base ?? null;
  const live = view.entry;
  const entry = live ?? lastSeen.get(key);
  const flight = flights.get(key);
  const unmet = (view.row?.requires ?? []).filter((r) => !r.met);

  return (
    <div className="space-y-3">
      {view.row?.blocked ? (
        <p data-testid="ticket-blocked" className="text-sm text-amber-800">
          Blocked: waits on{" "}
          {unmet.map((r, i) => {
            const href = ticketHref(repo, r, base);
            const text = `#${r.issue}${r.title ? ` ${r.title}` : ""}`;
            return (
              <span key={r.issue}>
                {i > 0 ? ", " : ""}
                {href ? (
                  <AppLink className={LINK} href={href}>
                    {text}
                  </AppLink>
                ) : (
                  text
                )}
              </span>
            );
          })}
        </p>
      ) : null}
      {flight ? (
        <section aria-label="In progress" className="text-sm text-slate-600">
          <h3 className="font-semibold">In progress</h3>
          <p>
            {flight.what} · {flight.state}
          </p>
        </section>
      ) : null}
      {entry ? (
        <div hidden={flight !== undefined}>
          <TicketRow
            embedded
            entry={entry}
            held={entry.held_by}
            worktree={worktreeOf(snapshot, entry)}
            expanded
            onToggle={() => {}}
            color={meta?.color ?? null}
            issueUrlBase={base}
            readOnly={!live}
            keptReceipt={receipts.get(key)}
            onReceipt={(r) => keepReceipt(key, r)}
          />
        </div>
      ) : null}
      {live || flight ? null : <NoCard repo={repo} issue={issue} view={view} />}
      <SetAsideList
        snapshot={snapshot}
        entries={view.finished}
        title="Finished"
        testId="ticket-finished"
        putAway
      />
      <SetAsideList
        snapshot={snapshot}
        entries={view.waiting}
        title="Waiting on another ticket"
        testId="ticket-waiting"
        putAway
      />
    </div>
  );
}
