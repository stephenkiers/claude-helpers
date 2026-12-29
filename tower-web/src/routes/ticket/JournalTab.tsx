import { ErrorNotice } from "../../components/ErrorNotice";
import { FlowJournalSection } from "../../components/FlowSections";
import { Timeline } from "../../components/Timeline";
import { queryErrorId } from "../../dismissStore";
import { qk, useFlow } from "../../queries";

function RunJournal({
  repo,
  issue,
  flow,
}: {
  repo: string;
  issue: number;
  flow: string;
}) {
  const q = useFlow(repo, flow);
  if (q.isError)
    return (
      <ErrorNotice
        message={`Flow detail unavailable: ${q.error.message}`}
        doing="Loading the ticket's journal"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "hide", id: queryErrorId(qk.flow(repo, flow)) }}
      />
    );
  if (!q.data) return <p className="text-slate-500">Loading flow...</p>;
  return <FlowJournalSection d={q.data} />;
}

/** The selected run's timeline and journal. */
export function JournalTab({
  repo,
  issue,
  flow,
}: {
  repo: string;
  issue: number;
  flow?: string;
}) {
  if (!flow)
    return (
      <p className="text-sm">This ticket has no run yet, so no journal.</p>
    );
  return (
    <div className="space-y-3">
      <Timeline repo={repo} issue={issue} flow={flow} />
      <RunJournal repo={repo} issue={issue} flow={flow} />
    </div>
  );
}
