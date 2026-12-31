import type { ReactNode } from "react";
import { queryErrorId } from "../dismissStore";
import { issueUrlFromPr, prUrl } from "../links";
import { qk, useFlow } from "../queries";
import { useTicketRef } from "../ticketRef";
import type { FlowDetail as Detail } from "../types";
import { ErrorNotice } from "./ErrorNotice";
import {
  FlowJournalSection,
  FlowOverviewSections,
  FlowSummary,
  LinkList,
} from "./FlowSections";
import { PriorityBadge } from "./PriorityBadge";
import { TicketTitle } from "./TicketTitle";

/** The flow's heading and summary lines. Its own component so the ticket lookup runs once the flow has loaded. */
function FlowHeader({
  d,
  repo,
  flow,
  hideTitle,
  issueHref,
  actions,
}: {
  d: Detail;
  repo: string;
  flow: string;
  hideTitle: boolean;
  issueHref: string | null;
  actions: ReactNode;
}) {
  const ref = useTicketRef(d.repo || repo, d.issue);
  return (
    <header className="space-y-1">
      <h3 className={hideTitle ? "sr-only" : "font-semibold"}>
        <TicketTitle
          variant="flow"
          repo={d.repo}
          issue={d.issue}
          title={d.title}
          href={issueHref}
        />
      </h3>
      <FlowSummary
        d={d}
        repo={repo}
        flow={flow}
        lead={
          <PriorityBadge
            priority={d.priority}
            reason={ref?.priority_reason}
            testId="detail-priority"
          />
        }
      />
      {actions}
    </header>
  );
}

/** The whole detail of one flow. Used on /flow/<repo>/<flow>, for a flow with no ticket page. */
export function FlowDetail({
  repo,
  flow,
  actions,
  hideTitle = false,
  issueUrlBase,
}: {
  repo: string;
  flow: string;
  /** The caller already shows the title; keep it for screen readers only. */
  hideTitle?: boolean;
  /** Extra controls under the header. */
  actions?: ReactNode;
  /** Base URL for GitHub issue links, e.g., https://github.com/owner/repo */
  issueUrlBase?: string | null;
}) {
  const q = useFlow(repo, flow);
  if (q.isError)
    return (
      <ErrorNotice
        message={`Flow detail unavailable: ${q.error.message}`}
        doing="Loading a flow"
        place={{ kind: "repo", repo }}
        dismiss={{ kind: "hide", id: queryErrorId(qk.flow(repo, flow)) }}
      />
    );
  const d = q.data;
  if (!d) return <p className="text-slate-500">Loading flow...</p>;
  const issueHref = issueUrlFromPr(prUrl(d.pr ?? null), d.issue);
  return (
    <div data-testid="flow-detail" className="space-y-3">
      <FlowHeader
        d={d}
        repo={repo}
        flow={flow}
        hideTitle={hideTitle}
        issueHref={issueHref}
        actions={actions}
      />

      <LinkList
        repo={d.repo || repo}
        kind="requires"
        title="Requires"
        links={d.requires ?? []}
        issueUrlBase={issueUrlBase}
      />
      <LinkList
        repo={d.repo || repo}
        kind="required-by"
        title="Required by"
        links={d.required_by_links ?? []}
        issueUrlBase={issueUrlBase}
      />
      <LinkList
        repo={d.repo || repo}
        kind="related"
        title="Related"
        links={d.related_links ?? []}
        issueUrlBase={issueUrlBase}
      />

      <FlowOverviewSections
        d={d}
        repo={repo}
        flow={flow}
        afterStages={<FlowJournalSection d={d} />}
      />
    </div>
  );
}
