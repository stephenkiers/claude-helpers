import type { ErrorPlace } from "../claudePrompts";
import { type CommandPhase, PHASE_TEXT } from "../useCommand";
import { type Dismiss, ErrorNotice } from "./ErrorNotice";

/** One line saying where a sent command is, or why it failed. */
export function CommandState(props: {
  phase: CommandPhase;
  error: string | null;
  /** The next three describe the failure: see ErrorNotice. */
  doing: string;
  place: ErrorPlace;
  dismiss: Dismiss;
  blocked?: string;
  variant?: "block" | "inline";
}) {
  const { phase, error } = props;
  if (phase === "failed" && error) {
    return (
      <ErrorNotice
        message={error}
        doing={props.doing}
        place={props.place}
        dismiss={props.dismiss}
        blocked={props.blocked}
        variant={props.variant}
      />
    );
  }
  const text = PHASE_TEXT[phase];
  if (!text) return null;
  return (
    <p role="status" className="text-sm text-slate-600">
      {text}
    </p>
  );
}
