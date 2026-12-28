import { type ReactNode, useState } from "react";
import { sanitizeId } from "../focus";
import { useReceipt } from "../queries";
import type { NeedsEntry, NoteProposal, StopAction } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { dependentsText } from "./FollowupChoices";
import { PutAwayDropsList, putAwayPayload } from "./PutAway";
import { RaiseLimit, ResumeWithNote } from "./StopActionForms";
import { claudePrompt, resumeBlocker } from "./WaysForward";

const NOTE_MAX = 2000;
const BUTTON = "rounded border border-slate-400 px-3 py-1 disabled:opacity-50";

/** What happens with the words, said before they are sent. */
type Mode = "stop" | "merge_gate" | "finished";
const HINT: Record<Mode, string> = {
  stop: "Your words are read into one of the actions above, for you to confirm. Nothing runs before that.",
  merge_gate:
    "This never merges or sends the ticket back. Your words are saved, and any step that runs later gets them. " +
    "To decide, use the buttons above.",
  finished:
    "This work is finished, so no step will act on your words. They are only kept with the ticket's record.",
};
const SAVED: Record<Mode, string> = {
  stop: "Your words are saved. The next step gets them when the ticket resumes.",
  merge_gate:
    "Your words are saved. Nothing was merged or sent back; any step that runs later gets them.",
  finished:
    "Your words are kept with the ticket's record. Nothing else happens.",
};

function ConfirmButton(props: {
  entry: NeedsEntry;
  kind: "resume" | "recheck" | "abandon";
  label: string;
  disabled?: boolean;
}) {
  const { entry, kind, label, disabled } = props;
  const cmd = useCommand(entry.repo);
  // Putting a flow away here follows the Put away button's rules (#1290).
  const putAway = kind === "abandon";
  const drops = putAway ? entry.put_away?.drops : undefined;
  const warning = putAway
    ? dependentsText(entry.issue, entry.waited_on_by)
    : "";
  const unsigned = putAway && (entry.followups ?? []).length > 0;
  // Open steps on a flow that is not stopped are dropped only by the Put away button on this card.
  const stepsOpen =
    drops !== undefined &&
    drops !== null &&
    drops.status !== "stopped" &&
    ((drops.steps ?? []).length > 0 ||
      drops.panel_waiting === true ||
      (drops.unknown ?? []).includes("steps"));
  return (
    <div className="space-y-1">
      {warning ? <p className="text-amber-800">{warning}</p> : null}
      {unsigned ? (
        <p>Save what happens to the issues on this card first.</p>
      ) : null}
      {putAway ? <PutAwayDropsList drops={drops} /> : null}
      {putAway && stepsOpen ? (
        <p className="text-sm text-slate-700">
          Use the Put away button on this card, which also drops its open steps.
        </p>
      ) : (
        <button
          type="button"
          className={BUTTON}
          disabled={disabled || unsigned || cmd.busy || cmd.sent}
          onClick={() =>
            cmd.send({
              kind,
              payload: putAway
                ? putAwayPayload(entry.issue, drops, false)
                : { issue: entry.issue },
            })
          }
        >
          Yes: {label}
        </button>
      )}
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}

/** The confirm step of a proposed action. A kind this page does not know gets no button. */
function confirmFor(
  action: StopAction,
  entry: NeedsEntry,
  disabled: boolean | undefined,
): ReactNode {
  const { repo, issue } = entry;
  const form = { repo, issue, label: action.label, open: true, disabled };
  const blocker =
    action.kind === "resume" || action.kind === "resume_note"
      ? resumeBlocker(entry)
      : null;
  if (blocker) return <p className="text-sm text-slate-600">{blocker}</p>;
  switch (action.kind) {
    case "resume":
    case "recheck":
    case "abandon":
      return (
        <ConfirmButton
          entry={entry}
          kind={action.kind}
          label={action.label}
          disabled={disabled}
        />
      );
    case "resume_note":
      return <ResumeWithNote {...form} note={action.note} />;
    case "raise_budget":
      return <RaiseLimit {...form} usd={action.usd} />;
    case "claude_prompt":
      return (
        <CopyFlowCommand
          command={claudePrompt(entry)}
          label="Copy the proposed Claude prompt"
          text={action.label}
          className={BUTTON}
        />
      );
    default:
      return (
        <p className="text-sm text-slate-600">Tower has no button for this.</p>
      );
  }
}

function Proposal(props: {
  entry: NeedsEntry;
  proposal: NoteProposal;
  text: string;
  onAgain: () => void;
  disabled?: boolean;
}) {
  const { entry, proposal, text, onAgain, disabled } = props;
  const save = useCommand(entry.repo);
  const { action } = proposal;
  const again = (
    <button type="button" className="text-sm underline" onClick={onAgain}>
      Type something else
    </button>
  );
  if (!action)
    return (
      <div className="space-y-1 text-sm" data-testid="note-saved">
        <p>
          {proposal.why} {proposal.saved ? SAVED.stop : ""}
        </p>
        {again}
      </div>
    );
  return (
    <div
      className="space-y-2 rounded border border-blue-300 bg-blue-50 p-2 text-sm"
      data-testid="note-proposal"
    >
      {proposal.heard ? <p>Understood as: {proposal.heard}</p> : null}
      <p>
        Proposed: <strong>{action.label}</strong>. {action.effect} Nothing has
        been run.
      </p>
      {action.kind === "resume_note" ? null : (
        <p className="text-slate-700">
          Confirming runs only this action. Your words are not passed to the
          ticket; to keep them, use "just save my words".
        </p>
      )}
      {confirmFor(action, entry, disabled)}
      <div className="flex items-center gap-3">
        <button
          type="button"
          className="text-sm underline disabled:opacity-50"
          disabled={disabled || save.busy || save.sent}
          onClick={() =>
            save.send({
              kind: "say_note",
              payload: { issue: entry.issue, text },
            })
          }
        >
          No, just save my words
        </button>
        {again}
      </div>
      {save.phase === "ok" ? (
        <p role="status">{SAVED.stop}</p>
      ) : (
        <CommandState phase={save.phase} error={save.error} />
      )}
    </div>
  );
}

/**
 * The typed answer on a card that is not a question (#1398). On a stop, flow3 reads the words into one of the
 * card's own actions and the person confirms it; words that fit none are saved for the next step. On a merge gate
 * or a finished card the words are only saved, and the card says so. Typed text alone never runs an action.
 */
export function CardNote(props: { entry: NeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  const mode: Mode =
    entry.group === "finished"
      ? "finished"
      : entry.kind === "merge_gate"
        ? "merge_gate"
        : "stop";
  const cmd = useCommand(entry.repo);
  const [text, setText] = useState("");
  const [sentText, setSentText] = useState("");
  // True once the model's suggestion went into the box: flow3 then saves nothing without a confirmed action (#1420).
  const [suggested, setSuggested] = useState(false);
  const receiptId = cmd.id === null ? null : (cmd.record?.receipt_id ?? cmd.id);
  const receipt = useReceipt(entry.repo, receiptId, {
    enabled: mode === "stop" && cmd.phase === "ok",
    pollUntilData: true,
  });
  const proposal =
    mode === "stop" && cmd.phase === "ok" ? receipt.data?.proposal : undefined;
  const fieldId = `card-note-${sanitizeId(entry.repo)}-${entry.issue}`;
  const hintId = `${fieldId}-hint`;
  const trimmed = text.trim();
  const suggestion = mode === "stop" ? entry.card?.suggestion : undefined;
  const withSuggestion = trimmed ? `${trimmed}\n\n${suggestion}` : suggestion;
  const again = () => {
    cmd.reset();
    setText("");
    setSuggested(false);
  };

  if (proposal)
    return (
      <Proposal
        entry={entry}
        proposal={proposal}
        text={sentText}
        onAgain={again}
        disabled={disabled}
      />
    );
  if (mode !== "stop" && cmd.phase === "ok")
    return (
      <div className="space-y-1 text-sm" data-testid="note-saved">
        <p>{SAVED[mode]}</p>
        <button type="button" className="underline" onClick={again}>
          Type something else
        </button>
      </div>
    );
  return (
    <div className="space-y-1" data-testid="card-note">
      <label htmlFor={fieldId} className="block text-sm font-medium">
        {mode === "stop" ? "Or say what to do" : "Leave a note"}
      </label>
      <textarea
        id={fieldId}
        className="w-full rounded border border-slate-300 p-2 text-sm"
        rows={2}
        maxLength={NOTE_MAX}
        value={text}
        disabled={disabled || cmd.busy}
        aria-describedby={hintId}
        onChange={(e) => {
          setText(e.target.value);
          if (!e.target.value.trim()) setSuggested(false);
        }}
      />
      {suggestion && withSuggestion ? (
        <p className="text-xs text-slate-600">
          The model suggested a direction.{" "}
          <button
            type="button"
            className="underline disabled:opacity-50"
            disabled={disabled || cmd.busy || withSuggestion.length > NOTE_MAX}
            onClick={() => {
              setText(withSuggestion);
              setSuggested(true);
            }}
          >
            Use as a starting text
          </button>
        </p>
      ) : null}
      <p id={hintId} className="text-xs text-slate-600">
        {HINT[mode]}
      </p>
      <button
        type="button"
        className={BUTTON}
        disabled={disabled || cmd.busy || !trimmed}
        onClick={() => {
          setSentText(trimmed);
          const payload = { issue: entry.issue, text: trimmed };
          if (mode !== "stop") cmd.send({ kind: "say_note", payload });
          else
            cmd.send({
              kind: "read_note",
              payload: suggested
                ? { ...payload, from_suggestion: true }
                : payload,
            });
        }}
      >
        {mode === "stop" ? "Suggest an action" : "Save my words"}
      </button>
      {cmd.phase === "ok" ? (
        <p role="status" className="text-sm text-slate-600">
          Loading what was understood...
        </p>
      ) : (
        <CommandState phase={cmd.phase} error={cmd.error} />
      )}
    </div>
  );
}
