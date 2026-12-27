import { useState } from "react";
import type { PutAway as PutAwayInfo } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { CopyFlowCommand } from "./CopyFlowCommand";

/**
 * Put away a stopped flow (`flow3 abandon`, #1394). The button first asks to confirm; nothing is put away
 * on its own. A flow abandon cannot stop (a question, a merge gate, a dead driver) shows why and a command
 * to copy instead.
 */
export function PutAway(props: {
  repo: string;
  issue: number;
  info: PutAwayInfo | null | undefined;
  disabled?: boolean;
}) {
  const { repo, issue, info, disabled } = props;
  const cmd = useCommand(repo);
  const [confirming, setConfirming] = useState(false);
  if (!info) return null;
  if (!info.can)
    return (
      <div
        className="space-y-1 text-xs text-slate-600"
        data-testid="put-away-why"
      >
        <p>{info.why}</p>
        <div className="flex items-center gap-2">
          <code>{info.command}</code>
          <CopyFlowCommand
            command={info.command}
            label="Copy the command to close this flow"
          />
        </div>
      </div>
    );
  return (
    <div className="space-y-1">
      {confirming ? (
        <div className="flex items-center gap-2">
          <span className="text-sm text-slate-700">
            Put this flow away? Its record moves to the abandoned folder;
            nothing is deleted.
          </span>
          <button
            type="button"
            className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
            disabled={disabled || cmd.busy || cmd.sent}
            onClick={() => {
              setConfirming(false);
              cmd.send({ kind: "abandon", payload: { issue } });
            }}
          >
            Confirm put away
          </button>
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1"
            onClick={() => setConfirming(false)}
          >
            Cancel
          </button>
        </div>
      ) : (
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={disabled || cmd.busy || cmd.sent}
          onClick={() => setConfirming(true)}
        >
          Put away
        </button>
      )}
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}
