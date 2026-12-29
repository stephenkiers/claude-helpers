import type { NeedsEntry } from "../types";
import { CardNote } from "./CardNote";
import { SaveFollowups } from "./FollowupChoices";
import { StopActions } from "./StopDetail";
import { WaysForward } from "./WaysForward";

/** Everything that can move a stopped ticket on: its actions, and the typed answer (#1398). */
export function StopWays(props: { entry: NeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  return (
    // Keyed by the stop: a new one starts with its own note, amount and proposal, not the last one's.
    <div key={`${entry.flow}-${entry.since}`} className="space-y-3">
      <SaveFollowups
        repo={entry.repo}
        issue={entry.issue}
        flow={entry.flow ?? ""}
        rows={entry.followups}
        disabled={disabled}
      />
      <WaysForward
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
