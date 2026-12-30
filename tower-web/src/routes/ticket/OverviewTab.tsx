import { ErrorNotice } from "../../components/ErrorNotice";
import {
  FlowOverviewSections,
  FlowSummary,
  LinkList,
} from "../../components/FlowSections";
import { queryErrorId } from "../../dismissStore";
import { ticketUrl } from "../../links";
import { qk, useFlow } from "../../queries";
import type { FlowDetail, TicketRow } from "../../types";
import type { TicketView } from "./ticketModel";

/** The ticket's linked tickets, from its row, else from its run. */
function Lists({
  repo,
  row,
  d,
  issueUrlBase,
}: {
  repo: string;
  row?: TicketRow;
  d?: FlowDetail;
  issueUrlBase: string | null;
}) {
  const from = row ?? d;
  if (!from) return null;
  return (
    <>
      <LinkList
        repo={repo}
        kind="requires"
        title={row?.kind === "epic" ? "Members" : "Requires"}
        links={from.requires ?? []}
        issueUrlBase={issueUrlBase}
      />
      <LinkList
        repo={repo}
        kind="required-by"
        title="Required by"
        links={
          from.required_by_links ??
          (row?.required_by ?? []).map((issue) => ({ issue }))
        }
        issueUrlBase={issueUrlBase}
      />
      <LinkList
        repo={repo}
        kind="related"
        title="Related"
        links={
          from.related_links ?? (row?.related ?? []).map((issue) => ({ issue }))
        }
        issueUrlBase={issueUrlBase}
      />
    </>
  );
}

function RunOverview({
  repo,
  issue,
  flow,
  view,
  issueUrlBase,
}: {
  repo: string;
  issue: number;
  flow: string;
  view: TicketView;
  issueUrlBase: string | null;
}) {
  const q = useFlow(repo, flow);
  const d = q.data;
  const { row, entry, finished, waiting, hidden } = view;
  if (q.isError || !d)
    return (
      <div className="space-y-3">
        {q.isError ? (
          <ErrorNotice
            message={`Flow detail unavailable: ${q.error.message}`}
            doing="Loading the ticket's run"
            place={{ kind: "ticket", repo, issue }}
            dismiss={{ kind: "hide", id: queryErrorId(qk.flow(repo, flow)) }}
          />
        ) : (
          <p className="text-slate-500">Loading flow...</p>
        )}
        <Lists repo={repo} row={row} issueUrlBase={issueUrlBase} />
      </div>
    );
  // The Needs you tab has the controls whenever it has an entry for this ticket.
  const shownElsewhere =
    entry !== undefined || finished.length > 0 || waiting.length > 0;
  return (
    <div data-testid="flow-detail" className="space-y-3">
      <section aria-label="This run" className="space-y-1">
        <h3 className="text-xs font-semibold uppercase text-slate-500">
          This run
        </h3>
        <FlowSummary d={d} repo={repo} flow={flow} />
      </section>
      <Lists repo={repo} row={row} d={d} issueUrlBase={issueUrlBase} />
      <FlowOverviewSections
        d={d}
        repo={repo}
        flow={flow}
        stopActions={!hidden && !shownElsewhere}
        answerHref={ticketUrl(repo, issue, { tab: "needs", flow })}
      />
    </div>
  );
}

/** The selected run's summary and stages, and the tickets this one is linked to. */
export function OverviewTab(props: {
  repo: string;
  issue: number;
  view: TicketView;
  issueUrlBase: string | null;
}) {
  const { view, repo, issueUrlBase } = props;
  if (view.flow) return <RunOverview {...props} flow={view.flow.name} />;
  return (
    <div className="space-y-3">
      <p className="text-sm">This ticket has no run yet.</p>
      <Lists repo={repo} row={view.row} issueUrlBase={issueUrlBase} />
    </div>
  );
}
