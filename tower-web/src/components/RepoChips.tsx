import type { OrchestratorState } from "../types";

/** Orchestrator health for one repo as a short phrase, or null when it is healthy or unknown. */
function orchestratorNote(state: OrchestratorState | undefined): string | null {
  if (!state) return null;
  if (!state.alive) {
    return state.last_error
      ? `orchestrator not running (last error: ${state.last_error})`
      : "orchestrator not running";
  }
  return state.last_error ? `orchestrator error: ${state.last_error}` : null;
}

export function RepoChips(props: {
  repos: string[];
  view: { repos: Record<string, { shown?: boolean }> };
  paused: Record<string, boolean>;
  orchestrators?: Record<string, OrchestratorState>;
  onToggleShown: (repo: string, shown: boolean) => void;
  onTogglePause: (repo: string, paused: boolean) => void;
}) {
  const { repos, view, paused, orchestrators, onToggleShown, onTogglePause } =
    props;
  return (
    <div className="flex flex-wrap gap-2">
      {repos.map((repo) => {
        const shown = view.repos[repo]?.shown !== false;
        const isPaused = paused[repo] === true;
        const note = orchestratorNote(orchestrators?.[repo]);
        return (
          <span
            key={repo}
            className="inline-flex flex-wrap items-center gap-2 rounded-full border border-slate-300 px-3 py-1 text-sm"
          >
            <span>{repo}</span>
            {isPaused && (
              <span className="text-xs text-slate-500">launches paused</span>
            )}
            <button
              type="button"
              className="underline"
              title="Hidden repos stay on the board; only urgent items reach Needs you"
              onClick={() => onToggleShown(repo, !shown)}
            >
              {shown
                ? `Hide ${repo} from Needs you`
                : `Show ${repo} in Needs you`}
            </button>
            <button
              type="button"
              className="underline"
              title="Running flows continue; pausing only stops new launches"
              onClick={() => onTogglePause(repo, !isPaused)}
            >
              {isPaused
                ? `Resume launches for ${repo}`
                : `Pause new launches for ${repo}`}
            </button>
            {note && (
              <span className="text-xs text-slate-500" title="See the notice on Needs you for how to start it">
                {note}
              </span>
            )}
          </span>
        );
      })}
    </div>
  );
}
