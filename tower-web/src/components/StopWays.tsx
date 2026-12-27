import type { NeedsEntry } from "../types";
import { CardNote } from "./CardNote";
import { StopActions } from "./StopDetail";
import { WaysForward } from "./WaysForward";

/** Everything that can move a stopped ticket on: its actions, and the typed answer (#1398). */
export function StopWays(props: { entry: NeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  return (
    <div className="space-y-3">
      <WaysForward
        // A new stop starts with its own note and amount, not with what was typed for the last one.
        key={`${entry.flow}-${entry.since}`}
        entry={entry}
        disabled={disabled}
        resume={
          <StopActions
            repo={entry.repo}
            issue={entry.issue}
            stage={entry.stage}
            blocked={entry.blocked ?? null}
            dirty={entry.dirty}
            dirtyProtected={entry.dirty_protected}
            gitInProgress={entry.git_in_progress}
            disabled={disabled}
          />
        }
      />
      <CardNote entry={entry} disabled={disabled} />
    </div>
  );
}
