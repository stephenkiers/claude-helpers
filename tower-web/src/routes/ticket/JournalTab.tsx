import { FlowJournalSection } from "../../components/FlowSections";
import { Timeline } from "../../components/Timeline";
import { useFlow } from "../../queries";

function RunJournal({ repo, flow }: { repo: string; flow: string }) {
  const q = useFlow(repo, flow);
  if (q.isError)
    return (
      <p role="alert" className="text-red-700">
        Flow detail unavailable: {q.error.message}
      </p>
    );
  if (!q.data) return <p className="text-slate-500">Loading flow...</p>;
  return <FlowJournalSection d={q.data} />;
}

/** The selected run's timeline and journal. */
export function JournalTab({ repo, flow }: { repo: string; flow?: string }) {
  if (!flow)
    return (
      <p className="text-sm">This ticket has no run yet, so no journal.</p>
    );
  return (
    <div className="space-y-3">
      <Timeline repo={repo} flow={flow} />
      <RunJournal repo={repo} flow={flow} />
    </div>
  );
}
