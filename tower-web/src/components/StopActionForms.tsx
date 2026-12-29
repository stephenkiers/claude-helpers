import { useState } from "react";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";

const NOTE_MAX = 2000;
/** flow3 refuses a higher limit (scripts/flow3/stop_actions.py MAX_USD). */
const USD_MAX = 1000;
const BUTTON = "rounded border border-slate-400 px-3 py-1 disabled:opacity-50";

interface FormProps {
  repo: string;
  issue: number;
  label: string;
  disabled?: boolean;
  /** Shown open from the start, with no Cancel: the form is the confirm step of a proposed action. */
  open?: boolean;
}

/** Run the fast check again in the worktree: no model call, and the flow is not resumed. */
export function RecheckButton(props: FormProps) {
  const { repo, issue, label, disabled } = props;
  const cmd = useCommand(repo);
  return (
    <div className="space-y-1">
      <button
        type="button"
        className={BUTTON}
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "recheck", payload: { issue } })}
      >
        {label}
      </button>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Checking a stopped ticket again"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}

/** Save a direction for every later step, then resume. `note` is only a starting text the person can change. */
export function ResumeWithNote(props: FormProps & { note?: string }) {
  const { repo, issue, label, disabled, note } = props;
  const cmd = useCommand(repo);
  const [open, setOpen] = useState(props.open ?? false);
  const [text, setText] = useState(note ?? "");
  if (!open)
    return (
      <button
        type="button"
        className={BUTTON}
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => setOpen(true)}
      >
        {label}
      </button>
    );
  const trimmed = text.trim();
  return (
    <div className="w-full space-y-1">
      <label className="block text-xs text-slate-600">
        A direction for every later step
        <textarea
          className="mt-1 block w-full rounded border border-slate-300 p-1 text-sm"
          rows={2}
          maxLength={NOTE_MAX}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </label>
      <div className="flex items-center gap-2">
        <button
          type="button"
          className={BUTTON}
          disabled={disabled || cmd.busy || cmd.sent || !trimmed}
          onClick={() =>
            cmd.send({ kind: "resume_note", payload: { issue, text: trimmed } })
          }
        >
          Save note and resume
        </button>
        {props.open ? null : (
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1"
            disabled={cmd.busy || cmd.sent}
            onClick={() => setOpen(false)}
          >
            Cancel
          </button>
        )}
      </div>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Resuming a stopped ticket with a note"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}

/** Raise this ticket's spending limit. Nothing is sent until the person confirms the amount on the button. */
export function RaiseLimit(props: FormProps & { usd?: number }) {
  const { repo, issue, label, disabled, usd } = props;
  const cmd = useCommand(repo);
  const [open, setOpen] = useState(props.open ?? false);
  const [text, setText] = useState(usd === undefined ? "" : String(usd));
  if (!open)
    return (
      <button
        type="button"
        className={BUTTON}
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => setOpen(true)}
      >
        {label}
      </button>
    );
  const amount = Number(text);
  const valid =
    text.trim() !== "" &&
    Number.isFinite(amount) &&
    amount > 0 &&
    amount <= USD_MAX;
  return (
    <div className="space-y-1">
      <label className="flex items-center gap-2 text-sm">
        New limit for #{issue} (USD)
        <input
          type="number"
          min="0"
          max={USD_MAX}
          step="any"
          className="w-24 rounded border border-slate-300 px-1"
          value={text}
          disabled={disabled || cmd.busy || cmd.sent}
          onChange={(e) => setText(e.target.value)}
        />
      </label>
      <div className="flex items-center gap-2">
        <button
          type="button"
          className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
          disabled={disabled || cmd.busy || cmd.sent || !valid}
          onClick={() =>
            cmd.send({
              kind: "raise_budget",
              payload: { issue, usd: amount, confirmed: true },
            })
          }
        >
          {valid ? `Confirm limit of $${amount.toFixed(2)}` : "Confirm limit"}
        </button>
        {props.open ? null : (
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1"
            disabled={cmd.busy || cmd.sent}
            onClick={() => setOpen(false)}
          >
            Cancel
          </button>
        )}
      </div>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Raising a ticket's spending limit"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
      {cmd.phase === "ok" ? (
        <p className="text-sm text-slate-700">
          The limit is raised. Resume the ticket when you are ready.
        </p>
      ) : null}
    </div>
  );
}
