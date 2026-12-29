import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { useRepoControls } from "../mutations";
import type { OrchestratorState } from "../types";
import { OrchestratorControl } from "./OrchestratorControl";

/** Run from the claude-helpers checkout; repos Tower has seen before are picked up automatically. */
export const START_COMMAND = "python3 -m scripts.tower up --live";

function firstRun(repo: string): string {
  return `${START_COMMAND} --repo ${repo} --repo-root <path to ${repo} checkout>`;
}

function CopyButton(props: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="rounded border border-slate-300 px-2 py-0.5 text-xs"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(props.text);
          setCopied(true);
        } catch {
          setCopied(false);
        }
      }}
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

/**
 * One quiet line per repo whose orchestrator is down or failing. The line carries the last error
 * (shown without expanding), so a held repo says why. The start instructions stay folded until
 * asked for, so the notice costs a single line of the page.
 */
export function OrchestratorNotice(props: {
  repo: string;
  state: OrchestratorState | undefined;
}) {
  const { repo, state } = props;
  const { control } = useRepoControls();
  if (!state) return null;
  if (state.alive && !state.last_error) return null;
  const down = !state.alive;
  return (
    <details
      data-testid={`orchestrator-notice-${repo}`}
      className="rounded border border-slate-200 bg-slate-50 px-3 py-1 text-sm text-slate-600"
    >
      <summary className="cursor-pointer">
        <span role="status">
          {down
            ? `${repo}: orchestrator not running, so answers can't be sent.`
            : `${repo}: orchestrator error: `}
          {state.last_error && (
            <span className="text-red-700">
              {down ? " Last error: " : ""}
              {state.last_error}
            </span>
          )}
        </span>{" "}
        <span className="underline">
          {down ? "How to start it" : "Details"}
        </span>
      </summary>
      <div className="space-y-2 py-2">
        {down && (
          <>
            {state.repo_root ? (
              <OrchestratorControl
                repo={repo}
                state={state}
                busy={control.isPending}
                onControl={(action, root) =>
                  control.mutate({ repo, action, root })
                }
              />
            ) : (
              <p>
                <Link to="/orchestrators" hash={repo} className="underline">
                  Set up {repo} on the Orchestrators page
                </Link>
              </p>
            )}
            {control.isError && (
              <p role="alert" className="text-xs text-red-700">
                {control.error.message}
              </p>
            )}
            <p>Or in a terminal, from your claude-helpers checkout:</p>
            <p className="flex flex-wrap items-center gap-2">
              <code className="rounded bg-white px-2 py-1">
                {START_COMMAND}
              </code>
              <CopyButton text={START_COMMAND} />
            </p>
            <p className="text-xs">
              Leave it running. Without <code>--live</code> it is a dry run that
              launches nothing. First time for {repo}? Add{" "}
              <code>{firstRun(repo).slice(START_COMMAND.length + 1)}</code>.
            </p>
          </>
        )}
        {state.last_error && !down && (
          <p className="text-xs">Last error: {state.last_error}</p>
        )}
      </div>
    </details>
  );
}
