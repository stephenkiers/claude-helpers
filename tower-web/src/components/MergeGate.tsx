import { useEffect, useRef, useState } from "react";
import { embeddedSource, SNAP } from "../embeddedErrors";
import { sanitizeId } from "../focus";
import { qk } from "../queries";
import type { FlowNeedsEntry, MergeAction } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import {
  dependentsText,
  FollowupChoices,
  missingText,
  useFollowupChoices,
} from "./FollowupChoices";
import { HumanSteps } from "./HumanSteps";
import { useMergeRecap } from "./MergeRecapPanel";

const MOVED_TEXT = "The branch changed since you looked. Review it again.";

export function MergeGate(props: {
  entry: FlowNeedsEntry;
  expanded: boolean;
  disabled?: boolean;
}) {
  const { entry, disabled } = props;
  const recap = useMergeRecap(entry, props.expanded).data;
  // A known conflict takes Merge away; an unknown one does not.
  const conflicted = (recap?.facts?.conflicts?.length ?? 0) > 0;
  // The issues that need a yes or a no before the merge (#1290).
  const followups = entry.followups ?? recap?.followups ?? [];
  const signoff = useFollowupChoices(`${entry.repo}/${entry.flow}`, followups);
  const stopWarning = dependentsText(
    entry.issue,
    entry.waited_on_by === undefined ? recap?.waited_on_by : entry.waited_on_by,
  );
  const [notes, setNotes] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [confirmingStop, setConfirmingStop] = useState(false);
  // The head and flow the human saw when they opened the confirm step.
  const [pinned, setPinned] = useState<{
    head: string | null;
    flow: string;
  } | null>(null);
  const [moved, setMoved] = useState(false);
  // The head and flow the last submitted decision was sent for.
  const sentFor = useRef<{ head: string | null; flow: string } | null>(null);
  const cmd = useCommand(entry.repo);
  const fieldId = `notes-${sanitizeId(entry.repo)}-${entry.issue}`;
  const hintId = `notes-hint-${sanitizeId(entry.repo)}-${entry.issue}`;
  const head =
    typeof entry.head === "string" && entry.head !== "" ? entry.head : null;
  // Once a decision is accepted it is not offered again; a failure offers it again.
  const locked = disabled || cmd.busy || cmd.sent;
  const resetCmd = cmd.reset;
  // Open human steps block Merge (every open step, from the view); a step that appears cancels a confirm.
  const steps = entry.steps ?? null;
  const openSteps = steps?.open ?? 0;

  useEffect(() => {
    if (confirming && openSteps > 0) {
      setConfirming(false);
      setPinned(null);
    }
  }, [confirming, openSteps]);

  // If the branch or flow changes while the confirm step is open, leave it without posting.
  useEffect(() => {
    if (!confirming || pinned === null) return;
    if (head !== pinned.head || entry.flow !== pinned.flow) {
      setConfirming(false);
      setPinned(null);
      setMoved(true);
    }
  }, [confirming, pinned, head, entry.flow]);

  // A stop confirmed against one head or flow does not carry to the next.
  useEffect(() => {
    setConfirmingStop(false);
  }, [head, entry.flow]);

  // Once the last decision has settled, a new merge gate (new head or flow) unlocks the card again.
  useEffect(() => {
    const sent = sentFor.current;
    if (sent === null) return;
    const settled =
      cmd.phase === "ok" || cmd.phase === "dry_run" || cmd.phase === "failed";
    if (!settled) return;
    if (head === sent.head && entry.flow === sent.flow) return;
    sentFor.current = null;
    setMoved(false);
    resetCmd();
  }, [head, entry.flow, cmd.phase, resetCmd]);

  const act = (action: MergeAction) => {
    setConfirming(false);
    setConfirmingStop(false);
    const pinnedHead = action === "merge" ? (pinned?.head ?? null) : null;
    setPinned(null);
    const trimmed = notes.trim();
    sentFor.current = { head, flow: entry.flow };
    cmd.send({
      kind: "merge",
      payload: {
        issue: entry.issue,
        action,
        flow: entry.flow,
        ...(trimmed ? { notes: trimmed } : {}),
        ...(pinnedHead ? { head: pinnedHead } : {}),
        ...(action === "merge" && followups.length > 0
          ? { followups: signoff.choices }
          : {}),
      },
    });
  };
  return (
    <div className="space-y-2">
      {steps && steps.total > 0 && props.expanded && !disabled && (
        <HumanSteps repo={entry.repo} issue={entry.issue} view={steps} />
      )}
      {openSteps > 0 && (
        <p className="text-sm font-medium text-amber-800">
          {`Merge is off: ${openSteps} ${openSteps === 1 ? "step" : "steps"} left for you`}
        </p>
      )}
      <label htmlFor={fieldId} className="block text-sm font-medium">
        Notes
      </label>
      <textarea
        id={fieldId}
        className="w-full rounded border border-slate-300 p-2"
        rows={2}
        value={notes}
        disabled={locked}
        aria-describedby={hintId}
        onChange={(ev) => setNotes(ev.target.value)}
      />
      <p id={hintId} className="text-xs text-slate-500">
        Send back needs notes saying what to change.
      </p>
      {conflicted ? (
        <p className="text-sm text-red-700">
          Merge is off: this branch conflicts with {recap?.base}. Update from{" "}
          {recap?.base} settles the conflicts, asks you a question card if the
          two sides disagree, and comes back here. It does not merge the pull
          request.
        </p>
      ) : head !== null ? (
        <p className="text-sm">Merges {head.slice(0, 7)}</p>
      ) : (
        <p className="text-sm text-amber-700">Not checked: no recorded head</p>
      )}
      {moved && (
        <p role="status" className="text-sm text-amber-700">
          {MOVED_TEXT}
        </p>
      )}
      <FollowupChoices
        rows={followups}
        of={{
          repo: entry.repo,
          issue: entry.issue,
          flow: entry.flow ?? "",
          source: entry.followups
            ? SNAP
            : embeddedSource(qk.mergeRecap(entry.repo, entry.flow ?? "")),
        }}
        state={signoff}
        disabled={locked}
      />
      {followups.length > 0 ? (
        <p className="text-xs text-slate-500">
          These choices are applied only when you merge.
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {conflicted ? (
          <button
            type="button"
            className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
            disabled={locked}
            onClick={() => act("update")}
          >
            Update from {recap?.base}
          </button>
        ) : confirming ? (
          <>
            <button
              type="button"
              className="rounded bg-green-700 px-3 py-1 text-white disabled:opacity-50"
              disabled={locked || signoff.missing > 0}
              onClick={() => act("merge")}
            >
              Confirm merge
            </button>
            {signoff.missing > 0 && (
              <span className="text-sm text-slate-600">
                {missingText(signoff.missing)}
              </span>
            )}
            <button
              type="button"
              className="rounded border border-slate-400 px-3 py-1"
              onClick={() => setConfirming(false)}
            >
              Cancel
            </button>
          </>
        ) : (
          <button
            type="button"
            className="rounded bg-green-600 px-3 py-1 text-white disabled:opacity-50"
            disabled={locked || openSteps > 0}
            onClick={() => {
              setMoved(false);
              setPinned({ head, flow: entry.flow });
              setConfirming(true);
            }}
          >
            Merge
          </button>
        )}
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={locked || notes.trim() === ""}
          onClick={() => act("send_back")}
        >
          Send back
        </button>
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={locked}
          title="One more fix round on Sonnet over every open fix item, then ship. Not reviewed again."
          onClick={() => act("finish_sonnet")}
        >
          Finish with Sonnet
        </button>
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={locked}
          title="Finish the open fix items yourself in the ticket's worktree."
          onClick={() => act("finish_hand")}
        >
          Finish by hand
        </button>
        {!confirmingStop && (
          <button
            type="button"
            className="rounded border border-red-500 px-3 py-1 text-red-700 disabled:opacity-50"
            disabled={locked}
            onClick={() =>
              stopWarning ? setConfirmingStop(true) : act("stop")
            }
          >
            Stop
          </button>
        )}
      </div>
      {confirmingStop && (
        <div className="space-y-1">
          <p role="status" className="text-sm text-amber-800">
            {stopWarning}
          </p>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className="rounded border border-red-500 px-3 py-1 text-red-700 disabled:opacity-50"
              disabled={locked}
              onClick={() => act("stop")}
            >
              Confirm stop
            </button>
            <button
              type="button"
              className="rounded border border-slate-400 px-3 py-1"
              onClick={() => setConfirmingStop(false)}
            >
              Keep it open
            </button>
          </div>
        </div>
      )}
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Answering the merge question"
        place={{ kind: "ticket", repo: entry.repo, issue: entry.issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
      {cmd.phase === "failed" && repeatsMoved(cmd.error) && (
        <p className="text-sm text-amber-700">
          If this repeats, deciding again will not help: use Send back with
          notes to re-ship.
        </p>
      )}
    </div>
  );
}

function repeatsMoved(error: string | null | undefined): boolean {
  return !!error && error.includes("branch moved");
}
