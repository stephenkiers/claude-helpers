import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";

/** Far past any real stop's evidence; a bound for a runaway string, not a display limit. */
export const EVIDENCE_MAX_CHARS = 100_000;

/** The evidence of a stop as text: a string as is, anything else as indented JSON; cut, with a note, only past EVIDENCE_MAX_CHARS. */
export function evidenceText(evidence: unknown): string {
  const text =
    typeof evidence === "string" ? evidence : JSON.stringify(evidence, null, 2);
  return text.length > EVIDENCE_MAX_CHARS
    ? `${text.slice(0, EVIDENCE_MAX_CHARS)}\n[truncated: ${text.length - EVIDENCE_MAX_CHARS} more characters]`
    : text;
}

/** Where a stop's flow is shown in full. */
export function flowHref(repo: string, flow: string): string {
  return `/flow/${encodeURIComponent(repo)}/${encodeURIComponent(flow)}`;
}

/** What a stop is: its stage, class, the whole reason and the evidence. Extend here, not per caller. */
export function StopSummary(props: {
  stage: string;
  cls?: string | null;
  reason?: string | null;
  evidence?: unknown;
}) {
  const { stage, cls, reason, evidence } = props;
  return (
    <div className="space-y-2" data-testid="stop-summary">
      <p className="text-sm text-amber-800">
        Stopped at {stage.replace("_", " ")}
        {cls ? ` (${cls})` : ""}: {reason ?? "stopped"}
      </p>
      {evidence ? (
        <details className="text-xs text-slate-600">
          <summary>Evidence</summary>
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap">
            {evidenceText(evidence)}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

/** The Resume command for one stopped ticket; offered again only after a failure. */
export function ResumeButton(props: {
  repo: string;
  issue: number;
  disabled?: boolean;
}) {
  const { repo, issue, disabled } = props;
  const cmd = useCommand(repo);
  return (
    <div className="space-y-1">
      <button
        type="button"
        className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "resume", payload: { issue } })}
      >
        Resume
      </button>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}
