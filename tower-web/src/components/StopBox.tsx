import { flowUrl } from "../links";
import type { FlowNeedsEntry } from "../types";
import { StopActions, StopSummary } from "./StopDetail";

export function StopBox(props: { entry: FlowNeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  return (
    <div className="space-y-2">
      <StopSummary
        stage={entry.stage}
        cls={entry.cls}
        reason={entry.reason}
        evidence={entry.evidence}
        repo={entry.repo}
        flow={entry.flow}
        worktree={entry.worktree ?? null}
        blocked={entry.blocked ?? null}
        lastRefusal={entry.last_refusal ?? null}
      />
      {entry.flow ? (
        <a
          className="text-sm text-blue-700 underline"
          href={flowUrl(entry.repo, entry.flow)}
        >
          Open flow
        </a>
      ) : null}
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
    </div>
  );
}
