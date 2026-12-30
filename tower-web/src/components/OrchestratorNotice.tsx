import { Link } from "@tanstack/react-router";
import { useDismissed } from "../dismissStore";
import { tickError } from "../embeddedErrors";
import { useRepoControls } from "../mutations";
import type { OrchestratorState } from "../types";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { ErrorNotice } from "./ErrorNotice";
import { OrchestratorControl } from "./OrchestratorControl";

/** Run from the claude-helpers checkout; repos Tower has seen before are picked up automatically. */
export const START_COMMAND = "python3 -m scripts.tower up --live";

/** The start of the line the server sends while a repo's control.json cannot be read (orchestrator.control_problem). */
const CONTROL_PROBLEM_START =
  "Cannot start new tickets: Tower cannot tell whether this repo is paused.";

/** True when the repo's control.json is bad: last_error then holds the repair message, not a run error. */
export function hasControlProblem(
  state: OrchestratorState | undefined,
): boolean {
  return !!state?.last_error?.startsWith(CONTROL_PROBLEM_START);
}

function firstRun(repo: string): string {
  return `${START_COMMAND} --repo ${repo} --repo-root <path to ${repo} checkout>`;
}

/**
 * What is wrong with one repo's orchestrator: a quiet line when it is down, and its last tick error. The start
 * instructions stay folded until asked for, so the line costs a single line of the page. A repo whose control.json
 * is bad gets no start instructions: it cannot start until the file is repaired, which its error says.
 */
export function OrchestratorNotice(props: {
  repo: string;
  state: OrchestratorState | undefined;
}) {
  const { repo, state } = props;
  const { control } = useRepoControls();
  const tick = tickError(repo, state);
  const tickDismissed = useDismissed(tick?.id ?? null, tick?.message);
  if (!state) return null;
  const down = !state.alive;
  const showTick = tick !== null && !tickDismissed;
  if (!down && !showTick) return null;
  const broken = hasControlProblem(state);
  return (
    <div
      data-testid={`orchestrator-notice-${repo}`}
      className="space-y-1 rounded border border-slate-200 bg-slate-50 px-3 py-1 text-sm text-slate-600"
    >
      {down && broken && (
        <p role="status">
          {`${repo}: orchestrator not running, so answers can't be sent.`}
        </p>
      )}
      {down && !broken && (
        <details>
          <summary className="cursor-pointer">
            <span role="status">
              {`${repo}: orchestrator not running, so answers can't be sent.`}
            </span>{" "}
            <span className="underline">How to start it</span>
          </summary>
          <div className="space-y-2 py-2">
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
              <ErrorNotice
                message={control.error.message}
                doing="Starting the orchestrator"
                place={{ kind: "repo", repo }}
                dismiss={{ kind: "reset", run: control.reset }}
              />
            )}
            <p>Or in a terminal, from your claude-helpers checkout:</p>
            <p className="flex flex-wrap items-center gap-2">
              <code className="rounded bg-white px-2 py-1">
                {START_COMMAND}
              </code>
              <CopyFlowCommand
                command={START_COMMAND}
                label="Copy"
                className="rounded border border-slate-300 px-2 py-0.5 text-xs"
              />
            </p>
            <p className="text-xs">
              Leave it running. Without <code>--live</code> it is a dry run that
              launches nothing. First time for {repo}? Add{" "}
              <code>{firstRun(repo).slice(START_COMMAND.length + 1)}</code>.
            </p>
          </div>
        </details>
      )}
      {showTick && (
        <div>
          <p>{repo}: orchestrator error</p>
          <ErrorNotice
            message={tick.message}
            doing="Looking at an orchestrator"
            place={{ kind: "repo", repo }}
            dismiss={{ kind: "hide", id: tick.id }}
          />
        </div>
      )}
    </div>
  );
}
