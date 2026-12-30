// The Monitor page's Running tab: the running flows and the orchestrators of the shown repos.
import { Link } from "@tanstack/react-router";
import { ErrorNotice } from "../components/ErrorNotice";
import { TicketTitle } from "../components/TicketTitle";
import { UnreadableFlow } from "../components/UnreadableFlow";
import { tickError } from "../embeddedErrors";
import { flowUrl } from "../links";
import { stateLabel } from "../orchestratorState";
import { useSnapshot } from "../queries";
import { runningFlows, unreadableFlows } from "../runningFlows";
import { formatAgoFrom, formatDuration } from "../time";
import { useAgeSecs } from "../useNow";

export function Running() {
  const snap = useSnapshot();
  const age = useAgeSecs(snap.dataUpdatedAt);
  const data = snap.data;
  if (!data) return <p className="text-slate-500">Loading.</p>;

  const flows = runningFlows(data);
  const unreadable = unreadableFlows(data);
  const shown = data.repos.filter(
    (repo) => data.view.repos[repo]?.shown !== false,
  );

  return (
    <div className="space-y-6">
      <section className="space-y-2">
        <h3 className="text-base font-semibold">Running flows</h3>
        {flows.length === 0 ? (
          <p className="text-slate-500">No flows are running.</p>
        ) : (
          <ul className="space-y-1 text-sm">
            {flows.map((row) => (
              <li
                key={`${row.repo}/${row.name}`}
                className="flex flex-wrap gap-3"
              >
                <TicketTitle
                  variant="flow"
                  repo={row.repo}
                  issue={row.issue}
                  title={row.title}
                  href={flowUrl(row.repo, row.name)}
                />
                <span>{row.stage}</span>
                <span>{formatDuration((row.in_state_secs ?? 0) + age)}</span>
                {row.stale === true && (
                  <span className="text-red-700">no live process</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {unreadable.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-base font-semibold">
            Flows that could not be read
          </h3>
          <p className="text-sm text-slate-500">
            Tower cannot tell whether these are running.
          </p>
          <ul className="space-y-1 text-sm">
            {unreadable.map((row) => (
              <UnreadableFlow key={`${row.repo}/${row.name}`} row={row} />
            ))}
          </ul>
        </section>
      )}

      <section className="space-y-2">
        <h3 className="text-base font-semibold">Orchestrators</h3>
        {shown.length === 0 ? (
          <p className="text-slate-500">No repos shown.</p>
        ) : (
          <ul className="space-y-2 text-sm">
            {shown.map((repo) => {
              const state = data.orchestrators?.[repo];
              const tick = tickError(repo, state);
              return (
                <li
                  key={repo}
                  className="flex flex-wrap items-baseline gap-3 rounded border border-slate-200 p-2"
                >
                  <span className="font-semibold">{repo}</span>
                  <span>{stateLabel(state)}</span>
                  <span>
                    Last tick:{" "}
                    {formatAgoFrom(state?.last_tick ?? null, Date.now())}
                  </span>
                  {tick && (
                    <ErrorNotice
                      variant="inline"
                      message={tick.message}
                      doing="Looking at the orchestrator"
                      place={{ kind: "repo", repo }}
                      dismiss={{ kind: "hide", id: tick.id }}
                    />
                  )}
                  <Link
                    to="/orchestrators"
                    hash={repo}
                    className="text-blue-700 underline"
                  >
                    Open orchestrator
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
