import { useState } from "react";
import type { Followup, PutAway as PutAwayInfo } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { dependentsText, SaveFollowups } from "./FollowupChoices";

/**
 * Put away a stopped flow (`flow3 abandon`, #1394). The button first asks to confirm; nothing is put away
 * on its own. A flow abandon cannot stop (a question, a merge gate, a dead driver) shows why and a command
 * to copy instead. Before the confirming click it names the tickets that wait on this one, and it stays off
 * while issues still need a yes or a no; those are saved here first (#1290).
 */
export function PutAway(props: {
  repo: string;
  issue: number;
  info: PutAwayInfo | null | undefined;
  flow: string;
  followups: Followup[] | null | undefined;
  waitedOnBy: number[] | null | undefined;
  disabled?: boolean;
  /** The card already shows the sign-off list, so it is not repeated here. */
  listShown?: boolean;
}) {
  const { repo, issue, info, flow, followups, disabled } = props;
  const warning = dependentsText(issue, props.waitedOnBy);
  const unsigned = (followups ?? []).length;
  const list = props.listShown ? null : (
    <SaveFollowups
      repo={repo}
      issue={issue}
      flow={flow}
      rows={followups}
      disabled={disabled}
    />
  );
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
        {unsigned > 0 ? (
          <p className="text-sm text-amber-800">
            {unsigned === 1
              ? "1 issue still needs your choice."
              : `${unsigned} issues still need your choice.`}{" "}
            Save the choices before you close this flow.
          </p>
        ) : null}
        {list}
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
      {confirming && warning ? (
        <p className="text-sm text-amber-800">{warning}</p>
      ) : null}
      {confirming ? list : null}
      {confirming && unsigned > 0 ? (
        <p className="text-sm text-slate-600">
          Save what happens to the issues above first.
        </p>
      ) : null}
      {confirming ? (
        <div className="flex items-center gap-2">
          <span className="text-sm text-slate-700">
            Put this flow away? Its record moves to the abandoned folder;
            nothing is deleted.
          </span>
          <button
            type="button"
            className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
            disabled={disabled || unsigned > 0 || cmd.busy || cmd.sent}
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
