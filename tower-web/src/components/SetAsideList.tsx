import type { NeedsEntry, Snapshot } from "../types";
import { CardNote } from "./CardNote";
import { PutAway } from "./PutAway";
import { StopWays } from "./StopWays";

/**
 * Entries that are parked but do not wait on you: finished work (issue closed, pull request already
 * merged; #1394) and stops waiting on another ticket (#1397). Shown collapsed under the Needs you list
 * and never counted in it.
 */
export function SetAsideList(props: {
  snapshot: Snapshot;
  entries: NeedsEntry[] | undefined;
  title: string;
  testId: string;
  /** Whether each entry offers Put away. */
  putAway?: boolean;
}) {
  const { snapshot, title, testId, putAway } = props;
  const entries = (props.entries ?? []).filter(
    (e) => snapshot.view.repos[e.repo]?.shown !== false,
  );
  if (entries.length === 0) return null;
  return (
    <details
      className="rounded border border-slate-200 p-2"
      data-testid={testId}
    >
      <summary className="cursor-pointer text-sm text-slate-600">
        {title} ({entries.length})
      </summary>
      <ul className="mt-2 space-y-3">
        {entries.map((e) => (
          <li
            key={`${e.repo}#${e.issue}`}
            className="space-y-1"
            data-testid={`${testId}-${e.repo}-${e.issue}`}
          >
            <p className="text-sm">
              <span className="text-slate-500">
                {e.repo} #{e.issue}
              </span>{" "}
              {e.title}
            </p>
            {e.group_why ? (
              <p className="text-xs text-slate-600">{e.group_why}</p>
            ) : null}
            {e.group === "waiting" && e.kind === "problem" ? (
              <StopWays entry={e} />
            ) : (
              <>
                {putAway ? (
                  <PutAway
                    repo={e.repo}
                    issue={e.issue}
                    info={e.put_away}
                    flow={e.flow ?? ""}
                    followups={e.followups}
                    waitedOnBy={e.waited_on_by}
                  />
                ) : null}
                <CardNote entry={{ ...e, group: "finished" }} />
              </>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}
