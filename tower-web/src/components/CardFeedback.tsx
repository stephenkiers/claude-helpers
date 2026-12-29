import { useState } from "react";
import { postCardFeedback } from "../api";
import type { FeedbackKind, NeedsEntry, NeedsStatus } from "../types";
import { ErrorNotice } from "./ErrorNotice";

/** The card's real type, so a note is filed under what the card is (never a catch-all "stop"). */
const FEEDBACK_KIND: Record<NeedsStatus, FeedbackKind> = {
  waiting_human: "question",
  merge_gate: "merge_gate",
  stopped: "stop",
  launch_failed: "launch_failed",
  ready_to_close: "ready_to_close",
  human_steps: "human_steps",
};

/**
 * "This card isn't helping" (#1395): one line of free text, kept with a snapshot of the card in a local
 * file under the Tower home. Never sent anywhere; `python3 -m scripts.tower feedback` lists the notes.
 */
export function CardFeedback(props: { entry: NeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [phase, setPhase] = useState<"idle" | "sending" | "saved" | "failed">(
    "idle",
  );
  const [error, setError] = useState<string | null>(null);

  if (phase === "saved")
    return (
      <p className="text-xs text-slate-500" data-testid="card-feedback-saved">
        Thanks: noted on this machine.
      </p>
    );
  if (!open)
    return (
      <button
        type="button"
        className="text-xs text-slate-500 underline"
        disabled={disabled}
        onClick={() => setOpen(true)}
      >
        This card isn't helping
      </button>
    );
  const send = async () => {
    setPhase("sending");
    setError(null);
    try {
      await postCardFeedback(
        entry.repo,
        entry.issue,
        FEEDBACK_KIND[entry.status],
        text.trim(),
        entry,
      );
      setPhase("saved");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setPhase("failed");
    }
  };
  return (
    <form
      className="flex flex-wrap items-center gap-2 text-xs"
      onSubmit={(e) => {
        e.preventDefault();
        if (text.trim()) void send();
      }}
    >
      <label className="flex items-center gap-1">
        What would have helped?
        <input
          type="text"
          className="rounded border border-slate-300 px-1"
          maxLength={500}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </label>
      <button
        type="submit"
        className="rounded border border-slate-400 px-2"
        disabled={disabled || phase === "sending" || !text.trim()}
      >
        Save note
      </button>
      <button
        type="button"
        className="text-slate-500 underline"
        onClick={() => {
          setOpen(false);
          setText("");
          setPhase("idle");
        }}
      >
        Cancel
      </button>
      <span className="text-slate-500">Kept on this machine only.</span>
      {phase === "failed" && error ? (
        <ErrorNotice
          variant="inline"
          message={error}
          doing="Saving a note about a card"
          place={{ kind: "ticket", repo: entry.repo, issue: entry.issue }}
          dismiss={{
            kind: "reset",
            run: () => {
              setError(null);
              setPhase("idle");
            },
          }}
        />
      ) : null}
    </form>
  );
}

/** The out-of-date line on a stop whose branch moved since it stopped (#1395), or nothing. */
export function StaleNote(props: {
  stale?: boolean;
  commitsSince?: number | null;
}) {
  const { stale, commitsSince } = props;
  if (!stale) return null;
  const count =
    typeof commitsSince === "number" && commitsSince > 0
      ? `${commitsSince} new commit${commitsSince === 1 ? "" : "s"}`
      : "new commits";
  return (
    <p
      className="rounded bg-amber-50 px-2 py-1 text-sm text-amber-900"
      data-testid="stop-stale"
    >
      The code has changed since this stopped: {count}. What is shown below may
      describe an earlier state.
    </p>
  );
}
