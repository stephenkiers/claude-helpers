import { type CommandPhase, PHASE_TEXT } from "../useCommand";

/** One line saying where a sent command is, or why it failed. */
export function CommandState(props: {
  phase: CommandPhase;
  error: string | null;
}) {
  const { phase, error } = props;
  if (phase === "failed" && error) {
    return (
      <p role="alert" className="text-sm text-red-700">
        {error}
      </p>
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
